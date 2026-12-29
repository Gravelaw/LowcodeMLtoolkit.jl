"""Cleaning by pointing at a table: chosen rows, one corrected value, the order of columns, which repeated row stays."""

import re

import polars as pl
import pytest

pytest.importorskip("playwright")
from playwright.sync_api import expect
from test_everyday_ui import field, quiet, save, start  # noqa: F401
from test_ui import page, workbench  # noqa: F401

import lowcodeml as lc


@pytest.fixture
def staff(page, workbench, tmp_path):  # noqa: F811
    rows = range(60)
    pl.DataFrame(
        {
            "person": [["Anna", "Bo", "Cy"][i % 3] for i in rows],
            "town": [["Oslo", "Rome", "Lima"][i % 3] for i in rows],
            "weight": [99 if i % 10 == 0 else 50 + i % 20 for i in rows],
            "code": [f"K{i:03}" for i in rows],
        }
    ).write_csv(tmp_path / "staff.csv")
    p = lc.create(tmp_path / "projects" / "trial", task="analysis")
    p.add(tmp_path / "staff.csv")
    page.goto(workbench)
    page.goto(workbench.split("#")[0] + "#/trial/data?table=staff&view=clean")
    expect(page.get_by_label("Tick town", exact=True)).to_be_visible()
    return p


def names(p) -> list[str]:
    return [c for c in p.frame("staff").columns if c != "__row"]


def test_rows_are_chosen_by_a_click_and_only_they_change(page, staff):  # noqa: F811
    page.get_by_role("button", name="town", exact=True).click()
    picture = page.locator(".stage-plot").first
    picture.scroll_into_view_if_needed()
    picture.locator("svg").click(position={"x": 250, "y": 15})
    choose = page.get_by_role("button", name=re.compile("^Choose these rows"))
    town = re.search("Oslo|Rome|Lima", choose.inner_text())[0]
    choose.click()
    expect(page.get_by_text("20 of 60 rows chosen", exact=True)).to_be_visible()
    before = staff.frame("staff")
    start(page, "Turn wrong values into blanks", "weight")
    page.get_by_label("Values that mean").fill("99")
    save(page, 1)
    after = staff.frame("staff")
    chosen = before["town"] == town
    assert (
        after.filter(chosen)["weight"].null_count() == before.filter(chosen & (before["weight"] == 99)).height
    )
    assert after.filter(~chosen)["weight"].null_count() == 0
    page.get_by_role("button", name=re.compile("^Remove these 20")).click()
    page.get_by_role("button", name="Save this fix").click()
    expect(page.locator(".clean-state")).to_contain_text("Saved in staff as fix 2")
    assert town not in set(staff.frame("staff")["town"])


def test_one_value_is_corrected_with_a_reason(page, staff):  # noqa: F811
    page.get_by_role("button", name="Correct one value…").click()
    id = field(page, "Which column names the row")
    expect(id).to_have_value("code")  # the only one that is different in every row
    page.get_by_label("Which row").fill("K010")
    page.get_by_label("Wrong value in").select_option("weight")
    expect(page.get_by_text("weight is 99 there now.")).to_be_visible()
    page.get_by_label("Right value").fill("61")
    page.get_by_label("Why").fill("typing error")
    save(page, 1)
    table = staff.frame("staff")
    assert table.filter(pl.col("code") == "K010")["weight"].item() == 61
    assert (table["weight"] == 99).sum() == 5
    page.get_by_role("button", name=re.compile("^Changes")).click()
    expect(page.get_by_text("typing error").first).to_be_visible()


def test_columns_are_moved_by_keyboard_and_mouse_and_left_out(page, staff):  # noqa: F811
    page.get_by_role("button", name="Order or leave out columns…").click()
    page.get_by_role("button", name="person, number 1").press("Alt+ArrowDown")
    expect(page.get_by_role("button", name="person, number 2")).to_be_focused()
    assert page.locator('.sortable [tabindex="0"]').count() == 1
    line = page.locator(".sortable li")
    line.and_(page.locator("[data-column=code]")).drag_to(line.and_(page.locator("[data-column=town]")))
    expect(line.first).to_have_attribute("data-column", "code")
    page.get_by_label("Tick weight", exact=True).check()
    page.get_by_role("button", name="Move up", exact=True).click()
    expect(line.nth(2)).to_have_attribute("data-column", "weight")
    page.get_by_role("button", name="Move down", exact=True).click()
    page.get_by_role("button", name="Move down", exact=True).click()  # it is the last one already
    expect(line.last).to_have_attribute("data-column", "weight")
    page.get_by_role("button", name="Leave out", exact=True).click()
    save(page, 1)
    assert names(staff) == ["code", "town", "person"]


def test_a_line_in_the_order_of_columns_is_as_wide_as_the_list(page, staff):  # noqa: F811
    page.get_by_role("button", name="Order or leave out columns…").click()
    expect(page.locator(".sortable li")).to_have_count(4)
    page.set_viewport_size({"width": 800, "height": 1000})  # the settings take the whole width
    page.wait_for_function("document.querySelector('.sortable').clientWidth > 600")
    wide = "(list) => [list.clientWidth, list.querySelector('li').offsetWidth]"
    whole, line = page.locator(".sortable").evaluate(wide)
    assert line == whole


