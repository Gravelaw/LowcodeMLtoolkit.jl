"""Choosing the type of a column, and how the file writes it, in a real browser."""

import re

import pytest

import lowcodeml as lc

pytest.importorskip("playwright")
from playwright.sync_api import expect
from test_ui import page, workbench  # noqa: F401


def test_a_type_is_chosen_apart_from_the_way_of_writing(page, workbench, tmp_path):  # noqa: F811
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    rows = "".join(f"{13 + i}/0{1 + i % 9}/2024,0{1 + i % 9}/0{2 + i % 7}/2024,{i}\n" for i in range(12))
    (tmp_path / "t.csv").write_text("sent,paid,n\n" + rows)
    p = lc.create(tmp_path / "projects" / "demo", task="analysis")
    p.add(tmp_path / "t.csv", "t")
    p.types("t", sent="text", paid="text")
    page.goto(workbench)
    page.get_by_role("link", name="demo").first.click()
    page.get_by_role("link", name=re.compile("^t")).first.click()
    kind = page.get_by_label("Type of sent", exact=True)
    expect(kind.locator("optgroup")).to_have_count(4)
    assert {"Whole number (Int64)", "Date and time (Datetime)"} <= {
        *kind.locator("option").all_text_contents()
    }
    kind.select_option("date")
    expect(page.get_by_text("written 31/12/2024")).to_be_visible()
    expect(kind).to_have_value("date")

    page.get_by_label("Type of paid", exact=True).select_option("date")
    page.get_by_role("button", name="Choose how paid is written").click()
    way = page.get_by_label("Written as")
    way.select_option("date_mdy")
    expect(page.get_by_text("written 12/31/2024")).to_be_visible()
    expect(page.get_by_role("button", name="Choose how paid is written")).to_have_count(0)
    expect(page.get_by_text("Kept as Date in Polars and as DATE in SQL.")).to_be_visible()
    page.get_by_role("button", name=re.compile("^Save")).click()
    expect(page.get_by_text("Saved in t.")).to_be_visible()
    types = p.store.manifest()["tables"]["t"]["types"]
    assert (types["sent"], types["paid"]) == ("date_dmy", "date_mdy")
    assert not problems
