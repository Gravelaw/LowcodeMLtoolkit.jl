"""One direction per column: with all other inputs the same, the answer never moves the wrong way."""

import json

import numpy as np
import polars as pl
import pytest
from test_trust import BOOSTED, project

from lowcodeml import cli, training
from lowcodeml import portable as core
from lowcodeml.portable import PipelineError


def sales(rows=1200, seed=0):
    """The price helps now and then by chance, and that is what a model must not learn."""
    rng = np.random.default_rng(seed)
    price, size = rng.normal(size=rows), rng.normal(size=rows)
    value = np.exp(0.4 * np.sin(3 * price) - 0.3 * price + 0.3 * size + rng.normal(0, 0.4, rows))
    return pl.DataFrame(
        {
            "price": pl.Series([None if hide else v for hide, v in zip(rng.random(rows) < 0.05, price, strict=True)]),
            "size": size,
            "shop": rng.choice(["a", "b", "c"], rows),
            "w": rng.choice([1.0, 20.0], rows),
            "amount": value.round(3) + 0.01,
            "sold": np.where(value > 1.6, "yes", "no"),
        }
    )  # fmt: skip


def wrong_way(p, run, column="price", sign=-1):
    """The largest step against the direction, over 100 rows and 200 steps of the column."""
    fitted = json.loads((p.store.path / "runs" / run["id"] / "model.json").read_text())
    rows = sales(100, 9).with_columns(cents=pl.lit(0.0))
    steps = np.tile(np.linspace(-4, 4, 200), 100)
    many = rows[np.repeat(np.arange(100), 200)].with_columns(pl.Series(column, steps))
    said = core.predict_pipeline(fitted, many)[0].reshape(100, 200)
    return float((-sign * np.diff(said, axis=1)).max()), float(np.ptp(said, axis=1).max())


@pytest.fixture(scope="module", params=["", "weights"])
def shop(request, tmp_path_factory):
    uses = {"w": "weight"} if request.param else {"w": "ignore"}
    folder = tmp_path_factory.mktemp("shop")
    amounts, sold = folder / "a", folder / "s"
    amounts.mkdir()
    sold.mkdir()
    return {
        "regression": project(amounts, sales().drop("sold"), "regression", "amount", uses=uses),
        "classification": project(sold, sales().drop("amount"), "classification", "sold", uses=uses),
    }


CASES = [
    *(("lightgbm", {"objective": goal}) for goal in ("squared", "poisson", "tweedie")),
    *(("xgboost", {"objective": goal}) for goal in core.OBJECTIVES if "xgboost" in BOOSTED),
    ("random_forest", {}),
]


@pytest.mark.parametrize(("model", "params"), CASES)
def test_a_number_never_moves_the_wrong_way(shop, model, params):
    p = shop["regression"]
    quick = {"n_estimators": 60, **params}
    if model == "xgboost" and params["objective"] in core.LEVEL_GOALS and not core.xgboost_keeps_levels():
        with pytest.raises(PipelineError, match="cannot keep a direction per column"):
            p.train(model, params=quick, directions={"price": "down"})
        return
    run = p.train(model, params=quick, directions={"price": "down"})
    against, moves = wrong_way(p, run)
    assert against <= 1e-9 < moves
    assert wrong_way(p, p.train(model, params=quick))[0] > 1e-3  # without it, it does


@pytest.mark.parametrize("model", [*BOOSTED, "random_forest"])
@pytest.mark.parametrize("more", [{}, {"params": {"class_weight": "balanced"}}, {"smote": True}])
def test_a_chance_never_moves_the_wrong_way(shop, model, more):
    p = shop["classification"]
    params = {**more.get("params", {}), "n_estimators": 40}
    run = p.train(model, **{**more, "params": params, "directions": {"price": "down", "size": "up"}})
    assert wrong_way(p, run)[0] <= 1e-9 and wrong_way(p, run, "size", 1)[0] <= 1e-9


def test_a_logarithm_and_a_bent_column_keep_the_direction(shop):
    p = shop["regression"]
    prep = {"transform": "power", "outliers": "iqr"}
    run = p.train(
        BOOSTED[-1], params={"n_estimators": 40}, prep=prep, log_target=True, directions={"price": "down"}
    )
    assert wrong_way(p, run)[0] <= 1e-9


