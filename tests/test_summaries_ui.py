"""How rows become one on the page "Combine tables": the list of summaries, its menu, those that somebody writes and new
columns from an equation, in a real browser."""

from __future__ import annotations

import re

import polars as pl
import pytest

import lowcodeml as lc

pytest.importorskip("playwright")
from playwright.sync_api import expect
from test_ui import page, step, summarize, workbench  # noqa: F401


@pytest.fixture
def clinic(tmp_path, workbench):  # noqa: F811
    """Forty patients, thirty with three visits and ten with one. One has two visits on the last day."""
    p = lc.create(tmp_path / "projects" / "clinic")
    who = [i for i in range(30) for _ in range(3)] + list(range(30, 40))
    day = [d for _ in range(30) for d in (1, 5, 9)] + [1] * 10
    day[1] = 9
    n = len(who)
    tables = {
        "patients": {
            "patient_id": [f"p{i:02}" for i in range(40)],
            "height": [1.5 + i / 100 for i in range(40)],
        },
        "visits": {
            "patient_id": [f"p{i:02}" for i in who],
            "visit_day": day,
            "heart_rate": [60.5 + (i * 7) % 40 for i in range(n)],
            "weight": [None if i == 4 else 60.5 + i % 9 for i in range(n)],
            "result": [["normal", "abnormal", "unclear"][i % 3] for i in range(n)],
            "age": [40 + w for w in who],
        },
    }
    for name, columns in tables.items():
        pl.DataFrame(columns).write_parquet(tmp_path / f"{name}.parquet")
        p.add(tmp_path / f"{name}.parquet")
    return p


@pytest.fixture
def shown(page, workbench, clinic):  # noqa: F811
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    page.goto(workbench)
    page.get_by_role("link", name="clinic").first.click()
    page.get_by_role("link", name="Combine tables").click()
    page.get_by_label("Start from").select_option("patients")
    page.get_by_role("checkbox", name=re.compile("^visits")).check()
    expect(lines(page)).to_have_count(5)
    # The list must not restyle the panel on the left: a step that is open shows its heading alone, in one line.
    heading = page.get_by_role("heading", name="What do you want?")
    expect(heading.locator("xpath=following-sibling::small")).to_be_hidden()
    assert heading.bounding_box()["height"] < 60
    yield page
    assert not [p for p in problems if "status of 4" not in p]


def lines(page):  # noqa: F811
    return page.get_by_role("table", name="How to summarize visits").locator("tbody tr")


def line(page, column):  # noqa: F811
    return lines(page).filter(has=page.get_by_role("rowheader", name=column, exact=True))


def menu(page, column):  # noqa: F811
    """The open menu of a column."""
    if not (found := page.get_by_role("dialog", name=f"Summaries of {column}", exact=True)).is_visible():
        page.get_by_role("button", name=f"Add a summary of {column}", exact=True).click()
    return found


def write(page, column, sql):  # noqa: F811
    found = menu(page, column)
    found.get_by_role("textbox", name="Your own summary in DuckDB SQL").fill(sql)
    return found


def test_one_line_per_column(shown, clinic):
    page = shown  # noqa: F811
    cost = page.get_by_role("status").filter(has_text="One row per patient")
    expect(cost).to_have_text("One row per patient. 4 new columns, and the number of rows.")
    expect(line(page, "result")).to_contain_text("left out")
    expect(line(page, "age")).to_contain_text("Age")
    summarize(page, "heart_rate", "last", "highest")
    expect(cost).to_contain_text("6 new columns")
    expect(line(page, "visit_day")).to_contain_text("gives the order")
    # Two visits of one patient on the last day: the page says so and names the patient.
    note = page.get_by_role("group", name="About visits")
    note.get_by_role("button", name=re.compile("^Details")).click()
    expect(note).to_contain_text("1 patient has two rows with the same visit_day at the end: p00.")

    box = menu(page, "heart_rate")
    expect(box.get_by_role("group", name="Over time, by visit_day")).to_be_visible()
    box.get_by_role("button", name="percentile…").click()
    box.get_by_label("Which percentile").press("Enter")
    expect(box.get_by_role("button", name="percentile 90")).to_have_attribute("aria-pressed", "true")
    box.get_by_label("Find a summary").fill("mean")
    expect(box.get_by_role("button", name="average", exact=True)).to_be_visible()
    page.keyboard.press("Escape")  # empties the field
    page.keyboard.press("Escape")
    expect(page.get_by_role("button", name="Add a summary of heart_rate")).to_be_focused()
    box = menu(page, "result")
    box.get_by_label("Find a summary").fill("median")
    expect(box).to_contain_text("result holds text, and this needs numbers.")
    box.get_by_label("Find a summary").fill("")
    box.get_by_role("button", name="ever…", exact=True).click()
    box.get_by_label("Which label").fill("abnormal")
    box.get_by_role("button", name="Add", exact=True).first.click()
    page.keyboard.press("Escape")
    page.get_by_role("button", name="Remove average of weight", exact=True).click()
    expect(line(page, "weight")).to_contain_text("left out")

    # A summary for several columns at once, and a column by a part of its name.
    for column in ("weight", "heart_rate"):
        page.get_by_role("checkbox", name=f"Tick {column}").check()
    page.get_by_role("button", name="Change 2 ticked columns…").click()
    page.get_by_role("dialog", name="Summaries of 2 columns").get_by_role("button", name="range").click()
    page.keyboard.press("Escape")
    for column in ("weight", "heart_rate"):
        expect(page.get_by_role("button", name=f"Remove range of {column}")).to_be_visible()
    page.get_by_label("Find a column of visits").fill("wei")
    expect(lines(page).filter(visible=True)).to_have_count(1)
    page.get_by_label("Find a column of visits").fill("")

    page.get_by_role("button", name="Save as a new table").click()
    page.wait_for_url(re.compile("patients_visits"))
    names = {"last_heart_rate", "percentile_90_heart_rate", "ever_abnormal_result", "range_weight"}
    assert names <= set(clinic.query("SELECT * FROM patients_visits").columns)


