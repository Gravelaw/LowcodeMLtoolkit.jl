"""Choosing the type of a column, and how the file writes it, in a real browser."""

import os
import re

import pytest
from conftest import people, until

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
    expect(kind.locator("optgroup")).to_have_count(5)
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


def test_an_exact_decimal_gets_the_places_that_its_values_need(page, workbench, tmp_path):  # noqa: F811
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    (tmp_path / "t.csv").write_text('paid,rate\n"€ 1.200,50",0.125\n"€ 3,10",1.5\n"€ 7",20\n')
    p = lc.create(tmp_path / "projects" / "demo", task="analysis")
    p.add(tmp_path / "t.csv", "t")
    assert p.types("t") == {"paid": "amount_comma_2", "rate": "number"}
    page.goto(workbench)
    page.get_by_role("link", name="demo").first.click()
    page.get_by_role("link", name=re.compile("^t")).first.click()
    expect(page.get_by_label("Type of paid", exact=True)).to_have_value("decimal_2")
    rate = page.get_by_label("Type of rate", exact=True)
    rate.select_option("decimal_2")
    page.get_by_role("button", name="rate", exact=True).click()
    expect(page.get_by_label("Places")).to_have_value("3")
    expect(page.get_by_text("Kept as Decimal(18, 3) in Polars and as DECIMAL(18,3) in SQL.")).to_be_visible()
    page.get_by_label("Places").select_option("4")
    page.screenshot(path=tmp_path / "places.png")
    page.get_by_role("button", name=re.compile("^Save")).click()
    expect(page.get_by_text("Saved in t.")).to_be_visible()
    assert p.types("t")["rate"] == "decimal_4"
    assert not problems


def test_a_file_with_offsets_asks_for_its_zone_on_the_page(page, workbench, tmp_path):  # noqa: F811
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    (tmp_path / "t.csv").write_text("sent,start\n2024-07-01T22:30:00Z,22:30\n2024-07-03T10:00:00Z,6:05\n")
    p = lc.create(tmp_path / "projects" / "demo", task="analysis")
    p.add(tmp_path / "t.csv", "t")
    page.goto(workbench)
    page.get_by_role("link", name="demo").first.click()
    page.get_by_role("link", name=re.compile("^t")).first.click()
    page.get_by_role("button", name="Choose the time zone of sent").click()
    page.get_by_label("Time zone", exact=True).select_option("Europe/Berlin")
    expect(page.get_by_text("in Polars and as TIMESTAMP WITH TIME ZONE in SQL.")).to_be_visible()
    page.get_by_label("Type of start", exact=True).select_option("time")
    page.screenshot(path=tmp_path / "zone.png")
    page.get_by_role("button", name=re.compile("^Save")).click()
    expect(page.get_by_text("Saved in t.")).to_be_visible()
    assert p.types("t") == {"sent": "datetime:Europe/Berlin", "start": "time"}
    page.reload()
    expect(page.get_by_role("button", name="Choose the time zone of sent")).to_have_count(0)
    expect(page.locator("td small", has_text="Europe/Berlin")).to_be_visible()
    page.get_by_role("link", name="Rows", exact=True).click()
    page.wait_for_timeout(800)
    page.screenshot(path=tmp_path / "rows.png")
    assert not problems


def test_a_file_is_added_with_its_types(page, workbench, tmp_path):  # noqa: F811
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    (tmp_path / "shops.csv").write_text("zip,start\n01234,8:00\n00001,9:30\n")
    (tmp_path / "shops.csv.types.json").write_text('{"format": 1, "types": {"zip": "text", "start": "time"}}')
    p = lc.create(tmp_path / "projects" / "demo", task="analysis")
    page.goto(workbench)
    page.get_by_role("link", name="demo").first.click()
    page.get_by_role("button", name=re.compile("^Add data")).first.click()
    files = page.get_by_label("Choose files", exact=True)
    files.set_input_files(tmp_path / "shops.csv.types.json")
    expect(page.get_by_text("Choose shops.csv too.")).to_be_visible()
    files.set_input_files([tmp_path / "shops.csv", tmp_path / "shops.csv.types.json"])
    expect(page.get_by_text("with its types")).to_be_visible()
    expect(page.get_by_text("Choose shops.csv too.")).to_have_count(0)
    page.get_by_role("button", name="Import", exact=True).click()
    until(
        lambda: p.store.manifest()["tables"].get("shops", {}).get("types") == {"zip": "text", "start": "time"}
    )
    assert not problems


