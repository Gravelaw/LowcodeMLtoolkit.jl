"""The two dots of a dumbbell chart in a real browser: which groups they are, their colours and their names."""

import re

import numpy as np
import polars as pl
import pytest

import lowcodeml as lc

pytest.importorskip("playwright")
from playwright.sync_api import expect
from test_ui import page, workbench  # noqa: F401

MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August"]
PAINT = "(node, colour) => { node.value = colour; for (const e of ['input', 'change']) node.dispatchEvent(new Event(e, {bubbles: true})); }"


def sales(folder):
    rng = np.random.default_rng(3)
    channel = rng.choice(["shop", "web", "phone"], 1200, p=[0.5, 0.3, 0.2])
    frame = pl.DataFrame({"month": rng.choice(MONTHS, 1200), "channel": channel})
    add = {"shop": 40, "web": 70, "phone": 95}
    p = lc.create(folder / "demo", task="analysis")
    frame.with_columns(
        orders=pl.Series([add[c] for c in channel] + rng.normal(0, 90, 1200)).round(0),
    ).write_parquet(folder.parent / "sales.parquet")
    p.add(folder.parent / "sales.parquet", "sales")
    return p


def test_dots_are_chosen_coloured_named_and_kept(page, workbench, tmp_path):  # noqa: F811
    p = sales(tmp_path / "projects")
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    page.goto(workbench)
    start = f"{page.url.split('#')[0]}#/demo/explore?table=sales&q=chart"
    page.goto(f"{start}&kind=gaps&across=month&up=orders&colour=channel")
    first, second = page.get_by_label("First dot"), page.get_by_label("Second dot")
    legend = page.locator(".legend .key")
    expect(first).to_have_value("shop")
    expect(second).to_have_value("web")
    numbers = page.locator(".plot g > text.value")
    expect(numbers).to_have_count(2 * len(MONTHS))  # both values of each row

    second.select_option("phone")
    expect(legend).to_have_text(["channel = shop", "channel = phone"])
    first.select_option("phone")  # the two change places
    expect(legend).to_have_text(["channel = phone", "channel = shop"])
    expect(second).to_have_value("shop")

    page.get_by_role("button", name="Adjust").click()
    page.get_by_label("Colour of channel = phone").evaluate(PAINT, "#aa3355")
    page.get_by_label("Name of channel = phone").fill("By phone")
    page.get_by_label("Name of channel = phone").blur()
    expect(legend).to_have_text(["By phone", "channel = shop"])

    # They belong to the group, so they go with it to the other place and stay when the chart is drawn again.
    first.select_option("shop")
    expect(legend).to_have_text(["channel = shop", "By phone"])
    shade = "getComputedStyle(document.querySelector('.chart')).getPropertyValue('--mine-c2')"
    assert page.evaluate(shade) == "#aa3355"

    page.get_by_role("button", name="Save this chart").click()
    page.get_by_role("dialog").get_by_label("Name").fill("Orders")
    page.get_by_role("dialog").get_by_role("button", name="Save").click()
    expect(page.get_by_text("Saved charts (1)")).to_be_visible()
    [kept] = p.saved_charts()
    assert kept["settings"]["options"]["dots"] == ["shop", "phone"]
    assert kept["settings"]["options"]["legend"] == {"phone": {"colour": "#aa3355", "name": "By phone"}}
    page.goto(f"{start}&chart={kept['id']}")
    page.reload()
    expect(legend).to_have_text(["channel = shop", "By phone"])
    expect(second).to_have_value("phone")
    assert page.evaluate(shade) == "#aa3355"

    # The standard look forgets them. Another column has other groups.
    page.get_by_role("button", name="Adjust").click()
    page.get_by_role("button", name="Back to the standard look").click()
    expect(legend).to_have_text(["channel = shop", "channel = phone"])
    named = page.locator("span", has_text=re.compile("^Colour$"))
    page.locator(".panel label").filter(has=named).locator("select").select_option("")
    expect(first).to_be_hidden()
    assert not problems


def test_a_dashboard_keeps_the_colours_of_its_charts(page, workbench, tmp_path):  # noqa: F811
    p = sales(tmp_path / "projects")
    drawn = p.chart("sales", "month", "orders", "channel", kind="gaps", options={"dots": ["web", "phone"]})
    from lowcodeml import dashboards

    dashboards.save_dashboard(p.store, "Board", charts=[{"table": "sales", "settings": drawn["settings"]}])
    page.goto(workbench)
    page.goto(f"{page.url.split('#')[0]}#/demo/explore?view=dashboards&board=Board")
    page.get_by_role("button", name="Full screen").click()  # there is no room for the form in a tile
    page.get_by_role("button", name="Adjust").click()
    with page.expect_response(re.compile("save_dashboard")):
        page.get_by_label("Colour of channel = web").evaluate(PAINT, "#118844")
    [one] = dashboards.saved_dashboard(p.store, "Board")["charts"]
    assert one["settings"]["options"] == {"dots": ["web", "phone"], "legend": {"web": {"colour": "#118844"}}}
