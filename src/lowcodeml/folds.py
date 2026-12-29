"""Running the folds of a training side by side, in worker processes with few threads each.

One model on many threads wastes much of a processor: the threads wait for each other. Folds and trials do not
depend on each other, so as many as there are cores can run at once. Every fold gives the same numbers in a worker
as here. Threads inside one process are no option: the thread limits of LightGBM and of the matrix library count
for the whole process, so one fold would change them for another.
"""

from __future__ import annotations

import contextlib
import importlib
import json
import math
import os
import pickle
import platform
import signal
import subprocess
import sys
import threading
import time
import traceback
from collections import deque
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from pathlib import Path
from queue import SimpleQueue

import polars as pl
import psutil

from . import portable as core
from . import store_files

START_SECONDS = 5.0 if sys.platform == "win32" else 3.0  # about what it takes until the workers can begin
MEMORY_LIMIT = "LOWCODEML_MEMORY_LIMIT"  # bytes that a background job may use, all its processes together


class TimeUpError(Exception):
    """The time that somebody allowed is over."""


class TrialTimeError(core.PipelineError):
    """One trial took longer than a trial may."""


@dataclass
class Limit:
    """How long the folds of a search may take. Work can only be ended in the middle when it is in another process, so
    from the moment that something may be ended, all folds go to workers."""

    over: Callable[[], bool]  # the time for all trials is up
    may_end: Callable[[], bool]  # one trial is finished, so there is something to show for the time
    each: float | None = None  # seconds that the folds of one trial may take, added up
    held: bool = True  # False when a fold had to run here, because no worker fits into the memory
    spent: dict[int, float] = field(default_factory=dict)  # seconds per trial
    ended: set[int] = field(default_factory=set)  # trials that took too long
    measured: tuple[int, int, dict] | None = None  # memory, columns and settings of the first fold

    def spend(self, trial: int, seconds: float) -> None:
        self.spent[trial] = self.spent.get(trial, 0.0) + seconds

    def too_long(self, trial: int, running: float = 0.0) -> bool:
        return self.each is not None and self.spent.get(trial, 0.0) + running > self.each

    def problem(self) -> dict:
        return {"problem": TrialTimeError(f"Stopped after {self.each:g} seconds, the time for one trial.")}


def fitting_threads(model: str) -> int:
    """Threads for one fit at a time. The threads of these two wait for each other at every step, so one other
    busy program on one of the cores doubles their time. They leave it a core."""
    cores = usable_cores()
    return cores - 1 if cores > 2 and model in (*core.BOOSTED, "step_trees") else cores


def usable_cores() -> int:
    """Real cores that this process may use, at most 8. Two threads on one core only get in each other's way."""
    try:
        allowed = len(psutil.Process().cpu_affinity())
    except (AttributeError, psutil.Error):  # macOS has no such setting
        allowed = os.cpu_count() or 1
    return max(1, min(8, allowed, psutil.cpu_count(logical=False) or allowed))


def at_once(most: int = 4) -> int:
    """How many columns to work on at the same time. One in a job that runs beside another one."""
    return min(most, usable_cores(), pl.thread_pool_size())


def stay(trials: int) -> int:
    """How many trials go on after their first fold, when weak trials stop early."""
    return max(3, math.ceil(trials / 3))


def prep_key(spec: dict) -> str:
    """Tells preparations apart. Two trials with the same settings learn the same from the same rows, when their
    models read the columns in the same way and the target is on the same scale."""
    scale = (spec.get("target_scale") or {}).get("scale", "none")
    return json.dumps([core.reads_like(spec["model"]), spec["prep"], scale], sort_keys=True)


