"""Pipelines: a whole chain of tables made again, and switched at once or not at all. Stand-ins answer as databases."""

from __future__ import annotations

import datetime as dt
import json
import os
import random
import subprocess
import sys
import threading
import time

import polars as pl
import pytest
from conftest import PATIENCE, until
from standin import StandIn

import lowcodeml as lc
from lowcodeml import combine, connections, data, pipelines, remote, rules, space, store_files
from lowcodeml.cli import main
from lowcodeml.portable import PipelineError

PASSWORD = "pw"


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("ITHAX_ML_HOME", str(tmp_path / "home"))
    yield
    remote.close_all()


@pytest.fixture
def two():
    """Two servers: orders come from the first and customers from the second."""
    made = StandIn(PASSWORD), StandIn(PASSWORD)
    yield made
    for one in made:
        one.close()


@pytest.fixture
def store(two, tmp_path):
    for name, server in zip(("shop", "crm"), two, strict=True):
        connections.save(server.connection(name=name), PASSWORD)
    project = lc.create(tmp_path / "p")
    project.add("shop:shop.orders", "orders", columns=["id", "day", "amount", "state"])
    project.add("crm:shop.customers", "customers", columns="all")
    project.store.update(
        lambda m: m["tables"]["orders"].update(steps=[{"op": "filter", "formula": "amount > 1"}])
    )
    combine.save(
        project.store, "orders_ready", base="orders", tables=["customers"], how="columns", on=[["id", "id"]]
    )
    return project.store


def rows(store, table):
    return store_files.read(data.view_path(store, table)).drop("__row")


def refused(code):
    return pytest.raises(PipelineError, check=lambda e: e.code == code)


def entries(store):
    return store.manifest()["tables"]


def test_two_servers_become_one_table_as_if_made_by_hand(store, two, tmp_path):
    before = entries(store)
    made = pipelines.save(store, "daily orders", "orders_ready")
    assert [b["table"] for b in made["boxes"]] == ["orders", "customers", "orders_ready"]
    assert any("Copy shop.orders from shop" in s for s in made["steps"])
    assert pipelines.refresh(store, "daily orders")["result"] == "nothing new"
    assert entries(store) == before and pipelines.status(store, "daily orders")["versions"][0]["version"] == 1

    more = pl.DataFrame(
        {"id": [1000], "day": [dt.date(2025, 9, 1)], "amount": [7.5], "state": ["new"], "email": ["x"]}
    )
    two[0].changed = lambda df: pl.concat([df.filter(pl.col("id") != 3), more.cast(df.schema)])
    two[1].changed = lambda df: df.with_columns(name=pl.col("name") + "!")
    said = pipelines.refresh(store, "orders_ready")
    assert said["result"] == "done" and said["rows"]["orders"] == [355, 355]
    # The same by hand, in a project of its own.
    other = lc.create(tmp_path / "hand")
    other.add("shop:shop.orders", "orders", columns=["id", "day", "amount", "state"])
    other.add("crm:shop.customers", "customers", columns="all")
    other.store.update(
        lambda m: m["tables"]["orders"].update(steps=[{"op": "filter", "formula": "amount > 1"}])
    )
    combine.save(
        other.store, "orders_ready", base="orders", tables=["customers"], how="columns", on=[["id", "id"]]
    )
    assert rows(store, "orders_ready").equals(rows(other.store, "orders_ready"))
    assert not data.outdated(store, "orders_ready")
    assert pipelines.refresh(store, "orders_ready")["result"] == "nothing new"
    state = pipelines.status(store, "daily orders")
    assert [v["version"] for v in state["versions"]] == [2, 1] and state["versions"][0]["in_use"]
    assert [r["result"] for r in pipelines.history(store, "daily orders")] == [
        "nothing new",
        "done",
        "nothing new",
    ]


