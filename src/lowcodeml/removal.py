"""Deleting a whole project: what would go, what stays, and doing it.

A project is a folder that people use, too. Only what the app is known to put there goes. Everything else stays where it
is, with the folder it lies in: their own code, a file they put beside the tables, a repository. A link is taken away
itself, and what it leads to is never touched.
"""

from __future__ import annotations

import contextlib
import re
import shutil
import uuid
from collections.abc import Iterator
from pathlib import Path

import psutil

from . import keep_running, registry
from .jobs import FINISHED, list_jobs
from .portable import PipelineError
from .project import IGNORED, Store, file_lock, held, is_link, read_json, replace, write_json

ID = r"[0-9a-f]{8,64}"
NUMBER = r"\d+"
# What the app makes in the folder of a project. A new file or folder belongs here, else it is left behind:
# `tests/test_removal.py` compares this with the program.
FILES = {
    "project.toml",
    "audit.jsonl",
    "assistant.jsonl",
    "charts.json",
    "evaluations.json",
    "findings.json",
    "live-secrets.json",
    "queries.json",
    "renewals.jsonl",
    "report.json",
    "tests.jsonl",
}
# Each folder, with the names that the app gives to what lies right inside.
FOLDERS = {
    ".tmp": r".*",
    "borders": r".*-[0-9a-f]+\.(geojson|json)",
    "dashboards": r".*-[0-9a-f]{6}\.json",
    "data": ID,
    "exports": r".*",
    "forecasts": NUMBER,
    "jobs": ID,
    "lists": NUMBER,
    "live": r".*",
    "locked": rf"{ID}\.(duckdb|parquet)",
    "models": r".*",
    "more_rows": rf"{NUMBER}\.json",
    "networks": r".*",
    "notes": rf"{NUMBER}\.json",
    "overviews": r"only|.*-[0-9a-f]+\.json",
    "pipelines": ID,
    "reports": rf"{NUMBER}\.(html|json)",
    "runs": NUMBER,
    "scores": rf"{NUMBER}\.json",
    "searches": r"\d{8}-\d{6}-\d{6}\.(jsonl|answers)",
    "splits": ID,
    "weak": rf"{NUMBER}\.json",
}
LOCKS = re.compile(
    r"\.((assistant|audit|charts|evaluations|findings|live-secrets\.json|notes|pipeline|queries|renamed|renewals|tests|refresh-[0-9a-f]+)\.)?lock"
)
LITTER = {
    ".DS_Store",
    "Thumbs.db",
    "desktop.ini",
}  # what a system leaves in any folder that somebody looked at
# Everything goes here first, still inside the project. As project.toml is the first to go, what is in here belongs to no
# project any more, and `finish` can go on after a crash.
GOING = ".deleted-"
ABOUT = "about.json"
BUSY = "Tables of this project are being updated. Try again when that is done."
UNSURE = "This computer could not say whether it starts a model of this project by itself."


def before_deleting(store: Store) -> dict:
    """What would go with the project, what stays, and what else would notice."""
    manifest = store.manifest()
    goes, stays = _sorted_out(store.path)
    starts = _starts(store)
    exports = [p for p in goes if p.name == "exports" or p.parent.name == "exports"]
    files = [f for p in exports for f in _files(p)]
    return {
        "name": store.path.name,
        "folder": str(store.path),
        "created": manifest["created"],
        "bytes": sum(_size(p) for p in goes),
        "tables": len(manifest["tables"]),
        "runs": _count(store.path / "runs"),
        "models": _count(store.path / "models"),
        "exports": {"files": len(files), "bytes": sum(_size(f) for f in files)},
        "stays": [p.relative_to(store.path).as_posix() for p in stays],
        "loses": _loses(store, manifest, _schedules(store), starts),
        "in_the_way": _in_the_way(store, starts or []),
    }


