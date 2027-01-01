"""Read the file, the files or the folder of a table once more. When nothing changed nothing is stored, otherwise the
table is replaced as by hand: its types, roles and fixes stay, and the new rows are compared with those of before."""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path

from . import data, parts, places
from . import portable as core
from .portable import PipelineError
from .project import Store, digest, held, no_room

Progress = data.Progress
AWAY = "not_reached"  # the code when a file, a folder or a server is not there
SETTLE = 10  # seconds that a file has to rest before it counts as complete
QUIET = 3  # seconds to watch it at least: the clock of a drive elsewhere can be wrong
OLD = 60  # seconds after which nobody has to watch it


def refresh(
    store: Store,
    table: str,
    *,
    accept_blanks: bool | list[str] = False,
    own_types: bool | list[str] = False,
    keep_test_rows: bool = True,
    settle: float | None = None,
    progress: Progress = data.silent,
) -> dict:
    """The table from its file as that is today. The answer says whether it is `fresh`, and in a sentence what is new.

    A question that the first import would ask is asked here too, and then the table stays as it is. So it does when its
    test rows cannot be found in the new rows: they would be shown. A pipeline sets `keep_test_rows` to false, because its
    test rows are in a copy that stays, and says itself how many were not found.

    A file that changed in the last `settle` seconds, 10 unless said, is watched until it rested that long."""
    place = place_of(store, table)
    _no_secrets(store, place)
    fits = {"accept_blanks": accept_blanks, "own_types": own_types, "keep_test_rows": keep_test_rows}
    lock = store.path / f".refresh-{digest(table)}.lock"
    with held(lock, f"'{table}' is being updated already. Wait for that to end."):
        token = places.AGAIN.set(True)
        try:
            done = KINDS[place["kind"]](
                store, table, place, fits, SETTLE if settle is None else settle, progress
            )
        except PermissionError as error:
            name = Path(error.filename or place.get("path", "")).name
            raise PipelineError(
                f"{name} may not be read. Is it open in another program, or have you no right to it?", AWAY
            ) from error
        except OSError as error:
            if full := no_room(store.path, error):
                raise full from error
            raise PipelineError(
                f"The file of '{table}' could not be read: {error.strerror}.", AWAY
            ) from error
        finally:
            places.AGAIN.reset(token)
    return {"table": table, "fresh": False, "now_outdated": []} | done


def place_of(store: Store, table: str) -> dict:
    entry = store.table_entry(table)
    if place := entry.get("place"):
        return place
    source = data.table_meta(store, table)["source"]
    if "inputs" in source or "copied" in source:
        raise PipelineError(
            f"'{table}' was made from other tables of this project. Update those, then make it again.",
            "usage",
        )
    raise PipelineError(
        f"Nobody knows where the file of '{table}' is: {source['name']} was sent by a browser, came from a script, or "
        "was added before the app kept its place. Add the file once more under the same name.",
        "no_place",
    )


def _no_secrets(store: Store, place: dict) -> None:
    """The place stands in the project, and a project can come from somebody else. Folders and files whose name begins
    with a dot hold keys and settings, so nothing is read there because a project says so."""
    for path in paths_of(place):
        real = path.resolve()
        inside = real.relative_to(store.path) if real.is_relative_to(store.path) else None
        around = next((p for p in (store.path, *store.path.parents) if real.is_relative_to(p)), None)
        if inside is None and any(p.startswith(".") for p in real.relative_to(around or real.anchor).parts):
            raise PipelineError(
                f"The project says that this table comes from {real}. That is a hidden file or folder, where programs keep "
                "keys and settings, so it is not read. If it is your data, move it to another folder and add it again.",
                "forbidden",
            )


def paths_of(place: dict) -> list[Path]:
    """Every file that would be read, to ask for each whether it may be. A link counts as the file it leads to."""
    if place["kind"] == "file":
        return [Path(place[k]) for k in ("path", "catalog") if k in place]
    if place["kind"] == "files":
        return [Path(p) for p in dict.fromkeys(s["path"] for s in place["sources"])]
    return _in_folder(place) if place["kind"] == "folder" else []


def parts_now(store: Store, table: str) -> list[parts.Part]:
    """The files that would be read today, and the sheets or files inside each. None for a table from a database."""
    place = place_of(store, table)
    if place["kind"] == "file":
        path = Path(place["path"])
        sheet = (data.table_meta(store, table).get("options") or {}).get("sheet")
        return [parts.Part(path, sheet, path.name)] if path.is_file() else []
    if place["kind"] == "files":
        there = [s for s in place["sources"] if Path(s["path"]).is_file()]
        return parts.from_sources(there) if there else []
    if place["kind"] == "folder" and (files := _in_folder(place)):
        return parts.parts_of(files, place.get("parts"))
    return []


def _there(paths: list[Path]) -> None:
    for path in paths:
        if not path.is_file():
            raise PipelineError(f"{path.name} is not in {path.parent} any more, or the drive is away.", AWAY)


