"""Rows that stand for different numbers of cases, as in a survey: models, scores and ranges count them so."""

import importlib.util
import json
import subprocess
import sys

import numpy as np
import polars as pl
import pytest
from test_swap import params_of
from test_trust import BOOSTED, project

import lowcodeml as lc
from lowcodeml import data as tables
from lowcodeml import networks, registry, training, watch
from lowcodeml import portable as core
from lowcodeml.portable import PipelineError
from lowcodeml.scoring import Scorer, score_file


def population(rows, seed, start=-4.2):
    rng = np.random.default_rng(seed)
    x = rng.normal(size=(rows, 4))
    raw = start + 1.3 * x[:, 0] + 0.7 * x[:, 1]
    frame = pl.DataFrame({f"x{i}": x[:, i] for i in range(4)})
    return frame.with_columns(y=np.where(rng.random(rows) < 1 / (1 + np.exp(-raw)), "yes", "no"))


def drawn(rows=24_000, seed=0):
    """Every yes, and one in 20 of the others, with the weights that make up for it."""
    rng, whole = np.random.default_rng([seed, 1]), population(rows, seed)
    keep = (whole["y"] == "yes").to_numpy() | (rng.random(rows) < 1 / 20)
    frame = whole.filter(pl.Series(keep))
    return frame.with_columns(w=pl.when(pl.col("y") == "yes").then(1.0).otherwise(20.0))


@pytest.fixture(scope="module")
def survey(tmp_path_factory):
    return project(tmp_path_factory.mktemp("survey"), drawn(), uses={"w": "weight"})


NEW = population(20_000, 99)


def chances(p, run, frame=NEW):
    fitted = json.loads((p.store.path / "runs" / run["id"] / "model.json").read_text())
    return core.predict_pipeline(fitted, frame)[0]


@pytest.mark.parametrize("model", ["logistic", "svm", "neural_network", "random_forest", *BOOSTED])
def test_chances_are_those_of_the_population(survey, model):
    run = survey.train(model, params={"kernel": "linear"} if model == "svm" else {})
    real = (NEW["y"] == "yes").mean()
    assert chances(survey, run).mean() == pytest.approx(real, abs=0.005)
    noted = any("follows such weights only in part" in n for n in run["notes"])
    assert noted == (model not in ("logistic", "svm"))
    assert "w" not in run["spec"]["features"] and run["spec"]["weight"] == "w"
    without = survey.train(model, params=run["spec"]["params"], learn_weight=False)
    assert chances(survey, without).mean() > 3 * real
    assert run["summary"]["log_loss"]["mean"] < without["summary"]["log_loss"]["mean"]
    assert without["weights"]["learned"] is False


@pytest.mark.parametrize("model", ["logistic", "lightgbm", "random_forest"])
def test_weights_per_outcome_come_on_top_and_are_taken_back(survey, model):
    run = survey.train(model, params={"class_weight": "balanced"})
    assert chances(survey, run).mean() == pytest.approx((NEW["y"] == "yes").mean(), abs=0.015)


@pytest.mark.parametrize("model", ["logistic", "random_forest"])
@pytest.mark.parametrize("learned", [True, False])
def test_the_limit_fits_what_the_model_learned(survey, model, learned):
    """The scores use the weights in any case, but a model that ignores them says 28% where 3% is right."""
    run = survey.train(model, params={"class_weight": "balanced"}, learn_weight=learned)
    said = chances(survey, run)
    assert 0.1 < (said >= run["spec"]["threshold"]).mean() < 0.65
    assert run["spec"]["threshold"] == pytest.approx(
        0.035 if learned else 0.42, abs=0.1 if not learned else 0.015
    )


def test_three_outcomes_follow_the_weights_too(tmp_path):
    def three(frame):
        rng = np.random.default_rng(3)
        calm = pl.Series(rng.random(frame.height) < 0.5)
        return frame.with_columns(
            y=pl.when((pl.col("y") == "no") & calm).then(pl.lit("maybe")).otherwise("y")
        )

    p = project(tmp_path, three(drawn()), uses={"w": "weight"})
    said = chances(p, p.train("random_forest"))
    assert said.mean(axis=0)[-1] == pytest.approx((NEW["y"] == "yes").mean(), abs=0.007)


