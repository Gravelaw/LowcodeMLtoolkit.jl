"""Shares and links on Explore: from the question to the answer, the picture, the report and "Do again"."""

import numpy as np
import polars as pl
import pytest
from playwright.sync_api import expect
from test_ui import page, workbench  # noqa: F401  fixtures

import lowcodeml as lc


@pytest.fixture
def home(page, workbench, tmp_path):  # noqa: F811
    rng = np.random.default_rng(4)
    level = rng.normal(size=120)
    rows = [
        (f"P{i}", "north" if i % 2 else "south", week, bool(level[i] + week / 10 + rng.normal() > 0.5))
        for i in range(120)
        for week in (0, 6, 12)
    ]
    frame = pl.DataFrame(rows, schema=["patient", "site", "week", "well"], orient="row").with_columns(
        age=pl.Series(rng.normal(50, 9, 360).round(1)), weight=pl.Series(rng.normal(70, 9, 360).round(1))
    )
    frame.write_csv(tmp_path / "visits.csv")
    p = lc.create(tmp_path / "projects" / "study", task="analysis")
    p.add(tmp_path / "visits.csv", "visits")
    p.roles("visits", patient="group")
    page.goto(workbench)
    expect(page.get_by_role("link", name="study").first).to_be_visible()
    return p, f"{workbench.split('#')[0]}#/study"


def choose(page, name, value):  # noqa: F811
    page.get_by_role("combobox", name=name, exact=True).select_option(value)


def test_a_share_from_the_question_to_the_report(page, home):  # noqa: F811
    p, at = home
    page.goto(f"{at}/explore?table=visits&q=share")
    lead, go = page.locator(".says .lead").first, page.get_by_role("button", name="Answer", exact=True)
    expect(page.get_by_role("combobox", name="Column with the answers")).to_have_value("well")
    expect(page.get_by_role("combobox", name="Share of", exact=True)).to_have_value("true")
    expect(page.get_by_label("Expected share in %")).to_be_hidden()
    choose(page, "Compare with", "expected")
    go.click()
    expect(page.get_by_text("Give the expected share, such as 30 for 30%.").first).to_be_visible()
    page.get_by_label("Expected share in %").fill("50")
    go.click()
    expect(lead).to_contain_text("the expected 50%")

    choose(page, "Compare with", "moment")
    choose(page, "Time", "week")
    expect(page.get_by_role("combobox", name="Who answered")).to_have_value("patient")
    go.click()
    expect(lead).to_contain_text("in the same 120 people")
    expect(page.get_by_role("heading", name="Which moments differ")).to_be_visible()
    page.get_by_label("Only these times").fill("0, 12")
    go.click()
    expect(page.get_by_role("heading", name="Who changed from 0 to 12")).to_be_visible()
    page.get_by_role("button", name="Add to report").first.click()
    expect(page.get_by_text("Added to the report.")).to_be_visible()
    page.goto(f"{at}/report")
    expect(
        page.get_by_text("Share of yes by week").or_(page.get_by_text("in the same people")).first
    ).to_be_attached()

    page.goto(f"{at}/explore?table=visits&q=share&again=3")  # the settings come back from the log
    expect(page.get_by_label("Only these times")).to_have_value("0, 12")
    expect(lead).to_contain_text("With the same 120 people")
    expect(page.get_by_text("asked the same and gave the same numbers").first).to_be_visible()
    assert [t["repeat_of"] for t in p.test_log()] == [None, None, None, 3]


def test_other_people_go_to_the_test_of_two_labels(page, home):  # noqa: F811
    _, at = home
    page.goto(f"{at}/explore?table=visits&q=share")
    choose(page, "Compare with", "people")
    choose(page, "Who differ in", "site")
    expect(page.get_by_role("combobox", name="Share of", exact=True)).to_be_hidden()
    page.get_by_role("button", name="Answer", exact=True).click()
    expect(page.get_by_role("heading", name="well within each site")).to_be_visible()


def test_two_numbers_come_with_their_points(page, home):  # noqa: F811
    _, at = home
    page.goto(f"{at}/explore?table=visits&q=relate&a=age&b=weight")
    go = page.get_by_role("button", name="Test", exact=True)
    go.click()
    expect(page.get_by_role("figure", name="age and weight")).to_be_visible()
    page.get_by_role("checkbox", name="week").check()
    go.click()
    expect(page.locator(".says .lead").first).to_contain_text("with week held equal")
    choose(page, "Second", "site")
    expect(page.get_by_role("checkbox", name="week")).to_be_hidden()
    choose(page, "First", "well")
    page.locator("summary", has_text="Options").first.click()
    page.get_by_role("checkbox", name="Exact test (Fisher)").check()
    go.click()
    expect(page.locator(".says").get_by_text("Fisher's exact test").first).to_be_attached()


def test_codes_that_are_labels_are_no_amounts_here(page, home):  # noqa: F811
    p, at = home
    p.names("visits", week={"kind": "labels"})
    page.goto(f"{at}/explore?table=visits&q=relate&a=week&b=weight")
    expect(page.get_by_role("button", name="Test", exact=True)).to_be_visible()
    expect(page.get_by_role("checkbox", name="age", exact=True)).to_be_hidden()  # that is for two numbers
    page.get_by_role("button", name="Test", exact=True).click()
    expect(page.get_by_text("between the groups of 'week'").first).to_be_visible()
    choose(page, "First", "age")
    page.get_by_role("checkbox", name="week").check()
    page.get_by_role("button", name="Test", exact=True).click()
    expect(page.locator(".says .lead").first).to_contain_text("with week held equal")
