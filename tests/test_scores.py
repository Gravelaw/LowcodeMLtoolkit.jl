"""The scores: the usual ones, the user's own, and the models that learn for them."""

import json
import shutil
import subprocess
import sys

import numpy as np
import polars as pl
import pytest
from conftest import PATIENCE
from sklearn import metrics as m

import lowcodeml as lc
from lowcodeml import portable as core
from lowcodeml import scores, training
from lowcodeml.portable import PipelineError

COSTS = {"missed": 5, "false_alarm": 1}
LIFT = """def lift(actual, predicted):
    "Right answers of yes, per row."
    return float((actual * predicted).mean())
"""


def amounts(rows: int = 600, seed: int = 0) -> pl.DataFrame:
    """Claims: mostly small, some large, never below 0."""
    rng = np.random.default_rng(seed)
    size, kind = rng.normal(size=rows), rng.choice(["a", "b"], rows)
    middle = np.exp(1 + 0.5 * size + 0.6 * (kind == "b"))
    return pl.DataFrame(
        {"size": size, "kind": kind, "claims": rng.poisson(middle), "cost": middle * rng.gamma(2, 0.5, rows)}
    )


@pytest.fixture
def numbers(tmp_path):
    amounts().write_csv(tmp_path / "claims.csv")
    p = lc.create(tmp_path / "numbers", task="regression")
    p.add(tmp_path / "claims.csv")
    p.roles("claims", claims="target", cost="ignore")
    p.split("claims")
    return p


# ---- the usual scores


def test_yes_and_no_scores_are_those_of_scikit_learn():
    rng = np.random.default_rng(1)
    real = rng.integers(0, 2, 500).astype(float)
    chance = np.clip(real * 0.3 + rng.random(500) * 0.7, 0, 1)
    said = chance >= 0.4
    found = core.score_metrics(real, chance, "classification", 0.4)
    expected = {
        "balanced_accuracy": m.balanced_accuracy_score(real, said),
        "specificity": m.recall_score(real, said, pos_label=0),
        "f1": m.f1_score(real, said),
        "f2": m.fbeta_score(real, said, beta=2),
        "f05": m.fbeta_score(real, said, beta=0.5),
        "mcc": m.matthews_corrcoef(real, said),
        "kappa": m.cohen_kappa_score(real, said),
    }
    assert {k: found[k] for k in expected} == pytest.approx(expected)
    assert set(scores.METRICS["classification"]) - set(core.LIST_SCORES) == set(found)


def test_scores_of_numbers_are_those_of_scikit_learn():
    rng = np.random.default_rng(2)
    real = rng.poisson(3, 300) + 1.0
    said = real * 0.5 + rng.random(300) + 1
    found = core.score_metrics(real, said, "regression")
    expected = {
        "median_ae": m.median_absolute_error(real, said),
        "max_error": m.max_error(real, said),
        "mape": m.mean_absolute_percentage_error(real, said),
        "quantile_10": m.mean_pinball_loss(real, said, alpha=0.1),
        "quantile_90": m.mean_pinball_loss(real, said, alpha=0.9),
        "poisson": m.mean_poisson_deviance(real, said),
        "tweedie": m.mean_tweedie_deviance(real, said, power=1.5),
    }
    assert {k: found[k] for k in expected} == pytest.approx(expected)
    assert set(scores.METRICS["regression"]) - set(core.LIST_SCORES) == set(found)
    with_zero = core.score_metrics(np.append(real, 0), np.append(said, 1), "regression")
    assert "mape" not in with_zero and with_zero["poisson"] > 0
    assert "poisson" not in core.score_metrics(real, said - 5, "regression")


@pytest.mark.parametrize("answers", [[1, 1, 1, 1], [0, 0, 0, 0]])
def test_scores_exist_when_a_model_always_says_the_same(answers):
    real, said = np.array([1.0, 0, 1, 0]), np.array(answers, dtype=float)
    found = core.score_metrics(real, said, "classification", 0.5)
    assert (found["mcc"], found["kappa"], found["balanced_accuracy"]) == (0, 0, 0.5)


