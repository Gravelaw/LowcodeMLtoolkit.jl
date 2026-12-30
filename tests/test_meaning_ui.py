"""Saying what the values of a column mean, and models that follow it, in a real browser."""

import re

import polars as pl
import pytest

import lowcodeml as lc

pytest.importorskip("playwright")
from playwright.sync_api import expect
from test_ui import page, workbench  # noqa: F401


def pain(folder):
    levels, n = ["low", "high", "medium"], 240
    frame = pl.DataFrame(
        {
            "level": [levels[i % 3] for i in range(n)],
            "severity": [[1, 3, 2][i % 3] for i in range(n)],
            "age": [20 + (i * 7) % 60 for i in range(n)],
            "days": [[1.0, 9.0, 5.0][i % 3] + (i % 7) / 10 for i in range(n)],
        }
    )
    frame.write_csv(folder.parent / "visits.csv")
    p = lc.create(folder / "demo", task="regression")
    p.add(folder.parent / "visits.csv", "visits")
    p.roles("visits", days="target")
    p.split("visits")
    return p


def test_words_get_an_order_and_codes_another_one(page, workbench, tmp_path):  # noqa: F811
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    p = pain(tmp_path / "projects")
    page.goto(workbench)
    page.get_by_role("link", name="demo").first.click()
    page.get_by_role("link", name=re.compile("^visits")).first.click()
    page.get_by_role("button", name="level", exact=True).click()
    page.get_by_role("button", name="What level means").click()
    box = page.get_by_role("dialog", name="What level means")
    expect(box).to_contain_text("This is a suggestion from the values")
    expect(box.get_by_role("radio", name=re.compile("^Steps"))).to_be_checked()
    expect(box.get_by_role("rowheader")).to_have_text(["low", "medium", "high"])
    expect(box.get_by_role("radio", name=re.compile("^Amounts"))).to_have_count(0)
    box.get_by_role("button", name="Save", exact=True).click()
    expect(page.get_by_text("Saved for level")).to_be_visible()
    assert p.names("visits")["codes"]["level"]["order"] == ["low", "medium", "high"]
    drawn = page.get_by_role("main").locator("svg", has_text="medium").first
    expect(drawn).to_have_text(re.compile("low.*medium.*high", re.DOTALL))

    page.get_by_role("button", name="severity", exact=True).click()
    page.get_by_role("button", name="What severity means").click()
    box = page.get_by_role("dialog", name="What severity means")
    for code, name in (("1", "mild"), ("3", "moderate"), ("2", "severe")):
        box.get_by_label(f"Name of {code}", exact=True).fill(name)
    box.get_by_role("button", name="Move moderate up").click()
    expect(box.get_by_role("rowheader")).to_have_text(["1", "3", "2"])
    expect(box.get_by_role("button", name="Move moderate up")).to_be_focused()
    box.get_by_role("button", name="Save", exact=True).click()
    expect(page.get_by_text("Saved for severity")).to_be_visible()
    assert p.names("visits")["codes"]["severity"]["order"] == ["1", "3", "2"]

    page.get_by_role("button", name="What severity means").click()
    box.get_by_text("More", exact=True).click()
    box.get_by_label("In the middle").select_option("moderate")
    box.get_by_label("Compared with").select_option("mild")
    box.get_by_role("button", name="Save", exact=True).click()
    expect(box).to_have_count(0)
    assert [p.names("visits")["codes"]["severity"][k] for k in ("middle", "compared")] == ["3", "1"]

    page.get_by_role("button", name="What severity means").click()
    box.get_by_label("2 counts as").select_option("refused")
    expect(box).to_contain_text("Left out as blanks: 67 refused.")
    box.get_by_role("button", name="Save", exact=True).click()
    expect(box).to_have_count(0)
    assert p.names("visits")["codes"]["severity"]["reasons"] == {"2": "refused"}
    assert p.frame("visits")["severity"].null_count() == 67
    expect(page.get_by_text("severe: refused")).to_be_visible()  # beside the chart of the column
    assert not problems


def test_a_model_follows_the_meaning_until_one_run_says_otherwise(page, workbench, tmp_path):  # noqa: F811
    p = pain(tmp_path / "projects")
    p.names("visits", severity={"kind": "steps", "order": [1, 3, 2]})
    page.goto(workbench)
    page.get_by_role("link", name="demo").first.click()
    page.get_by_role("link", name="Model", exact=True).click()
    page.get_by_text("What columns mean").click()
    expect(page.get_by_role("combobox", name="severity")).to_have_value("steps")
    page.get_by_role("combobox", name="severity").select_option("place")
    page.get_by_role("button", name="Train", exact=True).click()
    page.wait_for_url(re.compile("run="))
    assert p.runs()[-1]["spec"]["prep"]["columns"] == {
        "severity": {"meaning": "steps", "order": ["1", "3", "2"], "steps": "place", "expected": {}}
    }
    expect(page.get_by_role("combobox", name="severity")).to_have_value("place")  # the form keeps it
