"""Choosing how tables are stored, in a real browser."""

import re

import polars as pl
import pytest

pytest.importorskip("playwright")
from playwright.sync_api import expect
from test_ui import page, workbench  # noqa: F401

import lowcodeml as lc
from lowcodeml import project


def test_tables_can_be_moved_and_saved(page, workbench, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(project, "STORAGE", "parquet")
    (tmp_path / "sales.csv").write_text("id,total\n1,2.5\n2,3.5\n")
    p = lc.create(tmp_path / "projects" / "demo")
    p.add(tmp_path / "sales.csv")
    p.frame("sales")
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    page.goto(workbench)
    page.get_by_role("link", name="demo").first.click()
    page.get_by_role("button", name="Project demo").click()
    page.get_by_role("link", name="Project settings and log").click()
    page.get_by_text("Stored tables", exact=True).click()
    page.get_by_role("button", name="Change how tables are stored").click()
    expect(page.get_by_role("radio", name=re.compile("Parquet files"))).to_be_checked()
    warning = page.get_by_text("older versions of Ithax-ML can never open this project again")
    expect(warning).to_be_hidden()
    page.get_by_role("radio", name=re.compile("DuckDB files")).check()
    expect(warning).to_be_visible()
    expect(page.get_by_text(re.compile(r"The tables take .* now.* needs .* of free space"))).to_be_visible()
    expect(page.get_by_role("checkbox", name=re.compile("Also convert the 1 file"))).to_be_checked()
    page.get_by_role("dialog").get_by_role("button", name="Save", exact=True).click()
    expect(
        page.get_by_text(
            re.compile(r"Tables are stored as DuckDB files\. 1 file converted, .* before and .* now\.")
        )
    ).to_be_visible()
    assert p.storage()["other_form"] == 0 and p.storage()["form"] == "duckdb"
    page.get_by_text("Stored tables", exact=True).click()
    page.get_by_role("button", name="Save all tables as files").click()
    page.get_by_role("dialog").get_by_role("button", name="Save all tables").click()
    expect(page.get_by_text("Saved 1 table")).to_be_visible()
    assert (p.store.path / "exports" / "tables" / "sales.parquet").is_file()
    assert not problems


def test_imported_parquet_files_stay_and_the_page_says_so(page, workbench, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(project, "STORAGE", "duckdb")
    pl.DataFrame({"id": range(2000), "total": range(2000)}).write_parquet(tmp_path / "sales.parquet")
    p = lc.create(tmp_path / "projects" / "demo")
    p.add(tmp_path / "sales.parquet")
    p.frame("sales")
    page.goto(workbench)
    page.get_by_role("link", name="demo").first.click()
    page.get_by_role("button", name="Project demo").click()
    page.get_by_role("link", name="Project settings and log").click()
    page.get_by_text("Stored tables", exact=True).click()
    expect(
        page.get_by_text(re.compile(r"^1 file, .*\. Imported files stay as they were given\.$"))
    ).to_be_visible()
    page.get_by_role("button", name="Change how tables are stored").click()
    expect(page.get_by_text("Imported files stay as they were given.", exact=False).last).to_be_visible()
    page.get_by_role("radio", name=re.compile("Parquet files")).check()
    page.get_by_role("dialog").get_by_role("button", name="Save", exact=True).click()
    expect(page.get_by_text(re.compile("1 file converted"))).to_be_visible()
    page.get_by_role("link", name="Data", exact=True).first.click()
    page.get_by_role("button", name="Where is sales saved?").click()
    expect(page.get_by_text("with the copies that the app makes to read them faster")).to_be_visible()
