"""Short ways by keyboard: a list of columns is one stop of the Tab key, and the arrow keys move inside it."""

import re
from pathlib import Path

import numpy as np
import polars as pl
import pytest
from playwright.sync_api import expect
from test_ui import page, workbench  # noqa: F401

import lowcodeml as lc

AXE = (Path(__file__).parent / "assets" / "axe.min.js").read_text("utf-8")
MOST = 10  # presses of the Tab key from one part of a task to the next
HERE = """() => {
    const n = document.activeElement, ids = (n.getAttribute('aria-describedby') ?? '').split(' ').filter(Boolean);
    return {
        name: n.getAttribute('aria-label') ?? (n.closest('label') ?? n).textContent, value: n.value ?? null,
        about: ids.map((id) => document.getElementById(id).textContent).join('; '),
    };
}"""


def here(page):  # noqa: F811
    return page.evaluate(HERE)


def press(page, *keys):  # noqa: F811
    for key in keys:
        page.keyboard.press(key)
    return here(page)["name"]


def tabs_to(page, reached):  # noqa: F811
    """How often the Tab key is pressed until `reached` (JavaScript about `at`, the control with the focus) holds."""
    for n in range(1, MOST + 1):
        page.keyboard.press("Tab")
        if page.evaluate(f"(() => {{ const at = document.activeElement; return Boolean({reached}); }})()"):
            return n
    raise AssertionError(f"not after {MOST} presses, but at {here(page)}")


@pytest.fixture
def opened(page, workbench, tmp_path):  # noqa: F811
    """Open a table with so many columns: whether somebody left, a city, codes, a text and numbers."""

    def opened(columns):
        draw, rows = np.random.default_rng(3), 240
        data = {
            "left": draw.choice(["yes", "no"], rows),
            "city": draw.choice(["Oslo", "Rome", "Lima"], rows),
            "code": draw.integers(1, 4, rows),
        }
        for i in range(columns - len(data)):
            data[f"n{chr(97 + i // 26)}{chr(97 + i % 26)}"] = draw.normal(size=rows).round(2)
        p = lc.create(tmp_path / "projects" / "demo", task="classification")
        pl.DataFrame(data).write_csv(tmp_path / "people.csv")
        p.add(tmp_path / "people.csv")
        page.goto(workbench)
        page.get_by_role("link", name="demo").first.click()
        expect(page.get_by_role("grid", name="Columns of people")).to_be_visible()
        expect(page.locator(".measuring")).to_have_text("")
        return page

    return opened


@pytest.mark.parametrize("columns", [12, 200])
def test_a_first_model_takes_few_presses(opened, columns):
    page = opened(columns)  # noqa: F811
    title = page.get_by_role("heading", level=1)

    title.focus()
    tabs_to(page, "at.textContent === 'Skip to the columns'")
    assert press(page, "Enter") == "left"
    assert here(page)["about"] == f"used as: Input (automatic), 1 of {columns}"
    assert press(page, "ArrowRight", "ArrowRight") == "left is used as"
    press(page, "Enter")  # opens the list, and Enter takes what was gone to
    page.keyboard.type("Target")
    press(page, "Enter")
    expect(page.get_by_label("left is used as", exact=True)).to_have_value("target")
    expect(page.locator(".savebar")).to_be_visible()

    tabs_to(page, "at.closest('.savebar') && at.matches('.main')")
    press(page, "Enter")
    expect(page.locator("main .next a")).to_be_focused()
    expect(page.locator("main .next a")).to_have_text("Set test rows aside")

    press(page, "Enter")
    expect(page.get_by_role("heading", level=1, name="Model")).to_be_focused()
    tabs_to(page, "at.closest('.next')")
    press(page, "Enter")
    expect(page.get_by_role("button", name="Set aside", exact=True)).to_be_focused()
    press(page, "Enter")
    train = page.get_by_role("button", name="Train", exact=True)
    expect(train).to_be_focused()

    page.locator("summary", has_text="Inputs:").focus()
    press(page, "Enter")
    tabs_to(page, "at.closest('[role=grid]')")
    tabs_to(page, "at.matches('.panel form .go > .main')")
    press(page, "Enter")
    expect(page.locator("[data-run]").first).to_be_visible()


