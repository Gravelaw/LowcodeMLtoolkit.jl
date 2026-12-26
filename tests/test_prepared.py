"""The table the model gets, as a file (DP-26): the very numbers it learned from, and never a test row."""

import json

import numpy as np
import polars as pl
import pytest
from conftest import people

import lowcodeml as lc
from lowcodeml import networks, prepared
from lowcodeml import portable as core
from lowcodeml.cli import main
from lowcodeml.portable import FOLD, ROW, PipelineError

PREP = {"numeric_missing": "median", "outliers": "iqr", "categories": "target", "interactions": 2}


@pytest.fixture
def given(monkeypatch):
    """Every matrix that a model of the final fit, on all learning rows, was given."""
    found, real = [], core.training_matrix

    def keep(df, state, mask, y, **options):
        x = real(df, state, mask, y, **options)
        if mask is None:
            found.append(x.copy())
        return x

    monkeypatch.setattr(core, "training_matrix", keep)
    return found


def shop(tmp_path, task, target, roles=None, frame=None, **split):
    p = lc.create(tmp_path / task, task=task)
    (people(300) if frame is None else frame).write_csv(tmp_path / "people.csv")
    p.add(tmp_path / "people.csv", "people")
    p.roles("people", **{"id": "id", target: "target", **(roles or {})})
    p.split("people", **split)
    return p


def same(p, run, given, tmp_path, member=None):
    """The file of a run against the matrices of its last fit."""
    outs = [tmp_path / f"{member}-{run['id']}.{kind}" for kind in ("csv", "parquet")]
    learned = [x.copy() for x in given]
    for out in outs:
        made = p.save_prepared(run, out, member)
    dev = pl.read_parquet(p.store.path / "splits" / run["split"] / "dev.parquet")
    for table in (pl.read_csv(outs[0], infer_schema_length=None), pl.read_parquet(outs[1])):
        assert table.columns[:2] == ["row number", "fold"] and table.height == made["rows"] == dev.height
        assert table["row number"].to_list() == (dev[ROW] + 1).to_list()
        assert table["fold"].to_list() == (dev[FOLD] + 1).to_list()
        x = table[:, table.width - made["columns"] :].cast(pl.Float64).to_numpy()
        assert any(x.shape == one.shape and np.array_equal(x, one, equal_nan=True) for one in learned), member
    return table


@pytest.mark.parametrize("model", ["logistic", "random_forest", "svm", "neural_network", "lightgbm"])
def test_the_file_is_what_a_model_was_given(tmp_path, given, model):
    p = shop(tmp_path, "classification", "left")
    run = p.train(
        model, prep=PREP, params={"n_estimators": 20} if model in ("random_forest", "lightgbm") else {}
    )
    same(p, run, given, tmp_path)


def test_every_model_of_a_stack_has_its_own(tmp_path, given):
    p = shop(tmp_path, "classification", "left")
    run = p.train("stack", params={"models": ["logistic", "lightgbm"], "combine": "average"})
    widths = {name: same(p, run, given, tmp_path, name).columns for name in ("logistic", "lightgbm")}
    assert widths["logistic"] != widths["lightgbm"]
    with pytest.raises(PipelineError, match="It has logistic, lightgbm"):
        p.prepared(run, "svm")


def test_a_target_on_another_scale_and_groups(tmp_path, given):
    p = shop(tmp_path, "regression", "income", {"branch": "group"}, strategy="group")
    run = p.train("ridge", prep={"categories": "target"}, target_scale="log")
    same(p, run, given, tmp_path)


def test_a_drawn_network_three_classes_and_smote(tmp_path, given, torch):
    p = shop(tmp_path, "classification", "city")
    p.save_network("own", networks.template("simple"))
    run = p.train("custom_network", prep={"categories": "target"}, params={"network": "own", "max_epochs": 3})
    same(p, run, given, tmp_path)
    q = shop(tmp_path / "two", "classification", "left")
    run = q.train("logistic", prep=PREP, smote=True)
    same(q, run, given, tmp_path / "two")
    assert "made up" in " ".join(prepared.prepared(q.store, run["id"])["notes"])


def test_time_until_something_happens(tmp_path, given):
    frame = people(300).with_columns(pl.col("age").fill_null(40).abs().alias("months"))
    p = shop(tmp_path, "survival", "months", {"left": "event"}, frame)
    run = p.train("cox", prep={"categories": "target"})
    table = same(p, run, given, tmp_path)
    assert table.columns[2:4] == ["months", "left"]


def test_groups_and_unusual_rows(tmp_path):
    """Without a target the model is asked for its answer on the saved numbers: it must be the stored one."""
    p = lc.create(tmp_path / "a", task="analysis")
    people(300).write_csv(tmp_path / "people.csv")
    p.add(tmp_path / "people.csv", "people")
    p.steps("people", [{"op": "fill", "columns": ["age"], "how": "mean"}])
    for run in (p.find_groups("people", groups=3), p.find_unusual("people", method="isolation_forest")):
        table = p.prepared(run)
        folder = p.store.path / "runs" / run["id"]
        fitted = json.loads((folder / "model.json").read_text())
        x = table[:, 1:].to_numpy()
        answers = pl.read_parquet(folder / "rows.parquet")
        assert table["row number"].to_list() == (answers[ROW] + 1).to_list()
        said = core.predict_patterns(fitted["model"], x)
        said = said.argmax(axis=1) + 1 if said.ndim == 2 else said
        assert np.array_equal(said, answers["answer"].to_numpy())


def test_words_refusals_and_every_door(tmp_path, capsys):
    p = shop(tmp_path, "classification", "left")
    run = p.train("logistic")
    assert main(["prepared", run["id"], "--rows", "3", "--json", "-p", str(p.store.path)]) == 0
    seen = json.loads(capsys.readouterr().out)
    columns = {c["name"]: c for c in seen["columns"]}
    assert columns["city = Rome"]["input"] == "city" and "label" in columns["city = Rome"]["did"]
    assert len(seen["first"]) == 3 and set(seen["first"][0]) == set(seen["shown"])
    assert "too good" in seen["notes"][0]
    out = tmp_path / "x.csv"
    assert main(["prepared", run["id"], "--out", str(out), "-p", str(p.store.path)]) == 0
    test = pl.read_parquet(p.store.path / "splits" / run["split"] / "test.parquet")
    assert not set(pl.read_csv(out)["row number"]) & set((test[ROW] + 1).to_list())
    for call, words in (
        (lambda: p.save_prepared(run, out), "exists already"),
        (lambda: p.save_prepared(run, tmp_path / "x.xlsx"), "keep every digit"),
        (lambda: p.prepared(run, "svm"), "is one model"),
        (lambda: p.prepared(p.train("baseline")), "uses no columns"),
    ):
        with pytest.raises(PipelineError, match=words):
            call()
