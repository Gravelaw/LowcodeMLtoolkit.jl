"""Faults that the council found in the app on 2026-12-26: each was silent or misleading. All rows here are made up."""

import json
import re
import signal
import subprocess
import sys
import time

import numpy as np
import polars as pl
import pytest
import scipy.stats
from conftest import people
from playwright.sync_api import expect
from test_jobs import wait
from test_ui import page, workbench  # noqa: F401

import lowcodeml as lc
from lowcodeml import PipelineError, data, jobs, kept, stats, training
from lowcodeml import portable as core
from lowcodeml import registry as reg
from lowcodeml.cli import main
from lowcodeml.jobs import JobRunner
from lowcodeml.project import read_json, write_json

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
    turned.register(run, "m")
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
    turned.register(run, "m")
    turned.final_evaluation(run)
    path = turned.store.path / "evaluations.json"
    seen = json.loads(path.read_text())
    path.write_text(json.dumps([{k: v for k, v in e.items() if k != "simple"} for e in seen]))
    split = training.get_split(turned.store)
    guess = training.simple_on_test(turned.store, run, split)
    dev = pl.read_parquet(data.split_file(turned.store, split["id"], "dev"))["y"]
    test = pl.read_parquet(data.split_file(turned.store, split["id"], "test"))["y"]
    assert guess["rmse"] == pytest.approx(float(((test - dev.mean()) ** 2).mean() ** 0.5))
    assert "better than the average on the test rows" in failed_gates(turned)


def failed_gates(project, name="m"):
    return {g["gate"] for g in reg.gates(project.store, name, 1) if not g["passed"]}


# ---- 2. and 6. import


def test_values_that_do_not_fit_the_table_before_are_named(tmp_path):
    p = lc.create(tmp_path / "p")
    p.add(file(tmp_path, "prices", {"id": range(60), "price": [1.5 + i for i in range(60)]}))
    words = ["unknown", "n. a. x", *[str(i) for i in range(58)]]
    new = file(tmp_path, "new", {"id": range(60), "price": words})
    [note] = [n for n in p.add(new, "later", like="prices")["notes"] if "blank now" in n]
    assert "'price': 2 values do not fit the type number, which 'prices' has" in note
    assert '"unknown"' in note
    assert p.frame("later")["price"].null_count() == 2
    assert any("blank now" in n for n in p.add(new, "prices")["notes"])  # and when it replaces the table
    assert not any("blank now" in n for n in p.add(new, "own")["notes"])


def test_amounts_in_several_currencies_stay_text(tmp_path):
    p = lc.create(tmp_path / "p")
    mixed = [f"{s}{i}" for i, s in enumerate(["$", "€"] * 40)]
    meta = p.add(file(tmp_path, "mixed", {"cost": mixed, "fee": [f"${i}" for i in range(80)]}))
    assert meta["types"]["cost"] in ("text", "category")
    assert meta["types"]["fee"] == "amount"
    [note] = [n for n in meta["notes"] if "'cost'" in n]
    assert "$ and €" in note and "choose amount" in note
    p.types("mixed", cost="amount")  # somebody who knows better can say so
    assert p.frame("mixed")["cost"].sum() == sum(range(80))
    some = p.add(file(tmp_path, "some", {"rate": [f"{i}%" if i % 2 else f"{i}" for i in range(80)]}))
    assert any("50% of the values are written with %" in n for n in some["notes"])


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
    assert any("kepid" in w for w in p.split("stars")["warnings"])


def test_names_in_small_letters():
    for name in ("kepid", "userid", "customer_id", "nflId", "my_userid"):
        assert data.names_rows(name), name
    for name in ("paid", "is_valid", "covid", "grid", "bid", "highest_bid", "humid", "thyroid", "unpaid"):
        assert not data.names_rows(name), name


def test_a_category_that_is_called_an_id_gets_the_right_reason(tmp_path):
    rng = np.random.default_rng(0)
    p = lc.create(tmp_path / "p", task="regression")
    columns = {"category_id": rng.integers(1, 17, 2000), "video_id": range(2000), "y": rng.normal(size=2000)}
    p.add(file(tmp_path, "t", {**columns, "x": rng.normal(size=2000)}))
    p.roles("t", y="target")
    p.split("t")
    notes = {n.split("'")[1]: n for n in p.train("ridge")["notes"] if "was left out" in n}
    assert "has only 16 values" in notes["category_id"] and "type category" in notes["category_id"]
    assert "only names the rows" in notes["video_id"]
    p.types("t", category_id="category")
    p.split("t")
    assert "category_id" in p.train("ridge")["spec"]["features"]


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
        found = stats._two_groups({"a": a, "b": b}, "rank")
        if found["p"] is None:
            continue
        assert found["p"] == pytest.approx(scipy.stats.brunnermunzel(a, b).pvalue)
        low, high = found["interval"]
        assert (low > 0.5 or high < 0.5) == (found["p"] < 0.05)


# ---- 9. the time limit


def slow(monkeypatch, seconds):
    """Every fold takes this long, in this process."""
    real = training.folds._fit

    def fit(df, spec, number, learned, took, forgive):
        time.sleep(seconds)
        took_before = len(took)
        found = real(df, spec, number, learned, took, forgive)
        took[took_before] += seconds
        return found

    monkeypatch.setattr(training.folds, "_fit", fit)
    monkeypatch.setattr(training.folds, "_workers", lambda *a: 1)


def test_a_search_ends_in_the_middle_of_a_round(split, monkeypatch):
    slow(monkeypatch, 0.2)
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


def test_the_first_model_is_finished_however_long_it_takes(split, monkeypatch):
    slow(monkeypatch, 0.3)
    run = split.tune("logistic", trials=50, minutes=0.01)
    assert len(run["trials"]) == 1
    assert any("longer than the limit" in n for n in run["notes"])


def test_a_stack_does_not_outlast_the_limit(split, monkeypatch):
    slow(monkeypatch, 0.1)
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
    deadline = time.monotonic() + 60
    while (kept.read(path) or {"trials": 0})["trials"] < 2:
        assert time.monotonic() < deadline
        time.sleep(0.05)
    found = runner.cancel(split.store, job["id"])
    assert found["state"] == "cancelled"
    assert found["kept"]["trials"] >= 2
    lines = [json.loads(line) for line in path.read_text().splitlines()][1:]
    assert found["kept"]["best"]["mean"] == min(t["mean"] for t in lines)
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
    deadline = time.monotonic() + 60
    while not kept.unfinished(split.store):
        assert time.monotonic() < deadline and process.poll() is None
        time.sleep(0.05)
    process.send_signal(signal.SIGINT)
    _, said = process.communicate(timeout=30)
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
    while (kept.read(path) or {"trials": 0})["trials"] < 3:
        time.sleep(0.05)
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