@pytest.mark.parametrize("columns", [12, 200])
def test_the_dialog_for_the_target_takes_few_presses(opened, columns):
    page = opened(columns)  # noqa: F811
    page.get_by_role("link", name="Choose what to predict").press("Enter")
    dialog = page.get_by_role("dialog")
    expect(dialog.get_by_text("different values").first).to_be_visible()
    dialog.locator("[aria-current=step]").focus()
    tabs_to(page, "at.closest('[role=grid]')")
    assert press(page, "c") == "city"
    assert press(page, "Home") == "left"
    assert not dialog.get_by_label("left", exact=True).is_checked()  # going past it chooses nothing
    press(page, "Space")
    expect(dialog.get_by_label("left", exact=True)).to_be_checked()
    tabs_to(page, "at.textContent === 'Next'")
    press(page, "Enter")

    inputs = dialog.get_by_role("grid", name="Columns to learn from")
    expect(inputs).to_be_visible()
    tabs_to(page, "at.closest('[role=grid]')")
    assert press(page, "ArrowDown") == "code"
    press(page, "Enter")
    expect(inputs.get_by_label("code", exact=True)).not_to_be_checked()
    assert here(page)["about"].endswith(f"2 of {columns - 1}")
    tabs_to(page, "at.textContent === 'Next'")
    press(page, "Enter")
    aside = dialog.get_by_role("button", name="Set aside")
    expect(aside).to_be_visible()
    tabs_to(page, "at.textContent === 'Set aside'")
    press(page, "Enter")
    expect(page.locator("main .next a")).to_be_focused()
    expect(page.locator("main .next a")).to_have_text("Train a model")


def test_the_arrow_keys_move_inside_a_list_of_columns(opened):
    page = opened(12)  # noqa: F811
    grid = page.get_by_role("grid", name="Columns of people")
    stops = "all => all.filter((n) => n.tabIndex === 0).map((n) => n.textContent)"
    assert grid.locator("button, input, select").evaluate_all(stops) == ["left"]
    use = page.get_by_label("left is used as", exact=True)
    grid.get_by_role("button", name="left", exact=True).focus()

    assert press(page, "ArrowRight", "ArrowRight") == "left is used as"
    assert press(page, "ArrowDown") == "city is used as"
    assert press(page, "End") == "nai is used as"
    assert press(page, "ArrowDown") == "nai is used as"
    assert press(page, "PageUp") == "city is used as"
    assert press(page, "c", "o") == "code is used as"  # letters go to a name and choose nothing
    assert press(page, "Home") == "left is used as"
    assert press(page, "ArrowUp") == "Column"  # the headings that sort are one line above
    assert press(page, "ArrowDown") == "left is used as"
    assert page.locator(".savebar").count() == 0 and use.input_value() == ""
    assert "Up and Down for columns" in page.locator(".keys:visible").inner_text()

    assert press(page, "ArrowDown", "Tab") == "Height of Columns of people"
    assert page.locator(".keys:visible").count() == 0
    assert press(page, "Shift+Tab") == "city is used as"  # the same place again
    assert press(page, "ArrowLeft", "ArrowLeft", "ArrowLeft") == "Select city"
    press(page, "Space")
    expect(page.get_by_text("1 selected")).to_be_visible()
    page.keyboard.press("ArrowRight")
    press(page, "Enter")  # opens the picture of the column, which is reached with the next Tab
    expect(page.get_by_role("button", name="Clean city")).to_be_visible()
    assert press(page, "Tab") == "Clean city"

    first = page.get_by_label("naa is used as", exact=True)
    first.select_option("ignore")
    first.focus()
    assert here(page)["about"] == "changed, not saved, 4 of 12"
    page.keyboard.press("Control+s")  # from the list: the focus stays there
    expect(page.locator(".savebar")).to_have_count(0)
    expect(first).to_be_focused()

    page.evaluate(AXE)
    where = "{include: ['main']}"
    found = page.evaluate(f"axe.run({where}, {{resultTypes: ['violations']}})")
    assert [v["id"] for v in found["violations"]] == []