def test_more_classes_have_scores_for_the_first_few_guesses():
    rng = np.random.default_rng(3)
    real = rng.integers(0, 6, 400).astype(float)
    chance = rng.dirichlet(np.ones(6) * 0.5, 400)
    found = core.score_metrics(real, chance, "classification")
    for n in (2, 3, 5):
        assert found[f"top_{n}_accuracy"] == pytest.approx(m.top_k_accuracy_score(real, chance, k=n))
    assert set(scores.METRICS["multiclass"]) == set(found)
    assert "top_3_accuracy" not in core.score_metrics(real % 3, chance[:, :3], "classification")


@pytest.mark.parametrize("metric", ["f1", "f2", "mcc", "kappa", "balanced_accuracy", "price", "formula"])
def test_the_best_threshold_is_the_best_of_all(metric):
    rng = np.random.default_rng(4)
    real = rng.integers(0, 2, 300).astype(float)
    chance = np.round(np.clip(real * 0.2 + rng.random(300) * 0.8, 0, 1), 2)  # with many equal chances
    own = {
        "price": {"kind": "costs", "better": "lower", "costs": {**COSTS, "found": 0, "cleared": 0}},
        "formula": {"kind": "formula", "better": "higher", "formula": "actual == predicted"},
    }
    if metric == "formula":
        own["formula"]["formula"] = "if_else(actual == predicted, 1, 0)"
    spec = {"task": "classification", "classes": ["no", "yes"], "metrics": own}
    mine = core.own_scores(spec)

    def score(at):
        value = core.score_metrics(real, chance, "classification", at, own=mine)[metric]
        return core.loss(metric, value, spec)

    best = core.best_threshold(real, chance, metric, spec, mine)
    every = min(score(at) for at in [*np.unique(chance), 0.9999999])
    assert score(best) == pytest.approx(every, abs=0.01 if metric == "formula" else 1e-12)
    at, found = core.scores_by_threshold(real, chance, metric, spec, mine, np.arange(1, 100) / 100)
    assert [core.loss(metric, v, spec) for v in found] == pytest.approx([score(t) for t in at])


# ---- models that learn for a score


@pytest.mark.parametrize("level", [0.1, 0.5, 0.9])
def test_the_quantile_model_is_as_good_as_that_of_scikit_learn(level):
    from sklearn.linear_model import QuantileRegressor

    rng = np.random.default_rng(5)
    x = rng.normal(size=(1500, 5))
    y = x @ rng.normal(size=5) + rng.exponential(1, 1500) * (1 + abs(x[:, 0]))
    params = core.check_model("quantile", "regression", {"quantile": level})
    mine = core.predict_model(core.fit_model("quantile", "regression", params, x, y, [], 1, 2), x)
    other = QuantileRegressor(quantile=level, alpha=1e-4).fit(x, y).predict(x)
    exact = core.quantile_error(y, other, level)
    assert core.quantile_error(y, mine, level) == pytest.approx(exact, rel=1e-3)
    assert np.mean(y <= mine) == pytest.approx(level, abs=0.01)


@pytest.mark.parametrize("model", ["lightgbm", "xgboost", "catboost"])
@pytest.mark.parametrize(
    ("objective", "metric"),
    [("absolute", "mae"), ("quantile", "quantile_90"), ("poisson", "poisson"), ("tweedie", "tweedie")],
)
def test_a_model_that_learns_for_a_score_does_better_at_it(numbers, model, objective, metric):
    params = {"n_estimators": 60, "learning_rate": 0.1}
    if model == "xgboost":  # with 60 trees the two goals are still too close in the version for Python 3.11
        params |= {"max_depth": 3, "n_estimators": 150}
    if model == "catboost" and objective == "absolute":  # with few trees its two goals are about even
        params |= {"n_estimators": 400}
    goal = {**params, "objective": objective, **({"quantile": 0.9} if objective == "quantile" else {})}
    aimed = numbers.train(model, params=goal, metric=metric)
    if metric not in ("poisson", "tweedie"):  # without these, some answers are below 0 and have no such score
        usual = numbers.train(model, params=params, metric=metric)
        assert aimed["summary"][metric]["mean"] < usual["summary"][metric]["mean"]
    assert aimed["summary"][metric]["mean"] < aimed["baseline"][metric]["mean"]
    level = aimed["curves"]["level"]
    assert (level is None) == (objective in ("poisson", "tweedie"))
    if objective == "quantile":
        assert level["aim"] == 0.9 and level["share"] == pytest.approx(0.9, abs=0.06)
        assert not any("aims for" in n for n in aimed["notes"])


