"""Freeing disk space: only what no table uses, with a warning for runs, and never the records."""

import os
import subprocess
import sys
import time

import polars as pl
import psutil
import pytest
from conftest import people

import lowcodeml as lc
from lowcodeml import space
from lowcodeml.actions import run_action
from lowcodeml.cli import main
from lowcodeml.portable import PipelineError
from lowcodeml.project import read_json, write_json


def drop(p, table="people"):
    run_action(p.store, "remove_table", {"table": table})


def items(p) -> dict:
    return {i["kind"]: i for i in p.disk_space()["items"]}


def rows_on_disk(p) -> list:
    return [
        f
        for f in p.store.path.rglob("*")
        if f.suffix in (".parquet", ".duckdb", ".csv") and "runs" not in f.parts
    ]


def test_nothing_in_use_is_offered(split):
    split.train("logistic")
    found = split.disk_space()
    assert found["items"] == []
    assert found["can_be_freed"] == 0
    assert found["project"] > 0
    assert found["disk_free"] > 0


def test_a_removed_table_without_runs(project):
    size = sum(f.stat().st_size for f in rows_on_disk(project))
    drop(project)
    item = items(project)["table"]
    assert item["title"] == "people"
    assert item["bytes"] >= size
    assert not item["safe"]  # an import cannot be made again from the project
    assert item["loses"] is None
    result = project.free_space([item["id"]])
    assert result["freed"] == item["bytes"]
    assert rows_on_disk(project) == []
    assert project.disk_space()["items"] == []
    assert project.store.audit_log()[-1]["event"] == "disk space freed"
    assert project.store.audit_intact()


def test_runs_that_need_the_rows(split, csv, tmp_path):
    p = split
    run = p.train("logistic")["id"]
    p.register(run, "churn")
    later = p.train("baseline")["id"]
    before = p.frame("people")
    drop(p)
    item = items(p)["table"]
    assert item["runs"] == [run, later]
    assert item["models"] == ["churn@1"]
    with pytest.raises(PipelineError, match="still needed"):
        p.free_space([item["id"]])
    assert len(rows_on_disk(p)) == 4  # source, view, dev and test
    p.free_space([item["id"]], accept_losses=True)
    assert rows_on_disk(p) == []

    # What stays: scores, comparison, new predictions and the origin.
    assert [r["id"] for r in p.runs()] == [run, later]
    assert p.compare(run, later)["comparable"]
    p.add(people(50, seed=9).write_csv(tmp_path / "new.csv") or tmp_path / "new.csv", "new")
    out = p.store.path / "exports" / "p.csv"
    run_action(p.store, "score", {"source": "new", "model": "churn@1", "name": "p.csv"})
    assert pl.read_csv(out).height == 50
    assert run_action(p.store, "gates", {"name": "churn", "version": 1})
    from lowcodeml.registry import lineage

    assert lineage(p.store, out)["training_data"]["name"] == "people.csv"

    # What stops says why, and a look that cannot happen is not recorded.
    for ask in (
        lambda: p.explain_rows(run),
        lambda: p.slices(run, "city"),
        lambda: p.register(run, "again"),
        lambda: p.export(run),
        lambda: p.final_evaluation(run),
    ):
        with pytest.raises(PipelineError, match=r"import people\.csv again") as caught:
            ask()
        assert caught.value.code == "deleted"
    assert not (p.store.path / "evaluations.json").exists()

    # The same file and split bring everything back.
    p.add(csv)
    p.roles("people", left="target", id="id", branch="ignore", day="ignore")
    p.split("people")
    assert p.frame("people").equals(before)
    assert p.slices(run, "city")["groups"]
    assert p.final_evaluation(run)["rows"] == 80


