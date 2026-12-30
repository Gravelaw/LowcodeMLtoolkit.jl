"""Faults that the council found in the app on 2026-12-26: each was silent or misleading. All rows here are made up."""

import itertools
import json
import os
import re
import signal
import subprocess
import sys
import time

import numpy as np
import polars as pl
import pytest
import scipy.stats
from conftest import PATIENCE, people, until
from fastapi.testclient import TestClient
from playwright.sync_api import expect
from test_jobs import wait
from test_ui import page, workbench  # noqa: F401

import lowcodeml as lc
from lowcodeml import (
    PipelineError,
    actions,
    data,
    jobs,
    kept,
    portable_network,
    profile,
    ranks,
    report,
    sql,
    store_files,
    training,
)
from lowcodeml import portable as core
from lowcodeml import registry as reg
from lowcodeml.cli import main
from lowcodeml.jobs import JobRunner
from lowcodeml.project import read_json, write_json
from lowcodeml.scoring import Scorer, score_file
from lowcodeml.serve import create_app
from lowcodeml.stream import FileSource, JsonlSink, run_stream

SAID = {"meant_for": "planning", "not_meant_for": "single people", "contact": "Ada"}  # for the card

WHO = {"by": "dana", "reason": "test"}


def file(folder, name, columns):
    path = folder / f"{name}.csv"
    pl.DataFrame(columns).write_csv(path)
    return path


def failed(checks):
    return {c["check"]: c["detail"] for c in checks if not c["ok"]}


# ---- 1. promotion


@pytest.fixture
def turned(tmp_path):
    """x goes with y in the first rows, and the other way round in the last ones, which become the test rows."""
    rng = np.random.default_rng(0)
    x, late = rng.normal(size=600), np.arange(600) >= 480
    day = pl.Series(np.datetime64("2024-01-01") + np.arange(600)).cast(pl.Date)
    y = np.where(late, -5.0, 5.0) * x + rng.normal(size=600, scale=6)
    p = lc.create(tmp_path / "turned", task="regression")
    p.add(file(tmp_path, "rows", {"day": day, "x": x, "y": y}))
    p.roles("rows", y="target", day="time")
    p.split("rows", "time", test_size=0.2)
    return p


def test_a_model_that_loses_to_the_average_on_the_test_rows_is_stopped(turned):
    run = turned.train("ridge")
    turned.register(run, "m", **SAID)
    found = turned.final_evaluation(run)
    assert found["simple"][run["metric"]] < found["scores"][run["metric"]]
    gates = {g["gate"]: g["passed"] for g in reg.gates(turned.store, "m", 1)}
    assert gates["better than the average"]
    assert not gates["better than the average on the test rows"]
    with pytest.raises(PipelineError) as refused:
        turned.promote("m", 1, **WHO)
    assert refused.value.code == "gate"
    assert turned.promote("m", 1, waive=True, **WHO)["waived"] == ["better than the average on the test rows"]


def test_the_guess_is_worked_out_for_scores_from_before(turned):
    run = turned.train("ridge")
    turned.register(run, "m", **SAID)
    turned.final_evaluation(run)
    path = turned.store.path / "evaluations.json"
    seen = json.loads(path.read_text())
    path.write_text(json.dumps([{k: v for k, v in e.items() if k != "simple"} for e in seen]))
    split = training.get_split(turned.store)
    guess = training.simple_on_test(turned.store, run, split)
    dev = store_files.read(data.split_file(turned.store, split["id"], "dev"))["y"]
    test = store_files.read(data.split_file(turned.store, split["id"], "test"))["y"]
    assert guess["rmse"] == pytest.approx(float(((test - dev.mean()) ** 2).mean() ** 0.5))
    assert "better than the average on the test rows" in failed_gates(turned)


def failed_gates(project, name="m"):
    return {g["gate"] for g in reg.gates(project.store, name, 1) if not g["passed"]}


# ---- 2. and 6. import


def test_amounts_in_several_currencies_stay_text(tmp_path):
    p = lc.create(tmp_path / "p")
    mixed = [f"{s}{i}" for i, s in enumerate(["$", "€"] * 40)]
    meta = p.add(file(tmp_path, "mixed", {"cost": mixed, "fee": [f"${i}" for i in range(80)]}))
    assert meta["types"]["cost"] in ("text", "category")
    assert meta["types"]["fee"] == "amount_2"
    [note] = [n for n in meta["notes"] if "'cost'" in n]
    assert "$ and €" in note and "choose amount" in note
    p.types("mixed", cost="amount")  # somebody who knows better can say so
    assert p.frame("mixed")["cost"].sum() == sum(range(80))
    some = p.add(file(tmp_path, "some", {"rate": [f"{i}%" if i % 2 else f"{i}" for i in range(80)]}))
    assert any("50% of the values are written with %" in n and "Kept as text" in n for n in some["notes"])
    assert some["types"]["rate"] in ("text", "category")


# ---- 3. later rows


@pytest.fixture
def visits(tmp_path):
    p = lc.create(tmp_path / "visits", task="regression")
    day = lambda text: [np.datetime64(d) for d in text]  # noqa: E731
    base = {"person": [1, 2, 3], "signed": pl.Series(day(["2024-02-01"] * 3)), "y": [1.0, 2.0, 3.0]}
    seen = {
        "person": [1, 1, 2, 3],
        "seen": pl.Series(day(["2024-01-01", "2024-03-01", "2024-01-05", "2024-02-01"])),
        "cost": [1.5, 2.5, 3.5, 4.5],
    }
    p.add(file(tmp_path, "people", base))
    p.add(file(tmp_path, "seen_by", seen))
    p.roles("people", y="target", signed="time")
    return p


def test_a_summary_that_counts_later_rows_is_named(visits):
    found = visits.combine("people", "seen_by")
    [note] = [w for w in found["warnings"] if data.NOT_KNOWN_YET in w]
    assert "summary of seen_by" in note and "after signed for 1 of 3 rows (by seen)" in note