@pytest.mark.parametrize("family", ["poisson", "tweedie"])
def test_counts_and_amounts_have_a_linear_model(numbers, family, tmp_path):
    from sklearn.linear_model import TweedieRegressor

    run = numbers.train(
        "glm", params={"family": family, "alpha": 0.01}, metric=family, prep={"numeric_missing": "median"}
    )
    assert run["summary"][family]["mean"] < run["baseline"][family]["mean"]
    assert numbers.out_of_fold(run)["predicted"].min() > 0
    rng = np.random.default_rng(0)
    x = rng.normal(size=(300, 3))
    y = rng.poisson(np.exp(x[:, 0])).astype(float)
    params = core.check_model("glm", "regression", {"family": family, "alpha": 0.01})
    mine = core.predict_model(core.fit_model("glm", "regression", params, x, y, [], 1, 1), x)
    power = {"poisson": 1, "tweedie": 1.5}[family]
    other = TweedieRegressor(power=power, link="log", alpha=0.01, max_iter=1000).fit(x, y).predict(x)
    assert mine == pytest.approx(other, rel=1e-3)


@pytest.mark.parametrize(
    ("model", "params"),
    [
        ("glm", {}),
        ("lightgbm", {"objective": "poisson", "n_estimators": 30}),
        ("xgboost", {"objective": "tweedie", "n_estimators": 30}),
    ],
)
def test_reasons_add_up_on_the_logarithm(numbers, model, params):
    run = numbers.train(model, params=params, metric="poisson")
    why = numbers.explain_row(run, row=3)
    assert why["scale"] == "log"
    assert np.exp(why["total"]) == pytest.approx(why["prediction"], rel=1e-4)
    assert np.exp(why["start"]) == pytest.approx(why["start_prediction"], rel=1e-4)
    shap = numbers.explain_rows(run)
    assert shap["scale"] == "log"


@pytest.mark.parametrize("model", ["logistic", "random_forest", "svm", "lightgbm", "xgboost", "catboost"])
def test_class_weights_find_more_of_a_rare_class(tmp_path, model):
    rng = np.random.default_rng(6)
    x = rng.normal(size=700)
    rare = x + rng.normal(size=700) > 2
    pl.DataFrame({"x": x, "z": rng.normal(size=700), "rare": np.where(rare, "yes", "no")}).write_csv(
        tmp_path / "rare.csv"
    )
    p = lc.create(tmp_path / model, task="classification")
    p.add(tmp_path / "rare.csv")
    p.roles("rare", rare="target")
    p.split("rare", folds=3)
    small = {"n_estimators": 40} if model in ("random_forest", "lightgbm", "xgboost", "catboost") else {}
    if model == "random_forest":
        small["max_depth"] = 4
    plain, fair = (
        p.train(model, params={**small, "class_weight": how}, metric="balanced_accuracy")
        for how in ("none", "balanced")
    )
    assert fair["summary"]["recall"]["mean"] > plain["summary"]["recall"]["mean"] + 0.1
    assert fair["summary"]["balanced_accuracy"]["mean"] > plain["summary"]["balanced_accuracy"]["mean"]
    assert any("chance" in n for n in fair["notes"])


def test_a_logistic_model_with_weights_is_that_of_scikit_learn():
    from sklearn.linear_model import LogisticRegression

    rng = np.random.default_rng(7)
    x = rng.normal(size=(400, 3))
    y = (x[:, 0] + rng.normal(size=400) > 1.3).astype(float)
    spec = {"task": "classification", "classes": ["0", "1"], "params": {"class_weight": "balanced"}}
    weight = core.sample_weights(spec, y)
    params = core.check_model("logistic", "classification", {"class_weight": "balanced"})
    fitted = core.fit_model("logistic", "classification", params, x, y, [], 1, 1, weight=weight)
    other = LogisticRegression(class_weight="balanced", max_iter=1000).fit(x, y)
    assert fitted["coef"] == pytest.approx(other.coef_[0].tolist(), rel=1e-2)