def test_rows_that_break_a_rule_are_not_used(store, two):
    rules.set_rules(store, "orders", [{"column": "amount", "min": 0, "level": "stop"}])
    pipelines.save(store, "daily", "orders_ready", once={"orders": ["id"]})
    before = entries(store)
    two[0].changed = lambda df: df.head(80).with_columns(
        amount=pl.when(pl.col("id") == 5).then(-4.0).otherwise(20.0)
    )
    store.update(lambda m: m["tables"]["orders"].update(steps=[]))
    before = entries(store)
    with refused("rules") as error:
        pipelines.refresh(store, "daily")
    assert "2 of 4 rules are not met" in str(error.value) and "80 rows came, 400 last time" in str(
        error.value
    )
    assert entries(store) == before, "nothing was replaced"
    state = pipelines.status(store, "daily")
    assert [u["table"] for u in state["stopped"]["unmet"]] == ["orders", "orders"]
    broken = next(u for u in state["stopped"]["unmet"] if u.get("rows"))
    seen = pipelines.broken_rows(store, "daily", "orders", broken["number"])
    assert [e["values"] for e in seen["examples"]] == [{"amount": -4.0}]
    assert not [i for i in space.disk_space(store)["items"] if i["kind"] == "table"], (
        "the rows that wait for a decision are not offered for deletion"
    )

    for who in ("schedule", "assistant"):
        with refused("forbidden"):
            pipelines.refresh(store, "daily", who=who, anyway="it is fine")
    with refused("usage"):
        pipelines.refresh(store, "daily", anyway=" ")
    asked = len(two[0].asked)
    with refused("rules") as error:  # the finished table is a check of its own
        pipelines.refresh(store, "daily", anyway="a sale")
    assert "orders_ready" in str(error.value) and "orders:" not in str(error.value)
    assert pipelines.refresh(store, "daily", anyway="a sale")["result"] == "done"
    assert len(two[0].asked) == asked, "these rows, not others"
    assert rows(store, "orders").height == 80
    assert pipelines.history(store, "daily")[0]["reason"] == "a sale"
    assert pipelines.status(store, "daily")["stopped"] is None


def test_a_fix_that_is_changed_during_a_run_stops_the_switch(store, two, monkeypatch):
    pipelines.save(store, "daily", "orders_ready")
    two[0].changed = lambda df: df.head(300)
    real = pipelines._make_again

    def slow(draft, table, progress):
        real(draft, table, progress)
        store.update(lambda m: m["tables"]["customers"].update(steps=[{"op": "filter", "formula": "id > 3"}]))

    monkeypatch.setattr(pipelines, "_make_again", slow)
    with refused("changed"):
        pipelines.refresh(store, "daily")
    assert rows(store, "orders").height == 355 and rows(store, "customers").height == 46
    monkeypatch.setattr(pipelines, "_make_again", real)
    assert pipelines.refresh(store, "daily")["result"] == "done"
    assert rows(store, "orders_ready")["name"].null_count() > 200


def test_one_run_at_a_time(store):
    pipelines.save(store, "daily", "orders_ready")
    with pipelines._alone(store):
        with refused("locked"):
            pipelines.refresh(store, "daily")
        with refused("locked"):
            space.free_space(store, ["data:x"])


def test_going_back_makes_the_schedule_wait(store, two):
    pipelines.save(store, "daily", "orders_ready")
    first = entries(store)
    two[0].changed = lambda df: df.head(390)
    pipelines.refresh(store, "daily")
    state = pipelines.back(store, "daily")
    assert entries(store) == first and state["waits"]
    assert pipelines.refresh(store, "daily", who="schedule")["result"] == "waits" and entries(store) == first
    assert pipelines.refresh(store, "daily")["result"] == "done"
    assert not pipelines.status(store, "daily")["waits"]


def test_old_versions_go_and_what_a_model_needs_stays(store, two):
    pipelines.save(store, "daily", "orders_ready", keep=2)
    first = {e["snapshot"] for e in entries(store).values()}
    seen = []
    for i in range(1, 5):
        two[0].changed = lambda df, i=i: df.head(400 - i)
        pipelines.refresh(store, "daily")
        seen.append(entries(store)["orders"]["snapshot"])
        if i == 1:  # as if a model had been trained on these rows
            (store.path / "splits" / "s").mkdir(parents=True)
            (store.path / "splits" / "s" / "split.json").write_text(
                json.dumps({"id": "s", "snapshot": seen[0]})
            )
    there = [bool(store_files.find(store.path / "data" / s / "source")) for s in seen]
    assert there == [True, False, True, True]
    assert all(bool(store_files.find(store.path / "data" / s / "source")) for s in first), (
        "not made by the pipeline"
    )
    assert all((store.path / "data" / s / "meta.json").is_file() for s in seen)
    assert [v["version"] for v in pipelines.status(store, "daily")["versions"]] == [5, 4]


