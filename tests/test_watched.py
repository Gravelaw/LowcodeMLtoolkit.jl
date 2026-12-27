"""Pipelines that read files and folders again: only when something is new, and all tables at once."""

from __future__ import annotations

import os
import shutil
import time

import polars as pl
import pytest
from conftest import until

import lowcodeml as lc
from lowcodeml import combine, data, pipelines, refresh, schedule
from lowcodeml.portable import PipelineError


def write(folder, name, rows):
    folder.mkdir(exist_ok=True)
    pl.DataFrame(rows, schema=["shop", "amount"], orient="row").write_csv(folder / name)


@pytest.fixture
def folder(tmp_path):
    write(tmp_path / "days", "1.csv", [("a", 1.0), ("b", 2.0)])
    write(tmp_path / "days", "2.csv", [("a", 3.0), ("b", 4.0)])
    return tmp_path / "days"


@pytest.fixture
def store(tmp_path, folder, monkeypatch):
    monkeypatch.setenv("ITHAX_ML_HOME", str(tmp_path / "home"))
    (tmp_path / "shops.csv").write_text("shop,town\na,Oslo\nb,Bergen\n")
    project = lc.create(tmp_path / "p")
    project.add(folder, "days", as_one=True, files="*.csv")
    project.add(tmp_path / "shops.csv", "shops")
    combine.save(project.store, "ready", base="days", tables=["shops"], how="columns", on=[["shop", "shop"]])
    pipelines.save(project.store, "daily", "ready")
    return project.store


def rows(store, table):
    return pl.read_parquet(data.view_path(store, table)).drop("__row")


def test_a_new_file_reaches_the_finished_table(store, folder):
    said = pipelines.status(store, "daily")
    assert [b["way"] for b in said["boxes"]] == ["watched", "watched", "combine"]
    assert "Read the folder days, with its new and changed files, as days" in said["steps"][0]
    assert str(folder) not in " ".join(said["steps"]), "a path can hold a person's name"
    assert pipelines.refresh(store, "daily")["result"] == "nothing new"
    write(folder, "3.csv", [("a", 5.0)])
    (folder / "read me.txt").write_text("not a table")
    done = pipelines.refresh(store, "daily")
    assert done["result"] == "done" and done["rows"]["days"] == [4, 5]
    assert sorted(rows(store, "ready")["amount"]) == [1, 2, 3, 4, 5]
    assert "New: 3.csv" in pipelines.history(store, "daily")[0]["copied"]["days"]["said"]
    assert pipelines.refresh(store, "daily")["result"] == "nothing new"
    assert pipelines.status(store, "daily")["versions"][0]["in_use"]


def test_a_new_time_alone_changes_nothing(store, folder):
    version = pipelines.status(store, "daily")["versions"]
    os.utime(folder / "1.csv", (1, 1))
    old = store.table_entry("days")
    assert pipelines.refresh(store, "daily")["result"] == "nothing new"
    entry = store.table_entry("days")
    assert entry["snapshot"] == old["snapshot"] and entry["place"]["mark"] != old["place"]["mark"]
    found = pipelines.status(store, "daily")["versions"]
    assert found == version and found[0]["in_use"]


def test_a_file_that_is_still_written_waits(store, folder, monkeypatch):
    """By hand it is said, and a schedule tries again. Until then no table changes."""
    path, writing, real = folder / "3.csv", [True], time.sleep

    def sleep(seconds):  # the other program goes on while the app looks, and is done when it comes back
        if seconds != refresh.QUIET:
            writing.clear()
        elif writing:
            with path.open("a") as handle:
                handle.write("a,5.0\n")
        real(0.01)

    monkeypatch.setattr(refresh, "QUIET", 3)
    monkeypatch.setattr(time, "sleep", sleep)
    write(folder, "3.csv", [("a", 5.0)])
    before = store.manifest()["tables"]
    with pytest.raises(PipelineError, match=r"3\.csv is still being written"):
        pipelines.refresh(store, "daily")
    assert store.manifest()["tables"] == before
    assert pipelines.refresh(store, "daily", who="schedule")["result"] == "done"
    assert len(pipelines.history(store, "daily")[0]["tries"]) == 1
    assert rows(store, "days").height == 4 + pl.read_csv(path).height


