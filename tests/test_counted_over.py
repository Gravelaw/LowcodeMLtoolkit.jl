"""A count for one day, one square metre, one customer: what a number was counted over."""

import re
import subprocess
import sys
from pathlib import Path

import numpy as np
import polars as pl
import pytest
from playwright.sync_api import expect
from sklearn.linear_model import PoissonRegressor
from test_ui import page, workbench  # noqa: F401

import lowcodeml as lc
from lowcodeml import data, networks, registry, store_files, training, watch
from lowcodeml.actions import run_action
from lowcodeml.data import counted_over
from lowcodeml.portable import PipelineError
from lowcodeml.scoring import Scorer, score_file


def visits(folder, rows=600):
    dice = np.random.default_rng(5)
    age, days = dice.normal(0, 1, rows), dice.integers(1, 60, rows)
    count = dice.poisson(np.exp(-1 + 0.5 * age) * days)
    pl.DataFrame({"age": age, "days": days, "visits": count}).write_csv(folder / "t.csv")
    return folder / "t.csv"


@pytest.fixture
def clinic(tmp_path):
    p = lc.create(tmp_path / "clinic", task="regression")
    p.add(visits(tmp_path))
    p.roles("t", visits="target")
    return p


def test_a_count_is_learned_for_one_of_what_it_covers(clinic):
    said = clinic.count_over("t", "days")["counted_over"]
    assert said == {"count": "visits", "over": "days", "target": "visits per days"}
    entry = clinic.store.table_entry("t")
    assert entry["roles"] == {"visits per days": "target", "visits": "ignore", "days": "weight"}
    clinic.split("t", folds=3)
    run = clinic.train("lightgbm", params={"objective": "poisson"})
    assert set(run["spec"]["inputs"]) >= {"age"} and "visits" not in run["spec"]["features"]
    assert "days" not in run["spec"]["features"] and run["spec"]["weight"] == "days"
    # And back again, as if nothing had happened.
    clinic.count_over("t", None)
    entry = clinic.store.table_entry("t")
    assert entry["roles"] == {"visits": "target"} and entry["steps"] == [] and counted_over(entry) is None


def test_no_range_is_promised_for_a_rate_and_a_newer_file_keeps_it(clinic, tmp_path):
    clinic.count_over("t", "days")
    clinic.split("t", folds=3)
    run = clinic.train("glm")
    assert not run["spec"].get("range") and "range" not in run
    with pytest.raises(PipelineError, match="no range yet around visits counted over days"):
        clinic.train("glm", range=0.9)
    # A newer file, and a copy of it: the test rows are found in both by the count, which is what a file holds.
    old = pl.read_csv(tmp_path / "t.csv")
    old.vstack(old.head(1).with_columns(age=pl.lit(9.5))).write_csv(tmp_path / "t.csv")
    assert clinic.refresh("t")["fresh"]
    entry = clinic.store.table_entry("t")
    assert entry["locked"]["rows"] == 120
    old.with_columns(site=pl.lit("a")).write_csv(tmp_path / "copy.csv")
    clinic.add(tmp_path / "copy.csv")
    assert clinic.store.table_entry("copy")["locked"]["rows"] == 120
    assert counted_over(entry)["over"] == "days" and entry["roles"]["days"] == "weight"


@pytest.mark.parametrize("weighted", [False, True])
def test_it_learns_again_from_counts_that_came_later(tmp_path, weighted):
    table = pl.read_csv(visits(tmp_path)).with_row_index("id")
    table = table.with_columns(w=pl.lit(2.0) + pl.col("id") % 3) if weighted else table
    table.write_csv(tmp_path / "t.csv")
    p = lc.create(tmp_path / "again", task="regression")
    p.add(tmp_path / "t.csv")
    p.roles("t", visits="target", id="id", **({"w": "weight"} if weighted else {}))
    p.count_over("t", "days")
    p.split("t", folds=3)
    p.register(p.train("glm"), "visits")
    new = table.head(40).with_columns(pl.col("id") + 5000, age=pl.col("age") + 0.01)
    new = new.with_columns(days=pl.when(pl.col("id") == 5000).then(0).otherwise("days"))
    new.drop("visits").write_csv(tmp_path / "new.csv")
    new.select("id", "visits", "days").write_csv(tmp_path / "happened.csv")
    p.promote("visits", 1, waive=True, reason="first", by="Ada")
    p.add(tmp_path / "new.csv")
    run_action(p.store, "score", {"model": "visits@1", "source": "new", "name": "out.csv", "live": True})
    assert p.add_outcomes("visits@1", tmp_path / "happened.csv")["added"] == 39
    # What is known for one day becomes the count again, which is what the table of the model holds.
    made = p.renew("visits@1", tmp_path / "new.csv", save="more")
    assert made["added"] == 39
    rows = store_files.read(data.view_path(p.store, "more"))
    assert rows.tail(39)["visits"].to_list() == new["visits"].to_list()[1:]
    run = training.get_run(p.store, made["run"])
    assert run["spec"]["counted"]["over"] == "days" and not run["spec"].get("range")
    # The same from a file that holds the counts itself, named or not.
    new.with_columns(pl.col("id") + 1000).write_csv(tmp_path / "with.csv")
    assert p.renew("visits@1", tmp_path / "with.csv", actual="visits")["added"] == 39


