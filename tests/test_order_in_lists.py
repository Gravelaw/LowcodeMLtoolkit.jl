"""Rows put in order within lists: scores that look at the top of each list, the place of each row, and models that
learn only the differences within a list. It works the same with every kind of model."""

import json

import numpy as np
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import portable as core
from lowcodeml.cli import main
from lowcodeml.portable import PipelineError

QUICK = {"n_estimators": 60, "learning_rate": 0.1}
LISTS, EACH = 150, 8


@pytest.fixture
def races(tmp_path):
    rng = np.random.default_rng(1)
    n, race = LISTS * EACH, np.repeat(np.arange(LISTS), EACH)
    form, light, dry = rng.normal(size=(3, n))
    good = form + 0.6 * light * dry + 0.5 * rng.normal(size=n)
    speed = 60 + 5 * rng.normal(size=LISTS)[race] + good  # some days are fast for every horse
    won = good.reshape(LISTS, EACH).argmax(axis=1) + np.arange(LISTS) * EACH
    pl.DataFrame(
        {
            **{
                "race": [f"R{i}" for i in race],
                "horse": np.arange(n),
                "form": form,
                "light": light,
                "dry": dry,
            },
            **{"speed": speed, "won": np.where(np.isin(np.arange(n), won), "yes", "no")},
        }
    ).write_csv(tmp_path / "races.csv")

    def made(target, **split):
        task = "regression" if target == "speed" else "classification"
        p = lc.create(tmp_path / "projects" / target, task=task)
        p.add(tmp_path / "races.csv", "races")
        roles = {target: "target", {"speed": "won", "won": "speed"}[target]: "ignore", "race": "group"}
        p.roles("races", **roles, horse="id")
        p.split("races", folds=3, **split)
        return p

    return made


def test_the_scores_by_hand():
    lists, top = np.array([0, 0, 0, 1, 1, 2, 2]), 2
    actual = core.in_lists(np.array([3.0, 1, 2, 5, 4, 7, 7]), lists, top)
    said = np.array(
        [1.0, 2, 3, 9, 8, 1, 2]
    )  # the first list has its best row last, the third has no best row
    found = core.score_metrics(actual, said, "regression")
    first = (1 / np.log2(2)) / (2 / np.log2(2) + 1 / np.log2(3))
    assert found["ndcg"] == pytest.approx((first + 1) / 2)
    assert found["first_right"] == pytest.approx((1 / 3 + 1) / 2) and found["hit_rate"] == 0.5
    part = core.score_metrics(actual[lists == 1], said[lists == 1], "regression", only="hit_rate")
    assert part == {"hit_rate": 1.0}
    assert "ndcg" not in core.score_metrics(np.asarray(actual), said, "regression")
    assert type(actual - said) is np.ndarray and isinstance(actual.sum(), float)


def test_the_same_answer_for_all_does_as_well_as_chance():
    lists = np.repeat(np.arange(4000), 10)
    actual = np.zeros(40000)
    actual[::10] = 1  # always the first row of its list
    found = core.score_metrics(core.in_lists(actual, lists, 5), np.zeros(40000), "classification")
    assert found["hit_rate"] == pytest.approx(0.5, abs=0.03)


@pytest.mark.parametrize(
    ("model", "params"),
    [("lightgbm", QUICK), ("xgboost", QUICK), ("ridge", {}), ("neural_network", {"max_epochs": 60})],
)
def test_every_kind_of_model_puts_lists_in_order(races, tmp_path, model, params):
    p = races("speed")
    plain = p.train(model, params=params, within="race")
    apart = p.train(model, params=params, within="race", target_scale="lists")
    assert plain["metric"] == "ndcg" and plain["spec"]["top"] == 5
    chance = plain["baseline"]["ndcg"]["mean"]
    assert apart["summary"]["ndcg"]["mean"] > chance + 0.1
    if model != "ridge":  # whole races that are fast hide who is good, from every model that bends
        assert apart["summary"]["ndcg"]["mean"] > plain["summary"]["ndcg"]["mean"]
    assert "range" not in apart["spec"] and any("read their order" in n for n in apart["notes"])
    rows = pl.read_csv(tmp_path / "races.csv").head(16)
    rows.drop("speed", "won").write_csv(tmp_path / "new.csv")
    p.predict(apart, tmp_path / "new.csv", tmp_path / "said.csv")
    said = pl.read_csv(tmp_path / "said.csv")
    assert said["race"].to_list() == rows["race"].to_list()
    for _, one in said.group_by("race"):
        assert sorted(one["speed_place"]) == list(range(1, 9))
        assert one.sort("speed_place")["speed"].is_sorted(descending=True)


def test_yes_and_no_in_lists(races):
    p = races("won")
    run = p.train("lightgbm", params=QUICK, within=["race"], top=2)
    assert {"ndcg", "first_right", "hit_rate", "log_loss"} <= set(run["summary"])
    assert run["summary"]["hit_rate"]["mean"] > run["baseline"]["hit_rate"]["mean"]
    tested = p.final_evaluation(run)
    assert 0 < tested["scores"]["hit_rate"] <= 1
    places = run["curves"]["places"]
    assert places["lists"] == 120 and places["chance"] == pytest.approx([k / 8 for k in range(1, 9)])
    assert (
        places["share"][1] == pytest.approx(run["summary"]["hit_rate"]["mean"]) and places["share"][-1] == 1
    )


def test_what_does_not_fit_is_said(races):
    p = races("speed")
    for wanted, said in [
        ({"metric": "ndcg"}, "Name the column with the lists"),
        ({"target_scale": "lists"}, "name the column with the lists"),
        ({"top": 3}, "`top` is for rows"),
        ({"within": "race", "top": 0}, "first places"),
        ({"within": "nothing"}, "No column named"),
        ({"within": "speed"}, "cannot be told by the column to predict"),
        ({"within": "horse"}, "no order to learn"),
        ({"within": "race", "target_scale": "lists", "range": 0.8}, "no range"),
        ({"within": "race", "target_scale": "lists", "params": {"objective": "poisson"}}, "below 0"),
    ]:
        with pytest.raises(PipelineError, match=said):
            p.train("lightgbm", **wanted)
    p.split("races", folds=3, strategy="random")
    run = p.train("ridge", within="race")
    assert any("cut apart by the folds" in n for n in run["notes"])


def test_runs_with_other_lists_are_not_compared(races):
    p = races("speed")
    three, five = (p.train("ridge", within="race", top=n) for n in (3, 5))
    with pytest.raises(PipelineError, match="first places"):
        p.compare(three, five, metric="ndcg")
    assert p.compare(three, five, metric="rmse")
    again = p.train(from_trial=(three["id"], 1))
    assert again["spec"]["within"] == "race" and again["spec"]["top"] == 3


def test_on_the_command_line(races, capsys):
    p = races("speed")
    asked = ["--within", "race", "--top", "3", "--target-scale", "lists", "--json", "-p", str(p.store.path)]
    assert main(["train", "lightgbm", *asked]) == 0
    run = json.loads(capsys.readouterr().out)
    assert run["spec"]["top"] == 3 and run["spec"]["target_scale"]["scale"] == "lists"
