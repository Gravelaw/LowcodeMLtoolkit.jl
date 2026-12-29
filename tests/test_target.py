"""A target learned on another scale: the logarithm, both sides of 0, or a share. Answers stay in its own units."""

import json

import numpy as np
import polars as pl
import pytest
from test_trust import BOOSTED, project

from lowcodeml import cli, target, watch
from lowcodeml import portable as core
from lowcodeml.portable import PipelineError
from lowcodeml.scoring import Scorer

NAMES = ["a", "b", "shop"]


def amounts(seed=0, rows=600):
    """Amounts with errors that grow with the amount, as prices and views have."""
    rng = np.random.default_rng(seed)
    a, b = rng.normal(size=(2, rows))
    shop = rng.choice(["x", "y", "z"], rows)
    price = np.exp(3.5 + 0.5 * a + 0.4 * b + 0.3 * (shop == "x") + rng.normal(0, 0.7, rows))
    return pl.DataFrame({"a": a, "b": b, "shop": shop, "w": rng.choice([1.0, 9.0], rows), "price": price})


def spec_of(model, scale, params=None, **more):
    params = core.check_model(model, "regression", params or {})
    return {
        "task": "regression", "target": "price", "classes": None, "labels": None, "features": NAMES,
        "prep": core.check_prep({}, NAMES), "model": model, "params": params, "log_target": False, "threshold": None,
        "seed": 1, "threads": 1, "split": {"strategy": "random", "folds": 3}, **({"target_scale": scale} if scale else {}), **more,
    }  # fmt: skip


def answers(model, scale, train, new, params=None):
    return core.predict_pipeline(core.fit_pipeline(train, spec_of(model, scale, params)), new)[0]


AVERAGE, MIDDLE = {"scale": "log", "answer": "average"}, {"scale": "log", "answer": "middle"}
SOME = {
    "ridge": {}, "svm": {}, "lightgbm": {"n_estimators": 60}, "random_forest": {"n_estimators": 60},
    **({"xgboost": {"n_estimators": 40}} if "xgboost" in BOOSTED else {}), "stack": {"models": ["ridge", "lightgbm"]},
}  # fmt: skip


@pytest.mark.parametrize("model", ["ridge", "svm", "lightgbm", "catboost"])
def test_averages_keep_the_sum_and_the_middle_has_the_smaller_error(model):
    off, error = {"average": [], "middle": []}, {"average": [], "middle": []}
    for seed in range(6):
        train, new = amounts(seed, 1200), amounts(100 + seed, 8000)
        real = new["price"].to_numpy()
        for name, scale in (("average", AVERAGE), ("middle", MIDDLE)):
            said = answers(model, scale, train, new, SOME[model])
            off[name].append(said.sum() / real.sum() - 1)
            error[name].append(np.abs(said - real).mean())
    assert abs(np.mean(off["average"])) < 0.03
    assert np.mean(off["middle"]) < -0.15
    assert np.mean(error["middle"]) < np.mean(error["average"])


@pytest.mark.parametrize("model", SOME)
@pytest.mark.parametrize("scale", ["log", "both_sides"])
def test_another_unit_changes_nothing_but_the_unit(model, scale):
    rows, new = amounts(1), amounts(2, 200)
    small = rows.with_columns(pl.col("price") / 10_000)
    wanted = {"scale": scale, "answer": "average"}
    once, again = (answers(model, wanted, t, new, SOME[model]) for t in (rows, small))
    np.testing.assert_allclose(again * 10_000, once, rtol=5e-3 if model == "svm" else 1e-4)


def test_values_on_both_sides_and_shares():
    rng = np.random.default_rng(0)
    rows = amounts(0).with_columns(price=pl.Series(rng.normal(size=600) ** 3 * 50))
    said = answers("ridge", {"scale": "both_sides", "answer": "average"}, rows, rows)
    assert said.min() < 0 and said.mean() == pytest.approx(rows["price"].mean(), abs=5)
    # Nothing to learn from is below 0, so no answer is.
    zeros = amounts(0).with_columns(price=pl.when(pl.col("a") < 0).then(0).otherwise("price"))
    said = answers("ridge", {"scale": "both_sides", "answer": "average"}, zeros, zeros)
    assert said.min() == 0
    share = amounts(0).with_columns(price=1 / (1 + (-pl.col("a") * 3).exp()))
    said = answers("ridge", {"scale": "share", "answer": "average"}, share, share)
    assert said.min() > 0 and said.max() < 1
    assert said.mean() == pytest.approx(share["price"].mean(), abs=0.01)


def test_the_correction_stays_with_the_training_rows():
    """Validation rows change neither the unit nor the correction, in a run and in a stack."""
    rows = amounts(3).with_columns(pl.Series(core.FOLD, np.arange(600) % 3))
    first = pl.col(core.FOLD) == 0
    other = rows.with_columns(price=pl.when(first).then(pl.col("price") * 1000).otherwise("price"))
    for model in ("lightgbm", "stack"):
        for scale in ("log", "both_sides"):
            spec = spec_of(model, {"scale": scale, "answer": "average"}, SOME[model])
            one, two = (core.fit_fold(t, spec, 0)["fitted"]["model"]["target"] for t in (rows, other))
            assert one == two and one["shift"]