def test_weights_that_have_nothing_to_do_with_the_outcome_need_no_correction(tmp_path):
    turns = 1.0 + 2.0 * (pl.int_range(pl.len()).over("chance") % 2)  # 1, 3, 1, 3 within each outcome
    rows = survey_rows(3000).drop("number").with_columns(w=turns)
    p = project(tmp_path, rows, target="chance", uses={"w": "weight"}, folds=2)
    run = p.train("random_forest", params={"n_estimators": 20})
    assert not any("corrected" in n for n in run["notes"])


# ---- a weight of three is three rows


def table(rows=400, seed=0):
    """Rounded numbers, so that trees look at the same places, and how often each row is repeated."""
    rng = np.random.default_rng(seed)
    x = np.column_stack(
        [rng.normal(size=rows).round(1), rng.integers(0, 6, rows), rng.normal(size=rows).round(1)]
    )
    raw = 0.8 * x[:, 0] - 0.3 * x[:, 1] + 0.2 * x[:, 2]
    targets = {
        "number": raw + rng.normal(size=rows),
        "count": rng.poisson(np.exp(raw)).astype(float) + 0.1,
        "amount": np.exp(raw + 0.3 * rng.normal(size=rows)),
        "chance": (rng.random(rows) < 1 / (1 + np.exp(-raw))).astype(float),
    }
    return x, targets, rng.integers(1, 5, rows)


def said_by(name, x, y, look, rows=None, task="regression", **params):
    state = [{"name": f"x{i}", "kind": "number"} for i in range(x.shape[1])]
    whole = core.check_model(name, task, params)
    return core.predict_model(
        core.fit_model(name, task, whole, x, y, state, 0, 2, rows=rows, weight=rows), look
    )


# The penalties are meant per average row, so they grow with the number of times that a row is repeated.
REPEATED = {
    "baseline": ("baseline", "number", {}, {}, 1e-12),
    "linear": ("linear", "number", {}, {}, 1e-9),
    "ridge": ("ridge", "number", {"alpha": 3.0}, {"alpha": +1}, 1e-9),
    "poisson": ("glm", "count", {"alpha": 0.5}, {}, 1e-6),
    "quantile": ("quantile", "number", {"quantile": 0.8}, {}, 0.01),
    "logistic": ("logistic", "chance", {"C": 0.7}, {"C": -1}, 1e-6),
    "svm": ("svm", "number", {"kernel": "linear", "C": 0.5}, {"C": -1}, 0.05),
    "three lightgbm trees": ("lightgbm", "number", {"n_estimators": 3, "min_child_samples": 1}, {}, 1e-6),
    "lightgbm, percent": ("lightgbm", "amount", {"n_estimators": 3, "min_child_samples": 1, "objective": "percentage"}, {}, 0.5),
}  # fmt: skip


@pytest.mark.parametrize("case", REPEATED)
def test_a_weight_of_three_is_three_rows(case):
    name, target, params, scaled, far = REPEATED[case]
    x, targets, counts = table()
    y, again = targets[target], np.repeat(np.arange(len(x)), counts)
    task = "classification" if target == "chance" else "regression"
    grown = {**params, **{k: params[k] * counts.mean() ** power for k, power in scaled.items()}}
    one = said_by(name, x, y, x, counts / counts.mean(), task, **params)
    many = said_by(name, x[again], y[again], x, None, task, **grown)
    plain = said_by(name, x, y, x, None, task, **params)
    assert one == pytest.approx(many, abs=far)
    assert np.abs(one - many).mean() < np.abs(one - plain).mean() / 3


@pytest.mark.skipif(not importlib.util.find_spec("xgboost"), reason="needs XGBoost")
def test_a_weight_of_three_is_three_rows_for_xgboost(monkeypatch):
    import xgboost

    x, targets, counts = table()
    y, again, learn = targets["number"], np.repeat(np.arange(len(x)), counts), xgboost.train
    whole = {"n_estimators": 20, "subsample": 1.0, "colsample_bytree": 1.0}
    one, plain = (said_by("xgboost", x, y, x, w, **whole) for w in (counts / counts.mean(), None))

    def grown(settings, *rest, **more):  # its limits and penalties are meant per average row
        limits = {"min_child_weight": 1.0, "lambda": 1.0}
        wide = {k: settings.get(k, usual) * counts.mean() for k, usual in limits.items()}
        return learn({**settings, **wide}, *rest, **more)

    monkeypatch.setattr(xgboost, "train", grown)
    many = said_by("xgboost", x[again], y[again], x, None, **whole)
    assert one == pytest.approx(many, abs=1e-4)
    assert np.abs(one - plain).mean() > 0.01


# ---- nothing drops a weight


