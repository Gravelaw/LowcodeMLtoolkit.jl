"""Scores and chances that can be trusted: trees that stop by themselves, chances that are real shares again after
outcomes were weighted, and a range on the test score. Data is made up, so what is true is known."""

import json

import numpy as np
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import portable as core
from lowcodeml import registry as reg
from lowcodeml import store_files, training
from lowcodeml.portable import PipelineError
from lowcodeml.scoring import Scorer

SAID = {"meant_for": "planning", "not_meant_for": "single people", "contact": "Ada"}  # for the card

BOOSTED = ["lightgbm", "xgboost", "catboost"]
WHO = {"by": "Ada", "reason": "test"}


def rare(rows, seed, start=-3.6):
    """Six inputs, and an outcome that about one row in twelve has."""
    rng = np.random.default_rng(seed)
    x = rng.normal(size=(rows, 6))
    raw = start + 1.2 * x[:, 0] + 0.8 * np.sin(2 * x[:, 1]) + 0.6 * x[:, 2] * x[:, 3]
    frame = pl.DataFrame({f"x{i}": x[:, i] for i in range(6)})
    return frame.with_columns(y=np.where(rng.random(rows) < 1 / (1 + np.exp(-raw)), "yes", "no"))


def project(folder, df, task="classification", target="y", how="random", uses=None, **options):
    df.write_csv(folder / "t.csv")
    p = lc.create(folder / "p", task=task)
    p.add(folder / "t.csv")
    p.roles("t", **{target: "target"}, **(uses or {}))
    p.split("t", how, **{"folds": 3, **options})
    return p


@pytest.fixture(scope="module")
def cases(tmp_path_factory):
    return project(tmp_path_factory.mktemp("cases"), rare(2500, 1), test_size=0)


def model_of(p, run):
    return json.loads((p.store.path / "runs" / run["id"] / "model.json").read_text())


# ---- trees that stop


@pytest.mark.parametrize("model", BOOSTED)
def test_trees_stop_before_they_learn_the_rows_by_heart(cases, model):
    run = cases.train(model)
    many = 600 if model == "catboost" else 200  # it learns rows by heart more slowly
    fixed = cases.train(model, params={"n_estimators": many})
    assert (1 <= run["trees"] < 200 and fixed["trees"] is None) or fixed["trees"] == 200
    loss = [r["summary"]["log_loss"]["mean"] for r in (run, fixed)]
    assert loss[0] < 0.95 * loss[1] and loss[0] < run["baseline"]["log_loss"]["mean"]
    curve = run["learning"]
    assert curve["best"] == run["trees"] and curve["unit"] == "trees"


@pytest.mark.parametrize("model", BOOSTED)
def test_the_number_of_trees_never_depends_on_the_rows_that_give_the_score(cases, model):
    split = training.get_split(cases.store)
    df = store_files.read(cases.store.path / "splits" / split["id"] / "dev")
    spec = cases.train(model)["spec"]
    learn = (df[core.FOLD] != 0).to_numpy()
    turned = df.with_columns(
        y=pl.when(pl.Series(learn)).then("y").otherwise(pl.lit("yes")),
        x0=pl.when(pl.Series(learn)).then("x0").otherwise(-pl.col("x0")),
    )
    a, b = (core.fit_pipeline(d, spec, learn)["model"] for d in (df, turned))
    assert a == b
    c = core.fit_pipeline(df, {**spec, "threads": 4}, learn)["model"]
    assert c["trees"] == a["trees"]


def test_too_few_rows_to_leave_some_out_get_the_usual_number(tmp_path):
    rng = np.random.default_rng(3)
    x, group = rng.normal(size=40), np.repeat([0, 1, 2, 3], 10)
    p = project(
        tmp_path, pl.DataFrame({"x": x, "g": group, "y": x + rng.normal(size=40)}), "regression", how="group",
        uses={"g": "group"}, folds=2, test_size=0,
    )  # fmt: skip
    run = p.train("lightgbm")
    assert (
        run["trees"] in (None, core.USUAL_TREES)
        or run["trees"] < core.MODELS["lightgbm"]["params"]["max_trees"]
    )