def test_the_highest_of_the_repeated_rows_stays(page, staff):  # noqa: F811
    start(page, "Remove repeated rows", "person")
    page.get_by_label("Which row stays").select_option("highest")
    page.get_by_label("Of which column").select_option("weight")
    save(page, 1)
    table = staff.frame("staff")
    assert len(table) == 3 and set(table["weight"]) == {99}


def test_lists_are_opened_and_a_table_is_swapped(page, workbench, staff, tmp_path):  # noqa: F811
    lists = pl.DataFrame({"code": ["a", "b"], "size": [1, 2], "tags": [["x", "y"], []]})
    lists.write_parquet(tmp_path / "lists.parquet")
    staff.add(tmp_path / "lists.parquet")
    page.goto(workbench.split("#")[0] + "#/trial/data?view=combine&how=reshape&table=lists")
    page.reload()
    page.get_by_role("radio", name=re.compile("^Make one row per entry")).check()
    page.get_by_label("Column with the lists").select_option("tags")
    expect(page.get_by_text("2 rows and 3 columns become 3 rows and 5 columns.")).to_be_visible()
    page.get_by_role("radio", name=re.compile("^Swap rows")).check()
    page.get_by_label("Column that names the new columns").select_option("code")
    expect(page.get_by_text("The new columns would hold").first).to_be_visible()
    page.get_by_label("Make all of them text").check()
    expect(page.get_by_text("2 rows and 3 columns become 2 rows and 3 columns.")).to_be_visible()
    page.get_by_role("button", name="Save as a new table").click()
    expect(page.get_by_text("Saved lists_swapped with 2 rows.")).to_be_visible()
    assert staff.frame("lists_swapped")["a"].to_list() == ["1", '["x","y"]']


def test_the_same_person_twice_is_answered_and_merged(page, workbench, staff, tmp_path):  # noqa: F811
    names_ = ["Anna", "Bo", "Carla", "David", "Elena", "Farid", "Grace", "Hugo", "Ines", "Jonas"]
    rows = [
        {
            "code": f"P{i:03}",
            "name": f"{names_[i % 10]} {['Lindqvist', 'Moreau', 'Petrov', 'Okafor', 'Tanaka'][i // 10 % 5]}",
            "born": f"{1940 + i}-0{1 + i % 9}-1{i % 9}",
            "phone": f"06{i * 7919 + 100000}",
            "weight": 50.5 + i,
        }
        for i in range(50)
    ]
    rows += [
        {**rows[3], "code": "P050", "name": "David Lindqist", "phone": None, "weight": 55.5},
        {**rows[17], "code": "P051", "name": "Moreau, Hugo", "weight": 60.0},
        {**rows[20], "code": "P052"},
    ]
    pl.DataFrame(rows).write_csv(tmp_path / "people.csv")
    staff.add(tmp_path / "people.csv")
    page.goto(workbench.split("#")[0] + "#/trial/data?table=people&view=clean")
    expect(
        page.get_by_role("heading", name="Clean people")
    ).to_be_visible()  # until then it is the page of staff
    page.get_by_role("button", name="Find nearly the same records…").click()
    expect(page.get_by_role("heading", name="Nearly the same records in people")).to_be_visible()
    expect(page.get_by_text(re.compile("Twins and other members"))).to_be_visible()
    expect(page.get_by_text("1 row is the same as an earlier one in everything but code")).to_be_visible()
    page.get_by_role("button", name="Remove repeated rows…").click()
    expect(page.get_by_role("checkbox", name="Tick phone", exact=True)).to_be_checked()
    expect(page.get_by_role("checkbox", name="Tick code", exact=True)).not_to_be_checked()
    page.get_by_role("button", name="Show what changes").click()
    page.get_by_role("button", name="Save this fix").click()
    expect(page.locator(".clean-state")).to_contain_text("Saved in people as fix 1. 1 row removed, 52 left.")
    page.goto(workbench.split("#")[0] + "#/trial/data?table=people&view=near")
    one = page.get_by_role("button", name="Same: P003 and P050")
    one.click()
    expect(one).to_have_attribute("aria-pressed", "true")
    page.get_by_role("button", name="Not sure: P003 and P050").click()
    expect(one).to_have_attribute("aria-pressed", "false")
    one.click()
    page.get_by_role("button", name="Same: P017 and P051").click()
    expect(page.get_by_text("Not saved yet: 2 same.")).to_be_visible()
    expect(page.get_by_text("Same merges nothing yet.")).to_be_visible()
    expect(page.get_by_text("everything but code")).to_have_count(0)
    page.get_by_role("button", name="Save the answers").click()
    expect(page.get_by_text("Saved: 2 same.")).to_be_visible()
    assert len(staff.frame("people")) == 52
    assert staff.store.table_entry("people")["roles"]["same_record"] == "group"

    page.get_by_role("button", name="Merge the same rows…").click()
    page.get_by_role("combobox", name="Which row stays").select_option("last")
    page.get_by_role("button", name="Fill all blanks from the others").click()
    page.get_by_role("combobox", name="weight").select_option("average")
    page.get_by_role("button", name="Show what changes").click()
    expect(page.get_by_text("The rows that stay take", exact=False)).to_contain_text("1 value of phone")
    page.get_by_role("button", name="Save this fix").click()
    expect(page.locator(".clean-state")).to_contain_text("Saved in people as fix 4")
    table = staff.frame("people")
    merged = table.filter(pl.col("code") == "P050")
    assert len(table) == 50 and merged["weight"].item() == 54.5
    assert str(merged["phone"].item()).endswith(str(3 * 7919 + 100000))
