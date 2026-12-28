"""The Explore page: what kind of outcome a regression has, and what rises or falls from step to step."""

import re

import numpy as np
import polars as pl
import pytest
from playwright.sync_api import expect
from test_more_groups_ui import choose
from test_ui import page, workbench  # noqa: F401  fixtures

import lowcodeml as lc


@pytest.fixture
def stays(page, workbench, tmp_path):  # noqa: F811
    rng, n = np.random.default_rng(4), 600
    arm, dose, days = rng.choice(["old", "new"], n), rng.choice([0, 10, 20, 40], n), rng.integers(20, 200, n)
    pay = 50 + 5 * (arm == "new") + rng.normal(0, 6, n)
    pay[:12] += 150
    severity = np.array(["mild", "moderate", "severe"])[
        np.digitize(rng.logistic(size=n) + (arm == "old"), [-1, 1])
    ]
    frame = {
        "stay": np.arange(n) + 7000,
        "arm": arm,
        "days": days,
        "dose": dose,
        "falls": rng.poisson(days / 60 * np.where(arm == "new", 0.6, 1.0) * rng.gamma(1.2, 1 / 1.2, n)),
        "severity": severity,
        "pay": pay,
        "healed": np.where(rng.random(n) < 0.3 + 0.008 * dose, "yes", "no"),
    }
    p = lc.create(tmp_path / "projects" / "ward", task="analysis")
    pl.DataFrame(frame).write_parquet(tmp_path / "stays.parquet")
    p.add(tmp_path / "stays.parquet", "stays")
    p.roles("stays", stay="id")
    base = workbench.split("#")[0]
    page.goto(workbench)

    def go(question: str):
        page.goto(f"{base}#/ward/explore?table=stays&q={question}")
        expect(page.get_by_role("button", name=re.compile("^Question: "))).to_be_visible()

    return p, go


def in_order(page):  # noqa: F811
    choose(page, "Lowest step", "mild")
    for place, step in enumerate(("moderate", "severe")):
        page.get_by_role("combobox", name="The next step", exact=True).nth(place).select_option(step)


def test_from_step_to_step(page, stays):  # noqa: F811
    p, go = stays
    go("steps")
    choose(page, "Outcome", "healed")
    choose(page, "Steps", "dose")  # numbers have an order, so nobody is asked for it
    expect(page.get_by_role("combobox", name="Lowest step", exact=True)).to_have_count(0)
    expect(page.get_by_role("combobox", name="Share of", exact=True)).to_have_value("true")
    page.get_by_role("button", name="Answer", exact=True).click()
    lead = page.locator(".says .lead").first
    expect(lead).to_contain_text("The share of 'yes' rises with dose")
    expect(page.locator(".says svg").first).to_contain_text("dose = 40")

    choose(page, "Outcome", "pay")
    choose(page, "Steps", "severity")
    expect(page.get_by_label("Share of", exact=True)).to_be_hidden()
    page.get_by_role("button", name="Answer", exact=True).click()
    expect(page.locator(".panel .notice.bad")).to_contain_text("the lowest first")
    in_order(page)
    page.get_by_role("button", name="Answer", exact=True).click()
    expect(lead).to_contain_text("of two rows from different steps")
    assert p.test_log()[-1]["asked"]["settings"]["order"] == ["mild", "moderate", "severe"]


def test_what_the_outcome_is(page, stays):  # noqa: F811
    _, go = stays
    go("regression")
    kind = page.get_by_role("combobox", name="What the outcome is", exact=True)
    expect(page.get_by_label("Counted out of", exact=True)).to_be_hidden()
    choose(page, "Outcome", "falls")
    page.get_by_role("checkbox", name="arm", exact=True).first.check()
    kind.select_option("poisson")
    choose(page, "Counted out of", "days")
    estimate = page.get_by_role("button", name="Estimate", exact=True)
    estimate.click()
    table = page.locator(".says table").first
    expect(table).to_contain_text("ratio (95% range)")

    choose(page, "Outcome", "pay")
    kind.select_option("huber")
    estimate.click()
    expect(table).to_contain_text("usual regression (95% range)")
    least = page.locator("section", has=page.get_by_role("heading", name="Rows that count least"))
    expect(least).to_contain_text("70")
    expect(least.get_by_role("button", name="Full screen")).to_be_visible()
    expect(least.get_by_role("button", name="Add to report")).to_have_count(0)

    choose(page, "Outcome", "severity")
    kind.select_option("ordered")
    expect(page.get_by_label("Averages for each", exact=True)).to_be_hidden()
    # The steps are asked for twice, for the column and for the kind. A late reply leaves what was chosen meanwhile.
    choose(page, "Lowest step", "mild")
    kind.dispatch_event("change")
    page.wait_for_timeout(300)
    expect(page.get_by_role("combobox", name="Lowest step", exact=True)).to_have_value("mild")
    in_order(page)
    estimate.click()
    expect(page.locator(".says .lead").first).to_contain_text("a higher step of severity")
    expect(table).to_contain_text("odds ratio (95% range)")
