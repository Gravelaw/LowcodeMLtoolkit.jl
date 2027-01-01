"""A map on borders that somebody brought, and notes on charts, as a person uses them in the browser."""

import json
import re

import polars as pl
import pytest
from playwright.sync_api import expect
from test_borders import borders_file, patients
from test_charts import show, strict  # noqa: F401  fixtures
from test_ui import page, take_kind, workbench  # noqa: F401  fixtures

import lowcodeml as lc
from lowcodeml.report import entries


@pytest.fixture
def atlas(page, workbench, tmp_path):  # noqa: F811
    """A project with one table of patients in eight counties, open on the page of a chart, and the file of borders."""
    p = lc.create(tmp_path / "projects" / "atlas", task="analysis")
    patients().write_parquet(tmp_path / "patients.parquet")
    p.add(tmp_path / "patients.parquet", "patients")
    page.goto(workbench)
    page.goto(f"{workbench.split('#')[0]}#/atlas/explore?table=patients&q=chart")
    expect(page.get_by_role("button", name=re.compile("^Kind of chart: "))).to_be_visible()
    return p, borders_file(tmp_path)


def field(page, label):  # noqa: F811
    return page.locator(f'label.field:has(> span:text-is("{label}")) > :nth-child(2)').first


def told(page):  # noqa: F811
    """What a screen reader is told about the chart."""
    return page.locator('.chart-box .unseen[role="status"]').first


def note(page, text, mark, way=None, first=None, last=None):  # noqa: F811
    """Writes a note through Adjust."""
    box = page.locator(".chart-box")
    if not box.locator("fieldset.notes").is_visible():
        box.get_by_role("button", name="Adjust").click()
    form = box.locator("fieldset.notes")
    field(form, "Note").fill(text)
    if way:
        field(form, "Where").select_option(way)
        for name, value in (("From", first), ("To", last)):
            here = field(form, name)
            here.select_option(value) if here.evaluate("n => n.tagName") == "SELECT" else here.fill(value)
    else:
        field(form, "Mark").select_option(mark)
    form.get_by_role("button", name="Add note").click()
    return box


def drawn(page):  # noqa: F811
    return page.locator(".chart-box svg.plot").first


