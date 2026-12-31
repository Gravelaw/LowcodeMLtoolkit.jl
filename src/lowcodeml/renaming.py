"""Giving a project another name: its folder and the name inside it, which stay the same word.

The folder is moved first, in one step, so a program that is stopped leaves a project that opens under one of the two
names. What is written after that can be done again with the same command.
"""

from __future__ import annotations

import contextlib
import os
from pathlib import Path

from . import connections, keep_running, removal
from .portable import PipelineError
from .project import ACTOR, Store, check_name, file_lock, held, is_link, patiently

NOTHING = "Nothing was renamed."


def before_renaming(store: Store) -> dict:
    """What would notice another name of the project, and what has to be stopped first."""
    starts = removal._starts(store)
    return {
        "name": store.path.name,
        "folder": str(store.path),
        "created": store.manifest()["created"],
        "loses": _loses(store, removal._schedules(store), starts),
        "in_the_way": _in_the_way(store, starts or []),
    }


def rename_project(
    store: Store, name: str, *, created: str | None = None, accept_losses: bool = False, by: str | None = None
) -> dict:
    """Rename a project with its folder. Everything in it stays, and `store` goes on with the new folder.

    `created` refuses another project that has taken the name since. A folder that somebody renamed by hand gets its
    name written into the project, when that name is given here."""
    folder, name = store.path, check_name(name, "project name")
    with held(folder / ".pipeline.lock", removal.BUSY), file_lock(folder / ".lock"):
        manifest = store.manifest()
        if created is not None and created != manifest["created"]:
            raise PipelineError(
                f"{folder.name} is another project now than the one you looked at. {NOTHING}", "stale"
            )
        if by_hand := folder.name == name:
            if manifest["name"] == name:
                raise PipelineError(f"The project is called {name} already.", "exists")
            before, plans, allowed = manifest["name"], [], None
        else:
            before, target = folder.name, _free(folder, name)
            starts = removal._starts(store)
            removal._nothing_runs(store, starts or [], NOTHING)
            for one in _open_in(store):
                raise PipelineError(f"{one['text']} {NOTHING}", "locked")
            plans = removal._schedules(store)
            if (loses := _loses(store, plans, starts)) and not accept_losses:
                raise PipelineError(
                    f"Something outside this project needs its name. {' '.join(loses)}", "needed"
                )
            allowed = connections.key_of(store)
    # Windows moves no folder with an open file in it, so the locks above are free again by now.
    if not by_hand:
        _move(folder, target)
        try:
            removal._no_job_runs(Store(target), NOTHING)  # one may have started just before
        except PipelineError:
            _move(target, folder)
            raise
        store.path = target
    old = folder.with_name(before)

    def change(manifest: dict) -> None:
        manifest["name"] = name
        if not old.exists() or old.samefile(
            store.path
        ):  # else this is a copy of a project that is still there
            for entry in manifest["tables"].values():
                _follow(entry.get("place") or {}, old, store.path)

    store.update(change)
    store.audit("project renamed", before=before, after=name, by=by or ACTOR.get() or keep_running.user())
    if allowed:
        connections.move_project(allowed, connections.key_of(store))
    schedules = [
        one
        | {
            "again": f'ithax-ml pipeline schedule "{plan["name"]}" --at {plan["at"]} --create -p "{store.path}"'
        }
        for one, plan in zip(removal._stop(plans), plans, strict=True)
    ]
    return {"before": before, "name": name, "folder": str(store.path), "schedules": schedules}


def no_link(path: Path) -> None:
    """A link to a project has a name of its own, and leads nowhere once the folder behind it is renamed."""
    if is_link(path):
        raise PipelineError(
            f"{path.name} is a link to {path.resolve()}. Rename that folder with ithax-ml rename, then make the link "
            f"again. {NOTHING}",
            "usage",
        )


def _free(folder: Path, name: str) -> Path:
    """The new folder. Names that only differ in small and capital letters are the same on Windows and on a Mac."""
    target = folder.with_name(name)
    if target.is_dir() and not target.samefile(folder):
        removal.finish(target)  # an earlier project of this name whose deletion was cut off
    for other in folder.parent.iterdir():
        if other.name.casefold() == name.casefold() and not _same(other, folder):
            raise PipelineError(
                f"There is already something called {other.name} in {folder.parent}.", "exists"
            )
    return target


def _same(one: Path, other: Path) -> bool:
    try:
        return one.samefile(other)
    except OSError:  # a link that leads nowhere
        return False


def _move(source: Path, target: Path) -> None:
    inside = None
    if os.name == "nt":  # which moves no folder that a program works in, and that can be this one
        with contextlib.suppress(OSError, ValueError):
            inside = Path.cwd().relative_to(source)
            os.chdir(source.parent)
    try:
        patiently(lambda: os.rename(source, target))
    except FileExistsError as error:
        raise PipelineError(
            f"There is already something called {target.name}. {NOTHING}", "exists"
        ) from error
    except OSError as error:
        raise PipelineError(
            f"{NOTHING} The folder {source} is in use, or may not be changed. Close the programs that have files of it "
            f'open, and leave it in every terminal (cd ..). Then try again: ithax-ml rename "{target.name}" '
            f'-p "{source}"',
            "file_open",
        ) from error
    finally:
        if inside is not None:
            with contextlib.suppress(OSError):
                os.chdir((target if target.is_dir() else source) / inside)


def _follow(place: dict, old: Path, new: Path) -> None:
    """A table that is read from a file inside the project, such as one of its exports, finds it again."""
    for one in (place, *place.get("sources", [])):
        for key in ("path", "catalog"):
            if key in one and Path(one[key]).is_relative_to(old):
                one[key] = str(new / Path(one[key]).relative_to(old))


# ---- who would notice


def _loses(store: Store, plans: list[dict], starts: list[dict] | None) -> list[str]:
    out = [
        f"The model {name} is live, in version {live}. A program on another computer that uses it from this folder "
        "needs the new one."
        for name, live in removal._live(store)
    ]
    if starts is None:
        out.append(removal.UNSURE)
    for plan in plans:
        out.append(
            f"{plan['name']} is updated every day by this computer. That schedule ends, and you get the command that "
            "makes it again."
        )
    for table, project in removal._readers(store):
        out.append(
            f"The table {table} of the project {project} is read from a file in this one. It stays, but can no longer "
            "be updated until you add the file again from the new folder."
        )
    return out


def _in_the_way(store: Store, starts: list[dict]) -> list[dict]:
    return [*removal._in_the_way(store, starts), *_open_in(store)]


def _open_in(store: Store) -> list[dict]:
    """An app or a connection of an assistant that was started in this very folder would lose it."""
    return [
        {
            "text": f"Ithax-ML was started in this folder ({word}, process {pid}). Close it first. If you start it "
            "there again, give it the new folder.",
            "commands": "",
        }
        for word, pid in keep_running.open_in(store.path)
    ]
