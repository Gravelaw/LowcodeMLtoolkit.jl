"""Score a growing file or standard input in small batches, using the same code as batch scoring.

Guarantee: at least once from a file to a durable output. After a crash, the last batch may be written
twice; every output row carries `source` and `offset` so a consumer can drop duplicates. Standard input
cannot be replayed, so it is best effort.
"""

from __future__ import annotations

import base64
import json
import os
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple, Protocol

from . import portable as core
from .portable import PipelineError
from .project import read_json, write_json
from .scoring import Scorer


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
        self._first = self._fingerprint()
        if self.checkpoint.is_file():
            saved = read_json(self.checkpoint)
            if saved["first_line"] and saved["first_line"] != self._first:
                raise PipelineError(
                    f"{self.name} was replaced since the last run. Delete the checkpoint to restart."
                )
            self.position = saved["position"]

    def _fingerprint(self) -> str:
        with open(self.path, "rb") as handle:
            line = handle.readline(1 << 20)
        return core.hashlib.sha256(line).hexdigest() if line.endswith(b"\n") else ""

    def poll(self, max_rows: int, max_wait: float) -> list[Record]:
        deadline, records = time.monotonic() + max_wait, []
        if self.path.stat().st_size < self.position:
            raise PipelineError(f"{self.name} became shorter. Scoring stopped so that no row is missed.")
        with open(self.path, "rb") as handle:
            handle.seek(self.position)
            while len(records) < max_rows:
                start = handle.tell()
                line = handle.readline()
                self.unfinished = 0 if line.endswith(b"\n") else len(line)
                if line.endswith(b"\n"):
                    records.append(Record(start, handle.tell(), line.rstrip(b"\r\n")))
                    continue
                handle.seek(start)  # nothing new, or a line that is still being written
                if time.monotonic() >= deadline:
                    break
                time.sleep(min(0.05, max_wait))
        if records:
            self.position = records[-1].next
        return records

    def commit(self, position: int) -> None:
        self._first = self._first or self._fingerprint()
        write_json(self.checkpoint, {"position": position, "first_line": self._first})


class StdinSource:
    """Lines from standard input. They cannot be read again after a crash."""

    name = "stdin"

    def __init__(self) -> None:
        self.ended, self._count = False, 0

    def poll(self, max_rows: int, max_wait: float) -> list[Record]:
        line = sys.stdin.buffer.readline()
        if not line:
            self.ended = True
            return []
        self._count += 1
        return [Record(self._count - 1, self._count, line.rstrip(b"\r\n"))]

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


def score_batch(scorer: Scorer, source: str, batch: list[Record]) -> tuple[list[dict], list[dict]]:
    """Predictions for the good records, and rejected records with the reason and the original bytes."""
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

    def answer(part: list[tuple[Record, dict]]) -> Iterator[dict]:
        rows, _ = scorer.records([row for _, row in part])
        for (record, _), row in zip(part, rows, strict=True):
            yield {"source": source, "offset": record.offset, "model": scorer.sha256[:16], **row}

    if not good:
        return [], rejected
    try:
        return list(answer(good)), rejected
    except MemoryError:
        raise
    except Exception:  # find the bad rows by scoring one at a time
        results = []
        for item in good:
            try:
                results += answer([item])
            except PipelineError as error:
                reject(
                    item[0],
                    f"{error} {'; '.join(d['column'] for d in error.details if 'column' in d)}".strip(),
                )
            except MemoryError:
                raise
            except Exception as error:  # one strange record must not stop the stream for good
                reject(item[0], f"{type(error).__name__}: {error}")
        return results, rejected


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
) -> dict:
    """Write results first, then save the position. The order is what makes the guarantee true.

    `unfinished_bytes` counts a last line without a line end. It is not scored, as it may still be growing.
    """
    if scorer.forecasts:
        raise PipelineError(
            "A forecast needs a whole history, not one row at a time. Use batch scoring or the HTTP service.",
            "usage",
        )
    stop = stop or threading.Event()
    totals = {"scored": 0, "rejected": 0, "batches": 0}
    while not stop.is_set():
        batch = source.poll(max_rows, max_wait if follow else 0)
        if not batch:
            if not follow or getattr(source, "ended", False):
                break
            continue
        good, bad = score_batch(scorer, source.name, batch)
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
    return {**totals, "unfinished_bytes": getattr(source, "unfinished", 0)}
