"""Heavy work runs in its own process: cancelling really stops it, and running out of memory cannot
take the app down. Each job is a folder with request.json and status.json, so it survives a restart."""

from __future__ import annotations

import contextlib
import os
import queue
import subprocess
import sys
import threading
import time
import traceback
import uuid
from pathlib import Path

import psutil

from .folds import MEMORY_LIMIT
from .portable import PipelineError
from .project import Store, now, read_json, write_json

FINISHED = {"succeeded", "failed", "cancelled", "interrupted"}


def job_folder(store: Store, job_id: str) -> Path:
    if not job_id.isalnum() or not (store.path / "jobs" / job_id / "status.json").is_file():
        raise PipelineError(f"Job {job_id} not found.", "not_found")
    return store.path / "jobs" / job_id


def get_job(store: Store, job_id: str) -> dict:
    folder = job_folder(store, job_id)
    return {"id": job_id, **read_json(folder / "request.json"), **read_json(folder / "status.json")}


def list_jobs(store: Store, limit: int = 50) -> list[dict]:
    jobs = [get_job(store, p.name) for p in (store.path / "jobs").iterdir() if (p / "status.json").is_file()]
    jobs.sort(key=lambda j: j["created"], reverse=True)
    return [{k: v for k, v in j.items() if k != "result"} for j in jobs[:limit]]


def busy_elsewhere(store: Store) -> dict | None:
    """A job of this project that is running in another process than this one."""
    for job in list_jobs(store, 10_000):
        elsewhere = job["state"] == "running" and job.get("pid") != os.getpid()
        if elsewhere and _same_process(job.get("pid"), job.get("process_started")):
            return job
    return None


class JobRunner:
    """Runs jobs one after another, because two trainings at once would only slow each other down."""

    def __init__(self, memory_limit_mb: int | None = None):
        # Leave a quarter of the machine free, so the system never has to kill anything itself.
        self.limit = (memory_limit_mb or int(psutil.virtual_memory().total * 0.75 / 2**20)) * 2**20
        self._queue: queue.Queue = queue.Queue()
        self._cancelled: set[str] = set()
        self._running: dict[str, subprocess.Popen] = {}
        threading.Thread(target=self._loop, daemon=True).start()

    def submit(self, store: Store, kind: str, params: dict) -> dict:
        job_id = uuid.uuid4().hex[:12]
        folder = store.path / "jobs" / job_id
        folder.mkdir(parents=True)
        write_json(folder / "request.json", {"kind": kind, "params": params, "created": _precise_now()})
        # The workbench and an assistant can work on one project at once. Each must know whose job is waiting.
        owner = {"owner": os.getpid(), "owner_started": psutil.Process().create_time()}
        write_json(folder / "status.json", {"state": "queued", "stage": "Waiting", "share": None, **owner})
        self._queue.put((store, job_id))
        return get_job(store, job_id)

    def cancel(self, store: Store, job_id: str) -> dict:
        job = get_job(store, job_id)
        if job["state"] in FINISHED:
            return job
        self._cancelled.add(job_id)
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

    def recover(self, store: Store) -> None:
        """After a restart, mark jobs whose process is gone. Those waiting in another running app are left alone."""
        for job in list_jobs(store, 10_000):
            if job["state"] in FINISHED or job["id"] in self._running:
                continue
            waiting = _same_process(job.get("owner"), job.get("owner_started"))
            if not waiting and not _same_process(job.get("pid"), job.get("process_started")):
                _finish(
                    store, job["id"], "interrupted", {"message": "The app closed while this was running."}
                )

    def _loop(self) -> None:
        while True:
            store, job_id = self._queue.get()
            try:
                # Another app may have cancelled it in the project folder.
                if job_id not in self._cancelled and get_job(store, job_id)["state"] not in FINISHED:
                    self._run(store, job_id)
            except Exception as error:  # the queue must keep going whatever one job does
                with contextlib.suppress(Exception):
                    _finish(store, job_id, "failed", {"message": f"The job could not be started: {error}"})

    def _run(self, store: Store, job_id: str) -> None:
        folder = store.path / "jobs" / job_id
        with open(folder / "log.txt", "wb") as log:
            process = subprocess.Popen(
                [sys.executable, "-P", "-m", "lowcodeml.jobs", str(store.path), job_id],
                stdout=log,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                env={**os.environ, MEMORY_LIMIT: str(self.limit)},
            )
        self._running[job_id] = process
        try:
            if job_id in self._cancelled:
                kill_tree(process.pid)
            too_much = self._watch(process)
        finally:
            self._running.pop(job_id, None)
        if job_id in self._cancelled:
            _finish(store, job_id, "cancelled")
        elif too_much:
            limit = f"{self.limit / 2**30:.1f} GB"
            message = f"Stopped: it needed more than the {limit} memory limit. Use fewer columns or rows."
            _finish(store, job_id, "failed", {"message": message, "code": "memory"})
        elif get_job(store, job_id)["state"] not in FINISHED:
            message = f"The process ended unexpectedly (exit code {process.returncode}). See the job log."
            _finish(store, job_id, "failed", {"message": message, "code": "crash"})

    def _watch(self, process: subprocess.Popen) -> bool:
        while True:
            try:
                process.wait(0.2)
                return False
            except subprocess.TimeoutExpired:
                if _memory(process.pid) > self.limit:
                    kill_tree(process.pid)
                    process.wait()
                    return True


def _precise_now() -> str:
    from datetime import UTC, datetime

    return datetime.now(UTC).isoformat(timespec="microseconds")


def _finish(store: Store, job_id: str, state: str, error: dict | None = None) -> None:
    path = store.path / "jobs" / job_id / "status.json"
    status = {**read_json(path), "state": state, "finished": now()}
    if error:
        status["error"] = {"code": "failed", "details": [], **error}
    write_json(path, status)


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


def _tree(pid: int) -> list[psutil.Process]:
    """A process and its children. In a Windows venv the started process is only a launcher for the real one."""
    with contextlib.suppress(psutil.Error):
        parent = psutil.Process(pid)
        return [*parent.children(recursive=True), parent]
    return []


def _memory(pid: int) -> int:
    total = 0
    for process in _tree(pid):
        with contextlib.suppress(psutil.Error):
            total += process.memory_info().rss
    return total


def kill_tree(pid: int) -> None:
    """End a process and all that it started. They are paused first, so that none can start another meanwhile."""
    killed: dict[int, psutil.Process] = {}
    while fresh := [p for p in _tree(pid) if p.pid not in killed]:
        for process in fresh:
            killed[process.pid] = process
            with contextlib.suppress(psutil.Error):
                process.suspend()
    for process in killed.values():
        with contextlib.suppress(psutil.Error):
            process.kill()
    psutil.wait_procs(list(killed.values()), timeout=3)


def work(project: str, job_id: str) -> int:
    """Entry point of the job process."""
    from .actions import run_action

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

    progress("Starting")
    try:
        status |= {
            "state": "succeeded",
            "result": run_action(store, request["kind"], request["params"], progress),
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
    status |= {"finished": now(), "share": None}
    write_json(folder / "status.json", status)
    return 0 if status["state"] == "succeeded" else 1


if __name__ == "__main__":
    sys.exit(work(sys.argv[1], sys.argv[2]))