def test_goals_that_do_not_fit_are_refused_with_advice(numbers, split):
    many = {"n_estimators": 10}
    with pytest.raises(PipelineError, match="never 0"):
        numbers.train("lightgbm", params={**many, "objective": "percentage"})
    with pytest.raises(PipelineError, match="some are 0"):
        numbers.train("ridge", metric="mape")
    with pytest.raises(PipelineError, match="log target"):
        numbers.train("lightgbm", params={**many, "objective": "poisson"}, log_target=True)
    with pytest.raises(PipelineError, match="does not suit this model"):
        numbers.train("ridge", metric="poisson")
    with pytest.raises(PipelineError, match="objective"):
        split.train("lightgbm", params={"objective": "poisson"})
    with pytest.raises(PipelineError, match="costs"):
        split.train("logistic", params={"class_weight": "costs"})
    with pytest.raises(PipelineError, match="no threshold is best"):
        split.train("logistic", threshold="best")
    run = numbers.train("ridge", metric="quantile_90")
    assert any("90% level" in n and "quantile" in n for n in run["notes"])


# ---- the user's own scores


def test_costs_are_worked_out_for_old_runs_and_choose_the_next(split):
    old = split.train("logistic")
    before = (split.store.path / "runs" / old["id"] / "run.json").read_bytes()
    made = split.add_metric("Cost 5:1", costs=COSTS)
    assert made["runs"] == [old["id"]]
    assert (split.store.path / "runs" / old["id"] / "run.json").read_bytes() == before
    old = training.get_run(split.store, old["id"])
    rows = split.out_of_fold(old)
    per_fold = [
        np.mean(
            [
                5 if a and p < 0.5 else 1 if not a and p >= 0.5 else 0
                for a, p in f.select("actual", "predicted").iter_rows()
            ]
        )
        for f in rows.sort("__fold", maintain_order=True).partition_by("__fold", maintain_order=True)
    ]
    assert [f["Cost 5:1"] for f in old["folds"]] == pytest.approx(per_fold)
    # Always the cheaper answer: yes to everybody costs 1 for each no, and no to everybody 5 for each yes.
    yes = rows["actual"].mean()
    assert old["baseline"]["Cost 5:1"]["mean"] == pytest.approx(min(1 - yes, 5 * yes), abs=0.02)

    new = split.train("logistic", metric="Cost 5:1", threshold="best")
    assert new["spec"]["threshold"] < 0.4  # missing a yes is dear, so yes is said sooner
    assert new["summary"]["Cost 5:1"]["mean"] < old["summary"]["Cost 5:1"]["mean"]
    curve = new["curves"]["thresholds"]
    assert curve["metric"] == "Cost 5:1" and len(curve["score"]) == 99
    assert new["explanation"]["metric"] == "Cost 5:1"
    found = split.compare(old, new, metric="Cost 5:1")
    assert found["runs"][1]["difference"] < 0 and not found["higher_is_better"]
    assert split.final_evaluation(new)["scores"]["Cost 5:1"] > 0
    assert {"value", "rows", "Cost 5:1"} <= split.slices(new, "city")["groups"][0].keys()
    ages = [g["value"] for g in split.slices(new, "age")["groups"] if g["value"] != "(missing)"]
    assert ages[0].startswith("up to ") and ages[-1].startswith("over ") and " to " not in ages[-1]
    assert [float(a.split()[1]) for a in ages[1:]] == sorted(float(a.split()[1]) for a in ages[1:])


def test_a_grid_is_ranked_by_the_score_of_the_user(split):
    split.add_metric("Right yes", formula="if_else(actual == 1 and predicted == 1, 1, 0)", better="higher")
    run = split.tune(
        "logistic", {"C": [0.0001, 1.0]}, metric="Right yes", params={"class_weight": "balanced"}
    )
    means = [t["mean"] for t in run["trials"]]
    assert means[run["best_trial"] - 1] == max(means)
    split.add_metric("Wrong yes", formula="if_else(actual == 1 and predicted == 1, 1, 0)", better="lower")
    run = split.tune(
        "logistic", {"C": [0.0001, 1.0]}, metric="Wrong yes", params={"class_weight": "balanced"}
    )
    means = [t["mean"] for t in run["trials"]]
    assert means[run["best_trial"] - 1] == min(means)


