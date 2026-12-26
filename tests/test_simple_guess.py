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


def test_costs_are_compared_with_the_cheapest_single_answer(sales):
    """Being too low costs nine times as much, so the best single number is far above the average."""
    sales.add_metric("late", costs={"too_low": 9, "too_high": 1})
    params = {"objective": "quantile", "quantile": 0.9, "n_estimators": 3}
    run = sales.train("lightgbm", metric="late", params=params)
    df = pl.read_parquet(sales.store.path / "splits" / run["split"] / "dev.parquet")
    y, folds = df["y"].to_numpy(), df["__fold"].to_numpy()

    def cost(real, said):
        return np.where(real > said, 9 * (real - said), said - real).mean()

    by_hand = [cost(y[folds == f], np.quantile(y[folds != f], 0.9)) for f in np.unique(folds)]
    assert run["baseline"]["late"]["mean"] == pytest.approx(np.mean(by_hand))
    assert run["simple_guess"]["late"] == "best"
    test = sales.final_evaluation(run, by="Ada")
    held = pl.read_parquet(sales.store.path / "splits" / run["split"] / "test.parquet")["y"].to_numpy()
    assert test["simple"]["late"] == pytest.approx(cost(held, np.quantile(y, 0.9)))
    assert test["range"]["verdict"] != "passed"


def test_a_formula_gets_its_best_single_answer_too(sales):
    sales.add_metric("far", formula="mean(abs(actual - predicted) > 20)")
    run = sales.train("ridge", metric="far")
    df = pl.read_parquet(sales.store.path / "splits" / run["split"] / "dev.parquet")
    y, folds = df["y"].to_numpy(), df["__fold"].to_numpy()
    average = np.mean([(np.abs(y[folds == f] - y[folds != f].mean()) > 20).mean() for f in np.unique(folds)])
    assert run["baseline"]["far"]["mean"] < average


def test_costs_of_yes_and_no_and_of_three_classes(tmp_path):
    rng = np.random.default_rng(5)
    y = rng.random(800) < 0.29
    three = np.where(rng.random(800) < 0.6, "a", np.where(rng.random(800) < 0.5, "b", "c"))
    pl.DataFrame({"x": rng.normal(size=800), "y": y, "three": three}).write_csv(tmp_path / "t.csv")
    p = lc.create(tmp_path / "t", task="classification")
    p.add(tmp_path / "t.csv")
    p.roles("t", y="target", three="ignore")
    p.split("t")
    p.add_metric("money", costs={"missed": 9, "false_alarm": 1})
    run = p.train("logistic", metric="money", threshold=0.5)
    assert run["baseline"]["money"]["mean"] == pytest.approx((~y).mean(), abs=0.02)  # always yes
    assert run["simple_guess"] == {"money": "answer"}
    assert "the best single answer" in p.summary(run)["text"]
    tested = p.final_evaluation(run, by="Ada")
    assert tested["range"]["verdict"] != "passed"

    p.roles("t", y="ignore", three="target")
    p.split("t")
    p.add_metric("price", costs={"classes": {"c": 50}})
    run = p.train("logistic", metric="price")
    assert run["baseline"]["price"]["mean"] == pytest.approx((three != "c").mean(), abs=0.02)


def test_a_model_that_learned_without_the_weights_is_scored_with_them(tmp_path):
    rng = np.random.default_rng(6)
    y = np.exp(rng.normal(3, 0.8, 600))
    pl.DataFrame({"x": rng.normal(size=600), "w": y, "y": y}).write_csv(tmp_path / "t.csv")
    p = lc.create(tmp_path / "t", task="regression")
    p.add(tmp_path / "t.csv")
    p.roles("t", y="target", w="weight")
    p.split("t")
    plain, weighted = p.train("ridge", learn_weight=False), p.train("ridge")
    assert plain["baseline"]["rmse"]["mean"] == pytest.approx(weighted["baseline"]["rmse"]["mean"])
    assert plain["baseline"]["rmse"]["mean"] < plain["summary"]["rmse"]["mean"]
