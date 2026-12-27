"""Random forest, SVM, neural network and stack: right by comparison, honest, and usable in the whole app."""

import json
from itertools import combinations
from math import factorial

import lightgbm as lgb
import numpy as np
import polars as pl
import pytest
from fastapi.testclient import TestClient
from test_export import execute
from test_multiclass import medals, start

import lowcodeml as lc
from lowcodeml import PipelineError, insight, registry
from lowcodeml import portable as core
from lowcodeml.cli import main
from lowcodeml.project import read_json
from lowcodeml.scoring import Scorer
from lowcodeml.serve import create_app
from lowcodeml.stream import FileSource, JsonlSink, run_stream

FOREST = {"n_estimators": 20}
NETWORK = {"units": 8, "max_epochs": 25, "learning_rate": 0.01}
SMALL = {
    "random_forest": FOREST,
    "svm": {},
    "neural_network": NETWORK,
    "stack": {
        "models": ["svm", "random_forest", "neural_network"],
        **{f"random_forest.{k}": v for k, v in FOREST.items()},
        **{f"neural_network.{k}": v for k, v in NETWORK.items()},
    },
}
NEW = list(SMALL)


def table(rows=300, classes=2, seed=0):
    rng = np.random.default_rng(seed)
    a, b, city = rng.normal(size=rows), rng.normal(size=rows), rng.choice(["x", "y", "z"], rows)
    signal = a * b + (city == "x") + rng.normal(0, 0.3, rows)
    ranks = signal.argsort().argsort() * classes // rows
    return pl.DataFrame({"a": a, "b": b, "city": city, "t": ranks.astype(str), "n": 100 + 20 * signal})


def spec_for(model, task="classification", classes=2, params=None, **more):
    return {
        "features": ["a", "b", "city"], "prep": {}, "model": model, "task": task, "seed": 0, "threads": 1,
        "target": "t" if task == "classification" else "n",
        "classes": [str(c) for c in range(classes)] if task == "classification" else None,
        "params": core.check_model(model, task, SMALL.get(model, {}) if params is None else params), **more,
    }  # fmt: skip


def model_of(project, run):
    return read_json(project.store.path / "runs" / run["id"] / "model.json")


@pytest.fixture
def houses(tmp_path):
    table().with_row_index("id").drop("t").write_csv(tmp_path / "h.csv")
    p = lc.create(tmp_path / "houses", task="regression")
    p.add(tmp_path / "h.csv", "h")
    p.roles("h", n="target", id="id")
    p.split("h")
    return p


# ---- the models themselves


@pytest.mark.parametrize("model", NEW)
@pytest.mark.parametrize("kind", ["number", "two", "three"])
def test_it_learns_and_a_row_gets_the_same_answer_alone(model, kind):
    task = "regression" if kind == "number" else "classification"
    classes = 3 if kind == "three" else 2
    df, new = table(600, classes), table(200, classes, seed=1)
    spec = spec_for(model, task, classes)
    fitted = json.loads(json.dumps(core.fit_pipeline(df, spec)))  # what is stored is all there is
    said, _ = core.predict_pipeline(fitted, new)
    alone = np.array([core.predict_pipeline(fitted, new[i])[0][0] for i in range(0, 200, 20)])
    assert np.array_equal(alone, said[::20])
    truth = core.encode_target(new[spec["target"]], spec)
    scores = core.score_metrics(truth, said, task)
    if kind == "number":
        assert scores["r2"] > 0.4
    elif kind == "two":
        assert scores["roc_auc"] > 0.8 and scores["log_loss"] < 0.6
    else:
        assert scores["accuracy"] > 0.5
        assert said.sum(axis=1) == pytest.approx(np.ones(200))


def test_a_forest_is_as_good_as_the_one_in_scikit_learn():
    from sklearn.ensemble import RandomForestRegressor

    df, new = table(1500), table(500, seed=1)
    spec = {**spec_for("random_forest", "regression", params={}), "features": ["a", "b"]}
    ours = core.predict_pipeline(core.fit_pipeline(df, spec), new)[0]
    theirs = RandomForestRegressor(300, min_samples_leaf=3, random_state=0)
    theirs = theirs.fit(df.select("a", "b").to_numpy(), df["n"]).predict(new.select("a", "b").to_numpy())
    error, reference = (np.sqrt(np.mean((new["n"].to_numpy() - p) ** 2)) for p in (ours, theirs))
    assert error < 1.1 * reference


