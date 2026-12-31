"""Categories that a dictionary lists and no row has, in a real browser: the dialog, the Model page and a chart."""

import re

import numpy as np
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import report

pytest.importorskip("playwright")
from playwright.sync_api import expect
from test_ui import page, workbench  # noqa: F401

NAMES = ["None", "Low", "Mild", "Moderate", "Marked", "Severe", "Extreme"]


def stays(folder):
    rng = np.random.default_rng(1)
    level = rng.permutation(np.repeat([1, 3, 4, 6], [140, 200, 60, 40]))
    ward = np.where(np.arange(440) % 100 == 0, "Nroth", np.where(np.arange(440) % 3 == 0, "North", "South"))
    frame = pl.DataFrame({"severity": level, "ward": ward, "age": rng.integers(20, 85, 440)})
    frame = frame.with_columns(days=(2 + 1.4 * pl.col("severity") + pl.Series(rng.normal(size=440))).round(1))
    frame.write_csv(folder.parent / "stays.csv")
    p = lc.create(folder / "demo", task="regression")
    p.add(folder.parent / "stays.csv", "stays")
    p.roles("stays", days="target")
    return p


def opened(page, column):  # noqa: F811
    page.get_by_role("link", name=re.compile("^stays")).first.click()
    page.get_by_role("button", name=column, exact=True).click()
    page.get_by_role("button", name=f"What {column} means").click()
    return page.get_by_role("dialog", name=f"What {column} means")


@pytest.fixture
def problems(page):  # noqa: F811
    found = []
    page.on("console", lambda m: found.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: found.append(str(e)))
    yield found
    assert not found


def test_a_list_from_a_file_or_by_hand_never_moves_a_name(page, workbench, tmp_path, problems):  # noqa: F811
    p = stays(tmp_path / "projects")
    rows = [f"severity,{code},{name}\n" for code, name in enumerate(NAMES)]
    (tmp_path / "dictionary.csv").write_text("column,code,name\n" + "".join(rows), "utf-8")
    page.goto(workbench)
    page.get_by_role("link", name="demo").first.click()
    box = opened(page, "severity")
    for code, wrong in (
        ("1", "None"),
        ("3", "Low"),
        ("4", "Marked"),
    ):  # typed one after the other, so they slipped
        box.get_by_label(f"Name of {code}", exact=True).fill(wrong)
    box.get_by_role("radio", name=re.compile("^Steps")).check(force=True)
    box.get_by_role("button", name="Names from a file").click()
    box.get_by_label("File with names").set_input_files(tmp_path / "dictionary.csv")
    box.get_by_role("button", name="Compare").click()
    expect(box).to_contain_text("3 are not in the data and will be added: 0 None, 2 Mild, 5 Severe.")
    expect(box).to_contain_text("2 names differ from what is here.")
    differs = box.get_by_role("region", name="Names that differ")
    expect(differs.get_by_role("rowheader")).to_have_text(["1", "3"])
    page.mouse.move(0, 0)
    colour = "e => getComputedStyle(e).backgroundColor"
    head = differs.get_by_role("columnheader").first
    assert differs.evaluate(colour) == head.evaluate(colour)  # one background, no patches
    differs.get_by_label("Name for 3").select_option("mine")
    box.get_by_role("button", name="All from the file").click()
    expect(differs.get_by_label("Name for 3")).to_have_value("theirs")
    box.get_by_role("button", name="Use this list").click()
    expect(box).to_contain_text("7 categories, 3 of them not in the data.")
    for code, name in enumerate(NAMES):
        expect(box.get_by_label(f"Name of {code}", exact=True)).to_have_value(name)
    expect(box.get_by_label("When a model meets 0")).to_contain_text("Same as Low, the nearest step")
    expect(box.get_by_label("When a model meets 2")).to_contain_text("Between Low and Moderate")

    box.get_by_label("When a model meets 0").select_option("same:3")
    box.get_by_label("Why for 0").fill("Treated the same way")
    box.get_by_label("Who says so for 0").fill("Kim")
    box.get_by_role("button", name="Add a category").click()
    box.get_by_label("Code", exact=True).fill("4")
    box.get_by_role("button", name="Add it").click()
    expect(box.get_by_text("4 is in the list already.")).to_be_visible()
    box.get_by_label("Code", exact=True).fill("7")
    box.get_by_label("Name", exact=True).fill("Worst")
    box.get_by_label("Name", exact=True).press("Enter")  # belongs to this small form and saves nothing
    expect(box.get_by_label("Name of 7", exact=True)).to_have_value("Worst")
    box.get_by_label("7 counts as").select_option("off")
    expect(box.get_by_label("Name of 7", exact=True)).to_have_count(0)
    assert "codes" not in p.store.table_entry("stays")
    box.get_by_role("button", name="Save", exact=True).click()
    expect(page.get_by_text("Saved for severity")).to_be_visible()
    kept = p.names("stays")["codes"]["severity"]
    assert kept["names"] == {str(code): name for code, name in enumerate(NAMES)}
    assert kept["expected"] == {
        "0": {"do": "same", "like": "3", "why": "Treated the same way", "by": "Kim"},
    }


