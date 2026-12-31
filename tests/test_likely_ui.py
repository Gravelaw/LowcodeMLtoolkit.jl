"""Likely classes, chosen on the Model page, drawn for the run and written with new predictions."""

import os

import pytest

pytest.importorskip("playwright")
from playwright.sync_api import expect
from test_multiclass import medals
from test_ui import page, take, workbench  # noqa: F401

import lowcodeml as lc


def test_likely_classes_are_chosen_and_drawn(page, workbench, tmp_path):  # noqa: F811
    p = lc.create(tmp_path / "projects" / "medal", task="classification")
    medals(900).write_csv(tmp_path / "medals.csv")
    p.add(tmp_path / "medals.csv", "medals")
    p.roles("medals", medal="target", id="id", team="ignore")
    p.split("medals", folds=3)
    page.goto(workbench)
    expect(page.get_by_role("link", name="medal").first).to_be_visible()
    page.evaluate("location.hash = '#/medal/model'")
    take(page, "Model", "LightGBM - Gradient-boosted trees")
    page.get_by_text("More", exact=True).first.click()
    page.get_by_label("Likely classes").select_option("0.9")
    folder = os.environ.get("ITHAX_PICTURES")
    if folder:
        page.locator("form", has=page.get_by_label("Likely classes")).screenshot(
            path=f"{folder}/likely_form.png"
        )
    page.get_by_role("button", name="Train", exact=True).click()
    expect(page.get_by_role("figure", name="How many classes are likely?").first).to_be_visible()
    if folder:
        page.screenshot(path=f"{folder}/likely_run.png", full_page=True)
    expect(page.locator("main")).to_contain_text("The likely classes should hold the real one")
    page.get_by_role("link", name="Predict new rows").click()
    write = page.get_by_label("Write", exact=True)
    expect(write).to_have_value("range")
    expect(write).to_contain_text("The answer and the likely classes (9 in 10)")
