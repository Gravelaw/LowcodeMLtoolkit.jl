"""What a review of the whole app found: numbers that could mislead, and failures that did not say why."""

import copy
import json
import sqlite3
import subprocess
import sys
import zipfile
from datetime import date, timedelta

import numpy as np
import polars as pl
import pytest
from conftest import PATIENCE

import lowcodeml as lc
from lowcodeml import PipelineError, actions, data, insight, registry
from lowcodeml.cli import main
from lowcodeml.scoring import Scorer, check_fitted

SAID = {"meant_for": "planning", "not_meant_for": "single people", "contact": "Ada"}  # for the card


def make(folder, frame, task="analysis", split=None, **roles):
    frame.write_csv(folder / "t.csv")
    p = lc.create(folder / f"p{len(list(folder.iterdir()))}", task=task)
    p.add(folder / "t.csv")
    p.roles("t", **roles)
    if split is not None:
        p.split("t", **split)
    return p


# ---- models


def test_a_forest_does_not_shrink_to_zero_when_trees_cannot_split(tmp_path):
    """LightGBM drops the average from trees without a split. The forest then predicted far too little."""
    rng = np.random.default_rng(0)
    x, rare = rng.normal(size=60), (rng.random(60) < 0.05).astype(int)
    frame = pl.DataFrame({"x": x, "rare": rare, "price": 200 + 5 * x + rng.normal(size=60)})
    p = make(tmp_path, frame, "regression", {}, price="target")
    run = p.train("random_forest", params={"min_child_samples": 20, "n_estimators": 50})
    assert run["summary"]["rmse"]["mean"] < run["baseline"]["rmse"]["mean"] * 1.05
    why = p.explain_row(run, row=1)
    total = why["start"] + sum(c["contribution"] for c in why["contributions"])
    assert total == pytest.approx(why["prediction"], abs=1e-6) and 150 < why["prediction"] < 250


def test_a_stack_learns_on_an_early_window_too_small_for_a_member(tmp_path):
    rng = np.random.default_rng(0)
    frame = pl.DataFrame(
        {
            "x": rng.normal(size=150),
            "y": rng.choice(["a", "b"], 150),
            "when": [date(2024, 1, 1) + timedelta(i) for i in range(150)],
        }
    )
    p = make(tmp_path, frame, "classification", {}, y="target", when="time")
    params = {"models": ["logistic", "svm"]}
    assert len(p.train("stack", params=params)["members"]) == 2


@pytest.mark.parametrize(
    ("model", "params", "says"),
    [
        ("random_forest", {"n_estimators": 2.5}, "whole number"),
        ("lightgbm", {"n_estimators": -5}, "n_estimators"),
        ("lightgbm", {"learning_rate": float("nan")}, "learning_rate"),
        ("logistic", {"C": "a lot"}, "C must be"),
    ],
)
def test_a_wrong_setting_is_named_before_training(split, model, params, says):
    with pytest.raises(PipelineError, match=says):
        split.train(model, params=params)


def test_groups_that_saw_the_target_are_no_input(tmp_path):
    rng = np.random.default_rng(0)
    y = rng.choice(2, 300)
    frame = pl.DataFrame({"id": range(300), "x": rng.normal(size=300), "z": rng.normal(size=300), "y": y})
    p = make(tmp_path, frame, "classification")
    p.roles("t", id="id")
    p.save_result(p.find_groups("t", 2, features=["x", "y"]), "with groups")
    p.roles("with groups", y="target")
    p.split("with groups")
    run = p.train("logistic")
    assert "group" not in run["spec"]["features"]
    assert "group" in " ".join(run["notes"])
    with pytest.raises(PipelineError, match="group"):
        p.train("logistic", features=["x", "group"])

    # Combining tables gives the column a new name, but not a new origin.
    pl.DataFrame({"id": range(300), "group": rng.choice(2, 300)}).write_csv(tmp_path / "other.csv")
    p.add(tmp_path / "other.csv")
    p.combine("other", "with groups", on="id", save="both")
    found = data.found_columns(p.store, "both")
    assert found and "group" not in found
    assert all("y" in made for made in found.values())