def run_folds(
    path: Path,
    df: pl.DataFrame,
    specs: list[dict],
    folds: int,
    cores: int,
    learned: dict,
    took: list[float],
    feed: Callable[[], list[tuple[int, int]]] | None = None,
    ahead: Callable[[], tuple[int, list[dict]]] | None = None,
    forgive: bool = False,
    limit: Limit | None = None,
) -> Iterator[dict]:
    """The result of `portable.fit_fold` for every fold of every trial, in order. `df` holds the rows in `path`.
    `learned` holds what each preparation learned per fold, by `prep_key`, for the folds that run here.
    `took` gets the seconds of each fold: side by side, the clock on the wall cannot tell them.

    With `feed`, the work is not known beforehand: `feed` gives the next (trial, fold) pairs whenever all results so
    far have been used, and nothing when it is over. It may add trials to `specs`. `ahead` says about how many folds
    `feed` will still give, and which trials need the most memory. With `forgive`, a fold that cannot be computed gives
    {"problem": why} instead of ending everything. When the time of a `limit` is over, the workers are stopped in the
    middle of what they do, and this raises `TimeUpError`. A trial that takes too long gives a problem for each fold
    that is left. A fold that runs here is finished first, and `limit.held` says whether that happened.

    The first fold runs here. Its time and memory tell whether workers are worth starting.
    """
    todo = deque() if feed else deque((t, n) for t in range(len(specs)) for n in range(folds))
    tried: set[str] = set()
    alone = full = False

    def seen(trial: int, found: dict) -> None:
        nonlocal full
        if _on_gpu(specs[trial]) and found.get("device") == "cpu":  # one that is full once stays full
            full = True

    def more() -> bool:
        if not todo and feed:
            todo.extend(feed())
        return bool(todo)

    def ready(trial: int) -> dict:
        return _without_gpu(specs[trial]) if full else specs[trial]

    def memory_for(first: dict, coming: list[dict], peak: int, columns: int) -> int:
        return peak + _more_memory([first, *coming], columns, df.height, df.schema)

    while more():
        if limit and limit.over():
            raise TimeUpError
        trial, number = todo[0]
        if limit and limit.may_end():
            if limit.measured and not alone:
                peak, columns, first = limit.measured
                coming = [
                    *(specs[t] for t in dict.fromkeys(t for t, _ in todo)),
                    *(ahead()[1] if ahead else []),
                ]
                room = int(free_memory() // max(memory_for(first, coming, peak, columns), 1))
                workers = 1 if all(_on_gpu(one) for one in [ready(trial), *coming]) else min(cores, room)
                if room >= 1:
                    yield from _side_by_side(
                        path, df, folds, workers, cores, todo, more, ready, took, forgive, limit, seen
                    )
                alone = True
                continue
            if trial in limit.ended or limit.too_long(trial):
                limit.ended.add(trial)
                todo.popleft()
                took.append(0.0)
                yield limit.problem()
                continue
            limit.held = False
        spec, key = ready(trial), prep_key(specs[trial])
        with PeakMemory() as memory:
            used = time.process_time()
            found = _fit(df, spec, number, learned.get(key, {}).get(number), took, forgive)
            used = time.process_time() - used
        todo.popleft()
        if limit:
            limit.spend(trial, took[-1])
        if "problem" in found:
            yield found
            continue
        found["device"] = _device_used(found)
        seen(trial, found)
        workers = 1
        # Another preparation can take much longer than the one before, so each one is asked anew. So is every trial of
        # a search, whose next ones are not known yet. What runs on a graphics card says nothing about the others, and
        # waits for its turn there.
        if not alone and (key not in tried or ahead) and not _on_gpu(spec):
            tried.add(key)
            left, largest = ahead() if ahead else (0, [])
            waiting = [t for t, _ in todo if not _on_gpu(ready(t))]
            largest = [one for one in largest if not _on_gpu(one)]
            coming = [specs[t] for t in dict.fromkeys(waiting)] + largest
            columns = len(core.prep_names(found["prep"]))
            need = memory_for(spec, coming, memory.peak, columns)
            still = left if largest or not left else 0
            workers = _workers(still + len(waiting), took[-1], used / max(took[-1], 1e-9), cores, need)
        if limit and not limit.measured:
            limit.measured = memory.peak, len(core.prep_names(found["prep"])), spec
        yield found
        if workers > 1:
            yield from _side_by_side(
                path, df, folds, workers, cores, todo, more, ready, took, forgive, limit, seen
            )
            # If the workers could not go on, the rest runs here: one at a time needs the least memory.
            alone = True


def _side_by_side(
    path: Path,
    df: pl.DataFrame,
    folds: int,
    workers: int,
    cores: int,
    todo: deque,
    more: Callable[[], bool],
    ready: Callable[[int], dict],
    took: list[float],
    forgive: bool,
    limit: Limit | None = None,
    seen: Callable[[int, dict], None] = lambda trial, found: None,
) -> Iterator[dict]:
    """The results of `todo` from worker processes. What is still in `todo` afterwards has not been done.

    Trials on a graphics card have one worker for all of them, so that no two fits share its memory."""
    inner, helpers, idle = max(1, cores // workers), [], SimpleQueue()
    given = str(path), df.columns, folds, forgive
    lock, busy = threading.Lock(), {}  # which trial each helper works on
    card: SimpleQueue = SimpleQueue()  # the one helper that uses the graphics card
    card.put(None)
    own_card: dict[str, _Helper] = {}

    def one(place: tuple[int, int], home: SimpleQueue = idle) -> tuple[dict, float]:
        trial, number = place
        helper, spec = home.get(), ready(trial)
        with lock:
            if limit and trial in limit.ended:
                home.put(helper)
                return limit.problem(), 0.0
            if helper is None:
                helper = own_card["helper"] = start()
            helper.began, busy[helper] = None, trial
        try:
            found, seconds = helper.ask(({**spec, "threads": min(inner, spec["threads"])}, number))
        except _LostError:
            if helper.ended is None:
                raise
            return limit.problem(), helper.ended
        finally:
            with lock:
                del busy[helper]
                if home is card:
                    card.put(None if helper.ended is not None else helper)
                elif helper.ended is None:
                    idle.put(helper)
        seen(trial, found)
        if limit:
            limit.spend(trial, seconds)
        return found, seconds

    def start() -> _Helper:
        helpers.append(_Helper(inner, given))
        return helpers[-1]

    def begin() -> None:
        idle.put(start())

    def end_slow_trials() -> None:
        """End the workers of trials that took too long, and start others in their place."""
        now, gone = time.monotonic(), 0
        with lock:
            running: dict[int, float] = {}
            for helper, trial in busy.items():
                running[trial] = running.get(trial, 0.0) + (now - helper.began if helper.began else 0.0)
            slow = {trial for trial, seconds in running.items() if limit.too_long(trial, seconds)}
            limit.ended |= slow
            for helper, trial in busy.items():
                if trial in slow:
                    helper.ended = now - helper.began if helper.began else 0.0
                    limit.spend(trial, helper.ended)
                    kill_tree(helper.process.pid)
                    gone += helper is not own_card.get("helper")
        for _ in range(gone):
            begin()

    def hand_out(place: tuple[int, int]) -> Future:
        return cards.submit(one, place, card) if _on_gpu(ready(place[0])) else threads.submit(one, place)

    # These only wait, each for one worker.
    with ThreadPoolExecutor(workers) as threads, ThreadPoolExecutor(1) as cards:
        try:
            for _ in range(workers):
                begin()
            while more():
                asked = deque(hand_out(place) for place in todo)
                while asked:  # a finished result is let go of as soon as it is used
                    while not asked[0].done():
                        wait(list(asked)[:1], timeout=0.1)
                        if _short_of_memory():
                            raise _LostError
                        if limit and limit.over():
                            raise TimeUpError
                        if limit and limit.each and limit.may_end():
                            end_slow_trials()
                    result, seconds = asked.popleft().result()
                    took.append(seconds)
                    todo.popleft()
                    yield result
        except _LostError:
            pass
        finally:
            for pool in (threads, cards):
                pool.shutdown(wait=False, cancel_futures=True)
            for helper in helpers:
                kill_tree(helper.process.pid)
            for pool in (threads, cards):
                pool.shutdown()  # the pipes ended, so nobody waits any longer
            for helper in helpers:
                helper.close()


class _LostError(Exception):
    """The workers can't go on: one is gone, most likely because memory ran out, or memory is about to run out."""


class _Helper:
    """A worker process, with a pipe of its own each way. When it dies, its pipe ends, so nobody waits for it."""

    def __init__(self, threads: int, given: tuple):
        names = ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "POLARS_MAX_THREADS")
        from .passwords import clean_environment  # not needed in a worker

        self.process = subprocess.Popen(
            [sys.executable, "-P", "-m", "lowcodeml.folds"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            env={**clean_environment(), **dict.fromkeys(names, str(threads))},
        )
        self.given: tuple | None = given
        self.began: float | None = None  # when it began with its present fold
        self.ended: float | None = None  # after how many seconds it was ended on purpose

    def ask(self, what: tuple[dict, int]) -> tuple[dict, float]:
        try:
            pickle.dump((self.given, what), self.process.stdin)
            self.process.stdin.flush()
            if self.given:
                pickle.load(self.process.stdout)  # it is up and has read the rows
            self.given = None  # it only has to hear this once
            self.began = time.monotonic()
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


def _fit(
    df: pl.DataFrame,
    spec: dict,
    number: int,
    state: list[dict] | None,
    took: list[float],
    forgive: bool = False,
) -> dict:
    clock = time.perf_counter()
    try:
        found = core.fit_fold(df, spec, number, state)
    except core.PipelineError as error:
        if not forgive:
            raise
        found = {"problem": error}
    took.append(time.perf_counter() - clock)
    return found


def _more_memory(specs: list[dict], columns: int, rows: int, types: pl.Schema | None = None) -> int:
    """Bytes that the largest trial needs beyond the first of these, which made a matrix with `columns` columns.
    With the `types` of the inputs, trials whose preparation makes more columns count as well.

    While a tree grows, every leaf keeps two numbers for each of up to 255 steps of each column. The matrix
    itself is there about three times: whole, for the training rows and inside the model library."""

    def size(spec: dict) -> int:
        leaves = [0]
        for name, value in spec["params"].items():
            if name.endswith("num_leaves"):
                leaves.append(int(value))
            elif name.endswith("max_depth") and spec["model"] in ("xgboost", "catboost"):
                leaves.append(2 ** min(int(value), 30))
        more = _most_columns(spec, types) - _most_columns(specs[0], types) if types else 0
        wide = columns + max(0, more)
        return min(max(leaves), rows) * wide * 255 * 16 + 3 * 8 * rows * wide

    sizes = [size(spec) for spec in specs]
    return max(sizes) - sizes[0]


def _most_columns(spec: dict, types: pl.Schema) -> int:
    """At most this many columns come out of a preparation. Settings for single columns are left out, because
    they are the same for every trial."""
    prep, total = {**core.DEFAULT_PREP, **spec["prep"]}, 0
    for name in spec["features"]:
        if types[name].is_numeric():
            total += max(1, int(prep["bins"]))
        elif types[name].is_temporal():
            total += 8 if prep.get("dates") == "parts" else 1
        else:
            labels = 1 if prep["categories"] == "target" else int(prep["max_categories"])
            words = int(prep.get("piece_columns", 30) if prep["text"] == "pieces" else prep["max_words"])
            total += labels if prep["text"] == "labels" else max(labels, words)
    return total + int(prep["interactions"]) + int(prep["groups"]) + int(prep["unusual"])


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


def _device_used(found: dict) -> str:
    model = found["fitted"]["model"]
    models = [model, *(member["model"] for member in model.get("members", []))]
    used = [m.get("device", {}).get("actual", "cpu") for m in models]
    return next((device for device in used if device != "cpu"), "cpu")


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


def _ends_by_itself(process: psutil.Process) -> bool:
    """A helper that reads from a database ends when its app is gone, and first ends its query on the server."""
    with contextlib.suppress(psutil.Error):
        return "lowcodeml.source_helper" in process.cmdline()
    return False


def kill_tree(pid: int) -> None:
    """End a process and all that it started. They are paused first, so that none can start another meanwhile."""
    _kill(pid, set())


def kill_workers() -> None:
    """End all that this process started, but not itself."""
    _kill(os.getpid(), {os.getpid()})


def _kill(pid: int, spare: set[int]) -> None:
    killed: dict[int, psutil.Process] = {}
    while fresh := [
        p
        for p in tree(pid)
        if p.pid not in killed and p.pid not in spare and (p.pid == pid or not _ends_by_itself(p))
    ]:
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
    signal.signal(
        signal.SIGINT, signal.SIG_IGN
    )  # Ctrl+C is for the process that asks: it may want to finish first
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
    learned: dict[tuple[str, int], list[dict]] = {}  # trials with the same preparation share it
    while True:
        news, (spec, number) = asked.get()
        given, took = news or given, []
        try:
            path, columns, folds, forgive = given
            if rows is None:
                try:
                    rows = store_files.read(Path(path), columns)
                finally:  # with or without rows: whoever asked reads this first, and then the answer
                    pickle.dump(None, out)
                    out.flush()
            key = prep_key(spec), number
            found = _fit(rows, spec, number, learned.get(key), took, forgive)
            if "problem" not in found:
                learned[key] = found["prep"]
                found["device"] = _device_used(found)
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
