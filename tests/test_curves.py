"""One curve per column: no tree mixes columns, pairs are found only when they act together, and the model is drawn."""

import numpy as np
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import portable as core
from lowcodeml.cli import main
from lowcodeml.portable import PipelineError
from lowcodeml.report import finding_of

QUICK = {"n_estimators": 100, "learning_rate": 0.1, "curves": "yes"}


@pytest.fixture
def houses(tmp_path):
    rng = np.random.default_rng(5)
    n = 900
    size, age = rng.uniform(30, 200, n), rng.integers(0, 90, n)
    town = rng.choice(["Ely", "Bath", "York"], n)
    garden, sun = rng.normal(size=n), rng.normal(size=n)
    price = 2 * size + np.where(town == "Bath", 60, 0) - age * 0.5 + 40 * np.sign(garden * sun)
    price += rng.normal(0, 8, n)
    table = pl.DataFrame(
        {"size": size, "age": age, "town": town, "garden": garden, "sun": sun, "price": price}
    )
    table = table.with_columns(size=pl.when(pl.int_range(n) % 20 == 3).then(None).otherwise("size"))
    table.with_columns(
        dear=pl.when(pl.col("price") > 250).then(pl.lit("yes")).otherwise(pl.lit("no")),
        band=pl.col("price").cut([180, 300], labels=["low", "middle", "high"]).cast(pl.String),
    ).write_csv(tmp_path / "houses.csv")

    def made(target):
        task = "regression" if target == "price" else "classification"
        p = lc.create(tmp_path / "projects" / target, task=task)
        p.add(tmp_path / "houses.csv", "houses")
        roles = {c: "ignore" for c in ("price", "dear", "band") if c != target}
        p.roles("houses", **{target: "target"}, **roles)
        p.split("houses", folds=3)
        return p

    return made


@pytest.mark.parametrize("model", ["lightgbm", "xgboost"])
@pytest.mark.parametrize("target", ["price", "dear", "band"])
def test_the_curves_and_pairs_add_up_to_the_answer(houses, model, target):
    p = houses(target)
    run = p.train(model, params={**QUICK, "pairs": 2})
    assert run["label"].endswith(", one curve per column")
    assert any("garden and sun" in n for n in run["notes"]), run["notes"]
    found = p.curves(run)
    assert [c["columns"] for c in found["pairs"]] == [["garden", "sun"]]
    by = {c["column"]: c for c in found["curves"]}
    assert set(by) == {"size", "age", "town", "garden", "sun"} and by["size"]["missing"] is not None
    assert {q["value"] for q in by["town"]["points"]} == {"Ely", "Bath", "York"}
    if target == "price":
        assert found["scale"] == "target" and found["curves"][0]["column"] == "size"
        adds = {q["value"]: q["adds"] for q in by["town"]["points"]}
        assert adds["Bath"] - adds["York"] == pytest.approx(60, abs=20)


def test_without_pairs_every_answer_is_the_sum_of_its_curves(houses):
    p = houses("price")
    run = p.train("lightgbm", params=QUICK)
    found = p.curves(run)
    row = {c["column"]: c["points"][len(c["points"]) // 2] for c in found["curves"]}
    said = p.try_row(run, {k: q["value"] for k, q in row.items()}, row=1)
    total = found["start"] + sum(q["adds"] for q in row.values())
    assert found["pairs"] == [] and said["now"]["number"] == pytest.approx(total, rel=1e-6)


def test_directions_seeds_and_a_search_go_together_with_it(houses):
    p = houses("price")
    run = p.train(
        "lightgbm", params={**QUICK, "pairs": 1, "subsample": 0.8}, directions={"size": "up"}, seeds=3
    )
    size = next(c for c in p.curves(run)["curves"] if c["column"] == "size")
    assert (np.diff([q["adds"] for q in size["points"]]) >= -1e-9).all()
    run = p.tune("lightgbm", trials=3, params=QUICK)
    assert run["trials"][0]["params"]["num_leaves"] == 4
    assert all(t["params"]["curves"] == "yes" and t["params"]["num_leaves"] <= 16 for t in run["trials"])
    assert p.curves(run)["curves"]


def test_refused_in_words(houses, capsys):
    p = houses("price")
    with pytest.raises(PipelineError, match="only works together with curves=yes"):
        p.train("lightgbm", params={"pairs": 2})
    with pytest.raises(PipelineError, match="multiplies columns"):
        p.train("lightgbm", params=QUICK, prep={"interactions": 3})
    plain = p.train("lightgbm", params={"n_estimators": 10})
    with pytest.raises(PipelineError, match="mixes its columns"):
        p.curves(plain)
    run = p.train("lightgbm", params=QUICK)
    assert main(["curves", run["id"], "-p", str(p.store.path)]) == 0
    assert "every answer starts at" in capsys.readouterr().out


def test_the_report_takes_the_curves_and_names_columns_that_add_nothing(tmp_path):
    rng = np.random.default_rng(2)
    x = {c: rng.normal(size=600) for c in ("size", "noise", "other")}
    pay = 1e4 * np.sign(x["size"]) + rng.normal(size=600)
    pl.DataFrame({**x, "same": [1.0, 2.0] * 300, "pay": pay}).write_csv(tmp_path / "t.csv")
    p = lc.create(tmp_path / "p", task="regression")
    p.add(tmp_path / "t.csv", "t")
    p.roles("t", pay="target")
    p.split("t", folds=3)
    run = p.train("lightgbm", params={**QUICK, "n_estimators": 3, "min_split_gain": 1e6, "pairs": 3})
    found = p.curves(run)
    assert [c["size"] > 0 for c in found["curves"]] == [True, False, False, False]
    assert all(q["adds"] == 0 for c in found["curves"][1:] for q in c["points"])
    kept = finding_of(p.store, "model_curves", {"run": run["id"]})
    [row] = kept["rows"]
    assert row["column"] == "size" and row["lowest"] < 0 < row["highest"] and "whole model" in kept["text"]
    assert "noise" in kept["notes"][0] and kept["request"]["action"] == "model_curves"


def test_without_a_pair_that_acts_together_none_is_made_up():
    rng = np.random.default_rng(1)
    x = rng.normal(size=(1500, 6))
    y = np.sin(2 * x[:, 0]) + x[:, 1] + rng.normal(size=1500)
    state = [{"kind": "number", "name": f"c{i}"} for i in range(6)]
    model = core.fit_model("lightgbm", "regression", {**QUICK, "pairs": 5}, x, y, state, 1, 1)
    assert model["pairs"] == [] and "No two columns" in model["notes"][0]