# ---- chances


@pytest.mark.parametrize("model", ["logistic", "random_forest", "svm", *BOOSTED])
def test_weights_no_longer_spoil_the_chances(cases, model):
    small = {"n_estimators": 60, "max_depth": 6} if model == "random_forest" else {}
    plain = cases.train(model, params=small)
    heavy = cases.train(model, params={**small, "class_weight": "balanced"})
    raw = cases.train(model, params={**small, "class_weight": "balanced"}, calibrate="no")
    loss = {
        k: r["summary"]["log_loss"]["mean"] for k, r in (("plain", plain), ("heavy", heavy), ("raw", raw))
    }
    assert loss["heavy"] < (1.01 if model == "logistic" else 1.06) * loss["plain"] < loss["raw"]
    rows = cases.out_of_fold(heavy)
    assert rows["predicted"].mean() == pytest.approx(rows["actual"].mean(), abs=0.015)
    # The answers are about those that the weights asked for, because yes begins where the weights balance.
    assert heavy["threshold_rule"] == "weights"
    assert heavy["spec"]["threshold"] == pytest.approx(rows["actual"].mean(), abs=0.001)
    assert heavy["summary"]["recall"]["mean"] > plain["summary"]["recall"]["mean"] + 0.2
    found = [
        r["summary"]["recall"]["mean"] for r in (heavy, raw)
    ]  # raw chances of trees stay too low for rare rows
    assert (
        found[0] == pytest.approx(found[1], abs=0.03) if model == "logistic" else found[0] > found[1] - 0.03
    )
    assert any("real shares again" in n for n in heavy["notes"])
    assert any("not real shares" in n for n in raw["notes"])


def test_a_correction_keeps_the_order_and_is_in_every_answer(cases):
    run = cases.train("lightgbm", params={"class_weight": "balanced"})
    fitted = model_of(cases, run)
    assert fitted["format"] == core.CORRECTED and fitted["model"]["chances"]["slope"] > 0
    assert fitted["model"]["chances"]["after"] < fitted["model"]["chances"]["before"]
    frame = rare(300, 5)
    known, _ = core.predict_pipeline(fitted, frame)
    plain = {**fitted, "model": {k: v for k, v in fitted["model"].items() if k != "chances"}}
    before, _ = core.predict_pipeline(plain, frame)
    assert np.array_equal(np.argsort(known, kind="stable"), np.argsort(before, kind="stable"))
    assert known.mean() < before.mean()
    scorer = Scorer(cases.store.path / "runs" / run["id"])
    assert scorer.values(frame.drop("y")) == pytest.approx(known, rel=1e-12)
    why = cases.explain_row(run, row=3)
    assert 1 / (1 + np.exp(-why["total"])) == pytest.approx(why["prediction"], rel=1e-6)


def test_a_damaged_correction_is_refused(cases, tmp_path):
    run = cases.train("lightgbm", params={"class_weight": "balanced"})
    folder = cases.store.path / "runs" / run["id"]
    path, text = folder / "model.json", (folder / "model.json").read_text()
    try:
        for broken in ({"slope": -1.0}, {"shifts": [0.0]}, {"shifts": [0.0, None]}):
            fitted = json.loads(text)
            fitted["model"]["chances"] |= broken
            path.write_text(json.dumps(fitted))
            with pytest.raises(PipelineError):
                Scorer(folder)
    finally:
        path.write_text(text)


def test_few_rare_rows_are_corrected_by_the_weights_alone(tmp_path):
    p = project(tmp_path, rare(400, 2), test_size=0)
    run = p.train("lightgbm", params={"class_weight": "balanced"})
    rows = p.out_of_fold(run)
    assert rows["actual"].sum() < 60
    if model_of(p, run)["model"]["chances"]["way"] == "odds":
        assert any("rougher" in n for n in run["notes"])
    assert rows["predicted"].mean() < 0.35


