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
    pad = page.get_by_role("combobox", name="Query").or_(page.get_by_label("Query", exact=True)).first
    pad.fill("")
    page.locator("details", has_text="shop (ClickHouse)").get_by_role("button", name="orders").click()
    expect(pad).to_have_value("SELECT *\nFROM shop.shop.orders")
    # Nothing is read while somebody types.
    expect(page.get_by_text("Press Run to ask shop.")).to_be_visible()
    pad.fill("select m.segment, count(*) n from shop.orders o join mine m using (id) group by 1 order by 1")
    page.get_by_role("button", name="Run", exact=True).click()
    box = page.locator("dialog")
    box.get_by_label("Password").fill("a secret")
    box.get_by_role("button", name="Go on").click()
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
    page.get_by_role("button", name="Details…").first.or_(
        page.get_by_role("button", name="Where?")
    ).first.wait_for()
    assert lc.open(project.path).query("select sum(n)::int from segments").item() == 3
