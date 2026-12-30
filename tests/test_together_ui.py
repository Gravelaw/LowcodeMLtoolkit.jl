"""Trials put together and the fastest good one, asked for on the Model page and used again from there."""

import os

import pytest

pytest.importorskip("playwright")
from playwright.sync_api import expect
from test_multiclass import medals
from test_together_and_fast import FEW, QUICK
from test_ui import page, take, workbench  # noqa: F401

import lowcodeml as lc


@pytest.fixture
def medal(tmp_path):
    p = lc.create(tmp_path / "projects" / "medal", task="classification")
    medals(600).write_csv(tmp_path / "medals.csv")
    p.add(tmp_path / "medals.csv", "medals")
    p.roles("medals", medal="target", id="id", team="ignore")
    p.split("medals", folds=3)
    return p


def test_the_wishes_are_asked_for_with_a_search(page, workbench, medal):  # noqa: F811
    page.goto(workbench)
    expect(page.get_by_role("link", name="medal").first).to_be_visible()
    page.evaluate("location.hash = '#/medal/model'")
    take(page, "Model", "scikit-learn - Logistic regression")
    page.get_by_label("Settings", exact=True).select_option(label="Search for good values")
    page.get_by_text("More limits", exact=True).click()
    page.get_by_label("Trials, at most").fill("5")
    page.get_by_label("Take", exact=True).select_option("fast")
    page.get_by_label("Also try the best trials together").select_option("3")
    page.get_by_role("button", name="Search", exact=False).last.click()
    picture = page.get_by_role("figure", name="Score and speed").first
    expect(picture).to_be_visible()
    if folder := os.environ.get("ITHAX_PICTURES"):
        page.screenshot(path=f"{folder}/fast_run.png", full_page=True)


def test_a_mix_of_one_kind_keeps_its_settings_in_the_form(page, workbench, medal):  # noqa: F811
    mix = medal.tune("xgboost", trials=4, params=QUICK, space=FEW, together=2)["trials"][-1]
    run = medal.train("stack", params=mix["params"])
    page.goto(workbench)
    expect(page.get_by_role("link", name="medal").first).to_be_visible()
    page.evaluate(f"location.hash = '#/medal/model?run={run['id']}&reuse=1'")
    second = page.get_by_role("checkbox", name="XGBoost - Gradient-boosted trees, 2")
    expect(second).to_be_checked()
    expect(page.get_by_text("Settings: XGBoost - Gradient-boosted trees, 2")).to_be_visible()
    if folder := os.environ.get("ITHAX_PICTURES"):
        page.screenshot(path=f"{folder}/mix_form.png", full_page=True)