def test_too_few_rows_and_a_few_large_values_are_said():
    few = core.fit_pipeline(amounts(0, 60), spec_of("ridge", AVERAGE))
    assert any("uncertain" in n and "few rows" in n for n in few["model"]["notes"])
    rows = amounts(0).with_columns(price=pl.when(pl.int_range(600) < 2).then(1e7).otherwise("price"))
    heavy = core.fit_pipeline(rows, spec_of("ridge", AVERAGE))
    assert any("a few very large values" in n for n in heavy["model"]["notes"])


def test_weights_of_the_rows_count_in_the_correction():
    rows = amounts(5, 2000)
    even = rows.with_columns(w=pl.when(pl.col("shop") == "x").then(20.0).otherwise(1.0))
    fitted = core.fit_pipeline(even, spec_of("ridge", AVERAGE, weight="w"))
    said, w = core.predict_pipeline(fitted, even)[0], even["w"].to_numpy()
    assert w @ said / (w @ even["price"].to_numpy()) == pytest.approx(1, abs=0.03)


@pytest.fixture(scope="module")
def shop(tmp_path_factory):
    return project(tmp_path_factory.mktemp("shop"), amounts().drop("w"), "regression", "price")


@pytest.mark.parametrize("scale", ["log", "both_sides"])
@pytest.mark.parametrize("model", SOME)
def test_explanations_add_up_and_the_correction_is_where_rows_start(shop, model, scale):
    run = shop.train(model, params=SOME[model], target_scale={"scale": scale, "answer": "average"})
    row = shop.explain_row(run, row=3)
    learned = run["scaled_target"]
    assert row["scale"] == scale and learned["scale"] == scale
    said = core.from_scale(np.array([row["total"], row["start"]]), learned)
    assert said == pytest.approx([row["prediction"], row["start_prediction"]], rel=2e-3)
    assert row["start"] + sum(c["contribution"] for c in row["contributions"]) == pytest.approx(row["total"])
    effect = shop.partial_dependence(run, "a")
    assert effect


def test_a_grid_and_a_search_try_scales_beside_settings(shop):
    run = shop.train("ridge", grid={"target.scale": ["none", "log"], "alpha": [1.0, 10.0]}, metric="mae")
    assert [t["prep"]["target.scale"] for t in run["trials"]] == ["none", "none", "log", "log"]
    assert run["spec"]["target_scale"] == {"scale": "log", "answer": "middle"}
    space = {"target.scale": ["none", "log"], "alpha": {"from": 0.1, "to": 100}}
    found = shop.train("ridge", search={"trials": 8, "space": space}, metric="mae")
    assert {t["prep"]["target.scale"] for t in found["trials"]} == {"none", "log"}
    assert found["spec"]["target_scale"]["scale"] == "log"
    # The stored prediction of a trial and the final model stand for the same.
    best = min(t["mean"] for t in run["trials"])
    assert run["summary"]["mae"]["mean"] == pytest.approx(best)


def test_the_answer_follows_the_score(shop):
    one = shop.train("ridge", target_scale="log")
    assert one["spec"]["target_scale"]["answer"] == "average" and one["scaled_target"]["shift"] > 0
    two = shop.train("ridge", target_scale="log", metric="mae")
    assert two["spec"]["target_scale"]["answer"] == "middle" and two["scaled_target"]["shift"] == 0
    assert any("stand for the average" in n for n in one["notes"])
    assert any("sums come out too low" in n for n in two["notes"])
    level = shop.train("quantile", target_scale="log")
    assert level["spec"]["target_scale"]["answer"] == "middle"


def test_a_vector_machine_answers_with_the_average_for_rmse(shop):
    run = shop.train("svm")
    assert run["scaled_target"]["scale"] == "none" and run["scaled_target"]["shift"] > 0
    plain = shop.train("svm", target_scale={"scale": "none", "answer": "middle"})
    assert "scaled_target" not in plain
    assert run["summary"]["rmse"]["mean"] < plain["summary"]["rmse"]["mean"]
    assert "scaled_target" not in shop.train("ridge", target_scale={"scale": "none", "answer": "average"})


def test_a_long_tail_is_named_and_nothing_is_chosen(shop):
    seen = shop.look_at_target()
    assert seen["suggested"] == "log" and "price has a long tail: half are under" in seen["words"]
    assert seen["scales"]["share"]["fits"] is False
    run = shop.train("ridge")
    assert "target_scale" not in run["spec"] and any(
        "Learning its logarithm often helps" in n for n in run["notes"]
    )
    assert not any("logarithm often" in n for n in shop.train("ridge", target_scale="log")["notes"])
    for goal in ("poisson", "tweedie"):
        run = shop.train("lightgbm", params={"objective": goal, "n_estimators": 5})
        assert not any("logarithm often" in n for n in run["notes"])
    zeros = np.where(np.arange(100) < 35, 0.0, 5.0)
    assert "35% of the values of x are 0" in target.about(zeros, "x")["words"]
    assert target.about(np.random.default_rng(0).normal(size=500), "x")["words"] is None


