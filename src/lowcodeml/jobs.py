"""Heavy work runs in its own process: cancelling really stops it, and running out of memory cannot
take the app down. Each job is a folder with request.json and status.json, so it survives a restart."""

from __future__ import annotations

import contextlib
import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import traceback
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path

import psutil

from . import by_place, connections, counted, kept, passwords
from .folds import MEMORY_LIMIT, kill_tree, kill_workers, tree
from .portable import PipelineError
from .project import ACTOR, JOB, Store, now, read_json, write_json

FINISHED = {"succeeded", "failed", "cancelled", "interrupted"}
CLOSED = {"message": "The app closed while this was running."}
# How a process ends that was told to stop, and did not break: SIGHUP, SIGINT and SIGTERM on Linux and macOS, and on
# Windows STATUS_CONTROL_C_EXIT for Ctrl+C and for a closed window.
TOLD_TO_STOP = {-1, -2, -15, 0xC000013A, 0xC000013A - 2**32}
ENOUGH = "enough"  # a file in the folder of a tuning that should end now and keep its best trial
CANCELLED = "cancelled"  # a file in the folder of a job that somebody stopped
BESIDE = {"overview", "look"}  # kinds of jobs that do not wait for a training, but run small beside it
BESIDE_MEMORY = 2 * 2**30
ONE_THREAD = dict.fromkeys(
    ("POLARS_MAX_THREADS", "OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"), "1"
)


def most_memory() -> int:
    """Bytes that heavy work may use, all its processes together. A quarter of the machine stays free, so that the
    system never has to kill anything itself."""
    return int(psutil.virtual_memory().total * 0.75 / 2**20) * 2**20


def _needed_more(limit: int) -> str:
    size = f"{limit / 2**30:.1f} GB"
    return f"Stopped: it needed more than the {size} memory limit. Use fewer columns or rows."


def job_folder(store: Store, job_id: str) -> Path:
    if not job_id.isalnum() or not (store.path / "jobs" / job_id / "status.json").is_file():
        raise PipelineError(f"Job {job_id} not found.", "not_found")
    return store.path / "jobs" / job_id


def get_job(store: Store, job_id: str) -> dict:
    folder = job_folder(store, job_id)
    job = {"id": job_id, **read_json(folder / "request.json"), **read_json(folder / "status.json")}
    # A tuning that ended too early still tells which trials it finished.
    if job["state"] in FINISHED - {"succeeded"} and (found := kept.read(folder / kept.TRIALS)):
        job["kept"] = found
    return job


def list_jobs(store: Store, limit: int = 50) -> list[dict]:
    folder = store.path / "jobs"  # a copy of a project without jobs may lack it, such as one from Git
    places = folder.iterdir() if folder.is_dir() else ()
    jobs = []
    for place in places:
        if (place / "status.json").is_file():
            with contextlib.suppress(
                OSError, ValueError, TypeError, PipelineError
            ):  # half written, or half copied
                job = _short(store, place)
                jobs += [job] if {"created", "state", "kind"} <= job.keys() else []
    jobs.sort(key=lambda j: j["created"], reverse=True)
    return [{**j} for j in jobs[:limit]]


_ENDED: dict[
    str, tuple[tuple, dict]
] = {}  # by folder: when its files were written, and the job without its result


def _short(store: Store, place: Path) -> dict:
    """A job without its result. One that ended is read once, because a page asks for the list several times a second."""
    marks = tuple(
        (s.st_mtime_ns, s.st_size) for s in ((place / n).stat() for n in ("request.json", "status.json"))
    )
    if (known := _ENDED.get(str(place))) and known[0] == marks:
        return known[1]
    job = _brief(get_job(store, place.name))
    if job.get("state") in FINISHED:
        _ENDED[str(place)] = (marks, job)
    return job


def _brief(job: dict) -> dict:
    """A job without its result, but with the run it made, for a link."""
    out = {k: v for k, v in job.items() if k != "result"}
    result = job.get("result")
    if job["kind"] in ("train", "final_evaluation") and isinstance(result, dict):
        out["run"] = result.get("id") or result.get("run")
    return out