def test_a_list_that_is_gone_stays_as_it_was_and_a_folder_that_is_gone_stops(store, folder, tmp_path):
    (tmp_path / "shops.csv").unlink()
    write(folder, "3.csv", [("a", 5.0)])
    pipelines.refresh(store, "daily")
    news = pipelines.history(store, "daily")[0]["news"]
    assert rows(store, "ready").height == 5 and "shops.csv" in news[0] and "stay as they were" in news[0]
    before = store.manifest()["tables"]
    shutil.move(folder, tmp_path / "away")
    with pytest.raises(PipelineError, match="folder"):
        pipelines.refresh(store, "daily")
    assert store.manifest()["tables"] == before


def test_a_pipeline_of_one_file_that_is_gone_fails(store, tmp_path):
    pipelines.save(store, "shops", "shops")
    (tmp_path / "shops.csv").unlink()
    with pytest.raises(PipelineError, match=r"shops\.csv"):
        pipelines.refresh(store, "shops")


def test_going_back_and_a_schedule(store, folder):
    write(folder, "3.csv", [("a", 5.0)])
    pipelines.refresh(store, "daily")
    pipelines.back(store, "daily")
    assert rows(store, "ready").height == 4 and pipelines.refresh(store, "daily", who="schedule")
    assert rows(store, "ready").height == 4, "a schedule waits after going back"
    assert pipelines.refresh(store, "daily")["result"] == "done" and rows(store, "ready").height == 5
    assert "--scheduled" in schedule.plan(store, "daily")["text"]


def test_a_table_whose_file_nobody_knows_has_nothing_to_ask(store):
    store.update(lambda m: m["tables"]["shops"].pop("place"))
    assert pipelines.status(store, "daily")["boxes"][1]["way"] == "file"
    with pytest.raises(PipelineError, match="nothing to ask"):
        pipelines.save(store, "shops", "shops")
    assert not pipelines.refreshable(store, "shops") and pipelines.refreshable(store, "ready")


def test_the_browser_reads_files_only_from_approved_folders(store, folder, tmp_path):
    """The command line may add a file from anywhere. The page may not read it again without a yes at the start."""
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from lowcodeml.api import Workspace, create_app

    write(folder, "3.csv", [("a", 5.0)])
    (tmp_path / "work").mkdir()
    shutil.move(store.path, tmp_path / "work" / "p")
    ask = {"kind": "refresh_pipeline", "params": {"name": "ready"}}
    for roots, status in (([], 403), ([folder], 403), ([folder, tmp_path / "lists"], 202)):
        if status == 202:  # the list lies in an approved folder now, too
            (tmp_path / "lists").mkdir()
            shutil.move(tmp_path / "shops.csv", tmp_path / "lists" / "shops.csv")
            moved = lc.Project(tmp_path / "work" / "p").store
            place = {"path": str(tmp_path / "lists" / "shops.csv")}
            moved.update(lambda m, place=place: m["tables"]["shops"]["place"].update(place))
        app = create_app(Workspace(tmp_path / "work", roots), "t0ken", 8765)
        sent = {"Authorization": "Bearer t0ken"}
        with TestClient(app, base_url="http://127.0.0.1:8765", headers=sent) as client:
            answer = client.post("/api/projects/p/jobs", json=ask)
            assert answer.status_code == status, answer.text
            if status == 202:
                job = f"/api/projects/p/jobs/{answer.json()['id']}"
                ended = until(
                    lambda job=job, c=client: (
                        (j := c.get(job).json())["state"] not in ("queued", "running") and j
                    ),
                    "the end of the run",
                )
                assert ended["state"] == "succeeded", ended
    assert rows(moved, "ready").height == 5


NUMBERED = [(n, "ab"[n % 2], float(n)) for n in range(120)]


@pytest.fixture
def aside(tmp_path, monkeypatch):
    """A pipeline from a folder to a finished table, whose test rows were set aside. `write` replaces the rows."""
    from lowcodeml.actions import set_task

    def write(rows, name="1.csv"):
        (tmp_path / "orders").mkdir(exist_ok=True)
        frame = pl.DataFrame(rows, schema=["nr", "shop", "amount"], orient="row")
        frame.write_csv(tmp_path / "orders" / name)

    monkeypatch.setenv("ITHAX_ML_HOME", str(tmp_path / "home"))
    (tmp_path / "shops.csv").write_text("shop,town\na,Oslo\nb,Bergen\n")
    write(NUMBERED)
    project = lc.create(tmp_path / "p", task="regression")
    project.add(tmp_path / "orders", "orders", as_one=True, files="*.csv")
    project.add(tmp_path / "shops.csv", "shops")
    combine.save(
        project.store, "ready", base="orders", tables=["shops"], how="columns", on=[["shop", "shop"]]
    )
    set_task(project.store, "regression")
    data.set_roles(project.store, "ready", {"amount": "target"})
    pipelines.save(project.store, "daily", "ready")
    return project, project.split("ready"), write