def delete_project(
    store: Store,
    name: str,
    *,
    created: str | None = None,
    accept_losses: bool = False,
    keep_exports: bool = False,
    keep_folder: bool = False,
) -> dict:
    """Delete a project for good. `name` is the name of its folder, as a sign that this one is meant.

    `created` refuses another project that has taken the name since. `keep_folder` leaves the empty folder, for a
    program that works in it."""
    from . import connections

    folder = store.path
    if name != folder.name:
        raise PipelineError(
            f"To delete this project, give its name: {folder.name}. Nothing was deleted.", "usage"
        )
    with held(folder / ".pipeline.lock", BUSY), file_lock(folder / ".lock"):
        if not (folder / "project.toml").is_file():
            raise PipelineError(f"No project found in {folder}.", "not_found")
        manifest = store.manifest()
        if created is not None and created != manifest["created"]:
            raise PipelineError(
                f"{name} is another project now than the one you looked at. Nothing was deleted.", "stale"
            )
        starts = _starts(store)
        _nothing_runs(store, starts or [])
        plans = _schedules(store)
        loses = _loses(store, manifest, plans, starts)
        if loses and not accept_losses:
            raise PipelineError(f"This project is still in use. {' '.join(loses)}", "needed")
        allowed = connections.key_of(store)
        for old in _begun(folder):  # cut off before anything had moved, as the project still opens
            shutil.rmtree(old, ignore_errors=True)
        trash = folder / f"{GOING}{uuid.uuid4().hex[:8]}"
        trash.mkdir()
        write_json(trash / ABOUT, {"keep_exports": keep_exports})
        _move(folder, trash, keep_exports, lambda: _nothing_runs(store, []))
    left = _clear(folder, keep_folder)
    connections.forget_project(allowed)
    return left | {"deleted": name, "schedules": _stop(plans)}


def finish(folder: Path, keep_folder: bool = False) -> bool:
    """Go on with a deletion that was cut off. True when there was one."""
    if (folder / "project.toml").exists() or not (begun := _begun(folder)):
        return False
    try:
        with file_lock(folder / ".lock", timeout=1):
            _move(folder, begun[0], _keeps_exports(begun), lambda: None)
    except (PipelineError, OSError):  # still in use, or being deleted right now: the next start tries again
        return True
    _clear(folder, keep_folder)
    return True


# ---- what goes and what stays


def _sorted_out(folder: Path, keep_exports: bool = False) -> tuple[list[Path], list[Path]]:
    """What the app made, project.toml first, and what somebody else put there. Locks and litter are in neither."""
    goes, stays = [], []
    for path in _inside(folder):
        name, linked = path.name, is_link(path)
        if name.startswith(GOING) or LOCKS.fullmatch(name) or name in LITTER:
            continue
        if name == "exports" and keep_exports:
            if linked or any(_inside(path)):
                stays.append(path)
            else:
                goes.append(path)
        elif name in FOLDERS and linked:
            goes.append(path)
        elif name in FOLDERS and path.is_dir():
            other = [p for p in _inside(path) if not _made(name, p)]
            goes += [p for p in _inside(path) if p not in other] if other else [path]
            stays += other
        elif not path.is_dir() and (name in FILES or (name == ".gitignore" and _is_ours(path))):
            goes.append(path)
        else:
            stays.append(path)
    return sorted(goes, key=lambda p: p.name != "project.toml"), stays


def _made(folder: str, path: Path) -> bool:
    if (
        path.name in LITTER
        or LOCKS.fullmatch(path.name)
        or (folder != "exports" and path.name == ".gitignore")
    ):
        return True
    if not re.fullmatch(FOLDERS[folder], path.name):
        return False
    if folder in ("models", "live", "networks"):  # they have the names that people gave them
        return (
            not is_link(path)
            and path.is_dir()
            and all(
                re.fullmatch(r"\d+(\.json)?|(production|states|uses|last)\.json", p.name)
                or LOCKS.fullmatch(p.name)
                or p.name in LITTER
                for p in _inside(path)
            )
        )
    return True


def _is_ours(gitignore: Path) -> bool:
    """Nobody added a line of their own."""
    with contextlib.suppress(OSError, UnicodeDecodeError):
        return set(gitignore.read_text(encoding="utf-8").split()) <= set(IGNORED)
    return False


def _inside(folder: Path) -> list[Path]:
    try:
        return sorted(folder.iterdir())
    except OSError:
        return []


def _files(path: Path) -> Iterator[Path]:
    """Every file below a path, without following links."""
    if is_link(path) or not path.is_dir():
        yield path
        return
    for one in _inside(path):
        yield from _files(one)


