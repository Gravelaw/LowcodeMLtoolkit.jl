"""Groups of similar rows and unusual-row scores as inputs, and preparation settings in a grid."""

import subprocess
import sys

import numpy as np
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import PipelineError, folds
from lowcodeml import portable as core
from lowcodeml.project import read_json, write_json
from lowcodeml.scoring import Scorer

BOTH = {"groups": 4, "unusual": True}


def islands(rows: int = 600, seed: int = 0) -> pl.DataFrame:
    """Four islands of customers. Two that lie across from each other buy, so no straight line can tell."""
    rng = np.random.default_rng(seed)
    where = rng.integers(0, 4, rows)
    x = np.array([0, 6, 0, 6])[where] + rng.normal(size=rows)
    y = np.array([0, 0, 6, 6])[where] + rng.normal(size=rows)
    buys = (np.isin(where, [0, 3]) & (rng.random(rows) < 0.9)) | (rng.random(rows) < 0.05)
    return pl.DataFrame(
        {
            "id": np.arange(rows),
            "visits": pl.Series(x.round(3)).set(pl.Series(rng.random(rows) < 0.05), None),
            "spend": y.round(3),
            "town": np.array(["Oslo", "Rome", "Lima"])[rng.integers(0, 3, rows)],
            "note": [
                f"order {i} came {'late today' if i % 3 else 'on time'} at the door" for i in range(rows)
            ],
            "buys": np.where(buys, "yes", "no"),
        }
    )


@pytest.fixture
def shop(tmp_path):
    islands().write_csv(tmp_path / "shop.csv")
    p = lc.create(tmp_path / "demo", task="classification")
    p.add(tmp_path / "shop.csv")
    p.types("shop", note="text")
    p.roles("shop", buys="target", id="id", note="feature")
    p.split("shop")
    return p


def learned(frame, prep=BOTH, model="logistic", mask=None):
    return core.fit_prep(frame, ["visits", "spend", "town", "note"], prep, model, mask)


def test_groups_let_a_simple_model_see_islands(shop):
    plain, better = shop.train("logistic"), shop.train("logistic", prep={"groups": 4})
    assert plain["summary"]["roc_auc"]["mean"] < 0.65
    assert better["summary"]["roc_auc"]["mean"] > 0.85
    found = better["preparation"]["groups"]
    assert len(found["groups"]) == 4
    assert found["stability"] > 0.9
    averages = sorted(g["average"] for g in found["groups"])
    assert averages[1] < 0.2 < 0.8 < averages[2]
    assert {c["column"] for c in found["parts"][:2]} == {"visits", "spend"}
    assert "note" not in {c["column"] for c in found["parts"]}  # sentences do not make groups


def test_they_are_learned_from_the_training_rows_only():
    frame, mask = islands(), np.arange(600) < 400
    other = frame.with_columns(
        pl.when(pl.int_range(pl.len()) < 400).then(c).otherwise(pl.col(c) * 50 + 9).alias(c)
        for c in ("visits", "spend")
    )
    assert learned(frame, mask=mask) == learned(other, mask=mask)
    assert learned(frame, mask=mask) == learned(frame[:400])


@pytest.mark.parametrize("model", ["linear", "logistic", "lightgbm", "catboost", "random_forest"])
def test_the_matrix_says_which_group_and_how_unusual(model):
    frame = islands().with_columns(spend=pl.when(pl.col("id") == 7).then(60.0).otherwise("spend"))
    state = learned(frame, model=model)
    x, names = core.apply_prep(frame, state)[0], core.prep_names(state)
    assert x.shape[1] == len(names)
    group = [i for i, n in enumerate(names) if n.startswith("in group")]
    assert len(group) == (3 if model == "linear" else 4)  # without a penalty one group is the reference
    assert set(np.unique(x[:, group].sum(axis=1))) <= {0.0, 1.0}
    assert x[:, names.index("how unusual the row is")].argmax() == 7
    alone = np.vstack([core.apply_prep(frame[i : i + 1], state)[0] for i in range(40)])
    assert (alone == x[:40]).all()