# ---- reasons


def test_reasons_do_not_depend_on_the_rows_around(split):
    run = split.train("svm", params={"kernel": "rbf"})
    whole = split.shap_values(run, rows=40)
    scorer = Scorer(split.store.path / "runs" / run["id"], "run")
    frame = split.frame("people").head(6)
    center = insight._center(split.store, run, scorer)
    together = insight._explain(scorer, frame, center).pushes
    alone = np.concatenate([insight._explain(scorer, frame[i : i + 1], center).pushes for i in range(6)])
    assert np.allclose(together, alone, atol=1e-9)
    assert whole.height == 40


def test_the_model_page_works_an_answer_out_once(split, monkeypatch):
    run, calls = split.train("logistic"), []
    real = actions.IMMEDIATE["importance"]

    def importance(store, run_id, rows=2000):
        calls.append(run_id)
        return real(store, run_id, rows)

    monkeypatch.setitem(actions.IMMEDIATE, "importance", importance)
    first = actions.run_action(split.store, "importance", {"run_id": run["id"]})
    assert actions.run_action(split.store, "importance", {"run_id": 1}) == first
    assert len(calls) == 1


# ---- versions


def test_a_name_stands_for_one_question(tmp_path, split):
    split.register(split.train("logistic"), "leavers")
    split.roles("people", left=None, city="target")
    split.split("people")
    with pytest.raises(PipelineError, match="another question"):
        split.register(split.train("logistic"), "leavers")


def test_scores_on_other_rows_are_no_better_scores(tmp_path):
    """Two files of the same size give the same row numbers, so only the split tells them apart."""
    rng = np.random.default_rng(0)
    p = lc.create(tmp_path / "p", task="regression")
    for number, (name, scale) in enumerate({"jan": 100, "feb": 1}.items(), 1):
        x = rng.normal(size=1000)
        pl.DataFrame({"x": x, "y": scale * (x + rng.normal(size=1000))}).write_csv(tmp_path / f"{name}.csv")
        p.add(tmp_path / f"{name}.csv")
        p.roles(name, y="target")
        p.split(name)
        run = p.train("ridge")
        p.final_evaluation(run)
        p.register(run, "sales", **SAID)
        if number == 1:
            p.promote("sales", 1, by="sam", reason="first")
    failed = [g for g in registry.gates(p.store, "sales", 2) if not g["passed"]]
    assert any("rows" in g["detail"] for g in failed)


def test_new_rows_of_the_same_kind_are_no_drift(tmp_path):
    """A model with few different answers has steps, and the folds step at other places than the final model."""

    def rows(count, seed):
        rng = np.random.default_rng(seed)
        kind, color = rng.choice(["m", "f"], count, p=[0.6, 0.4]), rng.choice(["1", "2", "3"], count)
        odds = (kind == "f") * 2 - 1.2 + (color == "1") * 1.0
        y = (rng.random(count) < 1 / (1 + np.exp(-odds))).astype(int)
        return pl.DataFrame({"kind": kind, "color": [f"c{c}" for c in color], "y": y})

    p = make(tmp_path, rows(800, 1), "classification", {}, y="target")
    p.register(p.train("logistic"), "m")
    rows(8000, 2).drop("y").write_csv(tmp_path / "new.csv")
    assert p.drift("m@1", tmp_path / "new.csv")["status"] == "ok"
    moved = rows(8000, 3).filter(pl.col("kind") == "f")
    moved.write_csv(tmp_path / "moved.csv")
    found = p.drift("m@1", tmp_path / "moved.csv")
    assert found["status"] == "alert" and found["prediction"]["status"] != "ok"


