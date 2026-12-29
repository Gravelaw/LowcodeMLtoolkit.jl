"""The field "Kind of chart": small pictures with usual names, what each one explains, the keys, and small windows."""

import re
from pathlib import Path

import numpy as np
import polars as pl
import pytest

pytest.importorskip("playwright")
from playwright.sync_api import expect
from test_ui import page, workbench  # noqa: F401

import lowcodeml as lc
from lowcodeml.chartkinds import KINDS

AXE = Path(__file__).parent / "assets" / "axe.min.js"


@pytest.fixture
def maker(page, workbench, tmp_path):  # noqa: F811
    """Opens the chart builder with labels and a number, and returns the field and its list."""
    rng = np.random.default_rng(0)
    shops = {
        **{"region": rng.choice(["north", "south"], 90), "brand": rng.choice(["a", "b"], 90)},
        **{"shelf": rng.choice(["low", "high"], 90), "sales": rng.gamma(3, 9, 90).round(1)},
    }
    pl.DataFrame(shops).write_parquet(tmp_path / "t.parquet")
    lc.create(tmp_path / "projects" / "shops").add(tmp_path / "t.parquet")
    problems = []
    page.on("pageerror", lambda e: problems.append(str(e)))
    page.goto(workbench)

    def open_it(**size):
        if size:
            page.set_viewport_size(size)
        page.goto(f"{page.url.split('#')[0]}#/shops/explore?table=t&q=chart&across=region")
        field = page.get_by_role("button", name="Kind of chart: Bar chart")
        expect(field).to_be_visible()
        return field, page.get_by_role("group", name="Kind of chart", exact=True)

    yield open_it
    assert not problems


def test_each_picture_has_its_name_and_explains_itself(page, maker):  # noqa: F811
    field, menu = maker(width=1366, height=768)
    expect(field).to_have_accessible_description(KINDS["bars"].says)
    drawn = page.evaluate("import('/kind-pictures.js').then((m) => Object.keys(m.PICTURES))")
    assert set(drawn) == set(KINDS), "a new kind needs a small picture in ui/kind-pictures.js"

    field.click()
    tiles, card = menu.locator(".kind-tile"), menu.get_by_role("tooltip")
    expect(menu.get_by_role("button", name=re.compile(r"^Fits your columns \(\d+\)$"))).to_be_visible()
    pie = menu.locator('[data-kind="pie"]')
    pie.hover()
    expect(card).to_contain_text(f"Answers: {KINDS['pie'].question}")
    expect(card).to_contain_text(f"Needs {KINDS['pie'].needs}.")
    expect(pie).to_have_accessible_description(re.compile("A circle cut into shares"))
    # The explanation takes nothing away: it stands beside the pictures.
    at, sheet = card.bounding_box(), menu.locator(".kind-sheet").bounding_box()
    assert at["x"] >= sheet["x"] + sheet["width"]

    menu.get_by_role("button", name=f"All {len(KINDS)}").click()
    expect(tiles).to_have_count(len(KINDS))
    menu.locator('[data-kind="scatter"]').hover()
    expect(card).to_contain_text("Your columns don’t fit it")
    pie.click()
    expect(menu).to_be_hidden()
    expect(page.get_by_role("button", name="Kind of chart: Pie chart")).to_be_focused()
    expect(page.locator(".lead").first).to_contain_text("%")
    # The name that was chosen stands above the chart again.
    expect(page.locator(".says .called").first).to_have_text("Pie chart")
    page.get_by_role("link", name="Show as a bar chart").click()
    expect(field).to_be_visible()


