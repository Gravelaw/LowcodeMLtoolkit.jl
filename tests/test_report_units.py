"""Headings of report tables say what the numbers are in, where that is known."""
# ruff: noqa: F811  (page is a fixture)

import polars as pl
import pytest
from playwright.sync_api import expect
from test_ui import page, workbench  # noqa: F401

import lowcodeml as lc
from lowcodeml import report, report_page, units

KILOS = {"op": "derive", "name": "mass", "formula": 'in_unit(weight, "kg")'}


@pytest.fixture
def p(tmp_path):
    rows = {
        "city": ["Rome", "Oslo", "Lima"] * 40,
        "arm": ["new", "old"] * 60,
        "pay": [f"€{1000 + i * 7}" for i in range(120)],
        "share": [f"{i % 50 + 1}%" for i in range(120)],
        "price": [f"{'$€'[i % 2]}{10 + i}" for i in range(120)],
        "weight": [f"{50 + i % 30} kg" for i in range(120)],
        "age": [20 + i % 40 for i in range(120)],
    }
    pl.DataFrame(rows).write_csv(tmp_path / "t.csv")
    p = lc.create(tmp_path / "projects" / "team")
    p.add(tmp_path / "t.csv", "t")
    return p


def test_a_unit_goes_along_until_nobody_can_tell(p):
    assert units.of(p.store, "t") == {"pay": "€", "share": "%"}, "two currencies in one column are none"
    steps = [
        KILOS,
        {"op": "rename", "names": {"pay": "income"}},
        {"op": "derive", "name": "same", "formula": "income"},
        {"op": "derive", "name": "per_age", "formula": "income / age"},
        {"op": "derive", "name": "share", "formula": "share * 2"},
    ]
    p.steps("t", steps)
    assert units.of(p.store, "t") == {"income": "€", "same": "€", "mass": "kg"}
    p.save_query("SELECT income * 2 AS income FROM t", "twice")
    assert units.of(p.store, "twice") == {}


@pytest.mark.parametrize(
    ("label", "unit", "says"),
    [
        ("average of pay", "€", "average of pay (€)"),
        ("weight_kg", "kg", "weight_kg"),
        ("Price (€)", "€", "Price (€)"),
        ("average (SD)", "€", "average (SD), €"),
        ("sinking", "kg", "sinking (kg)"),
        ("rows", None, "rows"),
    ],
)
def test_a_heading_says_a_unit_once(label, unit, says):
    assert units.heading({"key": "x", "label": label, "unit": unit}) == says


def test_tables_of_the_report_name_the_unit(p, tmp_path):
    p.steps("t", [KILOS])
    p.add_to_report("Pay", "summarize", table="t", by=["city"], value="pay", how="mean")
    p.add_to_report("How many", "summarize", table="t", by=["city"], value="pay", how="unique")
    p.add_to_report("Who", "describe_groups", table="t", columns=["pay", "mass", "age"], group="arm")
    pay, many, who = report.findings(p.store)
    assert [c.get("unit") for c in pay["columns"]] == [None, None, "€", None]
    assert not any("unit" in c for c in many["columns"])
    assert [r["name"].split(",")[0] for r in who["rows"]] == ["pay (€)", "mass (kg)", "age"]
    assert "mean of pay (€)" in report_page.plain_rows(pay)
    p.report(tmp_path / "r.html")
    html = (tmp_path / "r.html").read_text("utf-8")
    assert "mean of pay (€)</th>" in html and "mass (kg), median" in html


def test_the_page_names_the_unit_of_a_chart_and_a_test(page, workbench, tmp_path, p):
    p.steps("t", [KILOS])
    page.goto(workbench)
    home = page.url.split("#")[0]
    charts = {
        "across=city&up=pay&kind=bars": "The average of pay",
        "across=arm&up=mass&kind=box": "The middle value of mass",
        "across=pay": "Half of the values lie",
    }
    for n, (asked, sentence) in enumerate(charts.items(), 1):
        page.goto(f"{home}#/team/explore?q=chart&table=t&{asked}")
        expect(page.get_by_text(sentence).first).to_be_visible()
        page.get_by_role("button", name="Add to report").first.click()
        expect(page.get_by_role("link", name=f"Report ({n})")).to_be_visible()
        page.goto(f"{home}#/team/data")
    page.goto(f"{home}#/team/report")
    expect(page.get_by_role("heading", name="How pay is spread")).to_be_visible()
    folds = page.get_by_text("the numbers behind")
    expect(folds).to_have_count(3)
    for i in range(3):
        folds.nth(i).click()
    for heading in ("mean of pay (€)", "middle value (kg)", "from (€)", "rows"):
        expect(page.get_by_role("columnheader", name=heading).first).to_be_visible(timeout=10_000)


def test_a_chance_and_a_count_have_no_unit(p):
    def kept(*columns):
        asked = {"action": "compare_groups", "params": {"table": "t", "value": "pay", "group": "arm"}}
        shown = [{"key": k, "label": label, "num": True} for k, label in columns]
        found = units.mark(p.store, {"table": "t", "request": asked, "columns": shown})
        return [units.heading(c) for c in found["columns"]]

    assert kept(("n", "rows"), ("mean", "average"), ("estimate", "difference"), ("p", "p")) == [
        "rows",
        "average (€)",
        "difference (€)",
        "p",
    ]
    assert kept(("estimate", "chance"), ("low", "low")) == ["chance", "low"]