@pytest.mark.parametrize(
    "model, options, said",
    [
        ("ridge", {"target_scale": "root"}, "must be one of"),
        ("ridge", {"target_scale": {"scale": "log", "answer": "sum"}}, "answer must be one of"),
        ("ridge", {"target_scale": {"to": "log"}}, "target_scale is a scale"),
        ("ridge", {"target_scale": "share"}, "must lie between 0 and 1"),
        ("ridge", {"target_scale": "log", "log_target": True}, "not both"),
        ("baseline", {"target_scale": "log"}, "needs no scale"),
        ("glm", {"target_scale": "log"}, "already works with ratios"),
        ("lightgbm", {"target_scale": "log", "params": {"objective": "poisson"}}, "already works with ratios"),
        ("quantile", {"target_scale": AVERAGE}, "answers with that level"),
        ("ridge", {"grid": {"target.scale": ["log", "root"]}}, "must be one of"),
    ],
)  # fmt: skip
def test_what_cannot_be_is_refused_before_training(shop, model, options, said):
    before = len(shop.runs())
    with pytest.raises(PipelineError, match=said):
        shop.train(model, **options)
    assert len(shop.runs()) == before


def test_values_that_do_not_fit_are_counted():
    y = np.array([0.0, 0.0, 0.0, 5.0, 7.0])
    assert core.misfits(y, "log") == (
        "The logarithm needs values above 0, but 3 values are 0. Use both sides of 0 (both_sides)."
    )
    assert "1 value is below 0" in core.misfits(np.array([-1.0, 2.0]), "log")
    assert core.misfits(y, "both_sides") is None


def test_every_way_in_and_out_knows_the_scale(shop, capsys, tmp_path):
    where = ["--project", str(shop.store.path)]
    assert cli.main(["target", *where]) == 0
    assert "target.scale=none,log" in capsys.readouterr().out
    line = ["train", "ridge", "--target-scale", "log", "--answer", "average", *where]
    assert cli.main(line) == 0
    assert "stand for the average" in capsys.readouterr().out
    run = shop.runs()[-1]
    shop.final_evaluation(run["id"], "Ada")
    shop.register(run["id"], "scaled")
    models = shop.store.path / "models"
    assert "Learned the logarithm of price" in next(models.rglob("*.md")).read_text()
    fitted = json.loads(next(models.rglob("model.json")).read_text())
    assert fitted["format"] == core.CORRECTED
    amounts(9, 50).drop("w", "price").write_csv(tmp_path / "new.csv")
    shop.predict(run["id"], tmp_path / "new.csv", tmp_path / "out.csv")
    assert pl.read_csv(tmp_path / "out.csv")["price"].min() > 0


def test_a_damaged_scale_is_noticed(shop, tmp_path):
    run = shop.train("ridge", target_scale="both_sides")
    path = shop.store.path / "runs" / run["id"] / "model.json"
    whole = json.loads(path.read_text())
    for change in ({"unit": 0}, {"shift": None}, {"scale": "root"}):
        path.write_text(
            json.dumps(
                {**whole, "model": {**whole["model"], "target": {**whole["model"]["target"], **change}}}
            )
        )
        with pytest.raises(PipelineError):
            Scorer(path.parent, "x")
    path.write_text(json.dumps({**whole, "format": 1}))
    with pytest.raises(PipelineError):
        Scorer(path.parent, "x")


def test_outcomes_in_another_unit_raise_a_question():
    fitted = {"spec": {"task": "regression"}, "usual": 50.0}
    lines = lambda y: pl.DataFrame({"real": [str(v) for v in y], "t": np.arange(len(y), dtype=float)})  # noqa: E731
    assert "Another unit?" in watch._other_unit(fitted, lines([0.05] * 40))
    assert watch._other_unit(fitted, lines([60.0] * 40)) is None
    assert watch._other_unit(fitted, lines([0.05] * 5)) is None


def test_a_model_that_ignores_the_weights_is_not_corrected_with_them(tmp_path):
    frame = amounts(3, 2000)
    heavy = frame.with_columns(w=pl.when(pl.col("price") > pl.col("price").median()).then(1.0).otherwise(8.0))
    new, means = amounts(4, 3000), {}
    for name, data, use in (("with", heavy, "weight"), ("without", frame, "ignore")):
        (tmp_path / name).mkdir()
        p = project(tmp_path / name, data, "regression", "price", uses={"w": use})
        for model, more in (("ridge", {"target_scale": AVERAGE}), ("svm", {})):
            run = p.train(model, **more, **({"learn_weight": False} if use == "weight" else {}))
            fitted = json.loads((p.store.path / "runs" / run["id"] / "model.json").read_text())
            means[name, model] = core.predict_pipeline(fitted, new)[0].mean()
    for model in ("ridge", "svm"):
        assert means["with", model] == pytest.approx(means["without", model], rel=1e-9)
