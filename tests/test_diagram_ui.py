"""The diagram of Combine tables: its height, and the note beside each added table."""

import re

import polars as pl
import pytest
from playwright.sync_api import expect
from test_ui import page, workbench  # noqa: F401

import lowcodeml as lc


@pytest.fixture
def trial(tmp_path):
    p = lc.create(tmp_path / "projects" / "trial")
    ids = [f"p{i:03}" for i in range(40)]
    tables = {
        "patients": {"patient_id": ids, "age": [30 + i for i in range(40)]},
        "visits": {"patient_id": [*ids[:30], *ids[:9]], "pulse": [60 + i for i in range(39)]},
        **{f"lab_{n}": {"patient_id": ids, f"value_{n}": [i * 1.5 for i in range(40)]} for n in "abcdefghij"},
    }
    for name, columns in tables.items():
        pl.DataFrame(columns).write_csv(tmp_path / f"{name}.csv")
        p.add(tmp_path / f"{name}.csv")
    return p


def opened(page, workbench, wide=1366, high=900):  # noqa: F811
    page.set_viewport_size({"width": wide, "height": high})
    # A second time in the same tab reloads the page, and that can overtake the next address.
    if page.url == "about:blank":
        page.goto(workbench)
    page.goto(f"{workbench.split('#')[0]}#/trial/data?view=combine&table=patients")


def add(page, *names):  # noqa: F811
    for name in names:
        page.get_by_role("checkbox", name=re.compile(f"^{name} ")).check()
    expect(page.locator(".link-note")).to_have_count(page.locator(".table-box").count() - 1)
    expect(page.locator(".link-note.waiting")).to_have_count(0)


def note(page, name):  # noqa: F811
    return page.get_by_role("group", name=f"About {name}", exact=True)


def height(page):  # noqa: F811
    return page.locator(".sideways-board").evaluate("(n) => n.offsetHeight")


def test_the_diagram_keeps_its_height(page, workbench, trial):  # noqa: F811
    opened(page, workbench)
    add(page, "visits")
    assert height(page) <= 450
    add(page, "lab_a", "lab_b", "lab_c")
    five = height(page)
    assert abs(five - 450) <= 2  # half of the window
    below = "document.querySelector('.sideways-board').closest('section').offsetHeight"
    section = page.evaluate(below)
    add(page, *[f"lab_{n}" for n in "defghij"])
    assert (height(page), page.evaluate(below)) == (five, section)
    expect(page.locator('[data-box="lab_j"]')).to_be_in_viewport()  # the added table came into sight
    expect(note(page, "lab_j")).to_be_in_viewport()

    edge = page.get_by_role("separator", name="Height of the diagram")
    for _ in range(3):
        edge.press("ArrowUp")
    mine = height(page)
    assert mine < five
    page.get_by_role("checkbox", name=re.compile("^lab_j ")).uncheck()
    add(page, "lab_j")
    assert height(page) == mine


def test_a_note_says_what_is_wrong_and_leads_to_the_step(page, workbench, trial):  # noqa: F811
    problems = []
    page.on("pageerror", lambda e: problems.append(str(e)))
    opened(page, workbench)
    add(page, "visits", "lab_a")
    expect(page.locator(".lead")).to_contain_text("1 table needs a look.")
    visits, lab = note(page, "visits"), note(page, "lab_a")
    expect(visits).to_contain_text("9 patients have two rows")
    expect(visits.get_by_role("group", name="Rows that find a match")).to_have_text(
        re.compile("patients.*75%.*visits.*100%", re.DOTALL)
    )
    expect(lab).to_contain_text("One row per patient")
    expect(lab).not_to_have_class(re.compile("warn"))
    expect(visits).to_have_class(re.compile("warn"))

    # What stands below follows the chosen note, by keys alone.
    expect(page.get_by_role("heading", name="Columns to add from lab_a")).to_be_visible()
    visits.get_by_role("button", name="9 patients have two rows").press("Enter")
    expect(page.get_by_role("heading", name="How to summarize visits")).to_be_visible()
    expect(visits.get_by_role("button", name="9 patients have two rows")).to_be_focused()
    details = visits.get_by_role("button", name=re.compile("^Details of visits"))
    expect(details).to_have_attribute("aria-expanded", "false")
    details.press("Enter")
    expect(visits.get_by_role("button", name="Hide details of visits")).to_be_focused()
    expect(
        visits.get_by_role("figure", name="How many rows of patients and visits find a match")
    ).to_be_visible()
    expect(visits).to_contain_text("p000")  # an example of an ID with several rows
    expect(visits).to_contain_text("Only in patients: p030")
    expect(visits.get_by_role("button", name="Rows of patients without a match…")).to_be_visible()
    visits.get_by_role("button", name="Choose which row counts: visits").first.press("Enter")
    expect(page.get_by_role("radio", name=re.compile("^Summarize them"))).to_be_focused()
    assert not problems


def test_in_a_narrow_window_the_note_stands_under_its_table(page, workbench, trial):  # noqa: F811
    for wide, under in ((1366, False), (390, True)):
        opened(page, workbench, wide)
        add(page, "visits")
        table, box = page.locator('[data-box="visits"]').bounding_box(), note(page, "visits").bounding_box()
        assert (box["y"] >= table["y"] + table["height"]) == under
        assert (box["x"] >= table["x"] + table["width"]) != under
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.reload()
