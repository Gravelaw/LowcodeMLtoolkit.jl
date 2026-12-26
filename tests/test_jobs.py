"""Jobs run in their own process: they report, fail, stop and never take the app down."""

import contextlib
import subprocess
import sys
import time

import psutil
import pytest
from conftest import GONE, until

from lowcodeml import jobs
from lowcodeml.folds import usable_cores
from lowcodeml.jobs import FINISHED, JobRunner, _memory, get_job, kill_tree, list_jobs
from lowcodeml.project import read_json, write_json


def wait(store, job, states=FINISHED) -> dict:
    def there():
        now = get_job(store, job["id"])
        return now if now["state"] in states else None

    return until(there, f"job {job['id']} in state {' or '.join(sorted(states))}")


def helpers_of(process) -> list[psutil.Process]:
    """The workers that train folds for this process."""
    found = []
    for child in process.children(recursive=True):
        with contextlib.suppress(psutil.Error):
            if "lowcodeml.folds" in " ".join(child.cmdline()):
                found.append(child)
    return found


def test_result_and_failure(split):
    runner = JobRunner()
    good = runner.submit(split.store, "train", {"model": "logistic"})
    bad = runner.submit(split.store, "train", {"model": "ridge"})
    wrong = runner.submit(split.store, "train", {"modle": "logistic"})
    assert good["state"] == "queued"
    done = wait(split.store, good)
    assert done["state"] == "succeeded"
    assert done["result"]["id"] == split.runs()[0]["id"]
    failed = wait(split.store, bad)
    assert failed["state"] == "failed"
    assert "does not support classification" in failed["error"]["message"]
    assert wait(split.store, wrong)["error"]["code"] == "usage"
    assert [j["id"] for j in list_jobs(split.store)] == [wrong["id"], bad["id"], good["id"]]


def test_cancel_running_and_waiting_jobs(split):
    runner = JobRunner()
    grid = {"n_estimators": [2000 + i for i in range(100)]}
    first = runner.submit(split.store, "train", {"model": "lightgbm", "grid": grid})
    second = runner.submit(split.store, "train", {"model": "logistic"})
    wait(split.store, first, {"running"})
    assert runner.cancel(split.store, second["id"])["state"] == "cancelled"
    assert runner.cancel(split.store, first["id"])["state"] == "cancelled"
    third = runner.submit(split.store, "train", {"model": "logistic"})
    assert wait(split.store, third)["state"] == "succeeded"  # the queue goes on
    assert len(split.runs()) == 1
    assert get_job(split.store, second["id"])["state"] == "cancelled"


def test_an_overview_runs_beside_a_training(split):
    """It does not wait, and it can be cancelled by itself."""
    runner = JobRunner()
    long = {"model": "lightgbm", "grid": {"n_estimators": [2000 + i for i in range(100)]}}
    training = runner.submit(split.store, "train", long)
    wait(split.store, training, {"running"})
    table = next(iter(split.store.manifest()["tables"]))
    done = wait(split.store, runner.submit(split.store, "overview", {"table": table}))
    assert done["state"] == "succeeded" and done["result"]["findings"]
    assert get_job(split.store, training["id"])["state"] == "running"
    runner.cancel(split.store, training["id"])


def test_an_overview_makes_way_when_memory_is_short(split, monkeypatch):
    """It starts again after the training, which is never the one to stop."""
    monkeypatch.setattr(jobs, "BESIDE_MEMORY", 1)
    runner = JobRunner()
    long = {"model": "lightgbm", "grid": {"n_estimators": [2000 + i for i in range(100)]}}
    training = runner.submit(split.store, "train", long)
    wait(split.store, training, {"running"})
    table = next(iter(split.store.manifest()["tables"]))
    small = runner.submit(split.store, "overview", {"table": table})
    deadline = time.monotonic() + 30
    while "memory" not in get_job(split.store, small["id"])["stage"]:
        assert time.monotonic() < deadline
        time.sleep(0.05)
    second = runner.submit(split.store, "overview", {"table": table})
    assert runner.cancel(split.store, second["id"])["state"] == "cancelled"
    assert get_job(split.store, small["id"])["state"] == "queued"
    assert get_job(split.store, training["id"])["state"] == "running"
    runner.cancel(split.store, training["id"])
    assert wait(split.store, small)["state"] == "succeeded"


def test_both_together_stay_below_the_limit(split, monkeypatch):
    """The overview goes as soon as the two need more than the limit, long before the training would be stopped."""
    runner = JobRunner(memory_limit_mb=100)
    part = 60 * 2**20  # each is below the limit and below what an overview may take
    monkeypatch.setattr(jobs, "_memory", lambda pid: part)
    long = {"model": "lightgbm", "grid": {"n_estimators": [2000 + i for i in range(100)]}}
    training = runner.submit(split.store, "train", long)
    wait(split.store, training, {"running"})
    small = runner.submit(split.store, "overview", {"table": next(iter(split.store.manifest()["tables"]))})
    deadline = time.monotonic() + 30
    while "memory" not in get_job(split.store, small["id"])["stage"]:
        assert time.monotonic() < deadline
        time.sleep(0.05)
    assert get_job(split.store, training["id"])["state"] == "running"
    runner.cancel(split.store, training["id"])
    assert wait(split.store, small)["state"] == "succeeded"