def test_a_changed_source_is_named(store, two, monkeypatch):
    pipelines.save(store, "daily", "orders_ready")
    before = entries(store)
    real = remote.list_columns

    def other(name, table):
        found = real(name, table)
        if name == "crm":
            found["columns"] = [*found["columns"], {**found["columns"][0], "name": "vat"}]
        else:
            found["columns"] = [c for c in found["columns"] if c["name"] != gone]
        return found

    gone = ""
    monkeypatch.setattr(remote, "list_columns", other)
    assert pipelines.refresh(store, "daily")["result"] == "nothing new"
    assert "new columns: vat" in pipelines.history(store, "daily")[0]["news"][0]
    gone = "amount"
    with refused("column_missing") as error:
        pipelines.refresh(store, "daily")
    assert "no longer has the column amount" in str(error.value) and entries(store) == before


def test_a_schedule_tries_again_but_never_a_wrong_password(store, two, monkeypatch):
    pipelines.save(store, "daily", "orders_ready")
    waited, sleep, me = [], time.sleep, threading.get_ident()

    def wait(seconds):
        if threading.get_ident() != me:  # what closes idle connections waits as ever
            sleep(seconds)
        elif seconds >= 1:
            waited.append(seconds)

    monkeypatch.setattr(pipelines.time, "sleep", wait)
    two[1].said = "Code: 159. DB::Exception: Timeout exceeded"
    with refused("source"):
        pipelines.refresh(store, "daily", who="schedule")
    assert waited == [60, 300, 900]
    waited.clear()
    with refused("source"):
        pipelines.refresh(store, "daily")
    two[1].said, two[1].password = None, "another"
    with refused("password_refused"):
        pipelines.refresh(store, "daily", who="schedule")
    assert waited == []


def test_late_means_that_no_good_run_came(store, two):
    pipelines.save(store, "daily", "orders_ready", expected="1 day")
    assert pipelines.status(store, "daily")["late"]
    pipelines.refresh(store, "daily")
    assert not pipelines.status(store, "daily")["late"]
    with refused("usage"):
        pipelines.save(store, "daily", expected="soon")


def test_all_ways_of_making_a_table_are_repeated(store, two):
    project = lc.open(store.path)
    project.save_query(
        "select state, sum(amount) as total from orders group by state order by state", "totals"
    )
    data.save_copy(store, "orders", "kept", restore=True)
    project.save_query("select k.id, t.total from kept k join totals t using (state)", "end")
    pipelines.save(store, "end")
    two[0].changed = lambda df: df.filter(pl.col("id") % 2 == 0).with_columns(amount=2.0)
    assert pipelines.refresh(store, "end")["result"] == "done"
    assert set(rows(store, "end")["total"]) == set(rows(store, "totals")["total"])
    assert rows(store, "kept").height == 200 and rows(store, "end").height == 200


def test_test_rows_are_set_aside_in_a_copy(store, two):
    from lowcodeml.actions import set_task

    pipelines.save(store, "daily", "orders_ready")
    set_task(store, "regression")
    data.set_roles(store, "orders_ready", {"amount": "target", "id": "id"})
    split = lc.open(store.path).split("orders_ready")
    assert split["table"].startswith("orders_ready ") and "stays as it is" in split["warnings"][0]
    kept = entries(store)[split["table"]]
    two[0].changed = lambda df: df.head(300)
    assert pipelines.refresh(store, "daily")["result"] == "done"
    assert entries(store)[split["table"]] == kept
    assert data.locks(store.manifest()) == {split["table"]: split["id"]}
    many = len(entries(store))
    with pytest.raises(PipelineError):
        lc.open(store.path).split("orders_ready", "group")
    assert len(entries(store)) == many


