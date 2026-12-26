"""The first view of Explore in a browser: what stands out, where it leads, and what is kept."""

import re

import polars as pl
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

    expect(page.get_by_label("Find column")).to_have_count(0)  # nine columns are read at a glance

    # After a change the old overview stays until somebody wants a new one.
    p.steps("customers", [{"op": "filter", "formula": "fee < 1000"}])
    page.reload()
    expect(page.get_by_text("changed after this overview was made")).to_be_visible()
    page.get_by_role("button", name="Update", exact=True).click()
    expect(page.get_by_text("changed after this overview was made")).to_have_count(0, timeout=60_000)
    expect(page.get_by_role("region", name="Columns of customers")).to_be_visible()


def test_many_columns_can_be_searched(page, workbench, tmp_path):  # noqa: F811
    p = lc.create(tmp_path / "projects" / "shop", task="analysis")
    more = [pl.col("code").alias(f"copy{i}") for i in range(4)]
    customers().with_columns(more).write_parquet(tmp_path / "customers.parquet")
    p.add(tmp_path / "customers.parquet")
    page.goto(workbench)
    page.get_by_role("link", name="shop").first.click()
    page.get_by_role("navigation", name="Pages").get_by_role("link", name="Explore").click()
    # The Data page has a box of the same name, which is still there for a moment.
    expect(page.get_by_role("heading", name="Explore", level=1)).to_be_visible()
    page.get_by_label("Find column").fill("copy")
    expect(page.get_by_text("4 columns left")).to_be_visible(timeout=60_000)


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


def test_a_large_table_answers_from_some_rows_first(page, workbench, tmp_path):  # noqa: F811
    """The first findings come from 20,000 rows. The exact ones take their places, and what is new waits for a click."""
    p = lc.create(tmp_path / "projects" / "large", task="analysis")
    pl.concat([customers()] * 10).with_columns(
        customer_id=pl.int_range(0, 40_000), fee=pl.col("fee") + pl.int_range(0, 40_000) / 1e6
    ).write_parquet(tmp_path / "customers.parquet")
    p.add(tmp_path / "customers.parquet")
    release = []
    # The job is held back until the first look has been read.
    page.route(
        "**/jobs",
        lambda route: release.append(route) if route.request.method == "POST" else route.continue_(),
    )
    page.goto(workbench)
    page.get_by_role("link", name="large").first.click()
    page.get_by_role("navigation", name="Pages").get_by_role("link", name="Explore").click()
    page.get_by_label("What do you want to understand?").select_option("churned")
    first = page.locator(".finding")
    expect(first.first).to_be_visible(timeout=60_000)
    expect(page.get_by_text("From 20,000 of 40,000 rows. The exact numbers follow.")).to_be_visible()
    expect(first.first).to_contain_text("from a sample")
    order = first.locator("h3").all_inner_texts()
    first.first.get_by_role("link").first.focus()
    for route in release:
        route.continue_()
    page.unroute("**/jobs")
    final = page.get_by_role("button", name="Show the final order")
    expect(final).to_be_visible(timeout=60_000)
    expect(page.get_by_text("Now from all rows, with")).to_be_visible()
    assert len(first.all()) <= len(order)
    assert page.evaluate("document.activeElement.closest('.finding') !== null")  # the keyboard stays
    final.click()
    expect(page.locator(".finding").filter(has_text="blank in")).to_be_visible()
    expect(final).to_have_count(0)


def test_a_question_stands_over_the_findings(page, workbench, tmp_path):  # noqa: F811
    p = lc.create(tmp_path / "projects" / "shop", task="analysis")
    several = customers().with_columns(customer_id=pl.int_range(0, 4000) % 800)
    several.write_parquet(tmp_path / "customers.parquet")
    p.add(tmp_path / "customers.parquet")
    page.goto(workbench)
    page.get_by_role("link", name="shop").first.click()
    page.get_by_role("navigation", name="Pages").get_by_role("link", name="Explore").click()
    question = page.get_by_role("group", name="A question")
    expect(question).to_contain_text("belong together?", timeout=60_000)
    question.get_by_role("button", name="Yes, keep them together").click()
    expect(question).to_have_count(0)
    expect(page.locator(".finding").first).to_be_visible(timeout=60_000)
    assert p.store.table_entry("customers")["roles"]["customer_id"] == "group"