def test_weak_trials_are_stopped_by_the_score_of_the_user(split, monkeypatch):
    monkeypatch.setattr(training, "SMALL_TABLE", 100)
    split.add_metric("Cost 5:1", costs=COSTS)
    run = split.tune(
        "logistic", {"C": [0.0001, 0.01, 0.1, 1.0]}, metric="Cost 5:1", threshold="best", stop_weak=True
    )
    assert sum(t["mean"] is None for t in run["trials"]) >= 1
    first = {t["trial"]: t["first_fold"] for t in run["trials"]}
    assert first[run["best_trial"]] <= max(first.values())


def test_a_formula_is_checked_before_it_is_kept(split, numbers):
    for formula, words in (
        ("actual - nothing", "nothing"),
        ("mean(chance", "formula"),
        ("1 / 0", "answers of the model"),
        ("log(0 * chance) * 0 / 0", "usable number"),
        ("'text'", "answers of the model"),
    ):
        with pytest.raises(PipelineError, match=f"(?i){words}"):
            split.add_metric("Mine", formula=formula)
    with pytest.raises(PipelineError):
        numbers.add_metric("Mine", formula="chance")  # numbers have no chance
    made = numbers.add_metric("Trimmed", formula="quantile(abs(actual - predicted), 0.9)")
    run = numbers.train("ridge", metric="Trimmed")
    assert made["for"] == "numbers"
    for fold, rows in zip(
        run["folds"],
        numbers.out_of_fold(run)
        .sort("__fold", maintain_order=True)
        .partition_by("__fold", maintain_order=True),
        strict=True,
    ):
        gap = np.abs(rows["actual"].to_numpy() - rows["predicted"].to_numpy())
        assert fold["Trimmed"] == pytest.approx(np.quantile(gap, 0.9))


def test_costs_must_make_sense(split):
    for costs in (
        {"missed": -1},
        {"missed": "a lot"},
        {"wrong": 1},
        {"missed": 1, "found": 2},
        {"missed": float("nan")},
    ):
        with pytest.raises(PipelineError):
            split.add_metric("Mine", costs=costs)
    for name in ("f1", "rows", "", "a/b", "x" * 60, "LOG_LOSS"):
        with pytest.raises(PipelineError):
            split.add_metric(name, costs=COSTS)
    with pytest.raises(PipelineError, match="either"):
        split.add_metric("Mine", costs=COSTS, formula="actual")


def test_a_name_keeps_its_meaning(split):
    split.add_metric("Mine", costs=COSTS)
    split.add_metric("Mine", costs={"missed": 2})  # no run used it yet
    run = split.train("logistic", metric="Mine")
    with pytest.raises(PipelineError, match="another 'Mine'"):
        split.add_metric("Mine", costs=COSTS)
    split.remove_metric("Mine")
    assert split.metrics() == {}
    assert training.get_run(split.store, run["id"])["summary"]["Mine"]["mean"] > 0  # the run keeps its score
    split.add_metric("Mine", costs={"missed": 2})


def test_errors_that_cost_more_on_one_side_ask_for_a_level(numbers):
    numbers.add_metric("Empty shelf", costs={"too_low": 9, "too_high": 1})
    usual = numbers.train("lightgbm", params={"n_estimators": 60}, metric="Empty shelf")
    assert any("quantile=0.9" in n for n in usual["notes"])
    goal = scores.aims("Empty shelf", numbers.metrics()["Empty shelf"])
    assert goal == {"objective": "quantile", "quantile": 0.9}
    aimed = numbers.train("lightgbm", params={"n_estimators": 60, **goal}, metric="Empty shelf")
    assert aimed["summary"]["Empty shelf"]["mean"] < usual["summary"]["Empty shelf"]["mean"]