def test_a_text_field_in_a_list_keeps_its_keys(opened):
    page = opened(12)  # noqa: F811
    page.get_by_role("button", name="code", exact=True).click()
    page.get_by_role("button", name=re.compile("Name the codes of code")).click()
    fields = page.get_by_role("grid", name="Codes of code").get_by_role("textbox")
    fields.first.focus()
    page.keyboard.type("north")  # writing opens it
    page.keyboard.press("ArrowLeft")
    page.keyboard.type("-")
    expect(fields.first).to_have_value("nort-h")
    page.keyboard.press("ArrowDown")
    expect(fields.nth(1)).to_be_focused()
    page.keyboard.type("east")
    page.keyboard.press("Enter")  # keeps it
    page.keyboard.type("ern")
    page.keyboard.press("Escape")  # brings back what stood there, and leaves the field, not the dialog
    expect(fields.nth(1)).to_have_value("east")
    expect(page.get_by_role("dialog")).to_be_visible()
    page.keyboard.press("ArrowUp")
    expect(fields.first).to_be_focused()
    fields.nth(2).click()
    page.keyboard.type("south")
    page.keyboard.press("Home")
    page.keyboard.type("the ")
    expect(fields.nth(2)).to_have_value("the south")


def test_the_mouse_works_as_before(opened):
    page = opened(200)  # noqa: F811
    page.get_by_label("Select city", exact=True).click()
    page.get_by_label("Select naa", exact=True).click(modifiers=["Shift"])
    expect(page.get_by_text("3 selected")).to_be_visible()
    page.get_by_role("columnheader", name="Column").get_by_role("button").click()
    first = page.get_by_role("grid", name="Columns of people").get_by_role("rowheader").first
    expect(first).to_contain_text("city")
    assert page.locator(".keys:visible").count() == 0  # words about keys are for the keyboard


def test_a_line_that_the_keys_lead_to_is_in_sight(opened):
    page = opened(200)  # noqa: F811
    page.get_by_role("grid", name="Columns of people").get_by_role("button", name="left", exact=True).focus()
    clear = """() => {
        const at = document.activeElement.getBoundingClientRect(), box = document.activeElement.closest('.scroll');
        const head = box.querySelector('thead').getBoundingClientRect(), keys = box.querySelector('.keys').getBoundingClientRect();
        return at.top >= head.bottom && at.bottom <= keys.top;
    }"""
    for key in [
        "PageDown",
        "PageDown",
        "PageDown",
        "PageUp",
        "PageUp",
        "End",
        "ArrowUp",
        "PageUp",
        "PageUp",
        "Home",
    ]:
        press(page, key)
        assert page.evaluate(clear), f"after {key}: {here(page)}"


def test_a_click_below_a_list_does_not_miss(opened):
    page = opened(12)  # noqa: F811
    page.get_by_role("button", name="code", exact=True).click()
    page.get_by_role("button", name=re.compile("Name the codes of code")).click()
    dialog = page.get_by_role("dialog")
    fields, cancel = dialog.get_by_role("textbox"), dialog.get_by_role("button", name="Cancel")
    for by_mouse in (True, False):
        fields.first.click() if by_mouse else fields.nth(1).press("ArrowUp")
        page.keyboard.type("n")
        before = cancel.bounding_box()
        page.mouse.move(before["x"] + 5, before["y"] + before["height"] * 0.9)
        page.mouse.down()
        assert cancel.bounding_box() == before
        page.mouse.move(5, 5)  # let go elsewhere: this was no click
        page.mouse.up()


def test_the_focus_is_not_hidden_on_a_small_screen(opened):
    page = opened(12)  # noqa: F811
    page.set_viewport_size({"width": 680, "height": 430})  # a window at 200%
    page.get_by_role("button", name="Clean this table").click()
    expect(page.get_by_role("heading", level=1, name="Clean people")).to_be_visible()
    expect(page.get_by_role("button", name="Tick all shown")).to_be_visible()
    page.get_by_role("grid", name="Columns of people").get_by_role("button", name="left", exact=True).focus()
    in_sight = """() => {
        const n = document.activeElement, at = n.getBoundingClientRect();
        return n.contains(document.elementFromPoint(at.left + at.width / 2, at.top + at.height / 2));
    }"""
    for key in ["ArrowDown"] * 11 + ["ArrowLeft"] + ["ArrowUp"] * 11:
        press(page, key)
        page.wait_for_function(
            in_sight
        )  # when a measurement ends, the list is drawn again: one frame later it is right


