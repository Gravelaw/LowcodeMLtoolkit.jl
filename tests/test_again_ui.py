"""Next month's file in the place of the old one, on the page: what differs, what is made again, and what came out."""

import re
import shutil

import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import data, reshape

pytest.importorskip("playwright")
from playwright.sync_api import expect
from test_again import files, month, project  # noqa: F401
from test_results_ui import picture
from test_ui import page, workbench  # noqa: F401

WAIT = 30_000


@pytest.fixture
def opened(page, workbench, files):  # noqa: F811
    problems = []
    page.on("pageerror", lambda e: problems.append(str(e)))
    page.goto(workbench)
    page.set_default_timeout(20_000)

    def go(name, where):
        page.goto(workbench.split("#")[0] + f"#/{name}/{where}")
        return page.locator("#main")

    yield go
    assert not problems, problems


def moved(files, name):  # noqa: F811
    """The project where the workbench looks for its projects."""
    shutil.move(files / name, files / "projects" / name)
    return lc.Project(files / "projects" / name)


def no_wider(box):
    assert box.evaluate("n => n.scrollWidth - n.clientWidth") <= 0


def test_next_month_on_the_page(page, opened, files):  # noqa: F811
    project(files, "months")
    p = moved(files, "months")
    page.on("dialog", lambda d: d.accept())
    main = opened("months", "data?table=sales")
    main.get_by_role("button", name=re.compile("^File")).click()
    main.get_by_role("button", name="Do it again with a new file…").click()
    box = page.get_by_role("dialog")
    box.get_by_role("button", name="Look at the file").click()
    expect(box.get_by_role("alert")).to_contain_text("Choose a file first")
    box.locator("input[type=file]").set_input_files(files / "march.csv")
    expect(box.get_by_text("march.csv", exact=True)).to_be_visible()
    box.get_by_role("button", name="Look at the file").click()
    expect(box.get_by_role("heading", name="march.csv for sales")).to_be_visible(timeout=WAIT)
    expect(box).to_contain_text("4 tables")
    expect(box).to_contain_text("What is made again")
    picture(page, "again-differs")
    page.set_viewport_size({"width": 360, "height": 740})
    no_wider(box)
    picture(page, "again-differs-narrow")
    box.get_by_label("Title of the new report").fill("March")
    box.get_by_role("button", name="Do it again").click()
    expect(box.get_by_role("heading", name="Done again")).to_be_visible(timeout=WAIT)
    no_wider(box)
    picture(page, "again-done-narrow")
    page.set_viewport_size({"width": 1280, "height": 900})
    expect(box.get_by_role("heading", name="Results, with the numbers from before")).to_be_visible()
    picture(page, "again-done")
    box.get_by_role("button", name="Open the report").click()
    expect(page.locator("label.beside select option:checked")).to_have_text("March")
    [one] = p.renewals("sales")
    assert one["file"] == "march.csv" and one["report"]["title"] == "March"
    assert not list((p.store.path / ".tmp").glob("upload-*"))


def test_after_a_replaced_file_everything_is_updated(page, opened, files):  # noqa: F811
    project(files, "months")
    p = moved(files, "months")
    p.add(files / "march.csv", "sales")
    main = opened("months", "data?table=totals")
    expect(main).to_contain_text("out of date")
    main.get_by_role("button", name="Update everything…").click()
    box = page.get_by_role("dialog")
    expect(box).to_contain_text("What is made again", timeout=WAIT)
    box.get_by_label("Results of the report").select_option("same")
    expect(box.get_by_label("Title of the new report")).to_be_hidden()
    box.get_by_role("button", name="Update everything").click()
    expect(box.get_by_role("heading", name="Done again")).to_be_visible(timeout=WAIT)
    box.get_by_role("button", name="Close", exact=True).click()
    expect(main).not_to_contain_text("out of date")


def test_values_that_do_not_fit_are_asked_about(page, opened, files):  # noqa: F811
    project(files, "months")
    p = moved(files, "months")
    odd = pl.read_csv(files / "march.csv").with_columns(pl.col("amount").cast(pl.String))
    odd = odd.with_columns(
        pl.when(pl.int_range(pl.len()) == 3).then(pl.lit("lost")).otherwise("amount").alias("amount")
    )
    odd.write_csv(files / "odd.csv")
    main = opened("months", "data?table=sales")
    main.get_by_role("button", name=re.compile("^File")).click()
    main.get_by_role("button", name="Do it again with a new file…").click()
    box = page.get_by_role("dialog").first
    box.locator("input[type=file]").set_input_files(files / "odd.csv")
    box.get_by_role("button", name="Look at the file").click()
    asked = page.get_by_role("dialog", name="The new rows do not fit sales")
    expect(asked).to_be_visible(timeout=WAIT)
    asked.get_by_label("amount: 1 value").select_option("blank")
    asked.get_by_role("button", name="Go on").click()
    expect(box.get_by_role("heading", name="odd.csv for sales")).to_be_visible(timeout=WAIT)
    box.get_by_role("button", name="Do it again").click()
    expect(box.get_by_role("heading", name="Done again")).to_be_visible(timeout=WAIT)
    assert p.renewals()[0]["file"] == "odd.csv"


def test_a_new_visit_and_repeated_rows_are_asked_about(page, opened, files):  # noqa: F811
    p = lc.create(files / "visits", task="analysis")
    wide = pl.DataFrame({"person": range(50), "visit_1": [1] * 50, "visit_2": [2] * 50})
    wide.write_csv(files / "wide.csv")
    p.add(files / "wide.csv")
    reshape.save(p.store, "long", "wide", way="rows", families=["visit"])
    pl.DataFrame({"person": range(50), "budget": [100] * 50}).write_csv(files / "budget.csv")
    p.add(files / "budget.csv")
    p.combine("budget", "wide", save="joined", on="person")
    p = moved(files, "visits")
    wider = wide.with_columns(visit_3=pl.lit(3))
    pl.concat([wider, wider]).write_csv(files / "wider.csv")
    main = opened("visits", "data?table=wide")
    main.get_by_role("button", name=re.compile("^File")).click()
    main.get_by_role("button", name="Do it again with a new file…").click()
    box = page.get_by_role("dialog")
    box.locator("input[type=file]").set_input_files(files / "wider.csv")
    box.get_by_role("button", name="Look at the file").click()
    go = box.get_by_role("button", name="Do it again")
    expect(go).to_be_visible(timeout=WAIT)
    repeats = box.get_by_label("Repeat these rows")
    becomes = box.get_by_role("combobox", name="What the new column becomes")
    expect(repeats).to_be_hidden()
    expect(becomes).to_be_hidden()
    for _ in range(2):  # one question after the other, in the order of the tables
        go.click()
        alert = box.get_by_role("alert")
        expect(alert).to_contain_text("Nothing was changed", timeout=WAIT)
        expect(alert).not_to_contain_text("accept_repeats")
        expect(alert).not_to_contain_text("new_columns")
        if becomes.is_visible() and not becomes.input_value():
            expect(alert).to_contain_text("visit_3")
            becomes.select_option("fold")
        else:
            expect(alert).to_contain_text("none was repeated")
            repeats.check()
    page.set_viewport_size({"width": 360, "height": 780})
    no_wider(box)
    picture(page, "again-asks")
    go.click()
    expect(box.get_by_role("heading", name="Done again")).to_be_visible(timeout=WAIT)
    expect(box).to_contain_text("Rows of budget are repeated")
    no_wider(box)
    assert data.table_meta(p.store, "long")["rows"] == 300
    assert data.table_meta(p.store, "joined")["rows"] == 100