def test_refusing_new_labels_is_chosen_on_the_model_page(page, workbench, tmp_path):  # noqa: F811
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    people(120).write_csv(tmp_path / "t.csv")
    p = lc.create(tmp_path / "projects" / "demo", task="classification")
    p.add(tmp_path / "t.csv", "t")
    p.roles("t", left="target", id="id")
    p.split("t", test_size=0)
    page.goto(workbench)
    page.get_by_role("link", name="demo").first.click()
    page.get_by_role("link", name="Model", exact=True).first.click()
    page.get_by_text("Preparation", exact=True).first.click()
    choice = page.get_by_label("A label that training never had", exact=True).first
    expect(choice).to_have_value("average")
    choice.select_option("refuse")
    choice.scroll_into_view_if_needed()
    page.get_by_role("button", name=re.compile("^Train")).first.click()
    runs = p.store.path / "runs"
    until(lambda: [*runs.glob("*/run.json")])
    [run] = p.runs() if isinstance(p.runs(), list) else p.runs().to_dicts()
    assert "refuse" in (runs / str(run["id"]).zfill(4) / "run.json").read_text()
    assert not problems


def test_a_condition_on_a_time_of_day(page, workbench, tmp_path):  # noqa: F811
    (tmp_path / "calls.csv").write_text("n,clock\n1,08:15\n2,16:30\n3,17:45\n")
    p = lc.create(tmp_path / "projects" / "calls")
    p.add(tmp_path / "calls.csv")
    p.types("calls", clock="time")
    page.goto(workbench)
    page.goto(f"{workbench.split('#')[0]}#/calls/data?view=sql&table=calls")
    page.get_by_role("button", name="+ Add a condition").click()
    page.get_by_label("Column to look at", exact=True).select_option(label="clock")
    page.get_by_label("Condition", exact=True).select_option(label="is at or after")
    page.get_by_label("Value", exact=True).fill("16:30")
    expect(page.get_by_label("Query", exact=True)).to_have_value(re.compile("WHERE clock >= TIME '16:30:00'"))
    expect(page.get_by_role("heading", name="2 rows", exact=True)).to_be_visible()
    if folder := os.environ.get("LOWCODEML_SHOTS"):
        page.screenshot(path=f"{folder}/time-condition.png")


def test_the_zone_is_asked_for_where_times_with_and_without_one_meet(page, workbench, tmp_path):  # noqa: F811
    problems = []
    page.on("pageerror", lambda e: problems.append(str(e)))
    (tmp_path / "a.csv").write_text("id,seen,x\n1,2024-07-01T08:00:00Z,1\n2,2024-07-01T10:00:00Z,2\n")
    (tmp_path / "b.csv").write_text("id,seen,z\n1,2024-07-01 10:00:00,1\n2,2024-07-01 12:00:00,2\n")
    p = lc.create(tmp_path / "projects" / "demo", task="analysis")
    for name in "ab":
        p.add(tmp_path / f"{name}.csv", name)
    p.types("a", seen="datetime:Europe/Berlin")
    page.goto(workbench)
    page.get_by_role("link", name="demo").first.click()
    page.get_by_role("link", name="Combine tables").click()
    page.get_by_role("radio", name=re.compile("^Add rows|under each other", re.I)).check()
    for name in "ab":
        page.get_by_role("checkbox", name=re.compile(f"^{name}")).check()
    asks = page.get_by_role("dialog", name="In which zone are the times of seen?")
    expect(asks).to_be_visible()
    expect(asks.get_by_label("The clock of seen was in")).to_have_value("Europe/Berlin")
    page.screenshot(path=str(tmp_path / "zone.png"))
    asks.get_by_role("button", name="Use this zone").click()
    expect(page.locator(".lead")).to_contain_text("4 rows")
    assert p.types("b")["seen"] == "datetime:Europe/Berlin"
    assert not problems