def test_a_pasted_list_and_a_value_outside_of_it(page, workbench, tmp_path, problems):  # noqa: F811
    p = stays(tmp_path / "projects")
    page.goto(workbench)
    page.get_by_role("link", name="demo").first.click()
    box = opened(page, "severity")
    box.get_by_role("button", name="Paste a list").click()
    box.get_by_label("One value with its name").fill("0 = None, 1 = Low, 2 = Mild\n3: Moderate\nnonsense")
    box.get_by_role("button", name="Compare").click()
    expect(box).to_contain_text("Not understood: nonsense.")
    expect(box).to_contain_text("It names 4 values. 2 are not in the data and will be added: 0 None, 2 Mild.")
    box.get_by_role("button", name="Use this list").click()
    expect(box.get_by_role("rowheader")).to_have_text(["0", "1", "2", "3", "4", "6"])
    box.get_by_role("button", name="Cancel").click()

    p.names(
        "stays",
        ward={"names": {"North": "North ward", "South": "South ward", "West": "West ward"}, "kind": "labels"},
    )
    page.reload()
    page.get_by_role("button", name="Clean this table").click()
    page.get_by_role("button", name=re.compile(r"^Found \(")).click()
    expect(page.get_by_text("They may be mistakes, or categories that the list lacks.")).to_be_visible()
    page.get_by_role("link", name="Back to stays").click()  # what was found is kept, until the list changes
    box = opened(page, "ward")
    expect(box).to_contain_text("1 value is not in the list, in 5 rows. That may be right or a mistake.")
    expect(box).to_contain_text("Not in the list. Close to North ward.")
    box.get_by_label("This list is complete").check()
    expect(box).to_contain_text("The list is complete, so they count as mistakes.")
    box.get_by_role("button", name="Save", exact=True).click()
    expect(page.get_by_text("Saved for ward")).to_be_visible()
    kept = p.names("stays")["codes"]["ward"]
    assert kept["complete"] and "Nroth" not in kept["names"] and "Nroth" not in kept.get("expected", {})
    page.get_by_role("button", name="Clean this table").click()
    page.get_by_role("button", name=re.compile(r"^Found \(")).click()
    expect(
        page.get_by_text("Somebody said that the list is complete, so these are mistakes.")
    ).to_be_visible()
    page.get_by_role("button", name=re.compile("^Fix: ward")).click()
    expect(page.get_by_text("Nroth becomes North")).to_be_visible()


def test_the_model_page_says_what_is_missing_and_tries_the_rule(page, workbench, tmp_path, problems):  # noqa: F811
    p = stays(tmp_path / "projects")
    p.names("stays", severity={"names": dict(enumerate(NAMES)), "kind": "steps"})
    p.split("stays", folds=3)
    p.train("linear")
    page.goto(workbench)
    page.get_by_role("link", name="demo").first.click()
    page.get_by_role("link", name="Model", exact=True).click()
    expect(
        page.get_by_text(
            "severity: 3 of 7 categories have no training rows. They follow a rule: None, Mild, Severe."
        )
    ).to_be_visible()
    there = page.get_by_role("region", name="Categories without training rows")
    expect(there).to_contain_text("answered as between Low and Moderate")
    page.get_by_role("button", name="Try it on a known step").click()
    expect(
        page.get_by_role("region", name="Steps of severity left out").get_by_role("rowheader")
    ).to_have_text(["Low", "Moderate", "Marked", "Extreme"])


def test_a_chart_shows_them_when_asked_and_a_report_always(page, workbench, tmp_path, problems):  # noqa: F811
    p = stays(tmp_path / "projects")
    p.names("stays", severity={"names": dict(enumerate(NAMES)), "kind": "steps"})
    page.goto(workbench)
    page.get_by_role("link", name="demo").first.click()
    page.get_by_role("link", name=re.compile("^stays")).first.click()
    page.get_by_role("link", name="Explore", exact=True).click()
    page.goto(f"{page.url.partition('?')[0]}?table=stays&q=chart")
    page.locator("label").filter(has_text=re.compile("^Across")).locator("select").select_option("severity")
    drawn = page.locator(".chart-box svg").first
    expect(drawn).to_contain_text("Moderate")
    expect(drawn).not_to_contain_text("Mild")
    page.get_by_role("button", name="Add to report", exact=True).first.click()
    expect(page.get_by_text("Added to the report.")).to_be_visible()
    page.get_by_text("Options", exact=True).click()
    page.get_by_label("Show categories without rows").check()
    expect(page.locator(".chart-box svg").first).to_contain_text("Mild")
    expect(page.get_by_text("Without rows: None, Mild, Severe.")).to_be_visible()
    page.get_by_role("link", name=re.compile("^Report")).first.click()
    expect(page.locator("main svg, main img").first).to_be_visible()
    [kept] = report.findings(p.store)
    assert "Mild" in str(kept) and kept["chart"]["options"] == {"without_rows": True, "order": "size"}