@pytest.mark.parametrize(("rows", "labels"), [(200, 5), (600, 30)])
def test_a_forest_learns_from_labels_in_a_small_table(rows, labels):
    """Labels in any order. The forest knows them nearly as well as if it got what each one stands for as a number."""
    rng = np.random.default_rng(3)
    means = rng.permutation(np.linspace(-4, 4, labels))
    label, noise = rng.integers(0, labels, 3 * rows), rng.normal(size=3 * rows)
    y = means[label] + 1.3 * rng.normal(size=3 * rows)
    params, errors = core.check_model("random_forest", "regression", {}), []
    for column, categorical in ((label.astype(float), [0]), (means[label], [])):
        x = np.column_stack([column, noise])
        model = core._fit_random_forest(params, False, x[:rows], y[:rows], categorical, 0, 1, 1)
        trees = lgb.Booster(model_str=model["texts"][0])
        errors.append(np.sqrt(np.mean((trees.predict(x[rows:]) + model["center"][0] - y[rows:]) ** 2)))
    assert errors[0] < 1.25 * errors[1] and errors[0] < 0.75 * y.std()


def test_a_forest_never_calls_anything_impossible():
    df = pl.DataFrame({"a": np.arange(200.0), "b": 0.0, "city": "x", "t": ["0"] * 100 + ["1"] * 100})
    fitted = core.fit_pipeline(df, spec_for("random_forest"))
    said = core.predict_pipeline(fitted, df)[0]
    assert said.min() == pytest.approx(0.5 / 21) and said.max() == pytest.approx(20.5 / 21)


def test_a_changed_forest_is_refused():
    fitted = core.fit_pipeline(table(), spec_for("random_forest"))
    text = fitted["model"]["texts"][0]
    for bad in (text.replace("average_output\n", ""), text.replace("left_child=1", "left_child=99999", 1)):
        assert bad != text
        fitted["model"]["texts"] = [bad]
        with pytest.raises(PipelineError) as refused:
            core.predict_pipeline(fitted, table())
        assert refused.value.code == "integrity"


@pytest.mark.parametrize("kernel", ["rbf", "linear"])
def test_an_svm_gives_the_scores_of_scikit_learn(kernel):
    """The chances must be one logistic curve over the scores of the plain estimator."""
    from sklearn.svm import SVC, LinearSVC

    df = table()
    fitted = core.fit_pipeline(df, spec_for("svm", params={"kernel": kernel, "C": 2.0}))
    x, y = core.apply_prep(df, fitted["prep"])[0], (df["t"] == "1").to_numpy()
    plain = SVC(C=2.0, gamma="scale") if kernel == "rbf" else LinearSVC(C=2.0, dual=False, max_iter=5000)
    scores = plain.fit(x, y).decision_function(x)
    chance = core.predict_pipeline(fitted, df)[0]
    slope, shift = np.polyfit(scores, np.log(chance / (1 - chance)), 1)
    assert np.log(chance / (1 - chance)) == pytest.approx(slope * scores + shift, abs=1e-6)
    assert slope > 0


def test_an_svm_for_numbers_matches_scikit_learn():
    from sklearn.svm import SVR

    df = table()
    fitted = core.fit_pipeline(df, spec_for("svm", "regression"))
    x, y = core.apply_prep(df, fitted["prep"])[0], df["n"].to_numpy()
    plain = SVR(gamma="scale").fit(x, (y - y.mean()) / y.std())
    assert core.predict_pipeline(fitted, df)[0] == pytest.approx(plain.predict(x) * y.std() + y.mean())


def test_a_large_table_is_refused_by_the_curved_svm_only(monkeypatch):
    monkeypatch.setattr(core, "SVM_ROWS", 100)
    with pytest.raises(PipelineError, match="too slow for 300 training rows"):
        core.fit_pipeline(table(), spec_for("svm"))
    core.fit_pipeline(table(), spec_for("svm", params={"kernel": "linear"}))