def test_costs_per_class(tmp_path):
    rng = np.random.default_rng(8)
    x = rng.normal(size=600)
    kind = np.select([x + rng.normal(size=600) > 1, x < -0.5], ["high", "low"], "middle")
    pl.DataFrame({"x": x, "z": rng.normal(size=600), "kind": kind}).write_csv(tmp_path / "kinds.csv")
    p = lc.create(tmp_path / "kinds", task="classification")
    p.add(tmp_path / "kinds.csv")
    p.roles("kinds", kind="target")
    with pytest.raises(PipelineError, match="Split"):
        p.add_metric("Mix-ups", costs={"classes": {"high": 5}})
    p.split("kinds")
    p.add_metric("Mix-ups", costs={"classes": {"high": 5}, "pairs": {"low": {"high": 9}}})
    with pytest.raises(PipelineError, match="purple"):
        p.add_metric("Other", costs={"classes": {"purple": 5}})
    usual, aimed = (
        p.train("logistic", metric="Mix-ups", params={"class_weight": w}) for w in ("none", "costs")
    )
    rows = p.out_of_fold(usual)
    price = {
        ("low", "high"): 9,
        ("low", "middle"): 1,
        ("middle", "low"): 1,
        ("middle", "high"): 1,
        ("high", "low"): 5,
        ("high", "middle"): 5,
    }
    by_hand = [
        np.mean([price.get(pair, 0) for pair in f.select("actual", "predicted").iter_rows()])
        for f in rows.sort("__fold", maintain_order=True).partition_by("__fold", maintain_order=True)
    ]
    assert [f["Mix-ups"] for f in usual["folds"]] == pytest.approx(by_hand)
    assert aimed["summary"]["Mix-ups"]["mean"] < usual["summary"]["Mix-ups"]["mean"]
    p.add_metric("Sure", formula="if_else(actual == 'high', 2, 1) * (1 - chance)")
    assert p.train("logistic", metric="Sure")["summary"]["Sure"]["mean"] > 0


# ---- Python


def test_python_runs_only_after_the_user_allowed_that_very_file(split, user_folder):
    code = split.store.path / "metrics.py"
    code.write_text(LIFT + f"\nopen({str(user_folder / 'ran')!r}, 'a').write('x')\n")
    with pytest.raises(PipelineError, match="not been allowed"):
        split.add_metric("Lift", function="lift", better="higher")
    assert scores.metric_code(split.store)["functions"] == {"lift": "Right answers of yes, per row."}
    assert not (user_folder / "ran").exists()  # looking at it runs nothing
    split.add_metric("Lift", function="lift", better="higher", allow_code=True)
    assert (user_folder / "ran").exists()
    run = split.train("logistic", metric="Lift")
    assert (split.store.path / "runs" / run["id"] / "metrics.py").read_text() == code.read_text()
    rows = (
        split.out_of_fold(run).sort("__fold", maintain_order=True).partition_by("__fold", maintain_order=True)
    )
    expected = [float((f["actual"] * (f["predicted"] >= 0.5)).mean()) for f in rows]
    assert [f["Lift"] for f in run["folds"]] == pytest.approx(expected)

    (user_folder / "ran").unlink()
    code.write_text(code.read_text() + "# changed\n")
    with pytest.raises(PipelineError, match="changed since"):
        split.train("logistic", metric="Lift")
    run = split.train("logistic")
    assert "Lift" not in run["summary"] and any("left out" in n for n in run["notes"])
    assert not (user_folder / "ran").exists()


def test_a_project_from_someone_else_brings_no_permission(split, tmp_path, monkeypatch):
    (split.store.path / "metrics.py").write_text(LIFT)
    split.add_metric("Lift", function="lift", better="higher", allow_code=True)
    run = split.train("logistic", metric="Lift")
    monkeypatch.setenv("ITHAX_ML_HOME", str(tmp_path / "another-computer"))
    with pytest.raises(PipelineError, match="not been allowed"):
        split.final_evaluation(run)
    assert training.get_split(split.store)["evaluations"] == []  # the test rows stayed closed
    assert split.slices(run, "city")["metric"] == "log_loss"  # a page never runs the user's code
    split.explain_rows(run)
    split.compare(run, split.train("baseline"), metric="log_loss")


