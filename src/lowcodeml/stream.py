"""Score a growing file or standard input in small batches, using the same code as batch scoring.

Guarantee: at least once from a file to a durable output. After a crash, the last batch may be written
twice; every output row carries `source` and `offset` so a consumer can drop duplicates. Standard input
cannot be replayed, so it is best effort.
"""

from __future__ import annotations

import base64
import contextlib
import json
import os
import queue
import re
import secrets
import sys
import threading
import time
from collections import Counter
from fnmatch import fnmatch
from pathlib import Path
from typing import TYPE_CHECKING, Any, BinaryIO, NamedTuple, Protocol

from . import portable as core
from .portable import PipelineError
from .project import read_json, write_json
from .scoring import Scorer
from .words import listed

if TYPE_CHECKING:
    from .follow import Follower
    from .watch import Recorder


LOOK_SECONDS = 10  # between two looks for rows that came too late


class Record(NamedTuple):
    offset: int  # where this record starts
    next: int  # where to continue after it
    value: bytes


class Source(Protocol):
    """Implement these two methods to connect another system, such as a Kafka consumer. `mark`, where there is one, goes
    into the prediction ids: another file can have the same name later, and its rows need ids of their own."""

    name: str

    def poll(self, max_rows: int, max_wait: float) -> list[Record]: ...
    def commit(self, position: int) -> None: ...


ADVICE = (
    "Delete the checkpoint to read the new file from its start. Where a new file begins each day, give each a name of its "
    "own, such as events-2025-01-31.jsonl, and read them all with --in 'events-*.jsonl'."
)


class FileSource:
    """Complete lines of a JSONL file that another program appends to."""

    def __init__(
        self, path: str | Path, checkpoint: str | Path, resume: bool = True, advice: str | None = None
    ):
        self.path, self.checkpoint = Path(path), Path(checkpoint)
        self.name = self.path.name
        self.position = 0
        self.mark = _new_mark()
        self.whole = (
            False  # nothing more is written to it, so a last line without its line end is a row as well
        )
        self.unfinished = 0  # bytes of a last line without its line end
        self.advice = ADVICE if advice is None else advice
        self._first, self._file = self._fingerprint()
        if resume and self.checkpoint.is_file():
            saved = read_json(self.checkpoint)
            if saved.get("file", self.name) != self.name:
                raise PipelineError(f"{self.checkpoint} holds the position in another file, {saved['file']}.")
            if saved["first_line"] and saved["first_line"] != self._first:
                raise self._replaced("since the last run")
            self.position = saved["position"]
            self.mark = saved.get("mark", "")  # a stream from before there were marks keeps its ids

    def _replaced(self, when: str) -> PipelineError:
        return PipelineError(f"{self.name} was replaced {when}. {self.advice}")

    def _fingerprint(self) -> tuple[str, tuple[int, int]]:
        if not self.path.is_file():
            raise PipelineError(f"File not found: {self.path}", "not_found")
        with open(self.path, "rb") as handle:
            return self._look(handle)

    @staticmethod
    def _look(handle: BinaryIO) -> tuple[str, tuple[int, int]]:
        """What tells a file from another one that later has its name: its first line, and its number on the drive."""
        handle.seek(0)
        line, facts = handle.readline(1 << 20), os.fstat(handle.fileno())
        return (core.hashlib.sha256(line).hexdigest() if line.endswith(b"\n") else ""), (
            facts.st_dev,
            facts.st_ino,
        )

    def poll(self, max_rows: int, max_wait: float) -> list[Record]:
        deadline, records, sure = time.monotonic() + max_wait, [], 0
        if not self.path.is_file():
            raise PipelineError(f"{self.name} was moved or deleted while it was read. Scoring stopped.")
        with open(self.path, "rb") as handle:
            self._same(handle)
            handle.seek(self.position)
            while len(records) < max_rows:
                start = handle.tell()
                line = handle.readline()
                complete = line.endswith(b"\n") or (self.whole and line)
                self.unfinished = 0 if complete else len(line)
                if complete:
                    records.append(Record(start, handle.tell(), line.rstrip(b"\r\n")))
                    continue
                if self.whole or time.monotonic() >= deadline:
                    break
                time.sleep(min(0.05, max_wait))
                if not self._still(handle, records, sure):
                    break
                sure = len(records)
                handle.seek(start)  # nothing new, or a line that is still being written
            # What was read since the last look may come from a file that was written over this one.
            self._still(handle, records, sure)
        if records:
            self.position = records[-1].next
        return records

    def _same(self, handle: BinaryIO) -> None:
        """Stop when this is not the file that was read so far."""
        first, file = self._look(handle)
        if file != self._file or (self._first and first != self._first):
            raise self._replaced("while it was read, so scoring stopped before the first new row")
        self._first = first
        if os.fstat(handle.fileno()).st_size < self.position:
            raise PipelineError(f"{self.name} became shorter. Scoring stopped so that no row is missed.")

    def _still(self, handle: BinaryIO, records: list[Record], sure: int) -> bool:
        """Whether it still is the same file. If not, only the `sure` rows from before stay, and without any it stops."""
        try:
            self._same(handle)
        except PipelineError:
            del records[sure:]
            if not records:
                raise
            return False
        return True

    def commit(self, position: int, **about: Any) -> None:
        self._first = self._first or self._fingerprint()[0]
        write_json(
            self.checkpoint, {"position": position, "first_line": self._first, "mark": self.mark, **about}
        )