def test_a_network_stops_where_the_error_on_left_out_rows_is_lowest():
    params = {"units": 32, "max_epochs": 200, "learning_rate": 0.02}
    spec = spec_for("neural_network", params=params)
    learning = core.fit_pipeline(table(120), spec)["model"]["learning"]
    assert learning["best"] == int(np.argmin(learning["validation"])) + 1
    assert len(learning["validation"]) == len(learning["training"]) == learning["best"] + 15 < 200
    assert learning["training"][-1] < learning["training"][0]


# ---- learning only from rows that may be used


@pytest.mark.parametrize("strategy", ["group", "time"])
def test_the_inner_check_follows_the_split(strategy):
    df = table().with_columns(who=pl.Series(np.arange(300) % 30), when=pl.Series(np.arange(300) // 3))
    split = {"strategy": strategy, strategy: "who" if strategy == "group" else "when", "folds": 5}
    mask = np.arange(300) < 240
    masks = core.inner_folds(df, spec_for("svm", split=split), mask, 5)
    rows = df.filter(pl.Series(mask))
    assert len(masks) == 5
    for learn, check in masks:
        assert len(learn) == 240 and not (learn & check).any()
        if strategy == "group":
            assert not set(rows["who"].filter(pl.Series(learn))) & set(rows["who"].filter(pl.Series(check)))
        else:
            assert rows["when"].filter(pl.Series(learn)).max() < rows["when"].filter(pl.Series(check)).min()


@pytest.mark.parametrize("model", NEW)
def test_validation_rows_do_not_change_the_model(model):
    df, mask = table(), np.arange(300) < 200
    changed = df.with_columns(
        pl.when(pl.Series(mask)).then("a").otherwise(1e6).alias("a"),
        pl.when(pl.Series(mask)).then("t").otherwise(pl.lit("0")).alias("t"),
    )
    spec = spec_for(model)
    assert core.fit_pipeline(df, spec, mask) == core.fit_pipeline(changed, spec, mask)


@pytest.mark.parametrize(("role", "column"), [("group", "branch"), ("time", "day")])
def test_group_and_time_splits_train(project, role, column):
    project.roles("people", **{column: role})
    project.split("people", folds=3)
    run = project.train("stack", params=SMALL["stack"])
    assert run["strategy"] == role
    assert column not in run["spec"]["features"]


# ---- stacks


def test_members_score_as_they_do_alone(split):
    run = split.train("stack", params=SMALL["stack"])
    for member in run["members"]:
        alone = split.train(member["model"], params=SMALL[member["model"]])
        assert member["folds"] == alone["folds"]
    assert sum(m["share"] for m in run["members"]) == pytest.approx(1)
    assert len(run["members"][0]["shares"]) == 5


def test_a_stack_is_the_weighted_average_of_its_members():
    df, new = table(), table(50, seed=1)
    spec = spec_for("stack")
    fitted = core.fit_pipeline(df, spec)
    said = [core.predict_pipeline(m, new)[0] for m in core.members_of(fitted)]
    shares = [m["share"] for m in fitted["model"]["members"]]
    assert core.predict_pipeline(fitted, new)[0] == pytest.approx(np.average(said, axis=0, weights=shares))
    equal = core.fit_pipeline(df, spec_for("stack", params={**SMALL["stack"], "combine": "average"}))
    assert [m["share"] for m in equal["model"]["members"]] == [1 / 3] * 3


@pytest.mark.parametrize("task", ["classification", "regression"])
def test_no_other_shares_do_better(task):
    from scipy.optimize import minimize

    rng = np.random.default_rng(0)
    y = rng.integers(0, 2, 400).astype(float) if task == "classification" else rng.normal(size=400)
    noise = rng.normal(size=(400, 3)) * [0.7, 1.0, 3.0]
    said = y[:, None] + noise if task == "regression" else 1 / (1 + np.exp(-(2 * y[:, None] - 1 + 2 * noise)))

    def loss(shares):
        mixed = said @ (np.abs(shares) / np.abs(shares).sum())
        if task == "regression":
            return np.mean((y - mixed) ** 2)
        return -np.mean(np.log(np.where(y == 1, mixed, 1 - mixed)))

    found = core._shares(said, y, {"task": task, "seed": 0})
    assert found.min() >= 0 and found.sum() == pytest.approx(1)
    assert loss(found) <= minimize(loss, np.ones(3) / 3, method="Nelder-Mead").fun + 1e-5


def test_any_mix_can_be_written_in_several_ways():
    text = core.check_model("stack", "regression", {"models": "ridge + svm", "svm.C": 3})
    assert text["models"] == ["ridge", "svm"] and text["svm.C"] == 3 and text["ridge.alpha"] == 1.0
    assert core.check_model("stack", "regression", text) == text
    assert core.member_params(text, "ridge") == {"alpha": 1.0}
    assert core.check_model("stack", "classification", {})["models"] == [
        "logistic",
        "random_forest",
        "lightgbm",
    ]


@pytest.mark.parametrize(
    ("model", "params", "message"),
    [
        ("stack", {"models": ["logistic"]}, "at least two"),
        ("stack", {"models": ["logistic", "logistic"]}, "at least two different"),
        ("stack", {"models": ["logistic", "stack"]}, "cannot use stack"),
        ("stack", {"models": ["logistic", "ridge"]}, "does not support classification"),
        ("stack", {"models": ["logistic", "svm"], "lightgbm.max_depth": 3}, "only models in the stack"),
        ("stack", {"models": ["logistic", "svm"], "svm.depth": 3}, "no setting depth"),
        ("stack", {"combine": "vote"}, "weighted, average"),
        ("svm", {"kernel": "poly"}, "rbf, linear"),
        ("svm", {"C": 0}, "C must be a number"),
        ("svm", {"gamma": "big"}, "gamma must be"),
        ("neural_network", {"layers": "2"}, "layers must be a whole number"),
        ("random_forest", {"subsample": 1.0}, "subsample must be"),
    ],
)
def test_wrong_settings_are_named(split, model, params, message):
    with pytest.raises(PipelineError, match=message):
        split.train(model, params=params)
    assert split.runs() == []


def test_tuning_the_mix_on_the_command_line(split, capsys, monkeypatch):
    monkeypatch.chdir(split.store.path)
    grid = "models=logistic+random_forest,logistic+svm"
    assert main(["train", "stack", "--grid", grid, "--param", "combine=average", "--json"]) == 0
    run = json.loads(capsys.readouterr().out)
    assert [t["params"]["models"] for t in run["trials"]] == [
        ["logistic", "random_forest"],
        ["logistic", "svm"],
    ]


# ---- the rest of the app


@pytest.mark.parametrize("model", NEW)
def test_automatic_preparation_works_with_every_model(split, model):
    """Products, dropped columns and target averages; in a stack every member prepares its own columns."""
    prep = {"interactions": 1, "select": "auto", "categories": "target"}
    run = split.train(model, params=SMALL[model], prep=prep)
    assert run["summary"]["roc_auc"]["mean"] > 0.6
    row = split.explain_row(run, id=int(split.frame("people")["id"][0]))
    assert {c["feature"] for c in row["contributions"]} == {"age", "income", "city"}
    seen = [m["preparation"] for m in run["members"]] if model == "stack" else [run["preparation"]]
    assert all(p["columns"] for p in seen)
    assert split.preview_prep(model, prep)["columns"]


def test_estimated_shap_values_match_the_definition():
    """All orders of three columns by hand, with every typical row, against the estimate."""
    df = table()
    fitted = core.fit_pipeline(df, spec_for("neural_network", "regression", log_target=False))
    names, typical = ["a", "b", "city"], df.head(24).select("a", "b", "city")
    one = df[100]
    center = {"rows": typical.to_dict(as_series=False)}
    why = insight._estimate(fitted, one, center)

    def value(known):
        mixed = typical.with_columns(pl.lit(one[c][0]).alias(c) for c in known)
        return core.predict_pipeline(fitted, mixed)[0].mean()

    for j, name in enumerate(names):
        others = [c for c in names if c != name]
        expected = sum(
            factorial(k) * factorial(2 - k) / 6 * (value([*s, name]) - value(s))
            for k in range(3)
            for s in combinations(others, k)
        )
        assert why.pushes[0, 0, j] == pytest.approx(expected, abs=0.8)  # the target spreads over 25
    assert why.start[0] + why.pushes.sum() == pytest.approx(core.predict_pipeline(fitted, one)[0][0])


@pytest.mark.parametrize("model", NEW)
def test_from_training_to_serving(project, csv, tmp_path, model):
    """Table steps, split, tuning, every explanation, registry, bundle, batch, HTTP, drift and export."""
    project.steps("people", [{"op": "derive", "name": "per_year", "formula": "income / 12"}])
    project.split("people", folds=3)
    run = project.train(model, params=SMALL[model], threshold="best_f1")
    assert run["summary"]["roc_auc"]["mean"] > 0.5
    assert project.compare(run, project.train("logistic"))["comparable"]

    row = project.explain_row(run, id=int(project.frame("people")["id"][0]))
    assert row["scale"] == ("chance" if model == "random_forest" else "log-odds")
    many = project.explain_rows(run, rows=20)
    assert len(many["features"]) == 4 and many["map"]
    assert project.importance(run)["features"]
    assert project.partial_dependence(run, "income")["points"]
    assert project.shap_values(run, rows=10).height == 10

    project.final_evaluation(run, by="Sam")
    version = project.register(run, "churn")
    assert version["version"] == 1
    bundle = tmp_path / "churn.lcml"
    registry.package(registry.resolve(project.store, "churn@1"), bundle)
    new = pl.read_csv(csv).drop("left").head(20)
    new.write_csv(tmp_path / "new.csv")
    direct = project.predict(run, tmp_path / "new.csv", tmp_path / "out.csv", output="both")
    assert direct["rows"] == 20

    opened = registry.OpenBundle(bundle)
    registry.verify(opened.folder)
    rows = new.with_columns(pl.col("day").cast(pl.String)).to_dicts()
    client = TestClient(create_app(opened.folder))
    answer = client.post("/v1/predict", json={"rows": rows})
    said = [r["left_probability"] for r in answer.json()["predictions"]]
    assert said == pytest.approx(pl.read_csv(tmp_path / "out.csv")["left_probability"].to_list())
    assert client.post("/v1/explain", json={"rows": rows[:2]}).status_code == 200
    (tmp_path / "in.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    sinks = JsonlSink(tmp_path / "scored.jsonl"), JsonlSink(tmp_path / "bad.jsonl")
    source = FileSource(tmp_path / "in.jsonl", tmp_path / "at.json")
    run_stream(Scorer(opened.folder), source, *sinks, follow=False)
    assert len((tmp_path / "scored.jsonl").read_text().splitlines()) == 20
    assert project.drift("churn@1", csv, min_rows=100)["status"]

    project.add(tmp_path / "new.csv", "new", like="people")
    project.export(run, tmp_path / "out", score_table="new")
    done = execute(tmp_path / "out")
    assert done.returncode == 0, done.stdout + done.stderr
    wanted = (tmp_path / "out" / "pyproject.toml").read_text()
    assert ("lightgbm" in wanted) == (model in ("random_forest", "stack"))


@pytest.mark.parametrize("model", NEW)
def test_three_classes_from_training_to_explanations(tmp_path, model):
    games = start(tmp_path, medals())
    games.split("medals", folds=3)
    run = games.train(model, params=SMALL[model])
    assert run["summary"]["accuracy"]["mean"] > run["baseline"]["accuracy"]["mean"]
    row = games.explain_row(run, row=1) if games.frame("medals")["__row"][0] == 0 else None
    many = games.explain_rows(run, outcome="gold", rows=10)
    assert many["scale"] == "score"
    assert row is None or row["scale"] == "score"


@pytest.mark.parametrize("model", NEW)
def test_amounts_with_a_log_target(houses, model):
    run = houses.train(model, params=SMALL[model], log_target=True)
    assert run["summary"]["r2"]["mean"] > 0.3
    row = houses.explain_row(run, id=int(houses.frame("h")["id"][0]))
    assert row["scale"] == "log" and np.expm1(row["total"]) == pytest.approx(row["prediction"])


def test_missing_values_can_stay_for_a_forest_but_not_for_the_others(split):
    split.train("random_forest", params=FOREST, prep={"numeric_missing": "keep"})
    with pytest.raises(PipelineError, match="Only tree models"):
        split.train("svm", prep={"numeric_missing": "keep"})


def test_too_many_estimates_are_refused(split, monkeypatch):
    run = split.train("svm")
    monkeypatch.setattr(insight, "MAX_ESTIMATED", 5)
    assert split.shap_values(run, rows=10).height == 5
    with pytest.raises(PipelineError, match="at most 5 rows"):
        split.shap_values(run, rows=None)