def test_it_is_the_same_as_an_offset(tmp_path):
    """Learning the rate with the days as weights has the same best answer as the count with log(days) held in."""
    df = pl.read_csv(visits(tmp_path))
    x, days, count = df["age"].to_numpy(), df["days"].to_numpy(), df["visits"].to_numpy()
    rate = PoissonRegressor(alpha=0, tol=1e-10).fit(x[:, None], count / days, sample_weight=days)
    a, b = rate.intercept_, rate.coef_[0]
    expected = days * np.exp(a + b * x)  # the slope of the likelihood with an offset is 0 there
    assert abs((count - expected).sum()) < 1e-3 and abs(((count - expected) * x).sum()) < 1e-3
    assert a == pytest.approx(-1, abs=0.1) and b == pytest.approx(0.5, abs=0.05)


def test_a_network_learns_the_rate_too(clinic, torch):
    clinic.count_over("t", "days")
    clinic.split("t", folds=3)
    graph = networks.template("simple")
    graph["nodes"][-1]["settings"]["loss"] = "poisson"
    clinic.save_network("rate", graph)
    run = clinic.train("custom_network", params={"network": "rate", "max_epochs": 40})
    assert run["summary"]["rmse"]["mean"] < run["baseline"]["rmse"]["mean"]


def test_another_column_and_what_cannot_be_counted_over(clinic, tmp_path):
    with pytest.raises(PipelineError, match="two different columns"):
        clinic.count_over("t", "visits")
    clinic.count_over("t", "days")
    clinic.count_over("t", "age")  # it takes the place of the days
    entry = clinic.store.table_entry("t")
    assert counted_over(entry)["over"] == "age" and "days" not in entry["roles"] and len(entry["steps"]) == 1
    # Where nothing was covered there is no answer, and the row is left out.
    assert clinic.query('SELECT count(*) FROM t WHERE age <= 0 AND "visits per age" IS NOT NULL').item() == 0
    other = lc.create(tmp_path / "other", task="classification")
    other.add(tmp_path / "t.csv")
    other.roles("t", visits="target")
    with pytest.raises(PipelineError, match="Only a number"):
        other.count_over("t", "days")


def test_it_is_chosen_beside_the_target(page, workbench, tmp_path):  # noqa: F811
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    p = lc.create(tmp_path / "projects" / "clinic", task="regression")
    p.add(visits(tmp_path, 200))
    p.roles("t", visits="target")
    page.goto(workbench)
    page.get_by_role("link", name="clinic").first.click()
    page.goto(page.url.split("#")[0] + "#/clinic/data?table=t&choose=target")
    box = page.get_by_role("dialog")
    over = box.get_by_label(re.compile("^Is it a count or an amount over"))
    over.select_option("days")
    expect(box.get_by_text("Predict visits for one of days")).to_be_visible()
    box.get_by_role("button", name="Next", exact=True).click()
    expect(box.get_by_text("days (says how much a row counts)")).to_be_visible()
    assert counted_over(p.store.table_entry("t"))["over"] == "days"
    box.get_by_role("button", name="What to predict").click()
    expect(over).to_have_value("days")
    over.select_option("")
    box.get_by_role("button", name="Next", exact=True).click()
    expect(box.get_by_text("from the columns you tick")).to_be_visible()
    expect(box.get_by_text("days (says how much a row counts)")).to_have_count(0)
    assert p.store.table_entry("t")["roles"] == {"visits": "target"}
    assert not problems