def _new_mark() -> str:
    return f"{secrets.token_hex(4)}:"


def _in_order(name: str) -> tuple:
    """Files in order of name, with numbers by their size: events-9 comes before events-10."""
    return [(int(p), "") if p.isdigit() else (-1, p) for p in re.split(r"([0-9]+)", name)], name


def _rows_after(path: Path, position: int) -> int:
    rows, last = 0, b"\n"
    with open(path, "rb") as handle:
        handle.seek(position)
        while part := handle.read(1 << 20):
            rows, last = rows + part.count(b"\n"), part[-1:]
    return rows + (last != b"\n")


def is_pattern(path: str) -> bool:
    return any(c in path for c in "*?[") and not Path(path).is_file()


class FolderSource:
    """The files of a folder that fit a pattern such as `events-*.jsonl`, one after the other in order of name.

    A file counts as finished when a later one exists. Then it is read to its end, and the next one is begun. Rows that
    come too late, in a finished file or in a new one with an earlier name, are not read. The checkpoint remembers how
    far each finished file was read, so that this is said, also after a restart."""

    def __init__(self, pattern: str | Path, checkpoint: str | Path):
        self.pattern, self.checkpoint = Path(pattern), Path(checkpoint)
        if any(c in str(self.pattern.parent) for c in "*?["):
            raise PipelineError("Only the name of the files can be a pattern, not their folder.", "usage")
        self._told: set[str] = set()
        self._late: dict[str, int] = {}  # rows that came too late, as they were told, per file
        self._looked, self._idle = 0.0, False
        names = self._names()
        if not names:
            raise PipelineError(f"No file fits {self.pattern}.", "not_found")
        at = read_json(self.checkpoint) if self.checkpoint.is_file() else None
        self._done: dict[str, int] = dict((at or {}).get("done", {}))  # how far each finished file was read
        if at is None:
            self._file = self._begin(names[0])
        elif "file" not in at:
            raise PipelineError(f"{self.checkpoint} holds the position in a single file. Choose another one.")
        elif at["file"] in names:
            self._file = self._open(at["file"], resume=True)
        else:
            self._file = self._begin(self._after_gone(at["file"], at["position"]))
        self._look_for_late()

    @property
    def name(self) -> str:
        """The file that the last rows came from."""
        return self._file.name

    @property
    def mark(self) -> str:
        return self._file.mark

    @property
    def unfinished(self) -> int:
        return self._file.unfinished

    def _names(self) -> list[str]:
        found = (p.name for p in self.pattern.parent.glob(self.pattern.name) if p.is_file())
        return sorted(found, key=_in_order)

    def _begin(self, name: str) -> FileSource:
        """A file from its start. What was saved is about the one before it, until rows of this one are written."""
        return self._open(name, resume=False)

    def _open(self, name: str, resume: bool) -> FileSource:
        advice = (
            f"To score the new file, give it {self._name_after(name)}. The stream then goes on with it from its first "
            "row. Do not delete the checkpoint: every file would be scored again."
        )
        return FileSource(self.pattern.parent / name, self.checkpoint, resume, advice)

    def _name_after(self, name: str) -> str:
        """A name for a file that is read right after this one, in words."""
        stem, dot, end = name.partition(".")
        new = f"{stem}_b{dot}{end}"
        fits = fnmatch(new, self.pattern.name) and _in_order(new) > _in_order(name)
        return f"a later name, such as {new}" if fits else "a name that comes later in the order of names"

    def _later(self) -> list[str]:
        names, now_ = self._names(), _in_order(self.name)
        return [n for n in names if _in_order(n) > now_]

    def _after_gone(self, name: str, position: int) -> str:
        """The next file, when the present one was taken away. Nobody knows whether all its rows were read."""
        later = [n for n in self._names() if _in_order(n) > _in_order(name)]
        if not later:
            raise PipelineError(f"{name} was moved or deleted, and no later file exists.", "not_found")
        self._done[name] = position
        self._say(f"{name} is gone. It was read up to byte {position:,}. Goes on with {later[0]}.")
        return later[0]

    def _say(self, words: str) -> None:
        if words not in self._told:
            self._told.add(words)
            print(f"warning: {words}", file=sys.stderr, flush=True)

    def _look_for_late(self) -> None:
        """Rows that come too late are not read. That must not go unnoticed."""
        self._looked = time.monotonic()
        now_ = _in_order(self.name)
        for name in self._names():
            if _in_order(name) >= now_:
                break
            path, position = self.pattern.parent / name, self._done.get(name, 0)
            with contextlib.suppress(FileNotFoundError):  # it was taken away meanwhile
                if path.stat().st_size <= position:
                    continue
                rows = _rows_after(path, position)
                if self._late.get(name) != rows:
                    self._late[name] = rows
                    how = "got more rows" if name in self._done else "came"
                    self._say(
                        f"{name} {how} after a later file had begun. {rows:,} row{'s are' if rows > 1 else ' is'} not "
                        f"scored. To score them, put them in a file whose name comes after {self.name}."
                    )

    def poll(self, max_rows: int, max_wait: float) -> list[Record]:
        """Rows of one file at a time, so that each keeps its place in its own file."""
        while True:
            # First whether there is a later file, then the rest of this one: so no last row is missed.
            later = self._later()
            if later and not self._file.path.is_file():
                self._file = self._begin(self._after_gone(self.name, self._file.position))
                continue
            self._file.whole = bool(later)
            if records := self._file.poll(max_rows, max_wait):
                self._idle = False
                if time.monotonic() - self._looked > LOOK_SECONDS:
                    self._look_for_late()
                return records
            if not later:
                if not self._idle or time.monotonic() - self._looked > LOOK_SECONDS:
                    self._look_for_late()
                self._idle = True
                return []
            self._done[self.name] = self._file.position
            self._file = self._begin(later[0])

    def commit(self, position: int) -> None:
        self._file.commit(position, file=self.name, done=self._done)