def survey_rows(rows=700, seed=3):
    x, targets, _ = table(rows, seed)
    chance = targets["chance"]
    return pl.DataFrame({f"x{i}": x[:, i] for i in range(3)}).with_columns(
        number=np.exp(targets["number"]),
        chance=np.where(chance == 1, "yes", "no"),
        w=np.where(chance == 1, 1.0, 8.0) * (1 + (x[:, 1] > 2)),
    )


KINDS = [(name, task) for name, m in core.MODELS.items() for task in m["tasks"] if task != "survival"]


@pytest.mark.parametrize("name, task", KINDS)
def test_no_model_drops_a_weight(tmp_path, name, task):
    """A new kind of model is in this test by itself. One that ignores the weights gives the same answers."""
    if name == "custom_network":
        pytest.importorskip("torch")
    if name == "xgboost":
        pytest.importorskip("xgboost")
    target, other = ("number", "chance") if task == "regression" else ("chance", "number")
    p = project(tmp_path, survey_rows().drop(other), task, target, uses={"w": "weight"}, folds=2)
    if name == "custom_network":
        p.save_network("own", networks.template("simple"))
    params = {
        **params_of(name),
        **({"n_estimators": 20} if "n_estimators" in core.MODELS[name]["params"] else {}),
    }
    new = survey_rows(300, 4)
    said = chances(p, p.train(name, params=params), new)
    without = chances(p, p.train(name, params=params, learn_weight=False), new)
    assert not np.allclose(said, without, atol=1e-6)


@pytest.mark.parametrize("model", ["logistic", "lightgbm"])
def test_only_proportions_count(tmp_path, model):
    """Equal weights change nothing, and 1 and 20 are the same as 0.1 and 2, down to the last byte."""
    rows, made = survey_rows().drop("number"), {}
    ways = {
        "equal": rows.with_columns(w=pl.lit(3.0)),
        "one and twenty": rows.with_columns(w=pl.when(pl.col("chance") == "yes").then(1.0).otherwise(20.0)),
        "a tenth of it": rows.with_columns(w=pl.when(pl.col("chance") == "yes").then(0.1).otherwise(2.0)),
        "none": rows.with_columns(w=pl.lit(3.0)),
    }
    for name, frame in ways.items():
        (tmp_path / name).mkdir()
        use = {"w": "ignore" if name == "none" else "weight"}
        p = project(tmp_path / name, frame, target="chance", uses=use, folds=2)
        run = p.train(model, params={"n_estimators": 20} if model == "lightgbm" else {})
        whole = json.loads((p.store.path / "runs" / run["id"] / "model.json").read_text())
        made[name] = json.dumps([whole["model"], whole["prep"]]), run["summary"]
    assert made["equal"] == made["none"]
    assert made["one and twenty"] == made["a tenth of it"] != made["none"]


# ---- scores, notes and refusals


def test_scores_come_both_ways(survey):
    run = survey.train("logistic")
    about = run["weights"]
    held = survey.out_of_fold(run)
    weight, yes = (
        held["weight"].to_numpy(),
        (held["actual"].cast(pl.String).is_in(["1", "1.0", "yes"])).to_numpy(),
    )
    loss = -np.log(np.where(yes, held["predicted"], 1 - held["predicted"].to_numpy()))
    assert about["summary"]["log_loss"]["mean"] == pytest.approx(loss.mean(), abs=0.01)
    assert run["summary"]["log_loss"]["mean"] == pytest.approx(np.average(loss, weights=weight), abs=0.01)
    assert about["effective"] == pytest.approx(weight.sum() ** 2 / (weight**2).sum(), abs=1)
    shares = run["curves"]["confusion_by_weight"]
    assert (
        sum(shares.values()) == pytest.approx(1) and shares["true_positive"] + shares["false_negative"] < 0.05
    )
    note = next(n for n in run["notes"] if "if every row counts the same" in n)
    assert "with the weights in 'w'" in note and "about as precise as" in note

    test = survey.final_evaluation(run, "Ada")
    assert test["unweighted"]["log_loss"] > test["scores"]["log_loss"] and test["effective"] < test["rows"]
    assert "With every row counted the same it would be" in test["range"]["words"]
    assert survey.predict(run, NEW.write_csv(survey.store.path / "new.csv") or survey.store.path / "new.csv", survey.store.path / "said.csv")["rows"] == NEW.height  # fmt: skip


