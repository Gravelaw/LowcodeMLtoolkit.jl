"""The Explore page: which version is better, how many rows a test needs, and other answers about two groups."""

import re

import numpy as np
import polars as pl
import pytest
from playwright.sync_api import expect
from test_more_groups_ui import choose
from test_ui import page, workbench  # noqa: F401  fixtures

import lowcodeml as lc


@pytest.fixture
def shop(page, workbench, tmp_path):  # noqa: F811
    rng = np.random.default_rng(3)
    version = np.repeat(["old", "new"], 1000)
    bought = np.where(rng.random(2000) < np.where(version == "old", 0.10, 0.16), "yes", "no")
    spent = rng.normal(np.where(version == "old", 50, 52), 10)
    p = lc.create(tmp_path / "projects" / "shop", task="analysis")
    pl.DataFrame({"version": version, "bought": bought, "spent": spent}).write_parquet(
        tmp_path / "visits.parquet"
    )
    p.add(tmp_path / "visits.parquet", "visits")
    base = workbench.split("#")[0]
    page.goto(workbench)

    def go(question: str):
        page.goto(f"{base}#/shop/explore?table=visits&q={question}")
        expect(page.get_by_role("button", name=re.compile("^Question: "))).to_be_visible()

    return p, go


def test_two_versions(page, shop):  # noqa: F811
    p, go = shop
    go("versions")
    choose(page, "Outcome", "bought")
    expect(page.get_by_role("combobox", name="The version from before", exact=True)).to_have_value("old")
    expect(page.get_by_role("combobox", name="Share of", exact=True)).to_have_value("true")
    page.get_by_role("spinbutton", name="Planned visitors per version").fill("1000")
    page.get_by_role("button", name="Compare", exact=True).click()
    lead = page.locator(".says .lead").first
    expect(lead).to_contain_text("The share of 'yes' is")
    expect(page.get_by_text("Visitors of each version").first).to_be_visible()
    page.get_by_role("spinbutton", name="Planned visitors per version").fill("4000")
    page.get_by_role("button", name="Compare", exact=True).click()
    expect(lead).to_contain_text("Too early to decide: 2,000 of the planned 8,000 visitors")
    assert [one["asked"]["test"] for one in p.test_log()] == ["compare_ab"] * 2


def test_the_version_from_before_is_not_guessed(page, shop, tmp_path):  # noqa: F811
    p, go = shop
    pl.DataFrame(
        {"version": ["blue", "green"] * 200, "bought": ["yes", "no", "no", "no"] * 100}
    ).write_parquet(tmp_path / "colours.parquet")
    p.add(tmp_path / "colours.parquet", "visits")
    go("versions")
    before = page.get_by_role("combobox", name="The version from before", exact=True)
    expect(before.locator("option")).to_have_text(["Not chosen yet", "blue", "green"])
    expect(before).to_have_value("")
    page.get_by_role("button", name="Compare", exact=True).click()
    expect(page.get_by_text("Choose the version from before.")).to_be_visible()
    before.select_option("green")
    page.get_by_role("button", name="Compare", exact=True).click()
    expect(page.locator(".says .lead").first).to_contain_text("The share of 'yes' is")
    assert p.test_log()[-1]["asked"]["settings"]["control"] == "green"


def test_rows_needed_leads_to_the_versions(page, shop):  # noqa: F811
    p, go = shop
    go("plan")
    spread = page.get_by_role("spinbutton", name="How much it varies (standard deviation)")
    expect(spread).to_have_value(re.compile("^10[.]"))  # that of the column
    choose(page, "What do you compare between two groups?", "share")
    expect(spread).to_be_hidden()
    page.get_by_role("spinbutton", name="The share in the first group, in %").fill("10")
    page.get_by_role("spinbutton", name="Smallest difference that matters, in points").fill("2")
    page.get_by_role("button", name="Work it out").click()
    expect(page.get_by_text("You need 3,841 rows per group").first).to_be_visible()
    expect(page.get_by_text("Rows for other differences").first).to_be_visible()
    page.get_by_role("link", name="Use 3,841 per version in an A/B test").click()
    expect(page.get_by_role("spinbutton", name="Planned visitors per version")).to_have_value("3841")
    assert p.test_log() == []  # a plan tests nothing


def test_small_enough_and_how_sure(page, shop):  # noqa: F811
    _, go = shop
    go("groups")
    choose(page, "Number", "spent")
    choose(page, "Between groups in", "version")
    choose(page, "What do you want to know?", "equal")
    page.get_by_role("button", name="Test", exact=True).click()
    expect(page.get_by_text("Say which difference you would ignore").first).to_be_visible()
    page.get_by_role("spinbutton", name="Largest difference to ignore").fill("5")
    page.get_by_role("button", name="Test", exact=True).click()
    lead = page.locator(".says .lead").first
    expect(lead).to_contain_text("is small enough to ignore")
    expect(page.get_by_text("The dashed lines are your limits.").first).to_be_visible()
    choose(page, "What do you want to know?", "chances")
    page.get_by_role("button", name="Test", exact=True).click()
    expect(lead).to_contain_text("The chance that 'new' has the larger average is")