@pytest.mark.parametrize(
    ("model", "options", "words"),
    [
        ("ridge", {}, "Use LightGBM, XGBoost, CatBoost or a random forest"),
        ("neural_network", {}, "Use LightGBM, XGBoost, CatBoost or a random forest"),
        ("stack", {}, "Use LightGBM, XGBoost, CatBoost or a random forest"),
        ("auto", {}, "Use LightGBM, XGBoost, CatBoost or a random forest"),
        ("lightgbm", {"params": {"objective": "absolute"}}, "CatBoost can, and XGBoost 3.4"),
        ("lightgbm", {"params": {"objective": "quantile"}}, "CatBoost can, and XGBoost 3.4"),
        ("lightgbm", {"directions": {"shop": "up"}}, "holds labels"),
        ("lightgbm", {"directions": {"nothing": "up"}}, "learns from"),
        ("lightgbm", {"directions": {"price": "sideways"}}, "up"),
        ("lightgbm", {"prep": {"bins": 5}}, "put in groups"),
        ("lightgbm", {"prep": {"groups": 3}}, "find the group"),
        ("lightgbm", {"prep": {"unusual": True}}, "how unusual"),
    ],
)
def test_what_cannot_keep_a_direction_is_refused(shop, model, options, words):
    with pytest.raises(PipelineError, match=words):
        shop["regression"].train(model, **{"directions": {"price": "down"}, **options})


def test_three_outcomes_have_no_direction(tmp_path):
    frame = sales().drop("amount").with_columns(sold=pl.col("shop") + pl.lit("x"))
    p = project(tmp_path, frame, "classification", "sold", uses={"w": "ignore"})
    with pytest.raises(PipelineError, match="three or more outcomes"):
        p.train("lightgbm", directions={"price": "up"})


def test_from_the_command_line_to_the_card(shop, capsys):
    p = shop["regression"]
    where = ["--project", str(p.store.path), "--json"]
    assert cli.main(["train", BOOSTED[-1], "--direction", "price=down", "--beside", "tree", *where]) == 0
    run = json.loads(capsys.readouterr().out)
    assert run["spec"]["directions"] == {"price": "down"}
    beside = training.get_model_run(p.store, run["beside"][0]["run"])
    assert beside["spec"]["directions"] == {"price": "down"}
    p.final_evaluation(run, "Ada")
    version = p.register(run, "sales")
    card = next((p.store.path / "models").rglob("*.md")).read_text()
    assert version and "price only down" in card
    assert cli.main(["train", BOOSTED[-1], "--direction", "price", *where]) != 0


def test_the_column_with_a_direction_stays_and_its_copy_goes(tmp_path):
    frame = sales().drop("sold").with_columns(price=pl.col("price").round(2))
    frame = frame.select((pl.col("price") * 100).alias("cents"), pl.all())  # the copy stands first
    p = project(tmp_path, frame, "regression", "amount", uses={"w": "ignore"})
    for prep in ({"copies": "drop"}, {"select": "auto"}):
        run = p.train(
            "lightgbm",
            params={"n_estimators": 40},
            prep=prep,
            directions={"price": "down"},
            features=["cents", "price", "size"],
        )
        kinds = {
            s["name"]: s["kind"]
            for s in json.loads((p.store.path / "runs" / run["id"] / "model.json").read_text())["prep"]
        }
        assert kinds["price"] == "number" and kinds["cents"] == "dropped"
        assert wrong_way(p, run)[0] <= 1e-9


def test_blanks_that_are_estimated_from_a_directed_column_are_said(tmp_path):
    frame = sales().drop("sold").with_columns(size=pl.col("price") + 0.1 * pl.col("size"))
    frame = frame.with_columns(size=pl.when(pl.int_range(pl.len()) % 4 > 0).then("size"))
    p = project(tmp_path, frame, "regression", "amount", uses={"w": "ignore"})
    for how, there in (("estimate", True), ("median", False)):
        prep = {"numeric_missing": how}
        run = p.train("lightgbm", params={"n_estimators": 20}, prep=prep, directions={"price": "down"})
        assert any("Blanks in size are estimated from price" in n for n in run["notes"]) == there


def test_a_true_direction_leaves_a_forest_nearly_as_good(tmp_path):
    rng = np.random.default_rng(0)
    a, b = rng.normal(size=(2, 4000))
    frame = pl.DataFrame({"a": a, "b": b, "y": -a + 2 * b + rng.normal(0, 0.3, 4000)})
    p = project(tmp_path, frame, "regression", "y")
    free, held = (p.train("random_forest", directions=d) for d in (None, {"a": "down"}))
    assert held["summary"]["rmse"]["mean"] < 1.15 * free["summary"]["rmse"]["mean"]
    assert any("each split of a forest chooses from all columns" in n for n in held["notes"])