@pytest.mark.parametrize(
    "change, words",
    [
        ({0: None, 1: None, 2: 0.0, 3: -1.0}, "2 are blank and 1 is zero and 1 is negative"),
        ({5: -2.0}, "1 is negative"),
    ],
)
def test_weights_that_say_nothing_are_refused(tmp_path, change, words):
    frame = survey_rows(200).drop("number")
    weights = frame["w"].to_list()
    for at, value in change.items():
        weights[at] = value
    with pytest.raises(PipelineError, match=words):
        project(tmp_path, frame.with_columns(w=pl.Series(weights)), target="chance", uses={"w": "weight"})


def test_uneven_weights_are_said(tmp_path):
    frame = survey_rows(300).drop("number").with_columns(w=pl.Series([400.0] + [1.0] * 299))
    p = project(tmp_path, frame, target="chance", uses={"w": "weight"}, folds=2)
    said = " ".join(training.get_split(p.store)["warnings"])
    assert "too narrow" in said and "w" in said
    with pytest.raises(PipelineError, match="how many cases"):
        p.train("logistic", features=["x0", "w"])


def visits(patients=40, seed=5):
    rng = np.random.default_rng(seed)
    many = rng.integers(1, 6, patients)
    who = np.repeat([f"p{i:02d}" for i in range(patients)], many)
    x = rng.normal(size=(len(who), 2))
    y = 3 + 2 * x[:, 0] - x[:, 1] + rng.normal(size=patients)[np.unique(who, return_inverse=True)[1]]
    return pl.DataFrame({"patient": who, "a": x[:, 0], "b": x[:, 1], "y": y})


def once(folder, frame, on=True, how="group", **options):
    folder.mkdir()
    p = project(folder, frame, "regression", how=how, uses={"patient": "group"}, test_size=0)
    p.roles("t", each_id_once=on)
    p.split("t", how, folds=3, **{"test_size": 0, **options})
    return p


def test_each_id_counts_once(tmp_path):
    frame = visits()
    first = frame.filter(pl.col("patient") == "p03")
    longer = pl.concat([frame, *[first] * 9])
    new = visits(seed=6).drop("y", "patient")
    new.write_csv(tmp_path / "new.csv")
    said = {}
    for name, data in (("short", frame), ("long", longer)):
        for on in (True, False):
            p = once(tmp_path / f"{name}{on}", data, on)
            run = p.train("ridge", params={"alpha": 0})
            p.predict(run, tmp_path / "new.csv", tmp_path / "said.csv")
            said[name, on] = pl.read_csv(tmp_path / "said.csv")[:, -1].to_numpy()
            assert (run["weights"]["once"] == "patient") if on else "weights" not in run
    assert said["long", True] == pytest.approx(said["short", True], abs=1e-9)
    assert np.abs(said["long", False] - said["short", False]).max() > 0.01


@pytest.mark.parametrize("on", [True, False])
def test_one_id_with_most_of_the_rows_leaves_no_fold_empty(tmp_path, on):
    frame = visits(60)
    frame = pl.concat([frame, *[frame.filter(pl.col("patient") == "p03")] * 200])
    p = once(tmp_path / "p", frame, on, test_size=0.2)
    folder = p.store.path / "splits" / training.get_split(p.store)["id"]
    parts = pl.read_parquet(folder / "dev.parquet").group_by(core.FOLD)
    ids = parts.agg(pl.col("patient").n_unique())["patient"]
    assert len(ids) == 3 and ids.min() >= 1
    if on:  # the shares are those of the patients
        assert ids.to_list() == [16, 16, 16]
        assert pl.read_parquet(folder / "test.parquet")["patient"].n_unique() == 12
    assert p.train("ridge")["folds"]


