"""Explanations are compared with their definition: brute-force Shapley values, and scikit-learn."""

from itertools import combinations
from math import factorial

import numpy as np
import polars as pl
import pytest
from test_multiclass import NAMES, SMALL, medals, start

import lowcodeml as lc
from lowcodeml import PipelineError, store_files
from lowcodeml import portable as core
from lowcodeml.cli import main
from lowcodeml.insight import _contributions
from lowcodeml.project import read_json, write_json

TREES = {"n_estimators": 30}


def model_of(project, run):
    return read_json(project.store.path / "runs" / run["id"] / "model.json")


def logit(p):
    return np.log(p / (1 - p))


@pytest.mark.parametrize("model", ["logistic", "lightgbm", "xgboost"])
def test_the_parts_add_up_to_the_prediction(split, model):
    if model == "xgboost":
        pytest.importorskip("xgboost")
    run = split.train(model, params=TREES if model != "logistic" else {})
    dev = split.frame("people")
    predicted = core.predict_pipeline(model_of(split, run), dev)[0]
    held_out = dict(split.out_of_fold(run).select("__row", "predicted").iter_rows())
    for i in (0, 7, 100):
        row = split.explain_row(run, id=dev["id"][i])
        assert row["row"] == dev["__row"][i] + 1
        assert row["prediction"] == pytest.approx(predicted[i])
        pushes = sum(p["contribution"] for p in row["contributions"])
        assert row["start"] + pushes == pytest.approx(logit(predicted[i]), abs=1e-4)
        assert {p["feature"]: p["value"] for p in row["contributions"]} == {
            c: dev[c][i] for c in ("age", "income", "city")
        }
        assert row["actual"] == ("yes" if dev["left"][i] else "no")
        assert row["outcome"] == "yes"
        assert row["held_out"] == held_out[dev["__row"][i]]


def test_linear_values_are_shapley_values(split):
    """Shapley's definition: average over all orders, with unknown columns replaced by the average row."""
    run = split.train("logistic")
    fitted, dev = model_of(split, run), split.frame("people")
    x = core.apply_prep(dev, fitted["prep"])[0]
    usual, one, weights = x.mean(axis=0), x[5], np.array(fitted["model"]["coef"])
    n = len(one)

    def value(known):
        mixed = usual.copy()
        mixed[list(known)] = one[list(known)]
        return weights @ mixed

    expected = np.zeros(n)
    for j in range(n):
        others = [i for i in range(n) if i != j]
        for size in range(n):
            share = factorial(size) * factorial(n - size - 1) / factorial(n)
            expected[j] += share * sum(value((*s, j)) - value(s) for s in combinations(others, size))
    values = _contributions(fitted, x[5:6], usual)[0, 0]
    assert values[:-1] == pytest.approx(expected)


def test_a_tree_gives_the_values_worked_out_by_hand(tmp_path):
    """One split: 60 rows at 0 and 40 rows at 10. The start is the average, the split column gets the rest."""
    rng = np.random.default_rng(0)
    x = np.repeat([0.0, 1.0], [60, 40])
    table = pl.DataFrame({"x": x, "noise": rng.normal(size=100), "y": 10 * x})
    table.write_csv(tmp_path / "t.csv")
    p = lc.create(tmp_path / "one", task="regression")
    p.add(tmp_path / "t.csv", "t")
    p.roles("t", y="target")
    p.split("t", test_size=0)
    settings = {"n_estimators": 1, "learning_rate": 1.0, "num_leaves": 2}
    run = p.train("lightgbm", params=settings)
    row = p.explain_row(run, row=100)
    assert row["start"] == pytest.approx(4.0)
    assert row["prediction"] == pytest.approx(10.0)
    assert {c["feature"]: c["contribution"] for c in row["contributions"]} == pytest.approx(
        {"x": 6.0, "noise": 0.0}
    )
    assert row["scale"] == "target" and row["actual"] == 10.0 and row["outcome"] is None


def test_a_log_target_adds_up_in_logs_and_answers_in_units(tmp_path):
    rng = np.random.default_rng(1)
    size = rng.uniform(10, 100, 200)
    price = np.exp(3 + 0.02 * size + rng.normal(0, 0.1, 200))
    pl.DataFrame({"size": size, "price": price}).write_csv(tmp_path / "h.csv")
    p = lc.create(tmp_path / "h", task="regression")
    p.add(tmp_path / "h.csv", "h")
    p.roles("h", price="target")
    p.split("h", test_size=0)
    run = p.train("ridge", log_target=True)
    row = p.explain_row(run, row=3)
    assert row["scale"] == "log" and row["actual"] == pytest.approx(price[2])
    assert np.expm1(row["total"]) == pytest.approx(row["prediction"])


