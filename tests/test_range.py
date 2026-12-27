"""The range around a predicted number: how many real values lie inside, and the same ends from every door."""

import json
import subprocess
import sys

import numpy as np
import polars as pl
import pytest
from fastapi.testclient import TestClient
from test_trust import project

import lowcodeml as lc
from lowcodeml import (
    PipelineError,
    actions,
    export,
    further,
    renewal,
    scoring,
    stream,
    training,
    tryrow,
    watch,
)
from lowcodeml import portable as core
from lowcodeml.cli import main
from lowcodeml.serve import create_app

FAST = {"n_estimators": 60}
ENDS = ["y", "y_low", "y_high"]


def table(seed, rows=500, groups=None):
    """Numbers that are harder to predict the larger `c` is. Rows of a group are off in the same way."""
    rng = np.random.default_rng(seed)
    a, b, c = rng.normal(size=(3, rows))
    y = 2 * a + 2 * np.sin(2 * b) + rng.normal(size=rows) * np.exp(0.6 * c)
    out = {"a": a, "b": b, "c": c, "y": y}
    if groups:
        group = rng.integers(0, 40, rows)
        out |= {"y": y + rng.normal(size=40)[group] * 1.5, "g": [f"{groups}{i}" for i in group]}
    return pl.DataFrame(out)


def inside(answers, df):
    return float(((df["y"] >= answers["y_low"]) & (df["y"] <= answers["y_high"])).mean())


def shares(asked, times, groups=False):
    """The share of new values inside, averaged over simulated tables, without the rest of the app."""
    found = []
    for seed in range(times):
        df, new = (
            table(seed, groups="g" if groups else None),
            table(1000 + seed, 3000, "n" if groups else None),
        )
        split = {"strategy": "group", "group": "g"} if groups else {"strategy": "random"}
        split |= {"folds": 5, "test_size": 0, "seed": 0}
        spec = {
            "task": "regression",
            "target": "y",
            "classes": None,
            "features": ["a", "b", "c"],
            "steps": [],
        }
        spec |= {"prep": core.check_prep({}, ["a", "b", "c"]), "model": "lightgbm", "seed": 0, "threads": 1}
        spec |= {"params": core.check_model("lightgbm", "regression", FAST), "metric": "rmse", "split": split}
        spec |= {"log_target": False, "threshold": None, "id": None, "range": core.check_range(asked)}
        df = df.with_columns(pl.Series(core.FOLD, core.assign_folds(df, split, "y")))
        gaps = np.full(df.height, np.nan)
        core.cross_validate(df, spec, gaps=gaps)
        fitted = core.fit_pipeline(df, spec) | {"around": core.learn_range(df, spec, gaps)[0]}
        found.append(inside(core.predictions_table(fitted, new, "range")[0], new))
    return np.mean(found)


@pytest.mark.parametrize(("asked", "low", "high"), [(0.8, 0.78, 0.83), (0.9, 0.88, 0.93)])
def test_as_many_new_values_lie_inside_as_was_asked(asked, low, high):
    assert low <= shares(asked, 20) <= high


def test_new_groups_lie_inside_too():
    assert shares(0.8, 12, groups=True) >= 0.75


@pytest.fixture(scope="module")
def made(tmp_path_factory):
    p = project(
        tmp_path_factory.mktemp("range"), table(1).with_row_index("id"), "regression", uses={"id": "id"}
    )
    return p, p.train("lightgbm", params=FAST)


def test_a_run_knows_its_range(made):
    p, run = made
    assert run["range"]["share"] == 0.8 and run["range"]["rows"] == 400
    assert 0.7 < run["range"]["inside"] < 0.9
    fitted = json.loads((p.store.path / "runs" / run["id"] / "model.json").read_text())
    assert fitted["format"] == core.CORRECTED
    assert further.asked_of(run)["range"] is None and run["spec"]["range"] == {"share": 0.8, "width": "row"}


def test_hard_rows_get_a_wider_range(made):
    p, run = made
    new = table(7, 2000).with_row_index("id").with_columns(pl.col("id").cast(pl.Int64))
    answers = scoring.Scorer(p.store.path / "runs" / run["id"]).table(new, "range")[0]
    wide, hard = (answers["y_high"] - answers["y_low"]).to_numpy(), new["c"].to_numpy()
    assert wide[hard > 1].mean() > 1.5 * wide[hard < -1].mean()
    same = p.train("ridge", range={"share": 0.9, "width": "same"})
    answers = scoring.Scorer(p.store.path / "runs" / same["id"]).table(new, "range")[0]
    assert np.ptp((answers["y_high"] - answers["y_low"]).to_numpy()) < 1e-9