def test_mistakes_in_python_are_explained(split):
    code = split.store.path / "metrics.py"
    for text, words in (
        ("def f(actual, predicted):\n    return 1 / 0\n", "ZeroDivisionError"),
        ("def f(actual, predicted):\n    return None\n", "failed"),
        ("def g(actual, predicted):\n    return 1\n", "no function"),
        ("def f(:\n", "no function|cannot be read"),
        ("raise SystemError('at import')\ndef f(a, b): return 1\n", "at import"),
    ):
        code.write_text(text)
        with pytest.raises(PipelineError, match=words):
            split.add_metric("Mine", function="f", allow_code=True)
    code.write_text("def f(actual, predicted):\n    actual[:] = 0\n    return float(predicted.mean())\n")
    split.add_metric("Mine", function="f", uses="chances", allow_code=True)
    assert split.train("logistic")["summary"]["log_loss"]["mean"] < 0.7  # it got a copy


def test_a_changed_metrics_py_scores_all_runs_again(split):
    code = split.store.path / "metrics.py"
    code.write_text(LIFT)
    split.add_metric("Lift", function="lift", better="higher", allow_code=True)
    first = split.train("logistic")
    code.write_text(LIFT.replace(".mean()", ".sum()"))
    scores.allow_code(split.store, scores.metric_code(split.store)["sha256"])
    second = split.train("lightgbm", params={"n_estimators": 20})
    with pytest.raises(PipelineError, match="different definitions"):
        split.compare(first, second, metric="Lift")
    assert scores.score_runs(split.store)["runs"] == [first["id"]]
    assert split.compare(first, second, metric="Lift")["runs"][0]["score"]["mean"] > 1


# ---- in the rest of the app


def test_an_export_works_out_the_same_scores(split, tmp_path):
    (split.store.path / "metrics.py").write_text(LIFT)
    split.add_metric("Lift", function="lift", better="higher", allow_code=True)
    split.add_metric("Cost 5:1", costs=COSTS)
    run = split.train("logistic", metric="Cost 5:1", threshold="best")
    out = tmp_path / "exported"
    split.export(run, out)
    assert (out / "metrics.py").read_text() == LIFT
    done = subprocess.run(
        [sys.executable, "run.py"], cwd=out, capture_output=True, text=True, timeout=PATIENCE
    )
    assert done.returncode == 0, done.stderr
    assert "Lift" in done.stdout and "Cost 5:1" in done.stdout


def test_a_registered_model_carries_no_code(split):
    (split.store.path / "metrics.py").write_text(LIFT)
    split.add_metric("Lift", function="lift", better="higher", allow_code=True)
    run = split.train("logistic", metric="Lift")
    made = split.register(run, "churn")
    folder = split.store.path / "models" / "churn" / f"{made['version']:04d}"
    assert folder.is_dir() and not list(folder.rglob("metrics.py"))
    from lowcodeml import registry, watch
    from lowcodeml.scoring import Scorer

    assert watch._metric(Scorer(folder)) == "accuracy"
    assert [
        g["passed"] for g in registry.gates(split.store, "churn", 1) if g["gate"].startswith("better than")
    ] == [False]  # by this score, yes to everybody is hard to beat


def test_a_live_model_is_followed_by_what_its_mistakes_cost(split):
    from lowcodeml import watch
    from lowcodeml.scoring import Scorer

    split.add_metric("Cost 5:1", costs=COSTS)
    run = split.train("logistic", metric="Cost 5:1", threshold="best")
    made = split.register(run, "churn")
    scorer = Scorer(split.store.path / "models" / "churn" / f"{made['version']:04d}")
    assert watch._metric(scorer) == "Cost 5:1"
    rows = split.out_of_fold(run).select(real=pl.col("actual"), a=pl.col("predicted"))
    found = watch._accuracy(scorer, rows, "Cost 5:1", 0.0)
    assert found["score"] > 0 and found["worse"]


