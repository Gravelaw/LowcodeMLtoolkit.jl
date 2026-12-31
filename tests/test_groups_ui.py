"""One table summarized on the page "Combine tables", in a real browser: what one row stands for, and what comes out."""

from __future__ import annotations

import datetime as dt

import polars as pl
import pytest

import lowcodeml as lc

pytest.importorskip("playwright")
from playwright.sync_api import expect
from test_ui import page, step, workbench  # noqa: F401


@pytest.fixture
def machines(tmp_path, workbench):  # noqa: F811
    p = lc.create(tmp_path / "projects" / "machines")
    start = dt.datetime(2025, 3, 1, 8)
    n = 240
    pl.DataFrame(
        {
            "machine": ["abc"[i % 3] for i in range(n)],
            "time": [start + dt.timedelta(minutes=i if i < 120 else i + 60) for i in range(n)],
            "temperature": [None if i == 0 else 10.5 + i % 60 for i in range(n)],
            "speed": [50.5 + i % 7 for i in range(n)],
        }
    ).write_parquet(tmp_path / "log.parquet")
    p.add(tmp_path / "log.parquet")
    return p


@pytest.fixture
def shown(page, workbench, machines):  # noqa: F811
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    page.goto(workbench)
    page.get_by_role("link", name="machines").first.click()
    page.get_by_role("link", name="Combine tables").click()
    page.get_by_role("link", name="Summarize one table").click()  # there is no second table
    yield page
    assert not [p for p in problems if "status of 4" not in p]


def group(page, column, first=False):  # noqa: F811
    page.get_by_label(
        "Group by this column" if first else "Group by another column", exact=True
    ).select_option(column)


def says(page, text):  # noqa: F811
    expect(page.locator(".lead").first).to_have_text(text)


def test_from_a_table_to_a_saved_summary_and_back(shown, machines):
    page = shown  # noqa: F811
    group(page, "machine", first=True)
    says(page, "240 rows of log become 3, one for each machine.")
    group(page, "time")
    page.get_by_label("Unit of the steps of time").select_option("hour")
    says(page, "240 rows of log become 12, one for each machine and hour.")
    expect(
        page.get_by_text("1 of 5 steps of time have no rows, so they are not in the result.")
    ).to_be_visible()
    page.get_by_label("Keep empty steps").check()
    says(page, "240 rows of log become 15, one for each machine and hour.")
    group(page, "temperature")
    page.get_by_label("Kind of groups of temperature").select_option("limits")
    limits = page.get_by_label("Limits of temperature")
    limits.fill("30, 50")
    limits.press("Tab")
    expect(page.get_by_text("A value of exactly 30 belongs to 30 to under 50.")).to_be_visible()
    expect(
        page.get_by_role("heading", name="One row for each machine, hour and range of temperature")
    ).to_be_visible()
    page.get_by_label("Leave out rows without temperature").check()
    expect(page.get_by_text("1 row of log has no temperature. It is left out.")).to_be_visible()
    # The list of summaries is the one that added tables have, with the same menu.
    page.get_by_role("button", name="Add a summary of speed", exact=True).click()
    page.locator(".summary-menu").get_by_role("button", name="last", exact=True).click()
    page.keyboard.press("Escape")
    result = page.get_by_role("region", name="Preview of the result")
    expect(result.get_by_role("columnheader", name="last_speed")).to_be_visible()
    page.get_by_label("Table name").fill("by_hour")
    page.get_by_role("button", name="Save as a new table").click()
    expect(page.get_by_role("heading", name="by_hour").first).to_be_visible()
    recipe = machines.store.table_entry("by_hour")
    assert recipe["codes"]["temperature"]["order"] == ["under 30", "30 to under 50", "50 or more"]
    assert machines.frame("by_hour").width >= 6

    step(page, "Summarized table")
    page.get_by_role("link", name="Change the summary").click()
    expect(page.get_by_label("Limits of temperature")).to_have_value("30, 50")
    page.get_by_role("button", name="Do not group by temperature").click()
    says(page, "240 rows of log become 15, one for each machine and hour.")
    page.get_by_role("button", name="Replace by_hour").click()
    expect(page.get_by_role("heading", name="by_hour").first).to_be_visible()
    assert machines.frame("by_hour").height == 15


def test_values_are_put_together_with_the_keyboard(shown):
    page = shown  # noqa: F811
    group(page, "machine", first=True)
    says(page, "240 rows of log become 3, one for each machine.")
    page.get_by_role("button", name="Put values together of machine").press("Enter")
    dialog = page.get_by_role("dialog", name="Values of machine that belong together")
    for name in "ab":
        dialog.get_by_role("checkbox", name=name).press("Space")
    dialog.get_by_label("Name of the group").fill("old ones")
    dialog.get_by_label("Name of the group").press("Enter")
    expect(dialog.get_by_text("old ones: a and b")).to_be_visible()
    dialog.get_by_role("button", name="Use these groups").press("Enter")
    says(page, "240 rows of log become 2, one for each machine.")


def test_a_wrong_choice_says_what_to_do(shown):
    page = shown  # noqa: F811
    group(page, "temperature", first=True)
    page.get_by_label("Kind of groups of temperature").select_option("width")
    width = page.get_by_label("Width of the ranges of temperature")
    expect(width).to_have_value("10")
    width.fill("0.01")
    width.press("Tab")
    expect(page.locator("#main").get_by_text("At most 200 are possible.")).to_be_visible()
    width.fill("20")
    width.press("Tab")
    says(page, "240 rows of log become 5, one for each range of temperature.")