@pytest.mark.parametrize("place", [5, 16])
def test_the_focus_stays_in_sight_when_the_measuring_ends(page, workbench, tmp_path, place):  # noqa: F811
    """Then the list is drawn again. Its box begins at the top, and the control with the focus lay outside of it."""
    draw = np.random.default_rng(3)
    columns = {f"n{chr(97 + i)}": draw.normal(size=240).round(2) for i in range(12)}
    lc.create(tmp_path / "projects" / "demo", task="classification")
    pl.DataFrame(columns).write_csv(tmp_path / "people.csv")
    lc.open(tmp_path / "projects" / "demo").add(tmp_path / "people.csv")
    page.set_viewport_size({"width": 680, "height": 430})  # a window at 200%
    page.goto(workbench)
    expect(page.get_by_role("link", name="demo").first).to_be_visible()
    page.evaluate("location.hash = '#/demo/data?table=people&view=clean'")  # so that nothing is measured yet
    grid = page.get_by_role("grid", name="Columns of people")
    grid.get_by_role("button", name="na", exact=True).focus()
    for key in (["ArrowDown"] * 11 + ["ArrowLeft"] + ["ArrowUp"] * 11)[: place + 1]:
        press(page, key)
    expect(page.get_by_role("button", name=re.compile(r"^Found \(\d"))).to_be_visible()
    page.wait_for_function("""() => {
        const n = document.activeElement, at = n.getBoundingClientRect();
        return n.closest("[role=grid]") && n.contains(document.elementFromPoint(at.left + at.width / 2, at.top + at.height / 2));
    }""")


def test_the_types_of_a_file_are_one_stop_before_it_is_added(page, workbench, tmp_path):  # noqa: F811
    lc.create(tmp_path / "projects" / "demo", task="classification")
    names = ["id", "day", "weight", *(f"x{i}" for i in range(9))]
    rows = [",".join(names), *(",".join([str(i), f"2024-01-{i + 1:02}", *["1.5"] * 10]) for i in range(20))]
    (tmp_path / "patients.csv").write_text("\n".join(rows))
    page.goto(workbench)
    page.get_by_role("link", name="demo").first.click()
    page.get_by_role("button", name="Add data").first.click()
    dialog = page.get_by_role("dialog", name="Add data")
    page.set_input_files("input[type=file]", tmp_path / "patients.csv")
    kinds = dialog.locator(".kinds")
    expect(kinds.locator("select")).to_have_count(12)
    expect(kinds.locator("select[tabindex='-1']")).to_have_count(11)  # one is left for the Tab key
    dialog.get_by_label("Type of id").focus()
    before = [n.input_value() for n in kinds.locator("select").all()]
    assert press(page, "ArrowRight") == "Type of day"
    assert press(page, "ArrowRight", "ArrowLeft") == "Type of day"
    assert press(page, "End") == "Type of x8"
    assert press(page, "Home", "w") == "Type of weight"
    assert [n.input_value() for n in kinds.locator("select").all()] == before  # going past changes nothing
    expect(dialog.locator(".keys.on")).to_contain_text("Left and Right for columns, letters for a name")
    page.keyboard.press("Tab")
    assert not page.evaluate("Boolean(document.activeElement.closest('.kinds'))")
    page.keyboard.press("Shift+Tab")
    assert here(page)["name"] == "Type of weight"
    dialog.get_by_label("Type of weight").select_option("text")
    expect(dialog.locator(".kinds .changed")).to_have_count(1)
    expect(dialog.get_by_label("Type of weight")).to_be_focused()  # drawn again
    assert press(page, "ArrowLeft") == "Type of day"


@pytest.mark.parametrize(("width", "height"), [(390, 800), (640, 800), (990, 800), (1280, 500), (2560, 1300)])
def test_the_keys_work_in_any_window(opened, width, height):
    page = opened(12)  # noqa: F811
    page.set_viewport_size({"width": width, "height": height})
    title, menu = page.get_by_role("heading", level=1), page.get_by_role("button", name="Fold the menu")
    if 640 <= width < 1100:
        page.get_by_role("button", name="Open the menu").click()
        expect(menu).to_be_visible()
    title.focus()
    tabs_to(page, "at.textContent === 'Skip to the columns'")
    assert press(page, "Enter") == "left"
    if 640 <= width < 1100:
        expect(menu).to_have_count(0)  # it lay over the page
    in_sight = """() => {
        const n = document.activeElement, at = n.getBoundingClientRect();
        return n.contains(document.elementFromPoint(at.left + at.width / 2, at.top + at.height / 2));
    }"""
    for key in ["ArrowDown"] * 11 + ["ArrowRight"] * 2 + ["ArrowUp"] * 11 + ["End", "ArrowLeft", "Home"]:
        press(page, key)
        page.wait_for_function(in_sight)
    assert here(page)["name"] == "Type of left"
    page.keyboard.press("Tab")
    assert not page.evaluate("Boolean(document.activeElement.closest('[role=grid]'))")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