def busy_elsewhere(store: Store) -> dict | None:
    """A job of this project that is running in another process than this one."""
    for job in list_jobs(store, 10_000):
        elsewhere = job["state"] == "running" and job.get("pid") != os.getpid()
        if elsewhere and _same_process(job.get("pid"), job.get("process_started")):
            return job
    return None


class JobRunner:
    """Runs jobs one after another, because two trainings at once would only slow each other down.

    An overview of a table has a lane of its own, so it does not wait for a training of an hour. Beside another job it
    gets one thread and little memory. When memory is short it makes way and starts again afterwards, never the other."""

    def __init__(self, memory_limit_mb: int | None = None):
        self.limit = memory_limit_mb * 2**20 if memory_limit_mb else most_memory()
        self._queue: queue.Queue = queue.Queue()
        self._beside: queue.Queue = queue.Queue()
        self._busy = threading.Event()  # the first lane has work
        self._made_way: set[str] = set()
        self._closing = False
        self._cancelled: set[str] = set()
        self._running: dict[str, subprocess.Popen] = {}
        self._small: subprocess.Popen | None = None  # what runs in the second lane
        self._small_job = ""
        threading.Thread(target=self._loop, args=(self._queue,), daemon=True).start()
        threading.Thread(target=self._loop, args=(self._beside,), daemon=True).start()

    def submit(self, store: Store, kind: str, params: dict, title: str | None = None) -> dict:
        job_id = uuid.uuid4().hex[:12]
        folder = store.path / "jobs" / job_id
        folder.mkdir(parents=True)
        named = {"title": title[:200]} if title else {}  # what the person who started it calls it
        named |= {"by": ACTOR.get()} if ACTOR.get() else {}
        write_json(
            folder / "request.json", {"kind": kind, "params": params, "created": _precise_now(), **named}
        )
        # The workbench and an assistant can work on one project at once. Each must know whose job is waiting.
        owner = {"owner": os.getpid(), "owner_started": psutil.Process().create_time()}
        write_json(folder / "status.json", {"state": "queued", "stage": "Waiting", "share": None, **owner})
        (self._beside if kind in BESIDE else self._queue).put((store, job_id))
        return get_job(store, job_id)

    def cancel(self, store: Store, job_id: str) -> dict:
        job = get_job(store, job_id)
        if job["state"] in FINISHED:
            return job
        self._cancelled.add(job_id)
        (job_folder(store, job_id) / CANCELLED).touch()  # also tells another app that waits for this job
        if process := self._running.get(job_id):
            kill_tree(process.pid)
        else:
            if _same_process(job.get("pid"), job.get("process_started")):  # started before the app restarted
                kill_tree(job["pid"])
            _finish(store, job_id, "cancelled")
        deadline = time.monotonic() + 5
        while get_job(store, job_id)["state"] not in FINISHED and time.monotonic() < deadline:
            time.sleep(0.02)
        return get_job(store, job_id)

    def finish(self, store: Store, job_id: str) -> dict:
        """End a tuning after the trials that are going, and keep the best one. Works for any app's job."""
        job = get_job(store, job_id)
        if job["kind"] != "train":
            raise PipelineError("Only a training can be ended early. Cancel this job instead.", "usage")
        if job["state"] not in FINISHED:
            (job_folder(store, job_id) / ENOUGH).touch()
        return job

    def recover(self, store: Store) -> None:
        """After a restart, mark jobs whose process is gone. Those waiting in another running app are left alone."""
        for job in list_jobs(store, 10_000):
            if job["state"] in FINISHED or job["id"] in self._running:
                continue
            waiting = _same_process(job.get("owner"), job.get("owner_started"))
            if not waiting and not _same_process(job.get("pid"), job.get("process_started")):
                _finish(store, job["id"], "interrupted", CLOSED)

    def close(self) -> None:
        """The app is stopping: start nothing more. What waits is marked at the next start."""
        self._closing = True

    def _loop(self, waiting: queue.Queue) -> None:
        small = waiting is self._beside
        while True:
            store, job_id = waiting.get()
            if self._closing:
                return
            try:
                if not small:
                    self._busy.set()
                # Another app may have cancelled it in the project folder.
                while job_id not in self._cancelled and get_job(store, job_id)["state"] not in FINISHED:
                    self._run(store, job_id, small)
                    if job_id not in self._made_way or get_job(store, job_id)["state"] in FINISHED:
                        break
                    self._wait_for_the_other(store, job_id)
            except Exception as error:  # the queue must keep going whatever one job does
                with contextlib.suppress(Exception):
                    _finish(store, job_id, "failed", {"message": f"The job could not be started: {error}"})
            finally:
                if not small and waiting.empty():
                    self._busy.clear()

    def _wait_for_the_other(self, store: Store, job_id: str) -> None:
        """A small job that needed too much memory beside the other one waits until that one is done."""
        path = job_folder(store, job_id) / "status.json"
        kept = {k: v for k, v in read_json(path).items() if k.startswith("owner")}
        stage = "Waiting for memory, until the other job is done"
        write_json(path, {**kept, "state": "queued", "stage": stage, "share": None})
        while self._busy.is_set() and not self._closing and job_id not in self._cancelled:
            if (path.parent / CANCELLED).exists():
                break
            time.sleep(0.2)
        self._made_way.discard(job_id)

    def _run(self, store: Store, job_id: str, small: bool = False) -> None:
        folder = store.path / "jobs" / job_id
        request = read_json(folder / "request.json")
        needed = connections.needed(store, request["kind"], request["params"])
        # Passwords go to the job through its input. They stand in no file, no command line and no environment.
        given = passwords.for_job(needed, connections.load()) if needed else None
        with open(folder / "log.txt", "wb") as log:
            process = subprocess.Popen(
                [sys.executable, "-P", "-m", "lowcodeml.jobs", str(store.path), job_id]
                + (["--input"] if needed else []),
                stdout=log,
                stderr=subprocess.STDOUT,
                stdin=subprocess.PIPE if needed else subprocess.DEVNULL,
                env={
                    **passwords.clean_environment(),
                    MEMORY_LIMIT: str(self.limit),
                    **(ONE_THREAD if small and self._busy.is_set() else {}),
                },
            )
        if needed:
            with contextlib.suppress(OSError):  # it ended already, and says why itself
                process.stdin.write(json.dumps(given).encode() + b"\n")
                process.stdin.close()
        self._running[job_id] = process
        if small:
            self._small, self._small_job = process, job_id
        try:
            if job_id in self._cancelled:
                kill_tree(process.pid)
            too_much = self._watch(process, small)
        finally:
            self._running.pop(job_id, None)
            if small:
                self._small = None
        if job_id in self._cancelled or (folder / CANCELLED).exists():
            _finish(store, job_id, "cancelled")
        elif job_id in self._made_way and get_job(store, job_id)["state"] not in FINISHED:
            return  # it starts again when the other job is done
        elif too_much:
            _finish(store, job_id, "failed", {"message": _needed_more(self.limit), "code": "memory"})
        elif get_job(store, job_id)["state"] in FINISHED:
            _tidy(store, job_id)
        elif self._closing or process.returncode in TOLD_TO_STOP:
            # Ctrl+C reaches the job and the app at once, and the job is often gone first.
            _finish(store, job_id, "interrupted", CLOSED)
        else:
            message = f"The process ended unexpectedly (exit code {process.returncode}). See the job log."
            _finish(store, job_id, "failed", {"message": message, "code": "crash"})

    def _make_way(self) -> None:
        if (small := self._small) and small.poll() is None:
            self._made_way.add(self._small_job)
            kill_tree(small.pid)

    def _watch(self, process: subprocess.Popen, small: bool = False) -> bool:
        """Wait for the end of a job. True when it was stopped because it needed too much memory."""
        while True:
            try:
                process.wait(0.2)
                return False
            except subprocess.TimeoutExpired:
                used = _memory(process.pid)
                if used > self.limit:
                    kill_tree(process.pid)
                    process.wait()
                    return True
                if small:
                    short = self._busy.is_set() and used > BESIDE_MEMORY
                else:
                    other = self._small
                    short = other is not None and used + _memory(other.pid) > self.limit
                if short:
                    self._make_way()


