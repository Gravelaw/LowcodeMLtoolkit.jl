"""An average of several boosted models with other seeds: one answer, whose reasons still add up."""

import json
import subprocess
import sys

import numpy as np
import polars as pl
import pytest
from test_trust import BOOSTED, project

from lowcodeml import cli, registry, training
from lowcodeml import portable as core
from lowcodeml.portable import PipelineError
from lowcodeml.scoring import Scorer

DRAWN = {"n_estimators": 25, "subsample": 0.7, "colsample_bytree": 0.7}


def sales(rows=900, seed=0):
    rng = np.random.default_rng(seed)
    a, b, plan = rng.normal(size=rows), rng.normal(size=rows), rng.choice(["free", "pro", "team"], rows)
    value = np.sin(2 * a) + 0.4 * b + (plan == "pro") + rng.normal(0, 0.6, rows)
    return pl.DataFrame(
        {
            **{"id": np.arange(rows), "a": a, "b": b, "plan": plan},
            "amount": np.exp(value).round(4) + 0.01,
            "sold": np.where(value > 1.4, "yes", "no"),
            "tier": np.where(value > 1.2, "high", np.where(value > 0, "middle", "low")),
        }
    )


TARGETS = {"amount": "regression", "sold": "classification", "tier": "classification"}


@pytest.fixture(scope="module")
def shops(tmp_path_factory):
    made = {}
    for target, task in TARGETS.items():
        folder = tmp_path_factory.mktemp(target)
        frame = sales().drop([t for t in TARGETS if t != target])
        made[target] = project(folder, frame, task, target, uses={"id": "id"})
    return made


def model_of(p, run):
    return json.loads((p.store.path / "runs" / run["id"] / "model.json").read_text())


@pytest.mark.parametrize("model", BOOSTED)
@pytest.mark.parametrize(
    ("target", "params"),
    [("amount", {}), ("amount", {"objective": "poisson"}), ("sold", {}), ("tier", {})],
)
def test_the_answer_is_the_average_where_trees_add_up(shops, model, target, params):
    p, rows = shops[target], sales(50, 9)
    run = p.train(model, params={**DRAWN, **params}, seeds=3)
    fitted = model_of(p, run)
    assert fitted["model"]["seeds"] == run["averaged"]["seeds"] == [42, 43, 44]
    assert core.format_of(fitted) == 2  # an older app refuses it
    said = core.predict_pipeline(fitted, rows)[0]
    alone = [
        core.predict_pipeline(model_of(p, p.train(model, params={**DRAWN, **params}, seed=s)), rows)[0]
        for s in (42, 43, 44)
    ]
    assert np.abs(alone[0] - alone[1]).max() > 1e-4
    up = {"amount": np.log if params else np.asarray, "sold": lambda c: np.log(c / (1 - c)), "tier": np.log}[
        target
    ]
    mean = np.mean([up(a) for a in alone], axis=0)
    if target == "tier":
        mean, there = np.exp(mean), said
        mean /= mean.sum(axis=1, keepdims=True)
    else:
        there = up(said)
    np.testing.assert_allclose(there, mean, atol=1e-5)
    about = {"outcome": "high"} if target == "tier" else {}
    row = p.explain_row(run, id=5, **about)
    if target != "tier":
        assert row["total"] == pytest.approx(float(up(np.asarray(row["prediction"]))), abs=1e-5)
    assert row["total"] == pytest.approx(row["start"] + sum(c["contribution"] for c in row["contributions"]))


@pytest.mark.parametrize("model", BOOSTED)
def test_one_seed_gives_the_same_model_as_before(shops, model):
    p = shops["sold"]
    plain, one = p.train(model, params=DRAWN), p.train(model, params=DRAWN, seeds=1)
    texts = [(p.store.path / "runs" / r["id"] / "model.json").read_bytes() for r in (plain, one)]
    assert texts[0] == texts[1] and b'"seeds"' not in texts[0]