class StdinSource:
    """Lines from standard input. They cannot be read again after a crash."""

    name = "stdin"

    def __init__(self, stop: threading.Event | None = None) -> None:
        self.ended, self._count = False, 0
        self.mark = _new_mark()  # the count begins again with each start
        self._stop = stop or threading.Event()
        self._lines: queue.Queue[bytes] = queue.Queue(maxsize=10_000)
        self._reader: threading.Thread | None = None

    def _read(self) -> None:
        try:  # a reader of its own: Python waits at its end for a thread that holds the shared one
            source = open(sys.stdin.fileno(), "rb", closefd=False)  # noqa: SIM115
        except (AttributeError, OSError):
            source = sys.stdin.buffer
        for line in iter(source.readline, b""):
            self._lines.put(line)
        self._lines.put(b"")

    def poll(self, max_rows: int, max_wait: float) -> list[Record]:
        """Everything that is waiting, up to `max_rows`. A lone line is answered at once."""
        if self.ended:
            return []
        if self._reader is None:  # a thread, because Windows cannot ask if a pipe has more to read
            self._reader = threading.Thread(target=self._read, daemon=True)
            self._reader.start()
        records: list[Record] = []
        while len(records) < max_rows and not self._stop.is_set():
            try:
                line = self._lines.get(timeout=0.02 if records else 0.5)
            except queue.Empty:
                if records:
                    break
                continue
            if not line:
                self.ended = True
                break
            self._count += 1
            records.append(Record(self._count - 1, self._count, line.rstrip(b"\r\n")))
        return records

    def commit(self, position: int) -> None:
        """Nothing to remember."""


