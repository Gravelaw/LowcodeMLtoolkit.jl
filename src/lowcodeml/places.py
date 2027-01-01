"""Where the file of a table was found, so that it can be read again. A path can hold a person's name, so it is only in
project.toml, under the table: never in the facts about its rows, a report, an export or an answer to an assistant."""

from __future__ import annotations

import contextlib
import contextvars
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING

from .own_code import home_folder
from .portable import PipelineError
from .project import digest, file_lock, now, read_json, write_json

if TYPE_CHECKING:
    from .project import Store


# Set while files are read again because a project names them. Nobody has said then that they are theirs.
AGAIN: contextvars.ContextVar[bool] = contextvars.ContextVar("again", default=False)


def mark(paths: Iterable[Path]) -> str:
    """Names, sizes and times of files. While these stay the same, nobody has to read the files."""
    found = [(p, p.stat()) for p in paths]
    return digest([[p.name, about.st_size, about.st_mtime_ns] for p, about in found])


def name_of(place: dict | None) -> str | None:
    """The file or folder that a table is named after."""
    return Path(place.get("path") or place["sources"][0]["path"]).name if place else None


def _seen() -> dict[str, str]:
    file = home_folder() / "known-places.json"
    try:
        return read_json(file) if file.is_file() else {}
    except (OSError, ValueError):  # damaged: then it is asked once more
        return {}


def _of(place: dict) -> list[str]:
    return [
        *filter(None, [place.get("path"), place.get("catalog")]),
        *(s["path"] for s in place.get("sources", [])),
    ]


def remember(place: dict) -> None:
    """These files were added here, by whoever uses this computer. The list is in the home folder and not in the
    project, and holds checksums of the paths."""
    new = {digest(str(Path(p).absolute())) for p in _of(place)}
    if new <= _seen().keys():
        return
    with contextlib.suppress(OSError, PipelineError):  # without a list it is asked each time
        home_folder().mkdir(parents=True, exist_ok=True)
        with file_lock(home_folder() / ".known-places.lock"):
            write_json(home_folder() / "known-places.json", {**_seen(), **dict.fromkeys(sorted(new), now())})


def strange(place: dict) -> list[str]:
    """The files and folders of a place that nobody added on this computer. A project that came from somebody else can
    name any file of this one."""
    seen = _seen()
    return [p for p in _of(place) if digest(str(Path(p).absolute())) not in seen]


def _ours(store: Store, path: Path) -> bool:
    """An upload, or something the app unpacked. It is gone after the import."""
    return path.resolve().is_relative_to(store.path / ".tmp")


def of_file(store: Store, path: Path, catalog: Path | None = None) -> dict | None:
    """The place of one file. None when there is nothing to come back to: an upload, or a pattern."""
    files = [path, *([catalog] if catalog else [])]
    if any(not p.is_file() or _ours(store, p) for p in files):
        return None
    place = {"kind": "file", "path": str(path.absolute()), "mark": mark(files)}
    return place | ({"catalog": str(catalog.absolute())} if catalog else {})


def of_folder(folder: Path, found: list[Path], pattern: str | None, parts: list[str] | None = None) -> dict:
    """The place of a table that holds every file of a folder, those of tomorrow too."""
    place = {"kind": "folder", "path": str(folder.absolute()), "mark": mark(found)}
    return place | ({"files": pattern} if pattern else {}) | ({"parts": parts} if parts else {})


def of_files(store: Store, sources: list[dict]) -> dict | None:
    """The place of a table from several files, or several sheets of one. Each source has a `path`, and perhaps `sheet`
    and `settings`."""
    files = [Path(s["path"]) for s in sources]
    if any(not p.is_file() or _ours(store, p) for p in files):
        return None
    kept = []
    for one, path in zip(sources, files, strict=True):
        own = {k: v for k, v in (one.get("settings") or {}).items() if v is not None}
        kept.append(
            {"path": str(path.absolute())}
            | ({"sheet": one["sheet"]} if one.get("sheet") else {})
            | ({"settings": own} if own else {})
        )
    return {"kind": "files", "sources": kept, "mark": mark(dict.fromkeys(files))}
