"""Parts of a page that fold, and long pages: one control everywhere, and a bar that stays at the top."""

from __future__ import annotations

import re

import pytest

pytest.importorskip("playwright")
from playwright.sync_api import expect
from test_groups_ui import group, machines, says, shown  # noqa: F401
from test_ui import page, workbench  # noqa: F401


@pytest.fixture
def long(shown):  # noqa: F811
    group(shown, "machine", first=True)
    group(shown, "temperature")
    says(shown, re.compile("240 rows of log become"))
    return shown


def fold(page, name, does="Fold"):  # noqa: F811
    return page.get_by_role("button", name=re.compile(f"^{does} {name}"))


def test_a_part_folds_to_one_line_that_says_what_is_in_it(long):
    line = long.locator("section > header", has_text="How to summarize log")
    title = line.get_by_role("heading")
    ways = long.get_by_role("table", name="How to summarize log")
    expect(fold(long, "How to summarize")).to_have_attribute("aria-expanded", "true")
    # The arrow stands before the heading, for eyes and for the keyboard.
    arrow = fold(long, "How to summarize").bounding_box()
    assert arrow["x"] + arrow["width"] <= title.bounding_box()["x"]
    assert min(arrow["width"], arrow["height"]) >= 24

    title.click()  # the whole line folds
    expect(ways).to_be_hidden()
    expect(fold(long, "How to summarize", "Open")).to_have_attribute("aria-expanded", "false")
    expect(line.locator(".chosen")).to_have_text("speed average")
    fold(long, "How to summarize", "Open").press("Enter")
    expect(ways).to_be_visible()
    expect(line.locator(".chosen")).to_be_hidden()

    # A button on the line keeps its own click.
    long.get_by_role("button", name="New column from an equation…").click()
    long.keyboard.press("Escape")
    expect(long.get_by_role("region", name="Preview of the result")).to_be_visible()

    # The heading changes with the choices, and the part stays folded, also on the next visit.
    long.get_by_label("Width of the ranges of temperature").fill("20")
    long.keyboard.press("Tab")
    fold(long, "One row for each").click()
    groups = long.locator("section > header", has_text="One row for each")
    expect(groups.locator(".chosen")).to_have_text("machine · temperature each 20")
    long.reload()
    group(long, "machine", first=True)  # the first question is another part, and never folded with it
    expect(fold(long, "One row for each", "Open")).to_be_visible()
    expect(long.get_by_role("table", name="What one row stands for")).to_be_hidden()


def test_the_bar_leads_to_the_parts_and_folds_all(long):
    long.set_viewport_size({"width": 1366, "height": 700})
    bar = long.get_by_role("navigation", name="Parts of this answer")
    result = long.get_by_role("region", name="Preview of the result")
    bar.get_by_role("button", name="Result").click()
    expect(result).to_be_in_viewport()
    expect(bar).to_be_in_viewport(ratio=1)

    bar.get_by_role("button", name="Fold all").click()
    expect(result).to_be_hidden()
    expect(long.locator("section > header > .folder[aria-expanded=true]:visible")).to_have_count(0)
    says(long, re.compile("240 rows of log become"))  # what is not folded is never hidden
    bar.get_by_role("button", name="Result").click()  # a link opens its part
    expect(result).to_be_visible()
    expect(bar.get_by_role("button", name="Fold all")).to_be_visible()
    bar.get_by_role("button", name="Fold all").click()
    bar.get_by_role("button", name="Open all").click()
    expect(result).to_be_visible()
    expect(long.get_by_role("table", name="What one row stands for")).to_be_visible()


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_choices_and_result_stand_beside_each_other_where_there_is_room(long, theme):
    long.evaluate("(t) => (document.documentElement.dataset.theme = t)", theme)
    choices = long.locator("section", has_text="How to summarize log").last
    result = long.locator("section", has=long.get_by_role("heading", name="The result")).last
    for width in (390, 640, 990, 1366, 1920, 2560):
        long.set_viewport_size({"width": width, "height": 800})
        left, right = choices.bounding_box(), result.bounding_box()
        if width >= 1920:
            assert right["x"] >= left["x"] + left["width"]
            long.mouse.move(left["x"] + 200, 500)
            long.mouse.wheel(0, 2000)
            expect(long.get_by_role("heading", name="The result")).to_be_in_viewport()
            long.mouse.wheel(0, -4000)
        else:
            assert right["y"] >= left["y"] + left["height"]
            # What comes out is told between the first choice and the others, not below them all.
            groups = long.get_by_role("table", name="What one row stands for").bounding_box()
            told = long.locator(".lead").first.bounding_box()
            assert groups["y"] + groups["height"] <= told["y"] <= told["y"] + told["height"] <= left["y"]
        assert long.evaluate("document.documentElement.scrollWidth <= innerWidth"), width


def test_the_overview_has_the_bar_too(shown):  # noqa: F811
    shown.get_by_role("navigation").get_by_role("link", name="Explore").first.click()
    bar = shown.get_by_role("navigation", name="Parts of this answer")
    bar.get_by_role("button", name="Fold all").click()
    line = shown.locator("section > header", has=shown.get_by_role("heading", name="Columns", exact=True))
    expect(line.locator(".chosen")).to_have_text("4 columns")
    bar.get_by_role("button", name="Columns").click()
    expect(shown.get_by_role("grid", name="Columns of log")).to_be_visible()