def test_forecasts_have_the_new_scores_and_those_of_the_user(tmp_path):
    rng = np.random.default_rng(9)
    days = pl.date_range(pl.date(2023, 1, 1), pl.date(2023, 12, 31), eager=True)
    sold = 50 + 10 * np.sin(np.arange(365) * 2 * np.pi / 7) + rng.normal(0, 4, 365)
    pl.DataFrame({"day": days, "sold": sold}).write_csv(tmp_path / "shop.csv")
    p = lc.create(tmp_path / "shop", task="forecasting")
    p.add(tmp_path / "shop.csv")
    p.roles("shop", sold="target", day="time")
    p.split("shop", horizon=14)
    old = p.train("ridge")
    assert set(scores.METRICS["forecasting"]) <= set(old["summary"])
    p.add_metric("Shelf", costs={"too_low": 4, "too_high": 1})
    old = training.get_run(p.store, old["id"])
    rows = p.out_of_fold(old).sort("__fold", maintain_order=True).partition_by("__fold", maintain_order=True)
    gaps = [f["actual"].to_numpy() - f["predicted"].to_numpy() for f in rows]
    assert [f["Shelf"] for f in old["folds"]] == pytest.approx(
        [np.mean(np.where(g > 0, 4 * g, -g)) for g in gaps]
    )
    assert [f["bias"] for f in old["folds"]] == pytest.approx([-g.mean() for g in gaps])
    assert old["baseline"]["Shelf"]["mean"] > 0
    small = {"n_estimators": 60, "learning_rate": 0.1}
    usual = p.train("lightgbm", params=small, metric="Shelf")
    assert any("80% level" in n for n in usual["notes"])
    aimed = p.train("lightgbm", params={**small, "objective": "quantile", "quantile": 0.8}, metric="Shelf")
    assert aimed["curves"]["level"]["share"] > usual["curves"]["level"]["share"]
    assert p.tune("ridge", {"alpha": [0.1, 1000.0]}, metric="bias")["best_trial"] in (1, 2)
    assert "Shelf" in p.final_evaluation(aimed)["scores"]


@pytest.mark.parametrize("metric", ["silhouette", "davies_bouldin", "calinski_harabasz"])
def test_the_number_of_groups_follows_the_chosen_score(tmp_path, metric):
    rng = np.random.default_rng(10)
    middles = np.array([[0, 0], [8, 0], [0, 8]])
    x = np.vstack([c + rng.normal(size=(60, 2)) for c in middles])
    pl.DataFrame({"a": x[:, 0], "b": x[:, 1]}).write_csv(tmp_path / "spots.csv")
    p = lc.create(tmp_path / "spots", task="analysis")
    p.add(tmp_path / "spots.csv")
    run = p.find_groups("spots", metric=metric)
    assert run["spec"]["params"]["groups"] == 3 and run["chosen_by"] == metric
    values = [t[metric] for t in run["trials"]]
    chosen = next(t[metric] for t in run["trials"] if t["chosen"])
    assert chosen == (min if metric == "davies_bouldin" else max)(values)
    assert {"silhouette", "davies_bouldin", "calinski_harabasz"} <= set(run["summary"])
    with pytest.raises(PipelineError, match="bic"):
        p.find_groups("spots", metric="f1", method="gaussian_mixture")


def test_runs_from_before_get_the_new_scores(split):
    run = split.train("logistic")
    path = split.store.path / "runs" / run["id"] / "run.json"
    old = json.loads(path.read_text())
    kept = {"log_loss", "roc_auc", "pr_auc", "brier", "accuracy", "f1", "precision", "recall"}
    old["folds"] = [{k: v for k, v in f.items() if k in kept} for f in old["folds"]]
    for part in ("summary", "baseline"):
        old[part] = {k: v for k, v in old[part].items() if k in kept}
    del old["spec"]["metrics"], old["spec"]["metric"], old["threshold_rule"]
    path.write_text(json.dumps(old))
    assert "mcc" not in training.get_run(split.store, run["id"])["summary"]
    assert scores.score_runs(split.store)["runs"] == [run["id"]]
    again = training.get_run(split.store, run["id"])
    assert again["summary"]["mcc"]["mean"] == pytest.approx(run["summary"]["mcc"]["mean"])
    assert again["baseline"]["mcc"]["mean"] == pytest.approx(run["baseline"]["mcc"]["mean"])
    shutil.rmtree(split.store.path / "scores")
    assert "mcc" not in training.get_run(split.store, run["id"])["summary"]


def test_a_score_can_be_tried_before_it_is_kept(split):
    run = split.train("logistic")
    found = scores.try_metric(split.store, run["id"], costs=COSTS)
    assert found["best"]["score"] < found["score"] and found["best"]["threshold"] < 0.5
    assert split.metrics() == {}
    plain = scores.try_metric(split.store, run["id"], formula="mean(abs(actual - chance))")
    assert "best" not in plain