def _precise_now() -> str:
    from datetime import UTC, datetime

    return datetime.now(UTC).isoformat(timespec="microseconds")


def _finish(store: Store, job_id: str, state: str, error: dict | None = None) -> None:
    path = store.path / "jobs" / job_id / "status.json"
    status = {**read_json(path), "state": state, "finished": now()}
    if error:
        status["error"] = {"code": "failed", "details": [], **error}
    write_json(path, status)
    _tidy(store, job_id)


def _tidy(store: Store, job_id: str) -> None:
    """Nothing of a job that ended stays behind: a stopped import would leave a whole copy of its file."""
    shutil.rmtree(store.path / ".tmp" / f"job-{job_id}", ignore_errors=True)


def _same_process(pid: int | None, started: float | None) -> bool:
    try:
        process = psutil.Process(pid) if pid else None
        return (
            process is not None
            and process.status() != psutil.STATUS_ZOMBIE
            and abs(process.create_time() - (started or 0)) < 1
        )
    except psutil.Error:
        return False


def _memory(pid: int) -> int:
    total = 0
    for process in tree(pid):
        with contextlib.suppress(psutil.Error):
            total += process.memory_info().rss
    return total


@contextlib.contextmanager
def limited(tell: Callable[[str], None], code: int) -> Iterator[None]:
    """The limit of a background job, for work in this process, which has no runner to watch it. Work that needs more
    cannot be interrupted, so `tell` gets the reason and then this process ends with `code`, its workers first."""
    before = os.environ.get(MEMORY_LIMIT)
    limit = int(before or most_memory())
    os.environ[MEMORY_LIMIT] = str(limit)  # the work plans with it, and starts fewer workers
    done, telling = threading.Event(), threading.Lock()

    def watch() -> None:
        pause = 0.2
        while not done.wait(pause):
            began = time.perf_counter()
            used = _memory(os.getpid())
            pause = max(0.2, 50 * (time.perf_counter() - began))  # looking takes 2% of a core at most
            if used > limit and telling.acquire(blocking=False):
                try:
                    tell(_needed_more(limit))
                finally:
                    kill_workers()
                    os._exit(code)

    threading.Thread(target=watch, daemon=True).start()
    try:
        yield
    finally:
        done.set()
        telling.acquire()  # never returns once the reason is being told: only one of the two may have the last word
        if before is None:
            os.environ.pop(MEMORY_LIMIT, None)


