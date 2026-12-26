"""Where a column comes from, and what uses it (module FE-26 of the specs)."""

import datetime as dt
import json
import time
from pathlib import Path

import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import actions, own_code
from lowcodeml.cli import main
from lowcodeml.portable import PipelineError

DAY = dt.timedelta(days=1)
START = dt.date(2024, 5, 1)


@pytest.fixture
def hospital(tmp_path):
    return made_up(tmp_path)


def made_up(folder):
    """Two files, one combination, three fixes and one copy."""
    n = 200
    people = {
        "patient": [f"p{i}" for i in range(n)],
        "admitted": [START + (i % 50) * DAY for i in range(n)],
        "age": [20 + i % 60 for i in range(n)],
        "ill": ["yes" if i % 3 == 0 else "no" for i in range(n)],
    }
    visits = {
        "patient": [f"p{i % n}" for i in range(4 * n)],
        "visited": [START + (i % n % 50) * DAY + (i // n * 7 - 16) * DAY for i in range(4 * n)],
        "lab": [999.0 if i % 40 == 0 else (i * 7 % 50) / 10 for i in range(4 * n)],
    }
    p = lc.create(folder / "demo", task="classification")
    for name, columns in (("people", people), ("visits", visits)):
        pl.DataFrame(columns).write_csv(folder / f"{name}.csv")
        p.add(folder / f"{name}.csv")
    p.steps("visits", [{"op": "blank", "columns": ["lab"], "values": [999]}])
    p.steps("people", [{"op": "derive", "name": "copy_of_ill", "formula": "if_else(ill == 'yes', 1, 0)"}])
    p.combine(
        "people", "visits", on="patient", repeats="summary", known_by="admitted", dated="visited",
        measures={"lab": ["average"]}, save="both",
    )  # fmt: skip
    p.steps("both", [{"op": "derive", "name": "per_year", "formula": "average_lab / age"}])
    p.save_copy("both", "kept")
    p.roles("kept", ill="target", patient="ignore")
    return p


def test_every_column_names_its_files_and_fixes(hospital):
    found = hospital.origin("kept")
    assert list(found) == [
        "patient",
        "admitted",
        "age",
        "ill",
        "copy_of_ill",
        "number_of_visits",
        "average_lab",
        "per_year",
    ]
    files = {c: o["files"] for c, o in found.items()}
    assert files == {c: ["people.csv"] for c in ("patient", "admitted", "age", "ill", "copy_of_ill")} | {
        "number_of_visits": ["visits.csv"],
        "average_lab": ["visits.csv"],
        "per_year": ["people.csv", "visits.csv"],
    }
    fixes = {c: [s["words"] for s in o["path"] if s["kind"] == "fix"] for c, o in found.items()}
    blank = "make blank in lab: 999"
    assert fixes["average_lab"] == [blank]
    assert fixes["per_year"] == [blank, "new column per_year = average_lab / age"]
    assert fixes["age"] == fixes["number_of_visits"] == []
    assert found["average_lab"]["sentence"] == (
        "average_lab: average of lab in visits with the same patient, by visited, up to admitted, not on the day "
        "itself. From visits.csv, after 'make blank in lab: 999'."
    )
    assert found["age"]["sentence"] == "age: From people.csv."
    assert not any(o["unknown"] for o in found.values())


def test_a_column_that_reads_the_target_is_marked_also_from_another_table(hospital):
    found = hospital.origin("kept")
    assert found["copy_of_ill"]["reads_target"] == "ill of people"
    assert {c for c, o in found.items() if o["reads_target"]} == {"copy_of_ill"}
    warnings = hospital.split("kept", folds=2)["warnings"]
    assert any("'copy_of_ill' was made from the target (ill of people)" in w for w in warnings)


def test_earlier_values_of_the_target_are_told_apart(tmp_path):
    p = lc.create(tmp_path / "demo", task="regression")
    log = {
        "at": [START + i * DAY for i in range(60)],
        "sku": ["a", "b"] * 30,
        "y": [float(i) for i in range(60)],
    }
    pl.DataFrame(log).write_csv(tmp_path / "log.csv")
    pl.DataFrame(log).rename({"at": "seen", "y": "was"}).write_csv(tmp_path / "old.csv")
    p.add(tmp_path / "log.csv")
    p.add(tmp_path / "old.csv")
    p.roles("old", was="target")
    p.combine("log", "old", on="sku", repeats="latest", known_by="at", dated="seen", save="t")
    p.roles("t", y="target")
    found = p.origin("t", "was")
    assert (found["reads_target"], found["only_earlier"]) == ("was of old", True)
    assert not any("made from the target" in w for w in p.split("t", folds=2)["warnings"])


def test_a_column_fetched_beside_the_target_reads_it(tmp_path):
    p = lc.create(tmp_path / "demo", task="regression")
    log = {
        "at": [START + i * DAY for i in range(60)],
        "who": ["a", "b"] * 30,
        "y": [float(i) for i in range(60)],
    }
    pl.DataFrame(log).drop("y").write_csv(tmp_path / "v.csv")
    pl.DataFrame(log).write_csv(tmp_path / "w.csv")
    p.add(tmp_path / "v.csv")
    p.add(tmp_path / "w.csv")
    p.steps("w", [{"op": "derive", "name": "y2", "formula": "y * 3 + 1"}])
    p.combine("v", "w", on="who", repeats="latest", known_by="at", dated="at", save="t")
    p.roles("t", y="target")
    found = p.origin("t", "y2")
    assert (found["reads_target"], found["only_earlier"]) == ("y of w", False)
    assert any("'y2' was made from the target" in w for w in p.split("t", folds=2)["warnings"])


def test_what_was_made_from_a_column_and_who_uses_it(hospital):
    hospital.roles("kept", copy_of_ill="ignore")
    hospital.split("kept", folds=2)
    run = hospital.train(model="logistic")
    version = hospital.register(run, "risk")
    found = hospital.origin("visits", "lab")
    assert {(m["table"], m["column"]) for m in found["made"]} == {
        ("both", "average_lab"), ("both", "per_year"), ("kept", "average_lab"), ("kept", "per_year"),
    }  # fmt: skip
    assert [(r["run"], r["inputs"]) for r in found["runs"]] == [(run["id"], ["average_lab", "per_year"])]
    assert [(m["model"], m["version"], m["live"]) for m in found["models"]] == [("risk", 1, False)]
    assert hospital.origin("people", "ill")["runs"][0]["target"]
    # Whoever prepares new rows is told how the inputs were made, also those of a table that was copied since.
    assert version["made_by"]["average_lab"].startswith("average of lab in visits with the same patient")
    assert "999" in version["made_by"]["average_lab"]
    assert "age" not in version["made_by"]
    text = (Path(hospital.export(run)["path"]) / "README.md").read_text(encoding="utf-8")
    assert "## Where the inputs came from" in text and "- `average_lab`: average of lab in visits" in text


def test_the_trail_ends_where_nobody_can_follow_it(hospital):
    p = hospital
    p.save_query("SELECT patient, avg(lab) AS mean_lab FROM visits GROUP BY patient", "typed")
    found = p.origin("typed", "mean_lab")
    assert "typed query on visits" in found["unknown"][0]
    assert found["files"] == []
    (p.store.path / "steps.py").write_text("def change(df):\n    return df\n", encoding="utf-8")
    own_code.allow_file(p.store, "steps.py", own_code.show_file(p.store, "steps.py")["sha256"])
    p.steps("people", [{"op": "python", "function": "change"}])
    assert "change() in steps.py" in p.origin("people", "age")["unknown"][0]
    p.steps("people", [])
    actions.remove_table(p.store, "people")
    assert "people is no longer in the project" in p.origin("both", "age")["sentence"]
    with pytest.raises(PipelineError, match="no column named 'nothing'"):
        p.origin("both", "nothing")


def test_tables_under_each_other_and_reshaped_ones(tmp_path):
    p = lc.create(tmp_path / "demo")
    for i, name in enumerate(("may", "june")):
        pl.DataFrame({"who": ["a", "b"], "dose1": [1, i], "dose2": [3, 4]}).write_csv(
            tmp_path / f"{name}.csv"
        )
        p.add(tmp_path / f"{name}.csv")
    p.combine(None, ["may", "june"], how="rows", save="all")
    assert p.origin("all", "dose1")["files"] == ["may.csv", "june.csv"]
    p.reshape("may", families=["dose"], save="long")
    found = p.origin("long")
    assert found["dose"]["files"] == ["may.csv"]
    assert found["who"]["sentence"] == "who: From may.csv."


def test_it_is_quick_for_many_columns_and_there_on_the_command_line(tmp_path, monkeypatch, capsys):
    p = lc.create(tmp_path / "demo")
    pl.DataFrame({"id": range(20)} | {f"c{i}": range(20) for i in range(294)}).write_csv(
        tmp_path / "wide.csv"
    )
    p.add(tmp_path / "wide.csv")
    p.steps("wide", [{"op": "blank", "columns": [f"c{i}" for i in range(294)], "values": [3]}])
    p.save_copy("wide", "again")
    started = time.perf_counter()
    found = p.origin("again")
    assert time.perf_counter() - started < 1
    assert len(found) == 295 and found["c7"]["sentence"] == "c7: From wide.csv, after 'make blank in c7: 3'."
    monkeypatch.chdir(p.store.path)
    assert main(["origin", "again", "c7", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["files"] == ["wide.csv"]
