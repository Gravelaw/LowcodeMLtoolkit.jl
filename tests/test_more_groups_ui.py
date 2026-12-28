"""The Explore page: one control, a value from before, the same people at three times, and averages in a regression."""

import re

import numpy as np
import polars as pl
import pytest
from playwright.sync_api import expect
from test_more_groups import RUNS, WARP
from test_ui import page, workbench  # noqa: F401  fixtures

import lowcodeml as lc


@pytest.fixture
def explored(page, workbench, tmp_path):  # noqa: F811
    rng = np.random.default_rng(4)
    arm, before = np.repeat(["placebo", "low", "high"], 40), rng.normal(150, 12, 120)
    after = (
        30 + 0.8 * before - np.where(arm == "low", 6, np.where(arm == "high", 12, 0)) + rng.normal(0, 5, 120)
    )
    p = lc.create(tmp_path / "projects" / "trial", task="analysis")
    trial = pl.DataFrame({"arm": arm, "before": before, "after": after})
    for name, frame in (("trial", trial), ("runs", RUNS), ("warp", WARP)):
        frame.write_parquet(tmp_path / f"{name}.parquet")
        p.add(tmp_path / f"{name}.parquet", name)
    base = workbench.split("#")[0]
    page.goto(workbench)

    def go(table: str, question: str):
        page.goto(f"{base}#/trial/explore?table={table}&q={question}")
        expect(page.get_by_role("button", name=re.compile("^Question: "))).to_be_visible()

    return p, go


def choose(page, name, value):  # noqa: F811
    page.get_by_role("combobox", name=name, exact=True).select_option(value)


def test_one_control_and_a_value_from_before(page, explored):  # noqa: F811
    p, go = explored
    go("trial", "groups")
    choose(page, "Number", "after")
    page.locator(".panel summary", has_text="Options").click()
    choose(page, "With three or more groups, compare", "placebo")
    page.get_by_role("button", name="Test", exact=True).click()
    expect(page.get_by_text("Each group against placebo").first).to_be_visible()
    expect(
        page.get_by_role("cell", name="high − placebo").or_(page.get_by_text("high − placebo")).first
    ).to_be_visible()

    choose(page, "Was there a value before?", "before")
    expect(page.get_by_role("combobox", name="With three or more groups, compare")).to_be_hidden()
    page.get_by_role("button", name="Test", exact=True).click()
    expect(page.get_by_text("Average after by arm, with before held equal").first).to_be_visible()
    expect(page.locator(".says .lead").first).to_contain_text("With before held equal")
    assert any("placebo" in str(one["variables"]) for one in p.test_log())


def test_the_same_people_at_three_times(page, explored):  # noqa: F811
    _, go = explored
    go("runs", "groups")
    choose(page, "Number", "time")
    page.locator(".panel summary", has_text="Options").click()
    choose(page, "Compare", "rank")
    choose(page, "Measured on", "man")
    page.get_by_role("button", name="Test", exact=True).click()
    expect(page.get_by_text("Which groups differ").first).to_be_visible()
    expect(page.get_by_text("Friedman").first).to_be_attached()


def test_averages_in_a_regression(page, explored):  # noqa: F811
    _, go = explored
    go("warp", "regression")
    choose(page, "Outcome", "breaks")
    page.locator(".panel").get_by_role("button", name="All", exact=True).click()
    choose(page, "Averages for each", "tension")
    page.locator(".panel summary", has_text="Options").click()
    page.get_by_role("checkbox", name="wool and tension").check()
    page.get_by_role("button", name="Estimate", exact=True).click()
    expect(page.get_by_text("Average breaks by tension, others held equal").first).to_be_visible()
    expect(page.get_by_text("Which labels of tension differ").first).to_be_visible()
    expect(page.locator(".says .lead").first).to_contain_text("With the others held equal")