def test_each_model_finds_its_trees_and_the_average_is_corrected(shops):
    p = shops["sold"]
    params = {"subsample": 0.7, "n_estimators": "auto", "max_trees": 300, "class_weight": "balanced"}
    run = p.train("lightgbm", params=params, seeds=3)
    model = model_of(p, run)["model"]
    assert len(model["each"]) == 3 and run["averaged"]["trees"] == model["each"]
    assert run["trees"] == int(np.median(model["each"])) and run["learning"]["first_of"] == 3
    assert model["chances"]["way"] == "curve"
    said, real = core.predict_pipeline(model_of(p, run), new := sales(900, 3))[0], new["sold"] == "yes"
    assert abs(said.mean() - real.mean()) < 0.05


def test_equal_models_are_named(shops):
    p = shops["sold"]
    plain = {"n_estimators": 20, "subsample": 1.0, "colsample_bytree": 1.0}
    same = "models are the same"
    assert any(same in n for n in p.train(BOOSTED[-1], params=plain, seeds=2)["notes"])
    assert not any(same in n for n in p.train(BOOSTED[-1], params=DRAWN, seeds=2)["notes"])


def test_a_search_averages_only_the_best_trial(shops):
    p = shops["sold"]
    run = p.train("lightgbm", params=DRAWN, grid={"num_leaves": [4, 15]}, seeds=3)
    assert len(run["trials"]) == 2 and run["spec"]["seeds"] == 3
    best = run["trials"][run["best_trial"] - 1]
    assert best["params"] == run["spec"]["params"]
    again = p.train("lightgbm", params=run["spec"]["params"], seeds=3)
    metric = run["metric"]
    assert (
        again["summary"][metric] == run["summary"][metric] and best["mean"] != run["summary"][metric]["mean"]
    )
    assert any("average of 3 models" in n for n in run["notes"])
    found = p.tune("logistic", trials=2)
    assert "seeds" not in found["spec"]
    several = p.tune("auto", trials=4, models=["logistic", "lightgbm"], seeds=2)
    assert ("seeds" in several["spec"]) == (several["model"] == "lightgbm")


@pytest.mark.parametrize(
    ("model", "options", "words"),
    [
        ("random_forest", {"seeds": 3}, "average of many trees already"),
        ("logistic", {"seeds": 3}, "LightGBM, XGBoost and CatBoost"),
        ("stack", {"seeds": 3}, "Leave seeds out"),
        ("lightgbm", {"seeds": 0}, "from 1 to 20"),
        ("lightgbm", {"seeds": 21}, "from 1 to 20"),
        ("lightgbm", {"seeds": True}, "from 1 to 20"),
    ],
)
def test_what_cannot_be_averaged_is_refused(shops, model, options, words):
    with pytest.raises(PipelineError, match=words):
        shops["sold"].train(model, **options)


def test_from_the_command_line_to_the_card_and_the_export(shops, tmp_path, capsys):
    p = shops["sold"]
    where = ["--project", str(p.store.path), "--json"]
    params = [f"--param={k}={v}" for k, v in DRAWN.items()]
    assert cli.main(["train", BOOSTED[-1], "--seeds", "3", "--beside", "tree", *params, *where]) == 0
    run = json.loads(capsys.readouterr().out)
    assert run["spec"]["seeds"] == 3
    assert training.get_model_run(p.store, run["beside"][0]["run"])["spec"]["seeds"] == 3
    p.final_evaluation(run, "Ada")
    p.register(run, "sales")
    assert (
        "Average of 3 models with the seeds 42 to 44"
        in next((p.store.path / "models").rglob("*.md")).read_text()
    )

    fresh = sales(40, 5).drop(list(TARGETS))
    fresh.write_csv(tmp_path / "new.csv")
    p.predict(run, tmp_path / "new.csv", tmp_path / "said.csv")
    said = pl.read_csv(tmp_path / "said.csv")
    single = Scorer(registry.resolve(p.store, "sales@1"), "sales@1").records(fresh.to_dicts())[0]
    chance = said.columns[-1] if said[said.columns[-1]].dtype == pl.Float64 else said.columns[-2]
    np.testing.assert_allclose([r[chance] for r in single], said[chance], atol=1e-9)
    p.export(run, tmp_path / "out")
    done = subprocess.run([sys.executable, "run.py"], cwd=tmp_path / "out", capture_output=True, text=True)
    assert done.returncode == 0 and "DIFFERS" not in done.stdout, done.stdout + done.stderr