def _size(path: Path) -> int:
    total = 0
    for file in _files(path):
        with contextlib.suppress(OSError):  # it may vanish while we look
            total += file.lstat().st_size
    return total


def _count(folder: Path) -> int:
    return sum(1 for p in _inside(folder) if p.is_dir() and _made(folder.name, p))


# ---- who would notice


def _starts(store: Store) -> list[dict] | None:
    """What this computer starts by itself. Asking takes a second on Windows, so only when there can be a model."""
    return keep_running.installed() if any(_inside(store.path / "models")) else []


def _loses(store: Store, manifest: dict, plans: list[dict], starts: list[dict] | None) -> list[str]:
    """What stops working outside this project, each in a sentence or two."""
    out = [
        f"The model {name} is live, in version {live}. A program on another computer that uses it from this folder "
        "cannot start again."
        for name, live in _live(store)
    ]
    if starts is None:
        out.append(UNSURE)
    for plan in plans:
        out.append(f"{plan['name']} is updated every day by this computer. That schedule is taken away, too.")
    for table, project in _readers(store):
        out.append(
            f"The table {table} of the project {project} is read from a file in this one. "
            "It stays, but can no longer be updated."
        )
    if (manifest.get("assistants") or {}).get("never"):
        out.append(
            "Columns are closed to AI assistants here. In another project that an assistant makes from the same file, "
            "they would no longer be closed by themselves."
        )
    return out


def _live(store: Store) -> list[tuple[str, int]]:
    """Its models that are live, each with its version."""
    out = []
    for home in _inside(store.path / "models"):
        with contextlib.suppress(PipelineError, OSError, ValueError, KeyError):
            if live := registry._pointer(home)["production"]:
                out.append((home.name, live))
    return out


def _readers(store: Store) -> list[tuple[str, str]]:
    """Tables of the projects beside this one that are updated from a file in it, each with its project."""
    folder, out = store.path, []
    for file in sorted({*folder.parent.glob("*/project.toml"), folder.parent / "project.toml"}):
        if file.parent.resolve() == folder or not file.is_file():
            continue
        with contextlib.suppress(PipelineError, OSError, KeyError, ValueError, TypeError):
            for table, entry in Store(file.parent).manifest()["tables"].items():
                place = entry.get("place") or {}
                paths = [place.get("path"), *(s.get("path") for s in place.get("sources", []))]
                if any(p and Path(p).resolve().is_relative_to(folder) for p in paths):
                    out.append((table, file.parent.name))
    return out


def _nothing_runs(store: Store, starts: list[dict], nothing: str = "Nothing was deleted.") -> None:
    _no_job_runs(store, nothing)
    for one in _in_the_way(store, starts):
        commands = f"\n{one['commands']}\n" if one["commands"] else " "
        raise PipelineError(f"{one['text']}{commands}{nothing}", "locked")


def _no_job_runs(store: Store, nothing: str) -> None:
    for job in list_jobs(store, 10_000):
        if job["state"] in FINISHED:
            continue
        # A job whose program was killed stays "running" in its file for ever, and is no reason to wait.
        if _alive(job.get("pid"), job.get("process_started")) or _alive(
            job.get("owner"), job.get("owner_started")
        ):
            raise PipelineError(
                f"Something is still running in this project: {job.get('title') or job['kind'].replace('_', ' ')}. "
                f"Cancel it or wait until it is done, then try again. {nothing}",
                "locked",
            )


def _in_the_way(store: Store, starts: list[dict]) -> list[dict]:
    """Services and streams of this project on this computer, with the commands that take away one that starts by
    itself. The app cannot do that: mostly it takes an administrator, who put it there, too."""
    out = []
    for one in keep_running.of_project(store.path, starts):
        does = (
            f"The model {one['model']} {'scores a stream' if one['job'] == 'stream' else 'answers over HTTP'}"
        )
        if one["remove"]:
            who = "" if one["remove"].startswith("systemctl") else ", in a terminal of an administrator"
            text = f"{does} on this computer, which starts it by itself as {one['name']}. Take that away first{who}:"
        else:
            text = f"{does} at the moment, as process {one['pid']}. Stop it first."
        out.append({"text": text, "commands": one["remove"]})
    return out


