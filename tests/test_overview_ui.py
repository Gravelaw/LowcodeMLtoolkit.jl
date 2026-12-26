"""The first view of Explore in a browser: what stands out, where it leads, and what is kept."""

import re

import pytest
from test_overview import customers

import lowcodeml as lc

pytest.importorskip("playwright")
from playwright.sync_api import expect
from test_ui import page, workbench  # noqa: F401


def opened(page, workbench, tmp_path, task="analysis", **roles):  # noqa: F811
    p = lc.create(tmp_path / "projects" / "shop", task=task)
    customers().write_parquet(tmp_path / "customers.parquet")
    p.add(tmp_path / "customers.parquet")
    if roles:
        p.roles("customers", **roles)
    page.goto(workbench)
    page.get_by_role("link", name="shop").first.click()
    page.get_by_role("navigation", name="Pages").get_by_role("link", name="Explore").click()
    return p, page.locator(".finding")


def test_what_stands_out_and_where_it_leads(page, workbench, tmp_path):  # noqa: F811
    page.set_viewport_size({"width": 1360, "height": 860})
    p, cards = opened(page, workbench, tmp_path)
    expect(cards.first).to_be_visible(timeout=60_000)
    assert cards.first.bounding_box()["y"] < 500
    questions = page.get_by_role("navigation", name="Ask a question").locator("li")
    expect(questions).to_have_count(16)
    assert all(questions.nth(i).bounding_box()["y"] < 840 for i in range(16))

    page.get_by_label("What do you want to understand?").select_option("churned")
    link = cards.filter(has_text="with contract monthly")
    expect(link).to_contain_text("Clear.", timeout=60_000)
    expect(page.get_by_role("status").filter(has_text="Overview ready")).to_be_attached()
    expect(page.get_by_role("region", name="Columns of customers")).to_contain_text("clear, 0.4")
    link.get_by_role("link", name="See the chart").click()
    expect(page.locator(".says .lead").first).to_be_visible()
    expect(page.get_by_label("Across")).to_have_value("contract")
    expect(page.get_by_label("Colour")).to_have_value("churned")

    # The test knows where its question came from.
    page.go_back()
    link.get_by_role("button", name="More").click()
    page.get_by_role("link", name="Test whether it is real").click()
    page.get_by_role("button", name="Test", exact=True).click()
    expect(page.get_by_text("The p-value does not confirm it").first).to_be_visible()
    page.get_by_role("link", name="Overview of customers").click()
    expect(cards.first).to_be_visible()
    assert len(list((p.store.path / "overviews").glob("*.json"))) == 2


def test_set_aside_add_to_the_report_and_update(page, workbench, tmp_path):  # noqa: F811
    p, cards = opened(page, workbench, tmp_path)
    blanks = cards.filter(has_text="note is blank")
    expect(blanks).to_be_visible(timeout=60_000)
    blanks.get_by_role("button", name=re.compile("Add to report")).click()
    expect(page.get_by_text("Added to the report.")).to_be_visible()
    blanks.get_by_role("button", name="More").click()
    page.get_by_role("button", name="Set aside").click()
    expect(blanks).to_have_count(0)
    page.get_by_role("button", name="Undo").click()
    expect(blanks).to_be_visible()

    find = page.get_by_label("Find column")
    find.fill("co")
    expect(page.get_by_text("2 columns left")).to_be_visible()

    # After a change the old overview stays until somebody wants a new one.
    p.steps("customers", [{"op": "filter", "formula": "fee < 1000"}])
    page.reload()
    expect(page.get_by_text("changed after this overview was made")).to_be_visible()
    page.get_by_role("button", name="Update", exact=True).click()
    expect(page.get_by_text("changed after this overview was made")).to_have_count(0, timeout=60_000)
    expect(page.get_by_role("region", name="Columns of customers")).to_be_visible()


def test_before_test_rows_are_set_aside(page, workbench, tmp_path):  # noqa: F811
    _, cards = opened(page, workbench, tmp_path, "classification", churned="target")
    expect(cards.first).to_be_visible(timeout=60_000)
    expect(page.get_by_text("then see what goes with churned")).to_be_visible()
    options = page.get_by_label("What do you want to understand?").locator("option").all_text_contents()
    assert options[0] == "Nothing in particular" and "churned" not in options


def test_on_a_phone(page, workbench, tmp_path):  # noqa: F811
    page.set_viewport_size({"width": 390, "height": 844})
    _, cards = opened(page, workbench, tmp_path)
    expect(cards.first).to_be_visible(timeout=60_000)
    assert cards.first.bounding_box()["y"] < 500
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.get_by_text("Ask a question").click()
    expect(page.get_by_role("link", name="Is a difference real?")).to_be_visible()
