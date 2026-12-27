"""Split windows, low windows and large monitors: what fits, what stands beside what, and that nothing typed is lost."""

import re

import numpy as np
import polars as pl
import pytest
from playwright.sync_api import expect
from test_ui import page, workbench  # noqa: F401

import lowcodeml as lc

# In one go, because the menu is drawn again whenever something in the project changes.
REACHED = """() => {
    const last = document.querySelector("#top .tail > :last-child");
    last.scrollIntoView({ block: "nearest" });
    return scrollY === 0 && last.getBoundingClientRect().bottom <= innerHeight;
}"""
TABLES = 16  # so many that the menu gets a search field


@pytest.fixture
def clinic(page, workbench, csv, tmp_path):  # noqa: F811
    p = lc.create(tmp_path / "projects" / "clinic", task="classification")
    p.add(csv)
    rng = np.random.default_rng(0)
    wide = pl.DataFrame({f"measurement_{i}": rng.normal(size=60).round(2) for i in range(8)})
    wide.write_csv(tmp_path / "wide.csv")
    for i in range(TABLES - 1):
        p.add(tmp_path / "wide.csv", name=f"visits_of_ward_{i}")
    p.roles("people", left="target", id="id", branch="ignore", day="ignore")
    p.split("people", folds=3)
    p.train("logistic")
    charts = [p.chart("people", c) for c in ("city", "age", "income", "branch")]
    p.save_dashboard("Ward", charts)
    page.goto(workbench)
    expect(page.get_by_role("link", name="clinic").first).to_be_visible()
    return workbench.split("#")[0] + "#/clinic"


def resize(page, width, height=900):  # noqa: F811
    page.set_viewport_size({"width": width, "height": height})
    page.evaluate("() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)))")


def left_of(page, selector):  # noqa: F811
    return page.locator(selector).first.evaluate("(n) => n.getBoundingClientRect().left")


def test_no_page_is_wider_than_a_split_window_or_a_large_monitor(clinic, page):  # noqa: F811
    problems = []
    page.on("pageerror", lambda e: problems.append(str(e)))
    for view in ("data?table=people", "data?view=combine", "data?table=people&view=clean", "data?view=sql", "explore", "explore?q=chart", "explore?view=dashboards", "model?run=0001", "model?view=network", "deploy", "report"):  # fmt: skip
        resize(page, 1366)
        page.goto(f"{clinic}/{view}")
        expect(page.locator("#main h1")).to_be_visible()
        for width, height in ((640, 950), (683, 325), (853, 1300), (960, 430), (990, 980), (1110, 700), (1280, 500), (2560, 1300), (3440, 1300)):  # fmt: skip
            resize(page, width, height)
            fits = "document.scrollingElement.scrollWidth <= document.documentElement.clientWidth"
            assert page.evaluate(fits), (view, width)
            if height >= 480:  # the last button of the menu can be reached without scrolling the page
                assert page.evaluate(REACHED), (view, width, height)
    assert not problems


