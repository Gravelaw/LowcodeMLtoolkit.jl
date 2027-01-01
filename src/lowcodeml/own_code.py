"""Python files that came with a project, and whether they may run on this computer.

steps.py holds table steps and metrics.py holds scores. Both are programs, and a project can come from someone else.
So a file only runs once this user has allowed exactly that file on this computer. The list of allowed files is in the
user's home folder, not in the project. Any change to a file asks again.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

from .portable import PipelineError, sha256_file
from .project import Store, file_lock, now, read_json, write_json
from .typed import command

FILES = ("steps.py", "metrics.py")


def home_folder() -> Path:
    """Where the app keeps what belongs to this user and not to one project."""
    home = os.environ.get("ITHAX_ML_HOME")
    return Path(home) if home else Path.home() / ".ithax-ml"


def _list_file() -> Path:
    return home_folder() / "allowed-code.json"


def allowed() -> dict[str, dict]:
    """The files this user has allowed, by checksum."""
    path = _list_file()
    try:
        return read_json(path) if path.is_file() else {}
    except ValueError:  # damaged: nothing is allowed
        return {}


def allow(store: Store, file: Path, sha256: str) -> None:
    path = _list_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    with file_lock(path.with_name(".allowed-code.lock")):
        write_json(path, {**allowed(), sha256: {"file": str(file), "time": now()}})
    store.audit("code allowed", file=file.name, sha256=sha256)


def _project_of(file: Path) -> Path | None:
    return next((f for f in file.resolve().parents if (f / "project.toml").is_file()), None)


def require(file: Path) -> Path:
    """The file, when it may run here. To run it, take what `approved` read: the file can change after this."""
    approved(file)
    return file


def approved(file: Path) -> bytes:
    """What stands in the file, read once, when exactly that may run here. The refusal names the file, so that the
    workbench can show it and ask. All code of steps.py and metrics.py that the app runs is read here."""
    source = file.read_bytes()
    sha256 = hashlib.sha256(source).hexdigest()
    if sha256 not in allowed():
        home = _project_of(file.absolute().parent / "x")
        inside = ("-p", home) if home else ()  # after the file: Python 3.11 refuses it in between
        raise PipelineError(
            f"{file} is Python code that you have not allowed on this computer yet, or it changed since. Read it, "
            f"then allow it with: {command(None, 'code', 'allow', file, *inside)}",
            "code",
            [{"file": str(file), "sha256": sha256}],
        )
    return source


def _find(store: Store, file: str | Path) -> Path:
    """A steps.py or metrics.py of this project, also one that a run or a model version keeps."""
    home, path = store.path.resolve(), (store.path / file).resolve()
    if (store.path / file).is_symlink():
        raise PipelineError(
            f"{store.path / file} is a link to a file outside the project's care. Put the file itself there."
        )
    if path.name not in FILES or not path.is_relative_to(home):
        raise PipelineError(f"Only {' and '.join(FILES)} of this project can be shown or allowed.")
    if not path.is_file():
        raise PipelineError(f"There is no {path}.", "not_found")
    return path


def visible(text: str) -> str:
    """The text for a terminal. Control characters are written out, because a line could hide itself with them."""
    return "".join(c if c.isprintable() or c in "\n\t" else repr(c)[1:-1] for c in text)


def show_file(store: Store, file: str) -> dict:
    """The text of the file, and whether it may run here. Reading it runs nothing."""
    path = _find(store, file)
    source = path.read_bytes()
    sha256, text = hashlib.sha256(source).hexdigest(), source.decode("utf-8", errors="replace")
    return {"path": str(path), "sha256": sha256, "allowed": sha256 in allowed(), "text": text}


def allow_file(store: Store, file: str, sha256: str) -> dict:
    """Let exactly the file that was shown run on this computer."""
    path = _find(store, file)
    if sha256_file(path) != sha256:
        raise PipelineError(f"{path.name} changed since you looked at it. Read it again first.", "stale")
    allow(store, path, sha256)
    return {"path": str(path), "allowed": True}