def test_locked_test_rows_are_not_explained(split):
    run = split.train("logistic")
    folder = split.store.path / "splits" / run["split"]
    locked = store_files.read(folder / "test")
    store_files.find(folder / "test").unlink()
    with pytest.raises(PipelineError, match="Locked test rows"):
        split.explain_row(run, id=locked["id"][0])
    with pytest.raises(PipelineError, match="Locked test rows"):
        split.explain_row(run, row=locked["__row"][0] + 1, table="people")
    split.partial_dependence(run, "age")
    split.largest_errors(run)


def test_new_rows_go_through_the_table_steps(project, tmp_path):
    project.steps("people", [{"op": "derive", "name": "per_year", "formula": "income / age"}])
    project.split("people")
    run = project.train("lightgbm", params=TREES, features=["per_year", "city"])
    new = pl.DataFrame(
        {"id": [901, 902], "age": [50, 40], "income": [100.0, 20.0], "city": ["Oslo", "Paris"]}
    )
    new.write_csv(tmp_path / "new.csv")
    project.add(tmp_path / "new.csv", "new")
    row = project.explain_row(run, id=902, table="new")
    assert row == project.explain_row(run, row=2, table="new")
    assert {p["feature"]: p["value"] for p in row["contributions"]} == {"per_year": 0.5, "city": "Paris"}
    assert row["id"] == 902 and row["actual"] is None and row["held_out"] is None
    assert row["notes"] == ["city: this label was never seen in training."]
    with pytest.raises(PipelineError, match="no row with id '1' in 'new'"):
        project.explain_row(run, id=1, table="new")


def test_mistakes_in_the_question_are_explained(split):
    run = split.train("logistic")
    with pytest.raises(PipelineError, match="either the id"):
        split.explain_row(run)
    with pytest.raises(PipelineError, match="either the id"):
        split.explain_row(run, id=1, row=1)
    with pytest.raises(PipelineError, match="not an input of run 0001"):
        split.partial_dependence(run, "left")
    with pytest.raises(PipelineError, match="same answer"):
        split.explain_row(split.train("baseline"), row=1)


def test_largest_errors_come_first(split):
    run = split.train("logistic")
    rows = split.out_of_fold(run).with_columns((pl.col("actual") - pl.col("predicted")).abs().alias("gap"))
    worst = split.largest_errors(run, 5)
    assert [w["row"] - 1 for w in worst] == rows.sort("gap", descending=True)["__row"].head(5).to_list()
    names = dict(split.frame("people").select("__row", "left").iter_rows())
    assert [w["actual"] for w in worst] == ["yes" if names[w["row"] - 1] else "no" for w in worst]


def test_partial_dependence_matches_scikit_learn(tmp_path):
    from sklearn.inspection import partial_dependence
    from sklearn.linear_model import LinearRegression

    rng = np.random.default_rng(2)
    a, b = rng.integers(0, 6, 150).astype(float), rng.normal(size=150)
    y = 3 * a - 2 * b + rng.normal(0, 0.1, 150)
    pl.DataFrame({"a": a, "b": b, "y": y}).write_csv(tmp_path / "t.csv")
    p = lc.create(tmp_path / "t", task="regression")
    p.add(tmp_path / "t.csv", "t")
    p.roles("t", y="target")
    p.split("t", test_size=0)
    ours = p.partial_dependence(p.train("linear"), "a")
    x = np.column_stack([a, b])
    theirs = partial_dependence(LinearRegression().fit(x, y), x, [0], kind="average")
    assert [q["value"] for q in ours["points"]] == theirs["grid_values"][0].tolist()
    assert [q["prediction"] for q in ours["points"]] == pytest.approx(theirs["average"][0])


def test_partial_dependence_of_labels_dates_and_missing_values(project):
    project.roles("people", day="feature")
    project.split("people")
    run = project.train("lightgbm", params=TREES)
    fitted, dev = model_of(project, run), project.frame("people")

    def average(column, value):
        same = dev.with_columns(pl.lit(value, dtype=dev[column].dtype).alias(column))
        return core.predict_pipeline(fitted, same)[0].mean()

    city = project.partial_dependence(run, "city")
    assert city["kind"] == "label" and city["missing"] is None and city["outcome"] == "yes"
    assert {q["value"]: q["rows"] for q in city["points"]} == dict(dev["city"].value_counts().iter_rows())
    for q in city["points"]:
        assert q["prediction"] == pytest.approx(average("city", q["value"]))
    age = project.partial_dependence(run, "age", points=8)
    assert len(age["points"]) == 8
    assert age["missing"] == pytest.approx(average("age", None))
    low, high = dev["age"].quantile(0.04), dev["age"].quantile(0.96)
    assert all(low <= q["value"] <= high for q in age["points"])
    day = project.partial_dependence(run, "day")
    assert day["kind"] == "date" and day["points"][0]["value"].startswith("2024-")