def test_in_a_split_window_the_menu_is_at_the_side_and_opens_over_the_page(clinic, page):  # noqa: F811
    top = page.locator("#top")
    resize(page, 1366)
    page.goto(f"{clinic}/data?table=people")
    expect(page.get_by_role("button", name="Fold the menu")).to_be_visible()

    # Narrower, the words stand below the icons and the page has nearly the whole window.
    resize(page, 990)
    opener = page.get_by_role("button", name="Open the menu")
    expect(opener).to_be_visible()
    expect(top.get_by_text("Explore", exact=True)).to_be_visible()
    assert (top.evaluate("(n) => n.offsetWidth"), left_of(page, "#main")) == (64, 64)
    page.get_by_role("button", name="Tables", exact=True).click()
    page.locator("#tables").get_by_role("searchbox").fill("ward_14")
    page.locator("#tables").get_by_role("link", name="visits_of_ward_14").click()
    expect(page.get_by_role("heading", name="visits_of_ward_14", level=1)).to_be_visible()

    # Opened, it lies over the page. Escape, a click beside it and a link close it.
    opener.click()
    assert (top.evaluate("(n) => n.offsetWidth"), left_of(page, "#main")) == (240, 64)
    page.keyboard.press("Escape")
    expect(opener).to_be_focused()
    page.keyboard.press("Control+b")
    page.mouse.click(700, 700)
    expect(opener).to_be_visible()
    # The keyboard goes past its end to the page: the menu makes room for what has the focus.
    opener.click()
    top.locator(".tail > :last-child").focus()
    page.keyboard.press("Tab")
    assert page.evaluate("document.activeElement.closest('#main') !== null")
    expect(opener).to_be_visible()
    opener.click()
    top.get_by_role("link", name="Model").click()
    expect(page.get_by_role("heading", name="Model", level=1)).to_be_visible()
    expect(opener).to_be_visible()

    # What was chosen for a wide window is not touched by any of this, in both ways.
    resize(page, 1366)
    fold = page.get_by_role("button", name="Fold the menu")
    fold.click()
    resize(page, 990)
    opener.click()
    resize(page, 1366)
    expect(opener).to_be_visible()

    # Below 640 pixels the pages stand in a bar at the top.
    resize(page, 600)
    assert left_of(page, "#main") == 0
    expect(opener).to_be_hidden()


def test_the_columns_of_a_table_stay_in_sight_in_a_split_window(clinic, page):  # noqa: F811
    """In half of a large window nothing has to be moved sideways to see the last number."""
    page.goto(f"{clinic}/data?table=visits_of_ward_0")
    expect(page.locator("#main td .plot").first).to_be_visible()
    grid = page.get_by_role("region", name="Columns of visits_of_ward_0")
    for width in (990, 1366):
        resize(page, width, 980)
        assert grid.evaluate("(n) => n.scrollWidth <= n.clientWidth"), width


def test_what_stands_beside_what_follows_the_room_of_the_page(clinic, page):  # noqa: F811
    page.goto(f"{clinic}/model?run=0001")
    expect(page.get_by_role("heading", name=re.compile("^Run 0001"))).to_be_visible()

    def beside():
        return left_of(page, ".says") > left_of(page, ".split > .panel") + 200

    for width, expected in ((1366, True), (990, True), (853, True), (700, False), (390, False)):
        resize(page, width)
        assert beside() is expected, width
    # A wide menu takes room from the page, so the same window has less of it.
    resize(page, 1110)
    assert beside()
    page.get_by_role("separator", name="Width of the menu").press("End")
    assert not beside()

    page.goto(f"{clinic}/explore?view=dashboards")
    page.get_by_role("link", name="Ward").or_(page.get_by_role("heading", name="Ward")).first.wait_for()
    tiles = page.locator(".dashboard")
    expect(tiles.locator(".plot").first).to_be_visible()
    columns = "(n) => getComputedStyle(n).gridTemplateColumns.split(' ').length"
    for width, expected in ((600, 1), (990, 2), (2560, 3)):
        resize(page, width)
        assert tiles.evaluate(columns) == expected, width


def test_nothing_filled_in_is_lost_while_the_window_changes(clinic, page):  # noqa: F811
    def there_and_back():
        for width, height in ((990, 980), (640, 950), (390, 800), (1280, 500), (2560, 1300), (1366, 860)):
            resize(page, width, height)

    page.goto(f"{clinic}/data?view=sql")
    query = page.locator("textarea").first
    query.fill("SELECT age FROM people WHERE age > 40")
    there_and_back()
    expect(query).to_have_value("SELECT age FROM people WHERE age > 40")

    page.goto(f"{clinic}/data?table=people&view=clean")
    page.get_by_label("Tick city", exact=True).check()
    page.locator(".panel").get_by_role("button", name="Replace values…").click()
    value = page.locator(".panel form").get_by_role("textbox").filter(visible=True).first
    value.fill("Oslo")
    there_and_back()
    expect(value).to_have_value("Oslo")
    expect(value).to_be_visible()

    page.goto(f"{clinic}/explore?q=chart&across=age")
    plot = page.locator("#main svg.plot").first
    expect(plot).to_be_visible()
    for width in (2560, 990, 640):
        resize(page, width)
        # Drawn anew for its room: one unit of the drawing is one pixel, so its words keep their size.
        page.wait_for_function(
            "() => { const p = document.querySelector('#main svg.plot'); return Math.abs(p.viewBox.baseVal.width - p.clientWidth) < 17; }"
        )