def test_a_map_from_the_file_to_the_dashboard(page, atlas):  # noqa: F811
    p, file = atlas
    take_kind(page, "map")
    expect(page.get_by_role("heading", name="A map needs borders")).to_be_visible()
    page.get_by_role("button", name="Add borders").last.click()
    field(page, "File").set_input_files(file)
    expect(field(page.locator("dialog"), "Name")).to_have_value("counties")
    page.get_by_role("button", name="Add", exact=True).click()
    expect(page.get_by_text("counties has 9 places.")).to_be_visible()
    # An average is proposed, never a total.
    expect(field(page, "Summary")).to_have_value("mean")
    # One shape for each step, and one for the places without a value.
    expect(drawn(page).locator("path.land")).to_have_count(6)
    places = "document.querySelector('.chart-box svg.plot').plot.made.targets.map((t) => t.tip)"
    tips = page.evaluate(places)
    assert len(tips) == 9 and sorted(t for t in tips if "no value" in t) == [
        "Rogaland\nno value",
        "Vestland\nno value",
    ]
    expect(page.locator(".with-numbers table").last).to_contain_text("Oslo")
    expect(page.locator("main")).to_contain_text("Rogalnd")
    # The keys go from place to place, from the highest value down.
    page.locator(".chart-box [role=application]").focus()
    page.keyboard.press("ArrowRight")
    expect(told(page)).to_contain_text("Nordland")
    page.keyboard.press("End")
    expect(told(page)).to_contain_text("no value")

    # A note at a place, kept with the chart and shown on the dashboard. It says so when its place is gone.
    note(page, "A new ward since May", "Oslo")
    expect(drawn(page).locator(".note")).to_contain_text("A new ward")
    page.locator(".chart-box [role=application]").focus()
    page.keyboard.press("n")
    expect(told(page)).to_contain_text("Note 1 of 1: A new ward since May, at Oslo")
    page.get_by_role("button", name="Save this chart").click()
    field(page.locator("dialog"), "Name").fill("Stays")
    page.locator("dialog").get_by_role("button", name="Save", exact=True).click()
    expect(page.get_by_text("Saved. It is under")).to_be_visible()
    (kept,) = p.saved_charts()
    assert kept["settings"]["notes"] == [{"text": "A new ward since May", "mark": "Oslo"}]
    assert kept["settings"]["options"]["borders"] == "counties"

    # The sentence below the chart, which comes a moment later, has such a button too.
    page.locator(".chart-tools").get_by_role("button", name="Add to report").click()
    expect(page.get_by_text("Added to the report.").first).to_be_visible()
    entry = entries(p.store)[-1]
    assert "A new ward since May" in entry["image"] and 'fill-rule="evenodd"' in entry["image"]
    assert "at Oslo" in entry["note"]

    # Saved again, the chart comes back with its borders and its note.
    # Over another page, or what follows is still pressed on the chart from before.
    page.goto(f"{page.url.split('#')[0]}#/atlas/report")
    expect(page.get_by_role("heading", name="Report", exact=True, level=1)).to_be_visible()
    page.goto(f"{page.url.split('#')[0]}#/atlas/explore?table=patients&chart={kept['id']}")
    expect(drawn(page).locator(".note")).to_contain_text("A new ward")
    expect(field(page, "Borders")).to_have_value("counties")

    page.get_by_role("button", name="Delete these").click()
    page.locator("dialog").get_by_role("button", name="Delete", exact=True).click()
    expect(page.get_by_role("heading", name="A map needs borders")).to_be_visible()


def test_a_change_has_one_colour_for_each_sign(page, atlas, tmp_path):  # noqa: F811
    p, file = atlas
    p.add_borders(file)
    pl.DataFrame(
        {"county": ["Oslo", "Agder", "Troms", "Viken"], "change": [-8.0, -1.0, 0.5, 6.0]}
    ).write_parquet(tmp_path / "c.parquet")
    p.add(tmp_path / "c.parquet", "c")
    kept = p.save_chart("c", p.chart("c", "county", "change", kind="map", summary="mean"))
    page.goto(f"{page.url.split('#')[0]}#/atlas/explore?table=c&chart={kept['id']}")
    fills = drawn(page).locator("path.land:not(.empty)")
    expect(fills).to_have_count(4)
    # Found and read in one go: the chart may be drawn again in between, and a shape that is gone has no colour.
    styles = page.wait_for_function(
        """() => {
            const all = [...document.querySelectorAll(".chart-box svg.plot path.land:not(.empty)")];
            return all.length === 4 && all.map((n) => [getComputedStyle(n).fill, getComputedStyle(n).fillOpacity]);
        }"""
    ).json_value()
    assert len({colour for colour, _ in styles}) == 2 and len({str(s) for s in styles}) == 4


