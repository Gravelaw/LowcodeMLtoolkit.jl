"""What a run is worth on the Model page: two runs side by side, weak spots, and what comes next, in a real browser."""

import os
import re

import pytest

import lowcodeml as lc

pytest.importorskip("playwright")
from playwright.sync_api import expect
from test_ui import page, workbench  # noqa: F401


def picture(page, name):  # noqa: F811
    if where := os.environ.get("LOWCODEML_PICTURES"):
        page.screenshot(path=f"{where}/{name}.png", full_page=True)


@pytest.fixture
def shop(tmp_path, workbench, csv):  # noqa: F811
    p = lc.create(tmp_path / "projects" / "shop", task="classification")
    p.add(csv)
    p.roles("people", left="target", id="id", branch="ignore", day="ignore")
    p.split("people")
    return p


@pytest.fixture
def opened(page, workbench, shop):  # noqa: F811
    """Opens a page of the project, and looks for errors at the end."""
    problems = []
    page.on("pageerror", lambda e: problems.append(str(e)))
    page.goto(workbench)

    def go(where):
        page.goto(workbench.split("#")[0] + f"#/shop/{where}")
        return page.locator("#main")

    yield go
    assert not problems, problems


def test_two_runs_side_by_side(page, opened, shop):  # noqa: F811
    shop.train("logistic")
    shop.train("logistic", prep={"columns": {"age": {"numeric_missing": "mean"}}})
    shop.train("lightgbm", params={"n_estimators": 20})
    main = opened("model?run=0002")
    main.get_by_role("button", name="Compare in detail").click()
    part = main.locator("[data-does=pair]")
    expect(part.get_by_text(re.compile("^Right in both"))).to_be_visible()
    second = part.get_by_role("combobox", name="Second")
    second.select_option("0001")
    settings = part.get_by_role("region", name="Settings of both runs")
    expect(settings.get_by_role("row")).to_have_count(2)
    expect(settings).to_contain_text("Fill missing numbers with: age")
    part.get_by_label("Differences only").uncheck()
    expect(settings).to_contain_text("Extreme numbers")
    part.get_by_label("Differences only").check()
    picture(page, "pair")
    part.get_by_role("combobox", name="Second").select_option("0003")
    expect(settings).to_contain_text("Other kind of model")
    part.get_by_role("button", name="Add to report").click()
    expect(page.get_by_text("Added to the report.")).to_be_visible()
    picture(page, "pair-kinds")
    opened("report")
    expect(main.get_by_text("Runs 0002 and 0003 side by side").first).to_be_visible()
    picture(page, "pair-report")
    opened("model?run=0002&beside=0003")
    part.get_by_role("button", name="Close the comparison").click()
    expect(part).to_have_count(0)
