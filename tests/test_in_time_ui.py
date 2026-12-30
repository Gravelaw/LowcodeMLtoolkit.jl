"""Matching by time on the page "Combine tables", in a real browser."""

import datetime as dt
import re

import polars as pl
import pytest

import lowcodeml as lc

pytest.importorskip("playwright")
from playwright.sync_api import expect
from test_ui import page, step, summarize, take, workbench  # noqa: F401


@pytest.fixture
def line(tmp_path, workbench):  # noqa: F811
    """A log every ten minutes for four products, and lab results that come now and then."""
    start = dt.datetime(2026, 3, 1, 6)
    at = lambda minutes: start + dt.timedelta(minutes=minutes)  # noqa: E731
    p = lc.create(tmp_path / "projects" / "line")
    tables = {
        "log": {
            "time": [at(10 * i) for i in range(400)],
            "sku": [f"S{i // 100}" for i in range(400)],
            "speed": [float(i % 7) for i in range(400)],
            "moisture": [None] * 400,
        },
        "lab": {
            "sku": ["S0", "S0", "S0", "S1", "S2", "S2"],
            "sampled_at": [at(m) for m in (100, 300, 500, 1200, 2100, 2500)],
            "result_at": [at(m) for m in (160, 380, 570, 1290, 2150, 2590)],
            "moisture": [11.2, 11.9, 12.4, 10.1, 9.8, 9.9],
            "grade": ["a", "b", "b", "a", "a", "c"],
        },
    }
    for name, columns in tables.items():
        frame = pl.DataFrame(columns, schema_overrides={"moisture": pl.Float64})
        frame.write_parquet(tmp_path / f"{name}.parquet")
        p.add(tmp_path / f"{name}.parquet")
    return p


def test_results_are_matched_in_time_by_choices_alone(page, workbench, line):  # noqa: F811
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    page.goto(workbench)
    page.get_by_role("link", name="line").first.click()
    page.get_by_role("link", name="Combine tables").click()
    page.get_by_label("Start from").select_option("log")
    page.get_by_role("checkbox", name=re.compile("^lab")).check()
    lead = page.locator(".lead")
    expect(lead).to_contain_text("get the last row of lab with the same sku that was known by then")
    expect(page.get_by_label("When, in lab")).to_have_value("result_at")
    expect(page.get_by_role("checkbox", name="moisture", exact=True)).to_be_checked()  # its blanks are filled
    page.get_by_label("At most this old").fill("5 hours")
    page.get_by_label("At most this old").press("Enter")
    expect(lead).to_contain_text("more than 5 hours old")
    page.get_by_label("At most this old").fill("soon")
    page.get_by_label("At most this old").press("Enter")
    expect(page.locator("#main").get_by_text("'soon' is no length of time")).to_be_visible()
    page.get_by_label("At most this old").fill("")
    page.get_by_label("At most this old").press("Enter")
    expect(lead).not_to_contain_text("hours old")

    title = "Which rows count"
    take(page, title, "The nearest in time")
    expect(page.locator("#main").get_by_text("from after their own time")).to_be_visible()
    take(page, title, "The period around the row")
    expect(page.get_by_label("Start, in lab")).to_have_value(re.compile("_at"))
    page.get_by_label("Start, in lab").select_option("sampled_at")
    page.get_by_label("End, in lab").select_option("result_at")
    expect(lead).to_contain_text("whose period they fall into")
    page.get_by_role("checkbox", name="They only share the time").check()
    expect(lead).to_contain_text("get the last row of lab that was known by then")
    page.get_by_role("checkbox", name="They only share the time").uncheck()
    expect(lead).to_contain_text("with the same sku")

    page.get_by_role("button", name="Save as a new table").click()
    page.wait_for_url(re.compile("log_lab"))
    step(page, "Combined tables")
    expect(page.get_by_role("link", name="Change the combination")).to_be_visible()
    expect(page.locator("main")).to_contain_text("that was known by then. These stay blank:")
    rows = line.query("SELECT moisture, grade FROM log_lab").rows()
    assert (rows[15], rows[16], rows[399]) == ((None, None), (11.2, "a"), (None, None))

    page.get_by_role("link", name="Combine tables").click()
    page.get_by_label("Start from").select_option("lab")
    page.get_by_role("checkbox", name=re.compile(r"^log \d")).check()
    expect(lead).to_contain_text("get a summary of the rows of log with the same sku in the")
    expect(lead).to_contain_text(
        re.compile("[0-9]+ of the 400 rows of log are not used, because they come after")
    )
    page.get_by_role("button", name=re.compile("^Details of log")).click()
    expect(page.get_by_text("Not at that time").first).to_be_visible()
    expect(page.get_by_label("How much time before")).to_have_value(re.compile("hours"))
    assert not [p for p in problems if "400" not in p]


def test_the_last_rows_of_a_log_are_put_side_by_side(page, workbench, line):  # noqa: F811
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    page.goto(workbench)
    page.get_by_role("link", name="line").first.click()
    page.get_by_role("link", name="Combine tables").click()
    page.get_by_label("Start from").select_option("lab")
    page.get_by_role("checkbox", name=re.compile("^log")).check()
    take(page, "Which rows count", "A summary of the time before")
    page.get_by_role("button", name="Remove average of speed").click()
    summarize(page, "speed", "the last ones side by side")
    many = page.get_by_label("How many side by side")
    expect(many).to_have_value("20")
    many.fill("5")
    many.press("Enter")
    expect(page.get_by_role("columnheader", name=re.compile("speed_back_5"))).to_be_visible()
    expect(page.get_by_role("columnheader", name=re.compile("speed_back_6"))).to_have_count(0)
    expect(page.get_by_role("columnheader", name=re.compile("hours_since_log_back_5"))).to_be_visible()
    page.get_by_role("checkbox", name="Add how long ago each one was").uncheck()
    expect(page.get_by_role("columnheader", name=re.compile("hours_since_log_back_5"))).to_have_count(0)
    page.get_by_label("Table name").fill("wide")
    page.get_by_role("button", name="Save as a new table").click()
    expect(page.get_by_text("Saved wide with 6 rows.")).to_be_visible()
    names = line.query("SELECT * FROM wide").columns
    assert {f"speed_back_{i}" for i in range(1, 6)} <= set(names)
    assert not problems
