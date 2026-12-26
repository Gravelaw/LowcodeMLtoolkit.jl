"""New names for columns on Clean, and a column that a model knows under another name on Deploy, in a real browser."""

import re

import pytest

pytest.importorskip("playwright")
from conftest import people
from playwright.sync_api import expect
from test_ui import page, workbench  # noqa: F401

import lowcodeml as lc


def test_a_column_is_renamed_on_clean_and_recognised_on_deploy(page, workbench, tmp_path):  # noqa: F811
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    p = lc.create(tmp_path / "projects" / "demo", task="classification")
    people().write_csv(tmp_path / "people.csv")
    people(60, seed=5).drop("left").rename({"income": "Income"}).write_csv(tmp_path / "june.csv")
    p.add(tmp_path / "people.csv")
    p.add(tmp_path / "june.csv")
    p.roles("people", left="target", id="id", branch="ignore", day="ignore")
    p.split("people")
    p.register(p.train(model="logistic"), "churn")

    def button(name):
        return page.get_by_role("button", name=name, exact=True)

    page.goto(workbench)
    page.get_by_role("link", name="demo").first.click()
    page.get_by_role("link", name=re.compile("^people")).first.click()
    page.get_by_role("button", name="Clean this table").or_(
        page.get_by_role("link", name="Clean this table")
    ).first.click()
    expect(
        page.get_by_role("heading", name="Clean people")
    ).to_be_visible()  # the page before has the same buttons
    button("income").click()
    button("Rename income").click()
    page.get_by_label("New name").fill("pay")
    button("Show what changes").click()
    expect(page.locator(".outcome")).to_contain_text("1 column gets a new name. No value changes.")
    expect(page.get_by_text("churn, version 1 keeps the name it learned")).to_be_visible()
    button("Save this fix").click()
    expect(button("pay")).to_be_visible()
    assert "pay" in p.frame("people").columns

    page.get_by_role("link", name=re.compile("^Deploy")).first.click()
    page.get_by_label("Rows", exact=True).select_option("june")
    asked = page.locator(".notice").filter(
        has_text="The model needs income. june has Income, with similar values."
    )
    expect(asked).to_be_visible()
    expect(button("Predict")).to_be_disabled()
    button("Yes, use it as income").click()
    button("Predict").click()
    expect(page.get_by_role("heading", name="60 predictions for june")).to_be_visible()
    page.reload()  # the answer is kept
    page.get_by_label("Rows", exact=True).select_option("june")
    expect(button("Predict")).to_be_enabled()
    expect(asked).to_have_count(0)
    page.get_by_role("button", name="Change what Income is used as").click()  # and can be taken back
    expect(asked).to_be_visible()
    expect(button("Predict")).to_be_disabled()
    assert not problems