def test_three_outcomes_are_corrected_when_asked(tmp_path):
    df = rare(1500, 4, start=-1).with_columns(
        y=pl.when(pl.col("x0") < -0.8).then(pl.lit("low")).otherwise("y")
    )
    p = project(tmp_path, df, test_size=0)
    heavy = {"class_weight": "balanced"}
    left, fixed = p.train("lightgbm", params=heavy), p.train("lightgbm", params=heavy, calibrate="yes")
    assert "chances" not in model_of(p, left)["model"] and any("calibrate=yes" in n for n in left["notes"])
    curve = model_of(p, fixed)["model"]["chances"]
    assert len(curve["shifts"]) == 3 and curve["after"] <= curve["before"]
    for bad in (
        {"model": "stack", "params": {"models": ["ridge", "lightgbm"]}},
        {"model": "logistic", "calibrate": "x"},
    ):
        with pytest.raises(PipelineError):
            p.train(**{"calibrate": "yes", **bad})


def test_no_weights_means_nothing_changes(cases):
    run = cases.train("logistic")
    assert model_of(cases, run)["format"] == core.FORMAT and run["threshold_rule"] is None
    assert run["spec"]["threshold"] == 0.5


# ---- a range on the test score


def held(kind, count, df=None, split=None):
    _, block = core.test_blocks(
        df if df is not None else pl.DataFrame({"a": np.arange(count)}), split or {"strategy": kind}
    )
    return block


def test_ranges_hold_the_truth_and_a_useless_model_does_not_pass():
    rng, held_truth, passed, failed = np.random.default_rng(0), 0, 0, 0
    block = held("random", 1000)
    for _ in range(300):
        y, useless, worse = (
            rng.normal(size=1000),
            rng.normal(scale=0.1, size=1000),
            rng.normal(scale=0.7, size=1000),
        )

        def score(use, y=y, useless=useless, worse=worse):
            simple = np.sqrt(np.mean(y[use] ** 2))
            return [simple, *(np.sqrt(np.mean((y[use] - a[use]) ** 2)) - simple for a in (useless, worse))]

        whole, none, bad = core.leave_out(score, block)
        held_truth += whole["low"] <= 1 <= whole["high"]
        passed += none["high"] < 0
        failed += bad["low"] >= 0
    assert 0.92 <= held_truth / 300 <= 0.98 and passed / 300 <= 0.04 and failed == 300


def test_rows_of_one_group_leave_together():
    rng, by_group, by_row = np.random.default_rng(1), 0, 0
    group = np.repeat(np.arange(20), 50)
    df = pl.DataFrame({"g": group})
    blocks = held("", 0, df, {"strategy": "group", "group": "g"}), held("random", 1000)
    assert all(len(np.unique(blocks[0][group == g])) == 1 for g in range(20))
    for _ in range(200):
        error = rng.normal(size=20)[group] + rng.normal(size=1000)
        for i, block in enumerate(blocks):
            [f] = core.leave_out(lambda use, error=error: [np.sqrt(np.mean(error[use] ** 2))], block)
            inside = f["low"] <= np.sqrt(2) <= f["high"]
            by_group, by_row = by_group + (inside and i == 0), by_row + (inside and i == 1)
    assert by_group / 200 > 0.82 and by_row / 200 < 0.6
    assert held("", 0, df.filter(pl.col("g") < 19), {"strategy": "group", "group": "g"}) is None


