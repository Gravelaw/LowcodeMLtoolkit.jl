"""The check whether the winner of a search is better or only lucky."""

import json

import numpy as np
import polars as pl
import pytest
from test_trust import project

from lowcodeml import honest, kept
from lowcodeml import portable as core
from lowcodeml.training import _apart

RNG = np.random.default_rng(3)


def numbers(**more):
    return {"task": "regression", "metric": "mae", **more}


def simulated(rows, gain, times, trials=50, seed=0):
    """How often a search among equally good settings, or with one that is better, is called clearly better."""
    rng, spec, clear = np.random.default_rng(seed), numbers(), 0
    for draw in range(times):
        hard = rng.normal(size=rows)  # rows that are hard for one trial are hard for the others
        off = 5 + hard * 0.9 + rng.normal(size=(trials, rows)) * 0.44
        off[7] -= gain
        scores = [[{"mae": one[f::5].mean()} for f in range(5)] for one in off]
        best = int(np.argmin([np.mean([f["mae"] for f in one]) for one in scores]))
        if best == 0:
            continue
        said = {t + 1: -one for t, one in enumerate(off)}
        found = honest.check(said, {}, np.zeros(rows), spec, {}, np.arange(rows), best + 1, 1, seed=draw)
        folds = _apart(scores[best], scores[0], "mae", spec, "random")
        clear += folds["clear"] and found["gain"]["low"] > 0
    return clear / times


@pytest.mark.parametrize(("rows", "times"), [(200, 60), (1_000, 40), (20_000, 12)])
def test_luck_is_not_called_better(rows, times):
    assert simulated(rows, 0, times) <= 0.025


def test_a_real_gain_is_still_found():
    assert simulated(1_000, 0.3, 30) >= 0.9


def test_the_score_without_luck_is_that_of_new_rows():
    """Many settings that are all the same: the best one looks better than it is."""
    far = []
    for seed in range(40):
        rng = np.random.default_rng(seed)
        real = (rng.random(200) < 0.4) * 1.0
        chance = {t: np.clip(0.4 + rng.normal(size=200) * 0.15, 0.02, 0.98) for t in range(1, 41)}
        spec = {"task": "classification", "metric": "log_loss", "classes": ["no", "yes"]}

        def loss(said, real=real):
            return core.score_metrics(real, said, "classification", only="log_loss")["log_loss"]

        best = min(chance, key=lambda t: loss(chance[t]))
        found = honest.check(chance, {}, real, spec, {}, np.arange(200), best, None)
        new = (rng.random(20_000) < 0.4) * 1.0
        fresh = np.clip(0.4 + rng.normal(size=20_000) * 0.15, 0.02, 0.98)
        far.append(
            (loss(chance[best]) + found["luck"] - loss(fresh, new), loss(chance[best]) - loss(fresh, new))
        )
    ours, plain = np.mean(far, axis=0)
    assert abs(ours) < 0.01 < abs(plain)


def test_groups_are_drawn_whole():
    """With few groups, rows drawn one by one hide how lucky a trial was with the groups."""
    group = np.repeat(np.arange(20), 30)
    said = {t: (RNG.normal(size=20) * 1.0)[group] for t in range(1, 31)}
    best = min(said, key=lambda t: np.abs(said[t]).mean())
    asked = (said, {}, np.zeros(600), numbers(), {})
    rows = honest.check(*asked, np.arange(600), best, None)
    whole = honest.check(*asked, group, best, None, grouped=True)
    assert whole["units"] == "groups" and whole["luck"] > 2 * rows["luck"]


CASES = [
    *((m, "yes") for m in sorted(core.LABEL_SCORES)),
    *((m, "yes") for m in ("roc_auc", "pr_auc", "brier", "log_loss")),
    *((m, "kind") for m in ("log_loss", "brier", "accuracy", "balanced_accuracy", "f1_macro", "f1_weighted")),
    *((m, "kind") for m in ("f1_micro", "precision_macro", "recall_macro", "mcc", "kappa", "top_2_accuracy")),
    *((m, "amount") for m in ("mae", "rmse", "r2", "mape", "rmsle", "quantile_10", "quantile_90")),
]


@pytest.mark.parametrize(("metric", "target"), CASES)
def test_the_quick_scores_are_the_usual_ones(metric, target):
    """Counting a row twice gives the same as having it twice, for every score that has a quick way."""
    count = 300
    weight, draw = RNG.random(count) + 0.1, RNG.integers(0, 4, count).astype(float)
    spec = {"task": "regression" if target == "amount" else "classification"}
    if target == "amount":
        real = np.exp(RNG.normal(size=count))
        said = real + RNG.normal(size=count) * 0.3
    elif target == "yes":
        real = RNG.integers(0, 2, count).astype(float)
        said = np.round(np.clip(0.5 + (real - 0.5) * 0.3 + RNG.normal(size=count) * 0.2, 0.01, 0.99), 2)
    else:
        real, said = RNG.integers(0, 4, count).astype(float), RNG.dirichlet(np.ones(4), count)
    of, quick = honest._Scores(metric, spec, {}, real, weight, np.arange(count)).of(said, 0.45)
    rows = np.repeat(np.arange(count), draw.astype(int))
    usual = core.score_metrics(real[rows], said[rows], spec["task"], 0.45, only=metric, weight=weight[rows])
    assert quick and of(draw[None])[0] == pytest.approx(usual[metric], abs=1e-12)


def test_scores_that_take_too_long_get_no_number():
    def slow(actual, predicted, threshold, weight=None):
        return float(np.abs(actual - predicted).mean())

    spec = numbers(metric="mine", metrics={"mine": {"kind": "python", "better": "lower"}})
    said = {t: RNG.normal(size=200) for t in range(1, 7)}
    asked = (said, {}, np.zeros(200), spec, {"mine": slow}, np.arange(200), 1, 2)
    assert honest.check(*asked)["draws"] >= 100
    assert honest.check(*asked, seconds=0.0001) is None