def test_command_line(split, capsys):
    split.train("logistic")
    folder = str(split.store.path)
    some = str(split.frame("people")["id"][0])
    assert main(["explain", "1", "--id", some, "-p", folder]) == 0
    assert "chance of yes" in capsys.readouterr().out
    assert main(["effect", "1", "age", "-p", folder]) == 0
    assert "(missing)" in capsys.readouterr().out


@pytest.fixture
def games(tmp_path):
    p = start(tmp_path, medals())
    p.split("medals")
    return p


@pytest.mark.parametrize("model", ["logistic", "lightgbm", "xgboost"])
def test_each_of_three_classes_adds_up(games, model):
    if model == "xgboost":
        pytest.importorskip("xgboost")
    run, dev = games.train(model, params=SMALL[model]), games.frame("medals")
    chances = core.predict_pipeline(model_of(games, run), dev)[0]
    oof = games.out_of_fold(run)
    for i in (0, 50):
        rows = [games.explain_row(run, id=dev["id"][i], outcome=c) for c in NAMES]
        assert [r["prediction"] for r in rows] == pytest.approx(chances[i])
        totals = [r["start"] + sum(p["contribution"] for p in r["contributions"]) for r in rows]
        assert np.exp(totals) / np.exp(totals).sum() == pytest.approx(chances[i], abs=1e-4)
        assert sum(r["start_prediction"] for r in rows) == pytest.approx(1)
        kept = oof.filter(pl.col("__row") == dev["__row"][i])
        assert [r["held_out"] for r in rows] == [kept[f"medal_probability_{c}"][0] for c in NAMES]
        said = games.explain_row(run, id=dev["id"][i])
        assert said["outcome"] == NAMES[chances[i].argmax()] and said["actual"] == dev["medal"][i]
    lines = [games.partial_dependence(run, "points", outcome=c)["points"] for c in NAMES]
    assert np.sum([[q["prediction"] for q in line] for line in lines], axis=0) == pytest.approx(1)


def test_errors_and_questions_with_three_classes(games):
    run = games.train("logistic")
    rows = games.out_of_fold(run)
    chance = [r[f"medal_probability_{r['actual']}"] for r in rows.iter_rows(named=True)]
    worst = games.largest_errors(run, 3)
    assert [w["chance"] for w in worst] == pytest.approx(sorted(chance)[:3])
    assert all(w["actual"] != w["predicted"] for w in worst)
    with pytest.raises(PipelineError, match="Choose the class to follow: bronze, gold, silver"):
        games.partial_dependence(run, "points")
    with pytest.raises(PipelineError, match="No class named 'tin'"):
        games.explain_row(run, row=worst[0]["row"], outcome="tin")


def test_a_class_without_training_rows_is_named(games):
    run = games.train("logistic")
    path = games.store.path / "splits" / run["split"] / "dev"
    fitted = core.fit_pipeline(store_files.read(path).filter(pl.col("medal") != "gold"), run["spec"])
    write_json(games.store.path / "runs" / run["id"] / "model.json", fitted)
    number = store_files.read(path)["__row"][0] + 1
    parts = [games.explain_row(run, row=number, outcome=c)["prediction"] for c in ("bronze", "silver")]
    assert sum(parts) == pytest.approx(1)
    with pytest.raises(PipelineError, match="No training row was 'gold'"):
        games.explain_row(run, row=number, outcome="gold")


# ---- many rows, importance, registered models


@pytest.mark.parametrize("model", ["logistic", "lightgbm", "xgboost"])
def test_many_rows_agree_with_one_row(split, model):
    if model == "xgboost":
        pytest.importorskip("xgboost")
    run = split.train(model, params=TREES if model != "logistic" else {})
    many = split.explain_rows(run, rows=50)
    assert many["total"] == 320 and len(many["rows"]) == 50 and many["outcome"] == "yes"
    by_name = {f["feature"]: f for f in many["features"]}
    assert set(by_name) == {"age", "income", "city"}
    for i in (0, 20):
        one = split.explain_row(run, row=many["rows"][i])
        assert one["prediction"] == pytest.approx(many["predictions"][i])
        assert one["start"] == pytest.approx(many["start"]) and one["id"] == many["ids"][i]
        for p in one["contributions"]:
            assert by_name[p["feature"]]["pushes"][i] == pytest.approx(p["contribution"])
            assert by_name[p["feature"]]["values"][i] == p["value"]
    sizes = [f["average_push"] for f in many["features"]]
    assert sizes == sorted(sizes, reverse=True)
    assert sizes[0] == pytest.approx(np.abs(many["features"][0]["pushes"]).mean())
    assert by_name["income"]["direction"] > 0.8 and by_name["city"]["direction"] is None
    picture = many["map"]
    assert sorted(picture["rows"]) == list(range(50))
    column = picture["columns"].index("age")
    assert [row[column] for row in picture["values"]] == [
        by_name["age"]["pushes"][i] for i in picture["rows"]
    ]