def test_the_split_says_so_too(tmp_path):
    rng, rows = np.random.default_rng(1), 120
    day = lambda n: np.timedelta64(n, "D")  # noqa: E731
    start = np.datetime64("2024-01-01")
    signed = start + rng.integers(0, 100, rows)
    p = lc.create(tmp_path / "v", task="regression")
    base = {"person": range(rows), "signed": pl.Series(signed), "y": rng.normal(size=rows)}
    p.add(file(tmp_path, "people", base))
    later = {
        "person": [*range(rows)] * 2,
        "seen": pl.Series([*(signed - day(5)), *(signed + day(5))]),
        "cost": rng.random(240),
    }
    p.add(file(tmp_path, "late", later))
    p.add(file(tmp_path, "early", {**later, "seen": pl.Series([*(signed - day(5)), *(signed - day(1))])}))
    for name in ("late", "early"):
        p.combine("people", name, save=f"with_{name}")
        p.roles(f"with_{name}", y="target")
        said = [w for w in p.split(f"with_{name}")["warnings"] if data.NOT_KNOWN_YET in w]
        assert len(said) == (name == "late")


# ---- 4., 5. and 12. several rows of one thing


def test_repeated_rows_are_named_beside_a_test(tmp_path):
    rng = np.random.default_rng(0)
    video, place = np.repeat(np.arange(100), 8), np.repeat(rng.choice(["a", "b"], 100), 8)
    views = np.repeat(rng.normal(size=100), 8) + 0.01 * rng.normal(size=800)
    p = lc.create(tmp_path / "p")
    p.add(file(tmp_path, "days", {"video_id": video, "place": place, "views": views, "likes": views**2}))
    for found in (
        p.compare_groups("days", "views", "place"),
        p.relate("days", "views", "likes"),
        p.regression("days", "views", ["place"]),
    ):
        said = failed(found["checks"])["repeated rows"]
        assert "800 rows have only 100 different values of video_id" in said
    grouped = p.regression("days", "views", ["place"], cluster="video_id")
    assert "repeated rows" not in failed(grouped["checks"])
    p.save_query("SELECT DISTINCT ON (video_id) * FROM days", "one")
    assert "repeated rows" not in failed(p.compare_groups("one", "views", "place")["checks"])


def test_forty_people_with_five_rows_each_are_named(tmp_path):
    rng = np.random.default_rng(0)
    p = lc.create(tmp_path / "p")
    person, kind = np.repeat(np.arange(40), 5), rng.integers(0, 2, 200)
    columns = {"person_id": person, "arm": np.where(person % 2, "a", "b"), "category_id": kind}
    p.add(file(tmp_path, "days", {**columns, "score": person / 10 + rng.normal(size=200, scale=0.1)}))
    said = failed(p.compare_groups("days", "score", "arm")["checks"])["repeated rows"]
    assert "200 rows have only 40 different values of person_id" in said


@pytest.mark.parametrize(
    ("name", "values", "warns"),
    [
        ("customer", ["Type 1", "Type 2", "Type 3", "Type 4"], False),
        ("customer", [1, 2, 3], False),
        ("person", [1, 2, 3, 4, 5], False),
        ("customer", ["C-101", "C-102", "C-103", "C-104"], True),
        ("customer_id", [1, 2, 3], True),
        ("patient", [1, 2, 3, 4, 5], True),
    ],
)
def test_kinds_of_customers_are_no_people(tmp_path, name, values, warns):
    rng = np.random.default_rng(0)
    p = lc.create(tmp_path / "p")
    who = rng.integers(0, len(values), 400)
    columns = {
        name: [values[i] for i in who],
        "arm": rng.choice(["a", "b"], 400),
        "score": rng.normal(size=400),
    }
    p.add(file(tmp_path, "t", columns))
    assert ("repeated rows" in failed(p.compare_groups("t", "score", "arm")["checks"])) == warns


@pytest.mark.parametrize("name", ["kepid", "patient", "Player"])
def test_many_rows_of_a_few_things_are_named(tmp_path, name):
    """5,000 rows of 25 patients: far under one in a hundred, and still not independent."""
    rng = np.random.default_rng(0)
    p = lc.create(tmp_path / "p", task="regression")
    columns = {name: rng.integers(0, 25, 5000), "x": rng.normal(size=5000), "y": rng.normal(size=5000)}
    p.add(file(tmp_path, "t", columns))
    p.roles("t", y="target")
    [question] = p.split("t")["related"]["questions"]
    assert (question["column"], question["different"]) == (name, 25) and "200 rows each" in question["text"]


@pytest.mark.parametrize("share", [0.2, 0.5, 0.8, 0.95])
def test_repeated_ids_are_named_at_every_share(tmp_path, share):
    rows, rng = 1000, np.random.default_rng(0)
    different = int(rows * share)
    ids = np.concatenate([np.arange(different), rng.integers(0, different, rows - different)])
    p = lc.create(tmp_path / "p", task="regression")
    p.add(
        file(
            tmp_path, "stars", {"kepid": 10_000 + ids, "x": rng.normal(size=rows), "y": rng.normal(size=rows)}
        )
    )
    p.roles("stars", y="target")
    split = p.split("stars")
    named = [*split["warnings"], *(q["text"] for q in split["related"]["questions"])]
    assert any("kepid" in w for w in named)


def test_names_in_small_letters():
    for name in ("kepid", "userid", "customer_id", "nflId", "my_userid"):
        assert data.names_rows(name), name
    for name in ("paid", "is_valid", "covid", "grid", "bid", "highest_bid", "humid", "thyroid", "unpaid"):
        assert not data.names_rows(name), name


