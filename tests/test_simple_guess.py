"""The simple guess is the best single number for each score, so a model that only finds the middle earns nothing."""

import numpy as np
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import portable as core
from lowcodeml import registry, training

SCORES = [
    "mae",
    "median_ae",
    "mape",
    "max_error",
    "rmsle",
    "quantile_10",
    "quantile_90",
    "rmse",
    "r2",
    "poisson",
]


@pytest.mark.parametrize("weighted", [False, True])
def test_no_other_number_does_better(weighted):
    rng = np.random.default_rng(1)
    y = np.exp(rng.normal(2, 1, 401))
    weight = rng.integers(1, 6, 401).astype(float) if weighted else None
    if weighted:
        weight = weight / weight.mean()

    def loss(metric, value):
        found = core.score_metrics(y, np.full(401, value), "regression", weight=weight)
        return core.loss(metric, found[metric])

    for metric in SCORES:
        guess = training.best_guess(metric, y, weight)
        assert (guess is None) == (metric not in training.GUESSES)
        if metric == "median_ae":  # the middle is simple, and nearly the best
            continue
        mine = loss(metric, core._mean(y, weight) if guess is None else guess)
        others = [loss(metric, v) for v in np.linspace(y.min(), y.max(), 4000)]
        assert mine <= min(others) + 1e-9, metric


@pytest.fixture
def sales(tmp_path):
    rng = np.random.default_rng(3)
    y = np.exp(rng.normal(3, 1.2, 600)).round(2)
    pl.DataFrame({"x": rng.normal(size=600), "w": rng.integers(1, 9, 600), "y": y}).write_csv(
        tmp_path / "sales.csv"
    )
    p = lc.create(tmp_path / "sales", task="regression")
    p.add(tmp_path / "sales.csv")
    p.roles("sales", y="target", w="ignore")
    p.split("sales")
    return p


def test_a_model_that_only_finds_the_middle_is_not_better(sales):
    """Its input says nothing. Against the average it would look much better."""
    run = sales.train("lightgbm", metric="mae", params={"objective": "absolute", "n_estimators": 5})
    df = pl.read_parquet(sales.store.path / "splits" / run["split"] / "dev.parquet")
    y, folds = df["y"].to_numpy(), df["__fold"].to_numpy()
    by_hand = [np.abs(y[folds == f] - np.median(y[folds != f])).mean() for f in np.unique(folds)]
    average = [np.abs(y[folds == f] - y[folds != f].mean()).mean() for f in np.unique(folds)]
    assert run["baseline"]["mae"]["mean"] == pytest.approx(np.mean(by_hand))
    assert run["summary"]["mae"]["mean"] < 0.95 * np.mean(average)
    assert run["simple_guess"]["mae"] == "middle" and "rmse" not in run["simple_guess"]
    assert "the middle value" in sales.summary(run)["text"]

    test = sales.final_evaluation(run, by="Ada")
    held = pl.read_parquet(sales.store.path / "splits" / run["split"] / "test.parquet")["y"].to_numpy()
    assert test["simple"]["mae"] == pytest.approx(np.abs(held - np.median(y)).mean())
    assert test["range"]["simple"] == test["simple"]["mae"] and "The middle value: " in test["range"]["words"]
    assert test["range"]["verdict"] != "passed"
    sales.register(run, "s")
    assert "better than the middle value on the test rows" in {
        g["gate"] for g in registry.gates(sales.store, "s", 1) if not g["passed"]
    }


def test_older_runs_keep_the_average(sales):
    run = sales.train("ridge")
    path = sales.store.path / "runs" / run["id"] / "run.json"
    old = core.json.loads(path.read_text())
    del old["simple_guess"]
    path.write_text(core.json.dumps(old))
    assert "Always guessing the average is" in sales.summary(run)["text"]