@pytest.mark.parametrize("way", ["combine", "sql", "copy", "reshape"])
def test_a_run_after_test_rows_were_set_aside_gives_every_row(store, two, tmp_path, way):
    from lowcodeml import reshape
    from lowcodeml.actions import set_task

    def make(project):
        if way == "sql":
            project.save_query("select o.*, c.name from orders o join customers c using (id)", "end")
        elif way == "copy":
            data.save_copy(project.store, "orders_ready", "end")
        elif way == "reshape":
            reshape.save(project.store, "end", "orders", families={"value": ["amount", "id"]})

    project, table = lc.open(store.path), "orders_ready" if way == "combine" else "end"
    make(project)
    pipelines.save(store, "daily", table)
    target = next(c for c in rows(store, table).columns if c in ("amount", "value"))
    set_task(store, "regression")
    data.set_roles(store, table, {target: "target"})
    split = project.split(table)
    more = pl.DataFrame(
        {"id": [1], "day": [dt.date(2025, 9, 1)], "amount": [7.5], "state": ["new"], "email": ["x"]}
    )
    two[0].changed = lambda df: pl.concat([df, more.cast(df.schema)])
    said = pipelines.refresh(store, "daily")

    other = lc.create(tmp_path / "hand")
    other.add("shop:shop.orders", "orders", columns=["id", "day", "amount", "state"])
    other.add("crm:shop.customers", "customers", columns="all")
    fix = {"op": "filter", "formula": "amount > 1"}
    other.store.update(lambda m: m["tables"]["orders"].update(steps=[fix]))
    combine.save(
        other.store, "orders_ready", base="orders", tables=["customers"], how="columns", on=[["id", "id"]]
    )
    make(other)
    now = rows(store, table)
    assert now.equals(rows(other.store, table)) and now.height > split["rows"]["test"] + split["rows"]["dev"]
    seen = data.scoped_scan(store, table)[0].collect().height
    if way == "reshape":  # each row has the number of the row that it came from, and nearly all moved
        assert seen > now.height - 0.1 * split["rows"]["test"] and any(
            "rows of end." in q for q in said["question"]
        )
    else:
        assert seen <= now.height - 0.9 * split["rows"]["test"], "whoever looks round still sees no test rows"
        assert not said["news"] and not said["question"]


def test_from_the_command_line(store, two, capsys):
    where = ["-p", str(store.path)]
    assert main(["pipeline", "make", "orders_ready", "--name", "daily", "--expected", "1 day", *where]) == 0
    assert main(["pipeline", "status", "daily", *where]) == 5
    two[0].changed = lambda df: df.head(390)
    capsys.readouterr()
    assert main(["refresh", "daily", *where]) == 0
    said = capsys.readouterr()
    assert "orders: 346 rows, 355 before" in said.out and "Checking the finished table" in said.err
    assert main(["refresh", "orders_ready", *where]) == main(["pipeline", "status", "daily", *where]) == 0
    two[0].changed = lambda df: df.head(5)
    assert main(["refresh", "daily", "--scheduled", *where]) == 3
    assert main(["refresh", "daily", "--scheduled", "--anyway", "why not", *where]) == 3
    with pipelines._alone(store):
        assert main(["refresh", "daily", *where]) == 8
    assert main(["pipeline", "back", "daily", *where]) == 0
    assert main(["pipeline", "history", "daily", *where]) == main(["pipeline", "show", "daily", *where]) == 0
    assert "Combine orders and customers as orders_ready" in capsys.readouterr().out
    two[1].password = "another"
    assert main(["refresh", "daily", *where]) == 9
    assert main(["pipeline", "remove", "daily", *where]) == 0
    assert "pipelines" not in store.manifest() or not store.manifest()["pipelines"]


def test_a_job_of_the_page_runs_it(store, two):
    from lowcodeml.jobs import FINISHED, JobRunner, get_job

    pipelines.save(store, "daily", "orders_ready")
    two[0].changed = lambda df: df.head(390)
    runner = JobRunner()
    try:
        job = runner.submit(store, "refresh_pipeline", {"name": "daily"})
        done = until(lambda: (j := get_job(store, job["id"]))["state"] in FINISHED and j)
        assert done["state"] == "succeeded", done
        assert done["result"]["rows"]["orders"] == [355, 346]
    finally:
        runner.close()


def test_a_run_clears_away_what_stopped_programs_left(store):
    pipelines.save(store, "daily", "orders_ready")
    for name, touched in (("old", 1), ("new", time.time())):
        (store.path / ".tmp" / name).mkdir(parents=True)
        os.utime(store.path / ".tmp" / name, (touched, touched))
    pipelines.refresh(store, "daily")
    assert [p.name for p in (store.path / ".tmp").iterdir()] == ["new"]


def test_what_has_no_pipeline(store):
    lc.open(store.path).save_query("select 1 as a", "typed")
    with refused("no_pipeline"):
        pipelines.save(store, "typed")
    with refused("not_found"):
        pipelines.refresh(store, "nothing")