def test_memory_limit(split):
    runner = JobRunner(memory_limit_mb=40)
    grid = {"n_estimators": [2000 + i for i in range(100)]}
    job = wait(split.store, runner.submit(split.store, "train", {"model": "lightgbm", "grid": grid}))
    assert job["state"] == "failed"
    assert job["error"]["code"] == "memory"
    assert split.runs() == []


def test_jobs_of_a_closed_app_are_marked(split):
    runner = JobRunner()
    job = runner.submit(split.store, "train", {"model": "baseline"})
    wait(split.store, job)
    path = split.store.path / "jobs" / job["id"] / "status.json"
    write_json(path, {**read_json(path), "state": "running", "process_started": 1.0})
    JobRunner().recover(split.store)
    assert get_job(split.store, job["id"])["state"] == "interrupted"


def test_a_job_that_stops_with_the_app_is_interrupted(split):
    """Ctrl+C reaches the job as well, often before the app has noticed that it is closing."""
    runner = JobRunner()
    grid = {"n_estimators": [2000 + i for i in range(100)]}
    job = runner.submit(split.store, "train", {"model": "lightgbm", "grid": grid})
    job = wait(split.store, job, {"running"})
    main = psutil.Process(job["pid"])
    family = [main, *main.children(recursive=True)]
    main.terminate()
    if (
        sys.platform == "win32"
    ):  # there, ending a process cannot be told from a crash unless the app is closing
        runner.close()
    done = wait(split.store, job)
    assert done["state"] == "interrupted"
    assert "app closed" in done["error"]["message"]
    psutil.wait_procs(family, timeout=GONE)
    # An app that is closing starts nothing more, and what waits is marked at the next start.
    runner.close()
    waiting = runner.submit(split.store, "train", {"model": "baseline"})
    time.sleep(0.5)
    assert get_job(split.store, waiting["id"])["state"] == "queued"


@pytest.mark.parametrize("code", [-2, -15, 0xC000013A])  # the last one: Ctrl+C on Windows
def test_the_ways_a_process_is_told_to_stop(split, monkeypatch, code):
    class Ended:
        pid, returncode = 0, code

        def __init__(self, *args, **options):
            pass

        def wait(self, seconds=None):
            return code

    monkeypatch.setattr(jobs.subprocess, "Popen", Ended)
    job = JobRunner().submit(split.store, "train", {"model": "baseline"})
    assert wait(split.store, job)["state"] == "interrupted"


def test_a_job_from_before_a_restart_can_be_cancelled(split):
    """The process a new runner did not start is stopped too, with its children."""
    code = "import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); time.sleep(60)"
    process = subprocess.Popen([sys.executable, "-c", code])
    children = psutil.Process(process.pid).children
    until(children)
    family = [*children(), psutil.Process(process.pid)]
    folder = split.store.path / "jobs" / "abc"
    folder.mkdir()
    write_json(folder / "request.json", {"kind": "train", "params": {}, "created": "2026"})
    status = {"state": "running", "pid": process.pid, "process_started": family[-1].create_time()}
    write_json(folder / "status.json", status)
    runner = JobRunner()
    runner.recover(split.store)
    assert runner.cancel(split.store, "abc")["state"] == "cancelled"
    assert psutil.wait_procs(family, timeout=GONE)[1] == []


def test_memory_counts_child_processes():
    code = (
        "import subprocess, sys; subprocess.run([sys.executable, '-c', 'x = bytearray(200 << 20); input()'])"
    )
    process = subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE)
    try:
        until(lambda: _memory(process.pid) >= 200 << 20)
    finally:
        kill_tree(process.pid)


def test_cancelling_ends_the_workers_too(split):
    if usable_cores() < 2:
        pytest.skip("one core: there are no workers")
    grid = {"n_estimators": [2000 + i for i in range(100)]}
    job = JobRunner().submit(split.store, "train", {"model": "lightgbm", "grid": grid})
    job = wait(split.store, job, {"running"})
    main = psutil.Process(job["pid"])
    until(lambda: len(helpers_of(main)) >= 2)
    family = [main, *main.children(recursive=True)]
    assert JobRunner().cancel(split.store, job["id"])["state"] == "cancelled"
    assert psutil.wait_procs(family, timeout=GONE)[1] == []


def test_a_job_cancelled_by_another_app_did_not_fail(split, monkeypatch):
    owner, other = JobRunner(), JobRunner()
    job = owner.submit(split.store, "train", {"model": "lightgbm", "grid": {"n_estimators": [5000, 5001]}})
    wait(split.store, job, {"running"})
    finish, seen = jobs._finish, []

    def noted(store, job_id, state, error=None):
        seen.append(state)
        finish(store, job_id, state, error)

    monkeypatch.setattr(jobs, "_finish", noted)
    monkeypatch.setattr(
        jobs, "kill_tree", lambda pid: (kill_tree(pid), time.sleep(0.5))
    )  # the owner sees it first
    assert other.cancel(split.store, job["id"])["state"] == "cancelled"
    until(lambda: len(seen) >= 2)  # the owner writes it down too
    assert set(seen) == {"cancelled"}
    assert get_job(split.store, job["id"])["state"] == "cancelled"


def test_a_job_keeps_the_name_it_was_given_and_links_to_its_run(split):
    """After the page was loaded again, the list still says which training this was."""
    job = JobRunner().submit(split.store, "train", {"model": "baseline"}, "Train first try")
    wait(split.store, job)
    (shown,) = list_jobs(split.store)
    assert (shown["title"], shown["run"]) == ("Train first try", "0001")
    assert "result" not in shown
