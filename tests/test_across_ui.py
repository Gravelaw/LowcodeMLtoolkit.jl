"""The SQL page with tables of a database, in a real browser."""

import polars as pl
from playwright.sync_api import expect
from test_pipelines_ui import open_at, shop  # noqa: F401
from test_ui import page, workbench  # noqa: F401

import lowcodeml as lc
from lowcodeml import remote


def test_a_question_over_a_database_and_a_table_of_the_project(shop, workbench, page, tmp_path, monkeypatch):  # noqa: F811
    project = lc.create(tmp_path / "projects" / "demo")
    pl.DataFrame({"id": [1, 2, 3], "segment": ["a", "b", "a"]}).write_csv(tmp_path / "mine.csv")
    project.add(str(tmp_path / "mine.csv"), "mine")
    open_at(page, workbench, "view=sql")
    page.get_by_role("button", name="Tables and columns").click()
    page.get_by_text("shop (ClickHouse)").click()
    box = page.locator("dialog")
    box.get_by_label("Password").fill("a secret")
    box.get_by_role("button", name="Go on").click()
    expect(box).to_have_count(0)  # until then the page behind it takes no keys
    pad = page.get_by_role("combobox", name="Query").or_(page.get_by_label("Query", exact=True)).first
    pad.fill("")
    page.locator("details", has_text="shop (ClickHouse)").get_by_role("button", name="orders").click()
    expect(pad).to_have_value("SELECT *\nFROM shop.shop.orders")
    expect(page.locator(".sent")).to_have_count(0)  # nothing is read while somebody types
    pad.fill("select m.segment, count(*) n from shop.orders o join mine m using (id) group by 1 order by 1")
    page.get_by_role("button", name="Run", exact=True).click()
    box.get_by_role("button", name="Yes, read it").click()
    sent = page.locator(".sent > li")
    expect(sent).to_have_count(1)
    expect(sent).to_contain_text("shop.orders")
    expect(sent).to_contain_text("400 rows, 1 of ")
    page.locator(".query-answer").screenshot(path=str(tmp_path / "answer.png"))
    # The same again comes from the rows that are here, until somebody asks anew.
    page.get_by_role("button", name="Run", exact=True).click()
    expect(sent).to_contain_text("kept since")
    page.get_by_role("button", name="Ask the databases again").click()
    expect(sent).to_contain_text("read in")
    # More than the limit is a question.
    monkeypatch.setattr(remote, "ASK_ROWS", 100)
    page.get_by_label("Table name").fill("segments")
    page.get_by_role("button", name="Save as table").click()
    expect(page.get_by_role("heading", name="segments")).to_be_visible()
    page.get_by_role("button", name="Where is segments saved?").click()
    expect(page.get_by_role("dialog")).to_contain_text("From databases")
    expect(page.locator("dialog .sent > li")).to_contain_text("400 rows")
    assert lc.open(tmp_path / "projects" / "demo").query("select sum(n)::int from segments").item() == 3


def test_a_project_without_a_table_can_ask_a_database(shop, workbench, page, tmp_path):  # noqa: F811
    lc.create(tmp_path / "projects" / "demo")
    open_at(page, workbench, "")
    page.get_by_role("link", name="Query with SQL").click()
    page.get_by_text("shop (ClickHouse)").click()
    box = page.locator("dialog")
    box.get_by_label("Password").fill("a secret")
    box.get_by_role("button", name="Go on").click()
    page.locator("details", has_text="shop (ClickHouse)").get_by_role("button", name="customers").click()
    page.get_by_role("button", name="Run", exact=True).click()
    box.get_by_role("button", name="Yes, read it").click()
    expect(page.locator(".sent > li")).to_contain_text("50 rows")