def test_every_door_gives_the_same_ends(made, tmp_path):
    p, run = made
    new = table(3, 40).with_row_index("id").drop("y")
    new.write_csv(tmp_path / "new.csv")
    p.predict(run, tmp_path / "new.csv", tmp_path / "out.csv", output="range")
    file = pl.read_csv(tmp_path / "out.csv").select(ENDS)
    scorer = scoring.Scorer(p.store.path / "runs" / run["id"])
    rows, _ = scorer.records(new.to_dicts())
    assert pl.DataFrame(rows).select(ENDS).equals(file)
    batch = [stream.Record(0, i, json.dumps(r).encode()) for i, r in enumerate(new.to_dicts())]
    good, bad = stream.score_batch(scorer, "s", batch)
    assert not bad and pl.DataFrame(good).select(ENDS).equals(file)
    one = tryrow.try_row(p.store, run["id"], id=5)
    assert "between" in one["said"] and "(8 in 10)" in one["said"]
    plain = pl.DataFrame(scorer.records(new.to_dicts(), "label")[0])
    assert plain.columns == ["id", "y"] and plain["y"].equals(file["y"])


def test_an_export_gives_the_same_ends(made, tmp_path):
    p, run = made
    table(4, 30).with_row_index("id").drop("y").write_csv(tmp_path / "more.csv")
    p.add(tmp_path / "more.csv")
    out = tmp_path / "export"
    p.export(run, out, score_table="more", output="range")
    assert "lightgbm==" in (out / "pyproject.toml").read_text()
    done = subprocess.run([sys.executable, out / "run.py"], capture_output=True, text=True, timeout=300)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "identical to the original" in done.stdout
    assert set(ENDS) <= set(pl.read_csv(out / "predictions.csv").columns)


def test_the_export_of_a_linear_model_lists_lightgbm(made):
    p, _ = made
    run = p.train("ridge")
    assert "lightgbm==" in export._pyproject(run)
    assert "lightgbm==" not in export._pyproject(p.train("ridge", range="off"))


@pytest.mark.parametrize("scale", ["log", "both_sides"])
def test_the_ends_are_turned_back(tmp_path, scale):
    rng = np.random.default_rng(5)
    x = rng.normal(size=1500)
    df = pl.DataFrame({"x": x, "y": np.exp(x + rng.normal(size=1500) * 0.5)})
    p = project(tmp_path, df[:500], "regression")
    run = p.train("ridge", target_scale=scale)
    answers = scoring.Scorer(p.store.path / "runs" / run["id"]).table(df[500:], "range")[0]
    top = (df[500:]["x"] > 0.8).to_numpy()
    held = ((df[500:]["y"] >= answers["y_low"]) & (df[500:]["y"] <= answers["y_high"])).to_numpy()
    assert 0.74 < held.mean() < 0.87 and held[top].mean() > 0.68
    assert (answers["y_low"] <= answers["y"]).all() and (answers["y"] <= answers["y_high"]).all()


def test_who_gets_no_range(tmp_path):
    p = project(tmp_path, table(2), "regression")
    off = p.train("ridge", range="off")
    assert "range" not in off and "range" not in off["spec"]
    scorer = scoring.Scorer(p.store.path / "runs" / off["id"])
    assert scorer.fitted["format"] == core.FORMAT
    with pytest.raises(PipelineError, match="Train it again"):
        scorer.table(table(3), "range")
    level = p.train("lightgbm", params={**FAST, "objective": "quantile", "quantile": 0.9})
    assert "range" not in level and any("one end of a range" in n for n in level["notes"])
    (tmp_path / "few").mkdir()
    few = project(tmp_path / "few", table(2, 45), "regression", test_size=0).train("ridge")
    assert "range" not in few and any("needs 50 validation rows" in n for n in few["notes"])
    for wrong in (0.3, 100, "wide", True, {"share": 0.8, "width": "x"}):
        with pytest.raises(PipelineError):
            p.train("ridge", range=wrong)
    assert core.check_range("90%") == core.check_range(90) == {"share": 0.9, "width": "row"}
    df = table(2).with_columns(
        pl.when(pl.col("y") > 0).then(pl.lit("yes")).otherwise(pl.lit("no")).alias("y")
    )
    (tmp_path / "yes").mkdir()
    yes = project(tmp_path / "yes", df)
    with pytest.raises(PipelineError, match="Only a predicted number"):
        yes.train("logistic", range=0.9)
    assert "range" not in yes.train("logistic")["spec"]


def test_few_groups_and_time(tmp_path):
    few = table(2, groups="g").with_columns(pl.col("g").str.slice(0, 2))
    p = project(tmp_path, few, "regression", how="group", uses={"g": "group"}, test_size=0)
    assert any("needs 20 groups" in n for n in p.train("ridge")["notes"])
    (tmp_path / "time").mkdir()
    days = pl.date_range(pl.date(2020, 1, 1), pl.date(2021, 5, 14), eager=True)
    df = table(2).with_columns(day=days)
    p = project(tmp_path / "time", df, "regression", how="time", uses={"day": "time"}, folds=5, test_size=0)
    run = p.train("ridge")
    sizes = run["split_info"]["fold_rows"] if "split_info" in run else None
    assert sizes is None or run["range"]["rows"] <= sum(sizes[-2:])
    assert run["range"]["rows"] < 500 / 2


