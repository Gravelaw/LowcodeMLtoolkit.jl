"""Likely classes: a row gets one class when the model is sure and several when it is not."""

import numpy as np
import polars as pl
import pytest
from test_export import execute
from test_multiclass import NAMES, medals, start

import lowcodeml as lc
from lowcodeml import PipelineError
from lowcodeml import registry as reg
from lowcodeml.scoring import Scorer


@pytest.fixture
def games(tmp_path):
    p = start(tmp_path, medals(1500))
    p.split("medals")
    return p


@pytest.mark.parametrize("model", ["logistic", "xgboost", "neural_network"])
def test_the_real_class_is_among_the_likely_ones_as_often_as_asked(games, tmp_path, model):
    run = games.train(model, range=0.9, params={"n_estimators": 40} if model == "xgboost" else {})
    found = run["range"]
    assert found["share"] == 0.9 and found["inside"] == pytest.approx(0.9, abs=0.03)
    assert sum(found["sizes"]) == pytest.approx(1) and found["sizes"][0] < 1
    held = games.final_evaluation(run)["held_range"]
    assert held["held"] == pytest.approx(0.9, abs=0.05)
    new = medals(3000, seed=9)  # each class, also the rare one
    new.drop("medal").write_csv(tmp_path / "new.csv")
    games.predict(run, tmp_path / "new.csv", tmp_path / "said.csv", output="range")
    said = pl.read_csv(tmp_path / "said.csv")
    assert said.columns == ["id", "medal", "medal_likely"]
    sets = said["medal_likely"].str.split(", ").to_list()
    for name in NAMES:
        real = (new["medal"] == name).to_list()
        share = np.mean([name in s for s, r in zip(sets, real, strict=True) if r])
        assert share == pytest.approx(0.9, abs=0.07)
    assert all(a in s for a, s in zip(said["medal"], sets, strict=True))


def test_two_classes_and_the_way_to_a_service_and_a_script(tmp_path):
    frame = medals(900).with_columns(
        medal=pl.when(pl.col("medal") == "gold").then(pl.lit("yes")).otherwise(pl.lit("no"))
    )
    p = start(tmp_path, frame)
    p.split("medals")
    plain, run = p.train("logistic"), p.train("logistic", range="90%")
    assert "range" not in plain["spec"] and plain.get("range") is None
    assert plain["summary"] == run["summary"]
    p.register(run, "medals")
    scorer = Scorer(reg.resolve(p.store, "medals@1"))
    row = {"id": 1, "points": 0.9, "hours": 5.0, "club": "east"}
    answer = scorer.records([row], output="both")[0][0]
    assert set(answer["medal_likely"].split(", ")) <= {"yes", "no"}
    said = p.try_row(run, {"points": 0.9, "hours": 5.0, "club": "east"}, id=3)["said"]
    assert "Likely classes (9 in 10): " in said
    with pytest.raises(PipelineError, match="no likely classes"):
        p.predict(plain, tmp_path / "medals.csv", tmp_path / "x.csv", output="range")
    p.export(run, tmp_path / "out")
    done = execute(tmp_path / "out")
    assert done.returncode == 0, done.stdout + done.stderr


def test_too_few_rows_are_said(tmp_path):
    p = lc.create(tmp_path / "few", task="classification")
    medals(48).write_csv(tmp_path / "few.csv")
    p.add(tmp_path / "few.csv", "few")
    p.roles("few", medal="target", id="id", team="ignore")
    p.split("few", folds=2)
    run = p.train("logistic", range=0.9)
    assert run.get("range") is None and any("No likely classes" in n for n in run["notes"])


def test_groups_stay_together_and_few_of_them_give_none(tmp_path):
    p = lc.create(tmp_path / "groups", task="classification")
    frame = medals(600).with_columns(team=pl.Series([f"T{i % 12}" for i in range(600)]))
    frame.write_csv(tmp_path / "groups.csv")
    p.add(tmp_path / "groups.csv", "groups")
    p.roles("groups", medal="target", id="id", team="group")
    p.split("groups", strategy="group", test_size=0)
    run = p.train("logistic", range=0.9)
    assert run.get("range") is None and any("20 groups" in n for n in run["notes"])