def test_shap_values_as_a_table(split, tmp_path):
    run = split.train("lightgbm", params=TREES)
    table = split.shap_values(run)
    assert table.height == 320
    total = table.select(pl.sum_horizontal(pl.selectors.starts_with("shap_"))).to_series()
    assert total.to_numpy() == pytest.approx(logit(table["prediction"].to_numpy()), abs=1e-4)
    folder, out = str(split.store.path), tmp_path / "shap.csv"
    assert main(["explain", "1", "--out", str(out), "-p", folder]) == 0
    assert pl.read_csv(out).height == 320
    assert main(["explain", "1", "--out", str(out), "--row", "1", "-p", folder]) == 2


def test_many_rows_never_open_the_test_rows(split):
    run = split.train("logistic")
    store_files.find(split.store.path / "splits" / run["split"] / "test").unlink()
    split.explain_rows(run)
    split.importance(run)
    split.shap_values(run, rows=None)


def test_many_rows_of_three_classes(games):
    run = games.train("lightgbm", params=SMALL["lightgbm"])
    with pytest.raises(PipelineError, match="Choose the class to follow"):
        games.explain_rows(run)
    each = [games.explain_rows(run, outcome=c, rows=30) for c in NAMES]
    assert np.sum([e["predictions"] for e in each], axis=0) == pytest.approx(1)
    pushes = [{f["feature"]: f["pushes"] for f in e["features"]} for e in each]
    assert np.sum([p["points"] for p in pushes], axis=0) == pytest.approx(0, abs=1e-9)
    assert games.importance(run)["features"][0]["push_share"] > 0.3


def test_importance_puts_the_measures_side_by_side(tmp_path):
    """A copy of a column hides its importance when one is shuffled alone, not when both are."""
    rng = np.random.default_rng(0)
    x, noise = rng.normal(size=600), rng.normal(size=600)
    y = 3 * x + noise + rng.normal(0, 0.3, 600)
    pl.DataFrame({"x": x, "copy": x + rng.normal(0, 0.01, 600), "noise": noise, "y": y}).write_csv(
        tmp_path / "t.csv"
    )
    p = lc.create(tmp_path / "p", task="regression")
    p.add(tmp_path / "t.csv")
    p.roles("t", y="target")
    p.split("t")
    run = p.train("lightgbm", params=TREES)
    found = p.importance(run)
    rows = {f["feature"]: f for f in found["features"]}
    assert rows["x"]["moves_with"] == ["copy"] and rows["noise"]["moves_with"] == []
    assert sum(f["push_share"] for f in found["features"]) == pytest.approx(1)
    assert sum(f["gain_share"] for f in found["features"]) == pytest.approx(1)
    together = found["groups"][0]
    assert set(together["features"]) == {"x", "copy"}
    assert together["importance"] > 1.3 * max(rows["x"]["shuffled"], rows["copy"]["shuffled"])
    assert p.importance(p.train("ridge"))["features"][0]["gain_share"] is None


def test_older_runs_have_no_groups(split, capsys):
    run = split.train("logistic")
    path = split.store.path / "runs" / run["id"] / "run.json"
    stored = read_json(path)
    del stored["explanation"]["groups"]
    write_json(path, stored)
    assert split.importance(run)["groups"] is None
    assert main(["importance", "1", "-p", str(split.store.path)]) == 0
    assert "shuffled" in capsys.readouterr().out
    assert main(["explain", "1", "-p", str(split.store.path)]) == 0
    assert "higher values raise it" in capsys.readouterr().out


@pytest.mark.parametrize("model", ["logistic", "lightgbm"])
def test_a_registered_model_explains_like_its_run(split, model):
    run = split.train(model, params=TREES if model != "logistic" else {})
    (split.store.path / "runs" / run["id"] / "explain.json").unlink()  # as in older runs
    split.register(run, "churn")
    one = split.explain_row(run, row=split.explain_rows(run)["rows"][0])
    assert split.explain_row("churn@1", row=one["row"]) == one
    with pytest.raises(PipelineError, match="No model named 'other'"):
        split.explain_row("other@1", row=1)
