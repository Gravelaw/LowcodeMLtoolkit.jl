"""A model with one curve per column, asked for and drawn on the page."""

import os
import re

import pytest

pytest.importorskip("playwright")
from playwright.sync_api import expect
from test_curves import QUICK, houses  # noqa: F401
from test_ui import page, take, workbench  # noqa: F401


@pytest.mark.parametrize("target", ["price", "band"])
def test_the_curves_are_on_the_page_of_the_run(page, workbench, houses, target):  # noqa: F811
    run = houses(target).train("lightgbm", params={**QUICK, "pairs": 1})
    page.goto(workbench)
    expect(page.get_by_role("link", name=target).first).to_be_visible()
    page.evaluate(f"location.hash = '#/{target}/model?run={run['id']}'")
    part = page.locator("[data-does=curves]")
    expect(part).to_contain_text("This is the whole model.")
    for name in ("size", "town", "garden and sun"):
        expect(part.get_by_role("figure", name=re.compile(f"What {name} add")).first).to_be_visible()
    if target == "band":
        page.get_by_label("Class to follow").first.select_option("low")
        expect(part).to_contain_text("This is the whole model.")
    if folder := os.environ.get("ITHAX_PICTURES"):
        part.screenshot(path=f"{folder}/curves_{target}.png")


def test_the_settings_follow_each_other(page, workbench, houses):  # noqa: F811
    houses("price")
    page.goto(workbench)
    expect(page.get_by_role("link", name="price").first).to_be_visible()
    page.evaluate("location.hash = '#/price/model'")
    take(page, "Model", "LightGBM - Gradient-boosted trees")
    page.get_by_text("Settings of this model", exact=True).click()
    curves, leaves = page.get_by_label("One curve per column"), page.get_by_label("Leaves per tree")
    pairs = page.get_by_label("Pairs that may act together")
    expect(pairs).to_be_hidden()
    curves.select_option("yes")
    expect(pairs).to_be_visible()
    expect(leaves).to_have_value("4")
    curves.select_option("no")
    expect(leaves).to_have_value("31")