def corrected(rows):
    return [(n, s, a + 0.5) for n, s, a in rows]


def test_a_corrected_test_row_is_found_by_its_id(aside):
    project, split, write = aside
    for table in ("orders", "ready"):
        data.set_roles(project.store, table, {"nr": "id"})
    write([*corrected(NUMBERED), (120, "a", 7.0)])
    said = pipelines.refresh(project.store, "daily")
    assert said["result"] == "done" and not said["question"]
    test = pl.read_parquet(project.store.path / "splits" / split["id"] / "test.parquet")
    for table in ("orders", "ready"):
        shown = data.scoped_scan(project.store, table)[0].collect()
        assert shown.height == 121 - test.height and not {*shown["nr"]} & {*test["nr"]}


def test_a_test_row_whose_id_is_gone_is_no_question(aside):
    project, split, write = aside
    for table in ("orders", "ready"):
        data.set_roles(project.store, table, {"nr": "id"})
    test = {
        *pl.read_parquet(project.store.path / "splits" / split["id"] / "test.parquet")["nr"].to_list()[:4]
    }
    write([r for r in corrected(NUMBERED) if r[0] not in test])
    assert not pipelines.refresh(project.store, "daily")["question"]
    assert data.scoped_scan(project.store, "ready")[1]["total"] == 120 - split["rows"]["test"]


def test_an_id_that_is_there_twice_names_no_row(aside):
    project, _, write = aside
    for table in ("orders", "ready"):
        data.set_roles(project.store, table, {"nr": "id"})
    write([*corrected(NUMBERED), (3, "a", 7.0)])
    assert pipelines.refresh(project.store, "daily")["question"]


def test_nothing_learns_from_a_table_with_lost_test_rows_until_a_person_answers(aside):
    project, split, write = aside
    store, of = project.store, split["rows"]["test"]
    write(corrected(NUMBERED))
    said = pipelines.refresh(store, "daily")
    assert said["result"] == "done" and rows(store, "ready")["amount"].min() == 0.5
    assert len(said["question"]) == 2 and f"{of} of the {of} test rows set aside in" in said["question"][0]
    assert "question about the test rows in orders and ready" in said["says"]
    assert pipelines.history(store, "daily")[0]["question"] == said["question"]
    assert pipelines.brief(store)[0]["trouble"] == "question"
    assert pipelines.status(store, "daily")["versions"][0]["in_use"]
    with pytest.raises(PipelineError, match="until a person") as caught:
        project.find_groups("ready", 2)
    assert caught.value.code == "test_rows_unsure"
    # A copy asks the same, and so does the next night.
    project.save_copy("ready", "mine")
    with pytest.raises(PipelineError, match="until a person"):
        project.find_groups("mine", 2)
    write([*corrected(NUMBERED), (120, "a", 7.0)])
    assert pipelines.refresh(store, "daily")["question"]
    # What learned before goes on, and so do charts and the overview, without the target.
    assert not project.store.table_entry(split["table"]).get("unsure")
    assert project.overview("ready")["asleep"]
    with pytest.raises(PipelineError, match="Write why"):
        project.accept_rows("ready", " ")
    project.accept_rows("ready", "prices were rounded")
    assert '"prices were rounded"' in (store.path / "audit.jsonl").read_text()
    project.find_groups("ready", 2)
    project.find_groups("mine", 2)
    found = pipelines.status(store, "daily")
    assert not found["question"] and found["versions"][0]["in_use"]
    assert pipelines.refresh(store, "daily")["result"] == "nothing new"
    with pytest.raises(PipelineError, match="Nothing is asked"):
        project.accept_rows("ready", "again")


def test_the_question_goes_when_the_rows_come_back_or_new_ones_are_set_aside(aside):
    project, _, write = aside
    store = project.store
    write(corrected(NUMBERED))
    assert pipelines.refresh(store, "daily")["question"]
    write([*NUMBERED, (120, "a", 7.0)])
    assert not pipelines.refresh(store, "daily")["question"], "all test rows are there again"
    write(corrected(NUMBERED))
    assert pipelines.refresh(store, "daily")["question"]
    split = project.split("ready")
    assert split["table"] != "ready" and not pipelines.status(store, "daily")["question"]
    project.train("baseline")