def test_neighbouring_moments_leave_together():
    when = np.random.default_rng(2).permutation(100)
    block = held("", 0, pl.DataFrame({"t": when}), {"strategy": "time", "time": "t"})
    assert np.array_equal(block, when // 5)


def numbers(rows, slope=1.0, seed=0):
    rng = np.random.default_rng(seed)
    x = rng.normal(size=rows)
    return pl.DataFrame({"x": x, "z": rng.normal(size=rows), "y": slope * x + rng.normal(size=rows)})


def test_a_sound_model_is_clearly_better(tmp_path):
    p = project(tmp_path, numbers(1000), "regression", test_size=0.2)
    run = p.train("ridge")
    p.register(run, "m", **SAID)
    found = p.final_evaluation(run)
    r = found["range"]
    assert r["low"] < r["score"] < r["high"] and r["score"] == found["scores"][run["metric"]]
    assert r["difference_high"] < 0 and r["verdict"] == "passed" and r["blocks"] == "rows" and not r["far"]
    assert "(95% range)" in r["words"] and "Clearly better." in r["words"]
    assert p.final_evaluation(run)["range"] == r  # kept, and not worked out again
    assert all(g["passed"] for g in reg.gates(p.store, "m", 1) if "test rows" in g["gate"])
    again = p.register(run, "n")
    assert r["words"] in (p.store.path / "models" / "n" / "0001" / "CARD.md").read_text(encoding="utf-8"), (
        again
    )


def test_an_unclear_lead_stops_the_promotion(tmp_path):
    p = project(tmp_path, numbers(700, slope=0.0, seed=4), "regression", test_size=0.2)
    run = p.train("ridge", features=["z"])
    p.register(run, "m", **SAID)
    r = p.final_evaluation(run)["range"]
    assert r["verdict"] in ("unclear", "failed")
    gate = next(g for g in reg.gates(p.store, "m", 1) if g["gate"].endswith("on the test rows"))
    assert not gate["passed"] and gate["detail"] == r["words"]
    with pytest.raises(PipelineError):
        p.promote("m", 1, **WHO)


def test_few_test_rows_have_no_range(tmp_path):
    p = project(tmp_path, numbers(100), "regression", test_size=0.2)
    r = p.final_evaluation(p.train("ridge"))["range"]
    assert r["low"] is None and r["verdict"] == "unclear" and "30 rows" in r["note"]


def test_scores_that_hang_on_one_row_are_only_compared(tmp_path):
    p = project(tmp_path, numbers(600), "regression", test_size=0.2)
    r = p.final_evaluation(p.train("ridge", metric="max_error"))["range"]
    assert r["low"] is None and r["verdict"] in ("passed", "failed") and "few rows" in r["note"]


def test_a_rare_outcome_makes_the_range_too_narrow(tmp_path):
    p = project(tmp_path, rare(1000, 7), how="stratified", test_size=0.2)
    r = p.final_evaluation(p.train("logistic"))["range"]
    assert r["low"] is not None and "real range is wider" in r["note"]


def test_validation_far_from_the_test_is_named(tmp_path):
    rng, rows = np.random.default_rng(0), 1000
    x, late = rng.normal(size=rows), np.arange(rows) >= 800
    day = pl.Series(np.datetime64("2022-01-01") + np.arange(rows)).cast(pl.Date)
    y = np.where(late, -5.0, 5.0) * x + rng.normal(size=rows)
    p = project(
        tmp_path, pl.DataFrame({"day": day, "x": x, "y": y}), "regression", how="time", uses={"day": "time"},
        test_size=0.2,
    )  # fmt: skip
    r = p.final_evaluation(p.train("ridge"))["range"]
    assert r["far"] and r["verdict"] == "failed" and r["blocks"] == "moments"
    assert "Validation is far from the test" in r["words"]


def test_a_run_tested_before_ranges_reads_not_known(tmp_path):
    p = project(tmp_path, numbers(1000), "regression", test_size=0.2)
    run = p.train("ridge")
    p.register(run, "m", **SAID)
    p.final_evaluation(run)
    path = p.store.path / "evaluations.json"
    kept = [{k: v for k, v in e.items() if k != "range"} for e in json.loads(path.read_text())]
    path.write_text(json.dumps(kept))
    gate = next(g for g in reg.gates(p.store, "m", 1) if g["gate"].endswith("on the test rows"))
    assert not gate["passed"] and "not known" in gate["detail"]