def test_a_survey_weight_goes_on_counting(clinic, tmp_path):
    df = pl.read_csv(tmp_path / "t.csv").with_columns(sw=1.0 + pl.int_range(600) % 4)
    df.write_csv(tmp_path / "w.csv")
    clinic.add(tmp_path / "w.csv")
    clinic.roles("w", visits="target", sw="weight")
    both = {"count": "visits", "over": "days", "target": "visits per days", "weight": "sw"}
    assert clinic.count_over("w", "days")["counted_over"] == both
    entry = clinic.store.table_entry("w")
    assert entry["roles"] == {
        "visits per days": "target", "sw times days": "weight", "visits": "ignore", "sw": "ignore", "days": "ignore",
    }  # fmt: skip
    clinic.split("w", folds=3)
    run = clinic.train("lightgbm")
    assert run["spec"]["features"] == ["age"]
    held = store_files.read(clinic.store.path / "splits" / run["split"] / "dev")
    assert (held["sw times days"] == held["sw"] * held["days"]).all()
    # New rows need neither of them.
    df.select("age").write_csv(tmp_path / "new.csv")
    clinic.predict(run, tmp_path / "new.csv", tmp_path / "said.csv")
    clinic.count_over("w", None)
    entry = clinic.store.table_entry("w")
    assert entry["roles"] == {"visits": "target", "sw": "weight"} and entry["steps"] == []
    # The other way round: the count first, then the weight, and its use taken away again.
    clinic.count_over("w", "days")
    clinic.roles("w", sw=None)
    assert "weight" not in counted_over(clinic.store.table_entry("w"))
    clinic.roles("w", sw="weight", age="feature")
    entry = clinic.store.table_entry("w")
    assert counted_over(entry) == both and entry["roles"]["age"] == "feature"
    clinic.roles("w", **{"sw times days": "ignore"})
    entry = clinic.store.table_entry("w")
    assert (
        counted_over(entry) == {k: v for k, v in both.items() if k != "weight"} and len(entry["steps"]) == 1
    )


def test_what_would_stop_the_days_from_counting_is_refused(clinic):
    clinic.count_over("t", "days")
    before = clinic.store.table_entry("t")
    for change in ({"days": None}, {"days": "ignore"}):
        with pytest.raises(PipelineError, match="counted over days"):
            clinic.roles("t", **change)
    assert clinic.store.table_entry("t") == before
    clinic.roles("t", age="group")
    with pytest.raises(PipelineError, match="cannot also count once"):
        clinic.roles("t", each_id_once=True)
    clinic.count_over("t", None)
    clinic.roles("t", each_id_once=True)
    with pytest.raises(PipelineError, match="counts once here"):
        clinic.count_over("t", "days")


def test_a_split_says_why_rows_are_left_out(clinic, tmp_path):
    df = pl.read_csv(tmp_path / "t.csv").with_columns(
        days=pl.when(pl.int_range(600) < 9).then(0).otherwise("days")
    )
    df.write_csv(tmp_path / "zero.csv")
    clinic.add(tmp_path / "zero.csv")
    clinic.roles("zero", visits="target")
    clinic.count_over("zero", "days")
    said = clinic.split("zero", folds=3)["warnings"]
    assert any(
        s.startswith("9 rows without visits, or with days blank, 0 or less, are not used") for s in said
    )


def test_a_range_for_a_rate_is_refused(clinic, torch):
    graph = networks.template("simple")
    graph["nodes"][-1]["settings"]["loss"] = "range"
    clinic.split("t", folds=3)
    assert clinic.check_network(graph)["ready"]
    clinic.save_network("wide", graph)
    clinic.count_over("t", "days")
    clinic.split("t", folds=3)
    said = clinic.check_network(graph)
    assert not said["ready"] and "visits counted over days" in said["problems"][0]["text"]
    with pytest.raises(PipelineError, match="A range does not work yet for visits counted over days"):
        clinic.train("custom_network", params={"network": "wide", "max_epochs": 2})
    graph["nodes"][-1]["settings"]["loss"] = said["problems"][0]["fix"]["value"]
    assert clinic.check_network(graph)["ready"]


def uneven(folder, name, rows, seed):
    """Many rows with a short time, whose rates vary most."""
    dice = np.random.default_rng(seed)
    age, days = dice.normal(0, 1, rows), np.exp(dice.uniform(np.log(0.5), np.log(100), rows))
    count = dice.poisson(np.exp(-1 + 0.5 * age) * days)
    ids = [f"{name}{i}" for i in range(rows)]
    pl.DataFrame({"id": ids, "age": age, "days": days, "visits": count}).write_csv(folder / f"{name}.csv")
    return folder / f"{name}.csv"


