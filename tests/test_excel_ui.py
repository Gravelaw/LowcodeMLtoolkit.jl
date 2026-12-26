"""Excel files from the pages: a table, the numbers of a chart, a test between groups and the list of runs."""

import re

import fastexcel
import pytest

pytest.importorskip("playwright")
from conftest import people
from playwright.sync_api import expect
from test_ui import page, workbench  # noqa: F401

import lowcodeml as lc


def test_excel_files_from_the_pages(page, workbench, tmp_path):  # noqa: F811
    problems = []
    page.on("pageerror", lambda e: problems.append(str(e)))
    p = lc.create(tmp_path / "projects" / "demo", task="classification")
    people().write_csv(tmp_path / "people.csv")
    p.add(tmp_path / "people.csv")
    p.roles("people", left="target", id="id")
    p.split("people")
    p.train("logistic")

    def saved(button):
        with page.expect_download() as got:
            button.click()
        at = tmp_path / got.value.suggested_filename
        got.value.save_as(at)
        book = fastexcel.read_excel(at)
        assert at.suffix == ".xlsx" and book.sheet_names[-1] == "About"
        return book.load_sheet(0).to_polars()

    page.goto(workbench)
    page.evaluate("location.hash = '#/demo/data?table=people&view=clean'")
    page.get_by_role("button", name=re.compile("^Save as a new table or file")).click()
    page.get_by_role("radio", name=re.compile("file")).check()
    page.get_by_role("dialog").get_by_role("button", name=re.compile("^Save")).click()
    expect(page.get_by_text("Saved 400 rows as").first).to_be_visible()
    made = list((p.store.path / "exports").glob("*.xlsx"))
    assert (
        len(made) == 1 and fastexcel.read_excel(made[0]).load_sheet(0).to_polars().height == people().height
    )
    page.keyboard.press("Escape")

    page.evaluate("location.hash = '#/demo/model'")
    runs = saved(page.get_by_role("button", name="Excel", exact=True).first)
    assert runs.columns[:2] == ["Run", "Model"] and runs.height == 1
    page.get_by_text("Download", exact=True).first.click()
    assert saved(page.get_by_role("button", name="Numbers (Excel)").first).height > 0
    assert not problems