def test_old_copies_and_splits_can_be_made_again(split):
    p = split
    run = p.train("logistic")["id"]
    p.steps("people", [{"op": "filter", "formula": "income > 10"}])
    p.steps("people", [])  # the copy with the step is left behind
    p.split("people", seed=7)
    found = items(p)
    assert set(found) == {"copies", "split"}
    assert found["copies"]["safe"]
    assert not found["split"]["safe"]
    assert found["split"]["runs"] == [run]
    assert "exported" not in found["split"]["loses"]
    rows = p.frame("people")
    p.free_space(["copies"])
    p.free_space([found["split"]["id"]], accept_losses=True)
    assert p.disk_space()["items"] == []
    assert p.frame("people").equals(rows)
    p.export(run)  # it only needs the import
    with pytest.raises(PipelineError, match="set test rows aside again with the same settings"):
        p.slices(run, "city")
    p.split("people", seed=42)
    assert p.slices(run, "city")["groups"]
    [other] = p.disk_space()["items"]
    assert other["safe"]  # the split with seed 7 has no runs


def test_a_replaced_table_and_a_shared_file(project, csv, tmp_path):
    project.add(csv, "twin")
    drop(project)
    assert project.disk_space()["items"] == []  # the other table uses the same files
    people(100, seed=3).write_csv(tmp_path / "next.csv")
    project.add(tmp_path / "next.csv", "twin")
    assert items(project)["table"]["title"] == "Earlier rows of twin"


def test_groups_need_the_import_but_not_the_split(split):
    split.find_groups("people", 2, features=["age", "income"])
    split.split("people", seed=7)
    assert items(split)["split"]["safe"]
    drop(split)
    assert items(split)["table"]["runs"] == ["0001"]


def test_only_abandoned_files_count_as_unfinished(project):
    folder = project.store.path / ".tmp"
    for name in ("old", "fresh"):
        (folder / name).mkdir(parents=True)
        (folder / name / "source.csv").write_text("x" * 5000)
    past = time.time() - 3 * space.ABANDONED
    os.utime(folder / "old" / "source.csv", (past, past))
    assert project.disk_space()["items"] == []  # the folder itself was touched just now
    os.utime(folder / "old", (past, past))
    assert items(project)["unfinished"]["bytes"] == 5000
    project.free_space(["unfinished"])
    assert [f.name for f in folder.iterdir()] == ["fresh"]


def test_refusals_leave_everything(project, monkeypatch):
    drop(project)
    item = items(project)["table"]["id"]
    with pytest.raises(PipelineError, match="Choose what"):
        project.free_space([])
    with pytest.raises(PipelineError, match="list has changed"):
        project.free_space([item, "data:../../secret"])

    def open_elsewhere(source, target):
        raise PermissionError("in use")

    with monkeypatch.context() as m:
        m.setattr(space, "replace", open_elsewhere)
        with pytest.raises(PipelineError, match="another program has these files open: people"):
            project.free_space([item])
    assert items(project)["table"]["id"] == item
    assert list((project.store.path / ".tmp").glob("trash-*")) == []


def test_waits_for_a_job_of_another_process(project):
    drop(project)
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    job = project.store.path / "jobs" / "abc"
    job.mkdir(parents=True)
    write_json(job / "request.json", {"kind": "train", "params": {}, "created": "2026"})
    started = psutil.Process(other.pid).create_time()
    write_json(job / "status.json", {"state": "running", "pid": other.pid, "process_started": started})
    item = items(project)["table"]["id"]
    try:
        with pytest.raises(PipelineError, match=r"still running .*train"):
            project.free_space([item])
    finally:
        other.kill()
        other.wait()
    assert project.free_space([item])["freed"] > 0
    assert read_json(job / "status.json")["state"] == "running"  # not ours to change


def test_command_line(project, capsys):
    folder = str(project.store.path)
    project.steps("people", [{"op": "filter", "formula": "income > 10"}])
    project.frame("people")
    project.steps("people", [])
    drop_later = lc.open(folder)
    assert main(["space", "-p", folder]) == 0
    assert "Old working copies" in capsys.readouterr().out
    assert main(["space", "--safe", "-p", folder]) == 0
    assert "Freed" in capsys.readouterr().out
    drop(drop_later)
    assert main(["space", "--safe", "-p", folder]) == 0  # an import is never deleted by --safe
    assert "Gone for good" in capsys.readouterr().out
    item = items(project)["table"]["id"]
    assert main(["space", "--delete", item, "-p", folder]) == 0
    assert rows_on_disk(project) == []