def test_a_category_that_is_called_an_id_is_an_input(tmp_path):
    rng = np.random.default_rng(0)
    p = lc.create(tmp_path / "p", task="regression")
    columns = {
        "category_id": rng.integers(1, 17, 2000),
        "customer_id": rng.integers(0, 150, 2000),
        "video_id": range(2000),
    }
    p.add(file(tmp_path, "t", {**columns, "x": rng.normal(size=2000), "y": rng.normal(size=2000)}))
    p.roles("t", y="target")
    assert data.left_out(p.store, "t") == {"customer_id": "names rows", "video_id": "names rows"}
    assert [q["column"] for q in p.split("t")["related"]["questions"]] == ["customer_id"]
    run = p.train("ridge")
    assert run["spec"]["features"] == ["category_id", "x"]
    assert any("'category_id' is called an id but has only 16 values" in n for n in run["notes"])
    assert any("'video_id' was left out: it only names the rows" in n for n in run["notes"])
    p.types("t", category_id="category")
    p.split("t")
    assert not any("category_id" in n for n in p.train("ridge")["notes"])


# ---- 7. blanks that training never had


def test_a_blank_that_was_never_in_training_is_said(split, tmp_path):
    run = split.train("logistic")
    row = {"id": 1, "age": 40.0, "income": 50.0, "city": "Oslo"}
    new = tmp_path / "new.csv"
    pl.DataFrame([row, {**row, "id": 2, "income": None}, {**row, "id": 3, "age": None}]).write_csv(new)
    notes = split.predict(run, new, tmp_path / "out.csv")["notes"]
    assert [n for n in notes if "never blank" in n] == [
        "income: 1 blank value, but it was never blank in training. The model has not learned what that means, so its "
        "answer there is a guess."
    ]
    fitted = json.loads((split.store.path / "runs" / run["id"] / "model.json").read_text())
    for s in fitted["prep"]:
        del s["had_blanks"]  # a model from before
    assert core.new_blanks(fitted, pl.DataFrame({"income": [None]})) == {}


# ---- 8. drift


def test_a_column_that_stays_empty_is_no_alarm(tmp_path):
    p = lc.create(tmp_path / "p", task="classification")
    rows = people().with_columns(empty=pl.lit(None, pl.String))
    p.add(file(tmp_path, "people", rows))
    p.roles("people", left="target", id="id", branch="ignore", day="ignore")
    p.split("people")
    p.register(p.train("logistic"), "m")
    found = p.drift("m@1", file(tmp_path, "new", people(seed=3).with_columns(empty=pl.lit(None, pl.String))))
    assert [c["status"] for c in found["columns"] if c["column"] == "empty"] in ([], ["ok"])
    base = {"missing": 1.0, "kind": "number", "share": [0.0] * 3, "edges": [0, 1]}
    same = reg.judge_shape("empty", base, {"missing": 10, "counts": [0, 0, 0], "rows": 10}, 0.1, 0.25)
    filled = reg.judge_shape("empty", base, {"missing": 0, "counts": [5, 5, 0], "rows": 10}, 0.1, 0.25)
    assert (same["status"], filled["status"]) == ("ok", "warning")


# ---- 11. rank test


def test_range_and_p_value_of_the_rank_test_agree():
    rng = np.random.default_rng(0)
    for _ in range(300):
        a, b = rng.normal(size=rng.integers(4, 9)), rng.normal(1.2, 1, size=rng.integers(4, 9))
        found = ranks.pair(a, b, 0.05)
        if found["p"] is None:
            continue
        assert found["p"] == pytest.approx(scipy.stats.brunnermunzel(a, b).pvalue)
        low, high = found["interval"]
        assert (low > 0.5 or high < 0.5) == (found["p"] < 0.05)


# ---- 9. the time limit


SLOW = """
import time
from lowcodeml import portable as core
real = core.fit_fold
def fit(*args, **options):
    time.sleep({seconds})
    return real(*args, **options)
core.fit_fold = fit
"""


def slow(monkeypatch, tmp_path, seconds):
    """Every fold takes this long, in this process and in the workers, which load `sitecustomize` when they start."""
    real = core.fit_fold

    def fit(*args, **options):
        time.sleep(seconds)
        return real(*args, **options)

    monkeypatch.setattr(core, "fit_fold", fit)
    folder = tmp_path / "slow"
    folder.mkdir()
    (folder / "sitecustomize.py").write_text(SLOW.replace("{seconds}", str(seconds)))
    monkeypatch.setenv("PYTHONPATH", str(folder))
    monkeypatch.setattr(training.folds, "_workers", lambda *a: 1)


def test_a_search_ends_in_the_middle_of_a_round(split, monkeypatch, tmp_path):
    slow(monkeypatch, tmp_path, 0.2)
    begun = time.monotonic()
    run = split.tune("auto", models=["logistic", "random_forest", "lightgbm"], trials=50, minutes=0.04)
    assert (
        time.monotonic() - begun < 6
    )  # three kinds with five folds each would take 3 s for the first round alone
    assert run["tuning"]["ended"] == "minutes"
    assert run["model"] == "logistic"
    assert len(run["trials"]) < 3
    [note] = [n for n in run["notes"] if n.startswith("Not tried")]
    assert "LightGBM" in note


def test_the_first_model_is_finished_however_long_it_takes(split, monkeypatch, tmp_path):
    slow(monkeypatch, tmp_path, 0.3)
    run = split.tune("logistic", trials=50, minutes=0.01)
    assert len(run["trials"]) == 1
    assert any("longer than the limit" in n for n in run["notes"])


def test_a_stack_does_not_outlast_the_limit(split, monkeypatch, tmp_path):
    slow(monkeypatch, tmp_path, 0.1)
    run = split.tune("auto", models=["logistic", "lightgbm"], trials=4, minutes=0.03, stack=True)
    assert run["model"] != "stack"
    assert all(t["mean"] is not None for t in run["trials"] if t["trial"] == run["best_trial"])


def test_workers_are_stopped_when_the_time_is_up(split):
    begun = time.monotonic()
    space = {"n_estimators": {"from": 6000, "to": 9000}}
    run = split.tune("lightgbm", space=space, trials=100, minutes=0.15)
    assert run["tuning"]["ended"] == "minutes"
    assert time.monotonic() - begun < 40


# ---- 10. finished trials survive


