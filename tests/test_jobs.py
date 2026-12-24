"""Jobs run in their own process: they report, fail, stop and never take the app down."""

import time

from lowcodeml.jobs import FINISHED, JobRunner, get_job, list_jobs
from lowcodeml.project import read_json, write_json


def wait(store, job, until=FINISHED, seconds=60) -> dict:
    deadline = time.monotonic() + seconds
    while (now := get_job(store, job["id"]))["state"] not in until:
        assert time.monotonic() < deadline, now
        time.sleep(0.05)
    return now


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
