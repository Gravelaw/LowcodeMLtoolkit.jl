"""Columns from earlier rows, a change against a base column, a distance, and a number within its group, in a browser."""

import datetime as dt
import random
import re

import polars as pl
import pytest

import lowcodeml as lc

pytest.importorskip("playwright")
from playwright.sync_api import expect
from test_ui import page, step, workbench  # noqa: F401


@pytest.fixture
def clinic(tmp_path, workbench):  # noqa: F811
    """Visits of patients in four hospitals, and a table with one column per visit."""
    draw, rows = random.Random(3), []
    for who in range(60):
        when = dt.date(2025, 1, 1) + dt.timedelta(days=draw.randrange(60))
        for _ in range(6 if who == 0 else draw.randrange(1, 7)):
            when += dt.timedelta(days=draw.randrange(1, 40))
            hb = None if draw.random() < 0.05 else round(12 + who % 4 + draw.gauss(0, 1), 1)
            rows.append(
                {
                    "patient": f"P{who:03}",
                    "hospital": f"H{who % 4}",
                    "seen": when,
                    "hb": hb,
                    "late": draw.random() < 0.3,
                    "ward": draw.choice(["north", "south"]),
                    "ill": draw.random() < 0.4,
                }
            )
    p = lc.create(tmp_path / "projects" / "clinic", task="classification")
    pl.DataFrame(rows).write_parquet(tmp_path / "visits.parquet")
    p.add(tmp_path / "visits.parquet")
    p.roles("visits", ill="target", patient="group")
    wide = {f"hb_v{i}": [round(12 + i / 10 + draw.gauss(0, 1), 1) for _ in range(80)] for i in range(1, 13)}
    wide["hb_v1"][:2] = [0.0, None]
    places = {"lat": [48.0 + i / 100 for i in range(80)], "lon": [2.0] * 80}
    places |= {"shop_lon": [100.0 + i / 100 for i in range(80)], "shop_lat": [51.0] * 80}
    pl.DataFrame({"patient": [f"P{i}" for i in range(80)], **wide, **places}).write_parquet(
        tmp_path / "wide.parquet"
    )
    p.add(tmp_path / "wide.parquet")
    return p


def box(page, label):  # noqa: F811
    """The field with exactly this label. A list would otherwise go by the names in it too."""
    return page.locator(f'label.field:has(> span:text-is("{label}")) > :nth-child(2)')


@pytest.fixture
def opened(page, workbench, clinic):  # noqa: F811
    """The page with the project open, and at the end no message in its console that nobody expected."""
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    page.goto(workbench)
    page.get_by_role("link", name="clinic").first.click()
    page.get_by_role("link", name="Data", exact=True).click()
    yield page
    assert not [p for p in problems if "status of 4" not in p]


def test_columns_from_the_earlier_rows(opened, clinic):
    page, lead = opened, opened.locator(".lead")  # noqa: F811
    page.get_by_role("link", name="Combine tables").click()
    page.get_by_role("radio", name="Add columns from earlier rows").check()
    box(page, "Table").select_option("visits")
    expect(page.get_by_label("Rows with the same")).to_have_value("patient")  # the use Group says so
    expect(page.get_by_label("Which row came first")).to_have_value("seen")
    expect(lead).to_contain_text("For each row of visits: the last")
    expect(lead).to_contain_text("the days since the last one, of the same patient.")
    expect(page.get_by_text(re.compile("The others stay blank: 60 come first"))).to_be_visible()

    page.get_by_role("checkbox", name="The average of the last rows").check()
    expect(lead).to_contain_text("of the 3 rows before")
    page.get_by_label("Over how many rows").fill("2")
    page.get_by_label("Over how many rows").press("Enter")
    expect(lead).to_contain_text("of the 2 rows before")
    page.get_by_label("How many values back").fill("2")
    page.get_by_label("How many values back").press("Enter")
    expect(lead).to_contain_text("the last 2 values of")
    page.get_by_text("More figures").click()
    page.get_by_role("checkbox", name="The slope").check()
    page.get_by_role("checkbox", name="The share of yes, or of one label").check()
    page.get_by_role("checkbox", name="ward", exact=True).check()
    page.get_by_label("Share of which label of ward").fill("north")
    page.get_by_label("Share of which label of ward").press("Enter")
    expect(page.locator("main")).to_contain_text("share_north_ward")
    expect(page.get_by_role("figure", name="hb of one patient, row by row")).to_be_visible()

    page.get_by_role("button", name="Save as a new table").click()
    page.wait_for_url(re.compile("visits_earlier"))
    made = clinic.query("SELECT * FROM visits_earlier ORDER BY patient, seen")
    assert {"hb_back_1", "hb_back_2", "average_of_last_2_hb", "slope_hb", "share_north_ward"} <= {
        *made.columns
    }
    assert made["days_since_last"].null_count() == 60
    before = made.select(pl.col("hb").shift(1).over("patient"))["hb"]
    assert made["hb_back_1"].to_list() == before.to_list()

    step(page, "Combined tables")
    page.get_by_role("link", name="Change the combination").click()
    expect(page.get_by_label("Over how many rows")).to_have_value("2")
    expect(page.get_by_role("button", name="Replace visits_earlier")).to_be_enabled()