def test_rows_without_differences_and_few_rows():
    same = islands(50).with_columns(visits=pl.lit(1.0), spend=pl.lit(2.0), town=pl.lit("Rome")).drop("note")
    assert {s["kind"] for s in core.fit_prep(same, ["visits", "spend", "town"], BOTH, "logistic")} <= {
        "number",
        "onehot",
        "words",
        "empty",
    }
    three = pl.concat([islands(3)] * 20)
    [group] = [s for s in learned(three) if s["kind"] == "group"]
    assert len(group["sizes"]) == 3  # not more groups than different rows


@pytest.mark.parametrize("model", ["logistic", "lightgbm", "svm", "stack"])
def test_every_later_stage_understands_them(shop, tmp_path, model):
    params = {
        "lightgbm": {"n_estimators": 20},
        "stack": {"models": ["logistic", "lightgbm"], "lightgbm.n_estimators": 10},
    }.get(model, {})
    run = shop.train(model, params=params, prep=BOTH)
    shop.predict(run, "shop", tmp_path / "in.csv", output="probability")
    out = shop.export(run, tmp_path / "out", score_table="shop", output="probability")
    done = subprocess.run([sys.executable, "run.py"], cwd=out["path"], capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr  # it compares its answers with ours
    version = shop.register(run, "buyers")["version"]
    assert shop.drift(f"buyers@{version}", tmp_path / "shop.csv", min_rows=100)["status"] == "ok"
    told = shop.explain_rows(run, rows=20)
    assert {f["feature"] for f in told["features"]} == {"visits", "spend", "town", "note"}
    top = [f["feature"] for f in run["explanation"]["permutation"][:2]]
    assert set(top) == {"visits", "spend"}


def test_a_damaged_group_is_refused(shop):
    run = shop.train("logistic", prep=BOTH)
    path = shop.store.path / "runs" / run["id"]
    fitted = read_json(path / "model.json")
    next(s for s in fitted["prep"] if s["kind"] == "group")["model"]["centers"][0].pop()
    write_json(path / "model.json", fitted)
    with pytest.raises(PipelineError, match="damaged"):
        Scorer(path)


def test_settings_that_make_no_sense(shop):
    for prep in ({"groups": 1}, {"groups": 51}, {"unusual": 2}):
        with pytest.raises(PipelineError, match="must be"):
            shop.train("logistic", prep=prep)
    with pytest.raises(PipelineError, match="only works when a model learns a target"):
        shop.find_groups("shop", 3, prep={"groups": 3})
    with pytest.raises(PipelineError, match="no preparation to try"):
        shop.tune("baseline", {"prep.groups": [0, 3]})
    with pytest.raises(PipelineError, match="single columns"):
        shop.tune("logistic", {"prep.columns": [{}]})
    with pytest.raises(PipelineError, match="Unknown preparation setting"):
        shop.tune("logistic", {"prep.grups": [0, 3]})
    with pytest.raises(PipelineError, match="the limit is"):
        shop.tune("logistic", {"C": list(range(1, 60)), "prep.groups": [0, 3, 4, 5]})


# ---- the preparation in a grid


@pytest.mark.parametrize("workers", [1, 2])
def test_each_trial_gets_its_own_preparation(shop, monkeypatch, workers):
    """Each trial must score exactly as when it is trained alone, side by side or one after the other."""
    monkeypatch.setattr(folds, "_workers", lambda *_: workers)
    run = shop.tune("logistic", {"C": [0.1, 1.0], "prep.groups": [0, 4], "prep.unusual": [False, True]})
    assert len(run["trials"]) == 8
    monkeypatch.setattr(folds, "_workers", lambda *_: 1)
    for trial in run["trials"]:
        alone = shop.train("logistic", params=trial["params"], prep=trial["prep"])
        assert alone["summary"][run["metric"]]["mean"] == trial["mean"]
    best = min(run["trials"], key=lambda t: t["mean"])
    assert run["best_trial"] == best["trial"]
    assert run["spec"]["prep"]["groups"] == best["prep"]["groups"] == 4
    assert run["preparation"]["groups"]["stability"] > 0.9  # from the folds of the best trial
    assert any("Best of 8 trials" in n for n in run["notes"])


def test_a_grid_stands_on_the_saved_preparation(shop):
    shop.prep("shop", {"outliers": "far"})
    run = shop.tune("logistic", {"prep.groups": [0, 4]})
    assert run["spec"]["prep"]["outliers"] == "far"
    assert run["trials"][0]["params"] == run["trials"][1]["params"]