MISTAKES = [
    ("max(heart_rat)", "There is no column heart_rat. Did you mean heart_rate?"),
    ("max(heart_rate) -", "Something is missing after"),
    ("max(heart_rate) - min((heart_rate)", ""),
    ("heart_rate * 2", "This gives one value per row. Put avg( ) or max( ) around it."),
    ("max(random())", "random"),
    ("max(getenv('HOME'))", "getenv"),
    ("(SELECT max(height) FROM patients)", ""),
    ("sum(result)", "sum() does not work with text."),
]


def test_mistakes_are_named_while_typing(shown):
    page = shown  # noqa: F811
    box = menu(page, "heart_rate")
    for sql, says in MISTAKES:
        write(page, "heart_rate", sql)
        told = box.get_by_role("status").locator(".warn")
        expect(told).to_contain_text(says or re.compile("[a-z]"))
        print(sql, "->", told.inner_text())
        for name in ("Try on 5 patients", "Save for all projects…"):
            expect(box.get_by_role("button", name=name)).to_be_disabled()
        write(page, "heart_rate", "max(heart_rate)")
        expect(box).to_contain_text("Gives a number for each patient's rows.")
    write(page, "heart_rate", "max(heart_rat)")
    box.get_by_role("button", name="Use heart_rate").click()
    expect(box).to_contain_text("Gives a number for each patient's rows.")


def test_an_own_summary_from_the_first_try_to_the_table(shown, clinic):
    page = shown  # noqa: F811
    box = write(page, "heart_rate", "stddev(weight)")
    box.get_by_role("button", name="Try on 5 patients").click()
    rows = box.get_by_role("region", name="Results for a few groups").locator("tbody tr")
    expect(rows).to_have_count(5)
    expect(rows.first).to_contain_text("p30")  # one with a single row comes first
    expect(box).to_contain_text("10 of 40 patients get a blank, because they have one row.")
    box.get_by_role("button", name="Show them").click()
    expect(rows.nth(4)).to_contain_text("p34")
    box.get_by_role("button", name="Add", exact=True).click()
    expect(box.get_by_label("Name of the new column")).to_be_focused()
    box.get_by_label("Name of the new column").fill("swing")
    box.get_by_role("button", name="Add", exact=True).click()
    expect(line(page, "weight").get_by_role("button", name="Change your summary swing")).to_be_visible()
    note = page.get_by_role("group", name="About visits")
    expect(note).to_contain_text("10 patients get a blank in swing")

    page.get_by_role("button", name="Change your summary swing").click()
    box = menu(page, "weight")
    write(page, "weight", "avg(age)")
    expect(box).to_contain_text("Gives a number")
    box.get_by_role("button", name="Change", exact=True).click()
    page.get_by_role("button", name="Save as a new table").click()
    page.wait_for_url(re.compile("patients_visits"))
    assert clinic.query("SELECT swing FROM patients_visits WHERE patient_id = 'p35'").item() == 75
    [event] = [e for e in clinic.log() if e["event"] == "tables combined"]
    assert event["own"] == [{"name": "swing", "sql": "avg(age)", "by": "person"}]

    # The table changes, and two summaries do not work any more: each is named, and can be changed or left out.
    clinic.types("visits", age="text")
    page.reload()
    step(page, "Combined tables")
    page.get_by_role("link", name="Change the combination").click()
    expect(page.locator("main")).to_contain_text("age holds text, so it has no average.")
    expect(page.get_by_role("group", name="About visits")).to_contain_text("Not worked out")
    page.get_by_role("button", name="Leave out average of age").click()
    expect(page.locator("main")).to_contain_text("avg() does not work with text")
    page.get_by_role("button", name="Change it").click()
    box = page.get_by_role("dialog", name=re.compile("^Summaries of"))
    expect(box.get_by_role("textbox", name="Your own summary in DuckDB SQL")).to_have_value("avg(age)")
    box.get_by_role("textbox", name="Your own summary in DuckDB SQL").fill("max(weight)")
    expect(box).to_contain_text("Gives a number")
    box.get_by_role("button", name="Add", exact=True).click()
    expect(page.get_by_role("columnheader", name="swing")).to_be_visible()


