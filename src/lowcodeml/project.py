"""A project is a folder. This module owns its layout, its manifest and its audit log.

project.toml      what the user decided: types, roles, table steps, active split. It changes by editing, and so do
                  findings.json, report.json and notes/. All else is written once.
steps.py          optional: the user's own table steps
metrics.py        optional: the user's own scores in Python; runs only after the user allowed it
scores/<run>.json scores that were added to a run after its training
data/<id>/        imported data, never changed after import; space.py may delete the rows, not meta.json
splits/<id>/      dev and test in two files, so training can never open the test rows by accident
runs/<id>/        one folder per training run, never changed
networks/<name>/  drawn neural networks, one file per version, never changed
models/<name>/    registered versions and which one is in production
audit.jsonl       append-only record of imports, cleaning, splits, trainings, predictions, test unlocks and
                  promotions, chained by hash. It names columns and never holds values from the data
notes/<run>.json  what people wrote about a run: a name, a note, tags, a star. The run itself stays as it was
findings.json     results that were kept for the report; report.json has its title and summary
"""

from __future__ import annotations

import contextlib
import contextvars
import copy
import errno
import functools
import hashlib
import json
import os
import platform
import re
import shutil
import tempfile
import time
import tomllib
import unicodedata
import uuid
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import tomli_w

from .portable import FIRST_TYPES, PipelineError

# Who does what happens now, when it is not a person: "an assistant". The logs of the project say so.
ACTOR: contextvars.ContextVar[str | None] = contextvars.ContextVar("ACTOR", default=None)
ASSISTANT = "an assistant"


class Threads(ThreadPoolExecutor):
    """Threads that know who asks. A plain pool forgets `ACTOR`, and would answer an assistant as if it were a person."""

    def submit(self, fn, /, *args, **kwargs):
        return super().submit(contextvars.copy_context().run, fn, *args, **kwargs)


FORMATS = {"parquet": 1, "duckdb": 2}  # older versions of the app read format 1 only
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
JOB = "LOWCODEML_JOB"  # in the process of a job: which one it is
EXACT_FORMAT = (
    3  # also exact decimals, sizes of numbers and time zones, which older versions would refuse one by one
)
READABLE = {*FORMATS.values(), EXACT_FORMAT}
# The .gitignore of a new project. `removal.py` knows by these lines that nobody added their own.
IGNORED = [
    "data/",
    "splits/",
    "runs/",
    "models/",
    "jobs/",
    "exports/",
    "searches/",
    "pipelines/",
    ".tmp/",
    ".*lock",
    # What was asked and answered in use, with the secret that hides whose rows they are, and the scores of single parts.
    "live/",
    "live-secrets.json",
    "assistant.jsonl",
    "locked/",
    "scores/",
]
STORAGE = "duckdb"  # how a new project keeps its tables, see store_files.py
TASKS = ("classification", "regression", "survival", "forecasting", "analysis")
ROLES = ("target", "event", "id", "feature", "ignore", "group", "time", "weight")
KNOWN_WHEN = (
    "ahead",
    "until_now",
    "fixed",
)  # further uses in a forecast: when the value of an input is known
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 _-]{0,63}")
_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(10)), *(f"lpt{i}" for i in range(10))}

Progress = Callable[..., None]


def silent(stage: str, share: float | None = None) -> None:
    """What slow work tells about itself: the step, and the share that is done if it is known. Here to nobody."""


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def check_name(name: str, what: str = "name") -> str:
    name = name.strip()
    if not _NAME.fullmatch(name) or name.lower() in _RESERVED:
        raise PipelineError(
            f"'{name}' is not a usable {what}. Use letters, digits, spaces, - and _ (up to 64)."
        )
    return name