def test_what_cannot_be_judged():
    said = {t: RNG.normal(size=200) for t in range(1, 7)}
    real, spec = np.zeros(200), numbers()
    few = {t: said[t] for t in range(1, 5)}
    assert honest.check(few, {}, real, spec, {}, np.arange(200), 1, 2) is None
    assert honest.check(said, {}, real, spec, {}, np.arange(200) % 10, 1, 2, grouped=True) is None
    assert not honest.fits(spec, "time") and not honest.fits({**spec, "task": "survival"}, "random")
    big = {t: RNG.random(12_000) for t in range(1, 7)}
    yes = {"task": "classification", "metric": "roc_auc", "classes": ["no", "yes"]}
    found = honest.check(big, {}, RNG.integers(0, 2, 12_000) * 1.0, yes, {}, np.arange(12_000), 1, 2)
    assert found["why"] and found["gain"] is None
    found = honest.check(big, {}, np.zeros(12_000), spec, {}, np.arange(12_000), 1, 2)
    assert found["units"] == "blocks" and found["gain"] and "luck" not in found


def test_answers_beyond_the_limit_are_dropped(tmp_path, monkeypatch):
    monkeypatch.setattr(honest, "LIMIT", 1000)
    keep = honest.Answers(tmp_path / "answers")
    keep.add(1, np.zeros(200))
    assert keep.read([1])[1].dtype == np.float32
    keep.add(2, np.zeros(200))
    keep.add(3, np.zeros(1))
    assert keep.read([1]) is None and not keep.folder.exists()


@pytest.fixture
def small(tmp_path):
    rng = np.random.default_rng(1)
    a, b = rng.normal(size=300), rng.normal(size=300)
    yes = np.where(rng.random(300) < 1 / (1 + np.exp(-a)), "yes", "no")
    group = [f"g{i}" for i in rng.integers(0, 40, 300)]
    return project(tmp_path, pl.DataFrame({"a": a, "b": b, "g": group, "y": yes}))


def test_a_search_says_what_its_winner_is_worth(small):
    small.split("t", folds=3)
    run = small.tune("lightgbm", trials=8, params={"n_estimators": 30})
    found, mean = run["honest"], run["summary"][run["metric"]]["mean"]
    assert found["draws"] >= 100 and found["units"] == "rows" and found["expected"] >= mean
    note = next(n for n in run["notes"] if n.startswith("Best of 8 trials"))
    assert "slightly optimistic" not in note
    folder = small.store.path / "runs" / run["id"] / kept.ANSWERS
    assert len(list(folder.glob("*.npy"))) == sum(t["mean"] is not None for t in run["trials"])
    if against := run["tuning"]["against"]:
        assert against["clear"] <= (found["gain"]["low"] > 0)
    rows = small.compare(run, small.train("baseline"))["runs"]
    assert rows[0]["expected"] == found["expected"] and "expected" not in rows[1]

    more = small.tune(continue_from=run, trials=2)
    assert more["honest"]["draws"] and len(list((folder.parents[1] / more["id"] / "answers").iterdir())) >= 8
    assert json.dumps(more["honest"])


def test_grids_groups_and_limits(small):
    small.roles("t", g="group")
    small.split("t", "group", folds=3)
    grid = {"num_leaves": [3, 5, 7], "learning_rate": [0.05, 0.1]}
    run = small.train("lightgbm", params={"n_estimators": 20}, grid=grid, metric="f1", threshold="best")
    assert run["honest"]["units"] == "groups" and run["honest"]["gain"] is None
    assert {t["threshold"] for t in run["trials"]} != {0.5}
    assert run["honest"]["expected"] <= run["summary"]["f1"]["mean"]


def test_a_stack_is_compared_with_the_single_models(small):
    small.split("t", folds=3)
    run = small.tune("auto", trials=8)
    assert run["honest"]["draws"] >= 100


def test_time_has_its_old_sentence(tmp_path):
    days = pl.date_range(pl.date(2024, 1, 1), pl.date(2024, 7, 1), eager=True)
    x = RNG.normal(size=len(days))
    df = pl.DataFrame({"day": days, "x": x, "y": x * 2 + RNG.normal(size=len(days))})
    p = project(tmp_path, df, "regression", how="time", uses={"day": "time"})
    run = p.tune("lightgbm", trials=6)
    assert "honest" not in run and any("slightly optimistic" in n for n in run["notes"])


def test_a_rank_score_keeps_no_luck():
    """The best of many trials that know nothing has an area of 0.5 on new rows, whatever it scored in the folds."""
    ours, plain, fold = [], [], np.arange(200) % 5
    spec = {"task": "classification", "metric": "roc_auc", "classes": ["no", "yes"]}
    for seed in range(40):
        rng = np.random.default_rng(seed)
        real = (rng.random(200) < 0.5) * 1.0
        said = {t: rng.random(200) for t in range(1, 21)}

        def area(one, real=real):
            each = [
                core.score_metrics(real[fold == f], one[fold == f], "classification", only="roc_auc")
                for f in range(5)
            ]
            return np.mean([e["roc_auc"] for e in each])

        best = max(said, key=lambda t: area(said[t]))
        found = honest.check(said, {}, real, spec, {}, np.arange(200), best, None, fold=fold)
        plain.append(area(said[best]))
        ours.append(plain[-1] - found["luck"])
    assert abs(np.mean(ours) - 0.5) < 0.012 < np.mean(plain) - 0.5
