"""The finer settings and the end of a search, as a person meets them on the Model page."""

import os

import pytest

pytest.importorskip("playwright")
from conftest import PATIENCE
from playwright.sync_api import expect
from test_ui import page, take, workbench  # noqa: F401

import lowcodeml as lc
from lowcodeml import training


@pytest.fixture
def one(page, workbench, csv, tmp_path):  # noqa: F811
    """A split project with its Model page open."""
    p = lc.create(tmp_path / "projects" / "one", task="classification")
    p.add(csv)
    p.roles("people", left="target", id="id", branch="ignore", day="ignore")
    p.split("people")
    page.goto(workbench)
    expect(page.get_by_role("link", name="one").first).to_be_visible()
    page.evaluate("location.hash = '#/one/model'")
    return p


def test_a_search_with_finer_settings(page, one):  # noqa: F811
    take(page, "Model", "LightGBM - Gradient-boosted trees")
    page.get_by_text("Settings of this model", exact=True).click()
    expect(page.get_by_label("Gain of a split, at least")).to_be_hidden()
    page.get_by_text("Finer settings", exact=True).click()
    page.get_by_label("Gain of a split, at least").fill("0.5")
    page.get_by_label("Trees", exact=True).fill("10")
    page.locator("select").filter(has_text="Search for good ones").select_option("search")
    page.get_by_text("Where to look", exact=True).click()
    most = min(256, training.get_split(one.store)["rows"]["dev"] // 2)
    expect(page.get_by_label("Leaves per tree: to")).to_have_value(str(most))
    page.get_by_text("More limits", exact=True).click()
    page.get_by_label("End after this many trials without a better one").fill("5")
    if folder := os.environ.get("ITHAX_PICTURES"):
        page.screenshot(path=f"{folder}/search.png", full_page=True)
    page.get_by_role("button", name="Train", exact=True).click()
    expect(page.get_by_role("heading", name="Run 0001")).to_be_visible(timeout=PATIENCE * 1000)
    run = one.runs()[-1]
    assert run["spec"]["params"]["min_split_gain"] == 0.5
    assert run["tuning"]["asked"]["no_better"] == 5
    expect(page.get_by_text("brought nothing better").first).to_be_visible()


def test_a_penalty_that_drops_columns(page, one):  # noqa: F811
    take(page, "Model", "Logistic")
    page.get_by_text("Settings of this model", exact=True).click()
    page.get_by_label("Drop columns, 0 to 1").fill("1")
    page.get_by_label("Freedom to fit the rows").fill("0.05")
    if folder := os.environ.get("ITHAX_PICTURES"):
        page.screenshot(path=f"{folder}/drop.png", full_page=True)
    page.get_by_role("button", name="Train", exact=True).click()
    expect(page.get_by_role("heading", name="Run 0001")).to_be_visible(timeout=PATIENCE * 1000)
    expect(page.get_by_text("The penalty dropped").first).to_be_attached()
