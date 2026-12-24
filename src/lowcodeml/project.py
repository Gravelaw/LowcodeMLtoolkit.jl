"""A project is a folder. This module owns its layout, its manifest and its audit log.

project.toml      what the user decided: types, roles, table steps, active split. The only mutable file.
steps.py          optional: the user's own table steps
data/<id>/        imported data, never changed after import
splits/<id>/      dev.parquet and test.parquet, so training can never open the test rows by accident
runs/<id>/        one folder per training run, never changed
models/<name>/    registered versions and which one is in production
audit.jsonl       append-only record of imports, test unlocks and promotions, chained by hash
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import time
import tomllib
import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import tomli_w

from .portable import PipelineError

FORMAT_VERSION = 1
TASKS = ("classification", "regression", "analysis")
ROLES = ("target", "id", "feature", "ignore", "group", "time")
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 _-]{0,63}")
_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(10)), *(f"lpt{i}" for i in range(10))}


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def check_name(name: str, what: str = "name") -> str:
    name = name.strip()
    if not _NAME.fullmatch(name) or name.lower() in _RESERVED:
        raise PipelineError(
            f"'{name}' is not a usable {what}. Use letters, digits, spaces, - and _ (up to 64)."
        )
    return name


def digest(value: Any, length: int = 12) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()[:length]


def write_atomic(path: Path, data: str | bytes) -> None:
    """Replace a file in one step, so a crash leaves the old or the new version, never half of one."""
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}")
    with open(temporary, "wb") as handle:
        handle.write(data.encode() if isinstance(data, str) else data)
        handle.flush()
        os.fsync(handle.fileno())
    replace(temporary, path)


def replace(source: Path, target: Path) -> None:
    """os.replace that waits briefly when Windows reports the target is open in another program."""
    for attempt in range(20):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if attempt == 19:
                raise
            time.sleep(0.1)


def write_json(path: Path, value: Any) -> None:
    write_atomic(path, json.dumps(value, indent=2, ensure_ascii=False, default=str))


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


@contextlib.contextmanager
def file_lock(path: Path, timeout: float = 10.0) -> Iterator[None]:
    """A short lock between processes. Never hold it while computing."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            handle = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            break
        except (FileExistsError, PermissionError):
            with contextlib.suppress(OSError):
                if time.time() - path.stat().st_mtime > 60:  # left behind by a crash
                    path.unlink()
                    continue
            if time.monotonic() > deadline:
                raise PipelineError("The project is busy. Try again.", "locked") from None
            time.sleep(0.05)
    try:
        os.close(handle)
        yield
    finally:
        with contextlib.suppress(OSError):
            path.unlink()


class Store:
    """The project folder. `Project` in api terms is built on top of it in __init__.py."""

    def __init__(self, path: str | Path):
        self.path = Path(path).resolve()
        if not (self.path / "project.toml").is_file():
            raise PipelineError(f"No project found in {self.path}.", "not_found")
        version = self.manifest().get("format_version")
        if version != FORMAT_VERSION:
            raise PipelineError(
                f"This project uses format {version}; this version of lowcodeml reads format {FORMAT_VERSION}."
            )

    @classmethod
    def create(cls, path: str | Path, task: str = "analysis", name: str | None = None):
        path = Path(path).resolve()
        name = check_name(name or path.name, "project name")
        if task not in TASKS:
            raise PipelineError(f"Unknown task '{task}'. Use one of: {', '.join(TASKS)}.")
        if path.exists() and any(path.iterdir()):
            raise PipelineError(f"{path} already exists and is not empty.", "exists")
        for folder in ("data", "splits", "runs", "models", "jobs", "exports", ".tmp"):
            (path / folder).mkdir(parents=True, exist_ok=True)
        manifest = {
            "format_version": FORMAT_VERSION,
            "revision": 1,
            "name": name,
            "task": task,
            "created": now(),
            "tables": {},
        }
        write_atomic(path / "project.toml", tomli_w.dumps(manifest))
        write_atomic(path / ".gitignore", "data/\nsplits/\nruns/\nmodels/\njobs/\nexports/\n.tmp/\n.lock\n")
        store = cls(path)
        store.audit("project created", task=task)
        return store

    # ---- manifest

    def manifest(self) -> dict:
        try:
            return tomllib.loads((self.path / "project.toml").read_text(encoding="utf-8"))
        except tomllib.TOMLDecodeError as error:
            raise PipelineError(f"project.toml cannot be read: {error}") from error

    def update(self, change: Callable[[dict], None], revision: int | None = None) -> dict:
        """Apply a change to project.toml. With `revision`, refuse if someone else saved in between."""
        with file_lock(self.path / ".lock"):
            manifest = self.manifest()
            if revision is not None and revision != manifest["revision"]:
                raise PipelineError("The project changed since you loaded it. Reload and try again.", "stale")
            change(manifest)
            manifest["revision"] += 1
            write_atomic(self.path / "project.toml", tomli_w.dumps(manifest))
        return manifest

    def table_entry(self, table: str) -> dict:
        tables = self.manifest()["tables"]
        if table not in tables:
            known = ", ".join(tables) or "none yet"
            raise PipelineError(f"No table named '{table}'. Tables: {known}.", "not_found")
        return tables[table]

    # ---- immutable folders

    @contextlib.contextmanager
    def new_folder(self, parent: str, name: str | None = None) -> Iterator[Path]:
        """Build a folder out of sight, then move it into place complete. Without a name, number it."""
        work = self.path / ".tmp" / uuid.uuid4().hex
        work.mkdir(parents=True)
        try:
            yield work
            home = self.path / parent
            home.mkdir(exist_ok=True)
            if name is not None:
                if not (home / name).exists():
                    replace(work, home / name)
                return
            number = max((int(p.name) for p in home.iterdir() if p.name.isdigit()), default=0) + 1
            while True:
                target = home / f"{number:04d}"
                try:
                    target.mkdir()  # claims the number even when two processes finish together
                except FileExistsError:
                    number += 1
                    continue
                target.rmdir()
                replace(work, target)
                self.last_folder = target.name
                return
        finally:
            shutil.rmtree(work, ignore_errors=True)

    # ---- audit

    def audit(self, event: str, **detail: Any) -> dict:
        """Append an event. Each line carries the hash of the line before it, which reveals later edits."""
        path = self.path / "audit.jsonl"
        with file_lock(self.path / ".audit.lock"):
            previous = ""
            if path.exists() and (lines := path.read_text(encoding="utf-8").splitlines()):
                previous = hashlib.sha256(lines[-1].encode()).hexdigest()
            entry = {"time": now(), "event": event, **detail, "previous": previous}
            with open(path, "a", encoding="utf-8", newline="\n") as handle:
                handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
                handle.flush()
                os.fsync(handle.fileno())
        return entry

    def audit_log(self) -> list[dict]:
        path = self.path / "audit.jsonl"
        return (
            [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
            if path.exists()
            else []
        )

    def audit_intact(self) -> bool:
        """True when no line was changed or removed in the middle. It cannot detect a fully rewritten log."""
        previous = ""
        path = self.path / "audit.jsonl"
        for line in path.read_text(encoding="utf-8").splitlines() if path.exists() else []:
            if json.loads(line)["previous"] != previous:
                return False
            previous = hashlib.sha256(line.encode()).hexdigest()
        return True