def work(project: str, job_id: str) -> int:
    """Entry point of the job process."""
    from .actions import run_action

    os.environ[JOB] = job_id  # for its workers too
    store = Store(project)
    folder = job_folder(store, job_id)
    request = read_json(folder / "request.json")
    status = {
        "state": "running",
        "stage": "Starting",
        "share": None,
        "started": now(),
        "pid": os.getpid(),
        "process_started": psutil.Process().create_time(),
    }
    last = 0.0

    def progress(stage: str, share: float | None = None) -> None:
        nonlocal last
        status.update(stage=stage, share=share)
        if share is None or time.monotonic() - last > 0.25:
            last = time.monotonic()
            write_json(folder / "status.json", status)

    progress.enough = (folder / ENOUGH).exists  # asked between trials
    progress.trials = folder / kept.TRIALS  # each finished trial is written there at once
    progress("Starting")
    ACTOR.set(request.get("by"))
    counted.COUNTS.set(counts := [])
    by_place.SEEN.set(seen := [])
    try:
        status |= {
            "state": "succeeded",
            "result": run_action(store, request["kind"], request["params"], progress),
            "counts": counts,
        }
    except PipelineError as error:
        status |= {
            "state": "failed",
            "error": {"message": str(error), "code": error.code, "details": error.details},
        }
    except MemoryError:
        status |= {
            "state": "failed",
            "error": {"message": "Not enough memory.", "code": "memory", "details": []},
        }
    except Exception as error:
        traceback.print_exc()
        message = f"Unexpected problem: {type(error).__name__}: {str(error)[:300]}"
        status |= {"state": "failed", "error": {"message": message, "code": "internal", "details": []}}
    status |= {"finished": now(), "share": None} | ({"seen": seen} if seen else {})
    _tidy(store, job_id)  # before anybody hears that it ended
    write_json(folder / "status.json", status)
    return 0 if status["state"] == "succeeded" else 1


if __name__ == "__main__":
    if "--input" in sys.argv:
        passwords.given(json.loads(sys.stdin.readline() or "{}"))
    sys.exit(work(sys.argv[1], sys.argv[2]))
