"""Rules that answers must meet, set and checked on the page of a run."""

import os

import pytest

pytest.importorskip("playwright")
from playwright.sync_api import expect
from test_start_from import one  # noqa: F401
from test_ui import page, workbench  # noqa: F401


def test_set_a_rule_see_it_and_take_it_away(page, workbench, one):  # noqa: F811
    run = one.train("lightgbm", params={"n_estimators": 15})
    page.goto(workbench)
    expect(page.get_by_role("link", name="one").first).to_be_visible()
    page.evaluate(f"location.hash = '#/one/model?run={run['id']}'")
    part = page.locator("[data-does=answer-rules]")
    for which, share in (("some", "1"), ("all", "100")):
        part.get_by_role("button", name="Add a rule…").click()
        box = page.get_by_role("dialog", name="Add a rule for the answers")
        box.get_by_label("Which rows").select_option(which)
        if which == "some":
            box.get_by_label("Column", exact=True).select_option("id")
            box.get_by_label("Test", exact=True).select_option(">")
            box.get_by_label("Value", exact=True).fill("0")
        box.get_by_label("How many of these rows, in percent").fill(share)
        box.get_by_role("button", name="Save the rule").click()
        expect(box).to_have_count(0)
    rules = part.get_by_role("grid", name="Rules that the answers must meet")
    expect(rules).to_contain_text("At least 1% of the rows where id > 0 get the answer")
    expect(rules.get_by_text("Broken")).to_be_visible()
    expect(part).to_contain_text("Rows that do not, for example: row ")
    if folder := os.environ.get("ITHAX_PICTURES"):
        part.screenshot(path=f"{folder}/rules.png")
    part.get_by_role("button", name="Remove rule 2").click()
    expect(rules.get_by_text("Broken")).to_have_count(0)
    expect(rules.get_by_text("Met", exact=True)).to_be_visible()
    assert len(one.store.table_entry(run["table"])["answer_rules"]) == 1
