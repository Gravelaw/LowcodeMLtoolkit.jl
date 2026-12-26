"""Score a growing file or standard input in small batches, using the same code as batch scoring.

Guarantee: at least once from a file to a durable output. After a crash, the last batch may be written
twice; every output row carries `source` and `offset` so a consumer can drop duplicates. Standard input
cannot be replayed, so it is best effort.
"""

from __future__ import annotations

import base64
import json
import os
import queue
import sys
import threading
import time
from collections import Counter
from pathlib import Path
from typing import TYPE_CHECKING, BinaryIO, NamedTuple, Protocol

from . import portable as core
from .portable import PipelineError
from .project import read_json, write_json
from .scoring import Scorer

if TYPE_CHECKING:
    from .follow import Follower
    from .watch import Recorder


class Record(NamedTuple):
    offset: int  # where this record starts
    next: int  # where to continue after it
    value: bytes


class Source(Protocol):
    """Implement these two methods to connect another system, such as a Kafka consumer."""

    name: str

    def poll(self, max_rows: int, max_wait: float) -> list[Record]: ...
    def commit(self, position: int) -> None: ...


class FileSource:
    """Complete lines of a JSONL file that another program appends to."""

    def __init__(self, path: str | Path, checkpoint: str | Path):
        self.path, self.checkpoint = Path(path), Path(checkpoint)
        self.name = self.path.name
        self.position = 0
        self.unfinished = 0  # bytes of a last line without its line end
        self._first, self._file = self._fingerprint()
        if self.checkpoint.is_file():
            saved = read_json(self.checkpoint)
            if saved["first_line"] and saved["first_line"] != self._first:
                raise self._replaced("since the last run")
            self.position = saved["position"]

    def _replaced(self, when: str) -> PipelineError:
        return PipelineError(f"{self.name} was replaced {when}. Delete the checkpoint to restart.")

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
                self.unfinished = 0 if line.endswith(b"\n") else len(line)
                if line.endswith(b"\n"):
                    records.append(Record(start, handle.tell(), line.rstrip(b"\r\n")))
                    continue
                if time.monotonic() >= deadline:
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

    def commit(self, position: int) -> None:
        self._first = self._first or self._fingerprint()[0]
        write_json(self.checkpoint, {"position": position, "first_line": self._first})


class StdinSource:
    """Lines from standard input. They cannot be read again after a crash."""

    name = "stdin"

    def __init__(self, stop: threading.Event | None = None) -> None:
        self.ended, self._count = False, 0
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
) -> tuple[list[dict], list[dict]]:
    """Predictions for the good records, and rejected records with the reason and the original bytes.

    `unseen` adds up the values that were never seen in training, by column. A `recorder`
    counts the answered rows as live use of the model. `from_rows` fills blanks from the other rows of the batch."""
    good: list[tuple[Record, dict]] = []
    rejected: list[dict] = []

    def reject(record: Record, reason: str) -> None:
        raw = base64.b64encode(record.value).decode()
        rejected.append({"source": source, "offset": record.offset, "reason": reason, "raw_base64": raw})

    for record in batch:
        try:
            row = json.loads(record.value)
            if not isinstance(row, dict):
                raise ValueError("not an object")
            good.append((record, row))
        except RecursionError:
            reject(record, "not valid JSON: nested too deeply")
        except ValueError as error:
            reject(record, f"not valid JSON: {error}")

    def answer(part: list[tuple[Record, dict]]) -> list[dict]:
        new: Counter = Counter()
        keys = [f"{source}:{record.offset}" for record, _ in part]
        seen = recorder and (lambda frame, result: recorder.add(frame, result, keys))
        rows, _ = scorer.records([row for _, row in part], unseen_total=new, seen=seen, from_rows=from_rows)
        if unseen is not None:
            unseen.update(new)
        named = [{"prediction_id": k} for k in keys] if recorder and recorder.needs_keys else [{}] * len(part)
        return [
            {"source": source, "offset": record.offset, "model": scorer.sha256[:16], **name, **row}
            for (record, _), name, row in zip(part, named, rows, strict=True)
        ]

    def score(part: list[tuple[Record, dict]]) -> list[dict]:
        """One bad row fails its whole batch, so a failed batch is halved until the bad rows stand alone."""
        try:
            return answer(part)
        except MemoryError:
            raise
        except Exception as error:  # one strange record must not stop the stream for good
            if len(part) > 1:
                half = len(part) // 2
                return score(part[:half]) + score(part[half:])
            if isinstance(error, PipelineError):
                columns = "; ".join(d["column"] for d in error.details if "column" in d)
                reject(part[0][0], f"{error} {columns}".strip())
            else:
                reject(part[0][0], f"{type(error).__name__}: {error}")
            return []

    return score(good) if good else [], rejected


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
    stop = stop or threading.Event()
    totals, unseen = {"scored": 0, "rejected": 0, "batches": 0}, Counter()
    while not stop.is_set():
        batch = source.poll(max_rows, max_wait if follow else 0)
        if not batch:
            if not follow or getattr(source, "ended", False):
                break
            continue
        if follower:
            follower.look()
            scorer, recorder = follower.now.scorer, follower.now.recorder
        good, bad = score_batch(scorer, source.name, batch, unseen, recorder, from_rows)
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