def fit_name(words: str, instead: str = "table") -> str:
    """The nearest usable name to the words of a file, a sheet or a folder. Every door names tables with it, and
    `tableName` in ui/core.js does the same. A name that always worked stays as it is."""
    name = words.replace(".", "_").strip()[:64].strip()
    if not _NAME.fullmatch(name):
        letters = unicodedata.normalize("NFKD", words.replace("ß", "ss"))
        plain = "".join(c for c in letters if not unicodedata.category(c).startswith("M"))
        name = (
            re.sub(r"[ _-]*(?:[^A-Za-z0-9 _-]+[ _-]*)+", "_", plain).strip("_- ")[:64].strip("_- ") or instead
        )
    return f"{name}_{instead}" if name.lower() in _RESERVED else name


def is_link(path: Path) -> bool:
    """A symbolic link, or on Windows a junction."""
    try:
        return path.is_symlink() or bool(getattr(path.lstat(), "st_reparse_tag", 0) == 0xA0000003)
    except OSError:
        return False


NO_ROOM = 50_000_000  # bytes of free space below which a disk counts as full


def no_room(path: Path, error: BaseException) -> PipelineError | None:
    """What to say when something failed and the disk is full. The programs that write often do not say so: what they wrote
    is cut off, and whoever reads it back takes it for a wrong file. By then the space can be free again, because what was begun is
    deleted, so the words of the `error` count too."""
    if isinstance(error, PipelineError) and error.code in (
        "disk",
        "source",
    ):  # it says so already, or a server is full
        return None
    said, one = False, error
    while one is not None and not said:
        said = (
            re.search(r"no space left|not enough space|disk (is )?full", str(one), re.IGNORECASE) is not None
        )
        one = one.__cause__ or one.__context__
    if not said:
        with contextlib.suppress(OSError):
            said = shutil.disk_usage(path).free < NO_ROOM
    if not said:
        return None
    return PipelineError(
        "There is not enough free space on this disk, so this step changed nothing. Free some space and try again.",
        "disk",
    )


def digest(value: Any, length: int = 12) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()[:length]


def size_words(size: int) -> str:
    """Like `size` in ui/core.js, so every door says the same."""
    if size >= 1e9:
        return f"{size / 1e9:.1f} GB"
    return f"{size / 1e6:.1f} MB" if size >= 1e6 else f"{max(1, round(size / 1e3))} KB"


def write_atomic(path: Path, data: str | bytes) -> None:
    """Replace a file in one step, so a crash leaves the old or the new version, never half of one."""
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}")
    with open(temporary, "wb") as handle:
        handle.write(data.encode() if isinstance(data, str) else data)
        handle.flush()
        os.fsync(handle.fileno())
    replace(temporary, path)


def patiently(action: Callable[[], Any]) -> Any:
    """Windows refuses to touch a file another program has open, usually for a moment only. Try for 2 s."""
    for _ in range(19):
        try:
            return action()
        except PermissionError:
            time.sleep(0.1)
    return action()


class FileOpen(PipelineError, PermissionError):
    """Another program did not let go of a file. Whoever has another way out catches it as a PermissionError; else its
    words reach the user."""

    def __init__(self, name: str):
        self.said = (
            f"Another program, such as a virus scanner or a backup, holds {name} open, so it could not be put in its place. "
            "Close it there, or try again in a moment."
        )
        super().__init__(self.said, "file_open")

    def __str__(self) -> str:
        return self.said


def replace(source: Path, target: Path) -> None:
    try:
        patiently(lambda: os.replace(source, target))
    except PermissionError as error:
        raise FileOpen(target.name) from error


def write_json(path: Path, value: Any) -> None:
    write_atomic(path, json.dumps(value, indent=2, ensure_ascii=False, default=str))


def read_json(path: Path) -> Any:
    return json.loads(patiently(lambda: path.read_text(encoding="utf-8")))


_texts: dict[Path, tuple[tuple, str]] = {}
SETTLED = 3 * 10**9  # nanoseconds; some drives only note the time of a change to within two seconds