def in_use(tmp_path, *left_out):
    """What the app says about a good model after new rows of the same kind, with an outcome file."""
    p = lc.create(tmp_path / "live", task="regression")
    p.add(uneven(tmp_path, "t", 2000, 1))
    p.roles("t", visits="target", id="id")
    p.count_over("t", "days")
    p.split("t", folds=3)
    run = p.train("lightgbm")
    p.register(run, "rate")
    new = pl.read_csv(uneven(tmp_path, "n", 3000, 2))
    asked = tmp_path / "asked.csv"
    new.select("id", "age").write_csv(asked)
    version = registry.resolve(p.store, "rate@1")
    with watch.recorder_for(version, None) as recorder:
        score_file(Scorer(version, "rate@1"), asked, tmp_path / "said.csv", recorder=recorder)
    happened = tmp_path / "happened.csv"
    if left_out:
        new = new.with_columns((pl.col("visits") / pl.col("days")).alias("visits per days"))
    new.drop("age", *left_out).write_csv(happened)
    p.add_outcomes("rate@1", happened)
    return run, p.live_use("rate@1", min_rows=50)


def test_a_good_model_of_a_count_is_not_called_worse(tmp_path):
    run, said = in_use(tmp_path)
    assert said["expected"] == pytest.approx(run["summary"][run["metric"]]["mean"])
    assert said["counted_same"] is None
    assert said["accuracy"]["status"] == "ok"
    assert said["accuracy"]["score"] == pytest.approx(said["expected"], rel=0.15)


def test_outcomes_without_the_days_are_compared_with_the_same_kind_of_score(tmp_path):
    run, said = in_use(tmp_path, "days", "visits")
    plain = run["weights"]["summary"][run["metric"]]["mean"]
    assert "do not say how much each row counts (days)" in said["counted_same"]
    assert said["expected"] == pytest.approx(plain) and plain > 1.2 * run["summary"][run["metric"]]["mean"]
    assert said["accuracy"]["status"] == "ok"


@pytest.mark.parametrize("members", [1, 3])
def test_the_exported_code_goes_on_learning_the_rate(tmp_path, torch, members):
    """Rows of a long time say 2 for a day, the many of a short time say 6. Counted by days, the answer stays near 2."""
    p = lc.create(tmp_path / "clinic", task="regression")
    p.add(uneven(tmp_path, "t", 600, 1))
    p.roles("t", visits="target", id="ignore")
    p.count_over("t", "days")
    p.split("t", folds=3)
    graph = networks.template("simple")
    graph["nodes"][-1]["settings"] |= {"loss": "poisson", "members": members}
    p.save_network("rate", graph)
    run = p.train("custom_network", params={"network": "rate", "max_epochs": 5, "learning_rate": 0.03})
    folder = Path(p.export(run, format="pytorch")["path"])
    long = [i % 4 == 0 for i in range(1200)]
    more = {"age": [0.0] * 1200, "days": [100 if one else 1 for one in long]}
    pl.DataFrame({**more, "visits": [200 if one else 6 for one in long]}).write_csv(tmp_path / "more.csv")
    pl.DataFrame({"age": [0.0]}).write_csv(tmp_path / "new.csv")

    def python(*args):
        done = subprocess.run([sys.executable, *map(str, args)], capture_output=True, text=True, cwd=folder)
        assert done.returncode == 0, done.stderr
        return done.stdout

    pl.DataFrame({"age": [0.0], "visits per days": [2.0]}).write_csv(tmp_path / "bare.csv")
    refused = subprocess.run(
        [sys.executable, "learn.py", str(tmp_path / "bare.csv")], capture_output=True, text=True, cwd=folder
    )
    assert refused.returncode == 1 and "The file needs days for that" in refused.stderr
    assert "Before" in python("learn.py", tmp_path / "more.csv")
    python("answers.py", tmp_path / "new.csv", tmp_path / "said.csv", folder / "weights-new.npz")
    said = pl.read_csv(tmp_path / "said.csv").to_series(-1)[0]
    assert said == pytest.approx((300 * 200 + 900 * 6) / (300 * 100 + 900), rel=0.1)  # 2.1, and not 5
