"""Running the folds of a training side by side, in worker processes with few threads each.

One model on many threads wastes much of a processor: the threads wait for each other. Folds and trials do not
depend on each other, so as many as there are cores can run at once. Every fold gives the same numbers in a worker
as here. Threads inside one process are no option: the thread limits of LightGBM and of the matrix library count
for the whole process, so one fold would change them for another.
"""

from __future__ import annotations

import contextlib
import importlib
import math
import os
import pickle
import platform
import subprocess
import sys
import threading
import time
import traceback
from collections import deque
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor, wait
from pathlib import Path
from queue import SimpleQueue

import polars as pl
import psutil

from . import portable as core

START_SECONDS = 5.0 if sys.platform == "win32" else 3.0  # about what it takes until the workers can begin
MEMORY_LIMIT = "LOWCODEML_MEMORY_LIMIT"  # bytes that a background job may use, all its processes together


def fitting_threads(model: str) -> int:
    """Threads for one fit at a time. The threads of these two wait for each other at every step, so one other
    busy program on one of the cores doubles their time. They leave it a core."""
    cores = usable_cores()
    return cores - 1 if cores > 2 and model in ("lightgbm", "xgboost") else cores


def usable_cores() -> int:
    """Real cores that this process may use, at most 8. Two threads on one core only get in each other's way."""
    try:
        allowed = len(psutil.Process().cpu_affinity())
    except (AttributeError, psutil.Error):  # macOS has no such setting
        allowed = os.cpu_count() or 1
    return max(1, min(8, allowed, psutil.cpu_count(logical=False) or allowed))


def stay(trials: int) -> int:
    """How many trials go on after their first fold, when weak trials stop early."""
    return max(3, math.ceil(trials / 3))


def run_folds(
    path: Path,
    df: pl.DataFrame,
    specs: list[dict],
    folds: int,
    cores: int,
    learned: dict,
    took: list[float],
    choose: Callable[[], list[int]] | None = None,
) -> Iterator[dict]:
    """The result of `portable.fit_fold` for every fold of every trial, in order. `df` holds the rows in `path`.
    `took` gets the seconds of each fold: side by side, the clock on the wall cannot tell them.

    With `choose`, the first fold of every trial comes first. Then `choose` names the trials that go on, and
    their other folds follow.

    The first fold runs here. Its time and memory tell whether workers are worth starting.
    """
    trials = range(len(specs))
    todo = deque((t, 0) for t in trials) if choose else deque((t, n) for t in trials for n in range(folds))
    expected = len(todo) + (stay(len(specs)) * (folds - 1) if choose else 0)

    def more() -> bool:
        nonlocal choose
        if not todo and choose:
            todo.extend((t, n) for t in choose() for n in range(1, folds))
            choose = None
        return bool(todo)

    with PeakMemory() as memory:
        used = time.process_time()
        first = _fit(df, specs[0], 0, learned.get(0), took)
        used = time.process_time() - used
    need = memory.peak + _more_memory(specs, len(core.prep_names(first["prep"])), df.height)
    if not _used_gpu(first):
        specs = [_without_gpu(spec) for spec in specs]
    todo.popleft()
    yield first
    workers = _workers(expected - 1, took[0], used / max(took[0], 1e-9), cores, need)
    if workers > 1 and not any(_on_gpu(spec) for spec in specs):
        yield from _side_by_side(path, df, specs, folds, workers, cores, todo, more, took)
    while more():  # one at a time needs the least memory, also when the workers could not go on
        trial, number = todo[0]
        found = _fit(df, specs[trial], number, learned.get(number), took)
        if not _used_gpu(found):  # a graphics card that is full once stays full
            specs = [_without_gpu(spec) for spec in specs]
        todo.popleft()
        yield found


