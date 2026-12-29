"""CatBoost, an optional part. What it shares with other trees is tested beside them, with the names of all models."""

import copy
import json
import sys
import tempfile

import numpy as np
import polars as pl
import pytest
import test_swap as swap

import lowcodeml as lc
from lowcodeml import portable as core
from lowcodeml import tuning

FEW = {"n_estimators": 15, "max_depth": 4}


def table(rows=500, seed=0):
    """Two columns of labels that only say something together, and one number with blanks."""
    rng = np.random.default_rng(seed)
    town, kind, size = rng.integers(0, 12, rows), rng.integers(0, 6, rows), rng.normal(size=rows).round(3)
    pushes = np.random.default_rng(9).normal(size=(12, 6))[town, kind]
    said = 3 * pushes + size + rng.normal(0, 0.3, rows)
    blank = rng.random(rows) < 0.1
    return pl.DataFrame(
        {
            "town": [f"Örtchen {t}" for t in town],
            "kind": [f"k{k}" for k in kind],
            "size": [None if b else s for b, s in zip(blank, size.tolist(), strict=True)],
            "y": said.round(3),
            "left": np.where(said > 0, "yes", "no"),
            "tier": np.select([said < -1.5, said < 1.5], ["low", "middle"], "high"),
        }
    )


def made(folder, target="y", **settings):
    task = "regression" if target == "y" else "classification"
    table().drop([t for t in ("y", "left", "tier") if t != target]).write_csv(folder / "t.csv")
    p = lc.create(folder / "p", task=task)
    p.add(folder / "t.csv")
    p.roles("t", **{target: "target"})
    p.split("t")
    return p