def test_a_bundle_can_check_drift_on_its_own(split, tmp_path, csv, capsys):
    split.register(split.train("logistic"), "m")
    bundle = tmp_path / "out" / "m.lcml"  # the folder does not exist yet
    registry.package(split.store, "m@1", bundle)
    assert main(["drift", "--model", str(bundle), "--in", str(csv), "--min-rows", "100"]) == 0
    assert "ok" in capsys.readouterr().out.lower()


def test_a_bundle_that_would_fill_the_disk_is_refused(tmp_path):
    path = tmp_path / "bomb.lcml"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("model.json", b"0" * (60 << 20))
    with pytest.raises(PipelineError, match="far larger"):
        registry.OpenBundle(path)


@pytest.mark.parametrize(
    ("model", "damage"),
    [
        ("logistic", lambda m: m["coef"].pop()),
        ("logistic", lambda m: m.update(intercept=float("nan"))),
        ("logistic", lambda m: m.update(kind="other")),
        ("random_forest", lambda m: m.update(trees=0)),
    ],
)
def test_a_damaged_model_file_is_refused(split, model, damage):
    params = {"n_estimators": 10} if model == "random_forest" else {}
    run = split.train(model, params=params)
    fitted = json.loads((split.store.path / "runs" / run["id"] / "model.json").read_text("utf-8"))
    check_fitted(copy.deepcopy(fitted))
    damage(fitted["model"])
    with pytest.raises(PipelineError, match="damaged"):
        check_fitted(fitted)


# ---- rows that arrive


def test_yes_and_no_in_json_mean_what_they_meant_in_the_file(tmp_path):
    """pandas writes True, JSON sends true. The model used to see a label it did not know."""
    rng = np.random.default_rng(0)
    flag = rng.random(200) < 0.5
    frame = pl.DataFrame(
        {"flag": np.where(flag, "True", "False"), "x": rng.normal(size=200), "y": flag * 5.0}
    )
    p = lc.create(tmp_path / "p", task="regression")
    frame.write_csv(tmp_path / "t.csv")
    p.add(tmp_path / "t.csv")
    p.types("t", flag="category")
    p.roles("t", y="target")
    p.split("t")
    scorer = Scorer(p.store.path / "runs" / p.train("ridge")["id"], "run")
    (yes, no), notes = scorer.records([{"flag": True, "x": 0.0}, {"flag": False, "x": 0.0}])
    assert yes["y"] > 4 and no["y"] < 1 and not notes


def test_a_stream_from_a_pipe_is_read_in_batches(split, tmp_path):
    split.register(split.train("logistic"), "m")
    rows = split.frame("people").head(300).drop("left")
    text = "".join(json.dumps(r, default=str) + "\n" for r in rows.to_dicts())
    command = [sys.executable, "-m", "lowcodeml.cli", "stream", "-p", str(split.store.path), "--model", "m@1"]
    out = tmp_path / "out.jsonl"
    done = subprocess.run(
        [*command, "--in", "-", "--out", str(out)],
        input=text,
        capture_output=True,
        text=True,
        timeout=PATIENCE,
    )
    assert done.returncode == 0, done.stderr
    assert len(out.read_text("utf-8").splitlines()) == 300


# ---- files


def test_years_of_two_digits(tmp_path):
    days = [date(2023, 1, 1) + timedelta(i) for i in range(300)]
    frame = pl.DataFrame({"day": [d.strftime("%d/%m/%y") for d in days], "x": range(300)})
    p = make(tmp_path, frame)
    assert p.frame("t")["day"].to_list() == days
    assert "two digits" in " ".join(data.table_meta(p.store, "t")["notes"])