def test_the_drawing_of_a_network_keeps_its_room(clinic, page):  # noqa: F811
    """Wide side panes, set on a large monitor, give way on a smaller one and are back on the large one."""
    resize(page, 2560, 1300)
    page.goto(f"{clinic}/model?view=network")
    page.get_by_role("link", name="Simple", exact=True).click()
    drawing, blocks = page.locator(".net-canvas"), page.locator(".net-list")
    expect(page.locator(".net-state")).to_be_visible()
    for name in ("Width of the blocks", "Width of the settings"):
        page.get_by_role("separator", name=name).press("End")
    wide = blocks.evaluate("(n) => n.offsetWidth")
    assert wide == 400
    for width in (1920, 1366, 1280, 1240, 1180, 1110, 1000, 990, 700):
        resize(page, width)
        assert drawing.evaluate("(n) => n.clientWidth") >= 340, width
        fits = "document.scrollingElement.scrollWidth <= document.documentElement.clientWidth"
        assert page.evaluate(fits), width
    resize(page, 2560, 1300)
    assert blocks.evaluate("(n) => n.offsetWidth") == wide


def test_a_long_name_in_a_chart_title_breaks(page, workbench, tmp_path):  # noqa: F811
    long = "concentration_of_the_first_marker_in_blood_after_two_hours"
    p = lc.create(tmp_path / "projects" / "long", task="classification")
    pl.DataFrame({long: [float(i % 7) for i in range(40)]}).write_csv(tmp_path / "long.csv")
    p.add(tmp_path / "long.csv", name="blood")
    p.save_dashboard("Ward", [p.chart("blood", long)])
    page.goto(workbench)
    home = workbench.split("#")[0] + "#/long"
    for view in ("explore?view=dashboards", f"explore?q=chart&across={long}"):
        resize(page, 1366)
        page.goto(f"{home}/{view}")
        if "dashboards" in view:
            page.get_by_role("link", name="Ward").or_(
                page.get_by_role("heading", name="Ward")
            ).first.wait_for()
        expect(page.locator("#main svg.plot").first).to_be_visible()
        for width in (640, 480, 390):
            resize(page, width)
            fits = "document.scrollingElement.scrollWidth <= document.documentElement.clientWidth"
            assert page.evaluate(fits), (view, width)


def test_a_query_typed_before_the_page_is_ready_is_kept(clinic, page):  # noqa: F811
    held = []
    page.route("**/actions/query_words", held.append)
    page.goto(f"{clinic}/data?view=sql")
    query = page.get_by_label("Query", exact=True)
    expect(query).to_have_value(re.compile("^SELECT"))
    query.fill("SELECT age FROM people WHERE age > 40")
    page.wait_for_timeout(100)
    assert len(held) == 1
    held[0].continue_()
    expect(page.get_by_role("region", name="Result of the query")).to_be_visible()
    expect(query).to_have_value("SELECT age FROM people WHERE age > 40")


def test_what_a_difference_between_runs_means_is_in_sight(clinic, page, tmp_path):  # noqa: F811
    lc.open(tmp_path / "projects" / "clinic").train("baseline")
    page.goto(f"{clinic}/model?run=0001")
    runs = page.get_by_role("region", name="Runs", exact=True)
    words = runs.get_by_text(re.compile("^(could be chance|clearly worse|clearly better)$"))
    expect(words).to_have_count(1)
    expect(
        runs.get_by_role("columnheader", name="Favourite")
    ).to_be_visible()  # a sign with words for screen readers
    for width in (1440, 1366, 1280, 1180, 1110, 990, 700):
        resize(page, width)
        ends = [n.evaluate("(n) => n.getBoundingClientRect().right") for n in (words, runs)]
        assert ends[0] <= ends[1], width
