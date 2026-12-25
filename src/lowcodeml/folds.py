"""Running the folds of a training side by side, in worker processes with few threads each.

One model on many threads wastes much of a processor: the threads wait for each other. Folds and trials do not
depend on each other, so as many as there are cores can run at once. Every fold gives the same numbers in a worker
as here. Threads inside one process are no option: the thread limits of LightGBM and of the matrix library count
for the whole process, so one fold would change them for another.
"""

from __future__ import annotations

import math
import os
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import polars as pl
import psutil

from . import portable as core

START_SECONDS = 5.0 if sys.platform == "win32" else 3.0  # about what it takes until the workers can begin
MEMORY_LIMIT = "LOWCODEML_MEMORY_LIMIT"  # bytes that a background job may use, all its processes together


def usable_cores() -> int:
    """Real cores that this process may use, at most 8. Two threads on one core only get in each other's way."""
    try:
        allowed = len(psutil.Process().cpu_affinity())
    except (AttributeError, psutil.Error):  # macOS has no such setting
        allowed = os.cpu_count() or 1
    return max(1, min(8, allowed, psutil.cpu_count(logical=False) or allowed))


def run_folds(
    path: Path, df: pl.DataFrame, specs: list[dict], folds: int, cores: int, learned: dict
) -> Iterator[dict]:
    """The result of `portable.fit_fold` for every fold of every trial, in order. `df` holds the rows in `path`.

    The first fold runs here. Its time and memory tell whether workers are worth starting.
    """
    todo = [(spec, number) for spec in specs for number in range(folds)]
    clock, used = time.perf_counter(), time.process_time()
    first = core.fit_fold(df, *todo[0], learned.get(0))
    seconds, used = time.perf_counter() - clock, time.process_time() - used
    yield first
    left = todo[1:]
    workers = _workers(len(left), seconds, used / max(seconds, 1e-9), cores)
    if workers == 1 or any(_on_gpu(spec) for spec in specs):
        for spec, number in left:
            yield core.fit_fold(df, spec, number, learned.get(number))
        return
    from joblib.externals.loky import ProcessPoolExecutor

    inner = max(1, cores // workers)
    limits = dict.fromkeys(("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "POLARS_MAX_THREADS"), str(inner))
    pool = ProcessPoolExecutor(workers, env=limits)
    try:
        jobs = [
            pool.submit(_in_worker, str(path), df.columns, {**spec, "threads": inner}, number, folds)
            for spec, number in left
        ]
        jobs.reverse()
        while jobs:  # a finished result is let go of as soon as it is used
            yield jobs.pop().result()
    finally:
        pool.shutdown(wait=True, kill_workers=True)


def _workers(left: int, seconds: float, busy: float, cores: int) -> int:
    """How many workers to start for the folds that are left; 1 when they would not pay for their start.

    `seconds` and `busy` say how long the first fold took and how many cores it kept busy."""
    count = min(cores, left, int(_free_memory() // max(psutil.Process().memory_info().rss, 1)))
    if count < 2:
        return 1
    slower = max(1.0, busy / (cores // count))  # a worker has fewer threads than the first fold had
    side_by_side = START_SECONDS + math.ceil(left / count) * seconds * slower
    return count if side_by_side < left * seconds else 1


def _free_memory() -> float:
    free = 0.6 * psutil.virtual_memory().available
    if limit := os.environ.get(MEMORY_LIMIT):
        free = min(free, 0.9 * int(limit) - psutil.Process().memory_info().rss)
    return free


def _on_gpu(spec: dict) -> bool:
    return any(k.endswith("device") and v != "cpu" for k, v in spec["params"].items())


# ---- in a worker

_rows: dict[str, pl.DataFrame] = {}
_learned: dict[int, list[dict]] = {}  # the preparation of a fold is the same for every trial


def _in_worker(path: str, columns: list[str], spec: dict, number: int, folds: int) -> dict:
    if path not in _rows:
        _rows[path] = pl.read_parquet(path, columns=columns, glob=False)
    found = core.fit_fold(_rows[path], spec, number, _learned.get(number))
    _learned[number] = found["prep"]
    if number < folds - 1:  # only the last fold is explained, and a forest is large to send
        found["fitted"] = None
    return found