def model_of(p, run):
    return json.loads((p.store.path / "runs" / run["id"] / "model.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def trained(tmp_path_factory):
    out = {}
    for target in ("y", "left", "tier"):
        p = made(tmp_path_factory.mktemp(target), target)
        out[target] = p, p.train("catboost", params=FEW)
    return out


# ---- the model


@pytest.mark.parametrize("target", ["y", "left", "tier"])
def test_labels_go_to_catboost_as_labels(trained, target):
    p, run = trained[target]
    model = model_of(p, run)["model"]
    assert model["feature_types"].count("c") == 2
    metric = run["metric"]
    better = 1 if metric in ("mae", "rmse", "log_loss") else -1
    assert better * run["summary"][metric]["mean"] < better * run["baseline"][metric]["mean"]


@pytest.mark.parametrize("target", ["y", "tier"])
def test_the_number_of_threads_changes_nothing(trained, target):
    p, run = trained[target]
    spec, df = run["spec"], p.frame("t")
    learn = np.arange(df.height) % 4 != 0
    one, four = (core.fit_pipeline(df, {**spec, "threads": n}, learn)["model"] for n in (1, 4))
    assert one == four
    words = [w["hash"] for w in json.loads(one["text"])["features_info"]["cat_features_hash"]]
    assert words and words == sorted(words)  # CatBoost writes them in the order in which its threads came


def test_a_row_gets_the_same_answer_alone(trained):
    p, run = trained["tier"]
    pipeline, rows = model_of(p, run), p.frame("t")
    together = core.predict_pipeline(pipeline, rows)
    alone = core.predict_pipeline(pipeline, rows[7:8])
    assert np.array_equal(np.asarray(alone[0])[0], np.asarray(together[0])[7])


def test_catboost_prints_nothing_beside_the_answers(trained, capfd):
    for p, run in trained.values():
        core._BOOSTERS.clear()
        pipeline = model_of(p, run)
        core.predict_pipeline(pipeline, p.frame("t"))
        p.explain_row(run, row=5)
    said = capfd.readouterr()
    assert said.out == said.err == ""


def test_a_label_that_never_came_before_gets_an_answer(trained):
    p, run = trained["y"]
    new = p.frame("t").head(3).with_columns(town=pl.lit("Nowhere"), kind=pl.lit(None, pl.String))
    assert np.isfinite(core.predict_pipeline(model_of(p, run), new)[0]).all()


def test_columns_that_never_change_give_the_usual_answer():
    x, y = np.ones((60, 2)), np.arange(60.0)
    state = [{"name": n, "kind": "number"} for n in "ab"]
    model = core.fit_model("catboost", "regression", FEW, x, y, state, 1, 1)
    assert core.predict_model(model, x) == pytest.approx(np.full(60, 29.5))
    assert model["notes"]


def test_a_temporary_folder_with_other_letters_works(trained, tmp_path, monkeypatch):
    place = tmp_path / "Zwischenablage für Ärzte 数据"
    place.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(place))
    core._BOOSTERS.clear()
    p, run = trained["left"]
    assert core.predict_pipeline(model_of(p, run), p.frame("t"))
    p.train("catboost", params=FEW)
    assert not list(place.iterdir())


# ---- damaged models: CatBoost itself would stop Python


def places_in(part, at=()):
    """Every value in a model, by the way to it."""
    if isinstance(part, (dict, list)) and part:
        for key, one in part.items() if isinstance(part, dict) else enumerate(part):
            yield from places_in(one, (*at, key))
    elif at:
        yield at


@pytest.mark.parametrize("target", ["y", "tier"])
def test_a_changed_model_is_refused_in_words_or_harmless(trained, target):
    p, run = trained[target]
    model, rows = model_of(p, run)["model"], p.frame("t").head(5)
    whole, rng = json.loads(model["text"]), np.random.default_rng(3)
    ways, refused = list(places_in(whole)), 0
    x = np.zeros((rows.height, len(model["feature_types"])))
    for i in range(300):
        text, way = copy.deepcopy(whole), ways[rng.integers(len(ways))]
        part = text
        for key in way[:-1]:
            part = part[key]
        part[way[-1]] = [-1, 2**40, None, "x", [], 1e300][i % 6]
        core._BOOSTERS.clear()
        try:
            core.predict_model({**model, "text": json.dumps(text)}, x)
        except core.PipelineError as error:
            refused += 1
            assert "CatBoost model is damaged" in str(error) and error.code == "integrity"
    assert refused > 150


@pytest.mark.parametrize(
    "change",
    [
        lambda m: m.pop("oblivious_trees"),
        lambda m: m.update(more=1),
        lambda m: m["oblivious_trees"][0]["leaf_values"].pop(),
        lambda m: m["oblivious_trees"][0]["splits"][0].update(split_index=10**6),
        lambda m: m.update(scale_and_bias=[2, [0.0]]),
        lambda m: m["features_info"]["float_features"].pop(),
    ],
)
def test_what_does_not_fit_together_is_refused(trained, change):
    p, run = trained["y"]
    model = model_of(p, run)["model"]
    inside = json.loads(model["text"])
    change(inside)
    core._BOOSTERS.clear()
    with pytest.raises(core.PipelineError, match="damaged or was changed"):
        core.predict_model({**model, "text": json.dumps(inside)}, np.zeros((1, len(model["feature_types"]))))


# ---- without the package


def test_without_catboost_training_says_what_to_install(trained, monkeypatch):
    p, run = trained["y"]
    runs = len(p.runs())
    monkeypatch.setitem(sys.modules, "catboost", None)
    asks = [
        lambda: p.train("catboost"),
        lambda: p.train("stack", params={"models": ["ridge", "catboost"]}),
        lambda: p.tune("auto", trials=4, models=["ridge", "catboost"]),
    ]
    for ask in asks:
        with pytest.raises(core.PipelineError, match=r"CatBoost(?s:.)*catboost"):
            ask()
    assert len(p.runs()) == runs
    core._BOOSTERS.clear()
    with pytest.raises(core.PipelineError, match="CatBoost") as found:
        core.predict_pipeline(model_of(p, run), p.frame("t"))
    assert found.value.code == "missing_package"
    assert p.train("ridge")["summary"]  # everything else goes on


def test_the_app_knows_whether_catboost_is_there(monkeypatch):
    assert core.missing_part("catboost") is None and core.missing_part("lightgbm") is None
    monkeypatch.setitem(sys.modules, "catboost", None)
    assert "catboost" in core.missing_part("catboost") and core.missing_part("xgboost") is None


# ---- where it is offered


def test_it_is_searched_only_when_somebody_ticks_it(trained):
    assert all("catboost" not in kinds for kinds in tuning.AUTO.values())
    p, _ = trained["left"]
    run = p.tune("auto", trials=4, models=["logistic", "catboost"])
    assert "catboost" in {t["model"] for t in run["trials"]}
    assert "survival" not in core.MODELS["catboost"]["tasks"]


def test_it_counts_in_a_stack_and_in_an_average(trained):
    p, _ = trained["y"]
    stack = p.train("stack", params={"models": ["ridge", "catboost"], "catboost.n_estimators": 15})
    several = p.train("catboost", params=FEW, seeds=3)
    for run in (stack, several):
        assert run["summary"]["rmse"]["mean"] < run["baseline"]["rmse"]["mean"]
        assert core.predict_pipeline(model_of(p, run), p.frame("t"))


@pytest.mark.parametrize(
    "setup",
    ["usual, three classes", "rich preparation, numbers", "rich preparation, two classes", "blanks left to the model"],
)  # fmt: skip
def test_catboost_in_the_place_of_xgboost_keeps_every_step_working(tmp_path, setup):
    kind, options, strategy = swap.SETUPS[setup]
    walked = {}
    for model in (swap.TREE, "catboost"):
        folder = tmp_path / model
        folder.mkdir()
        shop = swap.project(folder, kind, strategy)
        run = shop.train(model, **{**options, "params": {"n_estimators": 20, **options.get("params", {})}})
        walked[model] = swap.walk(shop, run, folder, model, options)
    assert walked["catboost"] == walked[swap.TREE]
