"""Everyday cleaning in a real browser: replacing by a part or a pattern, broken letters, splitting and joining."""

import re

import polars as pl
import pytest

pytest.importorskip("playwright")
from playwright.sync_api import expect
from test_everyday import broken
from test_ui import page, take, workbench  # noqa: F401

import lowcodeml as lc


@pytest.fixture(autouse=True)
def quiet(page):  # noqa: F811
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    yield
    assert not [p for p in problems if "422" not in p]  # the browser itself reports a refused request


@pytest.fixture
def staff(page, workbench, tmp_path):  # noqa: F811
    """The page for cleaning of a table with names, towns with broken letters, codes and doses."""
    rows = range(60)
    pl.DataFrame(
        {
            "person": [["Smith, Anna", "Berg, Bo", "Li, Cy, jr"][i % 3] for i in rows],
            "town": [["São Paulo", broken("São Paulo", "cp1252"), "Oslo"][i % 3] for i in rows],
            "weight": [99 if i % 10 == 0 else 50 + i % 20 for i in rows],
            "dose": [f"{i} mg" for i in rows],
        }
    ).write_csv(tmp_path / "staff.csv")
    p = lc.create(tmp_path / "projects" / "trial", task="analysis")
    p.add(tmp_path / "staff.csv")
    page.goto(workbench)
    page.goto(workbench.split("#")[0] + "#/trial/data?table=staff&view=clean")
    expect(page.get_by_label("Tick town", exact=True)).to_be_visible()
    return p


def field(page, label):  # noqa: F811
    return page.locator(f'label.field:has(> span:text-is("{label}")) > :nth-child(2)').first


def start(page, title, *columns):  # noqa: F811
    for column in columns:
        page.get_by_label(f"Tick {column}", exact=True).check()
    page.get_by_role("button", name=f"{title}…", exact=True).click()


def save(page, number):  # noqa: F811
    page.get_by_role("button", name="Show what changes").click()
    page.get_by_role("button", name="Save this fix").click()
    expect(page.locator(".clean-state")).to_contain_text(f"Saved in staff as fix {number}")


def test_broken_letters_are_repaired_from_what_was_found(page, staff):  # noqa: F811
    page.get_by_role("button", name=re.compile("^Found")).click()
    page.get_by_role("button", name=re.compile("^Fix: town holds 1 value such as")).click()
    expect(page.get_by_text("Different values become the same:")).to_be_visible()
    page.get_by_role("button", name="Save this fix").click()
    expect(page.locator(".clean-state")).to_contain_text("Saved in staff as fix 1")
    assert set(staff.frame("staff")["town"]) == {"São Paulo", "Oslo"}


def test_a_part_of_a_text_and_a_number_are_replaced(page, staff):  # noqa: F811
    start(page, "Replace values", "dose")
    field(page, "What to find").select_option("part")
    field(page, "Old = new, one per line").fill('" mg" = ""')
    save(page, 1)
    assert staff.frame("staff")["dose"][:3].to_list() == ["0", "1", "2"]
    page.get_by_role("button", name="Clear").first.click()
    start(page, "Replace values", "weight")
    field(page, "Old = new, one per line").fill("99 = heavy")
    page.get_by_role("button", name="Show what changes").click()
    expect(page.get_by_text("'heavy' does not fit in 'weight'")).to_be_visible()
    field(page, "Old = new, one per line").fill("99 = 98")
    save(page, 2)
    weight = staff.frame("staff")["weight"]
    assert weight.dtype.is_integer() and weight.max() == 98


def test_a_name_is_split_and_put_together(page, staff):  # noqa: F811
    start(page, "Split a column")
    field(page, "Column").select_option("person")
    names = field(page, "Names of the new columns, one per line")
    expect(names).to_have_value("person 1\nperson 2\nperson 3")
    expect(page.get_by_text('Split at ", ".')).to_be_visible()
    names.fill("last\nfirst")
    page.get_by_role("button", name="Show what changes").click()
    expect(page.get_by_text("20 rows have more parts.").first).to_be_visible()
    page.get_by_role("button", name="Save this fix").click()
    expect(page.locator(".clean-state")).to_contain_text("Saved in staff as fix")
    assert staff.frame("staff")["first"][:3].to_list() == ["Anna", "Bo", "Cy, jr"]
    start(page, "Put columns together", "first", "last")
    field(page, "Name of the new column").fill("whole")
    save(page, 3)
    assert "Anna Smith" in staff.frame("staff")["whole"] or "Smith Anna" in staff.frame("staff")["whole"]
    page.get_by_role("button", name="Clear").first.click()
    start(page, "Take a part out of a text")
    field(page, "Column").select_option("dose")
    save(page, 4)
    assert staff.frame("staff")["dose number"][:3].to_list() == [0, 1, 2]