def test_earlier_answers_need_the_time_after_which_they_are_known(opened):
    page, lead = opened, opened.locator(".lead")  # noqa: F811
    page.get_by_role("link", name="Combine tables").click()
    page.get_by_role("radio", name="Add columns from earlier rows").check()
    box(page, "Table").select_option("visits")
    expect(lead).to_contain_text("For each row of visits")
    page.get_by_role("checkbox", name="ill", exact=True).check()
    expect(page.get_by_role("heading", name="When is ill known?")).to_be_visible()
    box(page, "Known this much later").fill("30 days")
    page.get_by_role("button", name="Use this time").click()
    expect(page.get_by_label("Values are known this much later")).to_have_value("30 days")
    expect(page.locator("main")).to_contain_text(
        "A model may only learn from them when the last rows by seen"
    )


def clean_wide(page):  # noqa: F811
    page.get_by_role("link", name=re.compile("^wide")).first.click()
    expect(page.get_by_role("heading", level=1)).to_have_text(
        "wide"
    )  # until then, Clean is that of the other table
    page.get_by_role("link", name="Clean", exact=False).first.click()
    expect(page.get_by_role("heading", level=1)).to_have_text("Clean wide")


def test_many_columns_against_the_first_one(opened, clinic):
    page = opened  # noqa: F811
    clean_wide(page)
    expect(
        page.get_by_role("button", name=re.compile(r"^Found \("))
    ).to_be_visible()  # every column is measured
    page.get_by_role("button", name="Change against a base column…").click()
    dialog = page.get_by_role("dialog")
    page.get_by_role("button", name="Choose columns…").click()
    dialog.get_by_role("checkbox", name=re.compile("hb_v")).first.check()
    dialog.get_by_role("button", name="Use these columns").click()
    expect(page.get_by_label("Base column")).to_have_value("hb_v1")
    page.get_by_role("radio", name="Percent of the base").check()
    expect(page.locator("main")).to_contain_text("11 new columns, each minus hb_v1")
    page.get_by_role("button", name="Show what changes").click()
    expect(page.locator("main")).to_contain_text("hb_v1 is 0 in 1 row.")
    expect(page.locator("main")).to_contain_text("hb_v1 is blank in 1 row")
    page.get_by_role("button", name="Save 11 new columns").click()
    expect(page.get_by_text("Saved. 11 new columns in wide.").first).to_be_visible()
    made = clinic.query("SELECT hb_v1, hb_v3, hb_v3_change_percent FROM wide")
    wanted = [None if not a else 100 * (b - a) / a for a, b, _ in made.rows()]
    assert made["hb_v3_change_percent"].to_list() == pytest.approx(wanted)
    page.get_by_role("button", name="Undo the last 11 fixes").click()
    expect(page.get_by_text("Undone. wide has no fixes left.").first).to_be_visible()
    assert clinic.store.table_entry("wide")["steps"] == []


def test_a_distance_asks_whether_two_numbers_are_swapped(opened):
    page = opened  # noqa: F811
    clean_wide(page)
    page.get_by_role("button", name="Write a formula…").click()
    formula = page.get_by_role("textbox", name="Formula")
    formula.fill("distance_km(lat, lon, shop_lon, shop_lat)")
    expect(page.locator("main")).to_contain_text("Are the two swapped?")
    page.get_by_role("button", name="Swap them").click()
    expect(formula).to_have_value("distance_km(lat, lon, shop_lat, shop_lon)")
    expect(page.locator("main")).to_contain_text("No blanks in the first 80 rows.")


def test_a_number_is_compared_within_its_group(opened, clinic):
    page = opened  # noqa: F811
    clinic.split("visits", folds=3)
    page.reload()
    page.get_by_role("link", name="Model", exact=True).click()
    page.get_by_text("Preparation", exact=True).click()
    page.get_by_text("Compare a number within its group").click()
    page.get_by_role("button", name="Compare", exact=True).click()
    expect(page.get_by_text("Choose a number and a column.")).to_be_visible()
    box(page, "Number").select_option("hb")
    box(page, "Within the same").select_option("hospital")
    page.get_by_role("button", name="Compare", exact=True).click()
    expect(page.get_by_text("hb compared with others of the same hospital", exact=True)).to_be_visible()
    page.get_by_role("button", name="Show what this does").click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_label("Show", exact=False).first.select_option(label="hb compared within hospital")
    expect(dialog).to_contain_text("Taken off the value of each row.")


def test_new_rows_find_the_earlier_ones_on_deploy(opened, clinic, tmp_path):
    page = opened  # noqa: F811
    clinic.combine("visits", "visits", save="earlier", measures={"hb": ["last", "average_of"]})
    clinic.split("earlier", folds=3)
    clinic.train("logistic")
    new = pl.read_parquet(tmp_path / "visits.parquet").group_by("patient").last().drop("ill")
    new = new.sort("patient").with_columns(pl.col("seen") + dt.timedelta(days=20))
    new.write_parquet(tmp_path / "june.parquet")
    clinic.add(tmp_path / "june.parquet")
    page.reload()
    page.get_by_role("link", name="Deploy", exact=True).click()
    box(page, "Rows").select_option(label="I have the original tables")
    expect(box(page, "New rows of visits")).to_have_value("june")
    expect(box(page, "Earlier rows of visits")).to_have_value("visits")
    page.get_by_role("button", name="Predict", exact=True).click()
    expect(page.get_by_role("heading", name=re.compile("^60 predictions for june"))).to_be_visible()
    expect(page.locator("main")).not_to_contain_text("history is missing")