def read_kept(path: Path) -> str:
    """The text of a small file that is asked for many times and seldom changes. Drawing one page asks for
    project.toml about ten times per table, which adds up on a drive that is slow to open files.

    The text is kept only once the file has been left alone for a while. Two changes in quick succession could
    otherwise look like one."""
    found = patiently(path.stat)
    mark = (found.st_mtime_ns, found.st_size, found.st_ino)
    known = _texts.get(path)
    if known and known[0] == mark:
        return known[1]
    text = patiently(lambda: path.read_text(encoding="utf-8"))
    if time.time_ns() - found.st_mtime_ns > SETTLED:
        if len(_texts) >= 200:
            _texts.clear()
        _texts[path] = (mark, text)
    return text


@functools.lru_cache(maxsize=8)
def _parsed(manifest: str) -> dict:
    return tomllib.loads(manifest)


def read_lines(path: Path) -> list[str]:
    """Complete lines of a JSON-lines file. A last line cut short by a crash does not count.

    Not `splitlines`, which also breaks at characters that JSON allows inside text."""
    return path.read_text(encoding="utf-8").split("\n")[:-1] if path.exists() else []


def append_line(path: Path, entry: dict) -> None:
    """Add one JSON line, first dropping a line that a crash cut short. Hold a lock around this."""
    with open(path, "ab+") as handle:
        handle.seek(0)
        data = handle.read()
        if data and not data.endswith(b"\n"):
            handle.truncate(data.rfind(b"\n") + 1)
        handle.write(json.dumps(entry, ensure_ascii=False, default=str).encode() + b"\n")
        handle.flush()
        os.fsync(handle.fileno())


NOT_WRITABLE = "The folder {} cannot be written. Check its permissions, or whether the drive is read-only."


def keep_out_of_git(project: Path) -> None:
    """Bring the .gitignore of an older project up to date. Lines that somebody added stay, and a name that one of them
    speaks of, such as `!live/`, is left to them."""
    file = project / ".gitignore"
    with contextlib.suppress(OSError, UnicodeDecodeError):
        text = file.read_text(encoding="utf-8")
        named = {line.strip().strip("!/") for line in text.splitlines()}
        if missing := [line for line in IGNORED if line.strip("/") not in named]:
            write_atomic(file, "\n".join([*text.rstrip().splitlines(), *missing]) + "\n")


def may_write(folder: Path) -> bool:
    """Tried and not asked, because Windows and network drives answer otherwise than they act."""
    try:
        with tempfile.TemporaryFile(dir=folder):
            return True
    except OSError:
        return False


# A folder on the way to a file is a file itself, or the file is a folder.
NO_FOLDER = (errno.ENOTDIR, errno.EEXIST, errno.EISDIR)


def _numbered(error: OSError) -> OSError:
    """An error of Polars, which says its number or its kind only in words, as one of Python."""
    if error.errno is not None:
        return error
    if said := re.search(r"\(os error (\d+)\)(?:: (.*))?", str(error)):
        number = int(said[1])
        if os.name == "nt":  # a number of Windows, which Python translates itself
            return OSError(0, "", said[2], number)
        return OSError(number, os.strerror(number), said[2])
    if isinstance(error, IsADirectoryError):
        place = re.search(r"'(.+)'", str(error))
        return OSError(errno.EISDIR, os.strerror(errno.EISDIR), place[1] if place else str(error))
    return error


def is_in_the_way(error: OSError) -> bool:
    return _numbered(error).errno in NO_FOLDER


def no_place(error: OSError) -> str | None:
    """A sentence for a full disk or a place that cannot be written. None for any other fault."""
    error = _numbered(error)
    if (
        error.errno in (errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC))
        or getattr(error, "winerror", 0) == 112
    ):
        return "The disk is full. Free some space, then do this again."
    if error.errno in (errno.EROFS, errno.EACCES, errno.EPERM):
        where = (
            f"{error.filename} cannot be opened or written."
            if error.filename
            else "A file cannot be written."
        )
        return f"{where} Check the permissions, and whether another program has it open or the drive is read-only."
    if error.errno in NO_FOLDER and error.filename:
        return f"{error.filename} cannot be made or written there, because a file or folder of that name is in the way."
    return None