def test_finished_trials_are_told_when_a_tuning_is_stopped(split):
    runner = JobRunner()
    asked = {"model": "lightgbm", "search": {"trials": 200}}
    job = runner.submit(split.store, "train", asked)
    path = split.store.path / "jobs" / job["id"] / kept.TRIALS
    until(lambda: (kept.read(path) or {"trials": 0})["trials"] >= 2, "two finished trials")
    found = runner.cancel(split.store, job["id"])
    assert found["state"] == "cancelled"
    assert found["kept"]["trials"] >= 2
    lines = [json.loads(line) for line in path.read_text().splitlines()][1:]
    assert found["kept"]["best"]["mean"] == min(
        t["mean"] for t in lines if "mean" in t
    )  # not of one cut short
    assert "Log loss" in found["kept"]["said"] or "log loss" in found["kept"]["said"].lower()
    assert jobs.list_jobs(split.store)[0]["kept"] == found["kept"]
    best = found["kept"]["best"]
    again = split.train("lightgbm", params=best["params"], prep=best["prep"])
    assert again["summary"][again["metric"]]["mean"] == pytest.approx(best["mean"], rel=1e-6)


def test_a_job_that_ends_well_keeps_nothing_extra(split):
    job = JobRunner().submit(split.store, "train", {"model": "logistic", "grid": {"C": [0.1, 1.0]}})
    done = wait(split.store, job)
    assert done["state"] == "succeeded"
    assert "kept" not in done


def test_a_line_cut_in_the_middle_does_no_harm(tmp_path):
    path = tmp_path / "t.jsonl"
    head = json.dumps({"metric": "auc", "words": "AUC"})
    line = json.dumps(
        {"trial": 1, "model": "svm", "params": {}, "prep": {}, "mean": 0.8, "sd": 0.1, "loss": -0.8}
    )
    path.write_text(f'{head}\n{line}\n{{"trial": 2, "mo', encoding="utf-8")
    found = kept.read(path)
    assert found["trials"] == 1
    assert found["said"] == "1 trial was finished before. The best one has AUC 0.8."
    path.write_text(head, encoding="utf-8")
    assert kept.read(path) is None