def test_versions_and_chapters_are_no_dates(tmp_path):
    frame = pl.DataFrame(
        {"version": ["1.2.3", "1.10.4", "2.3.1"] * 20, "chapter": ["3.1.4", "3.1.12", "2.4.1"] * 20}
    )
    p = make(tmp_path, frame)
    assert p.frame("t")["version"].cast(pl.String).to_list() == frame["version"].to_list()
    assert p.frame("t")["chapter"].cast(pl.String).to_list() == frame["chapter"].to_list()


def test_files_from_old_programs(tmp_path):
    p = lc.create(tmp_path / "p")
    (tmp_path / "mac.csv").write_bytes(b"a,b\r1,x\r2,y\r")
    p.add(tmp_path / "mac.csv")
    assert p.frame("mac").select("a", "b").rows() == [(1, "x"), (2, "y")]
    (tmp_path / "wide.csv").write_bytes("a,b\n1,x\n2,y\n".encode("utf-16-le"))
    p.add(tmp_path / "wide.csv")
    assert p.frame("wide").select("a", "b").rows() == [(1, "x"), (2, "y")]


@pytest.mark.parametrize("statement", ["VACUUM INTO '{}'", "ATTACH '{}' AS other"])
def test_a_query_on_sqlite_only_reads(tmp_path, statement):
    with sqlite3.connect(tmp_path / "shop.db") as db:
        db.execute("CREATE TABLE t AS SELECT 1 AS a")
    db.close()
    p, other = lc.create(tmp_path / "p"), tmp_path / "other.db"
    with pytest.raises(PipelineError):
        p.add(tmp_path / "shop.db", "t", sql=statement.format(other))
    assert not other.exists()
    p.add(tmp_path / "shop.db", "t", sql="SELECT count(*) AS n FROM t")


def test_a_new_file_that_misses_a_column_says_so(project, tmp_path):
    project.steps("people", [{"op": "derive", "name": "rich", "formula": "[income] / [age]"}])
    old = pl.read_csv(tmp_path / "people.csv")
    old.drop("income").write_csv(tmp_path / "less.csv")
    with pytest.raises(PipelineError, match="income"):
        project.add(tmp_path / "less.csv", like="people")
    old.drop("city").write_csv(tmp_path / "other.csv")
    assert "city" in " ".join(project.add(tmp_path / "other.csv", like="people")["notes"])


def test_an_old_table_further_back_is_noticed(project, tmp_path):
    project.save_query("SELECT * FROM people", "first")
    project.save_query("SELECT * FROM first", "second")
    assert data.outdated(project.store, "second") == []
    pl.read_csv(tmp_path / "people.csv").head(300).write_csv(tmp_path / "people.csv")
    project.add(tmp_path / "people.csv")
    assert data.outdated(project.store, "second") == ["first"]
    project.roles("second", left="target")
    assert "out of date" in " ".join(project.split("second")["warnings"])


# ---- statistics, seasons and groups


def test_omega_squared_equals_its_definition(tmp_path):
    rng = np.random.default_rng(0)
    values = [rng.normal(0, 1, 30), rng.normal(0.8, 3, 60), rng.normal(0.2, 0.5, 20)]
    names = np.repeat(["a", "b", "c"], [30, 60, 20])
    p = make(tmp_path, pl.DataFrame({"v": np.concatenate(values), "g": names}))
    every = np.concatenate(values)
    between = sum(len(v) * (v.mean() - every.mean()) ** 2 for v in values)
    within = sum(((v - v.mean()) ** 2).sum() for v in values)
    noise = within / (len(every) - 3)
    result = p.compare_groups("t", "v", "g")
    assert result["effect"]["value"] == pytest.approx(
        (between - 2 * noise) / (between + within + noise), rel=1e-3
    )


def test_ranks_without_overlap_have_no_p_value(tmp_path):
    p = make(tmp_path, pl.DataFrame({"v": [*range(20), *range(100, 120)], "g": ["a"] * 20 + ["b"] * 20}))
    result = p.compare_groups("t", "v", "g", method="rank")
    assert result["p"] is None and any(c["check"] == "separation" for c in result["checks"])


