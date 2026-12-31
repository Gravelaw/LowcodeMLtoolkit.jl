"""Rows put in order within lists, chosen on the Model page and drawn for the run."""

import os

import pytest

pytest.importorskip("playwright")
from playwright.sync_api import expect
from test_order_in_lists import QUICK, races  # noqa: F401
from test_ui import page, take, workbench  # noqa: F401


def test_lists_are_chosen_and_the_run_shows_the_first_places(page, workbench, races):  # noqa: F811
    races("speed")
    page.goto(workbench)
    expect(page.get_by_role("link", name="speed").first).to_be_visible()
    page.evaluate("location.hash = '#/speed/model'")
    take(page, "Model", "scikit-learn - Ridge regression")
    metric = page.get_by_label("Choose by")
    scale = page.get_by_label("Learn the target as")
    expect(metric.locator("option[value=ndcg]")).to_be_disabled()
    expect(scale.locator("option[value=lists]")).to_be_disabled()
    page.get_by_text("Put rows in order within lists", exact=True).click()
    expect(page.get_by_label("First places that count")).to_be_hidden()
    page.get_by_label("Lists", exact=True).select_option("race")
    expect(metric).to_have_value("ndcg")
    page.get_by_label("First places that count").fill("2")
    page.get_by_text("Learn speed on another scale", exact=True).click()
    scale.select_option("lists")
    expect(page.get_by_label("The answers stand for")).to_be_hidden()
    if folder := os.environ.get("ITHAX_PICTURES"):
        page.locator("form", has=metric).screenshot(path=f"{folder}/lists_form.png")
    page.get_by_role("button", name="Train", exact=True).click()
    picture = page.get_by_role("figure", name="Is a right row near the top of its list?").first
    expect(picture).to_be_visible()
    expect(page.locator("main")).to_contain_text("of the lists a right row is among the first 2")
    if folder:
        page.screenshot(path=f"{folder}/lists_run.png", full_page=True)


def test_taking_the_lists_away_goes_back_to_the_usual_score(page, workbench, races):  # noqa: F811
    run = races("won").train("lightgbm", params=QUICK, within="race")
    page.goto(workbench)
    expect(page.get_by_role("link", name="won").first).to_be_visible()
    page.evaluate(f"location.hash = '#/won/model?run={run['id']}&reuse=1'")
    metric, lists = page.get_by_label("Choose by"), page.get_by_label("Lists", exact=True)
    expect(metric).to_have_value("ndcg")
    expect(lists).to_have_value("race")
    lists.select_option("")
    expect(metric).to_have_value("log_loss")
