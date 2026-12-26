"""Pipelines in a real browser: made from a finished table, run, stopped by a rule, and an earlier version used again."""

import re

import polars as pl
import pytest
from playwright.sync_api import expect
from standin import StandIn
from test_ui import page, step, workbench  # noqa: F401

import lowcodeml as lc
from lowcodeml import combine, connections, remote


@pytest.fixture
def shop(tmp_path, monkeypatch):
    monkeypatch.setenv("ITHAX_ML_HOME", str(tmp_path / "home"))
    made = StandIn("a secret")
    connections.save(made.connection(), "a secret")
    yield made
    remote.close_all()
    made.close()


@pytest.fixture
def finished(shop, workbench, tmp_path):  # noqa: F811
    project = lc.create(tmp_path / "projects" / "demo")
    project.add("shop:shop.orders", "orders", columns=["id", "day", "amount", "state"])
    project.add("shop:shop.customers", "customers", columns="all")
    recipe = {"base": "orders", "tables": ["customers"], "how": "columns", "on": [["id", "id"]]}
    combine.save(project.store, "orders_ready", **recipe)
    return project.store


def open_at(page, workbench, query):  # noqa: F811
    page.goto(workbench)
    page.get_by_role("link", name="demo").first.click()
    expect(page.get_by_role("button", name="Add data…").first).to_be_visible()
    page.goto(re.sub(r"/(data|explore).*", "", page.url) + f"/data?{query}")


def test_a_pipeline_from_its_making_to_an_earlier_version(finished, shop, page, workbench):  # noqa: F811
    open_at(page, workbench, "table=orders_ready")
    step(page, "Combined tables")
    page.get_by_role("button", name="Keep this table up to date…").click()
    box = page.locator("dialog")
    expect(box.get_by_text("Copy shop.orders from shop as orders: 4 columns, all rows")).to_be_visible()
    box.get_by_label("Name of the pipeline").fill("daily orders")
    box.get_by_label("Say that it is late when the last good run is").select_option("1 day")
    box.get_by_role("button", name="Make pipeline").click()
    expect(page.get_by_role("heading", name="daily orders", level=1)).to_be_visible()
    expect(page.locator(".state-line")).to_contain_text("Late")
    boxes = page.locator(".made-box")
    expect(boxes).to_have_count(3)
    expect(boxes.last).to_contain_text("orders_ready")

    # A new run of the app does not know the password yet.
    shop.changed = lambda df: df.filter(pl.col("id") != 7)
    page.get_by_role("button", name="Update", exact=True).click()
    page.locator("dialog").get_by_label("Password").fill("a secret")
    page.locator("dialog").get_by_role("button", name="Go on").click()
    expect(page.get_by_text("orders_ready has 399 rows now, 400 before.")).to_be_visible()
    expect(page.locator(".state-line")).to_contain_text("Up to date")

    # The source was still being filled.
    shop.changed = lambda df: df.head(30)
    page.get_by_role("button", name="Update", exact=True).click()
    said = page.locator(".notice.bad")
    expect(said).to_contain_text("At least half of the last rows in orders: 30 rows came, 399 last time")
    expect(page.locator(".state-line")).to_contain_text("Stopped")
    assert lc.open(finished.path).query("select count(*) from orders_ready").item() == 399
    said.get_by_role("button", name="Use these rows anyway…").click()
    page.locator("dialog").get_by_label("Why can they be used?").fill("The shop was new")
    page.locator("dialog").get_by_role("button", name="Use these rows").click()
    expect(said).to_contain_text("in orders_ready")

    # Back to what there was at first.
    page.get_by_role("button", name="More", exact=True).click()
    page.get_by_role("button", name="Use an earlier version…").click()
    page.locator("dialog").get_by_role("button", name="Use this version").click()
    expect(page.locator(".state-line")).to_contain_text("Out of use")
    assert lc.open(finished.path).query("select count(*) from orders_ready").item() == 400
    page.get_by_role("link", name=re.compile("^Combined orders_ready")).click()
    step(page, "Combined tables")
    page.get_by_role("link", name=re.compile("Kept up to date by daily orders")).click()
    expect(page.get_by_role("heading", name="daily orders", level=1)).to_be_visible()


def test_rows_that_break_a_rule_are_shown_on_a_phone(finished, shop, page, workbench):  # noqa: F811
    from lowcodeml import pipelines, rules
    from lowcodeml.portable import PipelineError

    rules.set_rules(finished, "orders", [{"column": "amount", "min": 1, "level": "stop"}])
    pipelines.save(finished, "daily", "orders_ready")
    with pytest.raises(PipelineError):
        pipelines.refresh(finished, "daily")
    open_at(page, workbench, "view=pipelines&name=daily")
    page.set_viewport_size({"width": 390, "height": 844})
    page.get_by_role("button", name=re.compile("Show the rows of orders")).click()
    seen = page.get_by_role("region", name="Rows that break the rule")
    expect(seen.get_by_role("row")).to_have_count(21)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.get_by_role("link", name="Change the rules").click()
    expect(page.get_by_role("heading", level=1)).to_contain_text("orders")