def test_new_columns_of_the_result(shown, clinic):
    page = shown  # noqa: F811
    summarize(page, "weight", "last")
    expect(page.get_by_role("columnheader", name="last_weight")).to_be_visible()
    box = write(page, "heart_rate", "weight / 2")
    box.get_by_role("button", name="Make it a new column of the result…").click()
    dialog = page.get_by_role("dialog", name="New column from an equation")
    expect(dialog.get_by_role("textbox", name="Equation")).to_have_value("weight / 2")
    expect(dialog).to_contain_text("It is worked out for each row of the result.")
    dialog.get_by_label("Name of the new column").fill("bmi")
    dialog.get_by_role("textbox", name="Equation").fill("last_weight / height ** 2")
    expect(dialog).to_contain_text("Gives a number.")
    dialog.get_by_role("button", name="Add", exact=True).click()
    expect(page.get_by_role("columnheader", name="bmi")).to_be_visible()

    page.get_by_role("button", name="New column from an equation…").click()
    dialog.get_by_label("Name of the new column").fill("odd")
    dialog.get_by_role("textbox", name="Equation").fill("bmi / (height - 1.5)")
    expect(dialog).to_contain_text("Blank in 1 of the first 40 rows.")
    dialog.get_by_role("button", name="Add", exact=True).click()
    expect(page.get_by_text("odd is blank in 1 of these 40 rows")).to_be_visible()

    # Without the summary it reads, an equation says what is missing, and nothing is saved half.
    page.get_by_role("button", name="Remove last of weight").click()
    expect(page.locator(".notice").filter(has_text="bmi:")).to_contain_text("last_weight")
    page.get_by_role("button", name="Save as a new table").click()
    expect(page.locator(".notice, .toast").filter(has_text="bmi").first).to_be_visible()
    assert "patients_visits" not in clinic.store.manifest()["tables"]
    summarize(page, "weight", "last")
    expect(page.locator(".notice").filter(has_text="bmi:")).to_have_count(0)
    page.get_by_role("button", name="Save as a new table").click()
    page.wait_for_url(re.compile("patients_visits"))
    made = clinic.query("SELECT * FROM patients_visits ORDER BY patient_id")
    assert made["bmi"][2] == pytest.approx(made["last_weight"][2] / made["height"][2] ** 2)
    assert made["odd"][0] is None


def test_three_hundred_columns_stay_quick(page, workbench, tmp_path):  # noqa: F811
    p = lc.create(tmp_path / "projects" / "wide")
    pl.DataFrame({"id": range(50)}).write_parquet(tmp_path / "who.parquet")
    wide = {f"m_{i}": [float(j * i % 11) + 0.5 for j in range(100)] for i in range(300)}
    pl.DataFrame({"id": [i % 50 for i in range(100)], **wide}).write_parquet(tmp_path / "wide.parquet")
    for name in ("who", "wide"):
        p.add(tmp_path / f"{name}.parquet")
    page.goto(workbench)
    page.get_by_role("link", name="wide").first.click()
    page.get_by_role("link", name="Combine tables").click()
    page.get_by_label("Start from").select_option("who")
    page.get_by_role("checkbox", name=re.compile("^wide")).check()
    rows = page.locator(".summaries tbody tr")
    expect(rows).to_have_count(300)
    # What the page does by itself, without the wait for the server.
    took = page.evaluate(
        """() => {
        const start = performance.now(), find = document.querySelector(".find-summaries input");
        find.value = "m_29", find.dispatchEvent(new Event("input"));
        document.querySelector('[aria-label="Remove average of m_29"]').click();
        document.querySelector(".summaries").offsetHeight;
        return performance.now() - start;
    }"""
    )
    expect(rows.filter(visible=True)).to_have_count(11)
    assert took < 1500, took
