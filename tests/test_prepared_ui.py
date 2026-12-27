"""The table the model gets, on the page of a run."""

import polars as pl
import pytest

pytest.importorskip("playwright")
from conftest import people
from playwright.sync_api import expect
from test_ui import page, workbench  # noqa: F401

import lowcodeml as lc


def test_the_prepared_rows_can_be_seen_and_saved(page, workbench, tmp_path):  # noqa: F811
    problems = []
    page.on("pageerror", lambda e: problems.append(str(e)))
    p = lc.create(tmp_path / "projects" / "demo", task="classification")
    people().write_csv(tmp_path / "people.csv")
    p.add(tmp_path / "people.csv")
    p.roles("people", left="target", id="id")
    p.split("people")
    run = p.train("logistic")
    page.goto(workbench)
    page.evaluate("location.hash = '#/demo/model'")
    page.get_by_text("How the columns were prepared", exact=True).click()
    page.get_by_role("combobox", name="Show", exact=True).last.select_option(label="The table the model gets")
    table = page.get_by_role("region", name="The table the model gets")
    expect(table.get_by_role("columnheader", name="city = Rome")).to_be_visible()
    expect(
        page.get_by_text("Folds that you make from this file give scores that are too good")
    ).to_be_visible()
    with page.expect_download() as got:
        page.get_by_role("button", name="Save as Parquet").click()
    got.value.save_as(tmp_path / "seen.parquet")
    assert pl.read_parquet(tmp_path / "seen.parquet").equals(p.prepared(run))
    page.get_by_text("What each column is", exact=True).click()
    expect(page.get_by_role("region", name="What each column is")).to_contain_text("filled")
    expect(page.get_by_text("false", exact=True)).to_have_count(0)
    assert not problems