RUN = """
import sys, os
from lowcodeml import pipelines, passwords, connections
from lowcodeml.project import Store
passwords.take_environment()
try:
    pipelines.refresh(Store(sys.argv[1]), "daily")
except connections.PipelineError as error:
    print(error, file=sys.stderr)
    sys.exit(3)
"""
CUT = """
import lowcodeml.data
fill = lowcodeml.data.fill_folder
def cut(*args):
    fill(*args)
    os._exit(9)
lowcodeml.data.fill_folder = cut
"""


def test_a_stop_right_after_rows_were_put_in_place_leaves_none_behind(store, two, tmp_path, monkeypatch):
    """The program ends before the list of tables says that there are new rows. The next run deletes them."""
    for name in ("shop", "crm"):
        monkeypatch.setenv(f"ITHAX_ML_PASSWORD_FILE_{name.upper()}", str(tmp_path / "pw"))
    (tmp_path / "pw").write_text(PASSWORD)
    pipelines.save(store, "daily", "orders_ready")
    before, was = {p.name for p in (store.path / "data").iterdir()}, entries(store)
    two[0].changed = two[1].changed = lambda df: df.head(390 if df.height > 60 else 35)
    code = RUN.replace("passwords.take_environment()", f"passwords.take_environment(){CUT}")
    run = subprocess.run([sys.executable, "-c", code, str(store.path)], capture_output=True, text=True)
    assert run.returncode == 9, run.stderr
    (left,) = {p.name for p in (store.path / "data").iterdir()} - before
    assert entries(store) == was and list((store.path / "data" / left).glob("source.*"))
    two[0].changed = two[1].changed = lambda df: df.head(380 if df.height > 60 else 30)
    assert pipelines.refresh(store, "daily")["result"] == "done"

    def gone():  # Windows may hold a file for a moment, then the run after this one deletes it
        if not list((store.path / "data" / left).glob("source.*")):
            return True
        pipelines.refresh(store, "daily")

    until(gone)


STOPS = int(os.environ.get("ITHAX_ML_TEST_STOPS", 20))


def test_a_stop_at_any_moment_leaves_all_old_or_all_new(store, two, tmp_path):
    """The full number, 200, was run by hand; see the pull request. Here some, so that the checks stay short."""
    for name in ("shop", "crm"):
        os.environ[f"ITHAX_ML_PASSWORD_FILE_{name.upper()}"] = str(tmp_path / "pw")
    (tmp_path / "pw").write_text(PASSWORD)
    try:
        pipelines.save(store, "daily", "orders_ready")
        chance, sizes = random.Random(7), {399}
        long, by_hand = 3.0, {p.name for p in (store.path / "data").iterdir()}
        for i in range(STOPS):
            size = 398 - i % 40
            two[0].changed = two[1].changed = lambda df, n=size: df.head(n if df.height > 60 else n - 355)
            before = entries(store)
            started = time.monotonic()
            run = subprocess.Popen([sys.executable, "-c", RUN, str(store.path)], stderr=subprocess.PIPE)
            if i == 0:
                assert run.wait(PATIENCE) == 0, run.stderr.read()
                long = time.monotonic() - started
            else:
                time.sleep(chance.uniform(0.3, 1.1) * long)
                run.kill()
                run.wait()
            run.stderr.close()
            after = entries(store)
            new = [t for t in after if after[t] != before[t]]
            assert new in ([], ["orders", "customers", "orders_ready"]), new
            assert not data.outdated(store, "orders_ready")
            sizes.add(rows(store, "orders").height)
        assert pipelines.refresh(store, "daily")["result"] in ("done", "nothing new")
        assert rows(store, "customers").height == 398 - (STOPS - 1) % 40 - 355
        assert "cut off" in {r["result"] for r in pipelines.history(store, "daily")}
        stored = {p.parent.name for p in (store.path / "data").glob("*/source.*")}
        used = {e["snapshot"] for e in entries(store).values()} | pipelines.kept_rows(store)
        assert stored <= used | by_hand, "rows that a killed run made and nobody uses are gone"
    finally:
        for name in ("SHOP", "CRM"):
            os.environ.pop(f"ITHAX_ML_PASSWORD_FILE_{name}")
