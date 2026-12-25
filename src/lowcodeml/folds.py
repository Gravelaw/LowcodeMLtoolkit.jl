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
from collections import deque
from collections.abc import Iterator
from concurrent.futures import FIRST_COMPLETED, BrokenExecutor, wait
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
    path: Path, df: pl.DataFrame, specs: list[dict], folds: int, cores: int, learned: dict, took: list[float]
) -> Iterator[dict]:
    """The result of `portable.fit_fold` for every fold of every trial, in order. `df` holds the rows in `path`.
    `took` gets the seconds of each fold: side by side, the clock on the wall cannot tell them.

    The first fold runs here. Its time and memory tell whether workers are worth starting.
    """
    todo = [(spec, number) for spec in specs for number in range(folds)]
    used = time.process_time()
    first = _fit(df, *todo[0], learned.get(0), took)
    used = time.process_time() - used
    yield first
    left = todo[1:]
    workers = _workers(len(left), took[0], used / max(took[0], 1e-9), cores)
    if workers == 1 or any(_on_gpu(spec) for spec in specs):
        for spec, number in left:
            yield _fit(df, spec, number, learned.get(number), took)
        return
    from joblib.externals.loky import ProcessPoolExecutor

    inner = max(1, cores // workers)
    limits = dict.fromkeys(("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "POLARS_MAX_THREADS"), str(inner))
    slim = [{**spec, "threads": min(inner, spec["threads"])} for spec in specs]
    start = (str(path), df.columns, slim, folds)
    pool, done = ProcessPoolExecutor(workers, env=limits, initializer=_begin, initargs=start), 0
    # Each worker gets its next fold when it has finished one. With a queue of waiting folds, closing the pool
    # early could hang on Windows: it waits until the queue is written, and nobody reads it any more.
    waiting, running, ready = deque(range(1, len(todo))), {}, {}
    try:
        for place in range(1, len(todo)):
            while place not in ready:
                while waiting and len(running) < workers:
                    following = waiting.popleft()
                    running[pool.submit(_in_worker, *divmod(following, folds))] = following
                for job in wait(running, return_when=FIRST_COMPLETED).done:
                    ready[running.pop(job)] = job
            result, seconds = ready.pop(place).result()
            took.append(seconds)
            done += 1
            yield result
    except BrokenExecutor:  # the system stopped a worker, most likely because memory ran out
        ready.clear()
    finally:
        pool.shutdown(wait=True, kill_workers=True)
    for spec, number in left[done:]:  # one at a time needs the least memory
        yield _fit(df, spec, number, learned.get(number), took)


def _fit(df: pl.DataFrame, spec: dict, number: int, state: list[dict] | None, took: list[float]) -> dict:
    clock = time.perf_counter()
    found = core.fit_fold(df, spec, number, state)
    took.append(time.perf_counter() - clock)
    return found


def _workers(left: int, seconds: float, busy: float, cores: int) -> int:
    """How many workers to start for the folds that are left; 1 when they would not pay for their start.

    `seconds` and `busy` say how long the first fold took and how many cores it kept busy."""
    count = min(cores, left, int(_free_memory() // max(psutil.Process().memory_info().rss, 1)))
    if count < 2:
        return 1
    slower = max(1.0, busy / (cores // count))  # a worker has fewer threads than the first fold had
    side_by_side = START_SECONDS + math.ceil(left / count) * seconds * slower
    return count if side_by_side < 0.8 * left * seconds else 1  # every worker also takes memory


def _free_memory() -> float:
    free = 0.6 * psutil.virtual_memory().available
    if limit := os.environ.get(MEMORY_LIMIT):
        free = min(free, 0.9 * int(limit) - psutil.Process().memory_info().rss)
    return free


def _on_gpu(spec: dict) -> bool:
    return any(k.endswith("device") and v != "cpu" for k, v in spec["params"].items())


# ---- in a worker

_given: dict = {}
_learned: dict[int, list[dict]] = {}  # the preparation of a fold is the same for every trial


def _begin(path: str, columns: list[str], specs: list[dict], folds: int) -> None:
    _given.update(rows=pl.read_parquet(path, columns=columns, glob=False), specs=specs, folds=folds)


def _in_worker(trial: int, number: int) -> tuple[dict, float]:
    took: list[float] = []
    found = _fit(_given["rows"], _given["specs"][trial], number, _learned.get(number), took)
    _learned[number] = found["prep"]
    if number < _given["folds"] - 1:  # only the last fold is explained, and a forest is large to send
        found["fitted"] = None
    return found, took[0]