class JsonlSink:
    """Appends JSON lines and forces them to disk."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.is_file():
            self._drop_torn_line()

    def _drop_torn_line(self) -> None:
        with open(self.path, "rb+") as handle:
            if (first := handle.read(1)) and first != b"{":
                raise PipelineError(
                    f"{self.path} exists already and is no file of scored rows. Choose another name.",
                    "exists",
                )
            end = handle.seek(0, os.SEEK_END)
            while end:
                step = min(4096, end)
                handle.seek(end - step)
                cut = handle.read(step).rfind(b"\n")
                if cut >= 0:
                    handle.truncate(end - step + cut + 1)
                    return
                end -= step
            handle.truncate(0)

    def write(self, rows: list[dict]) -> None:
        if not rows:
            return
        with open(self.path, "ab") as handle:
            handle.write("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows).encode())
            handle.flush()
            os.fsync(handle.fileno())


def score_batch(
    scorer: Scorer,
    source: str,
    batch: list[Record],
    unseen: Counter | None = None,
    recorder: Recorder | None = None,
    from_rows: bool = False,
    mark: str = "",
) -> tuple[list[dict], list[dict]]:
    """Predictions for the good records, and rejected records with the reason and the original bytes.

    `unseen` adds up the values that were never seen in training, by column. A `recorder`
    counts the answered rows as live use of the model. `from_rows` fills blanks from the other rows of the batch."""
    good: list[tuple[Record, dict]] = []
    rejected: list[dict] = []

    def reject(record: Record, reason: str, code: str) -> None:
        raw = base64.b64encode(record.value).decode()
        rejected.append(
            {"source": source, "offset": record.offset, "reason": reason, "code": code, "raw_base64": raw}
        )

    for record in batch:
        if not record.value.strip():
            continue  # an empty line is no row
        try:
            row = json.loads(record.value)
            if not isinstance(row, dict):
                raise ValueError("not an object")
            good.append((record, row))
        except RecursionError:
            reject(record, "not valid JSON: nested too deeply", "not_json")
        except ValueError as error:
            reject(record, f"not valid JSON: {error}", "not_json")

    if not good:
        return [], rejected
    keys = [f"{source}:{mark}{record.offset}" for record, _ in good]
    seen = recorder and (lambda frame, result, at: recorder.add(frame, result, [keys[i] for i in at]))
    done = scorer.each_record(
        [row for _, row in good], unseen_total=unseen, seen=seen, from_rows=from_rows, any_error=True
    )
    for error in done.errors:
        column = error["column"]
        said = f"{column}: {error['message']}" if column else error["message"]
        reject(good[error["row"] - 1][0], said, error["code"])
    rejected.sort(key=lambda one: one["offset"])
    rows = []
    for at, answer in zip(done.places, done.answers, strict=True):
        named = {"prediction_id": keys[at]} if recorder and recorder.needs_keys else {}
        about = {"source": source, "offset": good[at][0].offset, "model": scorer.sha256[:16]}
        # A stream decides itself which rows come together, so a place in a list would mean nothing.
        rows.append({**about, **named, **{k: v for k, v in answer.items() if k != scorer.place}})
    return rows, rejected


OF_STREAM = ("source", "offset", "model", "prediction_id")


def _own_names(scorer: Scorer) -> None:
    """A column of the answer that is called like a field of the stream would take its place."""
    columns = [*core.as_names(scorer.spec.get("id") or []), scorer.spec["target"]]
    if taken := [c for c in columns if c in OF_STREAM]:
        raise PipelineError(
            f"The answers of this model have a column {listed(taken)}, and each line of a stream already has a field of "
            "that name. Rename the column in the table and train again, or use the HTTP service.",
            "usage",
        )


def run_stream(
    scorer: Scorer,
    source: Source,
    out: JsonlSink,
    rejects: JsonlSink,
    *,
    max_rows: int = 500,
    max_wait: float = 1.0,
    follow: bool = True,
    stop: threading.Event | None = None,
    recorder: Recorder | None = None,
    follower: Follower | None = None,
    from_rows: bool = False,
) -> dict:
    """Write results first, then save the position. The order is what makes the guarantee true.

    `unfinished_bytes` counts a last line without a line end. It is not scored, as it may still be growing.
    With a `follower`, each batch is answered by the version that is in production then, and counted as its use.
    `from_rows` fills blanks from the other rows of a batch, so an answer then depends on where a batch ends.
    """
    if scorer.forecasts:
        raise PipelineError(
            "A forecast needs a whole history, not one row at a time. Use batch scoring or the HTTP service.",
            "usage",
        )
    _own_names(scorer)
    if scorer.place:
        print(
            f"note: {scorer.place} is left out, because a stream does not get all rows of a list together. Score a file "
            "for the places.",
            file=sys.stderr,
            flush=True,
        )
    stop = stop or threading.Event()
    totals, unseen = {"scored": 0, "rejected": 0, "batches": 0}, Counter()
    while not stop.is_set():
        batch = source.poll(max_rows, max_wait if follow else 0)
        if follower:
            follower.look()
            if follower.withdrawn:  # the position was saved after the last batch, and this one is not scored
                raise PipelineError(
                    f"{follower.withdrawn} The stream stopped and keeps its position. Start it again later.",
                    "withdrawn",
                )
        if not batch:
            if not follow or getattr(source, "ended", False):
                break
            continue
        if follower:
            scorer, recorder = follower.now.scorer, follower.now.recorder
        good, bad = score_batch(
            scorer, source.name, batch, unseen, recorder, from_rows, getattr(source, "mark", "")
        )
        out.write(good)
        rejects.write(bad)
        source.commit(batch[-1].next)
        totals["scored"] += len(good)
        totals["rejected"] += len(bad)
        totals["batches"] += 1
        seen = totals["scored"] + totals["rejected"]
        if seen >= 200 and totals["rejected"] > seen / 2:
            raise PipelineError(
                f"More than half of the records are rejected ({totals['rejected']:,} of {seen:,})."
            )
    return {
        **totals,
        "unseen_values": dict(
            unseen
        ),  # labels and blanks the model never met, by column, and answers out of reach
        "unfinished_bytes": getattr(source, "unfinished", 0),
    }
