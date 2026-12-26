"""A count for one day, one square metre, one customer: what a number was counted over."""

import re

import numpy as np
import polars as pl
import pytest
from playwright.sync_api import expect
from sklearn.linear_model import PoissonRegressor
from test_ui import page, workbench  # noqa: F401

import lowcodeml as lc
from lowcodeml import networks
from lowcodeml.data import counted_over
from lowcodeml.portable import PipelineError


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