@contextlib.contextmanager
def file_lock(path: Path, timeout: float = 10.0) -> Iterator[None]:
    """A short lock between processes. Never hold it while computing.

    The file is the lock. Its holder also locks it with the system, which lets go when a program ends or is killed, so
    a file that is left behind can be taken over at once."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            handle = os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR)
            if _lock_byte(handle) is False:  # so slow that another program took it for one left behind
                os.close(handle)
                continue
            os.lseek(handle, 0, os.SEEK_SET)
            os.write(
                handle, _HERE
            )  # last, so that a file with this text is locked for as long as it is in use
            break
        except (FileExistsError, PermissionError):
            with contextlib.suppress(OSError):
                if (handle := _take_over(path)) is not None:
                    break
            if not path.exists() and not may_write(path.parent):
                raise PipelineError(NOT_WRITABLE.format(path.parent), "cannot_write") from None
            if time.monotonic() > deadline:
                raise PipelineError("The project is busy. Try again.", "locked") from None
            time.sleep(0.05)
    try:
        yield
    finally:
        with contextlib.suppress(OSError):
            if os.name != "nt":  # as in `held`
                path.unlink()
        os.close(handle)
        with contextlib.suppress(OSError):
            if os.name == "nt":
                path.unlink()


# Linux inside Windows counts as another computer, because the two do not see each other's locks.
_HERE = f"{os.name} {platform.node()}".encode()


def _lock_byte(handle: int) -> bool | None:
    """Lock a byte far behind the text of an open file, which Windows would let nobody read. None on a drive without
    locks."""
    os.lseek(handle, 4096, os.SEEK_SET)
    try:
        _hold(handle)
        return True
    except (BlockingIOError, PermissionError):
        return False
    except OSError:
        return None


def _take_over(path: Path) -> int | None:
    """The open lock file of a program that was killed. None while its holder may still be at work."""
    handle, ours = os.open(path, os.O_RDWR), False
    try:
        text, age = os.read(handle, 4096), time.time() - os.fstat(handle).st_mtime
        # Without a text, its program was killed between making the file and writing it, or is about to write.
        free = _lock_byte(handle) if text == _HERE or (not text and age > 1) else None
        # A holder that has just finished may have removed the file, and another program may have made a new one.
        same = os.path.samestat(os.fstat(handle), os.stat(path))
        ours = bool(free) and same
        old = same and age > 60
    finally:
        if not ours:
            os.close(handle)
    if ours:
        return handle
    if free is None and old:  # from another computer or an older version, where only time tells
        path.unlink()
    return None


@contextlib.contextmanager
def held(path: Path, message: str) -> Iterator[None]:
    """A lock for as long as a program runs. The system lets go of it when the program ends, also after a crash."""
    while True:
        try:
            handle = path.open("ab")  # open as long as the lock is held
        except PermissionError as error:
            if path.exists() or may_write(path.parent):
                raise PipelineError(message, "locked") from error
            raise PipelineError(NOT_WRITABLE.format(path.parent), "cannot_write") from error
        try:
            _hold(handle.fileno())
        except (BlockingIOError, PermissionError) as error:
            handle.close()
            raise PipelineError(message, "locked") from error
        except OSError:  # a network drive without locks
            break
        with contextlib.suppress(OSError):
            if os.path.samestat(os.fstat(handle.fileno()), os.stat(path)):
                break
        handle.close()  # the one before took its file away just now
    try:
        yield
    finally:
        if os.name != "nt":  # Windows deletes no open file, and elsewhere it has to go before the lock does
            path.unlink(missing_ok=True)
        handle.close()
        with contextlib.suppress(OSError):
            if os.name == "nt":
                path.unlink(missing_ok=True)


def _hold(handle: int) -> None:
    if os.name == "nt":
        import msvcrt

        msvcrt.locking(handle, msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _move_folder(source: Path, target: Path) -> bool:
    """Move a finished folder into place. False when another process took the name first."""
    try:
        replace(source, target)  # refuses a target that has files in it, on every system
        return True
    except OSError:
        if target.exists():
            return False
        raise


def fill_folder(source: Path, target: Path, key: str) -> None:
    """Put a finished folder in place, or give one back the files that were deleted to free disk space.

    `key` is the file whose presence says that the folder is complete, without its ending. It goes last."""
    if target.is_dir() and any(p.stem == key for p in target.iterdir()):
        return
    if not target.exists() and _move_folder(source, target):
        return
    for file in sorted(source.iterdir(), key=lambda p: p.stem == key):
        replace(file, target / file.name)


def slow_drive(folder: Path, mounts: Path = Path("/proc/mounts")) -> bool:
    """Whether a folder is on a Windows drive that Linux inside Windows (WSL) reaches through a slow bridge."""
    if "microsoft" not in platform.release().lower():
        return False
    try:
        lines = [line.split() for line in mounts.read_text(encoding="utf-8").splitlines()]
    except OSError:
        return False
    places = [(Path(place.replace("\\040", " ")), kind) for _, place, kind, *_ in lines]
    found = [(len(place.parts), kind) for place, kind in places if folder.is_relative_to(place)]
    return max(found, default=(0, ""))[1] in ("9p", "drvfs", "virtiofs")


def _projects_below(folder: Path) -> str:
    with contextlib.suppress(OSError):
        if found := sorted(p.parent.name for p in folder.glob("*/project.toml"))[:5]:
            return f" Below it: {', '.join(found)}. Name one with -p."
    return " Make one with: ithax-ml create FOLDER"


class Store:
    """The project folder. `Project` in api terms is built on top of it in __init__.py."""

    sets_aside = False  # whether test rows are set aside anew by themselves after a table gets new rows

    def __init__(self, path: str | Path):
        self.path = Path(path).resolve()
        if not (self.path / "project.toml").is_file():
            raise PipelineError(f"No project found in {self.path}.{_projects_below(self.path)}", "not_found")
        version = self.manifest().get("format_version")
        if version not in READABLE:
            raise PipelineError(
                f"This project uses format {version}; this version of Ithax-ML reads formats up to {max(READABLE)}. "
                "Update the app to open it."
            )

    @classmethod
    def create(cls, path: str | Path, task: str = "analysis", name: str | None = None):
        path = Path(path).resolve()
        name = check_name(name, "project name") if name else fit_name(path.name, "project")
        if task not in TASKS:
            raise PipelineError(f"Unknown task '{task}'. Use one of: {', '.join(TASKS)}.")
        if path.exists() and any(path.iterdir()):
            from .removal import finish

            finish(path, keep_folder=True)  # an earlier project of this name whose deletion was cut off
        if path.exists() and any(path.iterdir()):
            raise PipelineError(f"{path} already exists and is not empty.", "exists")
        for folder in ("data", "splits", "runs", "models", "jobs", "exports", ".tmp"):
            (path / folder).mkdir(parents=True, exist_ok=True)
        manifest = {
            "format_version": FORMATS[STORAGE],
            "revision": 1,
            "name": name,
            "task": task,
            "storage": STORAGE,
            "created": now(),
            "tables": {},
        }
        write_atomic(path / "project.toml", tomli_w.dumps(manifest))
        write_atomic(path / ".gitignore", "\n".join(IGNORED) + "\n")
        store = cls(path)
        store.audit("project created", task=task)
        return store

    # ---- manifest

    def manifest(self) -> dict:
        return copy.deepcopy(self._shared())

    def _shared(self) -> dict:
        """The one in memory, for reading alone: whoever gives a part of it away copies that part. A kind of project
        with settings of its own, such as a draft, replaces this and nothing else."""
        try:
            return _parsed(read_kept(self.path / "project.toml"))
        except tomllib.TOMLDecodeError as error:
            raise PipelineError(f"project.toml cannot be read: {error}") from error

    def update(self, change: Callable[[dict], None], revision: int | None = None) -> dict:
        """Apply a change to project.toml. With `revision`, refuse if someone else saved in between."""
        with file_lock(self.path / ".lock"):
            manifest = self.manifest()
            if revision is not None and revision != manifest["revision"]:
                raise PipelineError("The project changed since you loaded it. Reload and try again.", "stale")
            before = {t["snapshot"] for t in manifest["tables"].values()}
            change(manifest)
            if any(self._newer_types(t, before) for t in manifest["tables"].values()):
                manifest["format_version"] = EXACT_FORMAT
            manifest["revision"] += 1
            write_atomic(self.path / "project.toml", tomli_w.dumps(manifest))
        return manifest

    def _newer_types(self, entry: dict, before: set[str]) -> bool:
        """Whether a table has a type that older versions of the app don't know: chosen by a person, or found when rows
        that are not among those `before` were added."""
        found = {*entry.get("types", {}).values()}
        about = self.path / "data" / entry["snapshot"] / "meta.json"
        if entry["snapshot"] not in before and about.is_file():
            found |= {*read_json(about)["types"].values()}
        return not found <= FIRST_TYPES

    def coming(self, snapshot: str) -> None:
        """Stored rows are put in place next. A `Draft` writes that down first, in case the program is stopped."""

    def table_entry(self, table: str) -> dict:
        tables = self._shared()["tables"]
        if table not in tables:
            known = ", ".join(tables) or "none yet"
            raise PipelineError(f"No table named '{table}'. Tables: {known}.", "not_found")
        return copy.deepcopy(
            tables[table]
        )  # one table alone: a project can have hundreds, and this is asked often

    # ---- immutable folders

    def work_folder(self) -> Path:
        """Where unfinished files lie. A job has a folder of its own, which goes with it when it is stopped."""
        folder, job = self.path / ".tmp", os.environ.get(JOB)
        folder = folder / f"job-{job}" if job and (self.path / "jobs" / job).is_dir() else folder
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    @contextlib.contextmanager
    def new_folder(self, parent: str, name: str | None = None, key: str = "") -> Iterator[Path]:
        """Build a folder out of sight, then move it into place complete. Without a name, number it.

        A named folder needs a `key`, see `fill_folder`."""
        work = self.work_folder() / uuid.uuid4().hex
        work.mkdir(parents=True)
        try:
            yield work
            home = self.path / parent
            home.mkdir(exist_ok=True)
            if name is not None:
                fill_folder(work, home / name, key)
                return
            number = max((int(p.name) for p in home.iterdir() if p.name.isdigit()), default=0) + 1
            while True:
                target = home / f"{number:04d}"
                if target.exists() or not _move_folder(work, target):
                    number += 1
                    continue
                self.last_folder = target.name
                return
        finally:
            shutil.rmtree(work, ignore_errors=True)

    # ---- audit

    def audit(self, event: str, **detail: Any) -> dict:
        """Append an event. Each line carries the hash of the line before it, which reveals later edits."""
        path = self.path / "audit.jsonl"
        if (actor := ACTOR.get()) and not detail.get("by"):
            detail["by"] = actor
        with file_lock(self.path / ".audit.lock"):
            previous = ""
            if lines := read_lines(path):
                previous = hashlib.sha256(lines[-1].encode()).hexdigest()
            entry = {"time": now(), "event": event, **detail, "previous": previous}
            append_line(path, entry)
        return entry

    def audit_log(self) -> list[dict]:
        return [json.loads(line) for line in read_lines(self.path / "audit.jsonl")]

    def audit_intact(self) -> bool:
        """True when no line was changed or removed in the middle. It cannot detect a fully rewritten log."""
        previous = ""
        for line in read_lines(self.path / "audit.jsonl"):
            if json.loads(line)["previous"] != previous:
                return False
            previous = hashlib.sha256(line.encode()).hexdigest()
        return True