@pytest.mark.skipif(sys.platform == "win32", reason="Ctrl+C cannot be sent to one process there")
def test_a_stopped_command_tells_where_its_trials_are(split, capsys):
    folder = str(split.store.path)
    command = [
        sys.executable,
        "-m",
        "lowcodeml.cli",
        "train",
        "-p",
        folder,
        "lightgbm",
        "--search",
        "--trials",
        "200",
    ]
    process = subprocess.Popen(command, stderr=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    until(lambda: kept.unfinished(split.store) or process.poll() is not None, "a file of the search")
    assert process.poll() is None
    process.send_signal(
        signal.SIGINT
    )  # the first one asks for the best so far, the second one ends it at once
    first = process.stderr.readline()
    while first and "Press Ctrl+C again" not in first:
        first = process.stderr.readline()
    process.send_signal(signal.SIGINT)
    _, said = process.communicate(timeout=PATIENCE)
    assert process.returncode == 130
    assert "A tuning was cut off" in said and "searches" in said and "Traceback" not in said
    assert main(["runs", "-p", folder]) == 0
    assert "A tuning was cut off" in capsys.readouterr().err


def test_a_finished_search_leaves_no_file(split):
    split.tune("logistic", {"C": [0.1, 1.0]})
    assert kept.unfinished(split.store) == []
    assert not list((split.store.path / kept.FOLDER).glob("*"))


def test_the_browser_offers_the_best_settings_of_a_stopped_tuning(page, workbench, csv, tmp_path):  # noqa: F811
    p = lc.create(tmp_path / "projects" / "demo", task="classification")
    p.add(csv)
    p.roles("people", left="target", id="id", branch="ignore", day="ignore")
    p.split("people")
    runner = JobRunner()  # one, because each writes how the job ended
    job = runner.submit(p.store, "train", {"model": "lightgbm", "search": {"trials": 200}}, "My tuning")
    path = p.store.path / "jobs" / job["id"] / kept.TRIALS
    until(lambda: (kept.read(path) or {"trials": 0})["trials"] >= 3, "three finished trials")
    status = runner.cancel(p.store, job["id"])
    file_ = p.store.path / "jobs" / job["id"] / "status.json"
    write_json(file_, {**read_json(file_), "state": "interrupted"})
    page.goto(workbench)
    page.get_by_role("link", name="demo").first.click()
    expect(page.locator("#toasts")).to_contain_text(status["kept"]["said"])
    page.locator("#toasts").get_by_role("button", name="Use its settings").click()
    expect(page.get_by_text("The best settings from before the tuning was stopped")).to_be_visible()
    leaves = str(status["kept"]["best"]["params"]["num_leaves"])
    expect(page.get_by_label("Leaves per tree")).to_have_value(leaves)
    expect(page.get_by_role("button", name=re.compile("^Model: LightGBM"))).to_be_visible()
    page.get_by_role("button", name="Recent jobs").click()
    expect(
        page.locator("#recent, [popover]:popover-open").get_by_text("trials were finished before").first
    ).to_be_visible()
    expect(page.get_by_role("link", name="Use its settings")).to_be_visible()


# ---- 13. values the model never met


@pytest.fixture
def labelled(tmp_path):
    """x is 60% of the rows and means 100; b and c mean 0. No blanks."""
    p = lc.create(tmp_path / "labelled", task="regression")
    label = ["x"] * 180 + ["b"] * 60 + ["c"] * 60
    p.add(file(tmp_path, "rows", {"label": label, "y": [100.0 * (v == "x") for v in label]}))
    p.roles("rows", y="target")
    p.split("rows", test_size=0.0)
    return p


STRANGE = [{"label": "new"}, {"label": None}, {"label": "x"}]


def answers(project, run, rows, **options):
    scorer = Scorer(project.store.path / "runs" / str(run["id"]), allow_code=True)
    found, notes = scorer.records(rows, **options)
    return [r[scorer.spec["target"]] for r in found], notes


@pytest.mark.parametrize("model", ["linear", "ridge", "random_forest", "lightgbm"])
def test_a_value_the_model_never_met_counts_as_the_average_row(labelled, model):
    (new, blank, known), notes = answers(labelled, labelled.train(model), STRANGE)
    if model in ("linear", "ridge"):
        assert new == pytest.approx(60, abs=1) and blank == pytest.approx(60, abs=1)
        assert known == pytest.approx(100, abs=2)
    assert any("never seen" in n for n in notes) and any("never blank" in n for n in notes)


@pytest.mark.parametrize("first", ["embedding", "input", "tokens"])
def test_a_drawn_network_does_so_too(labelled, first):
    pytest.importorskip("torch")
    labelled.save_network("drawn", drawing(first))
    run = labelled.train("custom_network", params={"network": "drawn", "max_epochs": 60})
    fitted = read_json(labelled.store.path / "runs" / str(run["id"]) / "model.json")
    [step] = [s for s in fitted["model"]["steps"] if s["kind"] == first]
    [one] = step["reads"]["labels"]
    if first == "input":
        assert one["shares"] == pytest.approx([0.6, 0.2, 0.2])
    else:
        table = portable_network._unpack(step["weights"]["table0"])
        for code in (0, 1):
            np.testing.assert_allclose(table[code], np.array([0.6, 0.2, 0.2]) @ table[2:], atol=1e-5)
    (new, blank, known), notes = answers(labelled, run, STRANGE)
    assert new == pytest.approx(blank) and 5 < new < 98 < known + 10
    assert any("never seen" in n for n in notes) and any("never blank" in n for n in notes)


def drawing(first, columns="all"):
    """A small network that starts with this block."""
    kinds = [first, *(["pool"] if first == "tokens" else []), "dense", "output"]
    ids = [f"n{i}" for i in range(len(kinds))]
    nodes = [{"id": i, "kind": k, "settings": {}} for i, k in zip(ids, kinds, strict=True)]
    nodes[0]["settings"] = {"columns": columns}
    return {"nodes": nodes, "edges": [list(pair) for pair in itertools.pairwise(ids)]}


def test_a_network_keeps_the_columns_it_cannot_do_without():
    rng = np.random.default_rng(0)
    x = rng.normal(size=300)
    noise = {c: rng.choice(["a", "b", "c"], 300) for c in ("one", "two")}
    df = pl.DataFrame({"x": x, "z": rng.normal(size=300), **noise})
    prep = {"select": "auto"}

    def kept(needed):
        state = core.fit_prep(df, df.columns, prep, "custom_network", None, 3 * x, needed=needed)
        return {s["name"] for s in state if s["kind"] != "dropped"}

    assert kept(None) == {"x"}
    assert len(kept(portable_network.reads(network_spec("embedding"))) - {"x"}) == 1
    assert kept(portable_network.reads(network_spec("embedding", ["two"]))) == {"x", "two"}
    assert kept(portable_network.reads(network_spec("input"))) == {"x"}


def network_spec(first, columns="all"):
    return {"params": {"network": "drawn"}, "networks": {"drawn": drawing(first, columns)}}


# ---- 14. limits also hold for new rows


def test_limits_hold_for_new_rows_when_no_training_value_was_outside():
    df = pl.DataFrame({"a": [float(v) for v in range(101)]})
    for how, limits in {"iqr": [-50, 150], "far": [-125, 225], "percentile": [1, 99]}.items():
        [s] = core.fit_prep(df, ["a"], {"outliers": how, "scale": False}, "ridge")
        assert s["clip"] == pytest.approx(limits)
        x, _ = core.apply_prep(pl.DataFrame({"a": [1e7, 50.0]}), [s])
        assert x[:, 0].tolist() == pytest.approx([limits[1], 50])


def test_how_unusual_a_row_is_ends_at_the_most_unusual_training_row():
    rng = np.random.default_rng(0)
    df = pl.DataFrame({"a": rng.normal(size=300), "b": rng.normal(size=300)})
    state = core.fit_prep(df, ["a", "b"], {"unusual": True}, "ridge")
    trained = core.apply_prep(df, state)[0][:, -1]
    strange = core.apply_prep(pl.DataFrame({"a": [1e9], "b": [0.0]}), state)[0][:, -1]
    assert strange[0] == pytest.approx(trained.max())


# ---- 15. answers without end


@pytest.fixture
def steep(tmp_path):
    """The logarithm of y grows with x, which lies between -3 and 3."""
    p = lc.create(tmp_path / "steep", task="regression")
    x = np.linspace(-3, 3, 200)
    p.add(file(tmp_path, "rows", {"x": x, "y": np.expm1(x + 4)}))
    p.roles("rows", y="target")
    p.split("rows", test_size=0.0)
    p.register(p.train("linear", log_target=True), "steep")
    return p


FAR = [{"x": 900.0}, {"x": 9.0}, {"x": 1.0}]


def test_an_answer_without_end_is_blank_and_told_at_every_door(steep, tmp_path):
    scorer = Scorer(steep.store.path / "models" / "steep" / "0001")
    source, out = file(tmp_path, "new", pl.DataFrame(FAR).to_dict()), tmp_path / "out.csv"
    told = score_file(scorer, source, out)["notes"]
    by_file = pl.read_csv(out)["y"].to_list()
    assert by_file[0] is None and by_file[1] > 10 * np.expm1(7) and by_file[2] == pytest.approx(np.expm1(5))
    assert any("1 answer left blank" in n for n in told) and any("10 times the largest" in n for n in told)

    client = TestClient(create_app(steep.store.path / "models" / "steep" / "0001"))
    said = client.post("/v1/predict", json={"rows": FAR}).json()
    assert [r["y"] for r in said["predictions"]] == pytest.approx(by_file) and said["warnings"] == told
    assert "lowcodeml_answers_out_of_reach_total 2" in client.get("/metrics").text

    lines = tmp_path / "in.jsonl"
    lines.write_text("".join(json.dumps(r) + "\n" for r in FAR))
    sinks = JsonlSink(tmp_path / "out.jsonl"), JsonlSink(tmp_path / "bad.jsonl")
    totals = run_stream(scorer, FileSource(lines, tmp_path / "at.json"), *sinks, follow=False)
    streamed = [json.loads(line)["y"] for line in (tmp_path / "out.jsonl").read_text().splitlines()]
    assert streamed == pytest.approx(by_file)
    assert totals["unseen_values"] == {
        "y, no answer": 1,
        "y, far above what was learned": 1,
        "x, far outside": 2,
    }


# ---- 16. an answer does not depend on the rows sent with it


@pytest.fixture
def patients(tmp_path):
    rng = np.random.default_rng(0)
    p = lc.create(tmp_path / "patients", task="regression")
    bp = np.round(rng.normal(200, 30, 300), 1)
    columns = {
        "patient": np.repeat(np.arange(100), 3),
        "visit": np.tile([1, 2, 3], 100),
        "bp": pl.Series(np.where(np.tile([0, 0, 1], 100) == 1, np.nan, bp)).fill_nan(None),
        "y": bp + rng.normal(size=300),
    }
    p.add(file(tmp_path, "visits", columns))
    fill = {"op": "fill", "columns": ["bp"], "how": "forward", "within": ["patient"], "order": "visit"}
    p.steps("visits", [fill])
    p.roles("visits", y="target")
    p.split("visits", test_size=0.0)
    p.register(p.train("ridge", features=["bp"]), "bp")
    return p


def test_records_get_the_same_answer_alone_and_together(patients, tmp_path):
    rng = np.random.default_rng(1)
    rows = [
        {"patient": i // 2, "visit": i % 2 + 1, "bp": None if i % 2 else float(rng.normal(200, 30))}
        for i in range(100)
    ]
    scorer = Scorer(patients.store.path / "models" / "bp" / "0001")
    together, notes = scorer.records(rows)
    alone = [scorer.records([row])[0][0] for row in rows]
    assert together == alone
    assert any(n.startswith("bp: 50 blank values not filled") for n in notes)
    filled, notes = scorer.records(rows, from_rows=True)
    assert filled[1] == filled[0] != together[1] and not any("not filled" in n for n in notes)

    source = file(tmp_path, "new", pl.DataFrame(rows).to_dict())
    score_file(scorer, source, tmp_path / "out.csv")  # a file is a whole history
    assert pl.read_csv(tmp_path / "out.csv")["y"].to_list() == pytest.approx([r["y"] for r in filled])

    client = TestClient(create_app(patients.store.path / "models" / "bp" / "0001"))
    assert client.post("/v1/predict", json={"rows": rows}).json()["predictions"] == together
    assert "lowcodeml_unknown_values_total 50" in client.get("/metrics").text
    asked = client.post("/v1/predict", json={"rows": rows, "fill_from_rows": True}).json()
    assert asked["predictions"] == filled


def test_a_stream_fills_from_its_batch_only_when_asked(patients, tmp_path, capsys):
    rows = [{"patient": 1, "visit": 1, "bp": 270.0}, {"patient": 1, "visit": 2, "bp": None}]
    lines = tmp_path / "in.jsonl"
    lines.write_text("".join(json.dumps(r) + "\n" for r in rows))
    found = {}
    for name, more in {"plain": [], "filled": ["--fill-from-batch"]}.items():
        out = tmp_path / f"{name}.jsonl"
        command = ["stream", "-p", str(patients.store.path), "--model", "bp@1", "--in", str(lines), "--once"]
        assert main([*command, "--out", str(out), *more]) == 0
        found[name] = [json.loads(line)["y"] for line in out.read_text().splitlines()]
    assert found["filled"][0] == found["filled"][1] == found["plain"][0] != found["plain"][1]


# ---- 17. outcomes that are never the answer


@pytest.mark.parametrize("count", [2, 3, 12])
def test_an_outcome_that_is_never_the_answer_is_named(tmp_path, count):
    rng = np.random.default_rng(0)
    names = [f"kind {i}" for i in range(count)]
    common = rng.integers(0, max(1, count - 1), 1200)
    labels = [names[i] for i in common]
    for place in range(0, 1200, 60):  # the last kind is rare, and nothing tells it apart
        labels[place] = names[-1]
    p = lc.create(tmp_path / "kinds", task="classification")
    p.add(file(tmp_path, "rows", {"x": common + rng.normal(size=1200, scale=0.1), "y": labels}))
    p.roles("rows", y="target")
    p.split("rows", "stratified", test_size=0.0)
    notes = p.train("logistic")["notes"]
    [said] = [n for n in notes if "never answers" in n]
    assert f"'{names[-1]}' (20 rows)" in said
    assert not any("never answers" in n for n in p.train("baseline")["notes"])


# ---- 18. locked test rows, through other tables


@pytest.fixture
def locked(tmp_path):
    """Two tables, a copy, the same file added again and a join, all made before the test rows were set aside."""
    p = lc.create(tmp_path / "locked", task="regression")
    rng = np.random.default_rng(0)
    source = file(
        tmp_path, "rows", {"number": range(1000), "x": rng.normal(size=1000), "y": rng.normal(size=1000)}
    )
    other = file(tmp_path, "others", {"key": range(300), "z": rng.normal(size=300)})
    p.add(source)
    p.add(source, "again")
    p.add(other)
    p.roles("rows", y="target")
    p.save_copy("rows", "copy")
    p.save_query("SELECT * FROM rows WHERE number >= 0", "joined")
    p.split("rows")
    split = p.store.manifest()["active_split"]["id"]
    test = store_files.read(p.store.path / "splits" / split / "test")["number"]
    return p, set(test.to_list())


def seen(project, table):
    """The rows that Explore, the preview, SQL and the imported view show."""
    shown = [
        set(data.scoped_scan(project.store, table)[0].collect()["number"]),
        set(project.query(f"SELECT number FROM {table}")["number"]),
        {r["number"] for r in data.preview(project.store, table, limit=1000)["rows"]},
        {r["number"] for r in data.preview(project.store, table, limit=1000, imported=True)["rows"]},
    ]
    assert len(set(map(frozenset, shown))) == 1
    return shown[0]


def test_test_rows_stay_locked_in_every_table_with_the_same_rows(locked):
    p, test = locked
    assert len(test) == 200
    for table in ("rows", "again", "copy"):
        assert seen(p, table) == set(range(1000)) - test
    p.save_copy("rows", "later")
    assert not seen(p, "later") & test
    # A table made with a query before the split shows none of them either: they are found by their values.
    assert seen(p, "joined") == set(range(1000)) - test
    assert not any("shares a source file" in n for n in sql.query(p.store, "FROM joined")["notes"])
    assert "locked" not in data.scoped_file(p.store, "others")[2]["note"]


def test_splitting_another_table_does_not_open_the_first(locked):
    p, test = locked
    p.roles("others", z="target")
    p.split("others", seed=1)
    assert p.store.manifest()["active_split"]["table"] == "others"
    assert not seen(p, "rows") & test and not seen(p, "again") & test
    assert "200 locked test rows" in data.rows_apart(p.store, ["rows"])
    space = [i["id"] for i in p.disk_space()["items"]]
    assert not any(data.locks(p.store.manifest())["rows"] in i for i in space)
    p.remove("rows") if hasattr(p, "remove") else actions.remove_table(p.store, "rows")
    assert "rows" not in data.locks(p.store.manifest())


def test_only_the_purpose_to_explore_opens_them_and_it_is_remembered(locked):
    p, test = locked
    run = p.train("ridge")
    actions.set_task(p.store, "classification")
    assert not seen(p, "rows") & test
    actions.set_task(p.store, "analysis")
    assert test < seen(p, "rows")
    actions.set_task(p.store, "regression")
    p.split("rows")
    assert "open to everybody" in p.final_evaluation(run)["warning"]
    assert "test rows released" in (p.store.path / "audit.jsonl").read_text()


def test_a_result_kept_before_the_split_says_so(locked):
    p, _ = locked
    split = read_json(p.store.path / "splits" / p.store.manifest()["active_split"]["id"] / "split.json")
    made = {"rows": {"print": data.fingerprint(p.store, "rows")}}
    early = {"made": made, "created": "2020-01-01T00:00:00+00:00"}
    assert "locked as test rows later" in report.changed(p.store, early)
    assert report.changed(p.store, {**early, "created": split["created"]}) is None
    assert report.changed(p.store, {**early, "run": "1"}) is None


@pytest.mark.parametrize("rows", [399_999, 400_000])
def test_a_large_table_is_measured_from_random_rows(tmp_path, rows):
    """Two machines log in turn, and one of them is always bad."""
    turn = np.arange(rows) % 2
    df = pl.DataFrame({"__row": np.arange(rows), "machine": np.where(turn, "a", "b"), "bad": turn})
    [link] = profile._relations(df.lazy(), df.schema, "bad", rows)
    assert link["strength"] == pytest.approx(1.0)


# ---- faults of the council of 2026-12-30


def yes_no(tmp_path, right_of: int):
    """A table in which one column tells the answer in all but some rows."""
    rng = np.random.default_rng(3)
    x = rng.normal(size=600)
    real = x > 0
    real[rng.permutation(600)[:right_of]] ^= True
    p = lc.create(tmp_path / "p", task="classification")
    p.add(file(tmp_path, "t", {"x": x, "left": np.where(real, "yes", "no")}))
    p.roles("t", left="target")
    p.split("t", test_size=0.2)
    return p


SHARES = {"task": "classification", "threshold": 0.5, "classes": ["no", "yes"]}


def test_a_perfect_score_still_has_a_range(tmp_path):
    p = yes_no(tmp_path, 0)
    found = p.final_evaluation(p.train("lightgbm", metric="accuracy"))["range"]
    if found["score"] == 1:
        assert found["low"] == pytest.approx(120 / (120 + 1.959964**2), abs=1e-3) and found["high"] == 1
        assert "none is wrong" in found["note"]
    assert found["low"] < found["score"] and found["verdict"] == "passed"
    auc = p.final_evaluation(p.train("logistic", metric="roc_auc"))["range"]
    assert auc["score"] < 1 or (auc["low"] is None and "the same score" in auc["note"])


@pytest.mark.parametrize(
    ("metric", "wrong"), [("accuracy", 0), ("accuracy", 4), ("recall", 2), ("precision", 1)]
)
def test_ranges_of_shares_hold_as_often_as_they_say(metric, wrong):
    """Wilson's range by hand, and it stays as it was where there are enough rows of both kinds."""
    real = np.repeat([1.0, 0.0], 100)
    said = real.copy()
    at = 100 if metric == "precision" else 0
    said[at : at + wrong] = 1 - said[at : at + wrong]
    block = np.arange(200) % core.BLOCKS

    def score(use):
        return [core.score_metrics(real[use], said[use], "classification", 0.5, only=metric)[metric]]

    plain = core.leave_out(score, block)[0]
    found, note = core.checked_range(plain, metric, SHARES, real, said)
    n = {"accuracy": 200, "recall": 100, "precision": 100 + wrong}[metric]
    low, high = scipy.stats.binomtest(n - wrong, n).proportion_ci(method="wilson")
    assert (found["low"], found["high"]) == pytest.approx((low, high)) and "small numbers" in note
    together, note = core.checked_range(plain, metric, SHARES, real, said, kind="groups")
    assert together["low"] <= min(low, plain["low"]) and "can be wider" in note
    said[90:110] = 1 - said[90:110]
    plain = core.leave_out(score, block)[0]
    assert core.checked_range(plain, "accuracy", SHARES, real, said) == (plain, "")


def test_a_score_of_several_classes_with_few_errors_gets_a_range():
    real = np.arange(90) % 3
    said = np.eye(3)[real]
    spec = {"task": "classification", "threshold": 0.5, "classes": ["a", "b", "c"]}
    for metric in ("accuracy", "f1_micro", "top_2_accuracy"):
        found, _ = core.checked_range({"score": 1.0, "low": 1.0, "high": 1.0}, metric, spec, real, said)
        assert found["low"] == pytest.approx(90 / (90 + 1.959964**2), abs=1e-4)
    found, note = core.checked_range({"score": 1.0, "low": 1.0, "high": 1.0}, "f1_macro", spec, real, said)
    assert "low" not in found and note


def test_clusters_count_and_not_their_rows(tmp_path):
    rng = np.random.default_rng(1)
    ward = np.repeat(np.arange(6), 40)
    arm = np.where(ward % 2, "new", "old")
    y = rng.normal(size=240) + rng.normal(size=6)[ward]
    p = lc.create(tmp_path / "p")
    p.add(
        file(
            tmp_path,
            "t",
            {"ward": [f"w{w}" for w in ward], "arm": arm, "y": y, "well": np.where(y > 0, "yes", "no")},
        )
    )
    for outcome in ("y", "well"):
        r = p.regression("t", outcome, ["arm"], cluster="ward")
        [term] = [t for t in r["terms"] if "arm" in str(t["term"])]
        t_value = abs(term["estimate"] / term["se"])
        assert term["p"] == pytest.approx(2 * scipy.stats.t.sf(t_value, 5), rel=1e-3), outcome


@pytest.mark.parametrize("model", ["logistic", "svm", "lightgbm"])
def test_a_blank_date_can_be_estimated_from_another_date(tmp_path, model):
    rng, rows = np.random.default_rng(0), 400
    begin = np.datetime64("2024-01-01") + rng.integers(0, 300, rows)
    end = begin + rng.integers(1, 9, rows)
    y = rng.random(rows) < np.where(begin > np.datetime64("2024-06-01"), 0.8, 0.2)
    df = pl.DataFrame(
        {
            "admitted": begin,
            "discharged": end,
            "age": rng.normal(50, 9, rows),
            "back": np.where(y, "yes", "no"),
        }
    )
    df = df.with_columns(
        pl.when(pl.Series(rng.random(rows) > 0.1)).then(pl.col("discharged")).alias("discharged")
    )
    p = lc.create(tmp_path / "p", task="classification")
    p.add(file(tmp_path, "t", df))
    p.roles("t", back="target")
    p.split("t")
    assert p.train(model, prep="auto")["summary"]
    assert p.train(model, prep={"numeric_missing": "estimate", "dates": "parts"})["summary"]


def test_one_unreadable_project_does_not_keep_the_others_closed(tmp_path):
    from lowcodeml import api, mcp_server
    from lowcodeml.jobs import list_jobs

    good, bad = lc.create(tmp_path / "work" / "good"), lc.create(tmp_path / "work" / "bad")
    for rest in (bad.store.path / "jobs").iterdir():
        rest.unlink()
    (bad.store.path / "jobs").rmdir()
    assert list_jobs(bad.store) == []
    (bad.store.path / "project.toml").write_text("not = [a project")
    broken = good.store.path / "jobs" / "x"
    broken.mkdir()
    (broken / "status.json").write_text("{")
    space = api.Workspace(tmp_path / "work", [])
    client = TestClient(
        api.create_app(space, "key", 8765),
        base_url="http://127.0.0.1:8765",
        headers={"Authorization": "Bearer key"},
    )
    assert client.get("/api/projects/good").status_code == 200
    assert client.get("/api/projects/good/jobs").json() == []
    mcp_server.Server(space)


def test_the_browser_is_started_without_the_key(tmp_path, capsys, monkeypatch):
    from lowcodeml import api

    ours = [False]
    monkeypatch.setattr(api, "_is_ours", lambda _: ours[0])  # there is no connection behind a test client

    (tmp_path / "work").mkdir()
    space = api.Workspace(tmp_path / "work", [])

    def opened(first):
        return TestClient(api.create_app(space, "key", 8765, first=first), base_url="http://127.0.0.1:8765")

    client = opened("once")
    assert client.post("/api/start", json={"word": "other"}).status_code == 401
    foreign = client.post("/api/start", json={"word": "once"}, headers={"Origin": "http://evil.example"})
    assert foreign.status_code == 403
    assert client.post("/api/start", json={"word": "once"}).status_code == 401
    assert "Another account" in capsys.readouterr().err  # and the word is still good for the right one
    ours[0] = True
    assert client.post("/api/start", json={"word": "once"}).json() == {"token": "key"}
    assert not capsys.readouterr().err
    assert client.post("/api/start", json={"word": "once"}).status_code == 401
    assert "a second time" in capsys.readouterr().err
    assert opened(None).post("/api/start", json={"word": ""}).status_code == 401


@pytest.mark.skipif(sys.platform == "win32", reason="Windows opens its own browser")
def test_the_page_that_the_app_opens_gets_in_once(page, tmp_path):  # noqa: F811
    lc.create(tmp_path / "work" / "demo")
    browser, opened = tmp_path / "browser", tmp_path / "opened"
    browser.write_text(f'#!/bin/sh\necho "$1" > "{opened}"\n')
    browser.chmod(0o755)
    order = [sys.executable, "-m", "lowcodeml.cli", "ui", str(tmp_path / "work"), "--port", "0"]
    app = subprocess.Popen(order, stdout=subprocess.DEVNULL, env={**os.environ, "BROWSER": str(browser)})
    try:
        until(lambda: opened.is_file() and opened.read_text().strip(), "the browser")
        address = opened.read_text().strip()
        assert "token" not in address
        page.goto(address)
        expect(page.get_by_role("link", name="demo").first).to_be_visible()
        page.reload()
        expect(page.get_by_role("link", name="demo").first).to_be_visible()
        other = page.context.browser.new_context().new_page()
        other.goto(address)
        expect(other.locator("#lost")).to_contain_text("needs the private key")
    finally:
        app.terminate()
        app.wait(PATIENCE)
