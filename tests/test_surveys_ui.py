"""The Explore page: raters and instruments, surveys, a trend over time, layers, and blanks filled several times."""

import re

import numpy as np
import polars as pl
import pytest
from playwright.sync_api import expect
from test_more_groups_ui import choose
from test_ui import page, workbench  # noqa: F401  fixtures

import lowcodeml as lc

GRADES = np.array(["mild", "middling", "severe", "grave"])


@pytest.fixture
def clinic(page, workbench, tmp_path):  # noqa: F811
    rng, n = np.random.default_rng(6), 480
    grade = rng.integers(0, 4, n)
    second, third = (np.clip(grade + rng.choice([-1, 0, 0, 0, 1], n), 0, 3) for _ in range(2))
    pressure, village = rng.normal(130, 15, n), rng.integers(0, 24, n)
    arm, site = rng.choice(["new", "old"], n), rng.choice(["Bern", "Oslo", "Rome"], n)
    age = np.where(rng.random(n) < 0.2, np.nan, rng.normal(50, 10, n))
    frame = {
        "case": np.arange(n) + 9000,
        "reader_one": GRADES[grade],
        "reader_two": GRADES[second],
        "reader_three": GRADES[third],
        "cuff": pressure,
        "wrist": pressure + 4 + rng.normal(0, 6, n),
        "region": np.where(village < 8, "north", np.where(village < 16, "middle", "south")),
        "village": village,
        "stands_for": np.where(village < 8, 40, 10) * rng.uniform(0.8, 1.2, n),
        "smokes": np.where(rng.random(n) < 0.2 + 0.3 * (village < 8), "yes", "no"),
        "arm": arm,
        "site": site,
        "healed": np.where(rng.random(n) < 0.3 + 0.25 * (arm == "new") + 0.2 * (site == "Rome"), "yes", "no"),
        "age": pl.Series(age).fill_nan(None),
        "day": pl.date_range(pl.date(2024, 1, 1), pl.date(2025, 4, 24), eager=True),
        "sold": 100 + 0.05 * np.arange(n) + 6 * np.sin(2 * np.pi * np.arange(n) / 7) + rng.normal(0, 4, n),
    }
    p = lc.create(tmp_path / "projects" / "clinic", task="analysis")
    pl.DataFrame(frame).write_parquet(tmp_path / "cases.parquet")
    p.add(tmp_path / "cases.parquet", "cases")
    p.roles("cases", case="id")
    base = workbench.split("#")[0]
    page.goto(workbench)

    def go(question: str):
        page.goto(f"{base}#/clinic/explore?table=cases&q={question}")
        expect(page.get_by_role("button", name=re.compile("^Question: "))).to_be_visible()

    return p, go


def ask(page, words):  # noqa: F811
    page.get_by_role("button", name="Answer", exact=True).click()
    expect(page.locator(".says .lead")).to_contain_text(words)


def pick(page, group, *names):  # noqa: F811
    boxes = page.get_by_role("group", name=group)
    for name in names:
        boxes.get_by_role("checkbox", name=name, exact=True).check()


def test_raters_with_grades_in_an_order(page, clinic):  # noqa: F811
    p, go = clinic
    go("agree")
    ask(page, "Both raters gave")  # the first two readers are proposed
    expect(page.get_by_role("heading", name="Labels of reader_one and reader_two")).to_be_visible()
    choose(page, "If two labels differ", "linear")
    choose(page, "Lowest step", "mild")
    for place, step in enumerate(("middling", "severe", "grave")):
        page.get_by_role("combobox", name="The next step", exact=True).nth(place).select_option(step)
    ask(page, "Labels that are close count in part.")
    pick(page, "Raters or instruments", "reader_three")
    expect(page.get_by_label("If two labels differ")).to_be_hidden()  # weights are for two raters
    ask(page, "All 3 raters gave")
    expect(page.locator(".says").first).to_contain_text("reader_two and reader_three")
    assert [one["method"].split(" ")[0] for one in p.test_log()] == ["Cohen's", "Cohen's", "Fleiss'"]


def test_two_instruments(page, clinic):  # noqa: F811
    _, go = clinic
    go("agree")
    boxes = page.get_by_role("group", name="Raters or instruments")
    for name in ("reader_one", "reader_two"):
        boxes.get_by_role("checkbox", name=name, exact=True).uncheck()
    pick(page, "Raters or instruments", "cuff", "wrist")
    ask(page, "cuff gives on average")
    expect(page.get_by_role("heading", name="cuff minus wrist, by the size of the value")).to_be_visible()
    expect(page.locator(".says").first).to_contain_text("The correlation is", use_inner_text=False)
    page.get_by_role("button", name="Add to report").first.click()


def test_a_survey(page, clinic):  # noqa: F811
    p, go = clinic
    go("survey")
    choose(page, "Outcome", "smokes")
    expect(page.get_by_role("combobox", name="Share of", exact=True)).to_have_value("true")
    choose(page, "Weights", "stands_for")
    choose(page, "Layers", "region")
    choose(page, "First units drawn", "village")
    ask(page, "Without weights it would be")
    choose(page, "Compare", "by")
    choose(page, "Groups of", "arm")
    ask(page, "Among all that the sample stands for, the share of 'yes' is")
    choose(page, "Compare", "factors")
    pick(page, "Factors", "arm", "cuff")
    ask(page, "Each row shows one factor with the others held equal")
    assert p.test_log()[0]["variables"]["units"] == "village"


def test_a_layer_with_one_unit_offers_to_join_it(page, clinic):  # noqa: F811
    p, go = clinic
    p.steps("cases", [{"op": "filter", "formula": 'region != "north" or village == 3'}])
    go("survey")
    choose(page, "Weights", "stands_for")
    choose(page, "Layers", "region")
    choose(page, "First units drawn", "village")
    page.get_by_role("button", name="Answer", exact=True).click()
    expect(page.get_by_text("have a single village: north")).to_be_visible()
    page.get_by_role("checkbox", name="Join layers with a single unit").check()
    ask(page, "Among all that the sample stands for")
    expect(page.locator(".says").first).to_contain_text("The layer with a single village was joined")


def test_a_trend_from_the_page_of_seasons(page, clinic):  # noqa: F811
    p, go = clinic
    go("pattern")
    choose(page, "Number", "sold")
    page.get_by_role("link", name="Is this trend more than chance?").click()
    expect(page.get_by_role("combobox", name="Number", exact=True)).to_have_value("sold")
    ask(page, "sold rises over time")
    expect(page.locator(".says").first).to_contain_text("The season is still in the values shown here")
    assert p.test_log()[0]["asked"]["settings"]["every"] == "day"


def test_layers_and_filled_blanks(page, clinic):  # noqa: F811
    p, go = clinic
    go("relate")
    choose(page, "First", "arm")
    choose(page, "Second", "healed")
    page.get_by_text("Options", exact=True).click()
    choose(page, "Inside each", "site")
    page.get_by_role("button", name="Test", exact=True).click()
    expect(page.locator(".says .lead")).to_contain_text("Inside the same site, the odds of 'yes'")
    expect(page.locator(".says").first).to_contain_text("All layers together")
    go("regression")
    choose(page, "Outcome", "healed")
    pick(page, "Factors", "arm", "age")
    page.get_by_text("Options", exact=True).click()
    page.get_by_role("checkbox", name="Fill blanks in the factors 20 times").check()
    page.get_by_role("button", name="Estimate", exact=True).click()
    expect(page.locator(".says .lead")).to_contain_text("Blanks were filled 20 times")
    assert [one["asked"]["test"] for one in p.test_log()] == ["relate_categories", "regression"]
