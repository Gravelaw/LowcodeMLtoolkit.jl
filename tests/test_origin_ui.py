"""Where a column comes from, and summaries of the time before each row, in a real browser."""

import re

import pytest

pytest.importorskip("playwright")
from playwright.sync_api import expect
from test_origin import made_up
from test_ui import page, take, workbench  # noqa: F401


def test_a_column_says_where_it_comes_from(page, workbench, tmp_path):  # noqa: F811
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    p = made_up(tmp_path / "projects")
    page.goto(workbench)
    page.get_by_role("link", name="demo").first.click()
    page.get_by_role("link", name=re.compile("^kept")).first.click()
    page.get_by_role("button", name="average_lab", exact=True).click()
    told = page.locator("p").filter(has_text="Where it comes from")
    expect(told).to_contain_text("average of lab in visits with the same patient, by visited, up to admitted")
    expect(told).to_contain_text("From visits.csv, after 'make blank in lab: 999'")
    page.get_by_text("Step by step").click()
    expect(page.get_by_role("listitem").filter(has_text="copied from both")).to_be_visible()
    page.get_by_role("button", name="average_lab", exact=True).click()
    page.get_by_role("button", name="copy_of_ill", exact=True).click()
    expect(page.locator(".notice")).to_contain_text(["made from the target (ill of people)"])

    page.get_by_role("link", name="Combine tables").click()
    page.get_by_label("Start from").select_option("people")
    page.get_by_role("checkbox", name=re.compile("^visits")).check()
    expect(page.locator(".lead")).to_contain_text("The result has 200 rows")
    # The table 'kept' was made of these two, so the page starts with its way of matching.
    expect(page.get_by_text("As in the last combination of these tables.")).to_be_visible()
    expect(page.get_by_role("checkbox", name="last of lab")).to_have_count(1)
    take(page, "Which rows count", "Summarize them")
    expect(page.get_by_role("checkbox", name="last of lab")).to_have_count(0)  # nothing says what came last
    take(page, "Which rows count", "A summary of the time before")
    expect(page.locator(".lead")).to_contain_text("known by then")
    page.get_by_role("checkbox", name="last of lab").check()
    expect(page.get_by_role("columnheader", name=re.compile("last_lab"))).to_be_visible()
    page.get_by_role("button", name="Save as a new table").click()
    page.wait_for_url(re.compile("people_visits"))
    assert "last_lab" in p.query("SELECT * FROM people_visits").columns
    assert not problems