def _alive(pid: int | None, started: float | None) -> bool:
    try:
        process = psutil.Process(pid) if pid else None
        return process is not None and abs(process.create_time() - (started or 0)) < 1
    except psutil.Error:
        return False


# ---- schedules of its pipelines, which this computer keeps outside the project


def _schedules(store: Store) -> list[dict]:
    from . import pipelines, schedule

    out = []
    for name in pipelines.names(store):
        with contextlib.suppress(PipelineError):
            found = schedule.standing(store, name)
            if found["exists"]:
                out.append(schedule.plan(store, name, found["at"] or "09:00", found["system"]))
    return out


def _stop(plans: list[dict]) -> list[dict]:
    """Take the schedules away. One that stays fails every day, so the answer says how to remove it by hand."""
    from . import schedule

    out = []
    for plan in plans:
        try:
            schedule.remove(plan)
            out.append({"pipeline": plan["name"], "removed": True})
        except PipelineError:
            out.append({"pipeline": plan["name"], "removed": False, "off": plan["off"]})
    return out


# ---- doing it


def _begun(folder: Path) -> list[Path]:
    return [
        p
        for p in _inside(folder)
        if re.fullmatch(rf"{re.escape(GOING)}[0-9a-f]{{8}}", p.name) and not is_link(p)
    ]


def _keeps_exports(begun: list[Path]) -> bool:
    """Whether somebody wanted to keep the exports. When one says so, or nobody can tell, they stay."""
    for trash in begun:
        try:
            if read_json(trash / ABOUT)["keep_exports"]:
                return True
        except (PipelineError, OSError, ValueError, KeyError):
            return True
    return False


def _move(folder: Path, trash: Path, keep_exports: bool, check) -> None:
    """Take everything out of sight in one go, or put all of it back when a file is in use."""
    moved: list[tuple[Path, Path]] = []
    try:
        for path in _sorted_out(folder, keep_exports)[0]:
            target = trash / uuid.uuid4().hex[:8]  # short, as Windows has a limit for the length of a path
            replace(path, target)
            moved.append((path, target))
            if len(moved) == 1:
                check()  # nothing new can start from here on, but something may have started just before
    except (PipelineError, OSError) as error:
        for path, target in reversed(
            moved
        ):  # project.toml comes last, so a project never opens with parts missing
            try:
                replace(target, path)
            except (PipelineError, OSError):
                raise PipelineError(
                    "Another program has files of this project open, so only a part of it is deleted. Close that "
                    "program and start Ithax-ML again: it then deletes the rest.",
                    "file_open",
                ) from error
        shutil.rmtree(trash, ignore_errors=True)
        if isinstance(error, PipelineError) and error.code != "file_open":
            raise
        raise PipelineError(
            "Nothing was deleted, because another program has files of this project open. Close it, or stop the "
            "service that uses a model of this project, and try again.",
            "file_open",
        ) from error


def _clear(folder: Path, keep_folder: bool) -> dict:
    """Free the space, and take the folder away when nothing of anybody else is in it."""
    freed = 0
    for trash in _begun(folder):
        before = _size(trash) - _size(trash / ABOUT)
        shutil.rmtree(trash, ignore_errors=True)
        freed += before - (_size(trash) if trash.exists() else 0)
    waits = bool(_begun(folder))
    rest = [p for p in _inside(folder) if not p.name.startswith(GOING)]
    stays = [p.name for p in rest if not LOCKS.fullmatch(p.name) and p.name not in LITTER]
    if not waits and not stays:
        for path in rest:
            with contextlib.suppress(OSError):
                path.unlink()
        if not keep_folder:
            with contextlib.suppress(OSError):  # Windows keeps a folder that a terminal is in
                folder.rmdir()
    return {"freed": freed, "stays": _names_below(folder, stays), "folder": str(folder), "waits": waits}


def _names_below(folder: Path, names: list[str]) -> list[str]:
    """`data/mine.csv` rather than `data`, for a folder of the app that somebody used as well."""
    out = []
    for name in names:
        path = folder / name
        own = name in FOLDERS and name != "exports" and path.is_dir() and not is_link(path)
        out += [f"{name}/{p.name}" for p in _inside(path)] if own else [name]
    return out