def _complete(paths: list[Path], settle: float, progress: Progress) -> None:
    """Refuse files that another program is still writing. Nothing marks such a file, but it grows while one looks."""

    def seen() -> dict[Path, tuple[int, int]]:
        return {p: (about.st_size, about.st_mtime_ns) for p in paths for about in [p.stat()]}

    before = seen()
    last = max(changed for _, changed in before.values()) / 1e9
    if time.time() - last > max(OLD, settle):
        return
    progress("Looking whether the files are complete")
    time.sleep(min(max(settle - (time.time() - last), QUIET), max(settle, QUIET)))
    if growing := [p.name for p, about in seen().items() if about != before[p]]:
        raise PipelineError(
            f"{_few(growing)} {'is' if len(growing) == 1 else 'are'} still being written. Try again when that is done.",
            "being_written",
        )


def _nothing(store: Store, table: str, name: str, place: dict | None = None, mark: str = "") -> dict:
    if place and mark != place["mark"]:  # only the time is another one

        def change(manifest: dict) -> None:
            if (now := manifest["tables"].get(table, {}).get("place")) == place:
                now["mark"] = mark

        store.update(change)
    return {"said": f"Nothing new: {name} is as it was."}


def _done(table: str, made: dict, before: str, name: str, more: str = "") -> dict:
    if made["id"] == before:
        return {"said": f"Nothing new: {name} holds the same rows."}
    rows, was = made["rows"], made["replaced"]
    more += "".join(f" {n}" for n in made["notes"] if n.startswith(data.CHANGED) or data.STAND_ALONE in n)
    return made | {
        "fresh": True,
        "said": f"Updated {table} from {name}: {rows:,} row{'s' * (rows != 1)} now, {was:,} before.{more}",
    }


def _file(store: Store, table: str, place: dict, fits: dict, settle: float, progress: Progress) -> dict:
    path, files = Path(place["path"]), paths_of(place)
    _there(files)
    if (now := places.mark(files)) == place["mark"]:
        return _nothing(store, table, path.name)
    _complete(files, settle, progress)
    now = places.mark(files)
    meta = data.table_meta(store, table)
    if len(files) == 1:
        progress("Checking the file")
        if core.sha256_file(path) == meta["source"]["sha256"]:
            return _nothing(store, table, path.name, place, now)
    made = data.import_table(
        store, path, table, like=table, catalog=place.get("catalog"), progress=progress, **fits
    )  # fmt: skip
    return _done(table, made, meta["id"], path.name)


def _in_folder(place: dict) -> list[Path]:
    folder = Path(place["path"])
    if not folder.is_dir():
        raise PipelineError(f"The folder {folder} is not there any more, or the drive is away.", AWAY)
    return parts.files_in(folder, place.get("files"))


def _folder(store: Store, table: str, place: dict, fits: dict, settle: float, progress: Progress) -> dict:
    folder, files = Path(place["path"]), _in_folder(place)
    if (now := places.mark(files)) == place["mark"]:
        return _nothing(store, table, folder.name)
    _complete(files, settle, progress)
    now = places.mark(files)
    meta = data.table_meta(store, table)
    progress("Checking the files")
    old = {f["file"]: f["sha256"] for f in meta["source"]["files"]}
    if "parts" not in place and {p.name: core.sha256_file(p) for p in files} == old:
        return _nothing(store, table, folder.name, place, now)
    chosen = parts.parts_of(files, place.get("parts"))
    again = places.of_folder(folder, files, place.get("files"), place.get("parts"))
    made = parts.import_together(
        store, chosen, table, source=folder.name, place=again, **_as_before(meta, table), **fits, progress=progress
    )  # fmt: skip
    names = {f["file"]: f["sha256"] for f in made["source"]["files"]}
    news = {
        "new_files": [n for n in names if n not in old],
        "changed_files": [n for n in names if n in old and names[n] != old[n]],
        "gone_files": [n for n in old if n not in names],
    }
    words = {"new_files": "New", "changed_files": "Changed", "gone_files": "No longer there"}
    more = "".join(f" {words[k]}: {_few(v)}." for k, v in news.items() if v)
    return _done(table, made, meta["id"], folder.name, more) | news


def _files(store: Store, table: str, place: dict, fits: dict, settle: float, progress: Progress) -> dict:
    files, meta = paths_of(place), data.table_meta(store, table)
    _there(files)
    name = files[0].name if len(files) == 1 else f"{len(files)} files"
    if (now := places.mark(files)) == place["mark"]:
        return _nothing(store, table, name)
    _complete(files, settle, progress)
    now = places.mark(files)
    progress("Checking the files")
    old = {f["file"]: f["sha256"] for f in meta["source"]["files"]}
    if {p.name: core.sha256_file(p) for p in files} == old:
        return _nothing(store, table, name, place, now)
    made = parts.import_together(
        store, parts.from_sources(place["sources"]), table, source=meta["source"]["name"],
        place=places.of_files(store, place["sources"]), **_as_before(meta, table), **fits, progress=progress,
    )  # fmt: skip
    return _done(table, made, meta["id"], name)


def _as_before(meta: dict, table: str) -> dict:
    """What somebody said when these files were put together."""
    options, chosen = meta["options"], meta.get("chosen", ())
    kept = {k: options[k] for k in chosen if k in options}
    kept |= {k: options[k] for k in ("source_column", "differ", "same", "read_as") if options.get(k)}
    return kept | {"like": table}


def _few(names: list[str]) -> str:
    return ", ".join(names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "")


KINDS: dict[str, Callable[[Store, str, dict, dict, float, Progress], dict]] = {
    "file": _file,
    "files": _files,
    "folder": _folder,
}