def test_the_keys_reach_every_picture(page, maker):  # noqa: F811
    field, menu = maker(width=1366, height=768)
    field.focus()
    page.keyboard.press("Enter")
    chosen, card = menu.locator('[data-kind="bars"]'), menu.get_by_role("tooltip")
    expect(chosen).to_be_focused()
    expect(card).to_contain_text(KINDS["bars"].says)
    page.keyboard.press("End")
    expect(menu.locator(".kind-tile").last).to_be_focused()
    page.keyboard.press("Home")
    page.keyboard.press("ArrowRight")
    expect(menu.locator(".kind-tile").nth(1)).to_be_focused()
    page.keyboard.press("p")
    expect(menu.locator('[data-kind="pie"]')).to_be_focused()
    # The first Escape takes the explanation away, the second closes the list.
    page.keyboard.press("Escape")
    expect(card).to_be_hidden()
    expect(menu).to_be_visible()
    page.keyboard.press("Escape")
    expect(menu).to_be_hidden()
    expect(field).to_be_focused()

    page.keyboard.press("Enter")
    search = menu.get_by_role("searchbox", name="Find a kind of chart")
    search.fill("doughnut")
    expect(menu.get_by_role("status")).to_contain_text("1 kind found.")
    page.keyboard.press("Enter")
    expect(page.get_by_role("button", name="Kind of chart: Doughnut chart")).to_be_focused()


def test_a_kind_chosen_at_once_keeps_the_columns(page, maker):  # noqa: F811
    """The columns were just changed, and the server has not said yet what fits them."""
    field, menu = maker(width=1366, height=768)
    page.evaluate(
        "() => { const ask = window.fetch;"
        " window.fetch = async (...a) => { await new Promise((done) => setTimeout(done, 700)); return ask(...a); }; }"
    )
    across, colour = (
        page.locator(f'label.field:has(> span:text-is("{name}")) > select') for name in ("Across", "Colour")
    )
    colour.select_option("shelf")
    field.click()
    menu.get_by_role("button", name=f"All {len(KINDS)}").click()
    menu.locator('[data-kind="share"]').click()
    expect(page.get_by_role("button", name="Kind of chart: 100% stacked bar chart")).to_be_visible()
    expect(across).to_have_value("region")
    expect(colour).to_have_value("shelf")


def test_the_list_stays_open_when_the_page_is_drawn_again(page, maker):  # noqa: F811
    field, menu = maker(width=1366, height=768)
    field.click()
    expect(menu).to_be_visible()
    # As after a change to the project from elsewhere: the form is the same one, put into the page anew.
    page.evaluate("""() => new Promise((drawn) => {
      new MutationObserver(drawn).observe(document.getElementById("main"), { childList: true });
      dispatchEvent(new HashChangeEvent("hashchange"));
    })""")
    expect(menu).to_be_visible()
    menu.locator('[data-kind="pie"]').click()
    expect(page.get_by_role("button", name="Kind of chart: Pie chart")).to_be_visible()


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_the_pictures_fit_every_window(page, maker, theme):  # noqa: F811
    page.emulate_media(color_scheme=theme)
    for width, height in ((390, 844), (640, 800), (990, 700), (1280, 500), (2560, 1300)):
        field, menu = maker(width=width, height=height)
        field.click()
        phone = width < 700
        menu.get_by_role("button", name=f"All {len(KINDS)}").click()
        tile = menu.locator('[data-kind="pie"]')
        if phone:  # nothing to point with, so a button explains each one
            explain = menu.get_by_role("button", name="What is a Pie chart?")
            explain.click()
            expect(explain).to_have_attribute("aria-expanded", "true")
            expect(menu.get_by_text("A circle cut into shares")).to_be_visible()
            expect(menu.get_by_role("tooltip")).to_be_hidden()
        else:
            tile.hover()
            expect(menu.get_by_role("tooltip")).to_be_visible()
        for part in (menu.locator(".kind-sheet"), *([] if phone else [menu.get_by_role("tooltip")])):
            at = part.bounding_box()
            assert at["x"] >= 0 and at["x"] + at["width"] <= width, (width, at)
            assert at["y"] >= 0 and at["y"] + at["height"] <= height, (width, at)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), width
        assert menu.locator(".kind-tile span").evaluate_all(
            "(all) => all.every((n) => n.scrollWidth <= n.clientWidth + 1)"
        )
        page.evaluate(AXE.read_text(encoding="utf-8"))
        bad = page.evaluate("axe.run('.kind-menu')")["violations"]
        assert not bad, [(v["id"], v["nodes"][0]["html"][:200], v["nodes"][0]["failureSummary"]) for v in bad]
        page.keyboard.press("Escape")
        page.goto(f"{page.url.split('#')[0]}#/")
        # Until the other page is there, this one still stands with its list open, and the next click would close it.
        expect(field).to_have_count(0)