def test_a_weight_counts(tmp_path):
    df = table(2).with_columns(w=pl.when(pl.col("c") > 0).then(5.0).otherwise(1.0))
    p = project(tmp_path, df, "regression", uses={"w": "weight"})
    run = p.train("ridge", range={"share": 0.8, "width": "same"})
    (tmp_path / "plain").mkdir()
    plain = project(tmp_path / "plain", df.drop("w"), "regression").train(
        "ridge", range={"share": 0.8, "width": "same"}
    )

    def level(p, run):
        return json.loads((p.store.path / "runs" / run["id"] / "model.json").read_text())["around"]["level"]

    assert level(p, run) > 1.1 * level(lc.open(tmp_path / "plain" / "p"), plain)


def test_damaged_parts_are_refused(made):
    p, run = made
    fitted = json.loads((p.store.path / "runs" / run["id"] / "model.json").read_text())
    scoring.check_fitted(fitted)
    for change in ({"share": 2}, {"level": None}, {"least": 0}, {"width": "wide"}, {"size": None}):
        with pytest.raises(PipelineError) as error:
            scoring.check_fitted({**fitted, "around": {**fitted["around"], **change}})
        assert error.value.code == "integrity"
    with pytest.raises(PipelineError):
        scoring.check_fitted({**fitted, "format": core.FORMAT})
    size = fitted["around"]["size"]
    text = size["model"]["text"].replace("split_feature=", "split_feature=9", 1)
    broken = {**fitted["around"], "size": {**size, "model": {**size["model"], "text": text}}}
    with pytest.raises(PipelineError, match="damaged"):
        core.predictions_table({**fitted, "around": broken}, table(3), "range")


def test_the_record_of_use_says_how_many_lay_inside(made, tmp_path):
    p, run = made
    p.register(run, "price")
    new = table(9, 200).with_row_index("id")
    new.drop("y").write_csv(tmp_path / "fresh.csv")
    p.add(tmp_path / "fresh.csv")
    actions.score(p.store, "fresh", model="price@1", live=True)
    new.select("id", y=pl.col("y") * 3).write_csv(tmp_path / "real.csv")
    watch.add_outcomes(p.store, "price@1", str(tmp_path / "real.csv"))
    [period] = watch.live_use(p.store, "price@1")["periods"]
    assert period["promised"] == 0.8 and period["inside"] < 0.7


def test_the_range_stays_with_one_trial_and_a_continued_search(made):
    p, _ = made
    found = p.tune("lightgbm", trials=3, params=FAST, range=0.9)
    assert found["range"]["share"] == 0.9
    assert p.train(from_trial=(found["id"], 2))["range"]["share"] == 0.9
    assert p.tune(continue_from=found, trials=1)["range"]["share"] == 0.9


def test_the_command_line_and_the_form_name_the_same_settings(made, tmp_path, capsys):
    p, _ = made
    asked = [
        "train",
        "ridge",
        "-p",
        str(p.store.path),
        "--answer-range",
        "90",
        "--answer-range-width",
        "same",
    ]
    assert main(asked) == 0
    assert "should hold 90% of the real values" in capsys.readouterr().out
    assert p.runs()[-1]["spec"]["range"] == {"share": 0.9, "width": "same"}


def test_the_description_for_programmers_names_both_ends(made):
    p, run = made
    version = p.register(run, "sizes")["version"]
    with TestClient(create_app(p.store.path / "models" / "sizes" / f"{version:04d}")) as client:
        answer = client.get("/openapi.json").json()["components"]["schemas"]["Answer"]
    assert "80% of the real values" in answer["properties"]["y_low"]["description"]
    assert answer["properties"]["y_high"]["type"] == ["number", "null"]


def test_a_run_that_is_made_again_keeps_its_range(tmp_path):
    p = lc.create(tmp_path / "p", task="regression")
    for name, seed in (("t", 1), ("new", 2)):
        table(seed, 200).write_csv(tmp_path / f"{name}.csv")
    p.add(tmp_path / "t.csv")
    p.roles("t", y="target")
    p.split("t")
    p.train("ridge", range=0.9)
    p.train("ridge", range="off")
    named = {s["setting"]: s for s in p.side_by_side(1, 2)["settings"]}["Range around an answer"]
    assert named["first"].startswith("90%") and named["second"] == "none"
    p.add(tmp_path / "new.csv", name="t")
    p.split("t")
    for run, asked in ((1, {"share": 0.9, "width": "row"}), (2, None)):
        made = renewal.training_again(p.store, training.get_run(p.store, f"{int(run):04}"))
        assert (
            made not in ("0001", "0002")
            and training.get_run(p.store, f"{int(made):04}")["spec"].get("range") == asked
        )
        assert renewal.training_again(p.store, training.get_run(p.store, f"{int(run):04}")) == made