def test_a_test_on_groups_made_from_the_same_values_warns(tmp_path):
    rng = np.random.default_rng(0)
    p = make(tmp_path, pl.DataFrame({"x": rng.normal(size=300), "z": rng.normal(size=300)}))
    p.save_result(p.find_groups("t", 2), "found")
    checks = p.compare_groups("found", "x", "group")["checks"]
    assert any(c["check"] == "made from the same values" for c in checks)


def test_noise_has_no_season_and_a_real_one_is_found(tmp_path):
    rng = np.random.default_rng(3)
    months = pl.date_range(date(2019, 1, 1), date(2023, 12, 1), "1mo", eager=True)
    n = len(months)
    claimed = 0
    p = lc.create(tmp_path / "p")
    wave = 12 * np.sin(2 * np.pi * np.arange(n) / 12)
    columns = {f"n{i}": 100 + 10 * rng.normal(size=n) for i in range(12)}
    pl.DataFrame({"d": months, **columns, "real": 100 + wave + 5 * rng.normal(size=n)}).write_csv(
        tmp_path / "t.csv"
    )
    p.add(tmp_path / "t.csv")
    for name in columns:
        claimed += p.time_pattern("t", name, "d")["season_p"] < 0.01
    assert claimed <= 1
    found = p.time_pattern("t", "real", "d")
    assert found["season_p"] < 0.01 and "repeats with the season" in found["sentence"]


def test_one_cloud_is_not_called_groups(tmp_path):
    rng = np.random.default_rng(0)
    along = rng.normal(size=500)
    frame = pl.DataFrame({c: along + 0.4 * rng.normal(size=500) for c in "abcd"})
    p = make(tmp_path, frame)
    run = p.find_groups("t", 2)
    p.register(run, "g")
    gate = next(g for g in registry.gates(p.store, "g", 1) if g["gate"] == "clearer than one cloud")
    assert not gate["passed"] and "cloud" in " ".join(run["notes"])


def test_groups_are_compared_on_the_same_label(tmp_path):
    rng = np.random.default_rng(0)
    side = np.repeat([0, 1], 150)
    x = side * 8 + rng.normal(size=300)
    p = make(tmp_path, pl.DataFrame({"x": x, "sex": np.where(side, "male", "female")}))
    found = p.find_groups("t", 2)["result"]["columns"]
    compared = next(c for c in found if c["column"] == "sex")["compared"]
    assert compared["differences"][0] * compared["differences"][1] < 0


def test_a_column_that_names_the_rows_is_left_out(tmp_path):
    rng = np.random.default_rng(0)
    frame = pl.DataFrame({"order_id": range(200), **{c: rng.normal(size=200) for c in ("a", "b", "paid")}})
    p = make(tmp_path, frame)
    run = p.find_groups("t", 2)
    assert run["spec"]["features"] == ["a", "b", "paid"] and "order_id" in " ".join(run["notes"])
    assert "order_id" not in p.clustermap("t")["columns"]
    assert "order_id" in p.clustermap("t", ["order_id", "a"])["columns"]


def test_a_forecast_says_when_the_history_is_thin(tmp_path):
    days = [date(2024, 1, 1) + timedelta(i) for i in range(200)]
    rng = np.random.default_rng(0)
    parts = [pl.DataFrame({"day": days, "shop": s, "units": 50 + rng.normal(size=200)}) for s in ("a", "b")]
    p = make(tmp_path, pl.concat(parts), "forecasting", None, units="target", day="time", shop="group")
    p.split("t", horizon=7)
    run = p.train("ets")
    pl.concat([parts[0].tail(5), parts[1].tail(43).head(40)]).write_csv(tmp_path / "few.csv")
    said = " ".join(p.predict(run, tmp_path / "few.csv", tmp_path / "out.csv")["notes"])
    assert "shorter than" in said and "stops up to" in said
