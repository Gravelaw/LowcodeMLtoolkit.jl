"""The question about the inputs a run relies on most, in a real browser."""

import re

import pytest

pytest.importorskip("playwright")
from conftest import people
from playwright.sync_api import expect
from test_ui import page, workbench  # noqa: F401

import lowcodeml as lc


def test_a_run_asks_about_what_it_relies_on(page, workbench, tmp_path):  # noqa: F811
    problems = []
    page.on("pageerror", lambda e: problems.append(str(e)))
    p = lc.create(tmp_path / "projects" / "demo", task="classification")
    people().write_csv(tmp_path / "people.csv")
    p.add(tmp_path / "people.csv")
    p.roles("people", left="target", id="id", branch="ignore", day="ignore")
    p.split("people")
    run = p.train("logistic")
    asked = run["relies"]
    assert len(asked) == 3

    page.goto(workbench)
    page.get_by_role("link", name="demo").first.click()
    page.get_by_role("link", name=re.compile("^Model")).first.click()
    question = page.locator(".found li").filter(has_text="This model relies most on")
    expect(question).to_contain_text("Do you know these before left?")
    question.get_by_role("button", name="Not all…").click()
    page.get_by_label(asked[0], exact=True).last.check()
    page.get_by_role("button", name="Save", exact=True).click()
    expect(page.get_by_text(f"{asked[0]} is left out from now on.").first).to_be_visible()
    expect(question).to_have_count(0)
    entry = p.store.table_entry("people")
    assert entry["known_before"]["columns"] == asked[1:] and entry["roles"][asked[0]] == "ignore"
    assert not problems