def test_a_map_of_many_places_has_a_short_table_with_a_way_to_all_rows(page, atlas, tmp_path):  # noqa: F811
    p, _ = atlas
    places = [
        {
            "type": "Feature",
            "properties": {"name": f"Place {i}"},
            "geometry": {
                "type": "Polygon",
                "coordinates": [[[x, y], [x + 1, y], [x + 1, y + 1], [x, y + 1], [x, y]]],
            },
        }
        for i in range(150)
        for x, y in [(i % 15, 40 + i // 15)]
    ]
    file = tmp_path / "many.geojson"
    file.write_text(json.dumps({"type": "FeatureCollection", "features": places}))
    p.add_borders(file)
    pl.DataFrame({"place": [f"Place {i}" for i in range(150)], "rate": range(150)}).write_parquet(
        tmp_path / "many.parquet"
    )
    p.add(tmp_path / "many.parquet", "many")
    kept = p.save_chart("many", p.chart("many", "place", "rate", kind="map", summary="mean"))
    page.goto(f"{page.url.split('#')[0]}#/atlas/explore?table=many&chart={kept['id']}")
    numbers = page.locator(".with-numbers table").last
    expect(numbers.locator("tbody tr")).to_have_count(101)
    expect(numbers).to_contain_text("The first 100 of 150 rows.")
    expect(numbers.locator("tbody tr").first).to_contain_text("Place 149")
    # A heading sorts all rows, not only those that are drawn.
    numbers.get_by_role("button", name="Average of rate").click()
    expect(numbers.locator("tbody tr").first).to_contain_text("Place 0")
    numbers.get_by_role("button", name="Show all").click()
    expect(numbers.locator("tbody tr")).to_have_count(150)
    expect(numbers.locator("tbody tr").first).to_contain_text("Place 0")


def test_notes_on_a_line_move_with_zoom_and_say_when_their_day_is_gone(page, atlas):  # noqa: F811
    expect(drawn(page)).to_be_visible()
    panel = note(page, "Strike", None, way="x_to", first="2024-03-01", last="2024-05-01")
    expect(drawn(page).locator(".span")).to_have_count(1)
    wide = drawn(page).locator(".span").bounding_box()["width"]
    panel.get_by_label("Horizontal axis from").select_option(label="2024-03-01")
    page.wait_for_timeout(200)
    assert drawn(page).locator(".span").bounding_box()["width"] > wide * 1.1
    page.get_by_role("button", name=re.compile("^Reset zoom")).click()
    # Other rows: the days of the note are gone, and the chart says so.
    page.get_by_role("button", name="Remove the note Strike").click()
    expect(drawn(page).locator(".note")).to_have_count(0)

    note(
        page, "x" * 150, None, way="x_to", first="2024-06-01", last="2024-07-01"
    )  # an address without a space stays inside its box
    inside = """(g) => { const box = g.querySelector("rect").getBoundingClientRect();
        return [...g.querySelectorAll("text, tspan")].every((t) => t.getBoundingClientRect().right <= box.right + 1); }"""
    assert drawn(page).locator(".note").first.evaluate(inside)


def test_notes_and_maps_on_a_dashboard(page, atlas):  # noqa: F811
    p, file = atlas
    p.add_borders(file)
    there = {"text": "New ward", "mark": "Oslo"}
    asked = {"kind": "map", "across": "county", "up": "stay", "summary": "mean", "notes": [there]}
    p.save_dashboard("Wards", [{"table": "patients", "settings": asked}])
    page.goto(f"{page.url.split('#')[0]}#/atlas/explore?view=dashboards&board=Wards")
    expect(drawn(page).locator(".note")).to_contain_text("New ward")
    expect(page.locator(".with-numbers")).to_have_count(0)  # no room for the table; it is behind "Table"
    # On its own tile there is no room to write one; over the whole screen there is.
    page.get_by_role("button", name="Full screen").click()
    note(page, "Closed in June", "Troms")
    expect(drawn(page).locator(".note")).to_have_count(2)
    page.keyboard.press("Escape")
    page.wait_for_timeout(300)
    page.reload()
    expect(drawn(page).locator(".note")).to_have_count(2)

    # The same tile in the form that made it, and back.
    page.get_by_role("button", name=re.compile("^More for chart 1")).click()
    page.get_by_role("button", name="Edit", exact=True).click()
    expect(field(page, "Borders")).to_have_value("counties")
    expect(drawn(page).locator(".note")).to_have_count(2)
    page.locator(".chart-box").get_by_role("button", name="Adjust").click()
    page.get_by_role("button", name="Remove the note New ward").click()
    page.get_by_role("button", name="Update on the dashboard").click()
    expect(page.get_by_role("heading", name="Wards")).to_be_visible()
    expect(drawn(page).locator(".note")).to_have_count(1)
    expect(drawn(page).locator(".note")).to_contain_text("Closed in June")