def _side_by_side(
    path: Path,
    df: pl.DataFrame,
    specs: list[dict],
    folds: int,
    workers: int,
    cores: int,
    todo: deque,
    more: Callable[[], bool],
    took: list[float],
) -> Iterator[dict]:
    """The results of `todo` from worker processes. What is still in `todo` afterwards has not been done."""
    inner, helpers, idle = max(1, cores // workers), [], SimpleQueue()
    given = str(path), df.columns, [{**s, "threads": min(inner, s["threads"])} for s in specs], folds

    def one(place: tuple[int, int]) -> tuple[dict, float]:
        helper = idle.get()
        try:
            return helper.ask(place)
        finally:
            idle.put(helper)

    with ThreadPoolExecutor(workers) as threads:  # these only wait, each for one worker
        try:
            for _ in range(workers):
                helpers.append(_Helper(inner, given))
                idle.put(helpers[-1])
            while more():
                asked = deque(threads.submit(one, place) for place in todo)
                while asked:  # a finished result is let go of as soon as it is used
                    while not asked[0].done():
                        wait(list(asked)[:1], timeout=0.1)
                        if _short_of_memory():
                            raise _LostError
                    result, seconds = asked.popleft().result()
                    took.append(seconds)
                    todo.popleft()
                    yield result
        except _LostError:
            pass
        finally:
            threads.shutdown(wait=False, cancel_futures=True)
            for helper in helpers:
                kill_tree(helper.process.pid)
            threads.shutdown()  # the pipes ended, so nobody waits any longer
            for helper in helpers:
                helper.close()


class _LostError(Exception):
    """The workers can't go on: one is gone, most likely because memory ran out, or memory is about to run out."""


class _Helper:
    """A worker process, with a pipe of its own each way. When it dies, its pipe ends, so nobody waits for it."""

    def __init__(self, threads: int, given: tuple):
        names = ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "POLARS_MAX_THREADS")
        self.process = subprocess.Popen(
            [sys.executable, "-P", "-m", "lowcodeml.folds"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            env={**os.environ, **dict.fromkeys(names, str(threads))},
        )
        self.given: tuple | None = given

    def ask(self, what: tuple[int, int]) -> tuple[dict, float]:
        try:
            pickle.dump((self.given, what), self.process.stdin)
            self.process.stdin.flush()
            self.given = None  # it only has to hear this once
            answer = pickle.load(self.process.stdout)
        except (OSError, EOFError, ValueError, pickle.UnpicklingError):
            raise _LostError from None
        if isinstance(answer, Exception):
            raise answer
        return answer

    def close(self) -> None:
        for pipe in (self.process.stdin, self.process.stdout):
            with contextlib.suppress(OSError):  # what it did not read any more
                pipe.close()
        self.process.wait()


def _fit(df: pl.DataFrame, spec: dict, number: int, state: list[dict] | None, took: list[float]) -> dict:
    clock = time.perf_counter()
    found = core.fit_fold(df, spec, number, state)
    took.append(time.perf_counter() - clock)
    return found


def _more_memory(specs: list[dict], columns: int, rows: int) -> int:
    """Bytes that the largest trees of a tuning need beyond those of its first trial.

    While a tree grows, every leaf keeps two numbers for each of up to 255 steps of each column."""

    def counts(spec: dict) -> int:
        leaves = [0]
        for name, value in spec["params"].items():
            if name.endswith("num_leaves"):
                leaves.append(int(value))
            elif name.endswith("max_depth") and spec["model"] == "xgboost":
                leaves.append(2 ** min(int(value), 30))
        return min(max(leaves), rows) * columns * 255 * 16

    sizes = [counts(spec) for spec in specs]
    return max(sizes) - sizes[0]


def _workers(left: int, seconds: float, busy: float, cores: int, need: int) -> int:
    """How many workers to start for the folds that are left; 1 when they would not pay for their start.

    `seconds` and `busy` say how long the first fold took and how many cores it kept busy, and `need` is the
    memory of one worker."""
    count = min(cores, left, int(free_memory() // max(need, 1)))
    if count < 2:
        return 1
    slower = max(1.0, busy / (cores // count))  # a worker has fewer threads than the first fold had
    side_by_side = START_SECONDS + math.ceil(left / count) * seconds * slower
    return count if side_by_side < 0.8 * left * seconds else 1  # every worker also takes memory


def free_memory() -> float:
    """Bytes that may still be used, with room to spare for others."""
    free = 0.6 * psutil.virtual_memory().available
    if limit := os.environ.get(MEMORY_LIMIT):
        free = min(free, 0.9 * int(limit) - psutil.Process().memory_info().rss)
    return free


def _short_of_memory() -> bool:
    """Whether this process and its workers come close to their limit, or the computer to its own."""
    memory = psutil.virtual_memory()
    if memory.available < 0.05 * memory.total:
        return True
    limit = os.environ.get(MEMORY_LIMIT)
    return bool(limit) and sum(_size(p) for p in tree(os.getpid())) > 0.85 * int(limit)


class PeakMemory:
    """Highest memory use while the block runs: this process every 50 ms, and its workers twice a second."""

    def __enter__(self) -> PeakMemory:
        self.peak, self._stop = 0, threading.Event()
        process = psutil.Process()

        def watch() -> None:
            workers, looks = 0, 0
            while True:
                if looks % 10 == 9:
                    workers = sum(_size(p) for p in process.children(recursive=True))
                looks += 1
                self.peak = max(self.peak, process.memory_info().rss + workers)
                if self._stop.wait(0.05):
                    return

        self._thread = threading.Thread(target=watch, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._stop.set()
        self._thread.join()


def _size(process: psutil.Process) -> int:
    try:
        return process.memory_info().rss
    except psutil.Error:  # it has just ended
        return 0


def _on_gpu(spec: dict) -> bool:
    return any(k.endswith("device") and v != "cpu" for k, v in spec["params"].items())


def _used_gpu(found: dict) -> bool:
    model = found["fitted"]["model"]
    models = [model, *(member["model"] for member in model.get("members", []))]
    return any(m.get("device", {}).get("actual", "cpu") != "cpu" for m in models)


def _without_gpu(spec: dict) -> dict:
    """The same work for the processor, when a graphics card was welcome but not there."""
    params = {k: "cpu" if k.endswith("device") and v == "auto" else v for k, v in spec["params"].items()}
    return {**spec, "params": params}


def tree(pid: int) -> list[psutil.Process]:
    """A process and its children. In a Windows venv the started process is only a launcher for the real one."""
    with contextlib.suppress(psutil.Error):
        parent = psutil.Process(pid)
        return [*parent.children(recursive=True), parent]
    return []


def kill_tree(pid: int) -> None:
    """End a process and all that it started. They are paused first, so that none can start another meanwhile."""
    killed: dict[int, psutil.Process] = {}
    while fresh := [p for p in tree(pid) if p.pid not in killed]:
        for process in fresh:
            killed[process.pid] = process
            with contextlib.suppress(psutil.Error):
                process.suspend()
    for process in killed.values():
        with contextlib.suppress(psutil.Error):
            process.kill()
    psutil.wait_procs(list(killed.values()), timeout=3)


# ---- in a worker


def _load_lightgbm() -> None:
    """LightGBM without its wrappers for scikit-learn and pandas, which a worker never uses. They take almost
    a second. Only for a process of our own: elsewhere somebody may want them."""
    if platform.machine().lower() not in ("x86_64", "amd64"):
        return  # some ARM systems need scikit-learn to be loaded first
    unused = [name for name in ("sklearn", "pandas", "dask", "matplotlib") if name not in sys.modules]
    sys.modules.update(dict.fromkeys(unused))  # None makes an import fail at once
    try:
        importlib.import_module("lightgbm")
    finally:
        for name in unused:
            del sys.modules[name]


def _work() -> None:
    """Answer one fold after the other, until the process that asks closes the pipe or ends."""
    source, out, asked = os.fdopen(os.dup(0), "rb"), os.fdopen(os.dup(1), "wb"), SimpleQueue()
    os.dup2(2, 1)  # what a library prints must not end up between the answers
    # On Windows, a library that looks at its standard input would wait for the thread that reads it below.
    os.dup2(os.open(os.devnull, os.O_RDONLY), 0)

    def listen() -> None:
        try:
            while True:
                asked.put(pickle.load(source))
        except (EOFError, OSError, pickle.UnpicklingError):
            os._exit(0)  # the process that asks is gone, so nobody needs the fold that is being fitted

    threading.Thread(target=listen, daemon=True).start()
    _load_lightgbm()
    given = rows = None
    learned: dict[int, list[dict]] = {}  # the preparation of a fold is the same for every trial
    while True:
        news, (trial, number) = asked.get()
        given, took = news or given, []
        try:
            path, columns, specs, folds = given
            if rows is None:
                rows = pl.read_parquet(path, columns=columns, glob=False)
            found = _fit(rows, specs[trial], number, learned.get(number), took)
            learned[number] = found["prep"]
            if number < folds - 1:  # only the last fold is explained, and a forest is large to send
                found["fitted"] = None
            answer = pickle.dumps((found, took[0]), protocol=5)
        except Exception as error:
            if not isinstance(error, core.PipelineError):
                error = RuntimeError(f"{type(error).__name__}: {error}\n{traceback.format_exc()}")
            answer = pickle.dumps(error)
        out.write(answer)
        out.flush()


if __name__ == "__main__":
    _work()