def test_each_id_counts_once_from_the_choice_to_the_model_in_use(tmp_path):
    frame = visits(120).with_columns(
        patient=pl.when(pl.col("a") > 2.0).then(None).otherwise(pl.col("patient"))
    )
    frame = pl.concat([frame, *[frame.filter(pl.col("patient") == "p03")] * 200])
    p = once(tmp_path / "all", frame, test_size=0.2, how="random")
    assert tables.rows_per_id(p.store, "t")["uneven"]
    split = training.get_split(p.store)
    dev = pl.read_parquet(p.store.path / "splits" / split["id"] / "dev.parquet")
    each = dev.drop_nulls("patient").group_by("patient").agg(pl.col(split["weight"]).sum())
    assert each[split["weight"]].to_numpy() == pytest.approx(1.0)
    assert (
        dev.filter(pl.col("patient").is_null())[split["weight"]].to_list()
        == [1.0] * dev["patient"].null_count()
    )

    run = p.train("ridge")
    assert run["spec"]["once"] == "patient" and set(run["spec"]["features"]) == {"a", "b"}
    assert "with each patient counted once" in " ".join(run["notes"])
    p.final_evaluation(run, "Ada")
    p.register(run, "visits")
    version = registry.resolve(p.store, "visits@1")
    assert "Each patient counts once" in (version / "CARD.md").read_text(encoding="utf-8")
    assert "patient" not in version_inputs(version)
    frame.write_csv(tmp_path / "again.csv")
    assert p.drift("visits@1", tmp_path / "again.csv")["status"] == "ok"
    p.export(run, tmp_path / "exported", score_table="t")
    done = subprocess.run(
        [sys.executable, "run.py"], cwd=tmp_path / "exported", capture_output=True, text=True
    )
    assert done.returncode == 0, done.stdout + done.stderr

    p.roles("t", b="weight")  # one way to weigh rows at a time, and both need a new split
    assert tables.counts_once(p.store, "t") is None and training.get_split(p.store)["stale"]
    p.roles("t", patient=None)
    with pytest.raises(PipelineError, match="use Group first"):
        p.roles("t", each_id_once=True)


def test_own_scores_with_and_without_weights(tmp_path):
    p = project(tmp_path, survey_rows().drop("number"), target="chance", uses={"w": "weight"}, folds=2)
    p.train("logistic")
    p.add_metric("hits", **{"formula": "mean((predicted >= 0.5) == actual)", "better": "higher"})
    run = p.train("logistic", metric="hits")
    assert run["summary"]["hits"]["mean"] == pytest.approx(run["summary"]["accuracy"]["mean"], abs=1e-9)


def test_tests_on_explore_say_that_they_ignore_the_weights(survey):
    found = survey.compare_groups("t", "x0", "y")
    check = next(c for c in found["checks"] if c["check"] == "weights not used")
    assert "Each row counts once here" in check["detail"]


# ---- in use


def test_rows_from_the_population_give_no_alarm(survey, tmp_path):
    run = survey.train("logistic", label="in use")
    survey.register(run, "calls")
    version = registry.resolve(survey.store, "calls@1")
    NEW.head(6000).write_csv(tmp_path / "all.csv")
    sample = drawn(60_000, 7)
    sample.write_csv(tmp_path / "sample.csv")
    sample.drop("w").write_csv(tmp_path / "bare.csv")
    status = {n: survey.drift("calls@1", tmp_path / f"{n}.csv")["status"] for n in ("all", "sample", "bare")}
    assert status["all"] == status["sample"] == "ok"  # a new survey counts by its own weights
    assert status["bare"] != "ok"  # each row counts once, and too many are yes
    assert "w" not in version_inputs(version)

    scorer = Scorer(version, "calls@1")
    sample = sample.with_row_index("key")
    sample.write_csv(tmp_path / "live.csv")
    with watch.recorder_for(version, None) as recorder:
        score_file(scorer, tmp_path / "live.csv", tmp_path / "out.csv", recorder=recorder)
    assert survey.live_use("calls@1")["drift"]["status"] == "ok"
    card = (version / "CARD.md").read_text(encoding="utf-8")
    assert "about as precise as" in card and "Validation, every row counted the same" in card


def version_inputs(folder):
    return json.loads((folder / "manifest.json").read_text())["inputs"]


@pytest.mark.parametrize("model", ["logistic", "neural_network"])
def test_weights_with_a_new_name_are_found_in_the_file(tmp_path, model):
    """A new survey can come with the name that the column always had, or with that of today."""
    frame = drawn()
    frame.write_csv(tmp_path / "calls.csv")
    p = lc.create(tmp_path / "p", task="classification")
    p.add(tmp_path / "calls.csv")
    p.roles("calls", y="target", w="weight")
    p.rename("calls", {"w": "People", "x0": "First"})
    p.split("calls", folds=2)
    run = p.train(model)
    assert run["spec"]["weight"] == "People"
    p.register(run, "m")
    sample = drawn(60_000, 7)
    sample.write_csv(tmp_path / "old.csv")
    sample.rename({"w": "People"}).write_csv(tmp_path / "new.csv")
    sample.drop("w").write_csv(tmp_path / "bare.csv")
    found = {n: p.drift("m@1", tmp_path / f"{n}.csv") for n in ("old", "new", "bare")}
    assert found["old"]["prediction"] == found["new"]["prediction"] != found["bare"]["prediction"]
    assert found["old"]["status"] == "ok" != found["bare"]["status"]
