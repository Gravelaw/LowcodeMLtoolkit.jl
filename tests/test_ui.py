"""One walk through the workbench in a real browser: import, test, split, train, final score, report.

Without a browser this test is skipped. Install one with `uv run playwright install chromium`, or name
one in LOWCODEML_TEST_BROWSER. CI sets LOWCODEML_NEED_BROWSER, so there it cannot be skipped by mistake.
"""

import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import time

import numpy as np
import polars as pl
import pytest
from conftest import PATIENCE, people, until
from playwright.sync_api import Error, expect, sync_playwright
from test_directions import sales
from test_fill import filled_study
from test_forecasting import REAL_TIMES, bursts, readings, shops
from test_forecasting import start as start_forecast
from test_known_ahead import promotions
from test_late import customers, in_use
from test_multiclass import medals, start
from test_outcomes import cities
from test_parts import flights
from test_parts import patients as ward
from test_patterns import shoppers
from test_pieces import makers
from test_prep import shop
from test_scores import amounts
from test_survival import patients
from test_target import amounts as long_tail
from test_trust import rare
from test_visits import trial
from test_weights import drawn, population
from test_whole_rows import islands

import lowcodeml as lc
from lowcodeml import dashboards, store_files
from lowcodeml.training import get_run

expect.set_options(timeout=PATIENCE * 1000)


@pytest.fixture
def page():
    with sync_playwright() as p:
        try:
            browser = p.chromium.launch(executable_path=os.environ.get("LOWCODEML_TEST_BROWSER"))
        except Error as error:
            if os.environ.get("LOWCODEML_NEED_BROWSER"):
                raise
            pytest.skip(f"no browser: {str(error).splitlines()[0]}")
        page = browser.new_page(viewport={"width": 1360, "height": 860})
        page.set_default_timeout(PATIENCE * 1000)
        yield page
        browser.close()


@pytest.fixture
def workbench(tmp_path):
    """The address of a running workbench with no projects."""
    folder = tmp_path / "projects"
    folder.mkdir()
    command = [sys.executable, "-m", "lowcodeml.cli", "ui", str(folder), "--port", "0", "--no-browser"]
    process = subprocess.Popen(command, stdout=subprocess.PIPE, text=True)
    for line in process.stdout:
        if found := re.search(r"http\S+token=\S+", line):
            yield found[0]
            break
    process.terminate()
    process.wait(PATIENCE)


def step(page, title):
    """Open a step of the row above a table. Only the one that is still to do is open by itself."""
    head = page.locator(".step-row > button").filter(has_text=title)
    if head.get_attribute("aria-expanded") == "false":
        head.click()


def take(page, legend, name):
    """Open the choice in the left panel and take one of its cards."""
    page.get_by_role("button", name=re.compile(f"^{legend}: ")).click()
    page.get_by_role("group", name=legend, exact=True).get_by_role("button", name=name).first.click()


def summarize(page, column, *names):
    """Open the menu of a column in the list of summaries and choose some."""
    page.get_by_role("button", name=f"Add a summary of {column}", exact=True).click()
    menu = page.get_by_role("dialog", name=f"Summaries of {column}", exact=True)
    for name in names:
        menu.get_by_role("button", name=name, exact=True).click()
    page.keyboard.press("Escape")


def take_kind(page, kind):
    """Choose a kind of chart, whether the columns fit it or not."""
    page.get_by_role("button", name=re.compile("^Kind of chart: ")).click()
    page.get_by_role("button", name=re.compile(r"^All \d+$")).click()
    page.locator(f'.kind-tile[data-kind="{kind}"]').click()


def test_from_a_file_to_a_tested_model(page, workbench, csv):
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))

    def click(name):
        page.get_by_role("button", name=name, exact=True).first.click()

    def field(label):
        return page.locator(f'label.field:has(> span:text-is("{label}")) > :nth-child(2)').first

    def go(name):
        page.get_by_role("navigation").get_by_role("link", name=name).click()

    page.goto(workbench)
    click("New project…")
    field("Name").fill("demo")
    field("What do you want to do?").select_option("classification")
    click("Create project")

    click("Add data…")
    page.set_input_files("input[type=file]", csv)
    click("Add table")
    page.get_by_label("left is used as", exact=True).select_option("target")
    page.get_by_label("id is used as", exact=True).select_option("id")
    page.locator(".savebar").get_by_role("button", name="Save").click()
    expect(page.locator(".savebar")).to_have_count(0)

    go("Explore")
    page.get_by_role("link", name="Is a difference real?").click()
    field("Number").select_option("income")
    click("Test")
    expect(page.locator(".lead")).to_contain_text("left = no averages")
    click("Add to report")

    take(page, "Question", "Make a chart")
    take_kind(page, "together")
    expect(page.get_by_role("figure", name="Correlation clustermap")).to_contain_text("income")
    field("Look for").select_option("strength")
    expect(page.get_by_role("figure", name="Correlation clustermap")).to_contain_text("city")
    take_kind(page, "groups")
    field("Across").select_option("city")
    expect(page.get_by_role("figure", name="Group clustermap of city")).to_contain_text("Rome")

    go("Model")
    click("Set aside")
    expect(page.get_by_text("80 test rows, locked")).to_be_visible()
    click("Train")
    expect(page.get_by_role("heading", name="Run 0001")).to_be_visible()
    expect(page.get_by_role("figure", name="How each column pushes predictions")).to_be_visible()
    expect(page.get_by_role("region", name="Importance by column")).to_contain_text("income")
    field("Show").select_option("map")
    expect(page.get_by_role("figure", name="Rows with the same reasons")).to_be_visible()
    field("Show").select_option("dots")
    click("Show the largest errors")
    page.get_by_role("region", name="Largest errors").get_by_role("button").first.click()
    expect(page.locator(".lead", has_text="Chance of")).to_contain_text('Chance of "yes" for id')
    field("Column").select_option("age")
    expect(page.get_by_role("figure", name="How age changes the prediction")).to_be_visible()
    field("Column").select_option("city")
    expect(page.get_by_role("figure", name="How city changes the prediction")).to_be_visible()

    click("Score test rows…")
    field("Your name").fill("Sam")
    page.get_by_label("I am done choosing between models").check()
    page.get_by_role("dialog").get_by_role("button", name=re.compile("^Score")).click()
    expect(page.get_by_text("80 test rows, opened once")).to_be_visible()

    go("Data")
    page.get_by_role("link", name="Query with SQL").click()
    pad = page.get_by_label("Query", exact=True)
    # The page writes a first query, which would stand beside what is typed before it is there.
    expect(pad).not_to_have_value("")
    pad.fill("SELECT city, count(*) AS people FROM people GROUP BY city ORDER BY city")
    pad.press("Control+Enter")
    expect(
        page.get_by_role("region", name="Result of the query").get_by_role("cell", name="Lima")
    ).to_be_visible()
    expect(page.get_by_text("80 test rows are left out")).to_be_visible()
    field("Table name").fill("cities")
    click("Save as table")
    step(page, "SQL query")
    expect(page.get_by_role("link", name="Open the query")).to_be_visible()

    go("Report")
    with page.expect_download() as saved:
        click("Save as HTML")
        click("Save the file")
    assert "income" in saved.value.path().read_text("utf-8")
    assert not problems


def test_target_inputs_and_test_rows_in_a_wide_table(page, workbench, tmp_path):
    rng, n = np.random.default_rng(3), 400
    answer = rng.random(n) < 0.4
    pl.DataFrame(
        {
            "code": rng.integers(1, 6, n),
            "level": rng.integers(1, 6, n),
            "same": np.ones(n, int),
            "outcome": np.where(answer, "yes", "no"),
            "after": [x if yes else None for yes, x in zip(answer, rng.normal(size=n), strict=True)],
            **{f"lab_{i}": rng.normal(size=n).round(3) for i in range(1, 56)},
        }
    ).write_csv(tmp_path / "wide.csv")
    (tmp_path / "other.csv").write_text("a,b\n1,x\n2,y\n")
    p = lc.create(tmp_path / "projects" / "trial", task="classification")
    p.add(tmp_path / "other.csv")
    p.add(tmp_path / "wide.csv")
    problems = []
    page.on("pageerror", lambda e: problems.append(str(e)))
    box = page.get_by_role("dialog")

    # The next step leads there from every page, and works again after closing.
    page.goto(workbench)
    page.get_by_role("link", name="trial").first.click()
    page.get_by_role("navigation").get_by_role("link", name="Model").click()
    page.get_by_role("link", name="wide", exact=True).last.click()
    expect(box).to_contain_text("Choose what to predict from wide")
    box.get_by_role("button", name="Close", exact=True).click()
    page.get_by_role("link", name="Choose what to predict").click()
    expect(box).to_contain_text("Choose what to predict from wide")

    following = box.get_by_role("button", name="Next")
    expect(following).to_be_disabled()
    expect(box.get_by_role("button", name="Predict outcome")).to_be_visible()  # the guess
    box.get_by_role("radio", name="after").check()
    following.click()
    expect(box.get_by_role("alert")).to_contain_text("after cannot be predicted here")
    box.get_by_role("button", name="Predict outcome").click()
    following.click()

    # Columns that should not be learned from, one action for each kind.
    expect(box).to_contain_text("Learn from 59 of 59 columns")
    box.get_by_role("button", name="No, leave after out").click()
    box.get_by_role("button", name="Leave out same").click()
    expect(box).to_contain_text("Learn from 57 of 59 columns")
    box.get_by_role("button", name="Choose which are codes…").click()
    box.get_by_role("checkbox", name="code").check()
    box.get_by_role("button", name="Treat as codes").click()
    expect(box).to_contain_text("1 column may hold codes: level")  # measured anew, in three jobs
    expect(box).to_contain_text("Learn from 57 of 59 columns")  # what was left out stays out
    info = lc.open(tmp_path / "projects" / "trial").store.table_entry("wide")
    assert info["roles"] == {"outcome": "target", "after": "ignore", "same": "ignore"}
    assert info["types"]["code"] == "category"

    following.click()
    box.get_by_role("button", name="Set aside").click()
    expect(box).to_have_count(0)
    expect(page.get_by_text("80 test rows, locked")).to_be_visible()
    expect(page.locator(".steps")).to_contain_text("Predict outcome from 57 columns")
    page.get_by_role("link", name="Train a model").click()
    expect(page.get_by_text("Inputs: 57 of 59")).to_be_visible()
    assert not problems


def test_a_forecast_asks_for_the_date(page, workbench, tmp_path):
    shops().write_csv(tmp_path / "sales.csv")
    p = lc.create(tmp_path / "projects" / "sales", task="forecasting")
    p.add(tmp_path / "sales.csv")
    page.goto(workbench)
    page.get_by_role("link", name="sales").first.click()
    page.get_by_role("link", name="Choose what to predict").click()
    box = page.get_by_role("dialog")
    box.get_by_role("radio", name="sales").check()
    box.get_by_role("button", name="Next").click()
    page.get_by_label("Column that names the series").select_option("shop")
    box.get_by_role("button", name="Next").click()
    expect(box.get_by_label("Periods to forecast")).to_be_visible()
    roles = lc.open(tmp_path / "projects" / "sales").store.table_entry("sales")["roles"]
    assert roles["sales"] == "target" and roles["shop"] == "group" and "time" in roles.values()


def test_two_columns_name_a_series_together(page, workbench, tmp_path):
    """The step that joins them is made for the user, and a forecast repeats it."""
    rows = shops()
    both = pl.concat(
        [
            rows.with_columns(product=pl.lit(p), sales=pl.col("sales") * i)
            for i, p in ((1, "tea"), (2, "milk"))
        ]
    )
    both.write_csv(tmp_path / "sales.csv")
    p = lc.create(tmp_path / "projects" / "sales", task="forecasting")
    p.add(tmp_path / "sales.csv")
    page.goto(workbench)
    page.get_by_role("link", name="sales").first.click()
    page.get_by_role("link", name="Choose what to predict").click()
    box = page.get_by_role("dialog")
    box.get_by_role("radio", name="sales").check()
    box.get_by_role("button", name="Next").click()
    page.get_by_label("Column that names the series").select_option("shop")
    page.get_by_label("Together with").select_option("product")
    box.get_by_role("button", name="Next").click()
    expect(box.get_by_label("Periods to forecast")).to_be_visible()
    entry = lc.open(tmp_path / "projects" / "sales").store.table_entry("sales")
    assert entry["roles"]["shop, product"] == "group"
    assert entry["steps"] == [
        {"op": "derive", "name": "shop, product", "formula": 'concat(shop, " / ", product)'}
    ]
    p.split("sales", horizon=7)
    run = p.train("ridge")
    assert p.backtest(run)["names"][0].endswith((" / tea", " / milk"))


def test_a_forecast_offers_to_make_one_date_of_two_columns(page, workbench, tmp_path):
    rows = [f"{1 + i // 24:02} Jan 2022,{i % 24:02}:05:00,{10 + i % 24}" for i in range(24 * 28)]
    (tmp_path / "meter.csv").write_text("\n".join(["Day,Clock,Used", *rows]), "utf-8")
    p = lc.create(tmp_path / "projects" / "meter", task="forecasting")
    p.add(tmp_path / "meter.csv")
    page.goto(workbench)
    page.get_by_role("link", name="meter").first.click()
    page.get_by_role("link", name="Choose what to predict").click()
    box = page.get_by_role("dialog")
    box.get_by_role("radio", name="Used").check()
    box.get_by_role("button", name="Next").click()
    expect(box).to_contain_text("Day has the date and Clock the time of day.")
    box.get_by_role("button", name="Make one column of both").click()
    expect(box.get_by_label("Column with the date")).to_have_value("Day_with_time")
    expect(box.get_by_role("button", name="Make one column of both")).to_have_count(0)
    page.screenshot(path=tmp_path / "dates.png")


def test_a_date_and_a_time_of_day_become_the_date_of_a_forecast(page, workbench, tmp_path):
    rows = [f"{1 + i // 24:02} Jan 2022,{i % 24:02}:05:{i % 60:02},{10 + i % 24}" for i in range(24 * 28)]
    (tmp_path / "meter.csv").write_text("\n".join(["Day,Clock,Used", *rows]), "utf-8")
    p = lc.create(tmp_path / "projects" / "meter", task="forecasting")
    p.add(tmp_path / "meter.csv")
    page.goto(workbench)
    page.get_by_role("link", name="meter").first.click()
    page.get_by_text("Found: dates or times to put right").wait_for()  # the Data page has looked already
    page.get_by_role("button", name="Clean this table").click()
    used = page.get_by_role("row").filter(has=page.get_by_label("Tick Used", exact=True))
    expect(used).to_contain_text("10 to 33")  # and this page measures all the same
    page.get_by_role("button", name="Found (1)").click()
    page.get_by_role("button", name=re.compile("^Fix: Day")).click()
    page.get_by_role("button", name="Save this fix").click()
    expect(page.locator(".clean-state")).to_contain_text("Saved in meter as fix 1")
    page.get_by_role("navigation").get_by_role("link", name="Data").click()
    page.get_by_role("link", name="Choose what to predict").click()
    box = page.get_by_role("dialog")
    box.get_by_role("radio", name="Used").check()
    box.get_by_role("button", name="Next").click()
    expect(box.get_by_label("Column with the date")).to_have_value("Day_with_time")
    box.get_by_role("button", name="Next").click()
    box.get_by_label("Periods to forecast").fill("24")
    box.get_by_role("button", name="Set aside").click()
    page.get_by_text("24 test rows, locked").wait_for()
    assert (
        lc.open(tmp_path / "projects" / "meter").store.table_entry("meter")["roles"]["Day_with_time"]
        == "time"
    )


def test_a_target_with_three_classes(page, workbench, tmp_path):
    """Train on three classes in the browser and read the results per class."""
    problems = []
    page.on("pageerror", lambda e: problems.append(str(e)))
    start(tmp_path / "projects", medals()).split("medals")
    page.goto(workbench)
    page.get_by_role("link", name="games").first.click()
    page.get_by_role("navigation").get_by_role("link", name="Model").click()
    metric = page.locator('label.field:has(> span:text-is("Choose by")) > select')
    metric.select_option("f1_macro")
    page.get_by_role("button", name="Train", exact=True).click()
    expect(page.get_by_role("heading", name="Run 0001")).to_be_visible()
    per_class = page.get_by_role("region", name="Scores per class")
    expect(per_class.get_by_role("row")).to_have_count(4)
    expect(per_class).to_contain_text("silver")
    expect(page.get_by_role("region", name="Real and predicted classes")).to_contain_text("Predicted gold")
    page.get_by_text("Coefficients", exact=True).click()
    expect(page.get_by_role("columnheader", name="Class").last).to_be_visible()
    page.get_by_role("button", name="Show the largest errors").click()
    errors = page.get_by_role("region", name="Largest errors")
    expect(errors).to_contain_text("Chance given to the real one")
    page.locator('label.field:has(> span:text-is("Class to explain")) > select').select_option("gold")
    errors.get_by_role("button").first.click()
    expect(page.locator(".lead", has_text="Chance of")).to_contain_text('Chance of "gold" for id')
    page.locator('label.field:has(> span:text-is("Column")) > select').select_option("points")
    page.locator('label.field:has(> span:text-is("Class to follow")) > select').select_option("silver")
    expect(page.get_by_role("figure", name="How points changes the prediction")).to_contain_text("silver")
    if shots := os.environ.get("LOWCODEML_SHOTS"):
        page.screenshot(path=shots, full_page=True)
    assert not problems


def test_a_network_and_a_stack(page, workbench, csv, tmp_path):
    """Choose the models of a stack and their settings in the browser, and read the charts of both runs."""
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    p = lc.create(tmp_path / "projects" / "demo", task="classification")
    p.add(csv)
    p.roles("people", left="target", id="id", branch="ignore", day="ignore")
    p.split("people", folds=3)

    def field(label):
        return page.locator(f'label.field:has(> span:text-is("{label}")) > :nth-child(2):visible').first

    page.goto(workbench)
    page.get_by_role("link", name="demo").first.click()
    page.get_by_role("navigation").get_by_role("link", name="Model").click()
    take(page, "Model", "Neural network")
    page.get_by_text("Settings of this model", exact=True).click()
    field("Units per layer").fill("8")
    field("Rounds, at most").fill("20")
    page.get_by_role("button", name="Train", exact=True).click()
    expect(page.get_by_role("heading", name="Run 0001")).to_be_visible()
    expect(page.get_by_role("figure", name="How the network learned")).to_contain_text("stopped at")

    take(page, "Model", "Stack of several models")
    page.get_by_label("LightGBM - Gradient-boosted trees", exact=True).uncheck()
    page.get_by_label("scikit-learn - Support vector machine", exact=True).check()
    page.get_by_text("Settings: LightGBM - Random forest", exact=True).click()
    field("Trees").fill("20")
    page.get_by_text("Settings: scikit-learn - Support vector machine", exact=True).click()
    field("Shape of the border").select_option("linear")
    page.get_by_role("button", name="Train", exact=True).click()
    expect(page.get_by_role("heading", name="Run 0002")).to_be_visible()
    params = p.runs()[1]["spec"]["params"]
    assert params["models"] == ["logistic", "random_forest", "svm"]
    assert params["random_forest.n_estimators"] == 20 and params["svm.kernel"] == "linear"
    expect(page.get_by_role("figure", name="How much each model counts")).to_contain_text("Random forest")
    scores = page.get_by_role("figure", name="Is the stack better than its models?")
    expect(scores).to_contain_text("The stack")
    expect(page.get_by_role("figure", name="How each column pushes predictions")).to_be_visible()
    if shots := os.environ.get("LOWCODEML_SHOTS"):
        page.screenshot(path=shots, full_page=True)
    assert not problems


def test_a_forecast_from_the_pattern_to_the_next_months(page, workbench, tmp_path):
    """Look at trend and season, set windows, train, test, forecast and check, all in the browser."""
    problems = []
    page.on("pageerror", lambda e: problems.append(str(e)))
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)

    def go(name):
        page.get_by_role("navigation").get_by_role("link", name=name).click()

    def field(label):
        return page.locator(f'label.field:has(> span:text-is("{label}")) > :nth-child(2)').first

    start_forecast(tmp_path / "projects", shops())
    page.goto(workbench)
    page.get_by_role("link", name="p", exact=True).first.click()
    go("Explore")
    page.get_by_role("link", name="Is there a trend or a season?").click()
    expect(page.locator(".lead")).to_contain_text("highest at April")
    expect(page.get_by_role("figure", name="How sales goes with its own past")).to_be_visible()
    page.get_by_label("Series", exact=True).last.select_option("Oslo")
    expect(page.get_by_role("figure", name="sales, Oslo over time")).to_be_visible()

    go("Model")
    field("Periods to forecast").fill("4")
    page.get_by_role("button", name="Set aside").click()
    page.get_by_role("button", name="Train", exact=True).click()
    expect(page.get_by_role("heading", name="Run 0001")).to_be_visible()
    windows = page.get_by_role("figure", name="forecast against what happened")
    expect(windows).to_contain_text("sales")
    expect(page.get_by_role("figure", name="Error by how far ahead")).to_be_visible()
    expect(page.get_by_role("region", name="Form per series")).to_contain_text("Lima")
    expect(page.locator(".lead").last).to_contain_text(re.compile("Tried from .* starts .* clearly better"))
    page.get_by_text(re.compile("^Tried from [0-9]+ starts$")).click()
    expect(page.get_by_role("region", name="Scores per start")).to_contain_text("2023-05-01")
    page.get_by_text("Simple guesses", exact=True).click()
    expect(page.get_by_role("region", name="Simple guesses")).to_contain_text(
        "the average of the last 4 years"
    )
    page.get_by_role("button", name="Score test rows…").click()
    field("Your name").fill("Sam")
    page.get_by_label("I am done choosing between models").check()
    page.get_by_role("dialog").get_by_role("button", name=re.compile("^Score")).click()
    expect(page.get_by_text("Scored on the last 4 months")).to_be_visible()

    page.get_by_role("button", name="Register…").click()
    page.get_by_role("dialog").get_by_role("button", name="Register").click()
    expect(page.get_by_text("in production").first).to_be_visible(timeout=60_000)
    page.get_by_role("navigation", name="Show").get_by_role("link", name="Use").click()
    page.get_by_role("button", name="Forecast", exact=True).click(timeout=60_000)
    expect(page.get_by_role("figure", name="Forecast of sales, Rome")).to_be_visible(timeout=60_000)
    page.get_by_role("button", name="Add to report").first.click()
    page.get_by_label("Check the accuracy on newer rows").check()
    page.get_by_role("button", name="Check", exact=True).click()
    expect(page.locator(".lead")).to_contain_text("accurate")
    go("Report")
    expect(page.get_by_text("Forecast of sales, Rome").first).to_be_visible()


def test_columns_known_in_advance_and_another_plan(page, workbench, tmp_path):
    """Say when columns are known, list a holiday, train, forecast with the plan and compare it with another."""
    problems = []
    page.on("pageerror", lambda e: problems.append(str(e)))
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    uses = {"sales": "target", "day": "time", "shop": "group"}
    p = start_forecast(tmp_path / "projects", promotions(2, 150, 7), **uses)
    page.goto(workbench)
    page.get_by_role("link", name="p", exact=True).first.click()
    page.get_by_role("navigation").get_by_role("link", name="Model").click()
    page.get_by_role("link", name="Say which columns you know in advance").click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_label("When you know promo").select_option("In advance")
    dialog.get_by_label("When you know visitors").select_option("Only afterwards")
    dialog.get_by_label("When you know kind").select_option("It never changes in a series")
    dialog.get_by_role("button", name="Next").click()
    expect(dialog.get_by_text("Known in advance: promo. Known only afterwards: visitors.")).to_be_visible()
    dialog.get_by_text("Holidays and events", exact=True).click()
    dialog.locator("textarea").fill("2023-02-09 Fair\n2023-05-09 Fair")
    dialog.get_by_label("Periods to forecast").fill("7")
    dialog.get_by_role("button", name="Set aside").click()
    expect(page.get_by_text("The test rows are set aside")).to_be_visible()

    page.get_by_role("navigation").get_by_role("link", name="Model").click()
    expect(
        page.get_by_text("This model does not use promo, visitors, kind, holidays and events.")
    ).to_be_visible()
    run = p.train("ridge")
    page.reload()
    page.get_by_role("link", name=run["id"]).first.click()
    expect(page.get_by_text("What it relies on").first).to_be_visible()
    page.get_by_role("link", name="Forecast", exact=True).click()
    page.get_by_role("button", name="Forecast", exact=True).click()
    page.get_by_text("Try another plan", exact=True).click()
    page.get_by_label("promo", exact=False).last.fill("1")
    page.get_by_role("button", name="Compare", exact=True).click()
    expect(page.get_by_text("With promo = 1 the forecast adds up to")).to_be_visible()
    expect(page.get_by_text("That does not prove that the plan is the cause")).to_be_visible()
    assert not problems


def test_arima_says_what_a_column_does_and_joins_an_average(page, workbench, tmp_path):
    problems = []
    page.on("pageerror", lambda e: problems.append(str(e)))
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    p = start_forecast(
        tmp_path / "projects", promotions(1, 150, 7), sales="target", day="time", shop="group", promo="ahead"
    )
    p.split("sales", horizon=7, folds=3)
    p.train("arima", params={"orders": "0,1,1,0,1,1"})
    page.goto(workbench)
    page.get_by_role("link", name="p", exact=True).first.click()
    page.get_by_role("navigation").get_by_role("link", name="Model").click()
    expect(page.get_by_text("Each day with promo raises sales by")).to_be_visible()  # the latest run is shown
    expect(page.get_by_text("(0, 1, 1) (0, 1, 1) every 7")).to_be_visible()

    take(page, "Model", "Average of several models")
    expect(page.get_by_role("checkbox", name="ARIMA (past values and errors)")).to_be_checked()
    page.get_by_role("checkbox", name="Exponential smoothing").uncheck()
    page.get_by_role("checkbox", name="Ridge regression on past values").check()
    page.get_by_text("Settings: Ithax-ML - ARIMA (past values and errors)").click()
    page.get_by_label("Orders (auto, or six numbers").fill("0,1,1,0,1,1")
    page.get_by_role("button", name="Train", exact=True).click()
    expect(page.get_by_role("heading", name="Average of ARIMA and ridge regression")).to_be_visible()
    assert not problems


def test_every_number_of_periods_says_its_real_time(page, workbench, tmp_path):
    problems = []
    page.on("pageerror", lambda e: problems.append(str(e)))
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    start_forecast(tmp_path / "projects", readings(), "machine", power="target", at="time")
    page.goto(workbench)
    # The same words as in Python, for every length of a period.
    pairs = [[count, every] for count, every, _ in REAL_TIMES]
    say = "async (pairs) => { const { realTime } = await import('./core.js'); return pairs.map((p) => realTime(...p)); }"
    assert page.evaluate(say, pairs) == [said for *_, said in REAL_TIMES]

    page.get_by_role("link", name="p", exact=True).first.click()
    page.get_by_role("navigation").get_by_role("link", name="Model").click()
    every, ahead = page.get_by_label("One period is"), page.get_by_label("Periods to forecast")
    expect(every.locator("option:checked")).to_have_text("one second, found from the dates")
    expect(page.get_by_text("60 periods = 60 seconds (1 minute) ahead, a usual length")).to_be_visible()
    ahead.fill("5")
    expect(ahead).to_have_accessible_description(
        "5 periods = 5 seconds ahead. The locked test is the last 5 seconds."
    )
    ahead.fill("300")
    expect(page.get_by_text("300 periods = 300 seconds (5 minutes) ahead.")).to_be_visible()
    every.select_option("minute")
    page.get_by_label("Several rows in one period").select_option("mean")
    ahead.fill("5")
    expect(page.get_by_text("5 periods = 5 minutes ahead.")).to_be_visible()
    page.get_by_text("More", exact=True).click()
    page.get_by_label("How late does your data arrive?").fill("2")
    expect(page.get_by_text("0: at once. 2 periods = 2 minutes.")).to_be_visible()
    page.get_by_label("Periods in a season").fill("10, 60")
    expect(page.get_by_text("10 periods = 10 minutes, 60 periods = 60 minutes (1 hour).")).to_be_visible()
    page.get_by_label("Lock the last periods as a test").uncheck()
    expect(page.get_by_text("The locked test is")).to_have_count(0)
    every.select_option("number")
    expect(page.get_by_text("'at' holds dates")).to_be_visible()
    problems.clear()  # the browser notes the refused question by itself

    every.select_option("")
    page.get_by_label("Several rows in one period").select_option("")
    page.get_by_label("How late does your data arrive?").fill("0")
    page.get_by_label("Periods in a season").fill("")
    page.get_by_label("Lock the last periods as a test").check()
    page.get_by_role("button", name="Set aside").click()
    expect(
        page.get_by_text("5 seconds ahead, tried from 10 starts. One period is one second.")
    ).to_be_visible()
    page.get_by_role("navigation").get_by_role("link", name="Data").click()
    expect(page.get_by_text("last 5 seconds aside").first).to_be_visible()
    assert not problems


def test_a_pattern_in_bursts_offers_a_longer_period(page, workbench, tmp_path):
    problems = []
    page.on("pageerror", lambda e: problems.append(str(e)))
    start_forecast(tmp_path / "projects", bursts(), "games", x="target", at="time")
    page.goto(workbench)
    page.get_by_role("link", name="p", exact=True).first.click()
    page.get_by_role("navigation").get_by_role("link", name="Explore").click()
    page.get_by_role("link", name="Is there a trend or a season?").click()
    expect(page.get_by_text("each period is one week here")).to_be_visible()
    period = page.locator('label.field:has(> span:text-is("One period is")) > select')
    period.select_option("15 minutes")
    expect(page.locator(".lead")).to_contain_text("too few for a trend or a season")
    expect(page.locator(".chart-box")).to_have_count(1)
    box = page.locator(".chart-box")
    box.get_by_role("button", name="Table").click()
    expect(box.get_by_role("row")).to_have_count(
        985
    )  # only periods with a value, and the names of the columns
    page.get_by_role("button", name="Use periods of one week").click()
    expect(page.get_by_role("figure", name="How x goes with its own past")).to_be_visible()
    expect(period).to_have_value("week")
    assert not problems


def test_preparation_can_be_previewed_and_read_back(page, workbench, tmp_path):
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    shop().write_csv(tmp_path / "shop.csv")
    p = lc.create(tmp_path / "projects" / "shop", task="classification")
    p.add(tmp_path / "shop.csv")
    p.types("shop", shop="category", note="text", same="category")
    p.roles("shop", buys="target", note="feature")
    p.split("shop")

    def field(label):
        return page.locator(f'label.field:has(> span:text-is("{label}")) > :nth-child(2)')

    page.goto(workbench)
    page.get_by_role("link", name="shop").first.click()
    page.get_by_role("navigation").get_by_role("link", name="Model").click()
    page.get_by_text("Preparation", exact=True).click()
    page.get_by_role("button", name="Automatic", exact=True).click()
    expect(field("Pull in long tails").first).to_have_value("auto")
    expect(field("Scale numbers by").first).to_have_value("standard")
    field("Scale numbers by").first.select_option("robust")
    page.get_by_text("Other settings for one column").click()
    field("Which column").select_option("luck")
    page.get_by_role("group", name="luck").get_by_label("Put numbers in groups").select_option("4")

    page.get_by_role("button", name="Show what this does").click()
    preview = page.get_by_role("dialog", name="Preparation preview")
    expect(preview.get_by_role("figure", name="How useful each column is")).to_be_visible()
    preview.get_by_label("Show", exact=True).select_option(label="income: before and after")
    expect(preview.get_by_role("figure", name="income after")).to_be_visible()
    preview.get_by_role("button", name="Add to report").first.click()
    preview.get_by_role("button", name="Close", exact=True).click()

    page.get_by_role("button", name="Train", exact=True).click()
    expect(page.get_by_role("heading", name="Run 0001")).to_be_visible()
    page.get_by_text("How the columns were prepared").click()
    show = page.get_by_label("Show", exact=True)
    for option in show.locator("option").all_text_contents():
        show.select_option(label=option)
    show.select_option(label="Products that were added")
    expect(page.get_by_role("figure", name="Products that were added")).to_be_visible()
    page.get_by_role("navigation").get_by_role("link", name="Report").click()
    expect(page.get_by_role("heading", name="income before")).to_be_visible()
    run = json.loads((p.store.path / "runs" / "0001" / "run.json").read_text())
    assert run["spec"]["prep"]["scale"] == "robust"
    assert not problems


def test_preparations_are_tried_and_groups_become_inputs(page, workbench, tmp_path):
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    islands().write_csv(tmp_path / "shop.csv")
    project = lc.create(tmp_path / "projects" / "shop", task="classification")
    project.add(tmp_path / "shop.csv")
    project.types("shop", note="text")
    project.roles("shop", buys="target", id="id", note="ignore")
    project.split("shop")
    page.goto(workbench)
    page.get_by_role("link", name="shop").first.click()
    page.get_by_role("navigation").get_by_role("link", name="Model").click()
    take(page, "Model", "Logistic regression")
    page.get_by_text("Preparation", exact=True).click()
    page.get_by_label("Tell the model how unusual").check()
    page.get_by_text("Try other preparations too").click()
    page.get_by_role("checkbox", name="4 groups of similar rows").check()
    page.get_by_role("checkbox", name="Limit far outliers").check()
    page.get_by_role("button", name="Train", exact=True).click()
    expect(page.get_by_role("heading", name="Run 0001")).to_be_visible()

    page.get_by_text("4 settings tried").click()
    figure = page.get_by_role("figure", name="Score by setting")
    expect(figure).to_contain_text("groups = 4")
    tried = page.locator("details", has=figure)
    tried.get_by_role("button", name="Add to report").click()
    page.get_by_text("How the columns were prepared").click()
    show = page.get_by_label("Show", exact=True).filter(has_text="Groups of similar rows")
    show.select_option(label="Groups of similar rows")
    expect(page.get_by_role("figure", name="What sets the groups apart")).to_be_visible()
    show.select_option(label="How unusual each row is")
    expect(page.get_by_role("figure", name="How unusual the rows are")).to_be_visible()
    best = lc.open(tmp_path / "projects" / "shop").runs()[-1]["spec"]["prep"]
    assert (best["groups"], best["unusual"]) == (4, True)

    page.get_by_role("button", name="More", exact=True).click()
    page.get_by_text("Reuse settings").click()
    expect(page.get_by_role("checkbox", name="4 groups of similar rows")).to_be_checked()
    page.get_by_role("button", name="Train", exact=True).click()
    expect(page.get_by_role("heading", name="Run 0002")).to_be_visible()
    expect(
        page.get_by_text("4 settings tried")
    ).to_be_visible()  # with and without, also when the form has them
    page.get_by_role("navigation").get_by_role("link", name="Report").click()
    expect(page.get_by_role("heading", name="Score by setting")).to_be_visible()
    assert not problems


def test_a_page_is_not_drawn_again_when_its_own_measuring_ends(page, workbench, tmp_path):
    """On a busy computer the list of jobs can arrive before the answer to the request that started one."""
    shoppers()[0].write_csv(tmp_path / "shoppers.csv")
    lc.create(tmp_path / "projects" / "shop").add(tmp_path / "shoppers.csv")
    page.add_init_script("""
        const send = fetch, wait = (ms) => new Promise((done) => setTimeout(done, ms));
        window.fetch = async (to, options) => {
          if (/\\/jobs$/.test(to) && options.method === "GET") await wait(120);
          const answer = await send(to, options);
          if (/\\/jobs$/.test(to) && options.method === "POST") await wait(1500);
          return answer;
        };""")
    page.goto(workbench)
    page.get_by_role("link", name="shop").first.click()
    page.locator(".steps").evaluate("(node) => (node.id = 'first')")
    expect(page.get_by_text("Measuring the columns")).to_be_visible()
    expect(page.get_by_text("Measuring the columns")).to_have_count(0)
    page.wait_for_timeout(500)
    expect(page.locator("#first")).to_have_count(1)


def test_a_network_that_rebuilds_rows_stands_beside_simpler_methods(torch, page, workbench, tmp_path):
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    shoppers()[0].write_csv(tmp_path / "shoppers.csv")
    project = lc.create(tmp_path / "projects" / "shop")
    project.add(tmp_path / "shoppers.csv")
    project.roles("shoppers", id="id")
    project.save_network("own", project.network("simple"))
    page.goto(workbench)
    page.get_by_role("link", name="shop").first.click()
    page.get_by_role("navigation").get_by_role("link", name="Explore").click()
    page.get_by_role("link", name="Which rows are unusual?").click()
    middle = page.get_by_role("spinbutton", name="Numbers in the middle")
    expect(middle).to_be_hidden()
    page.get_by_role("combobox", name="Method").select_option("autoencoder")
    expect(middle).to_have_value("8")
    page.get_by_role("combobox", name="Network").select_option("own")
    expect(middle).to_be_hidden()
    page.get_by_role("combobox", name="Network").select_option("")
    middle.fill("2")
    page.get_by_label("Layers before the middle").fill("16")
    page.get_by_text("How it learns").click()
    page.get_by_label("Hide a value by").select_option("blank")
    page.get_by_label("Rounds, at most").fill("10")
    page.get_by_role("button", name="Find unusual rows").click()
    beside = page.get_by_role("region", name="Beside two simpler methods")
    expect(beside.last).to_contain_text("isolation forest")
    expect(page.get_by_role("figure", name="How the network learned")).to_be_visible()
    expect(page.get_by_role("figure", name="How well each column comes back")).to_contain_text("spend")
    page.get_by_role("button", name="Add the simpler methods to the report").click()
    expect(page.get_by_role("link", name="Report (1)")).to_be_visible()
    run = get_run(project.store, 1)
    asked = {"middle": 2, "layers": "16", "noise_kind": "blank", "max_epochs": 10, "noise": 0.2}
    assert asked.items() <= run["spec"]["params"].items()
    assert not problems


def test_groups_and_unusual_rows(page, workbench, tmp_path):
    """No target: find groups, read the charts, keep one, then find unusual rows and score with them."""
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    shoppers()[0].write_csv(tmp_path / "shoppers.csv")
    project = lc.create(tmp_path / "projects" / "shop")
    project.add(tmp_path / "shoppers.csv")
    project.roles("shoppers", id="id")
    page.goto(workbench)
    page.get_by_role("link", name="shop").first.click()
    page.get_by_role("navigation").get_by_role("link", name="Explore").click()
    page.get_by_role("link", name="Which rows are alike?").click()
    page.get_by_role("button", name="Find groups").click()
    expect(page.get_by_role("figure", name="Map of the rows")).to_be_visible()
    expect(page.get_by_role("figure", name="How many groups?")).to_be_visible()
    page.get_by_label("Group to describe").select_option("2")
    profile = page.get_by_role("figure", name="What sets group 2 apart")
    expect(profile).to_be_visible()
    page.get_by_role("button", name="Name group 1", exact=True).click()
    page.get_by_role("button", name=re.compile('^Use "')).click()
    page.get_by_label("Note", exact=True).fill("Send them the catalogue.")
    page.get_by_role("button", name="Save", exact=True).click()
    expect(page.get_by_role("button", name="Name group 1, now")).to_be_visible()
    expect(page.get_by_text("Send them the catalogue.")).to_be_visible()
    page.get_by_role("button", name="Find groups").click()
    page.get_by_role("button", name="Take these names").click()
    expect(page.get_by_role("button", name="Name group 1, now")).to_be_visible()
    page.get_by_label("Group to describe").select_option("2")
    profile.locator("xpath=..").get_by_role("button", name="Add to report").click()
    expect(page.get_by_role("link", name="Report (1)")).to_be_visible()

    take(page, "Question", "Which rows are unusual?")
    page.get_by_label("Rows you can check").fill("20")
    page.get_by_label("Column with known cases").select_option("city")
    page.get_by_label("The value that marks a known case").select_option("Lima")
    page.get_by_role("button", name="Find unusual rows").click()
    expect(page.get_by_role("figure", name="Spread of the scores")).to_be_visible()
    expect(
        page.get_by_text(re.compile("of your .* known cases are among the 12 flagged rows"))
    ).to_be_visible()
    # A second method, and what the two agree on.
    page.get_by_role("combobox", name="Method").select_option("neighbours")
    expect(page.get_by_role("spinbutton", name="Neighbours")).to_be_visible()
    page.get_by_role("button", name="Find unusual rows").click()
    expect(page.get_by_text("600 rows are too few to compare each with its neighbours")).to_be_visible()
    page.get_by_role("combobox", name="Method").select_option("isolation_forest")
    expect(page.get_by_role("spinbutton", name="Neighbours")).to_be_hidden()
    page.get_by_role("button", name="Find unusual rows").click()
    page.get_by_role("button", name="Compare side by side").click()
    expect(page.get_by_text("flagged by both results")).to_be_visible()
    expect(page.get_by_role("region", name="Place of each row")).to_contain_text("7")

    page.get_by_role("button", name="Why is id 7 unusual?").click()
    expect(page.get_by_role("figure", name="Why id 7 is unusual")).to_contain_text("spend = 900")
    page.get_by_role("link", name="Answer for new rows").click()
    # It learned from the only table, so that one is not proposed.
    page.get_by_role("combobox", name="Rows").first.select_option("shoppers")
    page.get_by_role("button", name="Predict", exact=True).click()
    expect(page.get_by_role("heading", name="600 predictions for shoppers")).to_be_visible()
    page.get_by_role("navigation").get_by_role("link", name="Model").click()
    expect(page.get_by_text("So far this project answers questions about data")).to_be_visible()
    assert not problems


def test_unusual_rows_with_pyod(page, workbench, tmp_path, pyod):
    rng, n = np.random.default_rng(2), 600
    second = np.arange(n) % 2 == 1
    load = rng.normal(0, 1, n)
    heat = np.where(second, -1, 1) * load + rng.normal(0, 0.15, n)
    load[4], heat[4] = 2, -2  # the first kind, with the link of the second
    table = {"id": np.arange(1, n + 1), "load": load + 8 * second, "heat": heat + 8 * second}
    pl.DataFrame(table).write_csv(tmp_path / "machines.csv")
    project = lc.create(tmp_path / "projects" / "plant")
    project.add(tmp_path / "machines.csv")
    project.roles("machines", id="id")
    page.goto(workbench)
    page.get_by_role("link", name="plant").first.click()
    page.get_by_role("navigation").get_by_role("link", name="Explore").click()
    page.get_by_role("link", name="Which rows are unusual?").click()
    method = page.get_by_role("combobox", name="Method", exact=True)
    expect(method.locator("optgroup")).to_have_count(3)
    page.get_by_text("Which method fits?", exact=True).click()
    expect(page.get_by_text("Rows that fit none of several kinds")).to_be_visible()
    method.select_option("gmm")
    expect(page.get_by_role("spinbutton", name="Kinds of usual rows")).to_be_visible()
    expect(page.get_by_role("spinbutton", name="Bars per column")).to_be_hidden()
    page.get_by_role("button", name="Find unusual rows").click()
    expect(page.get_by_role("figure", name="How many kinds?")).to_be_visible()
    expect(page.get_by_role("region", name="Kinds of usual rows")).to_contain_text("Kind 2")
    expect(page.get_by_role("figure", name="What stands out in each row")).to_be_visible()
    expect(page.get_by_role("button", name="Why is id 5 unusual?")).to_be_visible()
    method.select_option("hbos")
    page.get_by_role("spinbutton", name="Bars per column").fill("20")
    page.get_by_role("button", name="Find unusual rows").click()
    expect(page.get_by_role("link", name="0002")).to_have_attribute("aria-current", "true")
    assert project.runs()[-1]["spec"]["params"] == {"bins": 20}


def test_a_missing_pyod_is_said_before_the_search(page, workbench, tmp_path):
    shoppers()[0].write_csv(tmp_path / "shoppers.csv")
    lc.create(tmp_path / "projects" / "shop").add(tmp_path / "shoppers.csv")

    def without(route):
        said = route.fetch()
        info = said.json()
        info["pyod"]["missing"] = "This method needs PyOD, which is not installed."
        route.fulfill(response=said, json=info)

    page.route("**/api/app", without)
    page.goto(workbench)
    page.get_by_role("link", name="shop").first.click()
    page.get_by_role("navigation").get_by_role("link", name="Explore").click()
    page.get_by_role("link", name="Which rows are unusual?").click()
    expect(page.get_by_text("This method needs PyOD")).to_be_hidden()
    page.get_by_role("combobox", name="Method", exact=True).select_option("ecod")
    expect(page.get_by_text("This method needs PyOD")).to_be_visible()


def test_groups_count_rows_by_their_weight(page, workbench, tmp_path):
    table = shoppers()[0].with_columns(people=pl.int_range(pl.len()) % 4 + 1)
    table.write_csv(tmp_path / "shoppers.csv")
    project = lc.create(tmp_path / "projects" / "shop")
    project.add(tmp_path / "shoppers.csv")
    project.roles("shoppers", id="id", people="weight")
    page.goto(workbench)
    page.get_by_role("link", name="shop").first.click()
    page.get_by_role("navigation").get_by_role("link", name="Explore").click()
    page.get_by_role("link", name="Which rows are alike?").click()
    weigh = page.get_by_label("Count rows by their weight")
    expect(weigh).to_be_checked()
    expect(page.get_by_text("Each row counts by people.")).to_be_visible()
    page.get_by_role("combobox", name="Method").select_option("gaussian_mixture")
    expect(weigh).to_be_disabled()
    expect(weigh).not_to_be_checked()
    page.get_by_role("combobox", name="Method").select_option("kmeans")
    page.get_by_role("button", name="Find groups").click()
    expect(page.get_by_role("columnheader", name="Share, by weight").first).to_be_visible(timeout=60_000)
    take(page, "Question", "Which rows are unusual?")
    expect(weigh).to_be_disabled()
    page.get_by_role("button", name="Find unusual rows").click()
    expect(page.get_by_text("The weights in 'people' were not used.")).to_be_visible(timeout=60_000)


def test_flagged_rows_become_a_list_and_a_table_to_train_on(page, workbench, tmp_path):
    table = shoppers()[0]
    table.write_csv(tmp_path / "shoppers.csv")
    project = lc.create(tmp_path / "projects" / "shop")
    project.add(tmp_path / "shoppers.csv")
    project.roles("shoppers", id="id")
    project.find_unusual("shoppers", handle="50/1000")
    problems = []
    page.on("pageerror", lambda error: problems.append(str(error)))
    page.goto(workbench)
    page.get_by_role("link", name="shop").first.click()
    page.get_by_role("navigation").get_by_role("link", name="Explore").click()
    page.get_by_role("link", name="Which rows are unusual?").click()
    page.get_by_role("button", name="Make a list to check…").click()
    dialog = page.get_by_role("dialog", name="Make a list to check")
    expect(dialog.get_by_role("spinbutton", name="Flagged rows")).to_have_value("30")
    expect(dialog.get_by_label("Kind of file")).to_have_value("xlsx")
    dialog.get_by_role("button", name="Make the list").click()
    expect(dialog).to_contain_text("30 flagged rows and 6 random ones, mixed")
    with page.expect_download() as got:
        dialog.get_by_role("button", name="Download").click()
    got.value.save_as(tmp_path / "list.xlsx")
    assert got.value.suggested_filename == "shoppers to check.xlsx"
    dialog.get_by_role("button", name="Close", exact=True).last.click()
    lists = page.get_by_role("region", name="Lists to check")
    expect(lists).to_contain_text("Not read back yet")

    # The verdict column comes back filled in, the first time with a word that is none.
    sheet = pl.read_excel(tmp_path / "list.xlsx")
    sheet.with_columns(verdict=pl.lit("perhaps")).write_csv(tmp_path / "perhaps.csv")
    dear = pl.col("spend").cast(pl.Float64) > 100
    sheet.with_columns(verdict=pl.when(dear).then(pl.lit("yes")).otherwise(pl.lit("no"))).write_csv(
        tmp_path / "back.csv"
    )
    lists.get_by_role("button", name="Read the checked list").click()
    dialog = page.get_by_role("dialog", name="Read the checked list")
    dialog.get_by_label("Checked file").set_input_files(tmp_path / "perhaps.csv")
    expect(dialog).to_contain_text("perhaps.csv")
    dialog.get_by_role("button", name="Read the list").click()
    expect(dialog).to_contain_text("A verdict is yes or no")
    dialog.get_by_label("Checked file").set_input_files(tmp_path / "back.csv")
    dialog.get_by_role("button", name="Read the list").click()
    expect(dialog).to_contain_text("of 30 flagged rows were real, and")
    expect(lists).to_contain_text("of 30 flagged rows were real, and")
    dialog.get_by_role("button", name="Train a model on it").click()
    expect(page.get_by_text("So far this project answers questions about data")).to_be_visible()
    assert not problems


def test_slow_work_shows_how_far_it_is(page, workbench, tmp_path):
    """Upload, import and measuring, held still at a chosen point so that the test does not depend on speed."""
    rows = "".join(f"{i},{i % 7}\n" for i in range(2000))
    (tmp_path / "big.csv").write_text("a,b\n" + rows)
    page.goto(workbench)
    page.get_by_role("button", name="New project…").click()
    page.locator('label.field:has(> span:text-is("Name")) > input').fill("slow")
    page.get_by_role("button", name="Create project").click()

    shown = {"state": "running", "stage": "Column 1 of 2: a", "share": 0.5}
    held = {"import", "profile"}
    cancelled = []

    def job(route):
        if route.request.url.endswith("/cancel"):
            cancelled.append(True)
            return route.fulfill(json={})
        answer = route.fetch()
        found = answer.json()
        if cancelled:
            found = {**found, "state": "cancelled"}
        elif found["kind"] in held:
            found = {**found, **shown}
        return route.fulfill(response=answer, json=found)

    page.route(re.compile(r"/jobs/\w+(/cancel)?$"), job)
    page.get_by_role("button", name="Add data…").first.click()
    dialog = page.get_by_role("dialog")
    uploads = []
    page.route(re.compile(r"/uploads\?"), uploads.append)  # not answered yet
    page.set_input_files("input[type=file]", tmp_path / "big.csv")
    expect(dialog.get_by_role("status").filter(has_text="Uploading big.csv")).to_be_visible()
    expect(dialog.get_by_role("progressbar")).to_be_visible()
    dialog.locator(".look .stage").get_by_role("button", name="Cancel").click()
    expect(dialog.get_by_role("progressbar")).to_have_count(0)
    expect(dialog.get_by_role("button", name="Read the file")).to_be_visible()
    page.unroute(re.compile(r"/uploads\?"))

    dialog.get_by_role("button", name="Add table").click()
    expect(dialog.locator(".go .stage")).to_contain_text("50%")
    expect(page.locator(".going")).to_contain_text("50%")
    held.discard("import")
    expect(dialog).to_have_count(0)

    measuring = page.locator("#main .stage")
    expect(measuring).to_contain_text("Measuring the columns. Column 1 of 2: a")
    expect(measuring.get_by_role("progressbar")).to_have_js_property("value", 0.5)
    page.get_by_role("link", name="Rows", exact=True).click()
    expect(measuring).to_have_count(0)
    page.get_by_role("link", name="2 columns").click()
    expect(measuring).to_contain_text("50%")  # still the same work

    measuring.get_by_role("button", name="Cancel").click()
    expect(page.locator("#main")).to_contain_text("Measuring was cancelled.")
    expect(page.get_by_role("grid")).not_to_contain_text("…")
    cancelled.clear()
    held.clear()
    page.get_by_role("button", name="Measure the columns").click()
    expect(page.get_by_role("grid")).to_contain_text("999.5")
    expect(measuring).to_have_count(0)


def test_several_files_are_added_at_once(page, workbench, tmp_path):
    """Drop, choose and tick files; one is broken, one has title rows; then put the years under each other."""
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    home = tmp_path / "projects"
    p = lc.create(home / "league")
    for year in (2023, 2024, 2025):
        (tmp_path / f"track_{year}.csv").write_text(f"nfl_id,s\n7,{year}\n9,1\n")
    (tmp_path / "players.csv").write_text("My players\nMade by hand\nnfl_id,name\n7,Bo\n9,Ann\n")
    (tmp_path / "broken.csv").write_text("nfl_id\n")
    (home / "files").mkdir()
    for name in ("track_2022", "track_2025"):
        (home / "files" / f"{name}.csv").write_text("nfl_id,s\n7,5\n")

    page.goto(workbench)
    page.get_by_role("link", name="league").first.click()
    page.get_by_role("button", name="Add data…").first.click()
    dialog = page.get_by_role("dialog")
    chosen = dialog.get_by_role("list", name="Chosen files")
    page.set_input_files("input[type=file]", [tmp_path / f"track_{y}.csv" for y in (2023, 2024)])
    dialog.evaluate(
        """box => {
          const data = new DataTransfer();
          for (const name of ["track_2025.csv", "notes.pdf"]) data.items.add(new File(["nfl_id,s\\n7,2025\\n9,1\\n"], name));
          box.querySelector("h2").dispatchEvent(new DragEvent("drop", {dataTransfer: data, bubbles: true, cancelable: true}));
        }"""
    )
    expect(dialog).to_contain_text("Left out: notes.pdf.")
    dialog.get_by_role("button", name="projects").click()
    dialog.get_by_role("button", name="files 2 data files").click()
    dialog.get_by_role("button", name="Choose all 2 files here").click()
    expect(dialog.get_by_label("Table name for track_2025.csv")).to_have_count(2)
    expect(dialog.get_by_label("Table name for track_2025.csv").last).to_have_value("track_2025_2")
    dialog.get_by_role("checkbox", name=re.compile("^track_2025")).uncheck()
    expect(dialog.get_by_label("Table name for track_2025.csv")).to_have_count(1)
    page.set_input_files("input[type=file]", [tmp_path / "players.csv", tmp_path / "broken.csv"])

    # Everything is looked at before anything is added.
    expect(chosen).to_contain_text("The file has no data rows.")
    expect(chosen).to_contain_text("Another layout than the others: has no s, has name.")
    dialog.get_by_role("button", name="Add 6 tables").click()
    expect(dialog).to_contain_text("players.csv: Answer this first: Are the names in row 3?")
    dialog.get_by_role("button", name="Yes, use row 3").click()
    expect(dialog.get_by_label("Type of name")).to_be_visible()
    dialog.get_by_role("button", name="Add 6 tables").click()
    expect(dialog).to_contain_text("broken.csv cannot be read. Fix it or remove it.")
    assert not p.store.manifest()["tables"]
    dialog.get_by_role("button", name="Remove broken.csv").click()
    dialog.get_by_label("Table name for players.csv").fill("Track_2023")
    dialog.get_by_role("button", name="Add 5 tables").click()
    expect(dialog).to_contain_text("Two files have the table name")
    dialog.get_by_label("Table name for players.csv").fill("players")
    dialog.get_by_role("button", name="Add 5 tables").click()

    expect(dialog.get_by_role("heading", name="5 tables added")).to_be_focused()
    assert p.frame("players")["name"].to_list() == ["Bo", "Ann"]
    dialog.get_by_role("button", name="Put them under each other…").click()
    expect(page.get_by_role("radio", name="Put tables under each other")).to_be_checked()
    expect(page.locator(".lead")).to_contain_text("The result has 7 rows")
    assert all("422" in p for p in problems)  # the browser notes that broken.csv was refused


def test_the_import_asks_about_names_and_lines(page, workbench, tmp_path):
    """A first row of data, lines with too few values and lines with too many are questions below the file."""
    p = lc.create(tmp_path / "projects" / "lab")
    lines = [f"{i},s{i % 4},{i / 7:.2f}" if i % 10 else f"{i},{i / 7:.2f}" for i in range(200)]
    lines[5] += ",9"
    (tmp_path / "lab.csv").write_text("\n".join(lines[1:]) + "\n")
    page.goto(workbench)
    page.get_by_role("link", name="lab").first.click()
    page.get_by_role("button", name="Add data…").first.click()
    dialog = page.get_by_role("dialog")
    page.set_input_files("input[type=file]", tmp_path / "lab.csv")
    many = dialog.get_by_role("group", name="Leave out this line?")
    expect(many).to_contain_text("Line 5: 5,s1,0.71,9")
    many.get_by_role("button", name="Leave it out").click()
    expect(many).to_have_count(0)
    dialog.get_by_role("group", name="Leave out these 19 lines?").get_by_role(
        "button", name="Keep them"
    ).click()
    dialog.get_by_role("button", name="No, they are data").click()
    expect(dialog.get_by_label("Type of column 1")).to_be_visible()
    expect(dialog.locator(".notice.warn")).to_have_count(0)
    dialog.get_by_role("button", name="Add table").click()
    expect(dialog).to_be_hidden()
    assert p.frame("lab").height == 198 and p.frame("lab").columns[1:] == ["column 1", "column 2", "column 3"]


def test_folders_show_what_they_hold(page, workbench, tmp_path):
    """Folders say what is in them, empty ones are put away, the keys move, and the next visit begins at the same place."""
    problems = []
    page.on("pageerror", lambda e: problems.append(str(e)))
    home = tmp_path / "projects"
    lc.create(home / "league")
    for folder in ("data/raw/old", "surveys/2024", "slides", "node_modules/x"):
        (home / folder).mkdir(parents=True)
    for file in (
        "data/a.csv",
        "data/b.csv",
        "data/raw/old/c.csv",
        "surveys/2024/d.csv",
        "node_modules/x/e.csv",
    ):
        (home / file).write_text("x\n1\n2\n")
    for i in range(12):
        (home / "surveys" / "2024" / f"wave_{i}.csv").write_text("x\n1\n")
    page.goto(workbench)
    page.get_by_role("link", name="league").first.click()
    page.get_by_role("button", name="Add data…").first.click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_role("button", name="projects").click()
    entries = dialog.locator(".entry")
    expect(entries).to_have_text(["data2 data files", "surveysData in its folders"])
    dialog.get_by_role("button", name="Show 2 folders without data files").click()
    expect(entries).to_have_count(4)

    # In with Enter, down with the arrow, a tick with the space bar, and back to the folder that it came from.
    entries.first.press("Enter")
    expect(entries.first).to_have_text("rawData in its folders")
    expect(entries.first).to_be_focused()
    page.keyboard.press("ArrowDown")
    page.keyboard.press("Space")
    expect(dialog.get_by_label("Table name for a.csv")).to_have_value("a")
    expect(dialog.get_by_role("checkbox", name="a.csv")).to_be_focused()
    dialog.get_by_role("button", name="Choose the other 1 file").click()
    expect(dialog.get_by_role("button", name="Add 2 tables")).to_be_visible()
    dialog.get_by_role("navigation", name="Path").get_by_role("button", name="projects").press("Enter")
    expect(entries.filter(has_text="data2 data files")).to_be_focused()

    entries.filter(has_text="surveys").click()
    entries.filter(has_text="2024").click()
    expect(entries).to_have_count(13)
    dialog.get_by_role("searchbox", name="Search in this folder").fill("wave_1")
    expect(entries).to_have_count(3)
    dialog.get_by_role("button", name="Choose all 3 files found").click()
    expect(dialog.get_by_role("button", name="Add 5 tables")).to_be_visible()
    page.keyboard.press("Escape")
    expect(dialog).to_have_count(0)
    page.get_by_role("button", name="Add data…").first.click()
    expect(dialog.get_by_role("checkbox", name="d.csv")).to_be_visible()
    dialog.get_by_role("button", name="Drop or choose").click()
    expect(dialog.get_by_role("button", name="Choose files…")).to_be_visible()
    assert not problems


def test_the_width_of_the_panes_is_set_and_stays(page, workbench, csv, tmp_path):
    """The menu and the settings: by dragging, with the keys, folded when dragged shut, and back with a double click."""
    p = lc.create(tmp_path / "projects" / "wide")
    p.add(csv)
    page.goto(workbench)
    page.get_by_role("link", name="wide").first.click()
    page.get_by_role("navigation", name="Pages").get_by_role("link", name="Explore").click()
    page.get_by_role("link", name="Make a chart").click()
    menu, settings = (
        page.get_by_role("separator", name=f"Width of the {what}") for what in ("menu", "settings")
    )
    width = lambda place: page.locator(place).evaluate("(n) => n.offsetWidth")  # noqa: E731
    expect(settings).to_be_visible()

    def drag(edge, by):
        box = edge.bounding_box()
        x = box["x"] + box["width"] / 2
        page.mouse.move(x, 400)
        page.mouse.down()
        page.mouse.move(x + by / 2, 400)
        page.mouse.move(x + by, 400)
        page.mouse.up()

    drag(menu, 100)
    drag(settings, 80)
    assert (width("#top"), width(".panel")) == (340, 380)
    page.reload()
    expect(settings).to_be_visible()
    assert (width("#top"), width(".panel")) == (340, 380)
    drag(settings, 900)
    assert width(".panel") <= width(".split") / 2
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

    menu.focus()
    page.keyboard.press("ArrowRight")
    assert width("#top") == 356
    expect(menu).to_have_attribute("aria-valuenow", "356")
    drag(menu, -300)
    expect(page.get_by_role("button", name="Open the menu")).to_be_visible()
    expect(menu).to_have_attribute("aria-valuetext", "Folded")
    drag(menu, 200)
    expect(page.get_by_role("button", name="Fold the menu")).to_be_visible()
    menu.dblclick()
    assert width("#top") == 240


def test_from_no_file_to_a_first_model_with_practice_data(page, workbench):
    """One click makes the project. The app then warns about the column that is only known afterwards."""
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    page.goto(workbench)
    page.get_by_role("button", name="Try it with practice data").click()
    expect(page.get_by_role("heading", name="customers", level=1)).to_be_visible()
    expect(page.get_by_text("Made-up data for practice")).to_be_visible()
    page.get_by_role("link", name="Choose what to predict").click()
    box = page.get_by_role("dialog")
    box.get_by_role("radio", name="left").check()
    box.get_by_role("button", name="Next", exact=True).click()
    expect(box).to_contain_text("Do you know closing_fee before left?")
    box.get_by_role("button", name="No, leave closing_fee out").click()
    expect(box).not_to_contain_text("Do you know closing_fee before left?")
    box.get_by_role("button", name="Next", exact=True).click()
    box.get_by_role("button", name=re.compile("^Set .*aside")).click()
    page.get_by_role("navigation", name="Pages").get_by_role("link", name="Model").click()
    page.get_by_role("button", name="Train", exact=True).click()
    expect(page.get_by_role("heading", name="Run 0001, Ithax-ML - Logistic regression")).to_be_visible(
        timeout=60_000
    )
    expect(page.get_by_text("Made-up data for practice")).to_be_visible()
    # With a project there, the page is about the projects, and none of them is made again.
    page.goto(f"{workbench.split('#')[0]}#/")
    expect(page.get_by_role("link", name="practice", exact=True)).to_be_visible()
    expect(page.get_by_text("Made-up data for practice")).to_have_count(0)
    assert not problems


def test_large_panes_are_made_higher_and_fill_the_screen(page, workbench, csv, tmp_path):
    """Diagrams, charts, tables and the drawing of a network: by dragging, with the keys, and kept."""
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    p = lc.create(tmp_path / "projects" / "tall", task="classification")
    p.add(csv)
    p.add(csv, name="other")
    p.roles("people", left="target", id="id", branch="ignore", day="ignore")
    p.split("people")
    base = workbench.split("#")[0]
    page.goto(workbench)
    expect(page.get_by_role("link", name="tall").first).to_be_visible()

    def edge(name):
        found = page.get_by_role("separator", name=name)
        expect(found).to_be_visible()
        return found

    def drag(name, down):
        edge(name).scroll_into_view_if_needed()
        box = edge(name).bounding_box()
        x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
        page.mouse.move(x, y)
        page.mouse.down()
        page.mouse.move(x, y + down / 2)
        page.mouse.move(x, y + down)
        page.mouse.up()

    def height(place):
        return round(page.locator(place).first.evaluate("(n) => n.getBoundingClientRect().height"))

    # A table: lower, a little higher with a key, the same after a reload, and back with a double click.
    rows, name = "#main .scroll[aria-label='Rows of people']", "Height of Rows of people"
    page.goto(f"{base}#/tall/data?table=people&view=rows")
    edge(name)
    usual = height(rows)
    drag(name, -200)
    assert height(rows) == usual - 200
    edge(name).press("ArrowDown")
    assert height(rows) == usual - 184
    expect(edge(name)).to_have_attribute("aria-valuenow", str(usual - 184))
    page.reload()
    edge(name)
    expect(page.locator(rows)).to_have_css("height", f"{usual - 184}px")
    expect(edge(name)).to_have_attribute("aria-valuenow", str(usual - 184))  # also without the focus

    # Full screen: turning a page draws the part again and stays there.
    page.get_by_role("button", name="Full screen").click()
    expect(page.locator(":fullscreen")).to_have_count(1)
    page.get_by_role("button", name="Next").click()
    expect(page.get_by_role("heading", name="Rows 101 to 200")).to_be_visible()
    assert page.evaluate("Boolean(document.fullscreenElement)") and height(rows) > usual - 184
    page.get_by_role("button", name="Leave full screen").click()
    expect(page.locator(":fullscreen")).to_have_count(0)
    assert height(rows) == usual - 184
    edge(name).dblclick()
    assert height(rows) == usual
    edge(name).press("Home")
    assert height(rows) == 160  # its heading and three rows
    edge(name).press("End")
    assert height(rows) <= 2 * page.evaluate("innerHeight")
    edge(name).press("Enter")
    assert height(rows) == usual

    # A chart is drawn anew at its height, and keeps it for another column.
    page.goto(f"{base}#/tall/explore?table=people&q=chart")
    chart = page.locator(".lower-edge:visible").first
    expect(chart).to_be_visible()

    # First drawn at a usual width and then once more at the width it has on the page.
    def drawn():
        wide = "(n) => Math.abs(n.viewBox.baseVal.width - n.clientWidth)"
        end = time.monotonic() + PATIENCE
        while page.locator(".chart-box .plot").first.evaluate(wide) >= 16:
            assert time.monotonic() < end
            page.wait_for_timeout(50)

    drawn()
    before = height(".chart-box .plot")
    drag(chart.get_attribute("aria-label"), 150)
    assert abs(height(".chart-box .plot") - before - 150) <= 3
    page.reload()
    expect(chart).to_be_visible()
    drawn()
    assert abs(height(".chart-box .plot") - before - 150) <= 3
    # The sentence about the chart comes along to the full screen, where the rest of the page is not.
    said = page.locator(".says .lead").first.inner_text()
    page.locator(".chart-box").first.get_by_role("button", name="Full screen").click()
    expect(page.locator(".chart-box:fullscreen .lead")).to_have_text(said)
    page.locator(".chart-box").first.get_by_role("button", name="Leave full screen").click()
    expect(page.locator(".chart-box .lead:visible")).to_have_count(0)

    # The query starts at its lowest height, so the arrow up leaves it there.
    page.goto(f"{base}#/tall/data?view=sql")
    edge("Height of the query").press("ArrowUp")
    assert height(".pad-text") == 160

    page.goto(f"{base}#/tall/data?view=combine")
    page.get_by_role("checkbox", name=re.compile("^other")).check()
    edge("Height of the diagram")
    before = height(".sideways-board")
    drag("Height of the diagram", 90)
    assert height(".sideways-board") == before + 90

    # The network builder: both side panes and the drawing.
    page.goto(f"{base}#/tall/model?view=network&from=empty")
    edge("Width of the blocks").press("ArrowRight")
    edge("Width of the settings").press("ArrowLeft")
    widths = "[...document.querySelectorAll('.net-list, .net-side')].map((n) => n.offsetWidth)"
    assert page.evaluate(widths) == [212, 302]
    edge("Height of the drawing").press("Home")
    assert height(".net-canvas") == 260
    page.locator(".net-tools").get_by_role("button", name="Full screen").click()
    expect(page.locator(":fullscreen")).to_have_count(1)
    assert height(".net-canvas") > 500
    page.locator(".net-tools").get_by_role("button", name="Leave full screen").click()
    expect(page.locator(":fullscreen")).to_have_count(0)
    page.set_viewport_size({"width": 360, "height": 760})
    for view in (
        "data?table=people&view=rows",
        "data?view=combine",
        "explore",
        "model?view=network&from=empty",
    ):
        page.goto(f"{base}#/tall/{view}")
        expect(page.locator(".lower-edge:visible").first).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), view
    assert not problems


def test_several_files_can_be_stopped_or_left_alone(page, workbench, tmp_path):
    """Cancel stops the files that wait. With the dialog closed the import goes on, into the same project."""
    p, other = (lc.create(tmp_path / "projects" / name) for name in ("one", "two"))
    for name in "abc":
        (tmp_path / f"{name}.csv").write_text(f"{name}\n1\n2\n")
    files = [tmp_path / f"{name}.csv" for name in "abc"]
    page.goto(workbench)
    page.get_by_role("link", name="one").first.click()
    page.get_by_role("button", name="Add data…").first.click()
    dialog = page.get_by_role("dialog")
    waiting = []
    page.route(re.compile(r"/uploads\?name=b"), waiting.append)
    page.set_input_files("input[type=file]", files)
    dialog.get_by_role(
        "button", name="b.csv", exact=False
    ).first.click()  # the files are read one after another
    dialog.locator(".look .stage:visible").get_by_role("button", name="Cancel").click()
    expect(dialog.get_by_role("button", name="Read the file")).to_be_visible()
    dialog.get_by_role("button", name="Add 3 tables").click()
    expect(dialog.locator(".go .stage")).to_contain_text("b.csv: Uploading b.csv")
    dialog.locator(".go .stage").get_by_role("button", name="Cancel").click()
    expect(dialog).to_contain_text("Stopped. Nothing was added yet.")
    assert not p.store.manifest()["tables"]

    dialog.get_by_role("button", name="Add 3 tables").click()
    expect(dialog.locator(".go .stage")).to_contain_text("b.csv: Uploading b.csv")
    dialog.get_by_role("button", name="Close", exact=True).click()
    page.goto(page.url.split("#")[0] + "#/two/data")
    expect(page.get_by_role("button", name="Project two")).to_be_visible()
    waiting[-1].continue_()
    expect(page.locator("#toasts")).to_contain_text("3 tables were added.")
    assert sorted(p.store.manifest()["tables"]) == ["a", "b", "c"]
    assert not other.store.manifest()["tables"]
    page.locator("#toasts").get_by_role("link", name="Open").click()
    expect(page.locator("#top .tables")).to_contain_text("c")


def test_tables_are_combined_without_sql(page, workbench, tmp_path):
    """Tick tables, read what matches, change the summary, save, and update after a source changed."""
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    p = lc.create(tmp_path / "projects" / "league")
    for name, text in {
        "players": "nfl_id,name\n9,Ann\n7,Bo\n6,Di\n",
        "track_2023": "nfl_id,s\n7,1\n7,3\n",
        "track_2024": "nfl_id,s\n7,8\n9,2\n",
    }.items():
        (tmp_path / f"{name}.csv").write_text(text)
        p.add(tmp_path / f"{name}.csv")

    page.goto(workbench)
    page.get_by_role("link", name="league").first.click()
    page.get_by_role("link", name="Combine tables").click()
    page.get_by_role("checkbox", name=re.compile("^track_2023")).check()
    expect(page.locator(".lead")).to_contain_text("1 of the 3 rows of players finds a match in track_2023")
    page.get_by_role("button", name="Use it too").click()
    expect(page.locator(".lead")).to_contain_text("2 of the 3 rows of players find a match in track.")
    about = page.get_by_role("group", name="About track")
    expect(about.get_by_role("group", name="Rows that find a match")).to_contain_text("66%")
    about.get_by_role("button", name="Details").click()
    expect(
        about.get_by_role("figure", name="How many rows of players and track find a match")
    ).to_be_visible()
    expect(page.get_by_label("Column of players, match 1")).to_have_value("nfl_id")
    summarize(page, "s", "highest")
    preview = page.get_by_role("region", name="Preview of the result")
    expect(preview.get_by_role("columnheader", name="highest_s")).to_be_visible()
    page.get_by_role("radio", name="Keep them all").check()
    expect(page.get_by_text("Rows of players are repeated: one nfl_id")).to_be_visible()
    page.get_by_role("radio", name="Summarize them").check()
    page.get_by_role("radio", name="Leave them out").check()
    expect(page.locator(".lead")).to_contain_text("The result has 2 rows")
    page.get_by_role("button", name="Save as a new table").click()
    step(page, "Combined tables")
    expect(page.get_by_role("link", name="Change the combination")).to_be_visible()
    assert p.frame("players_track").height == 2

    p.steps("track_2024", [{"op": "filter", "formula": "nfl_id == 9"}])
    page.reload()
    page.get_by_role("button", name="Update this table").click()
    expect(page.get_by_text("Updated players_track. 2 rows now.")).to_be_visible()
    assert p.frame("players_track")["number_of_track"].to_list() == [1, 2]

    page.get_by_role("link", name="Combine tables").click()
    page.get_by_role("radio", name="Put tables under each other").check()
    page.get_by_role("checkbox", name=re.compile("^track_2023")).check()
    page.get_by_role("button", name="Use it too").click()
    expect(page.locator(".lead")).to_contain_text("The result has 3 rows and 3 columns. Every row is kept.")
    page.get_by_text("For experts: the SQL behind this").click()
    page.get_by_role("button", name="Change it as SQL").click()
    expect(page.get_by_label("Query", exact=True)).to_have_value(re.compile("UNION ALL BY NAME"))
    expect(page.get_by_role("heading", name="Written by hand")).to_be_visible()
    assert not problems


def test_numbered_columns_become_rows_and_come_back(page, workbench, tmp_path):
    """One table is enough. The size and five rows show first, and the table is made again after a change."""
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    p = lc.create(tmp_path / "projects" / "trial")
    rows = "".join(f"p{i},{i},{i + 1},\n" for i in range(6))
    (tmp_path / "study.csv").write_text("patient_id,pain_1,pain_2,pain_3\n" + rows + "p9,1,1,1\n")
    p.add(tmp_path / "study.csv")

    page.goto(workbench)
    page.get_by_role("link", name="trial").first.click()
    page.get_by_role("link", name="Combine tables").click()
    page.get_by_role("link", name="Turn columns into rows, or back").click()
    page.get_by_role("checkbox", name=re.compile("^pain 3 columns")).check()
    page.get_by_label("Name for the number").fill("visit")
    page.get_by_label("Name for the number").press("Tab")
    expect(page.locator(".lead")).to_have_text("Each row becomes 3, one per visit. 3 columns become 1.")
    expect(page.get_by_text("7 rows and 4 columns become 21 rows and 3 columns.")).to_be_visible()
    page.get_by_role("checkbox", name="Leave out rows where all of them are blank").check()
    expect(page.get_by_text("become 15 rows and 3 columns.")).to_be_visible()
    page.get_by_role("button", name="Save as a new table").click()
    step(page, "Reshaped table")
    expect(page.get_by_role("link", name="Change the shape")).to_be_visible()
    assert p.frame("study_long").columns[1:] == ["patient_id", "visit", "pain"]

    p.steps("study", [{"op": "filter", "formula": "pain_1 > 0"}])
    page.reload()
    page.get_by_role("button", name="Update this table").click()
    expect(page.get_by_text("Updated study_long. 13 rows now.")).to_be_visible()

    page.goto(workbench.split("#")[0] + "#/trial/data?view=combine&how=reshape&table=study_long")
    page.get_by_role("radio", name=re.compile("Make one column per value")).check()
    page.get_by_role("combobox", name="Make one column per value of").select_option("visit")
    page.get_by_role("group", name="What fills the new columns?").get_by_role("checkbox", name="pain").check()
    expect(page.locator(".lead")).to_have_text("One row per patient_id, with 3 new columns.")
    expect(
        page.get_by_role("region", name="After").get_by_role("columnheader", name="pain_3")
    ).to_be_visible()
    assert not problems


def test_units_and_dates_with_two_meanings_are_put_right(page, workbench, tmp_path):
    p = lc.create(tmp_path / "projects" / "trial")
    lines = [f"{50 + i % 40} {'kg' if i % 9 else 'lb'},0{i % 9 + 1}/04/2024 10:00" for i in range(60)]
    (tmp_path / "study.csv").write_text("weight,visit\n" + "\n".join(lines) + "\n")
    p.add(tmp_path / "study.csv")
    page.goto(workbench)
    page.goto(workbench.split("#")[0] + "#/trial/data?table=study&view=clean&show=found")
    expect(page.get_by_text("weight holds numbers with units: 53 kg, 7 lb")).to_be_visible()
    page.get_by_role("button", name="4 January 2024").click()
    page.get_by_role("button", name="Save this fix").click()
    expect(page.get_by_text("Undo the last fix")).to_be_visible()
    assert str(p.frame("study")["visit_as_date"][0]) == "2024-01-04 10:00:00"

    page.goto(workbench.split("#")[0] + "#/trial/data?table=study")
    page.get_by_label("Type of weight").select_option("units")
    expect(page.get_by_role("combobox", name="Turn everything into")).to_have_value("kg")
    page.get_by_role("combobox", name="Turn everything into").select_option("lb")
    page.get_by_role("button", name="Show what changes").click()
    page.get_by_role("button", name="Save this fix").click()
    expect(page.get_by_text("Changes (2)")).to_be_visible()
    assert p.frame("study")["weight_in_lb"][0] == 50


def test_a_formula_answers_while_it_is_written_and_can_be_changed(page, workbench, tmp_path):
    p = lc.create(tmp_path / "projects" / "trial")
    lines = [f"{1950 + i % 50}-03-1{i % 9},2024-06-{i % 28 + 1:02},{i % 7}" for i in range(60)]
    (tmp_path / "people.csv").write_text("born,Seen on,dose\n" + "\n".join(lines) + "\n")
    p.add(tmp_path / "people.csv")
    page.goto(workbench)
    page.goto(workbench.split("#")[0] + "#/trial/data?table=people&view=clean")
    page.get_by_role("button", name="Write a formula").click()
    page.get_by_label("New column").fill("age")
    box, answer = page.get_by_label("Formula", exact=True), page.locator(".formula-answer")
    box.click()
    page.keyboard.type("years")
    expect(page.get_by_role("option", name="years_between")).to_be_visible()
    page.keyboard.press("Enter")
    expect(box).to_have_value("years_between(born, [Seen on])")
    expect(answer).to_contain_text("Gives a number")
    expect(answer.get_by_role("cell", name="74").first).to_be_visible()
    box.fill("years_between(bron, [Seen on])")
    expect(answer).to_contain_text("Did you mean born?")
    expect(page.locator(".pad .is-wrong")).to_have_text("bron")
    box.press("End")
    page.keyboard.type(" + ye")  # Tab leaves the box, also while names are suggested
    expect(page.get_by_role("option").first).to_be_visible()
    page.keyboard.press("Tab")
    expect(box).not_to_be_focused()
    box.fill("sum(dose)")
    expect(answer.get_by_role("link", name="Combine tables")).to_be_visible()
    box.fill("years_between(born, [Seen on])")
    page.get_by_role("button", name="Show what changes").click()
    page.get_by_role("button", name="Save this fix").click()
    page.get_by_role("button", name="Changes (1)").click()
    page.get_by_role("button", name="Change step 1").click()
    expect(page.get_by_role("heading", name="Change fix 1")).to_be_visible()
    expect(box).to_have_value("years_between(born, [Seen on])")
    box.fill("months_between(born, [Seen on])")
    page.get_by_role("button", name="Show what changes").click()
    page.get_by_role("button", name="Save this fix").click()
    expect(page.locator("b", has_text="Fix 1 of people is changed.")).to_be_visible()
    assert p.store.table_entry("people")["steps"] == [
        {"op": "derive", "name": "age", "formula": "months_between(born, [Seen on])"}
    ]


def test_a_rule_warns_and_shows_its_rows(page, workbench, tmp_path):
    p = lc.create(tmp_path / "projects" / "trial")
    lines = [
        f"2024-02-{i % 28 + 1:02},{'2024-01-05' if i < 3 else '2024-03-20' if i > 5 else ''}"
        for i in range(60)
    ]
    (tmp_path / "stays.csv").write_text("admitted,discharged\n" + "\n".join(lines) + "\n")
    p.add(tmp_path / "stays.csv")
    page.goto(workbench)
    page.goto(workbench.split("#")[0] + "#/trial/data?table=stays&view=clean")
    page.get_by_role("button", name="Keep or remove rows").click()
    page.get_by_label("What to do").select_option("rule")
    page.get_by_label("Column", exact=True).first.select_option("discharged")
    page.get_by_label("Test", exact=True).first.select_option(">=")
    page.get_by_label("Compare with").first.select_option("column")
    page.get_by_role("button", name="Show what changes").click()
    expect(page.locator("p.lead", has_text="3 of 60 rows break this.")).to_be_visible()
    expect(page.get_by_role("cell", name="2024-01-05").first).to_be_visible()
    page.get_by_role("button", name="Save this rule").click()
    expect(page.get_by_text("Changes (1)")).to_be_visible()
    assert p.store.manifest()["tables"]["stays"]["rules"] == [{"formula": "discharged >= admitted"}]
    assert p.frame("stays").height == 60

    page.goto(workbench.split("#")[0] + "#/trial/data?table=stays&view=clean&show=found")
    expect(page.get_by_text("3 of 60 rows break the rule discharged >= admitted")).to_be_visible()
    page.get_by_role("button", name="Show the rows").click()
    expect(page.get_by_text("What breaks this rule")).to_be_visible()
    page.get_by_role("button", name="Changes (1)").click()
    page.get_by_role("button", name="Undo rule 1").click()
    expect(page.locator("b", has_text="The rule is gone.")).to_be_visible()
    assert "rules" not in p.store.manifest()["tables"]["stays"]


def test_cleaning_on_a_phone_begins_with_the_columns(page, workbench, tmp_path):
    p = lc.create(tmp_path / "projects" / "trial")
    (tmp_path / "study.csv").write_text("city,n\n" + "Oslo,1\nOSLO,2\nRome,3\n" * 20)
    p.add(tmp_path / "study.csv")
    page.set_viewport_size({"width": 390, "height": 800})
    page.goto(workbench)
    page.goto(workbench.split("#")[0] + "#/trial/data?table=study&view=clean")
    page.get_by_role("checkbox", name="city").check()
    assert page.get_by_role("columnheader", name=re.compile("Column")).bounding_box()["y"] < 700
    expect(page.get_by_role("button", name="Replace values…")).to_be_hidden()
    page.get_by_text("Choose a fix for 1 column").click()
    page.get_by_role("button", name="Replace values…").click()
    form = page.get_by_role("button", name="Show what changes")
    expect(form).to_be_in_viewport()
    page.get_by_role("button", name="← All fixes").click()
    expect(page.get_by_text("Choose a fix for 1 column")).to_be_in_viewport()


@pytest.fixture
def clinic(page, workbench, tmp_path):
    """The SQL page of a project with patients and their visits. Problems in the console fail the test."""
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    p = lc.create(tmp_path / "projects" / "clinic")
    for name, text in {
        "patients": "id,city,age\n1,Rome,30\n2,Oslo,50\n3,Rome,40\n4,Lima,70\n",
        "visits": "id,score\n1,5\n1,7\n2,9\n",
    }.items():
        (tmp_path / f"{name}.csv").write_text(text)
        p.add(tmp_path / f"{name}.csv")
    page.goto(workbench)
    page.goto(f"{workbench.split('#')[0]}#/clinic/data?view=sql&table=patients")
    expect(page.get_by_role("heading", name="4 rows", exact=True)).to_be_visible()
    yield page
    # The browser itself reports the answer to a query with a mistake in it.
    assert not [p for p in problems if "422" not in p]


def test_choices_write_the_query_and_read_it_back(clinic):
    """Tables, a summary, a condition and an order from lists. A typed change comes back in the choices."""
    page, pad = clinic, clinic.get_by_label("Query", exact=True)
    result = page.get_by_role("region", name="Result of the query")
    page.get_by_role("radio", name="A summary").check()
    page.get_by_role("button", name="+ Choose a column").click()
    page.get_by_label("Group by", exact=True).select_option(label="city")
    expect(pad).to_have_value("SELECT\n  city,\n  count(*) AS number_of_rows\nFROM patients\nGROUP BY city")
    expect(result.get_by_role("row", name="Rome 2")).to_be_visible()
    expect(page.get_by_role("figure", name="number_of_rows by city")).to_be_visible()

    page.get_by_role("button", name="+ Add a condition").click()
    page.get_by_label("Column to look at", exact=True).select_option(label="age")
    page.get_by_label("Condition", exact=True).select_option(label="is more than")
    page.get_by_label("Value", exact=True).fill("35")
    expect(pad).to_have_value(re.compile("WHERE age > 35"))
    expect(result.get_by_role("row", name="Rome 1")).to_be_visible()

    pad.fill("SELECT * FROM patients WHERE age > 45 ORDER BY age DESC LIMIT 1")
    expect(page.get_by_label("Value", exact=True)).to_have_value("45")
    expect(page.get_by_label("At most this many lines")).to_have_value("1")
    expect(page.get_by_role("radio", name="Rows")).to_be_checked()
    expect(result.get_by_role("row", name="4 Lima 70")).to_be_visible()

    page.get_by_role("button", name="Fold Which rows").click()
    expect(page.get_by_label("Value", exact=True)).to_be_hidden()
    expect(page.get_by_text("1 condition", exact=True)).to_be_visible()
    page.get_by_role("button", name="Open Which rows").click()

    by_hand = "SELECT city, rank() OVER (ORDER BY age) AS place FROM patients"
    pad.fill(by_hand)
    expect(page.get_by_role("heading", name="Written by hand")).to_be_visible()
    expect(pad).to_have_value(by_hand)
    pad.press("Control+Enter")
    expect(result.get_by_role("columnheader", name="place")).to_be_visible()
    page.get_by_role("button", name="Start again with choices").click()
    expect(pad).to_have_value("SELECT *\nFROM patients")
    page.get_by_role("button", name="Saved and recent…").click()
    page.get_by_role("dialog").get_by_role("button", name=by_hand).click()
    expect(pad).to_have_value(by_hand)


def test_clicked_names_land_where_they_belong(clinic):
    """The names used to be glued together after the last word: FROM patientsagecity."""
    page, pad = clinic, clinic.get_by_label("Query", exact=True)
    page.get_by_role("button", name="Tables and columns").click()
    page.get_by_text("3 columns", exact=True).click()
    page.get_by_role("button", name="age number").or_(page.get_by_role("button", name="age integer")).click()
    page.get_by_role("button", name=re.compile("^city ")).click()
    expect(pad).to_have_value("SELECT age, city\nFROM patients")
    page.get_by_label("Search tables and columns").fill("score")
    page.get_by_role("button", name=re.compile("^score ")).click()
    expect(pad).to_have_value(
        "SELECT age, city, visits.score\nFROM patients\nLEFT JOIN visits ON patients.id = visits.id"
    )
    expect(page.get_by_role("heading", name="5 rows", exact=True)).to_be_visible()


def test_the_pad_suggests_and_explains(clinic):
    page, pad = clinic, clinic.get_by_label("Query", exact=True)
    pad.fill("")
    pad.press_sequentially("SELECT ci")
    expect(page.get_by_role("option", name=re.compile("^city"))).to_be_visible()
    pad.press("Enter")
    pad.press_sequentially(" FROM pat")
    pad.press("Tab")
    pad.press_sequentially(" WHERE city = 'R")
    page.get_by_role("option", name=re.compile("^Rome")).click()
    expect(pad).to_have_value("SELECT city FROM patients WHERE city = 'Rome'")
    expect(page.get_by_role("heading", name="2 rows", exact=True)).to_be_visible()

    late = []
    page.route("**/actions/suggest_link", late.append)
    page.get_by_label("Add another table").select_option("visits")
    expect(page.get_by_role("heading", name="How the tables belong together")).to_be_visible()
    pad.fill("SELECT agee FROM patients")
    pad.press("Control+Enter")
    # Run right after typing: the choices must not stay at the query before, or the next click would bring it back.
    expect(page.get_by_role("heading", name="How the tables belong together")).to_have_count(0)
    expect(
        page.locator("#main").get_by_text('There is no column "agee". Did you mean "age"?')
    ).to_be_visible()
    with page.expect_response("**/actions/suggest_link"):
        late[0].continue_()  # the link is known only now, and must not write the query again
    page.wait_for_timeout(300)
    expect(pad).to_have_value("SELECT agee FROM patients")
    page.get_by_role("button", name="Write age", exact=True).click()
    expect(pad).to_have_value("SELECT age FROM patients")
    expect(page.get_by_role("heading", name="4 rows", exact=True)).to_be_visible()

    page.get_by_role("button", name="Save query…").click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_role("textbox").fill("Ages")
    dialog.get_by_role("button", name="Save").click()
    page.get_by_role("button", name="Examples…").click()
    dialog.get_by_role("button", name="How many rows per city?").click()
    expect(pad).to_have_value(re.compile("GROUP BY city"))
    page.get_by_role("button", name="Saved and recent…").click()
    dialog.get_by_role("button", name=re.compile("^Ages")).click()
    expect(pad).to_have_value("SELECT age FROM patients")


PLACED = [
    # the query with | at the caret, the column that is clicked, and what comes out
    ("|", "patients.age", "SELECT age|\nFROM patients"),
    ("SELECT * FROM patients|", "patients.age", "SELECT age| FROM patients"),
    ("SELECT id FROM patients|", "patients.age", "SELECT id, age| FROM patients"),
    ("SELECT id|, city FROM patients", "patients.age", "SELECT id, age|, city FROM patients"),
    ("SELECT id FROM patients|", "patients.id", "SELECT id| FROM patients"),
    ("SELECT id FROM patients WHERE |", "patients.age", "SELECT id FROM patients WHERE age|"),
    ("SELECT avg(|) FROM patients", "patients.age", "SELECT avg(age|) FROM patients"),
    ("SELECT id FROM patients GROUP BY id|", "patients.age", "SELECT id FROM patients GROUP BY id, age|"),
    ("SELECT id FROM patients p|", "patients.Blood type", 'SELECT id, "Blood type"| FROM patients p'),
    ("SELECT p.*, v.* FROM patients p JOIN visits v ON p.id = v.id|", "visits.score",
     "SELECT v.score| FROM patients p JOIN visits v ON p.id = v.id"),
]  # fmt: skip
TIDIED = [
    ("select a,b from t where a>1 and b between 1 and 2 -- why",
     "SELECT\n  a,\n  b\nFROM t\nWHERE a > 1\n  AND b BETWEEN 1 AND 2 -- why"),
    ("select 'from  where' as \"group by\" from t", "SELECT 'from  where' AS \"group by\"\nFROM t"),
]  # fmt: skip


def test_the_text_of_a_query(page, workbench):
    page.goto(workbench)
    run = """async ({ placed, tidied }) => {
      const { placeColumn, tidy } = await import(new URL("sql-text.js", document.querySelector("script[src]").src));
      const tables = { patients: { types: { id: "id", city: "category", age: "number", "Blood type": "category" }, derived: [] },
        visits: { types: { id: "id", score: "number" }, derived: [] } };
      return [placed.map(([text, name]) => {
        const at = text.indexOf("|"), [table, column] = name.split(".");
        const { sql, caret } = placeColumn(text.replace("|", ""), [at, at], table, column, { tables, reserved: new Set(["select"]), link: null });
        return `${sql.slice(0, caret)}|${sql.slice(caret)}`;
      }), tidied.map(([text]) => tidy(text))];
    }"""
    placed, tidied = page.evaluate(run, {"placed": PLACED, "tidied": TIDIED})
    assert placed == [after for _, _, after in PLACED]
    assert tidied == [after for _, after in TIDIED]


def test_tables_are_linked_on_a_diagram(page, workbench, tmp_path):
    """Several kinds of tables at once: suggested lines, lines drawn with the mouse and the keyboard, and saving."""
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    p = lc.create(tmp_path / "projects" / "league")
    for name, text in {
        "players": "nfl_id,name,coach\n9,Ann,1\n7,Bo,2\n6,Di,2\n",
        "plays": "play,nfl_id,game_id,yards\n1,7,1,5\n2,7,2,7\n3,9,2,2\n",
        "games": "game_id,week\n1,3\n2,4\n",
        "trainers": "person,years\n1,10\n2,20\n",
    }.items():
        (tmp_path / f"{name}.csv").write_text(text)
        p.add(tmp_path / f"{name}.csv")

    def column(table, name):
        return page.get_by_role("group", name=table, exact=True).get_by_role("button", name=name, exact=True)

    page.goto(workbench)
    page.get_by_role("link", name="league").first.click()
    page.get_by_role("link", name="players").first.click()
    page.get_by_role("link", name="Combine tables").click()
    for name in ("plays", "games", "trainers"):
        page.get_by_role("checkbox", name=re.compile(f"^{name}")).check()
    line = page.get_by_role("button", name=re.compile("^Remove the line"))
    about = page.get_by_role("group", name="About trainers")
    expect(about).to_contain_text("Not linked yet")
    about.get_by_role("button", name="Details").click()
    expect(about).to_contain_text("trainers is not linked to the other tables, so it is left out.")
    expect(line).to_have_count(2)  # plays to players, and games to plays
    expect(page.get_by_role("group", name="About plays")).to_contain_text("66%")
    expect(page.get_by_role("group", name="About games")).to_contain_text("Linked to plays.")

    # With the mouse.
    column("players", "coach").scroll_into_view_if_needed()
    start, end = column("trainers", "person").bounding_box(), column("players", "coach").bounding_box()
    page.mouse.move(start["x"] + 20, start["y"] + 8)
    page.mouse.down()
    page.mouse.move(start["x"] - 30, start["y"] - 10, steps=3)
    page.mouse.move(end["x"] + 20, end["y"] + 8, steps=5)
    page.mouse.up()
    expect(page.locator(".lead")).to_contain_text("one row for each row of players")
    expect(line).to_have_count(3)
    expect(page.get_by_label("Column of players, match 1")).to_have_value("coach")

    # Take a line away, and draw it again with the keyboard.
    page.get_by_role("button", name="Remove the line between nfl_id and nfl_id").click()
    for name in ("plays", "games"):
        expect(page.get_by_role("group", name=f"About {name}")).to_contain_text("Not linked yet")
    column("players", "nfl_id").press("Enter")
    expect(page.get_by_text("Now choose the column of another table")).to_be_visible()
    column("plays", "nfl_id").press("Enter")
    expect(line).to_have_count(3)
    expect(
        page.get_by_role("button", name="Remove average of week", exact=True)
    ).to_be_visible()  # passed on by games
    summarize(page, "week", "highest")
    preview = page.get_by_role("region", name="Preview of the result")
    expect(preview.get_by_role("columnheader", name="highest_week")).to_be_visible()
    page.get_by_role(
        "button", name=re.compile("^trainers 2 rows")
    ).click()  # the settings are those of the chosen table
    expect(page.get_by_role("group", name="Columns to add from trainers")).to_be_visible()
    page.get_by_role("button", name="Save as a new table").click()
    step(page, "Combined tables")
    page.get_by_role("link", name="Change the combination").click()
    expect(line).to_have_count(3)
    wide = p.query("SELECT name, number_of_plays, highest_week, years FROM players_combined")
    assert wide.rows() == [("Ann", 1, 4, 10), ("Bo", 2, 4, 20), ("Di", 0, None, 20)]
    assert not problems


def test_a_combination_is_tried_on_rows_that_the_user_chooses(page, workbench, tmp_path):
    """First, random and certain rows of the result, before anything is saved."""
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    p = lc.create(tmp_path / "projects" / "league")
    for name, text in {
        "players": "nfl_id,name\n" + "".join(f"{i},Player {i}\n" for i in range(300)),
        "plays": "nfl_id,yards\n" + "".join(f"{i % 300},{i}\n" for i in range(900)),
    }.items():
        (tmp_path / f"{name}.csv").write_text(text)
        p.add(tmp_path / f"{name}.csv")

    page.goto(workbench)
    page.get_by_role("link", name="league").first.click()
    page.get_by_role("link", name="players").first.click()
    page.get_by_role("link", name="Combine tables").click()
    page.get_by_role("checkbox", name=re.compile("^plays")).check()
    preview = page.get_by_role("region", name="Preview of the result")
    expect(page.get_by_text("The first 100 rows of players.")).to_be_visible()
    expect(preview.locator("tbody tr")).to_have_count(100)
    page.get_by_role("radio", name="Random rows of players").check()
    expect(page.get_by_text("100 random rows of players.")).to_be_visible()
    before = preview.inner_text()
    page.get_by_role("button", name="Other random rows").click()
    expect(preview).not_to_have_text(before, use_inner_text=True)
    page.get_by_role("spinbutton", name="How many rows").fill("250")
    page.get_by_role("spinbutton", name="How many rows").press("Enter")
    expect(page.get_by_text("Rows 1 to 100 of 250")).to_be_visible()
    page.get_by_role("button", name="Next").click()
    expect(page.get_by_text("Rows 101 to 200 of 250")).to_be_visible()
    page.get_by_role("radio", name="Rows with certain values").check()
    page.locator('label.field:has(> span:text-is("Column")) select').select_option("name")
    page.get_by_label("Values, one per line").fill("player 7\nPlayer 290\nNobody")
    page.get_by_role("button", name="Show these rows").click()
    expect(page.get_by_text("2 rows of players with player 7 or Player 290 in name.")).to_be_visible()
    expect(page.get_by_text("players has no Nobody in name.")).to_be_visible()
    expect(preview.locator("tbody tr")).to_have_count(2)
    page.get_by_role("radio", name="Leave them out").check()  # the sample stays when the combination changes
    expect(page.get_by_text("All 300 rows, not only the sample.")).to_be_visible()
    expect(preview.locator("tbody tr")).to_have_count(2)
    page.get_by_role("button", name="Save as a new table").click()
    step(page, "Combined tables")
    expect(page.get_by_role("link", name="Change the combination")).to_be_visible()
    assert p.frame("players_plays").height == 300
    assert not problems


def test_removing_a_table_and_freeing_its_space(page, workbench, csv, tmp_path):
    """Remove a table that a run needs, read the warning, delete the files, and still open the run."""
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    project = lc.create(tmp_path / "projects" / "demo", task="classification")
    project.add(csv)
    project.steps("people", [{"op": "filter", "formula": "income > 10"}])
    project.steps("people", [])
    project.frame("people")
    project.roles("people", left="target", id="id", branch="ignore", day="ignore")
    project.split("people")
    project.train("logistic")
    page.goto(workbench)
    page.get_by_role("link", name="demo").first.click()
    page.get_by_role("link", name="Disk space").click()
    expect(page.get_by_role("region", name="Safe to delete")).to_contain_text("Old working copies")
    expect(page.get_by_label("Select Old working copies")).to_be_checked()
    page.get_by_role("link", name="Back to the tables").click()

    step(page, "File")
    page.get_by_role("button", name="Details…").click()
    page.get_by_role("button", name="Remove this table…").click()
    asked = page.get_by_role("dialog", name="Remove people?")
    expect(asked).to_contain_text("Training needs a new split")
    expect(asked).to_contain_text("1 run used it")
    asked.get_by_role("button", name="Remove table").click()
    page.get_by_role("link", name="Open", exact=True).click()
    kept = page.get_by_role("region", name="Think before you delete")
    expect(kept).to_contain_text("can no longer be")
    page.get_by_label("Select people").check()
    page.get_by_role("button", name="Delete for good…").click()
    sure = page.get_by_label("I understand what is lost")
    page.get_by_role("dialog").get_by_role("button", name="Delete for good").click()
    expect(page.get_by_role("dialog")).to_be_visible()  # nothing happens before the box is ticked
    sure.check()
    page.get_by_role("dialog").get_by_role("button", name="Delete for good").click()
    expect(page.get_by_text("Nothing to clean up")).to_be_visible()
    assert project.disk_space()["items"] == []
    assert not problems

    page.goto(page.url.split("#")[0] + "#/demo/model?run=0001")
    expect(page.get_by_text("The rows behind this run were deleted")).to_be_visible()
    expect(page.get_by_role("heading", name="Run 0001")).to_be_visible()


def test_a_project_for_analysis_shows_and_offers_the_uses_that_count_there(page, workbench, tmp_path):
    (tmp_path / "t.csv").write_text(
        "person,day,heavy,value\n" + "".join(f"p{i % 5},2024-01-{i % 28 + 1:02},1.5,{i}\n" for i in range(40))
    )
    project = lc.create(tmp_path / "projects" / "demo", task="analysis")
    project.add(tmp_path / "t.csv", name="visits")
    project.roles("visits", person="group", heavy="weight")
    page.goto(workbench)
    page.get_by_role("link", name="demo").first.click()
    page.get_by_role("navigation", name="Tables").get_by_role("link", name="visits").click()

    def shown(column):
        return page.get_by_label(f"{column} is used as", exact=True)

    expect(shown("person").locator("option:checked")).to_have_text("Group: rows that belong together")
    expect(shown("heavy").locator("option:checked")).to_have_text("Weight of the row")  # set from Python
    expect(shown("value").locator("option", has_text="Weight")).to_have_count(0)
    shown("day").select_option("time")
    page.keyboard.press("Control+s")
    expect(page.locator(".savebar")).to_have_count(0)  # gone only once the save is done
    expect(shown("day").locator("option:checked")).to_have_text("Time: the date of the row")
    assert project.store.manifest()["tables"]["visits"]["roles"]["day"] == "time"


def test_a_table_is_removed_from_the_menu(page, workbench, csv, tmp_path):
    """By pointer and by keys, never without a question, and without losing what is typed on the page."""
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    project = lc.create(tmp_path / "projects" / "demo", task="analysis")
    for name in ("first", "second", "third"):
        project.add(csv, name=name)
    project.save_query("SELECT * FROM second", "copy")
    page.goto(workbench)
    page.get_by_role("link", name="demo").first.click()
    menu = page.get_by_role("navigation", name="Tables")

    def tables():
        return project.store.manifest()["tables"]

    def line(name):
        return menu.get_by_role("listitem").filter(has=page.get_by_role("link", name=name))

    def bin_of(name):
        return menu.get_by_role("button", name=f"Remove the table {name}")

    menu.get_by_role("link", name="first").click()
    expect(page.get_by_role("heading", name="first", level=1)).to_be_visible()
    expect(bin_of("second")).to_have_css("opacity", "0")
    line("second").hover()
    expect(bin_of("second")).to_have_css("opacity", "1")
    bin_of("second").click()
    asked = page.get_by_role("dialog", name="Remove second?")
    expect(asked).to_contain_text("copy was made from it")
    asked.get_by_role("button", name="Cancel").click()
    assert "second" in tables()

    # The page shows another table, so a change that is not saved yet stays.
    page.get_by_label("branch is used as").select_option("ignore")
    line("second").hover()
    bin_of("second").click()
    asked.get_by_role("button", name="Remove table").click()
    expect(line("second")).to_have_count(0)
    expect(page.get_by_label("branch is used as")).to_have_value("ignore")
    assert sorted(tables()) == ["copy", "first", "third"]

    # With the keys, and the open table itself: another one takes its place.
    menu.get_by_role("link", name="first").focus()
    page.keyboard.press("Tab")
    expect(bin_of("first")).to_be_focused()
    expect(bin_of("first")).to_have_css("opacity", "1")
    page.keyboard.press("Enter")
    expect(page.get_by_role("dialog").get_by_role("button", name="Cancel")).to_be_focused()
    page.get_by_role("dialog", name="Remove first?").get_by_role("button", name="Remove table").press("Enter")
    expect(line("first")).to_have_count(0)
    expect(page.get_by_role("heading", level=1)).to_have_text("third")
    expect(page.get_by_role("heading", level=1)).to_be_focused()

    # The last ones, from a page that is not about one table.
    page.get_by_role("link", name="Disk space").click()
    for name in ("copy", "third"):
        line(name).hover()
        bin_of(name).click()
        page.get_by_role("dialog").get_by_role("button", name="Remove table").click()
        expect(line(name)).to_have_count(0)
    expect(page.get_by_role("region", name="Think before you delete")).to_contain_text("third")
    assert not tables()
    assert not problems


@pytest.mark.parametrize("sure", [True, False])
def test_repeated_rows_beside_a_row_number_are_removed(page, workbench, tmp_path, sure):
    """The row number differs in every row, so the other columns say which rows are the same."""
    rng = np.random.default_rng(5)
    if sure:
        x = pl.DataFrame({c: rng.normal(size=300).round(4) for c in "abc"})
    else:  # more equal rows than chance makes, and not many more
        x = pl.DataFrame({c: rng.integers(0, high, 1000) for c, high in (("a", 40), ("b", 40), ("c", 9))})
    df = pl.concat([x, x.sample(200, seed=2)]).with_row_index("nr", offset=1)
    df.write_csv(tmp_path / "mix.csv")
    p = lc.create(tmp_path / "projects" / "mix", task="analysis")
    p.add(tmp_path / "mix.csv")
    page.goto(workbench)
    page.get_by_role("link", name="mix").first.click()
    page.get_by_role("button", name="Clean this table").click()
    page.get_by_role("button", name=re.compile("^Found")).click()
    if sure:  # shows what changes at once
        page.get_by_role("button", name=re.compile("^Fix: 200 rows are exact copies")).click()
    else:
        expect(page.get_by_text("If they are different things with the same values")).to_be_visible()
        page.get_by_role("button", name=re.compile("^Remove them: ")).click()
        page.get_by_role("button", name="Show what changes").click()
    page.get_by_role("button", name="Save this fix").click()
    expect(page.locator(".clean-state")).to_contain_text("Saved in mix as fix 1")
    entry = lc.open(tmp_path / "projects" / "mix").store.table_entry("mix")
    assert entry["steps"] == [{"op": "dedupe", "columns": ["a", "b", "c"]}]


def test_cleaning_and_preparing_without_a_formula(page, workbench, tmp_path):
    """What a beginner does: open the table, see what is wrong, fix it, add a column, choose the preparation."""
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    rows = range(80)
    pl.DataFrame(
        {
            "round": [None if i % 4 == 0 else 1 + i % 7 for i in rows],  # also the name of a function
            "college name": [["Ohio State", "Ohio State", "OHIO STATE", "Rome"][i % 4] for i in rows],
            "height": [999 if i % 20 == 0 else 68 + i % 12 for i in rows],
            "made": ["yes" if i % 5 else "no" for i in rows],
        }
    ).write_csv(tmp_path / "players.csv")
    p = lc.create(tmp_path / "projects" / "nfl", task="classification")
    p.add(tmp_path / "players.csv")
    p.roles("players", made="target")

    def click(name):
        page.get_by_role("button", name=name).click()

    def field(label):
        return page.locator(f'.panel label.field:has(> span:text-is("{label}")) > :nth-child(2)').first

    def save():
        click("Save this fix")
        expect(page.locator(".clean-state")).to_contain_text("Saved in players as fix")
        expect(page.get_by_role("group", name="Ticked columns")).to_be_visible()

    page.goto(workbench)
    page.get_by_role("link", name="nfl").first.click()
    click("Clean this table")
    click(re.compile("^Found"))
    click(re.compile("^Fix: college name spells"))
    expect(page.get_by_text("Are these the same? 1 group, none ticked.")).to_be_visible()
    page.locator(".panel").get_by_role("checkbox", name=re.compile("OHIO")).check()
    click("Show what changes")
    expect(page.locator(".outcome .lead")).to_have_text(
        "20 values in college name would change. No row is lost."
    )
    expect(page.get_by_role("figure", name="college name after")).to_be_visible()
    save()
    click(re.compile("^Fix: height is 999"))
    save()

    click("Clear")
    click("Put numbers into groups…")
    field("Column").select_option("round")
    field("Limits").fill("5, 3")
    click("Show what changes")
    expect(page.locator(".panel .notice")).to_contain_text("from low to high")
    field("Limits").fill("3, 5")
    click("Show what changes")
    expect(page.locator(".outcome .lead")).to_have_text("The new column has a value in 60 of 80 rows.")
    save()

    click("Keep or remove rows…")
    field("What to do").select_option("remove")
    page.get_by_label("Column", exact=True).select_option("round")
    page.get_by_label("Test", exact=True).select_option(">")
    page.get_by_label("Value", exact=True).fill("6")
    click("+ Another condition")
    page.get_by_label("Column", exact=True).nth(1).select_option("college name")
    page.get_by_label("Value", exact=True).nth(1).fill("Rome")
    click("Show what changes")
    expect(page.locator(".outcome .lead")).to_contain_text("of 80 go")
    save()
    page.get_by_role("link", name="Back to players").click()

    df = p.frame("players")
    assert set(df["college name"]) == {"Ohio State", "Rome"} and df["height"].max() == 79
    assert set(df["round group"]) == {"under 3", "3 to under 5", "5 and over", None}
    assert df.filter((pl.col("round") > 6) & (pl.col("college name") == "Rome")).is_empty()
    assert df["round"].null_count() == 20  # a blank is not "more than 6", so its row stays

    step(page, "Prepare for models")
    click("Scale, fill, encode…")
    page.get_by_label("Automatic").check()
    page.get_by_role("dialog").get_by_role("button", name="Save", exact=True).click()
    expect(page.get_by_text("The training rows decide what each column needs.")).to_be_visible()
    p.split("players")
    page.get_by_role("navigation").get_by_role("link", name="Model").click()
    page.get_by_text("Preparation", exact=True).click()
    long_tails = page.locator('label.field:has(> span:text-is("Pull in long tails")) > select')
    expect(long_tails).to_have_value("auto")
    assert not problems


def test_what_was_saved_is_shown_and_can_be_undone(page, workbench, tmp_path):
    """Also after test rows were set aside, when the rows of the split no longer show the table."""
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    rows = range(100)
    pl.DataFrame(
        {
            "round": [None if i % 4 == 0 else i for i in rows],
            "league": ["NFL"] * 100,
            "starts": [["yes", "no"][i % 3 == 0] for i in rows],
        }
    ).write_csv(tmp_path / "players.csv")
    p = lc.create(tmp_path / "projects" / "nfl", task="classification")
    p.add(tmp_path / "players.csv")
    p.roles("players", starts="target")
    p.split("players")
    dialog, main = page.get_by_role("dialog"), page.locator("#main")

    def click(name, place=page):
        place.get_by_role("button", name=name, exact=True).first.click()

    page.goto(workbench)
    page.get_by_role("link", name="nfl").first.click()
    click("Clean this table")
    saved = page.locator(".clean-state").get_by_role("status")
    expect(saved).to_have_text("Nothing is changed in players yet.")
    click("Remove rows with blanks…")
    page.get_by_label("Tick round", exact=True).check()
    click("Show what changes")
    click("Save this fix")
    expect(saved).to_have_text("Saved in players as fix 1. 25 rows removed, 75 left. Undo the last fix")
    click("Undo the last fix")
    expect(saved).to_have_text("Undone. players has no fixes left.")
    assert p.store.table_entry("players")["steps"] == []
    p.steps("players", [{"op": "drop_missing", "columns": ["round"]}])
    p.roles("players", league="ignore")
    page.get_by_role("link", name="Back to players").click()

    expect(main.locator(".head")).to_contain_text(
        "75 rows and 3 columns, after 1 change (100 rows as imported)"
    )
    page.get_by_role("link", name="Rows", exact=True).click()
    expect(main).to_contain_text("rows of the table as it is now; the 20 test rows are left out")
    expect(main.get_by_role("table").get_by_text("blank", exact=True)).to_have_count(0)
    step(page, "Clean")
    page.get_by_role("link", name="See it as imported").click()
    expect(main).to_contain_text("80 rows as they were imported, without your fixes")
    expect(main.get_by_role("table").get_by_text("blank", exact=True).first).to_be_visible()
    click("Use league again")
    expect(page.get_by_text("league is used again")).to_be_visible()

    click("Where is players saved?")
    expect(dialog).to_contain_text(str(p.store.path / "project.toml"))
    click("Save as a new table or file…", dialog)
    dialog.get_by_label("Also undo the 1 change in players").check()
    click("Save", dialog)
    expect(page.get_by_role("heading", name="players cleaned")).to_be_visible()
    assert p.frame("players cleaned").height == 60  # the 15 test rows among the 75 are locked here too
    assert p.store.table_entry("players")["steps"] == []

    step(page, "Copy")
    click("Details…")
    click("Save as a new table or file…", dialog)
    dialog.get_by_role("radio", name="A file").check()
    dialog.get_by_label("Name", exact=True).fill("for excel")
    click("Save", dialog)
    expect(dialog).to_contain_text(str(p.store.path / "exports" / "for excel.xlsx"))
    with page.expect_download() as download:
        click("Download", dialog)
    assert download.value.suggested_filename == "for excel.xlsx"
    click("Close", dialog)

    page.get_by_role("navigation").get_by_role("link", name="Explore").click()
    page.get_by_text("What is saved here").click()
    expect(main).to_contain_text("Nothing on this page changes")
    assert not problems


def test_blanks_in_a_wide_table_are_decided_per_group(page, workbench, tmp_path):
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    rows = range(60)
    data = {"id": [f"P{i}" for i in rows], "made": [["yes", "no"][i % 2] for i in rows]}
    data |= {f"SAE_{k}": [k + i if i < 9 else None for i in rows] for k in range(1, 41)}
    data |= {f"lab{k}": [None if i % 12 < k else i / 7 for i in rows] for k in range(1, 5)}
    data |= {f"same_{k}": [k] * 60 for k in range(1, 4)}
    pl.DataFrame(data).write_csv(tmp_path / "train.csv")
    p = lc.create(tmp_path / "projects" / "trial", task="classification")
    p.add(tmp_path / "train.csv")
    p.roles("train", made="target", id="id")
    dialog, panel, main = page.get_by_role("dialog"), page.locator(".panel"), page.locator("#main")

    def click(name, place=main):
        place.get_by_role("button", name=name).click()

    page.goto(workbench)
    page.get_by_role("link", name="trial").first.click()
    page.get_by_role("button", name="Clean this table").click()
    click(re.compile("^Blanks"))
    expect(main.get_by_role("figure", name="Where the blanks are")).to_be_visible()
    expect(main.get_by_role("region", name="Mostly blank")).to_contain_text("SAE (40 columns)")
    click(re.compile("^Found"))
    click("Do not use same_1, same_2 and same_3")
    expect(main.get_by_text("have the same value in every row")).to_have_count(0)

    click(re.compile("^Blanks"))
    # The cost is told before anything is chosen, and the choice arrives in the next form.
    click("What to do about blanks in SAE (40 columns)")
    expect(main).to_contain_text("51 of 60 rows would go (85.0%). 9 would stay.")
    expect(panel.get_by_role("radio", name="Leave them blank (suggested)")).to_be_checked()
    panel.get_by_role("radio", name="Remove the rows").check()
    click("Show what changes")
    expect(panel.get_by_role("button", name="Save this fix")).to_be_visible()
    expect(panel.get_by_text("40 columns", exact=True)).to_be_visible()
    click("Take away SAE (40)")
    expect(panel.get_by_role("button", name="Save this fix")).to_have_count(0)
    click(re.compile("^Columns"))
    page.get_by_label("Find column").fill("lab1")
    page.get_by_label("Tick lab1", exact=True).check()
    page.get_by_label("Find column").fill("")
    click("Show what changes")
    expect(panel.locator(".lead")).to_have_text("5 of 60 rows would go (8.3%). 55 would stay.")
    click("← All fixes")

    click(re.compile("^Blanks"))
    click("What to do about blanks in SAE (40 columns)")
    panel.get_by_role("radio", name="Do not use these columns").check()
    click("Do not use these columns")
    expect(main).to_contain_text("40 columns that you do not use are not counted.")
    click("What to do about blanks in lab1, lab2, lab3 and lab4")
    panel.get_by_role("radio", name="Leave them blank").check()
    click("Leave as it is")
    click("Clear")
    click("Fill in one value by hand…")
    click(re.compile("^Columns"))
    expect(page.get_by_label("Tick id", exact=True)).to_have_count(0)  # it has no blanks
    page.get_by_label("Tick all of lab", exact=True).check()
    panel.get_by_label("Fill blanks with").fill("0")
    click("Show what changes")
    expect(panel.locator(".lead")).to_have_text(
        "50 values in lab1, lab2, lab3 and lab4 would change. No row is lost."
    )
    click("← All fixes")

    click(re.compile("^Blanks"))
    # Statistics come before typing: a suggestion per column with its reason, and what it does to the values.
    click("What to do about blanks in lab1, lab2, lab3 and lab4")
    expect(panel.get_by_role("radio", name="Fill them by statistics (suggested)")).to_be_checked()
    click("See the suggestions")
    expect(dialog.get_by_role("figure", name="with its blanks filled")).to_be_visible()
    click(re.compile("^Change how lab1"), dialog)
    dialog.get_by_role("radio", name="Zero").check()
    click("None", dialog)
    dialog.get_by_label("lab1", exact=True).check()
    click("Choose this", dialog)
    expect(dialog.get_by_role("region", name="Zero: lab1")).to_contain_text("You chose this")
    click("Use this for new models", dialog)
    expect(dialog).to_have_count(0)
    prep = p.store.table_entry("train")["prep"]
    assert prep == {"numeric_missing": "auto", "columns": {"lab1": {"numeric_missing": "zero"}}}
    roles = p.store.table_entry("train")["roles"]
    assert sum(r == "ignore" for r in roles.values()) == 43
    assert not problems


def test_nothing_is_lost_or_hidden_on_the_way(page, workbench, tmp_path):
    """The form keeps what was trained, a chart can be read on a phone, warnings reach the report, and going
    back closes a dialog."""
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))

    def field(label):
        return page.locator(f'label.field:has(> span:text-is("{label}")) > :nth-child(2)').first

    shoppers()[0].rename({"id": "customer_id"}).write_csv(tmp_path / "shoppers.csv")
    project = lc.create(tmp_path / "projects" / "keep", task="classification")
    project.add(tmp_path / "shoppers.csv")
    project.roles("shoppers", member="target", customer_id="id")
    project.split("shoppers")
    base = workbench.split("#")[0]
    page.goto(workbench)
    expect(page.get_by_role("link", name="keep").first).to_be_visible()
    page.goto(f"{base}#/keep/model")

    take(page, "Model", "Random forest")
    page.get_by_text("Settings of this model", exact=True).click()
    field("Trees").fill("37")
    page.get_by_text("Preparation", exact=True).click()
    field("Extreme numbers").select_option("iqr")
    page.get_by_role("button", name="Train", exact=True).click()
    expect(page.get_by_role("heading", name="Run 0001")).to_be_visible()
    expect(page.get_by_role("button", name="Model: LightGBM - Random forest")).to_be_visible()
    expect(field("Trees")).to_have_value("37")
    expect(field("Extreme numbers")).to_have_value("iqr")
    scores_by = page.get_by_label("Column", exact=True).first
    expect(scores_by.locator("option", has_text="city")).to_have_count(1)
    expect(scores_by.locator("option", has_text="customer_id")).to_have_count(0)

    page.get_by_role("button", name="Register…").click()
    expect(page.get_by_role("dialog")).to_be_visible()
    page.evaluate("history.back()")
    expect(page.get_by_role("dialog")).to_have_count(0)
    project.register(1, "members")
    page.goto(f"{base}#/keep/data")
    expect(page.get_by_role("link", name="Score the test rows with run 0001")).to_be_visible()

    page.set_viewport_size({"width": 390, "height": 800})
    page.goto(f"{base}#/keep/model?run=0001")
    drawing = page.get_by_role("figure", name="What it relies on").locator("svg")
    expect(drawing).to_be_visible()
    assert drawing.bounding_box()["width"] >= 590
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.set_viewport_size({"width": 1360, "height": 860})

    project.find_groups("shoppers", 4)
    page.goto(f"{base}#/keep/explore?table=shoppers&q=alike")
    compared = page.get_by_role("figure", name="All groups side by side")
    expect(compared).to_contain_text("city = ")
    compared.locator("xpath=..").get_by_role("button", name="Add to report").click()
    expect(page.get_by_role("link", name="Report (1)")).to_be_visible()
    (kept,) = page.evaluate(
        """async () => (await fetch("/api/projects/keep/findings",
        {headers: {Authorization: `Bearer ${localStorage.getItem("token")}`}})).json()"""
    )
    assert "stability" in kept["method"] and kept["notes"]
    page.get_by_role("button", name="Search").click()
    page.get_by_label("Page, table, column or run").fill("cluster")
    expect(page.get_by_role("dialog")).to_contain_text("Groups of similar rows")
    assert not problems


def test_a_project_without_a_target_says_what_to_leave_out(page, workbench, tmp_path):
    frame = shoppers()[0].rename({"id": "customer_id"})
    frame.write_csv(tmp_path / "shoppers.csv")
    project = lc.create(tmp_path / "projects" / "ask")
    project.add(tmp_path / "shoppers.csv")
    page.goto(workbench)
    page.get_by_role("link", name="ask").first.click()
    role = page.get_by_label("customer_id is used as", exact=True)
    expect(role).to_contain_text("Not used (names the rows)")
    role.select_option("id")
    page.locator(".savebar").get_by_role("button", name="Save").click()
    expect(page.locator(".savebar")).to_have_count(0)
    assert project.store.table_entry("shoppers")["roles"] == {"customer_id": "id"}


def test_a_model_in_use(page, tmp_path, workbench, csv):
    """Predictions counted as real use, outcomes added from a table, and the charts that follow."""
    p = lc.create(tmp_path / "projects" / "live", task="classification")
    p.add(csv)
    p.roles("people", left="target", id="id", branch="ignore", day="ignore")
    p.split("people")
    p.register(p.train("logistic"), "churn")
    page.goto(workbench)
    page.goto(workbench.split("#")[0] + "#/live/deploy")
    tabs = page.get_by_role("navigation", name="Show")
    tabs.get_by_role("link", name="Watch").click()
    expect(page.get_by_text("Nothing recorded yet.")).to_be_visible()
    tabs.get_by_role("link", name="Use").click()
    page.get_by_role("combobox", name="Rows").select_option("people")
    page.get_by_label("Count these rows as real use of the model").check()
    page.get_by_role("button", name="Predict", exact=True).click()
    page.get_by_text("They count as use of the model").get_by_role("link", name="Watch").click(timeout=60_000)
    expect(page.get_by_role("figure", name="Rows in use")).to_be_visible()
    expect(page.get_by_text("No verdict on accuracy yet")).to_be_visible()
    page.get_by_text("Add what really happened").click()
    day = page.get_by_role("combobox", name="Day of the question")
    expect(page.get_by_label("That day")).to_be_hidden()
    day.select_option("The same day for all rows")
    page.get_by_label("That day").fill("2100-01-31")
    if folder := os.environ.get("LOWCODEML_SCREENSHOTS"):
        page.screenshot(path=f"{folder}/day-of-the-question.png", full_page=True)
    page.get_by_role("button", name="Add outcomes").click()
    expect(page.get_by_text("400 matched.")).to_be_visible(timeout=60_000)
    expect(page.get_by_text("Where outcomes are known")).to_be_visible()
    expect(page.get_by_role("figure", name="Expected and real share")).to_be_visible()


def test_whether_the_chances_of_a_model_of_time_were_right(page, tmp_path, workbench, monkeypatch):
    """Rows without news count as still going until a day that somebody has to say. Then there is a verdict."""
    p = lc.create(tmp_path / "projects" / "left", task="survival")
    customers(4000, 0).drop("truth").write_csv(tmp_path / "old.csv")
    p.add(tmp_path / "old.csv", "old")
    p.roles("old", customer="id", days="target", gone="event")
    p.split("old")
    run = p.train("cox", at=180)
    p.final_evaluation(run)
    p.register(run, "leavers", meant_for="planning", not_meant_for="prices", contact="Ada")
    p.promote("leavers", 1, by="Test", reason="first")
    p.add(in_use(p, tmp_path, monkeypatch, "a"), "gone_by_now")
    page.goto(workbench)
    page.goto(workbench.split("#")[0] + "#/left/deploy?tab=watch")
    page.get_by_text("Add what really happened").click()
    page.get_by_role("combobox", name="Table with the outcomes").select_option("gone_by_now")
    expect(page.get_by_role("combobox", name="Column with how long it took")).to_have_value("days")
    expect(page.get_by_role("combobox", name="Column with what happened")).to_have_value("gone")
    page.get_by_role("button", name="Add outcomes").click()
    expect(page.get_by_text("Until which day are the outcomes complete?")).to_be_visible(timeout=60_000)
    page.get_by_text("How do outcomes arrive? For all rows").click()
    page.locator("details[open]").get_by_label("Complete until").fill("2025-07-01")
    page.get_by_role("button", name="Save", exact=True).click()
    expect(page.get_by_text(re.compile(r"Said \d+%, happened \d+% .* by 180 days"))).to_be_visible()
    expect(page.get_by_role("figure", name="What was said, and what happened")).to_be_visible()
    expect(page.get_by_text("Rows without news count as still going until 2025-07-01.")).to_be_visible()
    if folder := os.environ.get("LOWCODEML_SCREENSHOTS"):
        page.screenshot(path=f"{folder}/chances-in-use.png", full_page=True)


def test_weak_settings_stop_early(page, workbench, tmp_path):
    problems = []
    page.on("pageerror", lambda e: problems.append(str(e)))
    rng = np.random.default_rng(1)
    size, noise = rng.normal(size=13_000), rng.normal(size=13_000)
    table = {"size": size, "other": rng.normal(size=13_000), "price": np.sin(3 * size) + 0.2 * noise}
    pl.DataFrame(table).write_csv(tmp_path / "homes.csv")
    p = lc.create(tmp_path / "projects" / "homes", task="regression")
    p.add(tmp_path / "homes.csv")
    p.roles("homes", price="target")
    p.split("homes")

    def field(label):
        return page.locator(f'label.field:has(> span:text-is("{label}")) > :nth-child(2):visible').first

    page.goto(workbench)
    page.get_by_role("link", name="homes").first.click()
    page.get_by_role("navigation").get_by_role("link", name="Model").click()
    take(page, "Model", "LightGBM - Gradient-boosted trees")
    page.get_by_text("Settings of this model", exact=True).click()
    field("Trees").fill("10")
    field("Leaves per tree").fill("2, 3, 4, 8, 16")
    page.get_by_label("Save time").check()
    page.get_by_role("button", name="Train", exact=True).click()
    expect(page.get_by_role("heading", name="Run 0001")).to_be_visible()
    expect(page.get_by_text("Stopped 2 of 5 trials after their first fold").first).to_be_visible()
    page.get_by_text("5 settings tried").click()
    expect(page.get_by_text("stopped at 0.")).to_have_count(2)
    expect(page.get_by_label("Save time")).to_be_checked()  # the form keeps the settings of the run
    assert not problems


def test_the_keyboard_stays_in_the_menu_while_a_page_opens(page, workbench, csv, tmp_path):
    """The heading takes the focus of a page that opened, but not from somebody who went on in the menu meanwhile."""
    p = lc.create(tmp_path / "projects" / "demo", task="classification")
    p.add(csv)
    p.roles("people", left="target", id="id", branch="ignore", day="ignore")
    p.split("people")
    p.train("logistic")
    p.train("baseline")
    page.add_init_script(
        """const real = window.fetch;
        window.fetch = async (to, options) => {
          if (/compare$/.test(to)) await new Promise((done) => setTimeout(done, 1500));
          return real(to, options);
        };"""
    )
    page.goto(workbench)
    page.goto(f"{page.url.split('#')[0]}#/demo/data")
    pages = page.get_by_role("navigation", name="Pages")
    pages.get_by_role("link", name="Model").click()
    uses = page.locator("[data-table=people] .uses")
    expect(page.locator("#top")).to_have_attribute("data-page", "model")
    uses.press("Escape")  # which only takes the focus there
    title = page.get_by_role("heading", name="Model", level=1)
    expect(title).to_be_visible()
    expect(uses).to_be_focused()
    pages.get_by_role("link", name="Data").click()
    pages.get_by_role("link", name="Model").click()
    expect(title).to_be_focused()


def test_the_menu_says_what_uses_each_table(page, workbench, csv, tmp_path):
    """The open table on each page, what uses the others, and which was made from which."""
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    p = lc.create(tmp_path / "projects" / "uses", task="classification")
    for name in ("people", "other"):
        p.add(csv, name=name)
    p.save_copy("people", "people cleaned")
    p.save_copy("people cleaned", "people cleaned twice")
    p.save_query("SELECT a.* FROM people a JOIN other b USING (id)", "both")
    p.roles("people cleaned", left="target", id="id", branch="ignore", day="ignore")
    p.split("people cleaned")
    run = p.train("logistic")
    p.register(run["id"], "leavers")
    (p.store.path / "models" / "leavers" / "production.json").write_text(
        '{"production": 1, "previous": [], "history": []}'
    )
    page.goto(workbench)
    base = workbench.split("#")[0]
    menu = page.get_by_role("navigation", name="Tables")
    lines = menu.locator("[data-table]")

    def line(name):
        return menu.locator(f"[data-table='{name}']")

    # Each table stands below the one it was made from.
    page.goto(f"{base}#/uses/data?table=other")
    expect(menu.locator("[aria-current=page]")).to_contain_text("other")
    names = lines.evaluate_all("(all) => all.map((n) => n.dataset.table)")
    assert names == ["people", "people cleaned", "people cleaned twice", "other", "both"]
    assert menu.locator(".inside").count() == 2
    expect(line("other").locator(".uses")).to_have_text("Explore")
    expect(line("people").locator(".uses")).to_have_count(0)
    expect(line("people cleaned").locator(".uses")).to_have_text("Model, test rows, live model")
    expect(line("people cleaned twice").locator(".uses")).to_have_text("From people cleaned")
    expect(line("both").locator(".uses")).to_have_text(re.compile("From (people, other|other, people)"))

    # The Model page works with another table than the one that was looked at last.
    page.get_by_role("navigation", name="Pages").get_by_role("link", name="Model").click()
    expect(menu.locator("[aria-current]")).to_have_count(1)
    expect(menu.locator("[aria-current]")).to_contain_text("people cleaned")
    # A page that opens takes the focus once, and the key must not go to its title.
    expect(page.get_by_role("heading", name="Model", level=1)).to_be_focused()
    more = line("people cleaned").get_by_role("button", name="What uses people cleaned")
    more.press("Enter")
    told = page.get_by_role("group", name="What uses people cleaned")
    expect(told).to_contain_text("New models learn from it and predict left")
    expect(told).to_contain_text("The live model leavers learned from it")
    expect(told).to_contain_text("Used to make people cleaned twice")
    expect(more).to_have_attribute("aria-expanded", "true")
    page.keyboard.press("Tab")
    expect(told.get_by_role("link").first).to_be_focused()
    page.keyboard.press("Escape")
    expect(told).to_be_hidden()
    more.click()
    told.get_by_role("link", name="Made from people").click()
    expect(page.get_by_role("heading", name="people", level=1)).to_be_visible()
    page.get_by_role("navigation", name="Pages").get_by_role("link", name="Report").click()
    expect(menu.locator("[aria-current]")).to_have_count(0)
    assert not problems


def test_many_tables_can_be_searched_in_the_menu(page, workbench, csv, tmp_path):
    p = lc.create(tmp_path / "projects" / "many")
    for n in range(14):
        p.add(csv, name=f"people {n}")
    page.goto(workbench)
    page.goto(f"{workbench.split('#')[0]}#/many/report")
    menu = page.get_by_role("navigation", name="Tables")
    expect(menu.get_by_role("link", name="people 13")).to_be_visible()
    expect(menu.get_by_role("searchbox")).to_have_count(0)
    p.save_copy("people 3", "orders")
    page.reload()
    field = menu.get_by_role("searchbox", name="Search tables")
    field.click()  # like a person: the page that is still opening then leaves the focus where it is
    field.press_sequentially(" ORD")
    expect(menu.get_by_role("status")).to_have_text("1 of 15 tables")
    expect(menu.locator("[data-table]:visible")).to_have_count(1)
    menu.get_by_role("link", name="orders").click()
    expect(page.get_by_role("heading", name="orders", level=1)).to_be_visible()
    expect(field).to_have_value(" ORD")  # the menu was drawn again
    expect(menu.locator("[data-table]:visible")).to_have_count(1)
    field.fill("")
    expect(menu.locator("[data-table]:visible")).to_have_count(15)

    page.get_by_role("button", name="Fold the menu").click()
    page.get_by_role("button", name="Tables", exact=True).press("Enter")
    page.get_by_role("searchbox", name="Search tables").fill("people 1")
    expect(page.locator(".rail [data-table]:visible")).to_have_count(5)
    page.keyboard.press("Escape")
    page.set_viewport_size({"width": 360, "height": 760})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_the_menu_says_which_table_is_being_worked_on(page, workbench, csv, tmp_path):
    """In words, for every table of a job and for one that is still to come, also in the folded menu."""
    p = lc.create(tmp_path / "projects" / "busy", task="classification")
    for name in ("people", "other"):
        p.add(csv, name=name)
    p.roles("people", left="target", id="id", branch="ignore", day="ignore")
    p.split("people")
    page.goto(workbench)
    page.goto(f"{workbench.split('#')[0]}#/busy/report")
    menu = page.get_by_role("navigation", name="Tables")
    expect(menu.get_by_role("link", name="people")).to_be_visible()

    def go_on(*jobs):
        page.evaluate(
            """async (all) => {
                const { jobs } = await import("./core.js");
                jobs.going.clear();
                all.forEach((job, i) => jobs.going.set(String(i), { title: job.kind, stage: "", project: "busy", running: true, cancel() {}, ...job }));
                jobs.changed();
            }""",
            list(jobs),
        )

    def said():
        return menu.locator("[data-table]").evaluate_all(
            "(all) => all.map((n) => [n.dataset.table, n.querySelector('small').textContent])"
        )

    before = said()
    go_on(
        {"kind": "train", "params": {}, "share": 0.4},
        {"kind": "import", "params": {"name": "new"}, "running": False},
    )
    assert said() == [["people", "Training"], before[1], ["new", "Waiting"]]
    assert menu.locator(".busy .done-share").first.evaluate("(n) => n.style.width") == "40%"
    go_on(
        {
            "kind": "save_combine",
            "params": {"base": "people", "links": [{"tables": ["other"]}], "name": "all"},
        }
    )
    assert said() == [["people", "Combining"], ["other", "Combining"], ["all", "Combining"]]
    go_on({"kind": "query", "params": {"sql": 'SELECT people FROM "other"'}})
    assert said() == [before[0], ["other", "Querying"]]
    go_on({"kind": "train", "params": {}, "project": "elsewhere"})
    assert said() == before

    page.keyboard.press("Control+b")
    go_on({"kind": "suggest_cleaning", "params": {"table": "other"}, "share": None})
    page.get_by_role("button", name="Tables, working on other").click()
    expect(page.locator("#tables")).to_contain_text("other Checking")
    go_on()
    expect(page.get_by_role("button", name="Tables", exact=True)).to_be_visible()
    expect(page.locator("#tables")).not_to_contain_text("Checking")


def test_the_menu_and_the_pages_fit_every_screen(page, tmp_path, workbench, csv):
    """The font comes from the app itself, the colours stay as chosen, and no page is wider than the screen."""
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    p = lc.create(tmp_path / "projects" / "fit", task="classification")
    p.add(csv)
    p.add(csv, name="people_again")
    p.roles("people", left="target", id="id", branch="ignore", day="ignore")
    p.split("people")
    p.train("logistic")
    page.goto(workbench)
    page.get_by_role("link", name="fit").first.click()
    tables = page.get_by_role("navigation", name="Tables")
    tables.get_by_role("link", name="people_again").click()
    expect(page.get_by_role("heading", name="people_again", level=1)).to_be_visible()
    expect(tables.get_by_role("link", name="people_again")).to_have_attribute("aria-current", "page")
    assert page.evaluate("[...document.fonts].some((f) => f.status === 'loaded')")

    page.get_by_role("button", name="Dark colours").click()
    page.reload()
    expect(page.get_by_role("button", name="Light colours")).to_be_visible()
    expect(page.locator("html")).to_have_attribute("data-theme", "dark")

    base = workbench.split("#")[0]
    page.set_viewport_size({"width": 390, "height": 800})
    for view in ["", "fit/data", "fit/data?view=rows", "fit/data?view=combine", "fit/data?view=sql",
                 "fit/data?view=space", "fit/data?table=people&view=clean", "fit/explore", "fit/model", "fit/deploy", "fit/deploy?tab=watch", "fit/deploy?tab=versions", "fit/report", "fit/project"]:  # fmt: skip
        page.goto(f"{base}#/{view}")
        expect(page.locator("#main h1")).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), view
    page.goto(f"{base}#/fit/data?table=people")
    expect(
        page.locator("#main table .plot").first
    ).to_be_visible()  # measured by a job; these cells once made the page wider
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.set_viewport_size({"width": 1440, "height": 900})
    whole = "(e) => e.scrollWidth <= e.clientWidth"
    expect(page.get_by_role("columnheader", name="Goes with")).to_be_visible()
    assert page.locator("#main .scroll:has(th)").first.evaluate(whole)
    page.goto(f"{base}#/fit/model")
    assert page.locator('.scroll:has(th:text-is("Run"))').evaluate(whole)
    page.set_viewport_size({"width": 390, "height": 800})
    page.goto(f"{base}#/fit/data")
    tables.get_by_role("link", name="people_again").click()
    expect(page.get_by_role("heading", name="people_again", level=1)).to_be_visible()
    for name in ("combined_seasons", "all_people_of_all_years"):
        p.add(csv, name=name)
    page.goto(f"{base}#/fit/data?table=all_people_of_all_years")
    expect(tables.get_by_role("link", name="all_people_of_all_years")).to_be_in_viewport(ratio=0.9)
    page.get_by_role("button", name="Search").click()
    expect(page.get_by_role("dialog")).to_be_visible()
    assert not problems


def test_the_button_of_the_left_panel_is_always_in_reach(page, workbench, csv, tmp_path):
    """On a laptop, with long settings open, on a phone, and with a message about what is missing."""
    p = lc.create(tmp_path / "projects" / "reach", task="classification")
    p.add(csv)
    p.roles("people", left="target", id="id")
    p.split("people", folds=3)
    p.train("logistic")
    base = workbench.split("#")[0]
    page.goto(workbench)
    expect(page.get_by_role("link", name="reach").first).to_be_visible()
    go = page.locator(".panel form > .go .main")

    for width, height in ((1366, 650), (1920, 950), (390, 800)):
        page.set_viewport_size({"width": width, "height": height})
        page.goto(f"{base}#/reach/explore?q=change")
        page.locator(".panel summary", has_text="Other periods").wait_for()
        page.locator(".panel details").evaluate_all("(all) => all.forEach((d) => (d.open = true))")
        expect(go).to_be_in_viewport(ratio=1)
        page.goto(f"{base}#/reach/model")
        expect(page.get_by_role("button", name=re.compile("^Model: "))).to_be_visible()
        expect(go).to_be_in_viewport(ratio=1)

    # The panel stays beside a long answer, and a message comes into sight.
    page.set_viewport_size({"width": 1366, "height": 650})
    page.goto(f"{base}#/reach/model?run=0001")
    expect(page.get_by_role("heading", name="Run 0001")).to_be_visible()
    page.evaluate("scrollTo(0, 1500)")
    expect(go).to_be_in_viewport(ratio=1)
    page.goto(f"{base}#/reach/explore?q=change")
    page.locator(".panel").get_by_role("button", name="None", exact=True).click()
    go.click()
    expect(page.locator(".panel .notice.bad")).to_be_in_viewport(ratio=0.9)

    # The keyboard opens the questions at the chosen one, moves between them and closes them again.
    question = page.get_by_role("button", name="Question: Why did a number change?")
    question.press("Enter")
    cards = page.get_by_role("group", name="Question", exact=True).get_by_role("button")
    expect(cards.nth(10)).to_be_focused()
    page.keyboard.press("ArrowUp")
    expect(cards.nth(8)).to_be_focused()
    page.keyboard.press("Escape")
    expect(question).to_be_focused()
    question.press("Enter")
    expect(cards.nth(10)).to_be_focused()
    page.keyboard.press("Home")
    page.keyboard.press("Enter")
    expect(page.get_by_role("button", name="Question: Make a chart")).to_be_visible()


def test_panes_fold_and_stay_folded(page, workbench, csv, tmp_path):
    """The menu, the left panel, a step and a part of the answer: by mouse and keys, also after opening the app again."""
    p = lc.create(tmp_path / "projects" / "panes")
    p.add(csv)
    p.add(csv, name="people_again")
    base = workbench.split("#")[0]
    page.set_viewport_size({"width": 1366, "height": 650})
    page.goto(workbench)
    expect(page.get_by_role("link", name="panes").first).to_be_visible()

    # Combining tables: saving is in reach from the start, and finished steps fold to a line that says what was chosen.
    page.goto(f"{base}#/panes/data?view=combine")
    save = page.get_by_role("button", name="Save as a new table")
    expect(save).to_be_in_viewport(ratio=1)
    page.get_by_role("button", name="Fold Which tables?").press("Enter")
    expect(page.get_by_label("Start from")).to_be_hidden()
    expect(page.get_by_text("people with people_again", exact=True)).to_be_visible()
    page.get_by_role("button", name="Fold How the tables belong together").click()
    expect(page.get_by_text("Drag from a column")).to_be_hidden()
    page.get_by_role("button", name="The result", exact=True).click()
    expect(page.get_by_role("region", name="Preview of the result")).to_be_in_viewport()
    expect(save).to_be_in_viewport(ratio=1)

    # The folded menu keeps its pages, and the tables open from an icon.
    page.keyboard.press("Control+b")
    expect(page.get_by_role("button", name="Open the menu")).to_be_visible()
    assert page.locator("#top").evaluate("(n) => n.offsetWidth") < 80
    page.get_by_role("button", name="Fold the settings").click()
    expect(save).to_be_hidden()
    page.reload()
    page.get_by_role("button", name="Open the settings").click()
    expect(page.get_by_role("button", name="Open Which tables?")).to_be_visible()
    page.get_by_role("button", name="Tables", exact=True).click()
    page.get_by_role("link", name="people_again").click()
    expect(page.get_by_role("heading", name="people_again", level=1)).to_be_visible()
    page.get_by_role("navigation").get_by_role("link", name="Explore").click()

    # A new answer is never hidden by what was folded before.
    page.goto(f"{base}#/panes/explore?table=people&q=groups")
    go = page.get_by_role("button", name="Test", exact=True)
    go.click()
    lead = page.locator(".says .lead").first
    expect(lead).to_be_visible()
    page.locator(".says .folder").first.click()
    expect(lead).to_be_hidden()
    go.click()
    expect(lead).to_be_visible()
    page.get_by_role("button", name="Open the menu").click()
    expect(page.get_by_role("navigation", name="Tables")).to_be_visible()

    # On a phone the panel is above the answer, so it always shows.
    page.get_by_role("button", name="Fold the settings").click()
    page.set_viewport_size({"width": 390, "height": 800})
    expect(go).to_be_visible()


def test_what_was_typed_stays_and_nothing_jumps(page, workbench, tmp_path):
    """Unsaved changes, settings, answers and the place on the page survive looking elsewhere and a lost connection."""
    rng = np.random.default_rng(5)
    rows = {f"lab_{i}": rng.normal(size=300).round(3) for i in range(1, 61)}
    rows["ill"] = np.where(rows["lab_3"] + 0.3 * rng.normal(size=300) > 0, "yes", "no")
    pl.DataFrame(rows).write_csv(tmp_path / "labs.csv")
    p = lc.create(tmp_path / "projects" / "labs", task="classification")
    p.add(tmp_path / "labs.csv")
    p.roles("labs", ill="target")
    p.split("labs", folds=3)
    p.train("logistic")
    p.train("baseline")
    problems = []
    page.on("pageerror", lambda e: problems.append(str(e)))
    base = workbench.split("#")[0]
    page.goto(workbench)
    expect(page.get_by_role("link", name="labs").first).to_be_visible()

    def settled():
        """How far the page is scrolled, once it stands still."""
        last = None
        while (now := page.evaluate("scrollY")) != last:
            last = now
            page.wait_for_timeout(300)
        return now

    # A change far down a sorted list leaves the list, the order and the keyboard where they were.
    page.goto(f"{base}#/labs/data")
    page.get_by_role("button", name="Different").click()
    use = page.get_by_label("lab_40 is used as", exact=True)
    use.scroll_into_view_if_needed()
    grid = page.get_by_role("region", name="Columns of labs")
    before = grid.evaluate("(n) => n.scrollTop")
    assert before > 0
    use.focus()
    use.select_option("ignore")
    assert grid.evaluate("(n) => n.scrollTop") == before
    expect(use).to_be_focused()
    expect(grid.locator("[aria-sort]")).to_contain_text("Different")

    # It is still there after a look at another page, and the browser asks before the tab closes.
    page.get_by_role("navigation").get_by_role("link", name="Model").click()
    expect(page.get_by_role("heading", name="Model", exact=True)).to_be_visible()
    page.go_back()
    expect(page.get_by_text("1 unsaved change")).to_be_visible()
    expect(use).to_have_value("ignore")
    asked = page.evaluate("!dispatchEvent(new Event('beforeunload', { cancelable: true }))")
    assert asked
    page.get_by_role("button", name="Undo").click()
    assert page.evaluate("dispatchEvent(new Event('beforeunload', { cancelable: true }))")

    # The settings of a new run stay while runs are compared, and going back returns to the same place.
    page.get_by_role("navigation").get_by_role("link", name="Model").click()
    take(page, "Model", "Random forest")
    page.get_by_text("Settings of this model", exact=True).click()
    trees = page.locator('label.field:has(> span:text-is("Trees")) > input')
    trees.fill("41")
    page.locator("main h1").evaluate("(title) => { title.id = 'before'; }")
    page.get_by_label("Compared with").select_option(index=1)
    expect(page.locator("#before")).to_have_count(
        0
    )  # the page before looks the same, and opening ends at the top
    expect(page.get_by_text("compared with this one")).to_be_visible()
    expect(page).to_have_url(re.compile("against="))
    expect(trees).to_have_value("41")
    page.get_by_role("button", name="One column", exact=True).click()
    until(lambda: page.evaluate("scrollY") > 800)
    place = settled()
    page.get_by_role("navigation").get_by_role("link", name="Deploy").click()
    expect(page.get_by_role("heading", name="Deploy", exact=True)).to_be_visible()
    assert page.evaluate("scrollY") == 0
    page.go_back()
    expect(trees).to_have_value("41")
    until(lambda: abs(page.evaluate("scrollY") - place) < 80)
    assert abs(settled() - place) < 80

    # A long list opens with a search.
    column = page.locator('label.field:has(> span:text-is("Column")) > select')
    column.click()
    page.get_by_role("searchbox", name="Search in this list").fill("LAB_4")
    page.keyboard.press("Enter")
    expect(column).to_have_value("lab_4")

    # A score made beside the form is chosen in it, and the rest of the form stays.
    page.locator("main section").filter(has=page.get_by_role("region", name="Runs")).get_by_role(
        "button", name="Make your own score…"
    ).first.click()
    page.get_by_role("dialog").get_by_label('A missed "yes" costs').fill("8")
    page.get_by_role("dialog").get_by_role("button", name="Keep this score").click()
    choose = page.locator('label.field:has(> span:text-is("Choose by")) > select')
    expect(choose).to_have_value("Cost 8:1")
    expect(trees).to_have_value("41")

    # Escape asks once more when something was filled in, and its message can be read above the dialog.
    page.get_by_role("navigation").get_by_role("link", name="Data").click()
    step(page, "Target and test rows")
    page.get_by_role("button", name="Change split…").click()
    page.get_by_label("Test rows (%)").fill("30")
    page.keyboard.press("Escape")
    expect(page.get_by_role("dialog").locator(".leaving").get_by_text("Press Escape again")).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.get_by_role("dialog")).to_have_count(0)

    # Without the app the page says so and goes on by itself.
    page.context.set_offline(True)
    page.get_by_role("navigation").get_by_role("link", name="Report").click()
    expect(page.get_by_text("Ithax-ML is not answering.")).to_be_visible()
    page.context.set_offline(False)
    expect(page.get_by_role("heading", name="Report", exact=True)).to_be_visible()
    expect(page.get_by_text("Ithax-ML is not answering.")).to_be_hidden()
    assert not problems


def test_a_model_that_is_no_use_is_not_scored_next(page, workbench, tmp_path):
    """When no model beats a simple guess, the next step is a better model, not opening the test rows."""
    rng = np.random.default_rng(0)
    pl.DataFrame(
        {"luck": rng.normal(size=200), "more": rng.normal(size=200), "coin": rng.integers(0, 2, 200)}
    ).write_csv(tmp_path / "coins.csv")
    p = lc.create(tmp_path / "projects" / "coins", task="classification")
    p.add(tmp_path / "coins.csv")
    p.roles("coins", coin="target")
    p.split("coins")
    runs = [p.train("lightgbm"), p.train("lightgbm", params={"num_leaves": 7})]
    assert all(r["summary"]["log_loss"]["mean"] > r["baseline"]["log_loss"]["mean"] for r in runs)
    page.goto(workbench)
    page.get_by_role("link", name="coins").first.click()
    expect(page.get_by_text("No model beats the average by log loss yet.")).to_be_visible()
    expect(page.get_by_role("link", name="Try another model")).to_be_visible()
    page.get_by_role("navigation").get_by_role("link", name="Model").click()
    expect(page.get_by_role("button", name="Score test rows…")).not_to_have_class("main")
    expect(page.get_by_role("gridcell", name="% worse").first).to_be_visible()


def test_bold_chances_are_corrected_from_the_best_run(page, workbench, tmp_path):
    """The next step fills in what the advice says, so that one press of Train helps. A run that loses says so first."""
    rng = np.random.default_rng(1)
    noise = rng.normal(size=(300, 60))
    yes = 2 * noise[:, 0] + rng.logistic(size=300) > 0
    frame = pl.DataFrame({f"x{i}": noise[:, i] for i in range(60)} | {"yes": yes})
    frame.write_csv(tmp_path / "wide.csv")
    p = lc.create(tmp_path / "projects" / "wide", task="classification")
    p.add(tmp_path / "wide.csv")
    p.roles("wide", yes="target")
    p.split("wide")
    p.train("logistic", params={"C": 10.0})
    p.train("logistic", params={"C": 1000.0})
    page.goto(workbench)
    page.get_by_role("link", name="wide").first.click()
    page.get_by_role("navigation").get_by_role("link", name="Model").click()
    run = page.locator("[data-run]")
    expect(run.locator(".lead")).to_have_text(
        "By log loss, this model is not better than always predicting the average."
    )
    expect(run.locator(".lead + p")).to_contain_text("it is right in")
    page.locator(".next").get_by_role("link", name="Correct the chances of run 0001").click()
    expect(page.get_by_label("Freedom to fit the rows")).to_have_value("0.01, 0.1, 1")
    page.locator(".next").get_by_role("link").click()
    train = page.locator(".panel").get_by_role("button", name="Train", exact=True)
    expect(train).to_be_focused()
    train.click()
    expect(page.locator('[data-run="0003"]')).to_be_visible()
    expect(page.locator(".next")).not_to_contain_text("Correct the chances")
    assert p.runs()[-1]["summary"]["log_loss"]["mean"] < p.runs()[-1]["baseline"]["log_loss"]["mean"]


def test_closing_the_target_dialog_asks_only_when_something_is_lost(page, workbench, tmp_path):
    p = lc.create(tmp_path / "projects" / "small", task="classification")
    rows = {"a": range(60), "b": [i * 7 % 13 for i in range(60)], "code": [i % 3 for i in range(60)]}
    pl.DataFrame({**rows, "answer": ["yes", "no"] * 30}).write_csv(tmp_path / "small.csv")
    p.add(tmp_path / "small.csv")
    p.roles("small", answer="target")
    page.goto(workbench)
    page.get_by_role("link", name="small").first.click()
    box = page.get_by_role("dialog")

    def opened(step=None):
        page.get_by_role("button", name="Change target or columns…").first.click()
        if step:
            box.get_by_role("button", name=step).click()

    def close():
        box.get_by_role("button", name="Close", exact=True).click()

    opened()
    box.get_by_label("code").check()
    box.get_by_label("answer").check()  # back to what it was
    close()
    expect(box).to_have_count(0)
    opened("Test rows")
    box.get_by_label("Test rows (%)").fill("30")
    close()
    expect(box).to_contain_text("Your settings for the test rows are not saved. Close again to drop them.")
    close()
    expect(box).to_have_count(0)


CODE = '''def money_lost(actual, predicted):
    """What a row costs on average."""
    return (500 * ((actual == 1) & (predicted == 0)) + 20 * ((actual == 0) & (predicted == 1))).mean()
'''


def test_a_score_of_your_own(page, workbench, split, tmp_path):
    """Costs, a formula or Python: each can be tried, kept, trained by and used to rank earlier runs."""
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    split.train("logistic")
    folder = split.store.path.rename(tmp_path / "projects" / "demo")
    page.goto(workbench)
    page.get_by_role("link", name="demo").first.click()
    page.get_by_role("navigation").get_by_role("link", name="Model").click()
    train = page.locator("aside form").filter(has=page.get_by_text("Choose by"))
    chosen = page.locator('label.field:has(> span:text-is("Choose by")) > select')

    def make():
        train.get_by_role("button", name="Make your own score…").click()
        return page.get_by_role("dialog")

    # Without code comes first, with what the score says about the run there is.
    dialog = make()
    expect(dialog.get_by_label("What mistakes cost")).to_be_checked()
    dialog.get_by_label('A missed "yes" costs').fill("8")
    expect(dialog.get_by_label("Name", exact=True)).to_have_value("Cost 8:1")
    expect(dialog.get_by_text("would get")).to_contain_text("Run 0001")
    dialog.get_by_role("button", name="Keep this score").click()
    expect(dialog).to_have_count(0)
    expect(chosen).to_have_value("Cost 8:1")
    expect(
        page.get_by_text("The model will say yes from the chance where this score is best")
    ).to_be_visible()
    page.get_by_role("button", name="Train", exact=True).click()
    expect(page.get_by_role("heading", name="Run 0002")).to_be_visible()
    runs = page.get_by_role("region", name="Runs", exact=True)
    expect(runs.get_by_role("row").nth(1)).to_contain_text("0002")
    expect(runs).to_contain_text("0001")  # the earlier run was scored too
    expect(page.get_by_role("figure", name="Cost 8:1 by where yes begins")).to_contain_text("in use")
    page.get_by_text(re.compile(r"^All \d+ scores$")).click()
    scores = page.get_by_role("region", name="All scores")
    expect(scores).to_contain_text("a missed yes 8, a false alarm 1")
    expect(scores).to_contain_text("Balanced accuracy")

    # A mistake in a formula is explained before anything is kept.
    dialog = make()
    dialog.get_by_label("A formula").check()
    dialog.get_by_label("Formula", exact=True).fill("abs(actual - price)")
    expect(dialog.locator("p.bad")).to_contain_text("price")
    dialog.get_by_role("button", name="Average error of the chance").click()
    expect(dialog.get_by_text("would get")).to_be_visible()

    # Python is shown, and runs only after the tick.
    dialog.get_by_label("A Python function").check()
    expect(dialog).to_contain_text("Python is written in an editor")
    (folder / "metrics.py").write_text(CODE)
    dialog.get_by_role("button", name="Look again").click()
    expect(dialog.get_by_text("500 * ((actual == 1)")).to_be_visible()
    dialog.get_by_role("button", name="Keep this score").click()
    expect(dialog.get_by_role("alert")).to_contain_text("Read the code and tick")
    dialog.get_by_label("I have read this code").check()
    dialog.get_by_role("button", name="Keep this score").click()
    expect(dialog).to_have_count(0)
    expect(chosen).to_have_value("money lost")

    # Taken off the list, it can no longer be chosen.
    page.get_by_role("button", name="Your scores…").first.click()
    page.get_by_role("button", name="Remove money lost").click()
    expect(page.get_by_role("dialog").get_by_text("your function money_lost")).to_have_count(0)
    page.keyboard.press("Escape")
    expect(chosen.locator("option", has_text="money lost")).to_have_count(0)
    assert all("422" in p for p in problems), problems  # the browser logs the refused formula itself


def test_scores_that_a_model_can_learn_for(page, workbench, tmp_path):
    """The form offers the setting that suits a score, for numbers, forecasts and groups."""
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    folder = tmp_path / "projects"
    amounts(400).write_csv(tmp_path / "shop.csv")
    p = lc.create(folder / "numbers", task="regression")
    p.add(tmp_path / "shop.csv")
    p.roles("shop", claims="target", cost="ignore")
    p.split("shop", folds=3)
    (folder / "ahead").mkdir()
    start_forecast(folder / "ahead", shops()).split("sales", horizon=4, folds=3)
    (folder / "ahead" / "p").rename(folder / "forecasts")
    shoppers()[0].write_csv(tmp_path / "shoppers.csv")
    q = lc.create(folder / "alike")
    q.add(tmp_path / "shoppers.csv")
    q.roles("shoppers", id="id")
    (folder / "classes").mkdir()
    start(folder / "classes", medals()).split("medals")
    (folder / "classes" / "games").rename(folder / "games")

    def choose(label, value):
        page.locator(f'label.field:has(> span:text-is("{label}")) > select').select_option(value)

    def goto(project, name):
        page.goto("about:blank")
        page.goto(workbench)
        page.locator(f'main a[href*="{project}"]').first.click()
        page.get_by_role("navigation").get_by_role("link", name=name).click()

    goto("numbers", "Model")
    take(page, "Model", "LightGBM - Gradient-boosted trees")
    expect(page.get_by_label("Level (0.9: 9 in 10 stay below)")).to_be_hidden()
    choose("Choose by", "quantile_90")
    page.get_by_role("button", name="Use it").click()
    expect(page.get_by_label("Level (0.9: 9 in 10 stay below)")).to_have_value("0.9")
    page.get_by_role("button", name="Train", exact=True).click()
    level = page.get_by_role("figure", name="Does it keep its level?")
    expect(level).to_contain_text("Aim: 90%")

    goto("forecasts", "Model")
    take(page, "Model", "LightGBM - Gradient-boosted trees")
    choose("Choose by", "quantile_90")
    page.get_by_role("button", name="Use it").click()
    page.get_by_role("button", name="Train", exact=True).click()
    expect(page.get_by_text("The forecast aims for the value that 90%")).to_be_visible()

    goto("games", "Model")
    page.locator("aside").get_by_role("button", name="Make your own score…").click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_label("Cost of missing gold").fill("9")
    dialog.get_by_text("Prices for single mix-ups").click()
    dialog.get_by_label("Really gold, said silver").fill("2")
    dialog.get_by_role("button", name="Keep this score").click()
    expect(dialog).to_have_count(0)
    page.get_by_role("button", name="Train", exact=True).click()
    expect(page.get_by_role("heading", name="Run 0001")).to_be_visible()
    made = lc.open(folder / "games").metrics()["Cost of mix-ups"]["costs"]
    assert made["classes"]["gold"] == 9 and made["pairs"] == {"gold": {"silver": 2}}

    goto("alike", "Explore")
    page.get_by_role("link", name="Which rows are alike?").click()
    choose("Clearest by", "davies_bouldin")
    page.get_by_role("button", name="Find groups").click()
    figure = page.get_by_role("figure", name="How many groups?")
    expect(figure).to_contain_text("Davies-Bouldin, lower is better")
    assert not problems


def test_table_steps_in_python_ask_once(page, workbench, split, tmp_path):
    """A project with its own steps.py, opened on a computer where nobody has allowed the file."""
    (split.store.path / "steps.py").write_text(
        "import polars as pl\ndef half(df):\n    return df.with_columns(half=pl.col('income') / 2)\n"
    )
    split.allow_code()
    split.steps("people", [{"op": "python", "function": "half"}])
    split.split("people")
    permission = os.path.join(os.environ["ITHAX_ML_HOME"], "allowed-code.json")
    os.remove(permission)
    split.store.path.rename(tmp_path / "projects" / "demo")
    page.goto(workbench)
    page.get_by_role("link", name="demo").first.click()
    page.get_by_role("navigation").get_by_role("link", name="Model").click()
    dialog = page.get_by_role("dialog", name="May this code run on your computer?")
    page.get_by_role("button", name="Train", exact=True).click()
    expect(dialog).to_contain_text("def half(df)")
    dialog.get_by_role("button", name="Let it run").click()
    expect(dialog.get_by_role("alert")).to_contain_text("tick the box first")
    dialog.get_by_label("I know this code").check()
    dialog.get_by_role("button", name="Let it run").click()
    expect(page.get_by_role("heading", name="Run 0001")).to_be_visible()
    assert os.path.exists(permission)
    page.get_by_role("button", name="Train", exact=True).click()
    expect(page.get_by_role("heading", name="Run 0002")).to_be_visible()
    expect(dialog).to_have_count(0)


def test_a_step_link_keeps_what_was_unticked(page, workbench, tmp_path):
    rng = np.random.default_rng(0)
    frame = pl.DataFrame({c: rng.normal(size=80) for c in ("a", "b", "leak")})
    frame.with_columns(y=pl.Series(rng.choice(["yes", "no"], 80))).write_csv(tmp_path / "t.csv")
    p = lc.create(tmp_path / "projects" / "links", task="classification")
    p.add(tmp_path / "t.csv")
    p.roles("t", y="target")
    page.goto(workbench)
    page.goto(f"{page.url.split('#')[0]}#/links/data?table=t&choose=inputs")
    box = page.get_by_role("dialog")
    box.get_by_role("checkbox", name="leak").uncheck()
    box.get_by_role("button", name="Test rows").click()
    expect(box.get_by_role("button", name="Set aside")).to_be_visible()
    assert p.store.table_entry("t")["roles"]["leak"] == "ignore"


def test_words_and_changes_stay_when_something_else_changes(page, workbench, tmp_path):
    (tmp_path / "t.csv").write_text("a,b\n1,x\n2,y\n")
    p = lc.create(tmp_path / "projects" / "stays")
    for name in ("one", "two"):
        p.add(tmp_path / "t.csv", name)
    page.goto(workbench)
    home = f"{page.url.split('#')[0]}#/stays"
    page.goto(f"{home}/data?table=one")
    use, save = (
        page.get_by_label("a is used as", exact=True),
        page.locator(".savebar").get_by_role("button", name="Save"),
    )

    # Another table is removed from the menu: the change can still be saved, as soon as the question is gone.
    use.select_option("ignore")
    # From here on the page is slow to load again.
    page.evaluate("""() => { const quick = window.fetch; let open = 0, last = 0; window.fetch = async (at, how) => {
        open += 1;
        try {
            if (!how?.method || how.method === "GET") await new Promise((go) => setTimeout(go, 800));
            return await quick(at, how);
        } finally { open -= 1; last = performance.now(); } };
        window.at_rest = () => !open && performance.now() - last > 300; }""")
    page.get_by_role("button", name="Remove the table two").click(force=True)
    page.get_by_role("button", name="Remove table", exact=True).click()
    expect(page.get_by_role("dialog")).to_have_count(0)
    save.click()
    expect(page.locator(".savebar")).to_have_count(0)
    assert p.store.table_entry("one")["roles"] == {"a": "ignore"}
    # The removal and the save both load the page again. A late one would read what the other window does next.
    until(lambda: page.evaluate("() => window.at_rest()"))

    # Another window changes the project: the change stays on the page and can be saved after a look.
    # Save works as soon as the message is there.
    use.select_option("id")
    p.roles("one", b="ignore")
    save.click()
    expect(page.locator("#toasts")).to_contain_text("Your changes are still here")
    expect(use).to_have_value("id")
    save.click()
    expect(page.locator(".savebar")).to_have_count(0)
    assert p.store.table_entry("one")["roles"] == {"a": "id", "b": "ignore"}


def test_the_words_for_the_report_stay_after_a_visit_to_another_page(page, workbench, tmp_path):
    (tmp_path / "t.csv").write_text("a,b\n1,x\n2,y\n")
    p = lc.create(tmp_path / "projects" / "words")
    p.add(tmp_path / "t.csv")
    page.goto(workbench)
    home = f"{page.url.split('#')[0]}#/words"
    page.goto(f"{home}/explore?table=t&q=chart")
    page.get_by_role("button", name="Add to report").first.click()
    expect(page.locator("#toasts")).to_contain_text("Added to the report")
    page.goto(f"{home}/report")
    page.get_by_label("Summary").fill("What matters most")
    page.goto(f"{home}/data?table=t")
    expect(page.get_by_label("a is used as", exact=True)).to_be_visible()
    page.goto(f"{home}/report")
    expect(page.get_by_label("Summary")).to_have_value("What matters most")

    # Leaving the box saves the words. A page opened meanwhile must not show the ones that were read just before.
    page.evaluate("""() => {
        const real = window.fetch, wait = (ms) => new Promise((done) => setTimeout(done, ms));
        let read;
        const once = new Promise((done) => (read = done));
        window.fetch = async (address, options) => {
            if (!String(address).endsWith("words/report")) return real(address, options);
            if (options?.method === "PUT") return Promise.race([once, wait(1500)]).then(() => real(address, options));
            const answer = await real(address, options);
            read();
            await wait(500);
            return answer;
        };
    }""")
    page.get_by_label("Summary").fill("Something else")
    page.goto(f"{home}/data?table=t")
    expect(page.get_by_label("a is used as", exact=True)).to_be_visible()
    page.goto(f"{home}/report")
    expect(page.get_by_label("Summary")).to_have_value("Something else")


FOCUS = "document.activeElement.getAttribute('aria-label') ?? document.activeElement.textContent"


def test_every_tab_gets_in_and_a_new_address_works_in_an_open_one(page, workbench, tmp_path):
    lc.create(tmp_path / "projects" / "tabs")
    base, key = workbench.split("#")
    page = page.context.browser.new_context().new_page()  # one that can have a second tab
    page.goto(f"{base}#/tabs/data")
    lost = page.locator("#lost")
    expect(lost).to_contain_text("needs the private key")
    expect(lost).not_to_contain_text("started again")

    page.evaluate("(key) => { location.hash = key }", key)
    expect(page.get_by_role("link", name="tabs")).to_be_visible()
    expect(lost).to_have_count(0)
    assert "token" not in page.url
    other = page.context.new_page()
    other.goto(f"{base}#/tabs/data")
    expect(other.get_by_role("heading", name="Add your first table")).to_be_visible()

    # An address of an earlier start does not take the key away from the open tabs.
    old = page.context.new_page()
    old.goto(f"{base}#token=of-an-earlier-start")
    expect(old.get_by_role("link", name="tabs")).to_be_visible()
    assert old.evaluate("localStorage.getItem('token')") == key.removeprefix("token=")
    old.close()

    # After a restart the old key is refused, until some tab was opened with the new address.
    other.evaluate("localStorage.setItem('token', 'of an earlier start')")
    page.reload()
    expect(lost).to_contain_text("was started again")
    other.evaluate("(key) => localStorage.setItem('token', key)", key.removeprefix("token="))
    expect(lost).to_be_hidden()
    assert not page.context.cookies()


def test_unsaved_changes_are_told_marked_and_saved_from_the_keyboard(page, workbench, csv, tmp_path):
    p = lc.create(tmp_path / "projects" / "keys", "classification")
    p.add(csv, "people")
    p.roles("people", left="target", id="id")
    p.split("people")
    page.goto(workbench)
    page.get_by_role("link", name="keys").first.click()
    use, spoken = page.get_by_label("city is used as", exact=True), page.locator("#spoken")
    data = page.get_by_role("navigation", name="Pages").get_by_role("link", name="Data")
    use.focus()
    use.select_option("ignore")
    expect(spoken).to_have_text("1 change not saved yet. Press Ctrl+S to save.")
    expect(use).to_be_focused()
    expect(use).to_have_attribute("aria-description", "changed, not saved")
    expect(data).to_contain_text("not saved")
    page.set_viewport_size({"width": 1360, "height": 700})
    page.evaluate("scrollTo(0, 60)")
    assert page.locator(".savebar").bounding_box()["y"] < 700
    expect(page.locator(".wide tbody th[scope=row]").first).to_contain_text("id")

    page.get_by_role("navigation", name="Pages").get_by_role("link", name="Model").click()
    expect(page.locator(".panel")).to_contain_text("1 change in people is not saved")
    page.get_by_role("link", name="Go to the columns").click()
    use.focus()
    page.keyboard.press("Control+s")
    expect(page.locator(".savebar")).to_have_count(0)
    expect(data).not_to_contain_text("not saved")
    expect(use).to_be_focused()
    assert p.store.table_entry("people")["roles"]["city"] == "ignore"


def test_the_end_of_work_is_told_in_one_sentence(page, workbench, csv, tmp_path):
    p = lc.create(tmp_path / "projects" / "told", "classification")
    p.add(csv, "people")
    p.roles("people", left="target", id="id")
    p.split("people")
    page.goto(workbench)
    base, spoken = page.url.split("#")[0], page.locator("#spoken")
    page.goto(f"{base}#/told/model")
    train = page.get_by_role("button", name="Train", exact=True)
    train.press("Enter")
    expect(train).to_be_focused()  # also while it is at work
    expect(train).to_be_disabled()
    expect(spoken).to_have_text(
        re.compile(r"Logistic regression is trained\. Log loss 0\.\d+, (not )?better than")
    )
    assert page.locator("[aria-live] figure, [role=status] figure").count() == 0

    page.goto(f"{base}#/told/data?view=sql")
    pad = page.get_by_label("Query", exact=True)
    expect(page.get_by_role("region", name="Result of the query")).to_be_visible()
    pad.fill("SELECT agee FROM people")
    pad.press("Control+Enter")
    expect(spoken).to_contain_text("The query did not work. There is no column")
    pad.fill("SELECT count(*) AS n FROM people")
    pad.press("Control+Enter")
    expect(spoken).to_contain_text("The query is done. 1 row.")

    # The menu answers a click at once, also when the page takes a while.
    held = []
    page.goto(f"{base}#/told/data?table=people")  # from here on, the menu leads to this table
    expect(page.get_by_role("heading", level=1)).to_have_text("people")
    page.goto(f"{base}#/told/data?view=sql")
    expect(page.get_by_role("heading", level=1)).to_have_text("Query with SQL")
    page.route("**/api/projects/told/runs", lambda route: held.append(route))
    page.get_by_role("navigation", name="Pages").get_by_role("link", name="Explore").click()
    current = page.locator('nav[aria-label="Pages"] [aria-current]')
    expect(current).to_have_text("Explore")
    expect(page.locator("#main")).to_have_attribute("aria-busy", "true")
    expect(page.get_by_role("heading", level=1)).to_have_text("Query with SQL")
    held[0].continue_()
    expect(page.get_by_role("heading", level=1)).to_have_text("Explore")
    expect(page.locator("#main")).not_to_have_attribute("aria-busy", "true")


def test_a_filled_dialog_is_not_lost_and_keeps_the_keyboard(page, workbench, csv, tmp_path):
    p = lc.create(tmp_path / "projects" / "held", "classification")
    p.add(csv, "people")
    p.roles("people", left="target")
    page.goto(workbench)
    page.get_by_role("link", name="held").first.click()
    dialog = page.get_by_role("dialog")

    def click(name, place=dialog):
        place.get_by_role("button", name=name, exact=True).first.click()

    # A filled form is still there after a look at another page.
    main, panel = page.locator("#main"), page.locator(".panel")
    click("Clean this table", page)
    click("Write a formula…", panel)
    panel.get_by_label("New column").fill("twice")
    page.get_by_role("navigation").get_by_role("link", name="Explore").click()
    expect(panel.get_by_label("New column")).to_have_count(0)
    page.go_back()
    expect(panel.get_by_label("New column")).to_have_value("twice")

    # A formula with text says so. A save is busy at once, and afterwards the page says what was saved.
    panel.get_by_label("Formula", exact=True).fill("city * 2")
    click("Show what changes", panel)
    expect(panel.get_by_role("alert")).to_contain_text("number(city)")
    panel.get_by_label("Formula", exact=True).fill("age * 2")
    click("Show what changes", panel)
    expect(page.locator("#spoken")).to_contain_text("The new column has a value in")
    expect(panel.get_by_role("button", name="Save this fix")).to_be_focused()
    held = []
    page.route("**/actions/steps", lambda route: held.append(route))
    click("Save this fix", panel)
    expect(panel.get_by_role("button", name="Save this fix")).to_be_disabled()
    expect(page.locator(".clean-state")).to_contain_text("Saving…")
    held[0].continue_()
    expect(page.locator(".clean-state")).to_contain_text("Saved in people as fix 1")
    expect(page.locator("#spoken")).to_contain_text("Saved in people as fix 1")
    assert page.evaluate("document.activeElement !== document.body")
    page.unroute("**/actions/steps")
    main.get_by_role("link", name="Back to people").click()

    # Each step of the target dialog begins at its name, and Close says what is not saved.
    click("Change target or columns…", page)
    expect(dialog.locator("[aria-current=step]")).to_be_focused()
    click("Next")
    expect(dialog.locator("[aria-current=step]")).to_contain_text("Step 2 of 3")
    expect(dialog.locator("[aria-current=step]")).to_be_focused()
    dialog.get_by_role("checkbox", name="city").uncheck()
    click("Close")
    expect(dialog.locator(".leaving")).to_contain_text("Your choice of columns is not saved")
    click("Save and close")
    expect(dialog).to_have_count(0)
    assert p.store.table_entry("people")["roles"]["city"] == "ignore"


def test_messages_come_back_after_files_were_added(page, workbench, csv, tmp_path):
    lc.create(tmp_path / "projects" / "files")
    (tmp_path / "small.csv").write_text("a,b\n1,x\n2,y\n")
    page.goto(workbench)
    page.get_by_role("link", name="files").first.click()
    page.get_by_role("button", name="Add data…").first.click()
    dialog = page.get_by_role("dialog")
    expect(dialog.get_by_role("heading", name="Add data")).to_be_focused()
    page.set_input_files("input[type=file]", [csv, tmp_path / "small.csv"])
    expect(dialog.locator(".spoken")).to_contain_text("2 files chosen")
    name = dialog.get_by_label("Table name for small.csv")
    first = dialog.locator("input[aria-label^='Table name for']").first
    given = name.input_value()
    name.fill(first.input_value())
    dialog.get_by_role("button", name="Add 2 tables").click()
    expect(name).to_have_attribute("aria-invalid", "true")
    expect(name).to_be_focused()
    name.fill(given)
    page.keyboard.press("Escape")  # brings the message into the dialog, which then draws itself anew
    dialog.get_by_role("button", name="Add 2 tables").click()
    dialog.get_by_role("button", name="Close", exact=True).click()
    page.get_by_role("navigation", name="Tables").get_by_role("link", name="small").click()
    page.get_by_label("a is used as", exact=True).select_option("id")
    page.keyboard.press("Control+s")
    expect(page.locator("#toasts")).to_contain_text("Saved in small")


def test_a_column_that_may_give_the_answer_away_holds_up_the_test_rows(page, workbench, tmp_path):
    """The question comes with the inputs and again on the run. The next step waits for the answer, which is kept."""
    problems = []
    page.on("pageerror", lambda e: problems.append(str(e)))
    rng = np.random.default_rng(0)
    responds = rng.random(400) < 0.6
    reason = np.where(~responds & (rng.random(400) < 0.5), "Death", rng.choice(["Completed", "Moved"], 400))
    columns = {"visit_id": range(400), "dose": rng.normal(size=400) + 2 * responds, "reason": reason}
    pl.DataFrame({**columns, "response": np.where(responds, "yes", "no")}).write_csv(tmp_path / "trial.csv")
    p = lc.create(tmp_path / "projects" / "trial", task="classification")
    p.add(tmp_path / "trial.csv")
    p.roles("trial", response="target")
    p.split("trial")
    p.train("logistic")
    page.goto(workbench)
    page.get_by_role("link", name="trial").first.click()
    following = page.locator(".next")
    page.get_by_role("navigation").get_by_role("link", name="Model").click()
    run = page.locator('[data-run="0001"]')
    expect(run).to_contain_text('When this model says "yes", it is right in')
    expect(run).to_contain_text("Do you know reason before response?")
    expect(run.get_by_role("button", name="Score test rows…")).not_to_have_class("main")

    # The step is on this very page, so its link leads to a place on it instead of nowhere.
    following.get_by_role("link", name="Say whether you know reason before the outcome").click()
    # It leads to the question, not to one of the answers: one more Enter must not give it.
    question = run.get_by_role("listitem").filter(has_text="Do you know reason before response?")
    expect(question).to_be_focused()
    run.get_by_role("button", name="Yes, I know reason before").click()
    expect(run).to_contain_text("You said that you know reason before response.")
    expect(page.get_by_role("row", name="0001")).not_to_contain_text("May know the answer beforehand")
    run.get_by_role("button", name="Change the answer about reason").click()
    expect(run).to_contain_text("Do you know reason before response?")
    run.get_by_role("button", name="No, leave reason out").click()
    expect(following).to_contain_text("Train again without reason")
    following.get_by_role("link").click()
    train = page.locator(".panel").get_by_role("button", name="Train", exact=True)
    expect(train).to_be_focused()

    # How often a model is trained stands beside the button before it starts.
    page.get_by_text("Settings of this model", exact=True).click()
    page.get_by_label("Freedom to fit the rows").fill("0.1, 1")
    expect(
        page.get_by_text("2 combinations, 10 trainings. You can finish early and keep the best.")
    ).to_be_visible()
    train.click()
    expect(page.locator('[data-run="0002"]')).to_be_visible()
    expect(page.get_by_role("row", name="0002")).to_contain_text("What differs: without reason")
    expect(page.get_by_role("row", name="0001")).to_contain_text("May know the answer beforehand")
    expect(following).to_contain_text("Score the test rows once")
    expect(page.get_by_role("button", name="Score test rows…")).to_have_class("main")

    # The predictions stand beside the column that names the rows, and the file is named after table and run.
    page.locator('[data-run="0002"]').get_by_role("link", name="Predict new rows").click()
    expect(page.get_by_role("combobox", name="Rows")).to_have_value("")  # it learned from the only table
    page.get_by_role("combobox", name="Rows").select_option("trial")
    page.locator(".panel").get_by_role("button", name="Predict", exact=True).click()
    result = page.locator(".says").last
    expect(result).to_contain_text("trial-run-0002.csv")
    expect(result).to_contain_text("of these rows taught the model")
    expect(result.get_by_role("columnheader").first).to_contain_text("visit_id")
    assert not problems


def test_a_way_back_that_is_out_of_date_is_refused(page, workbench, split, tmp_path):
    """The dialog names both versions. When somebody was faster, nothing moves and the page shows how it stands."""
    split.register(split.train("logistic"), "churn")
    split.register(1, "churn")
    split.register(1, "churn")
    rows = people(100, seed=5)
    rows.write_csv(tmp_path / "more.csv")
    rows.rename({"income": "income_k"}).write_csv(tmp_path / "renamed.csv")
    split.add(tmp_path / "more.csv")
    split.add(tmp_path / "renamed.csv")
    for version in (1, 2, 3):
        split.promote("churn", version, by="Ada", reason=f"number {version}", waive=True)
    shutil.copytree(split.store.path, tmp_path / "projects" / "demo")
    there = lc.open(tmp_path / "projects" / "demo")
    page.goto(workbench)
    page.get_by_role("link", name="demo").first.click()
    page.get_by_role("navigation").get_by_role("link", name="Deploy").click()
    page.get_by_role("link", name="Versions").click()
    expect(page.get_by_text("Version 3 went live on")).to_contain_text("number 3")
    expect(page.get_by_text("Version 3 went live on")).to_contain_text(
        "set aside: says what it is for, final evaluation"
    )
    page.get_by_role("button", name="Roll back…").click()
    box = page.get_by_role("dialog")
    expect(box).to_contain_text("Production goes from 3 back to 2")
    there.rollback("churn", by="Tomas", reason="quicker")
    box.get_by_label("Your name").fill("Ada")
    box.get_by_label("Reason").fill("too late")
    box.get_by_role("button", name="Roll back").click()
    expect(box).to_contain_text("Production is now version 2, not 3.")
    assert there.models()[0]["production"] == 2
    box.get_by_role("button", name="Cancel").click()
    expect(page.get_by_text("Version 2 was put back on")).to_contain_text(
        "When it was promoted, 2 checks did not pass"
    )
    page.get_by_role("navigation", name="Show").get_by_role("link", name="Use").click()

    # A table without a column of the model can be chosen, to see which one is missing.
    page.get_by_role("combobox", name="Rows").select_option("renamed")
    expect(page.locator(".panel")).to_contain_text(
        "The model needs income. renamed has income_k, with similar values. Is it the same column?"
    )
    expect(page.get_by_role("button", name="Predict", exact=True)).to_be_disabled()
    page.get_by_role("combobox", name="Rows").select_option("more")
    page.get_by_role("button", name="Predict", exact=True).click()
    result = page.locator(".says").last
    expect(result.get_by_text(re.compile(r"^The first 20 of \d+ rows\."))).to_be_visible()
    expect(result.locator("th button")).to_have_count(0)  # sorting 20 rows would not find the highest of all


def test_what_is_found_is_named_before_test_rows_and_fixed_in_all_columns(page, workbench, tmp_path):
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    rows = range(200)
    data = {"nr": [f"P{i}" for i in rows], "made": [["yes", "no"][i % 2] for i in rows]}
    data |= {f"QOL_{k}": [-9 if (i + k) % 20 == 0 else i % 5 for i in rows] for k in range(1, 7)}
    data |= {"seen": [i % 3 == 0 for i in rows]}
    pl.DataFrame(data).write_csv(tmp_path / "trial.csv")
    p = lc.create(tmp_path / "projects" / "study", task="classification")
    p.add(tmp_path / "trial.csv")
    p.roles("trial", made="target", nr="id")
    dialog = page.get_by_role("dialog")

    page.goto(workbench)
    page.get_by_role("link", name="study").first.click()
    words = "codes for “not known” in QOL (6 columns)"
    expect(page.locator(".steps")).to_contain_text(words)
    step(page, "Target and test rows")
    page.get_by_role("button", name="Set test rows aside…").click()
    expect(dialog).to_contain_text(words)
    which = dialog.get_by_label("Outcome to predict").locator("option")
    expect(which).to_have_text(["yes (true)", "no (false)"])  # the usual one is named, not explained
    dialog.get_by_role("button", name="Close", exact=True).click()
    page.get_by_role("link", name="Look at what was found in trial").click()
    expect(page.locator(".says")).to_contain_text("QOL (6 columns) is -9 in 10 rows of each column")
    expect(page.locator(".says").get_by_text("false", exact=True)).to_have_count(0)
    expect(page.get_by_role("link", name="Set test rows aside")).to_be_visible()  # once is enough

    panel, state = page.locator(".panel"), page.locator(".clean-state")

    def clean(search):
        page.goto(page.url.split("?")[0] + "?table=trial")
        expect(page.get_by_role("button", name="Clean this table")).to_be_visible()
        page.get_by_label("Find column").fill(search)
        page.get_by_role("button", name="Select all shown").click()
        page.get_by_role("button", name="Clean the selected columns").click()

    clean("seen")  # true or false: a fix for numbers is not offered
    expect(panel.get_by_role("button", name="Turn wrong values into blanks…")).to_have_count(0)
    panel.get_by_role("button", name="Put numbers into groups…").click()
    # Not another column that nobody chose.
    expect(panel.locator("label", has_text="Column").locator("select").first).to_have_value("")
    clean("QOL")
    page.get_by_label("Tick seen", exact=True).check()
    panel.get_by_role("button", name="Turn wrong values into blanks…").click()
    expect(panel.locator(".notice")).to_contain_text("seen cannot get this fix")
    panel.get_by_label("Values that mean 'not known'").fill("-9")
    panel.get_by_role("button", name="Show what changes").click()
    expect(panel.locator(".lead")).to_have_text("60 values in QOL (6 columns) would change. No row is lost.")
    panel.get_by_role("button", name="Save this fix").click()
    expect(state).to_contain_text("Saved in trial as fix 1.")
    assert all(p.frame("trial")[f"QOL_{k}"].min() == 0 for k in range(1, 7))
    assert not problems


def test_all_rows_are_sorted_from_the_heading(page, workbench, tmp_path):
    pl.DataFrame({"nr": range(250), "spent": [(i * 37) % 250 for i in range(250)]}).write_csv(
        tmp_path / "shop.csv"
    )
    lc.create(tmp_path / "projects" / "sales").add(tmp_path / "shop.csv")
    page.goto(workbench)
    page.get_by_role("link", name="sales").first.click()
    page.get_by_role("link", name="Rows", exact=True).click()
    grid = page.get_by_role("region", name="Rows of shop")
    head, first = grid.get_by_role("columnheader", name="spent"), grid.locator("tbody tr").first
    button = head.get_by_role("button")
    button.focus()
    for state, top in (("ascending", 0), ("descending", 249), ("none", 0)):
        page.keyboard.press("Enter")
        expect(head).to_have_attribute("aria-sort", state)
        expect(first.locator("td").last).to_have_text(str(top))
        expect(button).to_be_focused()
    page.keyboard.press("Enter")
    page.keyboard.press("Enter")
    expect(page.get_by_text("All 250 rows are sorted by spent, highest first.")).to_be_attached()
    page.get_by_role("button", name="Next", exact=True).click()
    expect(
        page.get_by_role("heading", name="Rows 101 to 200 of 250, by spent, highest first")
    ).to_be_visible()
    expect(first.locator("td").last).to_have_text("149")
    page.get_by_role("link", name="2 columns").click()
    page.get_by_role("link", name="Rows", exact=True).click()  # the same place again
    expect(first.locator("td").last).to_have_text("149")


def test_a_weak_match_and_a_replaced_table_say_so(page, workbench, tmp_path):
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    p = lc.create(tmp_path / "projects" / "shop")
    for name, text in {
        "customers": "customer_id,name\n" + "".join(f"{i},N{i}\n" for i in range(100, 120)),
        "orders": "order_id,customer_id,price\n"
        + "".join(f"{i},{100 + i % 20},5\n" for i in range(100, 200)),
        "towns": "customer_id,town\n" + "".join(f"{i},T{i}\n" for i in range(100, 120)),
    }.items():
        (tmp_path / f"{name}.csv").write_text(text)
        p.add(tmp_path / f"{name}.csv")
    page.goto(workbench)
    page.get_by_role("link", name="shop").first.click()
    page.get_by_role("link", name="Combine tables").click()
    page.get_by_role("checkbox", name=re.compile("^orders")).check()
    expect(page.get_by_role("button", name="Remove average of price")).to_be_visible()
    page.get_by_role("checkbox", name=re.compile("^towns")).check()
    towns, orders = (page.get_by_role("group", name=f"About {name}") for name in ("towns", "orders"))
    expect(towns).to_contain_text("One row per customer")
    expect(towns).to_contain_text("1 column added.")
    orders.get_by_role("button", name="Up to 5 rows per customer").click()
    summarize(page, "price", "total")
    expect(orders).to_contain_text("3 columns added.")
    page.get_by_label("Column of orders, match 1").select_option("order_id")
    expect(orders).to_contain_text("The suggested match finds more rows")
    orders.get_by_role("button", name=re.compile("^Details")).click()
    expect(orders).to_contain_text(
        "customer_id = order_id finds a match for 20% of the rows of orders. The suggested customer_id = customer_id "
        "finds one for 100%."
    )
    orders.get_by_role("button", name="Use the suggested match").first.click()
    expect(page.get_by_label("Column of orders, match 1")).to_have_value("customer_id")
    expect(orders).not_to_contain_text("The suggested match")

    page.get_by_role("button", name="Add data…").first.click()
    dialog = page.get_by_role("dialog")
    (tmp_path / "towns.csv").write_text("customer_id,town\n1,X\n2,Y\n")
    page.set_input_files("input[type=file]", [tmp_path / "towns.csv"])
    expect(dialog).to_contain_text("Replaces the 20 rows of towns.")
    expect(dialog.get_by_role("button", name="Replace towns")).to_be_visible()
    dialog.get_by_role("button", name="Keep both towns").click()
    expect(dialog.get_by_label("Table name for towns.csv")).to_have_value("towns_2")
    page.set_input_files("input[type=file]", [tmp_path / "customers.csv"])
    dialog.get_by_role("button", name="Add 1 table, replace 1 table").click()
    title = dialog.get_by_role("heading", name="1 table added, 1 table replaced")
    expect(title).to_be_visible()
    assert p.frame("towns").height == 20 and p.frame("towns_2").height == 2
    assert not problems


def test_the_open_table_is_in_sight_on_a_low_screen(page, workbench, tmp_path):
    p = lc.create(tmp_path / "projects" / "league")
    for i in range(8):
        pl.DataFrame({"a": [1, 2]}).write_csv(tmp_path / f"table_{i}.csv")
        p.add(tmp_path / f"table_{i}.csv")
    page.set_viewport_size({"width": 1366, "height": 600})
    page.goto(workbench)
    page.get_by_role("link", name="league").first.click()
    tables = page.get_by_role("navigation", name="Tables")
    page.goto(page.url.split("#")[0] + "#/league/data?table=table_6")
    expect(tables.get_by_role("link", name="table_6")).to_be_in_viewport(ratio=0.95)
    assert tables.get_by_role("list").evaluate("(list) => list.clientHeight") >= 3 * 34
    for name in ("Search", "Disk space", "Dark colours"):
        found = page.locator(".tail").get_by_text(name, exact=True).locator("xpath=..")
        expect(found).to_be_in_viewport(ratio=1)


def test_explore_draws_time_whole_and_marks_an_older_answer(page, workbench, tmp_path):
    days = pl.date_range(pl.date(2023, 1, 1), pl.date(2024, 6, 10), eager=True)
    n = pl.Series(range(len(days)))
    p = lc.create(tmp_path / "projects" / "whole")
    channel = (n % 3).cast(pl.String).replace_strict({"0": "shop", "1": "web", "2": "phone"})
    table = pl.DataFrame(
        {"day": days, "channel": channel, "region": channel.reverse(), "discount": (n * 7 % 11) / 2}
    )
    table.write_parquet(tmp_path / "sales.parquet")
    p.add(tmp_path / "sales.parquet")
    page.goto(workbench)
    home = f"{page.url.split('#')[0]}#/whole/explore?table=sales"
    page.goto(f"{home}&q=chart")
    answer = page.locator(".says").first
    expect(answer.get_by_role("heading", name="Number of rows")).to_be_visible()  # never a total by itself
    page.locator(".panel").get_by_label("Colour").select_option("channel")
    expect(answer.locator("figure .legend").first).to_contain_text("phone")
    expect(answer).to_contain_text("The last month is not complete")

    page.goto(f"{home}&q=groups")
    page.get_by_role("button", name="Test", exact=True).click()
    expect(answer.locator(".lead").first).to_be_visible()
    expect(page.get_by_text("your earlier choices")).to_be_hidden()
    group = page.locator(".panel select").nth(1)
    before = group.input_value()
    group.select_option("region")
    expect(page.get_by_text("your earlier choices")).to_be_visible()
    group.select_option(before)
    expect(page.get_by_text("your earlier choices")).to_be_hidden()


def test_everyday_charts_on_explore(page, workbench, tmp_path):
    rng = np.random.default_rng(1)
    n = 3000
    arm = rng.choice(["placebo", "low", "high", "usual"], n, p=[0.4, 0.3, 0.2, 0.1])
    table = pl.DataFrame(
        {
            "arm": arm,
            "agegroup": rng.integers(1, 6, n),
            "study": rng.choice([1, 2], n),
            "weight": rng.normal(70, 9, n).round(1),
            "pressure": (rng.normal(120, 12, n) - 8 * (arm == "high")).round(1),
        }
    )
    table.write_parquet(tmp_path / "t.parquet")
    lc.create(tmp_path / "projects" / "every").add(tmp_path / "t.parquet")
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    page.goto(workbench)
    page.goto(f"{page.url.split('#')[0]}#/every/explore?table=t&q=chart")
    says, panel = page.locator(".says").first, page.locator(".panel").first
    lead = says.locator(".lead")

    def take_field(name, value):
        label = panel.locator("label").filter(has=page.locator("span", has_text=re.compile(f"^{name}$")))
        label.locator("select").select_option(value)

    # Both columns are named, and all five age groups are there although only three get a colour.
    take_field("Across", "study")
    take_field("Colour", "agegroup")
    expect(says.get_by_role("heading", name="Number of rows by agegroup and study")).to_be_visible()
    expect(says.locator(".legend")).to_contain_text("study = 1")
    assert page.evaluate("document.querySelector('.says svg.plot').plot.made.targets.length") == 10

    take_field("Colour", "")
    take_field("Across", "pressure")
    expect(lead).to_contain_text("Half of the values lie between")
    bars = "document.querySelector('.says svg.plot').plot.made.targets.map((t) => t.tip)"
    wide = page.evaluate(bars)
    says.get_by_role("button", name="Zoom in").click()
    says.get_by_role("button", name="Zoom in").click()
    says.get_by_role("button", name="Zoom in").click()
    expect(says.locator(".state")).to_contain_text("In this part each bar is")
    assert not set(page.evaluate(bars)) & set(wide)
    take_field("Colour", "arm")
    expect(says.locator(".legend")).to_contain_text("arm = high")
    expect(says).to_contain_text("other value of arm (usual)")

    take_field("Colour", "")
    take_field("Across", "arm")
    take_field("Up", "pressure")
    expect(lead).to_contain_text("lowest for arm = high")
    says.get_by_role("link", name="Test whether they differ").click()
    page.get_by_role("button", name="Test", exact=True).click()
    expect(says).to_contain_text("pressure")
    expect(page.get_by_role("heading", name="Average pressure by arm")).to_be_visible()

    page.goto(f"{page.url.split('#')[0]}#/every/explore?table=t&q=chart")
    take_field("Up", "")
    take_field("Colour", "study")
    take_kind(page, "share")
    expect(lead).to_contain_text("The share of study = 1 is highest for arm =")
    says.get_by_role("button", name="Add to report").click()
    expect(page.get_by_role("link", name="Report (1)")).to_be_visible()

    take_field("Colour", "")
    take_field("Across", "weight")
    take_field("Up", "pressure")
    take_kind(page, "density")
    expect(lead).to_contain_text("Half of the rows lie in")
    says.get_by_role("application").focus()
    page.keyboard.press("ArrowRight")
    expect(says.locator(".tip")).to_contain_text("row")
    assert not problems


def test_the_report_keeps_words_cautions_and_order(page, workbench, tmp_path):
    lines = [f"2024-{m:02d}-{d:02d},{'abc'[d % 3]},{m * d % 17}" for m in range(1, 13) for d in range(1, 21)]
    (tmp_path / "t.csv").write_text("day,arm,score\n" + "\n".join(lines))
    p = lc.create(tmp_path / "projects" / "words")
    p.add(tmp_path / "t.csv")
    page.goto(workbench)
    home = f"{page.url.split('#')[0]}#/words"
    unsaved = "!dispatchEvent(new Event('beforeunload', { cancelable: true }))"

    def add(name):
        page.locator("main").get_by_role("button", name="Add to report").first.click()
        expect(page.get_by_role("link", name=name)).to_be_visible()

    page.goto(f"{home}/explore?table=t&q=chart")
    page.get_by_role("button", name="Zoom in").first.click()
    page.locator(".chart-box").first.get_by_role("button", name="Add to report").dblclick()
    expect(page.get_by_role("link", name="Report (1)")).to_be_visible()
    page.locator(".chart-box").first.get_by_role("button", name="Add to report").click()
    expect(page.locator("#toasts")).to_contain_text("already in the report")
    expect(page.get_by_role("link", name="Report (1)")).to_be_visible()
    p.steps("t", [{"op": "filter", "formula": "score > 2"}])
    page.goto(f"{home}/explore?table=t&q=groups")
    page.get_by_role("button", name="Test", exact=True).click()
    expect(page.get_by_role("heading", name="Which groups differ")).to_be_visible()
    add("Report (2)")

    page.goto(f"{home}/report")
    # The title is saved on the way to the summary. That save is slow, and must not undo the next one.
    page.evaluate(
        """() => {
            const send = fetch;
            let slow = true;
            window.fetch = async (to, how) => {
                if (slow && how?.method === "PUT" && String(to).endsWith("/report")) {
                    slow = false;
                    await new Promise((done) => setTimeout(done, 400));
                }
                return send(to, how);
            };
        }"""
    )
    page.get_by_label("Title").fill("Arms compared")
    page.get_by_label("Summary").fill("No arm stands out")
    comment = page.get_by_label("Your comment").first
    comment.click()  # leaving the summary saves both
    expect(page.locator("#toasts")).to_contain_text("Saved.")
    page.keyboard.type("Look at spring")
    assert page.evaluate(unsaved)
    with page.expect_response(lambda r: "/findings/" in r.url):
        page.keyboard.press("Tab")
    page.wait_for_timeout(100)
    assert not page.evaluate(unsaved)
    page.reload()
    expect(page.get_by_label("Title")).to_have_value("Arms compared")
    expect(page.get_by_label("Summary")).to_have_value("No arm stands out")
    expect(comment).to_have_value("Look at spring")

    names = page.locator("main section h2").filter(has_not_text="How this was done")
    order = names.all_inner_texts()
    page.get_by_role("button", name=f"Remove {order[0]}", exact=True).click()
    expect(names).to_have_count(1)
    page.get_by_role("button", name="Undo", exact=True).click()
    expect(names).to_have_text(order)
    expect(comment).to_have_value("Look at spring")

    with page.expect_download() as saved:
        page.get_by_role("button", name="Save as HTML").click()
        page.get_by_role("button", name="Save the file").click()
    saved.value.save_as(tmp_path / "report.html")
    page.goto((tmp_path / "report.html").as_uri())
    for text in ("Zoomed in: only day from", "The table t has changed since this was made.", "Look at spring",
                 "Which groups differ", "Table t with 240 rows from t.csv, without cleaning steps", "keep rows where score > 2"):  # fmt: skip
        expect(page.get_by_text(text).first).to_be_visible()
    assert page.evaluate("document.fonts.check('16px \"Hanken Grotesk\"')")
    assert not page.evaluate("performance.getEntriesByType('resource').filter((r) => /^http/.test(r.name))")


def test_the_report_draws_what_came_from_elsewhere_and_moves_results(page, workbench, tmp_path):
    (tmp_path / "t.csv").write_text("arm,score\n" + "\n".join(f"{'abc'[i % 3]},{i}" for i in range(60)))
    p = lc.create(tmp_path / "projects" / "doors")
    p.add(tmp_path / "t.csv")
    p.add_to_report("Rows per arm", "summarize", table="t", by=["arm"])
    p.add_to_report("First rows", "query", sql="SELECT score FROM t LIMIT 3")
    page.goto(workbench)
    with page.expect_response(lambda r: r.url.endswith("/image")):
        page.goto(f"{page.url.split('#')[0]}#/doors/report")
    expect(page.locator("svg.kept")).to_have_count(1)
    assert "<svg" in p.store.path.joinpath("findings.json").read_text("utf-8")
    names = page.locator("main section h2").filter(has_not_text="How this was done")
    page.get_by_role("button", name="Move Rows per arm down").click()
    expect(names).to_have_text(["First rows", "Rows per arm"])
    assert [r["title"] for r in p.report()["results"]] == ["First rows", "Rows per arm"]
    expect(page.locator("#spoken")).to_contain_text("It is number 2 of 2")

    # Another window saved other words. What is typed here stays, and is saved by leaving the box once more.
    comment = page.get_by_label("Your comment").first
    from lowcodeml import report

    first = report.findings(p.store)[0]["id"]
    report.comment_on(p.store, first, "Theirs")
    comment.fill("Mine")
    page.get_by_label("Title").focus()
    expect(page.locator("#toasts")).to_contain_text("It now says: “Theirs”")
    expect(comment).to_have_value("Mine")
    assert report.findings(p.store)[0]["comment"] == "Theirs"
    comment.focus()
    page.get_by_label("Title").focus()
    expect(page.locator("#toasts")).to_contain_text("Saved.")
    assert report.findings(p.store)[0]["comment"] == "Mine"
    with page.expect_download() as saved:
        page.get_by_role("button", name="Save as HTML").click()
        page.get_by_role("button", name="Save the file").click()
    saved.value.save_as(tmp_path / "browser.html")
    p.report(tmp_path / "python.html")
    assert (tmp_path / "browser.html").read_bytes() == (tmp_path / "python.html").read_bytes()


def test_the_saved_report_warns_above_the_chart_and_writes_years_plainly(page, workbench, tmp_path):
    scores = pl.Series([20.0 + i % 9 for i in range(200)] + [999.0] * 8)
    frame = pl.DataFrame({"yr": [2022 + i % 3 for i in range(208)], "score": scores})
    frame.write_parquet(tmp_path / "t.parquet")
    lc.create(tmp_path / "projects" / "years").add(tmp_path / "t.parquet")
    page.goto(workbench)
    home = f"{page.url.split('#')[0]}#/years"
    page.goto(f"{home}/explore?table=t&q=chart")
    page.locator('label.field:has(> span:text-is("Up")) > select').select_option("score")
    page.locator('label.field:has(> span:text-is("Summary")) > select').select_option("mean")
    expect(page.locator(".says .notice")).to_contain_text("score is 999 in 8 rows")
    page.locator(".chart-box").get_by_role("button", name="Add to report").click()
    expect(page.get_by_role("link", name="Report (1)")).to_be_visible()
    page.goto(f"{home}/report")
    with page.expect_download() as saved:
        page.get_by_role("button", name="Save as HTML").click()
        page.get_by_role("button", name="Save the file").click()
    saved.value.save_as(tmp_path / "report.html")
    page.goto((tmp_path / "report.html").as_uri())
    care = page.locator(".care")
    expect(care).to_contain_text("score is 999 in 8 rows")
    assert "Clean this table" not in page.content()
    assert care.bounding_box()["y"] < page.locator("svg.kept").bounding_box()["y"]
    expect(page.locator("section").first.locator("tbody td").first).to_have_text(re.compile(r"^202\d$"))


def test_a_query_and_a_combination_are_not_lost_without_a_question(page, workbench, tmp_path):
    p = lc.create(tmp_path / "projects" / "ask")
    for name in ("one", "two"):
        (tmp_path / f"{name}.csv").write_text("id,v\n1,2\n2,3\n")
        p.add(tmp_path / f"{name}.csv")
    page.goto(workbench)
    home = f"{page.url.split('#')[0]}#/ask"
    unsaved = "!dispatchEvent(new Event('beforeunload', { cancelable: true }))"
    page.goto(f"{home}/data?view=sql&table=one")
    expect(page.get_by_text("2 rows", exact=True).last).to_be_visible()
    assert not page.evaluate(unsaved)
    text = page.get_by_label("Query", exact=True)
    text.fill("SELECT v FROM two")
    assert page.evaluate(unsaved)
    page.get_by_role("button", name="Run", exact=True).click()
    expect(page.get_by_role("columnheader", name="id")).to_have_count(0)
    # The answer can already be there from before Run, which first reads the query back and then remembers it.
    page.wait_for_function(unsaved.removeprefix("!"))
    page.reload()
    page.get_by_role("button", name="Saved and recent…").click()
    expect(page.get_by_role("dialog")).to_contain_text("SELECT v FROM two")

    page.goto(f"{home}/data?view=combine&table=one")
    box = page.get_by_role("checkbox", name="two")
    expect(box).to_be_checked()
    assert not page.evaluate(unsaved)
    box.uncheck()
    assert not page.evaluate(unsaved)
    box.check()
    assert page.evaluate(unsaved)


def test_the_list_of_columns_agrees_with_the_clean_card(page, workbench, tmp_path):
    rows = range(300)
    pl.DataFrame(
        {
            "visit_id": rows,
            "bmi": [999.0 if i % 30 == 0 else 20 + i % 11 + 0.51 for i in rows],
            "dose": [i % 7 for i in rows],
            "made": [["yes", "no"][i % 2] for i in rows],
        }
    ).write_csv(tmp_path / "trial.csv")
    p = lc.create(tmp_path / "projects" / "study", task="classification")
    p.add(tmp_path / "trial.csv")
    p.roles("trial", made="target")
    page.goto(workbench)
    page.get_by_role("link", name="study").first.click()
    expect(page.locator(".found-line")).to_have_text("Found: codes for “not known” in bmi.")
    page.get_by_role("checkbox", name="Only the 1 with a finding").check()
    page.get_by_role("button", name="bmi", exact=True).click()
    expect(page.locator(".wide .notice")).to_contain_text("bmi is 999 in 10 rows")
    page.get_by_role("checkbox", name="Only the 1 with a finding").uncheck()

    use, goal = (page.get_by_label(f"{c} is used as", exact=True) for c in ("dose", "made"))
    use.focus()
    use.select_option("target")
    expect(goal).to_have_value("")
    use.select_option("ignore")  # the arrow keys pass over "Target" on the way
    expect(goal).to_have_value("target")
    expect(use).to_be_focused()
    expect(page.locator(".savebar")).to_contain_text("1 unsaved change")
    use.select_option("")

    page.get_by_role("link", name="Rows", exact=True).click()
    page.get_by_role("button", name="Next", exact=True).click()
    expect(page.locator("#spoken")).to_contain_text("Rows 101 to 200 of 300.")
    grid = page.get_by_role("region", name="Rows of trial")
    expect(grid.locator("tbody tr").first.locator("td").nth(1)).to_have_text("21.51")


def test_a_summary_that_counts_rows_twice_says_so_beside_the_result(page, workbench, tmp_path):
    p = lc.create(tmp_path / "projects" / "shop")
    (tmp_path / "orders.csv").write_text("order_id,fee\n1,10\n2,20\n")
    (tmp_path / "lines.csv").write_text("order_id,price\n1,1\n1,2\n1,3\n2,4\n")
    p.add(tmp_path / "lines.csv")
    p.add(tmp_path / "orders.csv")
    page.goto(workbench)
    page.get_by_role("link", name="shop").first.click()
    page.get_by_role("link", name="Query with SQL").click()
    page.get_by_label("Add another table").select_option("orders")
    page.get_by_role("radio", name=re.compile("^A summary")).check()
    page.get_by_role("button", name="Another summary").click()
    page.get_by_label("Summary", exact=True).last.select_option("total")
    page.get_by_label("Column to summarize").select_option('["orders","fee"]')
    said = page.locator(".query-answer .notice")
    expect(said).to_contain_text("the total of fee (orders) counts it more than once")
    expect(said).to_contain_text("start from orders and summarize lines")


def test_only_the_step_that_is_still_to_do_is_open(page, workbench, tmp_path):
    rows = range(200)
    pl.DataFrame({"size": rows, "left": [["yes", "no"][i % 3 == 0] for i in rows]}).write_csv(
        tmp_path / "a.csv"
    )
    p = lc.create(tmp_path / "projects" / "steps", task="classification")
    p.add(tmp_path / "a.csv")
    page.goto(workbench)
    page.get_by_role("link", name="steps").first.click()
    heads, bodies = page.locator(".step-row > button"), page.locator(".steps > .part:visible")
    expect(heads).to_have_count(4)
    expect(
        page.get_by_role("group", name="Target and test rows")
    ).to_be_visible()  # nothing to clean was found
    expect(bodies).to_have_count(1)
    expect(heads.nth(1)).to_contain_text("nothing stands out")
    expect(heads.nth(2)).to_contain_text("not chosen yet")

    heads.nth(0).focus()
    page.keyboard.press("Enter")
    expect(heads.nth(0)).to_have_attribute("aria-expanded", "true")
    expect(page.get_by_role("group", name="File")).to_contain_text("200 rows")
    expect(bodies).to_have_count(1)
    page.get_by_role("link", name="Rows", exact=True).click()  # what somebody opened stays open
    expect(page.get_by_role("link", name="Rows", exact=True)).to_have_attribute("aria-current", "true")
    expect(page.get_by_role("group", name="File")).to_be_visible()
    heads.nth(0).click()
    expect(bodies).to_have_count(0)

    p.roles("a", left="target")
    p.split("a")
    page.reload()
    expect(heads.nth(2)).to_contain_text("left, 40 aside")
    expect(bodies).to_have_count(0)  # everything is done, so the table has the room


def test_a_visit_table_is_cleaned_beside_its_quality(page, workbench, tmp_path):
    """99 is found where it stands apart, and blanks are carried over per patient, all on one page."""
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    rows = range(120)
    pl.DataFrame(
        {
            "PATIENT_ID": [f"P{i // 4}" for i in rows],
            "day": [3 - i % 4 for i in rows],  # the last visit comes first
            "grade": [99 if i % 15 == 0 else 1 + i % 4 for i in rows],
            "age": [28 + i % 72 for i in rows],
            "weight": [None if i % 4 == 1 else 60 + i // 4 for i in rows],
        }
    ).write_csv(tmp_path / "visits.csv")
    p = lc.create(tmp_path / "projects" / "study", task="analysis")
    p.add(tmp_path / "visits.csv")
    panel, state = page.locator(".panel"), page.locator(".clean-state")

    def click(name):
        page.get_by_role("button", name=name).first.click()

    page.goto(workbench)
    page.get_by_role("link", name="study").first.click()
    click("Clean this table")
    line = page.get_by_role("row").filter(has=page.get_by_label("Tick weight", exact=True))
    expect(line).to_contain_text("25.0%")
    expect(page.get_by_role("row").filter(has=page.get_by_label("Tick grade"))).to_contain_text("not known")

    click("Turn wrong values into blanks…")
    panel.get_by_label("Values that mean 'not known'").fill("99")
    expect(panel).to_contain_text("99 is in 2 columns")
    expect(panel).to_contain_text("it lies among the other values, so it can be a real one")
    click("Tick the 1 where it stands apart")
    expect(page.get_by_label("Tick grade", exact=True)).to_be_checked()
    expect(page.get_by_label("Tick age", exact=True)).not_to_be_checked()
    click("Show what changes")
    expect(panel.locator(".lead")).to_have_text("8 values in grade would change. No row is lost.")
    click("Save this fix")
    expect(state).to_contain_text("Saved in visits as fix 1.")

    click("Clear")
    page.get_by_label("Tick weight", exact=True).check()
    expect(panel.get_by_role("button", name="Fill blanks by statistics…")).to_be_visible()
    click("Fill from the row before or after…")
    # Whose rows they are and which comes first are filled in, because nobody may get the weight of somebody else.
    expect(panel.get_by_label("Separately for each")).to_have_value("PATIENT_ID")
    expect(panel.get_by_label("Which row comes first")).to_have_value("day")
    click("Show what changes")
    expect(panel.locator(".lead")).to_contain_text("30 values in weight would change. No row is lost.")
    click("Save this fix")
    expect(state).to_contain_text("Saved in visits as fix 2.")
    assert p.store.table_entry("visits")["steps"][1] == {
        "op": "fill",
        "columns": ["weight"],
        "how": "forward",
        "within": ["PATIENT_ID"],
        "order": "day",
    }
    assert p.frame("visits")["weight"].to_list() == [60 + i // 4 for i in rows]
    state.get_by_role("button", name="Undo the last fix").click()
    expect(state).to_contain_text("Undone.")
    expect(line).to_contain_text("25.0%")  # measured again in a process of its own

    # Several columns can say whose rows they are and which comes first. The next list appears below the one before.
    click("← All fixes")
    click("Fill from the row before or after…")
    panel.get_by_label("And for each").select_option("grade")
    panel.get_by_label("If that is the same, by").first.select_option("age")
    expect(panel.get_by_label("If that is the same, by")).to_have_count(2)
    click("Show what changes")
    expect(page.locator(".evidence")).to_contain_text("of the same PATIENT_ID, grade, by day, then age")
    panel.get_by_label("Separately for each").select_option("")
    expect(panel.get_by_label("Separately for each")).to_have_value("grade")  # the next one moves up
    panel.get_by_role("radio", name="The same value as its other rows").check()
    expect(panel.get_by_label("Which row comes first")).to_be_hidden()
    panel.get_by_label("Separately for each").select_option("PATIENT_ID")
    click("Show what changes")
    expect(panel.locator(".lead")).to_contain_text("30 values in weight would change.")

    # In a project that only explores, an average can go into the table itself.
    click("← All fixes")
    click("Fill blanks by statistics…")
    click("Add or remove columns…")  # in a window, without going back to the list
    picker = page.get_by_role("dialog")
    picker.get_by_label("Only columns with blanks").uncheck()
    for column in ("age", "weight"):
        picker.get_by_role("checkbox", name=column).check()
    picker.get_by_role("button", name="Use these columns").click()
    expect(page.get_by_label("Tick age", exact=True)).to_be_checked()
    expect(panel).to_contain_text("The value would come from every PATIENT_ID together.")
    panel.get_by_role("radio", name="The middle").check()
    click("Show what changes")
    expect(panel.locator(".lead")).to_contain_text("30 values in weight would change.")
    assert not problems


def test_the_app_finds_the_model_and_its_settings(page, workbench, tmp_path):
    """Several kinds of models, one kind with ranges, and an early end. Each result says how it was found."""
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    people(500).write_csv(tmp_path / "people.csv")
    p = lc.create(tmp_path / "projects" / "hr", task="classification")
    p.add(tmp_path / "people.csv")
    p.roles("people", left="target", id="id")
    p.split("people")
    page.goto(workbench)
    page.get_by_role("link", name="hr").first.click()
    page.get_by_role("navigation").get_by_role("link", name="Model").click()

    take(page, "Model", "Find the best model")
    page.get_by_label("Trials, at most").fill("14")
    expect(page.get_by_text("Up to 14 trials with 5 trainings each.")).to_be_visible()
    page.get_by_text("Kinds of models", exact=True).click()
    for kind in ("XGBoost", "Random forest", "Support vector machine", "Neural network"):
        page.get_by_role("checkbox", name=re.compile(kind)).uncheck()
    page.get_by_text("LightGBM - Gradient-boosted trees", exact=True).last.click()
    page.get_by_label("LightGBM - Gradient-boosted trees, Leaves per tree: to").fill("20")
    page.get_by_label("LightGBM - Gradient-boosted trees, Share of rows per tree", exact=True).select_option(
        "usual"
    )
    page.get_by_label("LightGBM - Gradient-boosted trees, Size of a step", exact=True).select_option("fix")
    page.get_by_label("LightGBM - Gradient-boosted trees, Size of a step: value").fill("0.1")
    page.get_by_label("How much outcomes count, for all of them").select_option("balanced")
    page.get_by_role("button", name="Train", exact=True).click()
    expect(page.get_by_role("heading", name="Run 0001")).to_be_visible()
    expect(page.get_by_role("heading", name="What the search found in 14 trials")).to_be_visible()
    found = p.runs()[-1]["tuning"]
    assert found["space"]["lightgbm"]["num_leaves"] == {"from": 4, "to": 20}
    assert found["fixed"]["lightgbm"] == {"class_weight": "balanced", "learning_rate": 0.1, "subsample": 1}
    assert found["fixed"]["logistic"] == {"class_weight": "balanced"}
    for name in ("How the search went", "Score by kind of model"):
        expect(page.get_by_role("figure", name=name)).to_be_visible()
    page.get_by_text("All 14 trials, best first").click()
    trials = page.get_by_role("region", name="All trials")
    expect(trials.locator("tbody tr")).to_have_count(14)
    kinds = page.locator(".form", has=page.get_by_role("figure", name="Score by kind of model")).last
    kinds.get_by_role("button", name="Add to report").click()

    take(page, "Model", "LightGBM - Gradient-boosted trees")
    page.locator('label.field:has(> span:text-is("Settings")) select').select_option("search")
    page.get_by_label("Trials, at most").fill("10")
    page.get_by_text("Where to look").click()
    page.get_by_role("textbox", name="Leaves per tree: to").fill("40")
    page.get_by_text("More limits", exact=True).click()
    page.get_by_label("Seconds for one trial, at most").fill("30")
    page.get_by_role("button", name="Train", exact=True).click()
    expect(page.get_by_role("heading", name="Run 0002")).to_be_visible()
    run = p.runs()[-1]
    assert run["tuning"]["space"]["lightgbm"]["num_leaves"] == {"from": 4, "to": 40}
    assert run["tuning"]["asked"]["trial_seconds"] == 30 and run["tuning"]["asked"]["minutes"] == 10
    expect(page.get_by_role("figure", name="Which settings mattered")).to_be_visible()

    page.get_by_label("Trials, at most").fill("200")
    page.get_by_role("button", name="Train", exact=True).click()
    page.get_by_role("button", name="Finish now, keep the best").first.click()
    expect(page.get_by_role("heading", name="Run 0003")).to_be_visible()
    assert p.runs()[-1]["tuning"]["ended"] == "stopped"
    expect(page.get_by_text("The search was ended by hand").first).to_be_visible()

    # One trial as a model of its own, and a search that goes on.
    page.get_by_role("region", name="Runs", exact=True).get_by_role("link", name="0002").click()
    expect(page.get_by_role("heading", name="Run 0002")).to_be_visible()
    page.get_by_text("All 10 trials, best first").click()
    other = next(
        t["trial"] for t in run["trials"] if t["mean"] is not None and t["trial"] != run["best_trial"]
    )
    page.get_by_role("button", name=f"Choose trial {other}", exact=True).click()
    page.get_by_role("button", name=f"Train trial {other}", exact=True).last.click()
    expect(page.get_by_role("heading", name="Run 0004")).to_be_visible()
    assert p.runs()[-1]["picked"] == {"run": "0002", "trial": other, "of": 10}
    page.get_by_role("region", name="Runs", exact=True).get_by_role("link", name="0002").click()
    page.get_by_role("button", name="Continue this search…").click()
    dialog = page.get_by_role("dialog")
    expect(dialog.get_by_label("More trials")).to_have_value("20")
    dialog.get_by_label("More trials").fill("2")
    dialog.get_by_role("button", name="Continue", exact=True).click()
    expect(page.get_by_role("heading", name="What the search found in 12 trials")).to_be_visible()
    assert p.runs()[-1]["continues"] == {"run": "0002", "trials": 10, "more": 2, "left_out": 0}
    assert not problems, problems


def test_a_forecast_finds_its_model(page, workbench, tmp_path):
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    (tmp_path / "projects").mkdir(exist_ok=True)
    p = start_forecast(tmp_path / "projects", shops())
    p.split("sales", horizon=4, folds=3)
    page.goto(workbench)
    page.get_by_role("link", name="p", exact=True).first.click()
    page.get_by_role("navigation").get_by_role("link", name="Model").click()
    take(page, "Model", "Find the best model")
    page.get_by_label("Trials, at most").fill("8")
    page.get_by_role("button", name="Train", exact=True).click()
    expect(page.get_by_role("heading", name="Run 0001")).to_be_visible()
    expect(page.get_by_role("heading", name="What the search found in 8 trials")).to_be_visible()
    expect(page.get_by_role("figure", name="Score by kind of model")).to_be_visible()
    take(page, "Model", "LightGBM - Gradient-boosted trees")
    trees = page.locator('label.field:has(> span:text-is("Trees"))')
    expect(trees).to_be_visible()
    page.locator('label.field:has(> span:text-is("Settings")) select').select_option("search")
    expect(trees).to_be_hidden()  # the search looks after them now
    page.get_by_label("Trials, at most").fill("4")
    page.get_by_role("button", name="Train", exact=True).click()
    expect(page.get_by_role("heading", name="Run 0002")).to_be_visible()
    assert not problems, problems


def test_who_is_still_there_counts_until_a_day(page, workbench, tmp_path):
    """The time is blank for everybody who stayed. The page offers to count them until the latest date in the table."""
    rng = np.random.default_rng(0)
    begin = [dt.date(2016, 1, 1) + dt.timedelta(int(d)) for d in rng.integers(0, 1000, 400)]
    end = [s + dt.timedelta(int(d) + 1) for s, d in zip(begin, rng.exponential(480, 400), strict=True)]
    end = [dt.date(2019, 1, 1), *(e if e <= dt.date(2019, 1, 1) else None for e in end[1:])]
    rows = {"begin": begin, "end": end, "gone": ["yes" if e else "no" for e in end], "note": [None] * 400}
    pl.DataFrame(rows).write_csv(tmp_path / "people.csv")
    (tmp_path / "projects").mkdir(exist_ok=True)
    p = lc.create(tmp_path / "projects" / "shop", task="survival")
    p.add(tmp_path / "people.csv")
    p.steps("people", [{"op": "derive", "name": "days", "formula": "days_between(begin, end)"}])
    page.goto(workbench)
    page.get_by_role("link", name="shop", exact=True).first.click()
    page.get_by_role("navigation").get_by_role("link", name="people").click()
    page.get_by_role("navigation").get_by_role("link", name="Explore").click()
    page.get_by_role("link", name="How long until it happens?").click()
    page.get_by_label("How long each row was watched").select_option("days")
    page.get_by_label("Column that says if it had happened").select_option("gone")
    page.get_by_role("button", name="Show curves").click()
    box = page.get_by_role("dialog")
    expect(box.get_by_label("Count them until")).to_have_value("2019-01-01")
    box.get_by_role("button", name="Cancel").click()
    expect(page.get_by_text("in all of them it has not happened yet")).to_be_visible()
    page.get_by_role("button", name="Show curves").click()
    box.get_by_role("button", name="Count them until this day").click()
    expect(page.get_by_role("figure", name="How long until gone is yes")).to_be_visible()
    expect(page.locator("#main").get_by_text("in all of them it has not happened yet")).to_be_hidden()
    formula = 'days_between(begin, if_missing(end, date("2019-01-01")))'
    assert lc.open(p.store.path).store.table_entry("people")["steps"][0]["formula"] == formula
    page.get_by_role("navigation").get_by_role("link", name="Data").click()
    expect(page.get_by_text("Not used (empty)").first).to_be_attached()


def test_something_else_can_end_it(page, workbench, tmp_path):
    """Three values of the event column: each one gets a meaning. The lines and the model then follow it."""
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    rng, rows = np.random.default_rng(4), 600
    first, other, lost = rng.exponential(2, rows), rng.exponential(1.5, rows), rng.uniform(0.5, 6, rows)
    time = np.minimum(np.minimum(first, other), lost)
    end = np.where(lost == time, "still going", np.where(first == time, "relapse", "died"))
    frame = pl.DataFrame(
        {"years": time, "end": end, "size": rng.normal(size=rows), "site": np.arange(rows) % 3}
    )
    frame.write_csv(tmp_path / "people.csv")
    (tmp_path / "projects").mkdir(exist_ok=True)
    p = lc.create(tmp_path / "projects" / "trial", task="survival")
    p.add(tmp_path / "people.csv")
    p.roles("people", years="target", end="event")
    page.goto(workbench)
    page.get_by_role("link", name="trial", exact=True).first.click()
    page.get_by_role("navigation").get_by_role("link", name="people").click()
    page.get_by_role("navigation").get_by_role("link", name="Explore").click()
    page.get_by_role("link", name="How long until it happens?").click()
    expect(page.get_by_role("combobox", name="still going")).to_have_value("open")
    page.get_by_role("button", name="Show curves").click()
    expect(page.get_by_text("Say what relapse, died means.")).to_be_visible()
    page.get_by_role("combobox", name="relapse").select_option("happened")
    page.get_by_role("combobox", name="died").select_option("ended")
    page.get_by_role("button", name="Show curves").click()
    expect(page.get_by_text("At every moment the lines add up to 100%.")).to_be_visible()
    expect(page.get_by_role("heading", name="How it ended")).to_be_visible()
    expect(page.get_by_text("undefined")).to_have_count(0)
    page.get_by_role("navigation").get_by_role("link", name="Model").click()
    expect(page.get_by_role("combobox", name="died")).to_have_value("ended")
    page.get_by_role("button", name="Set aside").click()
    expect(page.get_by_text("models say who comes first but give no chances")).to_be_visible()
    time_asked = page.get_by_role("spinbutton", name="Give chances for this time (years)")
    expect(time_asked).to_be_hidden()
    take(page, "Model", "Trees that let effects change")
    expect(time_asked).to_be_visible()
    take(page, "Model", "Cox regression")
    expect(time_asked).to_be_hidden()
    page.get_by_role("button", name="Train", exact=True).click()
    expect(page.get_by_role("figure", name="Does it tell high from low risk?")).to_be_visible()
    take(page, "Model", "Trees that let effects change")
    time_asked.fill("1")
    page.get_by_role("button", name="Train", exact=True).click()
    expect(page.get_by_text("Effects change over time here")).to_be_visible()
    expect(page.get_by_role("figure", name="Can the chances by 1 be trusted?")).to_be_visible()
    assert not problems


def test_the_time_is_worked_out_from_dates(page, workbench, tmp_path):
    """The target dialog asks for the dates, tells what comes out and asks about rows older than the records. Explore
    then counts them only from there."""
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    rng = np.random.default_rng(1)
    built, last = dt.date(2000, 1, 1), 9132  # 2025-01-01
    start = rng.integers(0, last - 1, 3000)
    end = start + 11.6 * 365 * rng.weibull(2.0, 3000)
    rows = [(a, b if b <= last else None) for a, b in zip(start, end, strict=True) if b > 7305]
    day = [tuple(d and str(built + dt.timedelta(int(d))) for d in r) for r in rows]
    frame = pl.DataFrame(day, schema=["built", "failed"], orient="row")
    frame.with_columns(site=pl.int_range(pl.len()) % 2 + 1).write_csv(tmp_path / "machines.csv")
    (tmp_path / "projects").mkdir(exist_ok=True)
    p = lc.create(tmp_path / "projects" / "plant", task="survival")
    p.add(tmp_path / "machines.csv")
    page.goto(workbench)
    page.get_by_role("link", name="plant", exact=True).first.click()
    page.get_by_role("navigation").get_by_role("link", name="machines").click()
    page.get_by_role("link", name="Choose what to predict").first.click()
    page.get_by_role("button", name="My table has dates instead").click()
    box = page.get_by_role("dialog", name="Work out the time from dates")
    expect(box.get_by_label("When did it start?")).to_have_value("built")
    expect(box.get_by_label("When did it happen?")).to_have_value("failed")
    box.get_by_label("Until this day").fill("2025-01-01")
    box.get_by_label("Count in").select_option("years")
    expect(box.get_by_text("rows were still there on 1 January 2025.")).to_be_visible()
    expect(box.get_by_text("Were some there before your records begin?")).to_be_visible()
    box.get_by_label("Every row was watched from its start").check()
    box.get_by_label("First day of the records").fill("2020-01-01")
    box.get_by_label("First day of the records").blur()
    expect(box.get_by_label("Every row was watched from its start")).not_to_be_checked()
    box.get_by_role("button", name="Make the columns").click()
    expect(box).to_be_hidden()
    box = page.get_by_role("dialog")
    expect(box.get_by_role("radio", name="years_watched")).to_be_checked()
    expect(box.get_by_label("Column that says if it had happened")).to_have_value("has_failed")
    box.get_by_role("button", name="Close").click()
    page.get_by_role("navigation").get_by_role("link", name="Explore").click()
    page.get_by_role("link", name="How long until it happens?").click()
    expect(page.get_by_label("How long each row was watched")).to_have_value("years_watched")
    page.get_by_text("Options", exact=True).click()
    expect(page.get_by_label("Rows count only from")).to_have_value("years_at_entry")
    page.get_by_role("button", name="Show curves").click()
    expect(page.get_by_role("figure", name="How long until has_failed is yes")).to_be_visible()
    expect(page.get_by_text("in the middle case")).to_be_visible()
    expect(page.get_by_text("from the moment they came into view").first).to_be_visible()

    # A newer file asks for the day again, and then the answer comes.
    frame.with_columns(site=pl.lit(1)).write_csv(tmp_path / "machines.csv")
    lc.open(p.store.path).add(tmp_path / "machines.csv")
    page.reload()
    page.get_by_role("button", name="Show curves").click()
    box = page.get_by_role("dialog", name="Until when do you know about them now?")
    box.get_by_role("button", name="Make the columns").click()
    expect(page.get_by_role("figure", name="How long until has_failed is yes")).to_be_visible()
    assert [m for m in problems if "409" not in m and "422" not in m and "400" not in m] == []


def test_who_is_next_among_rows_already_under_way(page, workbench, tmp_path):
    """The form asks for how long the new rows have been there, and the answer has the highest chance on top."""
    rng = np.random.default_rng(0)
    life, seen = 10 * rng.weibull(3, 600), rng.uniform(4, 14, 600)
    failed = np.where(life <= seen, "yes", "no")
    rows = {"size": rng.normal(size=600).round(2), "years": np.minimum(life, seen).round(2), "failed": failed}
    pl.DataFrame(rows).write_csv(tmp_path / "parts.csv")
    pl.DataFrame({"part_id": [1, 2, 3], "size": [0.1] * 3, "age": [1, 8, 5]}).write_csv(tmp_path / "now.csv")
    (tmp_path / "projects").mkdir(exist_ok=True)
    p = lc.create(tmp_path / "projects" / "wear", task="survival")
    p.add(tmp_path / "parts.csv")
    p.add(tmp_path / "now.csv")
    p.roles("parts", years="target", failed="event")
    p.split("parts")
    run = p.train("cox", at=2)
    page.goto(workbench)
    page.get_by_role("link", name="wear", exact=True).first.click()
    page.evaluate(f"location.hash = '#/wear/deploy?model=run:{run['id']}'")
    page.get_by_label("Have the new rows already been running for a while?").select_option("age")
    page.get_by_label("How far ahead (years)").fill("1")
    page.get_by_role("button", name="Predict", exact=True).click()
    table = page.get_by_role("table").filter(has_text="failed_within_1")
    expect(table.get_by_role("columnheader", name="failed_within_1")).to_be_visible()
    first = table.locator("tbody tr").first
    expect(first.locator("td, th").first).to_have_text("2")
    expect(page.get_by_text("The chance is about the next 1").first).to_be_visible()


def test_how_long_until_something_happens(page, workbench, tmp_path):
    """Curves without a model, then the two columns, a model within studies, its charts, one row and new rows."""
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    (tmp_path / "projects").mkdir(exist_ok=True)
    p = lc.create(tmp_path / "projects" / "trial", task="survival")
    for name, rows in {"patients": patients(), "new": patients(40, 5).drop("days", "progressed")}.items():
        rows.write_csv(tmp_path / f"{name}.csv")
        p.add(tmp_path / f"{name}.csv")
    page.goto(workbench)
    page.get_by_role("link", name="trial", exact=True).first.click()
    page.get_by_role("navigation").get_by_role("link", name="patients").click()
    page.get_by_role("navigation").get_by_role("link", name="Explore").click()
    page.get_by_role("link", name="How long until it happens?").click()
    page.get_by_label("How long each row was watched").select_option("days")
    page.get_by_label("Column that says if it had happened").select_option("progressed")
    page.get_by_label("Compare groups of").select_option("arm")
    page.get_by_role("button", name="Show curves").click()
    expect(page.locator("#main").get_by_text("times as often for standard as for new drug")).to_be_visible()
    expect(page.get_by_role("figure", name="How long until progressed is yes")).to_be_visible()
    expect(page.get_by_role("heading", name="Rows still watched")).to_be_visible()

    page.get_by_role("link", name="Choose what to predict").first.click()
    box = page.get_by_role("dialog")
    box.get_by_role("radio", name="days").check()
    # The event is guessed from its name and its two values, and can be changed.
    expect(box.get_by_label("Column that says if it had happened")).to_have_value("progressed")
    box.get_by_role("button", name="Next").click()
    expect(box.get_by_text("progressed (says if it happened)")).to_be_visible()
    box.get_by_role("button", name="Next").click()
    expect(box.get_by_label("Value of progressed that means it happened")).to_have_value("true")
    box.get_by_role("button", name="Set aside").click()
    expect(page.get_by_text("test rows, locked").first).to_be_visible()

    # The cleaning page marks both columns; no fix is offered for them.
    page.evaluate("location.hash = '#/trial/data?table=patients&view=clean'")
    for column, word in (("days", "target"), ("progressed", "event")):
        expect(page.locator("tr", has_text=column).get_by_text(word, exact=True)).to_be_visible()

    page.get_by_role("navigation").get_by_role("link", name="Model").click()
    expect(page.get_by_text("Cox regression").first).to_be_visible()
    page.get_by_label("Give chances for this time (days)").fill("300")
    page.locator('label.field:has(> span:text-is("Compare")) select').select_option("study")
    expect(page.get_by_label("Choose by")).to_have_value("concordance_within")
    page.get_by_role("button", name="Train", exact=True).click()
    expect(page.get_by_role("heading", name="Run 0001")).to_be_visible()
    expect(
        page.locator("#main").get_by_text("Of two rows, the model names the one where it happens first")
    ).to_be_visible()
    for title in (
        "Does it tell high from low risk?",
        "Can the chances by 300 be trusted?",
        "What makes it happen sooner",
    ):
        expect(page.get_by_role("figure", name=title)).to_be_visible()
    page.get_by_role("button", name="Show the largest errors").click()
    page.get_by_role("button", name=re.compile(r"^\d+$")).first.click()
    expect(page.get_by_role("figure", name="When it may happen for")).to_be_visible()
    expect(page.get_by_text("times the usual risk").first).to_be_visible()

    page.get_by_role("link", name="Predict new rows").click()
    page.get_by_label("Write").select_option("both")
    page.get_by_role("button", name="Predict", exact=True).click()
    expect(page.get_by_role("columnheader", name="progressed_by_300")).to_be_visible()
    assert not problems, problems


def test_a_rare_outcome_from_the_target_to_the_limit(page, workbench, tmp_path):
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    p = lc.create(tmp_path / "projects" / "calls", task="classification")
    rare(3000, 1, start=-5.2).write_csv(tmp_path / "calls.csv")
    p.add(tmp_path / "calls.csv")
    p.roles("calls", y="target")
    page.goto(workbench)
    page.get_by_role("link", name="calls").first.click()
    page.get_by_role("button", name="Change target or columns…").first.click()
    box = page.get_by_role("dialog")
    expect(box.get_by_text("so accuracy says little")).to_be_visible()
    expect(box.get_by_text("how many rows you can handle")).to_be_visible()
    box.get_by_role("button", name="Close", exact=True).click()

    p.split("calls", folds=3)
    p.train("logistic")
    page.evaluate("location.hash = '#/calls/model?run=0001'")
    form = page.locator("#main form").first
    expect(form.get_by_text("so accuracy says little")).to_be_visible()
    form.get_by_role("button", name="Choose by PR AUC").click()
    expect(form.get_by_label("Choose by")).to_have_value("pr_auc")

    run = page.locator("[data-run]")
    handle = run.get_by_label("Rows you can handle, out of every 1,000")
    expect(run.get_by_text("You would handle 24 of 2,400 rows")).to_be_visible()  # 1% to begin with
    expect(run.get_by_text("Show the ROC curve")).to_be_visible()  # folded, it looks kind here
    handle.focus()
    handle.press("ArrowUp")
    expect(handle).not_to_have_value("10")
    handle.fill("50")
    expect(run.get_by_text("You would handle 120 of 2,400 rows")).to_be_visible()
    expect(run.get_by_label("Or say yes from this chance, in %")).not_to_have_value("")
    run.get_by_role("button", name="Use this limit…").click()
    form = page.locator("#main form").first
    expect(form.get_by_label("Say yes")).to_have_value("handle")
    expect(form.get_by_label("Rows you can handle")).to_have_value("50")
    form.get_by_role("button", name="Train", exact=True).click()
    expect(page.get_by_role("heading", name="Run 0002")).to_be_visible()
    expect(run.get_by_text("You would handle 120 of 2,400 rows").first).to_be_visible()
    made = p.runs()[-1]
    assert made["spec"]["handle"] == 0.05
    assert not problems, problems


def test_made_up_rows_from_the_form_to_the_comparison(page, workbench, tmp_path):
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    p = lc.create(tmp_path / "projects" / "calls", task="classification")
    population(6000, 1).write_csv(tmp_path / "calls.csv")
    p.add(tmp_path / "calls.csv")
    p.roles("calls", y="target")
    p.split("calls", folds=3)
    page.goto(workbench)
    page.evaluate("location.hash = '#/calls/model'")
    form = page.locator("#main form").first
    take(page, "Model", "Logistic regression")
    how, about = (
        form.get_by_label("How much outcomes count"),
        form.get_by_text("Adds invented rows between real ones"),
    )
    expect(about).to_be_hidden()
    how.select_option("smote")
    expect(about).to_be_visible()
    take(page, "Model", "Neural network")  # it stays with a model that knows no weights
    expect(how).to_have_value("smote")
    expect(form.get_by_text("Also train it with weights instead")).to_be_hidden()
    take(page, "Model", "Logistic regression")
    expect(how).to_have_value("smote")
    form.get_by_label("Rows of a rare outcome").select_option("0.5")
    form.get_by_role("button", name="Train", exact=True).click()
    run = page.locator("[data-run]")
    expect(run.get_by_text("Validation and test: real rows only").first).to_be_visible()
    expect(
        run.get_by_text("What was changed: how much outcomes count as they come, made-up rows")
    ).to_be_visible()
    expect(how).to_have_value("smote")
    expect(form.get_by_label("Rows of a rare outcome")).to_have_value("0.5")
    assert not problems, problems


def test_a_direction_per_column_from_the_form(page, workbench, tmp_path):
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    p = lc.create(tmp_path / "projects" / "sales", task="regression")
    sales(500).drop("sold", "w").write_csv(tmp_path / "t.csv")
    p.add(tmp_path / "t.csv")
    p.roles("t", amount="target")
    p.split("t", folds=2)
    page.goto(workbench)
    page.evaluate("location.hash = '#/sales/model'")
    form = page.locator("#main form").first
    ways = form.get_by_text("One direction per column", exact=True)
    expect(form.get_by_role("button", name="Train", exact=True)).to_be_visible()
    expect(ways).to_be_hidden()  # a straight line cannot keep to it
    take(page, "Model", "LightGBM - Gradient-boosted trees")
    ways.click()
    form.locator("details", has_text="a higher price never sells more").get_by_label(
        "Column of numbers"
    ).select_option("price")
    form.locator("label", has_text=re.compile("^priceOnly upOnly down$")).locator("select").select_option(
        "down"
    )
    form.get_by_role("button", name="Train", exact=True).click()
    expect(page.get_by_role("heading", name="Run 0001")).to_be_visible()
    assert p.runs()[-1]["spec"]["directions"] == {"price": "down"}
    form = page.locator("#main form").first
    form.get_by_role("button", name="Remove the direction of price").click()
    form.get_by_role("button", name="Train", exact=True).click()
    expect(page.get_by_role("heading", name="Run 0002")).to_be_visible()
    expect(page.get_by_text(re.compile("no directions|price only down")).first).to_be_visible()
    assert not problems, problems


def test_several_models_are_averaged_from_the_form(page, workbench, tmp_path):
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    p = lc.create(tmp_path / "projects" / "sales", task="classification")
    sales(500).drop("amount", "w").write_csv(tmp_path / "t.csv")
    p.add(tmp_path / "t.csv")
    p.roles("t", sold="target")
    p.split("t", folds=2)
    page.goto(workbench)
    page.evaluate("location.hash = '#/sales/model'")
    form = page.locator("#main form").first
    several = form.get_by_text("Average several models", exact=True)
    expect(form.get_by_role("button", name="Train", exact=True)).to_be_visible()
    expect(several).to_be_hidden()  # a straight line does not depend on luck
    take(page, "Model", "LightGBM - Gradient-boosted trees")
    several.click()
    form.get_by_label("Models to average").fill("3")
    form.get_by_label("Models to average").press("Tab")
    expect(form.get_by_label("Share of rows per tree")).to_have_value(
        "0.8"
    )  # else all three would be the same
    form.get_by_role("button", name="Train", exact=True).click()
    run = page.locator("[data-run]")
    expect(page.get_by_role("heading", name="Run 0001")).to_be_visible()
    assert p.runs()[-1]["averaged"]["seeds"] == [42, 43, 44]
    if folder := os.environ.get("LOWCODEML_SHOTS"):
        page.screenshot(path=f"{folder}/average-of-seeds.png", full_page=True)
    run.get_by_text("Settings, time and memory", exact=True).click()
    expect(run.get_by_text("3 models, seeds 42 to 44")).to_be_visible()
    form = page.locator("#main form").first
    expect(form.get_by_label("Models to average")).to_have_value("3")
    form.get_by_label("Models to average").fill("1")
    form.get_by_role("button", name="Train", exact=True).click()
    expect(page.get_by_role("heading", name="Run 0002")).to_be_visible()
    assert "seeds" not in p.runs()[-1]["spec"]
    expect(page.get_by_text(re.compile("a single model|average of 3 models")).first).to_be_visible()
    assert not problems, problems


def test_extreme_values_are_limited_from_the_note(page, workbench, tmp_path):
    p = lc.create(tmp_path / "projects" / "far", task="regression")
    rng = np.random.default_rng(0)
    amount = np.append(rng.normal(10, 2, 299), 5000.0)
    pl.DataFrame({"amount": amount, "calm": rng.normal(size=300), "y": rng.normal(size=300)}).write_csv(
        tmp_path / "t.csv"
    )
    p.add(tmp_path / "t.csv")
    p.roles("t", y="target")
    p.split("t", folds=2, test_size=0)
    p.train("ridge")
    page.goto(workbench)
    page.evaluate("location.hash = '#/far/model?run=0001'")
    expect(page.get_by_text("One value decides the scale of amount.")).to_be_visible()
    page.get_by_role("button", name="Limit far outliers…").click()
    form = page.locator("#main form").first
    form.get_by_text("Preparation", exact=True).click()
    expect(form.get_by_label("Extreme numbers").first).to_have_value("far")


def test_weights_of_the_rows_from_the_dialog_to_the_run(page, workbench, tmp_path):
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    p = lc.create(tmp_path / "projects" / "survey", task="classification")
    drawn(9000).rename({"w": "case_weight"}).write_csv(tmp_path / "people.csv")
    p.add(tmp_path / "people.csv")
    p.roles("people", y="target")
    page.goto(workbench)
    page.get_by_role("link", name="survey").first.click()
    page.get_by_role("button", name="Change target or columns…").first.click()
    box = page.get_by_role("dialog")
    box.get_by_role("button", name="Next").click()
    asked = box.get_by_label("Does each row stand for a different number of people or cases?")
    expect(asked).to_have_value("")
    expect(box.get_by_text("case_weight may be one.")).to_be_visible()
    expect(box.get_by_text("Learn from 5 of 5 columns").last).to_be_visible()
    asked.select_option("case_weight")
    expect(box.get_by_text("Learn from 4 of 5 columns").last).to_be_visible()
    box.get_by_role("button", name="Next").click()
    expect(box.get_by_role("button", name="Next")).to_be_hidden()
    assert p.store.table_entry("people")["roles"]["case_weight"] == "weight"

    p.split("people", folds=3)
    page.evaluate("location.hash = '#/survey/model'")
    page.reload()
    form = page.locator("#main form").first
    take(page, "Model", "Logistic regression")
    form.get_by_role("button", name="Train", exact=True).click()
    run = page.locator("[data-run]")
    expect(run.get_by_text("if every row counts the same")).to_be_visible()
    expect(run.get_by_text("By weight, that is").first).to_be_visible()

    form.get_by_text("More", exact=True).click()
    form.get_by_label("Learn with the weights").uncheck()
    form.get_by_role("button", name="Train", exact=True).click()
    expect(page.get_by_role("heading", name="Run 0002")).to_be_visible()
    expect(page.get_by_text("learned without the weights").first).to_be_visible()
    made = [json.loads((p.store.path / "runs" / r / "run.json").read_text()) for r in ("0001", "0002")]
    assert [r["weights"]["learned"] for r in made] == [True, False]
    assert not problems, problems


def test_each_id_counts_once_from_the_dialog(page, workbench, tmp_path):
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    rng = np.random.default_rng(0)
    who = np.append(np.arange(60), np.zeros(400, int))
    a = rng.normal(size=460)
    frame = pl.DataFrame(
        {"patient": [f"p{i}" for i in who], "a": a, "b": rng.normal(size=460), "y": a * 2 + who}
    )
    frame.write_csv(tmp_path / "visits.csv")
    p = lc.create(tmp_path / "projects" / "clinic", task="regression")
    p.add(tmp_path / "visits.csv")
    p.roles("visits", y="target", patient="group")
    page.goto(workbench)
    page.get_by_role("link", name="clinic").first.click()
    page.get_by_role("button", name="Change target or columns…").first.click()
    box = page.get_by_role("dialog")
    box.get_by_role("button", name="Next").click()
    expect(box.get_by_text("A few values of patient have most of the rows")).to_be_visible()
    if folder := os.environ.get("LOWCODEML_SHOTS"):
        page.screenshot(path=f"{folder}/each-id-once.png")
    box.get_by_role("button", name="Count each once").click()
    asked = box.get_by_label("Does each row stand for a different number of people or cases?")
    expect(asked.locator("option:checked")).to_have_text("Each patient counts once")
    expect(box.get_by_text("A few values of patient")).to_be_hidden()
    box.get_by_role("button", name="Next").click()
    expect(box.get_by_role("button", name="Next")).to_be_hidden()
    assert p.store.table_entry("visits")["once"] is True

    p.split("visits", folds=3)
    page.evaluate("location.hash = '#/clinic/model'")
    page.reload()
    form = page.locator("#main form").first
    form.get_by_text("More", exact=True).click()
    expect(form.get_by_text("Each patient counts once, however many rows it has")).to_be_visible()
    form.get_by_role("button", name="Train", exact=True).click()
    expect(page.get_by_text("with each patient counted once").first).to_be_visible()
    assert not problems, problems


def test_a_report_with_a_title_and_a_total_is_put_right_in_a_few_clicks(page, workbench, tmp_path):
    """The names stand in row 4 and the last row is a total: one press for each, and the sum is right."""
    problems = []
    page.on("pageerror", lambda e: problems.append(str(e)))
    p = lc.create(tmp_path / "projects" / "shop", task="analysis")
    lines = [f"Region {i % 5},{i}.5" for i in range(50)]
    total = f"Total,{sum(range(50)) + 25}"
    (tmp_path / "sales.csv").write_text(
        "\n".join(["Sales of May,", ",", "Made by hand,", "Region,Amount", *lines, total])
    )
    page.goto(workbench)
    page.get_by_role("link", name="shop").first.click()
    page.get_by_role("button", name="Add data…").first.click()
    dialog = page.get_by_role("dialog")
    page.set_input_files("input[type=file]", tmp_path / "sales.csv")
    expect(dialog).to_contain_text("Are the names in row 4?")
    expect(dialog.get_by_label("Row with the column names in sales.csv")).to_contain_text(
        "Row 3: Made by hand"
    )
    expect(dialog.get_by_role("region", name="First rows of sales.csv")).to_contain_text("Region")
    dialog.get_by_role("button", name="Yes, use row 4").click()
    dialog.get_by_role("button", name="Add table").click()
    expect(dialog).to_have_count(0)
    assert p.frame("sales").columns[1:] == ["Region", "Amount"]

    page.goto(f"{workbench.split('#')[0]}#/shop/data?table=sales&view=clean&show=found")
    page.get_by_role("button", name="Remove this row…").click()
    expect(page.locator(".lead")).to_have_text("1 row of 51 goes, 50 stay.")
    page.get_by_role("button", name="Save this fix").click()
    expect(page.get_by_text("Nothing stands out.")).to_be_visible()
    assert p.frame("sales")["Amount"].sum() == sum(range(50)) + 25


def test_runs_get_a_name_a_note_tags_and_a_star(page, workbench, tmp_path):
    from test_swap import project as orders_project

    problems = []
    page.on("pageerror", lambda e: problems.append(str(e)))
    p = orders_project(tmp_path / "projects", "numbers", "random")
    for alpha in range(1, 9):
        p.train("ridge", params={"alpha": alpha})
    runs = page.get_by_role("region", name="Runs", exact=True).locator("tbody tr:visible")
    page.goto(workbench)
    page.get_by_role("link", name="shop", exact=True).first.click()
    page.evaluate("location.hash = '#/shop/model?run=0003'")
    page.get_by_role("button", name="Note…").click()
    box = page.get_by_role("dialog")
    box.get_by_label("Name").fill("Firm start")
    box.get_by_label("Note", exact=True).fill("Ask Ann first.")
    box.get_by_label("Tags").fill("idea, late")
    # Another window saves one in between: the words stay in the box, and a second press takes its place.
    p.note(3, "From elsewhere.")
    box.get_by_role("button", name="Save").click()
    expect(box.get_by_role("alert")).to_contain_text("From elsewhere.")
    box.get_by_role("button", name="Save").click()
    expect(page.get_by_role("heading", name="Run 0003, Firm start")).to_be_visible()
    expect(page.locator(".written")).to_contain_text("Ask Ann first.")
    assert p.note(3)["tags"] == ["idea", "late"]

    star = page.get_by_role("button", name="Favourite: run 0005")
    star.press("Enter")
    expect(star).to_have_attribute("aria-pressed", "true")
    expect(runs).to_have_count(9)  # eight runs and the simple guess
    find = page.get_by_role("searchbox", name="Find a run")
    find.fill("ann idea")
    expect(runs).to_have_count(1)
    find.fill("")
    page.get_by_label("Only favourites").check()
    expect(runs).to_have_count(1)
    expect(page.get_by_text("1 of 8 runs")).to_be_visible()

    p.note(4, hidden=True)
    page.reload()
    expect(page.get_by_text("1 hidden run.")).to_be_visible()
    expect(runs).to_have_count(8)
    page.get_by_role("button", name="Show", exact=True).click()
    expect(runs).to_have_count(9)
    assert not problems, problems


def test_a_row_is_tried_by_hand(page, workbench, tmp_path):
    from test_swap import project as orders_project

    problems = []
    page.on("pageerror", lambda e: problems.append(str(e)))
    p = orders_project(tmp_path / "projects", "two", "random")
    run = p.train("logistic")
    page.goto(workbench)
    page.get_by_role("link", name="shop", exact=True).first.click()
    log = p.store.path / "audit.jsonl"
    before = log.read_bytes()

    page.evaluate("location.hash = '#/shop/model?run=0001'")
    page.get_by_role("radio", name="Or type a row").check()
    answer = page.locator("[data-does=tried]")
    expect(answer.locator(".lead")).to_contain_text("Chance of")
    page.get_by_role("spinbutton", name="income").fill("99999")
    expect(answer.locator(".lead")).to_contain_text("was ")
    expect(answer.get_by_text("far outside the training rows")).to_be_visible()
    expect(answer.get_by_text("not what would happen if you changed it")).to_be_visible()
    known, locked = (p.store.path.glob(f"splits/*/{n}.*") for n in ("dev", "test"))
    key = run["spec"]["id"]
    mine, closed = (str(store_files.read(next(f))[key][0]) for f in (known, locked))
    page.get_by_label("Start from").select_option("own")
    page.get_by_role("textbox", name=key).last.fill(closed)
    page.get_by_role("button", name="Start from this row").click()
    expect(page.get_by_text("Locked test rows and rows without a target cannot be the start")).to_be_visible()
    page.get_by_role("textbox", name=key).last.fill(mine)
    page.get_by_role("button", name="Start from this row").click()
    expect(page.get_by_text(f"These are the values of {key} {mine}.")).to_be_visible()
    assert log.read_bytes() == before and not (p.store.path / "findings.json").exists()

    # The same on Deploy, in place of a table.
    page.evaluate("location.hash = '#/shop/deploy?model=run:0001'")
    page.get_by_label("Rows", exact=True).select_option(label="Type a row by hand")
    page.get_by_label("city", exact=True).select_option("")
    expect(answer.locator(".lead")).to_contain_text("Chance of")
    answer.get_by_role("button", name="Add to report").click()
    expect(page.locator(".toast")).to_contain_text("report")
    assert len(p.report()["results"]) == 1
    assert not problems, problems


def test_a_page_that_was_left_at_once_does_not_dim_the_next(page, workbench, tmp_path):
    from test_swap import project as orders_project

    orders_project(tmp_path / "projects", "numbers", "random")
    page.goto(workbench)
    page.get_by_role("link", name="shop", exact=True).first.click()
    page.evaluate("location.hash = '#/shop/explore'")
    page.wait_for_timeout(900)
    expect(page.locator("#main")).not_to_have_attribute("aria-busy", "true")


def test_from_a_filled_table_to_a_model(page, workbench, tmp_path):
    """A project that explored, with blanks filled from all rows, can go on to predict."""
    (tmp_path / "projects").mkdir(exist_ok=True)
    p = filled_study(tmp_path)
    p.save_copy("people", "cleaned")
    shutil.move(tmp_path / "study", tmp_path / "projects" / "study")
    page.goto(workbench)
    page.get_by_role("link", name="study", exact=True).first.click()
    page.get_by_role("navigation").get_by_role("link", name="Model").click()
    page.get_by_role("button", name="An outcome or a category").click()
    expect(page.get_by_role("heading", name="Which table holds the answer?")).to_be_visible()
    expect(page.locator("#main .acts a").first).to_be_focused()
    expect(page.get_by_text("cleaned: blanks were filled from all rows")).to_be_visible()

    # The copy cannot undo the fill, so its dialog leads to the table before it.
    page.locator("#main").get_by_role("link", name="cleaned").click()
    box = page.get_by_role("dialog")
    expect(box.get_by_text("Blanks in age and arm were filled from all rows")).to_be_visible()
    box.get_by_role("button", name="Use people instead").click()
    box = page.get_by_role("dialog", name="Choose what to predict from people")
    expect(box.get_by_text("were filled from all rows")).to_have_count(0)
    box.get_by_role("radio", name="ill").check()
    box.get_by_role("button", name="Next").click()
    box.get_by_role("button", name="Next").click()
    expect(box.get_by_text("“Set aside” undoes this fill in people")).to_be_visible()
    box.get_by_role("button", name="Set aside").click()
    expect(page.get_by_text("test rows, locked").first).to_be_visible()
    page.get_by_role("navigation").get_by_role("link", name="Model").click()
    page.get_by_role("button", name="Train", exact=True).click()
    expect(page.get_by_role("heading", name="Run 0001")).to_be_visible()


def test_a_refused_purpose_is_explained_beside_the_buttons(page, workbench, tmp_path):
    p = lc.create(tmp_path / "projects" / "trial")
    patients().write_csv(tmp_path / "patients.csv")
    p.add(tmp_path / "patients.csv")
    p.roles("patients", days="target", progressed="event")
    p.steps("patients", [{"op": "derive", "name": "copy", "formula": "progressed"}])
    page.goto(workbench)
    page.get_by_role("link", name="trial", exact=True).first.click()
    page.get_by_role("navigation").get_by_role("link", name="Model").click()
    page.get_by_role("button", name="How long until something happens").click()
    expect(
        page.locator("#main").get_by_role("alert").get_by_text("uses the target 'progressed'")
    ).to_be_visible()


def test_compare_several_groups_by_rank(page, workbench, tmp_path):
    rng = np.random.default_rng(3)
    arm = np.repeat(["low", "high", "placebo"], 9)
    score = (rng.lognormal(3, 0.5, 27) + 25 * (arm == "high")).round(1)
    pl.DataFrame({"arm": arm, "score": score}).write_parquet(tmp_path / "t.parquet")
    lc.create(tmp_path / "projects" / "ranks").add(tmp_path / "t.parquet")
    page.goto(workbench)
    page.goto(f"{page.url.split('#')[0]}#/ranks/explore?table=t&q=groups&a=score&b=arm")
    panel, button = page.locator(".panel").first, page.get_by_role("button", name="Test", exact=True)
    panel.get_by_text("Options", exact=True).click()

    def choice(name):
        named = page.locator("span", has_text=re.compile(f"^{name}$"))
        return panel.locator("label").filter(has=named).locator("select")

    shuffle = panel.get_by_label("p-value from")
    expect(shuffle.locator("option")).to_have_text(["The t distribution", "Shuffled groups"])
    choice("Compare").select_option("rank")
    expect(shuffle).to_be_visible()
    expect(panel.get_by_label("Smallest difference that matters")).to_be_hidden()
    button.click()
    expect(page.locator(".lead").first).to_contain_text(
        "The clearest difference: a value from 'high' is larger"
    )
    expect(page.get_by_role("heading", name="score by arm")).to_be_visible()
    expect(page.get_by_role("heading", name="Which groups differ")).to_be_visible()
    expect(page.locator(".notice")).to_contain_text("Shuffled groups give a fairer p-value")
    shuffle.select_option("yes")
    button.click()
    expect(page.locator(".notice", has_text="Shuffled groups give a fairer")).to_have_count(0)
    choice("Measured on").select_option("arm")
    expect(shuffle).to_be_hidden()


def test_the_first_table_of_a_study(page, workbench, tmp_path):
    rows = [
        {"patient": f"p{i}", "week": w, "arm": "ab"[i % 2], "score": float(i % 9 + w * (i % 2))}
        for i in range(40)
        for w in (0, 4)
    ]
    pl.DataFrame(rows).write_parquet(tmp_path / "t.parquet")
    p = lc.create(tmp_path / "projects" / "study")
    p.add(tmp_path / "t.parquet")
    p.roles("t", patient="group")
    page.goto(workbench)
    page.goto(f"{page.url.split('#')[0]}#/study/explore?table=t&q=glance&b=arm")
    press = page.get_by_role("button", name="Describe", exact=True)
    press.click()
    lead = page.locator(".lead").first
    expect(lead).to_contain_text("40 different values of patient: 20 in 'a', 20 in 'b'")
    expect(page.locator(".notice")).to_contain_text("Choose which row should count")
    expect(page.get_by_role("rowheader", name="score, median (quartiles)")).to_be_visible()

    page.get_by_label("Rows with the same patient").select_option("visit")
    page.get_by_label("Column of the visits").select_option("week")
    page.get_by_label("Visit", exact=True).fill("4")
    page.locator(".panel").first.get_by_text("Options", exact=True).click()
    page.get_by_label("P-values").check()
    press.click()
    expect(lead).to_contain_text("They differ most in score")
    expect(page.get_by_role("columnheader", name="p-value")).to_be_visible()
    expect(page.get_by_text("test run in this project")).to_be_visible()
    with page.expect_download() as got:
        page.get_by_role("button", name="Download").first.click()
    assert "arm = a (20)" in got.value.path().read_text(encoding="utf-8")
    page.get_by_role("button", name="Add to report").first.click()
    page.goto(f"{page.url.split('#')[0]}#/study/report")
    page.get_by_text("Table 1", exact=True).click()
    expect(page.get_by_role("cell", name="score, median (quartiles)")).to_be_visible()


def test_two_arms_over_several_visits(page, workbench, tmp_path):
    trial(effect=1.5).write_parquet(tmp_path / "t.parquet")
    lc.create(tmp_path / "projects" / "visits").add(tmp_path / "t.parquet")
    page.goto(workbench)
    page.goto(f"{page.url.split('#')[0]}#/visits/explore?table=t&q=visits")
    # The columns are found by their names, so the button alone gives an answer.
    page.locator('label.field:has(> span:text-is("Number")) select').select_option("score")
    page.get_by_role("button", name="Compare", exact=True).click()
    lead = page.locator(".lead").first
    expect(lead).to_contain_text("At week = 12, score averages")
    expect(page.locator(".notice")).to_contain_text("visits are missing")
    expect(page.get_by_role("figure", name="Difference in score at each visit")).to_be_visible()
    expect(page.get_by_role("figure", name="score over the visits")).to_be_visible()
    page.locator(".panel").first.get_by_text("Options", exact=True).click()
    page.get_by_label("The visit that counts").select_option("8")
    page.get_by_role("button", name="Compare", exact=True).click()
    expect(lead).to_contain_text("At week = 8, score averages")
    expect(page.get_by_text("2 tests run in this project")).to_be_visible()


def test_two_quick_clicks_do_not_leave_the_page_pale(page, workbench, tmp_path):
    pl.DataFrame({"a": range(50)}).write_parquet(tmp_path / "t.parquet")
    lc.create(tmp_path / "projects" / "quick").add(tmp_path / "t.parquet")
    page.goto(workbench)
    page.goto(f"{page.url.split('#')[0]}#/quick/data")
    expect(page.get_by_role("heading", level=1)).to_be_visible()
    page.evaluate("location.hash = '#/quick/explore'; setTimeout(() => location.hash = '#/quick/report', 5)")
    expect(page.get_by_role("heading", level=1, name="Report")).to_be_visible()
    page.wait_for_timeout(500)  # a page says that it is slow after 300 ms
    expect(page.locator("#main")).not_to_have_attribute("aria-busy", "true")


def test_averages_many_steps_hexagons_and_swap_on_explore(page, workbench, tmp_path):
    rng = np.random.default_rng(1)
    n = 1200
    table = pl.DataFrame(
        {
            "arm": rng.choice(["placebo", "low", "high"], n),
            "site": rng.choice(["Oslo", "Rome"], n),
            "weight": rng.normal(70, 9, n).round(1),
            "pressure": rng.normal(120, 12, n).round(1),
            "day": pl.Series(np.datetime64("2024-01-01") + rng.integers(0, 120, n)).cast(pl.Date),
        }
    )
    table.write_parquet(tmp_path / "t.parquet")
    lc.create(tmp_path / "projects" / "more").add(tmp_path / "t.parquet")
    problems = []
    page.on("pageerror", lambda e: problems.append(str(e)))
    page.goto(workbench)
    page.goto(f"{page.url.split('#')[0]}#/more/explore?table=t&q=chart")
    says, panel = page.locator(".says").first, page.locator(".panel").first

    def choice(name):
        named = page.locator("span", has_text=re.compile(f"^{name}$"))
        return panel.locator("label").filter(has=named).locator("select")

    choice("Across").select_option("arm")
    choice("Up").select_option("pressure")
    expect(says).to_contain_text("Rings are values beyond that")
    take_kind(page, "steps")
    expect(says).to_contain_text("Rings are values beyond the last box")
    take_kind(page, "averages")
    expect(says.get_by_role("heading", name="Average pressure by arm")).to_be_visible()
    expect(says).to_contain_text("how sure each average is")
    choice("Lines show").select_option("spread")
    expect(says).to_contain_text("one standard deviation to each side")
    choice("Across").select_option("day")
    expect(says.get_by_role("heading", name="Average pressure over time")).to_be_visible()
    choice("Across").select_option("weight")
    expect(says.locator(".lead")).to_contain_text("rank correlation")
    take_kind(page, "hexagons")
    expect(says.locator(".lead")).to_contain_text("hexagons that hold any")
    choice("Up").select_option("")
    choice("Across").select_option("arm")
    choice("Colour").select_option("site")
    expect(says.get_by_role("heading", name="Number of rows by arm and site")).to_be_visible()
    panel.get_by_role("button", name="Swap the two").click()
    expect(says.get_by_role("heading", name="Number of rows by site and arm")).to_be_visible()
    assert (choice("Across").input_value(), choice("Colour").input_value()) == ("site", "arm")
    assert not problems


def test_the_same_chart_for_each_group(page, workbench, tmp_path):
    rng = np.random.default_rng(4)
    pl.DataFrame(
        {
            "arm": rng.choice(["placebo", "low", "high"], 900),
            "sex": rng.choice(["f", "m"], 900),
            "weight": rng.normal(70, 9, 900).round(1),
        }
    ).write_parquet(tmp_path / "t.parquet")
    lc.create(tmp_path / "projects" / "each").add(tmp_path / "t.parquet")
    problems = []
    page.on("pageerror", lambda e: problems.append(str(e)))
    page.goto(workbench)
    page.goto(f"{page.url.split('#')[0]}#/each/explore?table=t&q=chart&across=weight&colour=sex")
    title = page.get_by_role("heading", name="How weight is spread by sex")
    expect(title).to_be_visible()
    expect(page.get_by_label("Axes")).to_be_hidden()
    page.get_by_label("A chart for each").select_option("arm")
    expect(page.get_by_role("heading", name="How weight is spread by sex, for each arm")).to_be_visible()
    assert page.evaluate("document.querySelector('.stage-plot svg').plot.made.frames.length") == 3
    page.get_by_text("Each panel in words").click()
    expect(page.get_by_text("arm = placebo:")).to_be_visible()
    page.get_by_role("button", name="Table", exact=True).click()
    expect(page.get_by_role("columnheader", name="arm")).to_be_visible()
    page.get_by_label("Axes").select_option("own")
    expect(page.get_by_text("Each panel has axes of its own")).to_be_visible()

    # It stays when it is saved, and a kind without panels takes the choice away.
    page.get_by_role("button", name="Save this chart").click()
    page.get_by_role("dialog").get_by_label("Name").fill("Weights")
    page.get_by_role("button", name="Save", exact=True).click()

    page.get_by_text("Saved charts (1)").click()
    page.get_by_role("link", name="Weights").click()
    expect(page.get_by_label("A chart for each")).to_have_value("arm")
    expect(page.get_by_label("Axes")).to_have_value("own")
    assert not problems


def test_a_chart_is_made_found_saved_and_opened_again(page, workbench, tmp_path):
    rng = np.random.default_rng(4)
    n = 900
    at = np.datetime64("2024-01-04T00:00:00") + rng.integers(0, 200 * 24, n).astype("timedelta64[h]")
    table = pl.DataFrame(
        {
            "at": pl.Series(at.astype("datetime64[ms]")),
            "arm": rng.choice(["placebo", "low", "high"], n),
            "weight": rng.normal(70, 9, n).round(1),
            "pressure": rng.normal(120, 12, n).round(1),
        }
    )
    table.write_parquet(tmp_path / "t.parquet")
    project = lc.create(tmp_path / "projects" / "maker")
    project.add(tmp_path / "t.parquet")
    problems = []
    page.on("pageerror", lambda e: problems.append(str(e)))
    page.goto(workbench)
    page.goto(f"{page.url.split('#')[0]}#/maker/explore?table=t&q=chart")
    says, panel = page.locator(".says").first, page.locator(".panel").first
    lead = says.locator(".lead").first  # the chart; a sentence on how the two go together may follow

    def choice(name):
        named = page.locator("span", has_text=re.compile(f"^{name}$"))
        return panel.locator("label").filter(has=named).locator("select")

    # It opens on the rows over time. A new chart is read out, and the focus stays on the list.
    expect(lead).to_contain_text("The number of rows is highest for")
    choice("By").focus()
    choice("By").select_option("weekday")
    expect(says.get_by_role("heading", name="Number of rows by weekday of at")).to_be_visible()
    expect(says.locator("svg.plot").first).to_contain_text(re.compile("Monday.*Tuesday.*Sunday"))
    expect(choice("By")).to_be_focused()
    expect(page.locator("#spoken")).to_contain_text("Number of rows by weekday of at")

    # Names of other programs. The first columns that fit are filled in, and a missing kind names what to use.
    kind = panel.get_by_role("button", name=re.compile("^Kind of chart: "))
    kind.click()
    name = panel.get_by_role("searchbox", name="Find a kind of chart")
    name.fill("candlestick")
    expect(panel).to_contain_text(re.compile("Not drawn yet. Until then: Line chart"))
    name.fill("hexbin")
    panel.locator(".kind-tile", has_text="Hexbin plot").click()
    expect(lead).to_contain_text("hexagons that hold any")
    expect(kind).to_have_attribute("data-kind", "hexagons")

    panel.get_by_role("button", name="Save this chart").click()
    page.get_by_role("dialog").get_by_label("Name").fill("Where they lie")
    page.get_by_role("dialog").get_by_role("button", name="Save").click()
    expect(panel.get_by_text("Saved charts (1)")).to_be_visible()
    take_kind(page, "scatter")
    expect(lead).to_contain_text("rank correlation")
    panel.get_by_text("Saved charts (1)").click()
    panel.get_by_role("link", name="Where they lie").click()
    expect(lead).to_contain_text("hexagons that hold any")
    [kept] = project.saved_charts()
    assert kept["settings"]["kind"] == "hexagons" and "result" not in kept

    # Saved under the same name it takes the place of the first one, and a deleted one can be put back.
    take_kind(page, "density")
    expect(lead).to_contain_text(re.compile("of the [0-9,]+ fields"))
    panel.get_by_role("button", name="Save this chart").click()
    page.get_by_role("dialog").get_by_role("button", name="Save").click()
    expect(page.get_by_role("dialog")).to_be_hidden()
    assert [c["settings"]["kind"] for c in project.saved_charts()] == ["density"]
    panel.get_by_text("Saved charts (1)").click()
    panel.get_by_role("button", name="Delete Where they lie").click()
    panel.get_by_role("button", name="Put it back").click()
    expect(panel.get_by_role("link", name="Where they lie")).to_be_visible()
    assert not problems


def test_the_data_page_says_how_often_the_rare_outcome_is_in_each_part(page, workbench, tmp_path):
    p = lc.create(tmp_path / "projects" / "shop", task="classification")
    rows = [f"c{i // 5},{i % 7},{'yes' if i // 5 % 5 == 0 and i % 2 else 'no'}" for i in range(400)]
    (tmp_path / "t.csv").write_text("\n".join(["customer,calls,left", *rows]))
    p.add(tmp_path / "t.csv")
    p.roles("t", left="target", customer="group")
    split = p.split("t")
    page.goto(workbench)
    page.get_by_role("link", name="shop").first.click()
    page.get_by_role("button", name=re.compile("Target and test rows")).click()
    step = page.locator("#step-3")
    expect(step).to_contain_text(re.compile(r'"yes" is [\d.]+% of the test rows and .*fold'))
    step.get_by_text("Rows of each outcome").click()
    table = step.get_by_role("region", name="Rows of each outcome")
    expect(table.get_by_role("row")).to_have_count(7)
    expect(table).to_contain_text(str(split["outcome_rows"]["test"][0]))


def test_the_shapes_of_groups_are_drawn_and_read(page, workbench, tmp_path):
    rng = np.random.default_rng(5)
    n = 600
    size = rng.normal(60, 12, n)
    table = {
        "size": size,
        "price": 40 + 2 * size + rng.normal(0, 9, n),
        "city": rng.choice(["Oslo", "Rome"], n),
    }
    pl.DataFrame(table).write_parquet(tmp_path / "t.parquet")
    lc.create(tmp_path / "projects" / "shapes").add(tmp_path / "t.parquet")
    problems = []
    page.on("pageerror", lambda e: problems.append(str(e)))
    page.goto(workbench)
    page.goto(f"{page.url.split('#')[0]}#/shapes/explore?table=t&q=chart")
    panel, stage = page.locator(".panel").first, page.locator(".says .stage-plot").first
    lead, tip = page.locator(".says .lead"), page.locator(".says .tip").first

    def choose(name, value):
        panel.locator(f'label.field:has(> span:text-is("{name}")) select').select_option(value)

    def redrawn(old):
        # A new chart is a new drawing. The old one also changes when it takes the width of the page.
        changed = "(old) => ![old, null].includes(document.querySelector('.says .stage-plot svg'))"
        page.wait_for_function(changed, arg=old)

    choose("Across", "size")
    take_kind(page, "curve")
    expect(stage).to_contain_text("Density")
    expect(lead).to_contain_text("Half of the values lie between")
    before = stage.locator("svg").element_handle()
    panel.get_by_text("Options", exact=True).click()
    choose("Smoothing", "0.5")
    redrawn(before)
    stage.focus()
    page.keyboard.press("ArrowRight")
    expect(tip).to_contain_text("of its rows up to here")
    # Another width draws the chart again, and the value that somebody reads stays.
    wide, read = "document.querySelector('.says .stage-plot svg').viewBox.baseVal.width", tip.inner_text()
    # Drawn at the size of its place. A few pixels don't count, such as those of a scroll bar on Windows.
    fits = f"Math.abs({wide} - document.querySelector('.says .stage-plot svg').clientWidth) < 16"
    page.wait_for_function(f"() => {fits}")
    was = page.evaluate(wide)
    page.set_viewport_size({"width": 1100, "height": 860})
    page.wait_for_function(f"(was) => {wide} < was - 16 && {fits}", arg=was)
    expect(tip).to_be_visible()
    assert tip.inner_text() == read
    narrow = page.evaluate(wide)  # before the page takes its new width, because the chart can follow at once
    page.set_viewport_size({"width": 1360, "height": 860})
    page.wait_for_function(f"(narrow) => {wide} > narrow + 16 && {fits}", arg=narrow)
    choose("Colour", "city")
    take_kind(page, "cumulative")
    expect(lead).to_contain_text(re.compile(r"At \d+ or less: \d+% for \w+ = \w+ and \d+% for \w+ = \w+"))

    choose("Colour", "")
    choose("Across", "city")
    choose("Up", "price")
    for kind in ("violin", "ridges", "strip", "swarm"):
        before = stage.locator("svg").element_handle()
        take_kind(page, kind)
        redrawn(before)
        expect(lead).to_contain_text("The middle value of price")
        expect(stage).to_contain_text("Oslo (")
        # No dot of a swarm lies on another one, and the ridges are read by an upright line.
        if kind == "swarm":
            dots = stage.locator("svg circle").evaluate_all(
                "(all) => all.map((c) => [Number(c.getAttribute('cx')), Number(c.getAttribute('cy'))])"
            )
            places = np.array(dots)
            apart = np.hypot(*(places[:, None] - places[None]).transpose(2, 0, 1)) + 99 * np.eye(len(places))
            assert len(places) == 400 and apart.min() >= 5.2
    before = stage.locator("svg").element_handle()
    take_kind(page, "ridges")
    redrawn(before)
    stage.focus()
    page.keyboard.press("ArrowRight")
    page.keyboard.press("ArrowRight")
    expect(tip).to_contain_text("of its rows up to here")

    choose("Across", "size")
    take_kind(page, "trend")
    expect(lead).to_contain_text(re.compile("price rises by (1.9|2|2.0)"))
    stage.focus()
    page.keyboard.press("ArrowRight")
    page.keyboard.press("ArrowDown")
    expect(tip).to_contain_text("95% range")
    take_kind(page, "smooth")
    expect(lead).to_contain_text("The smooth line of price is highest near")
    take_kind(page, "distance")
    expect(lead).to_contain_text("of the straight line. The farthest is")
    stage.focus()
    page.keyboard.press("ArrowRight")
    expect(tip).to_contain_text(re.compile("(above|below) the line"))
    take_kind(page, "contours")
    expect(lead).to_contain_text("Rows are densest near")
    box = stage.locator("svg").bounding_box()
    page.mouse.move(box["x"] + box["width"] * 0.52, box["y"] + box["height"] * 0.48)
    expect(tip).to_contain_text("50% of the rows")
    assert not problems


def test_the_tiles_in_one_row_share_a_height(page, workbench, tmp_path):
    rng = np.random.default_rng(4)
    pl.DataFrame(
        {"arm": rng.choice(["a", "b", "c"], 300), "x": rng.normal(size=300), "y": rng.normal(size=300)}
    ).write_parquet(tmp_path / "t.parquet")
    p = lc.create(tmp_path / "projects" / "boards")
    p.add(tmp_path / "t.parquet")
    for across, up in (("x", "y"), ("y", "x"), ("x", None)):
        p.add_to_dashboard("Trial", p.chart("t", across, up))
    page.goto(workbench)
    page.goto(f"{page.url.split('#')[0]}#/boards/explore?view=dashboards")
    parts, plots = page.locator(".dashboard > .part"), page.locator(".dashboard .plot")
    edges = page.locator(".dashboard").get_by_role("separator")
    expect(edges).to_have_count(3)

    def heights():
        """Once every chart is drawn at the width of its tile."""
        wide = "(all) => Math.max(...all.map((n) => Math.abs(n.viewBox.baseVal.width - n.clientWidth)))"
        until(lambda: plots.evaluate_all(wide) < 16)
        return plots.evaluate_all("(all) => all.map((n) => Math.round(n.getBoundingClientRect().height))")

    usual = heights()
    edges.nth(1).press("End")
    high = heights()
    assert high[0] == high[1] > usual[0] + 200 and high[2] == usual[2]
    page.reload()
    expect(edges).to_have_count(3)
    assert heights() == high

    # Over the full width a chart stands alone, and the two after it are a new row.
    parts.nth(0).get_by_role("button", name="More for chart 1").click()
    page.get_by_role("button", name="Full width").click()
    wide = heights()
    assert wide[0] == high[0] and wide[1:] == usual[1:]
    edges.nth(0).press("Enter")
    assert heights()[0] < high[0]


def test_a_dashboard_is_made_filtered_and_ordered_with_keys_alone(page, workbench, tmp_path):
    rng = np.random.default_rng(4)
    n = 900
    days = pl.Series(np.datetime64("2024-01-01") + rng.integers(0, 200, n)).cast(pl.Date)
    arm = rng.choice(["placebo", "low", "high"], n)
    table = pl.DataFrame({"day": days, "arm": arm, "pressure": rng.normal(120, 12, n).round(1)})
    table.write_parquet(tmp_path / "t.parquet")
    project = lc.create(tmp_path / "projects" / "boards")
    project.add(tmp_path / "t.parquet")
    problems = []
    page.on("pageerror", lambda e: problems.append(str(e)))
    page.goto(workbench)
    home = f"{page.url.split('#')[0]}#/boards/explore"

    def press(role, name, within=page, **options):
        within.get_by_role(role, name=name, exact=True, **options).focus()
        page.keyboard.press("Enter")

    # A chart that is on the page goes to a new dashboard.
    page.goto(f"{home}?table=t&q=chart")
    press("button", "Add to dashboard")
    page.get_by_role("dialog").get_by_label("Name of the new dashboard").fill("Trial")
    page.keyboard.press("Enter")
    expect(page.locator(".toast")).to_contain_text("Added to Trial.")
    page.goto(f"{home}?view=dashboards")
    parts = page.locator(".dashboard > .part")
    expect(parts).to_have_count(1)

    # A chart from the builder, and one number.
    press("button", "Add a chart")
    page.locator('label.field:has(> span:text-is("Across")) > select').select_option("arm")
    expect(page.locator(".says .lead").first).to_contain_text("arm")
    press("button", "Add to this dashboard")
    expect(parts).to_have_count(2)
    press("button", "Add a number")
    press("button", "Add", page.get_by_role("dialog"))
    expect(parts).to_have_count(3)
    june = days.dt.month().eq(6).sum()
    expect(parts.nth(2).locator(".big")).to_have_text(str(june))
    expect(parts.nth(2)).to_contain_text("Jul 2024 is left out")

    # Enter on a mark keeps its value and filters nothing. The button beside it does.
    rows = page.locator(".dashboard").locator("xpath=preceding-sibling::p[@role='status']")
    expect(rows).to_have_text("900 of 900 rows")
    parts.nth(1).locator(".stage-plot").focus()
    page.keyboard.press("ArrowRight")
    page.keyboard.press("Enter")
    only = parts.nth(1).get_by_role("button", name="Show only")
    expect(only).to_be_visible()
    expect(rows).to_have_text("900 of 900 rows")
    chosen = only.inner_text().removeprefix("Show only ")
    page.keyboard.press("Tab")  # the lower edge, which changes the height
    page.keyboard.press("Tab")
    expect(only).to_be_focused()
    page.keyboard.press("Enter")
    count = int((arm == chosen).sum())
    expect(rows).to_have_text(f"{count} of 900 rows")
    expect(page.locator("#spoken")).to_contain_text(f"{count} of 900 rows")
    expect(parts.nth(0)).to_contain_text(f"{count} of 900 rows")

    # The filter is saved, and Clear shows all rows again.
    page.reload()
    expect(rows).to_have_text(f"{count} of 900 rows")
    press("button", "Clear")
    expect(rows).to_have_text("900 of 900 rows")

    # Over the full width a chart spans both columns, and its words keep their size.
    size = "(e) => [e.offsetWidth, getComputedStyle(e.querySelector('h2')).fontSize]"
    half, words = parts.nth(0).evaluate(size)
    for name, times in (("Full width", 2), ("Half width", 1)):
        parts.nth(0).locator(".tile-menu > button").press("Enter")
        press("button", name, page.locator(".menu:popover-open"))
        wide, now = parts.nth(0).evaluate(size)
        assert round(wide / half) == times and now == words

    # The order, taking a chart away and bringing it back.
    first = parts.nth(0).locator("h2")
    was = first.inner_text()
    menu = parts.nth(0).locator(".tile-menu > button")
    menu.focus()
    page.keyboard.press("Enter")
    press("button", "Down", page.locator(".menu:popover-open"))
    expect(parts.nth(1).locator("h2")).to_have_text(was)
    expect(parts.nth(1).locator(".tile-menu > button")).to_be_focused()
    parts.nth(1).locator(".tile-menu > button").press("Enter")
    press("button", "Remove", page.locator(".menu:popover-open"))
    expect(parts).to_have_count(2)
    press("button", "Undo")
    expect(parts).to_have_count(3)
    expect(parts.nth(1).locator("h2")).to_have_text(was)

    # A change of the table is there at the next opening. No row left is said in the frame.
    project.steps("t", [{"op": "filter", "formula": "arm != 'low'"}])
    page.reload()
    left = int((arm != "low").sum())
    expect(rows).to_have_text(f"{left} of {left} rows")
    dashboards.save_dashboard(project.store, "Trial", filters=[{"column": "pressure", "from": 9999}])
    page.reload()
    expect(parts.nth(0)).to_contain_text("No rows match.")
    press("button", "Clear the filters", parts.nth(0))
    expect(rows).to_have_text(f"{left} of {left} rows")

    # One file for others, with the values it holds.
    page.locator(".head").get_by_role("button", name="More").click()
    with page.expect_download() as saved:
        page.get_by_role("button", name="Save as a page").click()
        page.get_by_role("button", name="Save the file").click()
    saved.value.save_as(tmp_path / "trial.html")
    text = (tmp_path / "trial.html").read_text(encoding="utf-8")
    assert "Filters do not work in this file" in text and "Rows in Jun 2024" in text
    assert not problems


def test_several_measures_in_one_column(page, workbench, tmp_path):
    rng, rows = np.random.default_rng(4), []
    for patient in range(1, 61):
        for visit in (1, 2, 3):
            for test, middle in (("glucose", 5.5), ("sodium", 140), ("platelets", 250)):
                rows.append((patient, visit, test, round(float(rng.normal(middle, middle / 20)), 2)))
    rows.append((8, 2, "glucose", 9.99))
    lab = pl.DataFrame(rows, ["patient_id", "visit", "test", "value"], orient="row")
    crp = [f"{v:.1f}" for v in rng.uniform(12, 60, 500)] + ["<12"] * 41
    lab.with_columns(crp=pl.Series(crp)).write_csv(tmp_path / "lab.csv")
    lc.create(tmp_path / "projects" / "labs", task="analysis").add(tmp_path / "lab.csv")
    problems = []
    page.on("pageerror", lambda e: problems.append(str(e)))
    page.goto(workbench)
    page.goto(f"{page.url.split('#')[0]}#/labs/explore?table=lab")
    expect(page.get_by_text("Is value something else for each test?")).to_be_visible()
    page.get_by_role("button", name="Yes, one measure per test").click()
    facts = page.locator("section").filter(
        has=page.get_by_role("heading", name="value, one measure per test")
    )
    expect(facts.get_by_role("row")).to_have_count(4)
    expect(page.get_by_text("Is value something else for each test?")).to_have_count(0)
    facts.get_by_text("Entered twice (1)").click()
    expect(facts.get_by_text("patient_id 8, visit 2, glucose: 2 different results.")).to_be_visible()
    facts.get_by_role("link", name="A chart for each test").click()
    expect(page.locator(".stage-plot svg").first).to_be_visible()
    page.go_back()
    facts.get_by_role("button", name="It is one measure").click()
    expect(facts).to_have_count(0)

    page.goto(f"{page.url.split('#')[0]}#/labs/data?table=lab&view=clean&show=found")
    page.get_by_role("button", name="Use the limit and mark it: crp").click()
    expect(page.get_by_text("New columns: crp_number and crp_below_limit.").first).to_be_visible()
    assert not problems


def test_a_table_whose_target_is_hidden_can_still_be_explored(page, workbench, tmp_path):
    rng = np.random.default_rng(4)
    frame = pl.DataFrame({"n": range(600), "size": rng.normal(70, 9, 600), "pay": rng.normal(7, 2, 600)})
    frame.write_parquet(tmp_path / "t.parquet")
    p = lc.create(tmp_path / "projects" / "hid", task="regression")
    p.add(tmp_path / "t.parquet")
    p.save_query("SELECT n, size * 2 AS size, pay FROM t", "double")
    p.roles("t", pay="target")
    p.split("t")
    problems = []
    page.on("pageerror", lambda e: problems.append(str(e)))
    page.goto(workbench)
    base = page.url.split("#")[0]
    page.goto(f"{base}#/hid/explore?table=double")
    expect(page.get_by_role("heading", name="Columns", exact=True)).to_be_visible()
    expect(page.get_by_role("link", name="size", exact=True)).to_be_visible()
    expect(page.get_by_role("link", name="pay", exact=True)).to_have_count(0)
    page.goto(f"{base}#/hid/data?table=double&view=rows")
    expect(page.get_by_text("pay is hidden").first).to_be_visible()
    page.goto(f"{base}#/hid/explore?table=double&q=chart&across=size")
    expect(page.locator(".stage-plot svg").first).to_be_visible()
    expect(page.get_by_label("Up", exact=True).locator("option").filter(has_text="pay")).to_have_count(0)
    assert not problems


def test_codes_get_names(page, workbench, tmp_path):
    rng = np.random.default_rng(4)
    pl.DataFrame(
        {"phase": rng.integers(1, 4, 900), "earlier": rng.integers(1, 4, 900), "size": rng.normal(70, 9, 900)}
    ).write_parquet(tmp_path / "t.parquet")
    lc.create(tmp_path / "projects" / "named").add(tmp_path / "t.parquet")
    problems = []
    page.on("pageerror", lambda e: problems.append(str(e)))
    page.goto(workbench)
    page.goto(f"{page.url.split('#')[0]}#/named/explore?table=t&q=chart&across=phase")
    expect(page.get_by_text("The numbers of phase have no names.")).to_be_visible()
    page.get_by_role("button", name="Name them").click()
    box = page.get_by_role("dialog")
    box.get_by_text("Paste a list").click()
    box.get_by_label("One value with its name in each line").fill("1, First\n2 = Second look\nNothing")
    box.get_by_role("button", name="Compare").click()
    expect(box).to_contain_text("It names 2 values.")
    expect(box).to_contain_text("Not understood: Nothing.")
    box.get_by_role("button", name="Use this list").click()
    expect(box.get_by_text("2 names filled in.")).to_be_visible()
    box.get_by_label("Name of 3").fill("Phase III")
    box.get_by_label("earlier").check()
    box.get_by_role("button", name="Save", exact=True).click()
    expect(page.locator(".stage-plot svg").get_by_text("Phase III").first).to_be_visible()
    expect(page.get_by_text("have no names")).to_have_count(0)

    page.goto(f"{page.url.split('#')[0]}#/named/data?table=t&view=rows")
    expect(page.get_by_text("Phase III (3)").first).to_be_visible()
    page.goto(f"{page.url.split('#')[0]}#/named/data?table=t")
    page.get_by_role("button", name="Names from a file").click()
    (tmp_path / "codes.csv").write_text("column,code,name\nphase,1,Start\nsize,1,One\nnowhere,1,One\n")
    page.get_by_role("dialog").locator("input[type=file]").set_input_files(tmp_path / "codes.csv")
    page.get_by_role("button", name="Read the file").click()
    expect(page.get_by_text("2 columns of the file do not fit")).to_be_visible()
    expect(page.get_by_text("1 column will get names: phase.")).to_be_visible()
    page.get_by_role("button", name="Save the names").click()
    expect(page.get_by_text("1 column now has names.")).to_be_visible()
    assert not problems


def test_a_target_on_another_scale_from_the_form(page, workbench, tmp_path):
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    p = lc.create(tmp_path / "projects" / "prices", task="regression")
    long_tail(500).drop("w").write_csv(tmp_path / "t.csv")
    p.add(tmp_path / "t.csv")
    p.roles("t", price="target")
    p.split("t", folds=2)
    page.goto(workbench)
    page.evaluate("location.hash = '#/prices/model'")
    form = page.locator("#main form").first
    expect(form.get_by_text("price has a long tail: half are under")).to_be_visible()
    take(page, "Model", "Ridge")
    form.get_by_role("button", name="Try both").click()
    expect(form.get_by_text("Skewness went from")).to_be_visible()
    if folder := os.environ.get("LOWCODEML_SHOTS"):
        page.screenshot(path=f"{folder}/scale.png")
    form.get_by_label("Learn the target as").select_option("share")
    expect(form.get_by_text("A share must lie between 0 and 1")).to_be_visible()
    form.get_by_label("Learn the target as").select_option("log")
    form.get_by_role("button", name="Train", exact=True).click()
    expect(page.get_by_role("heading", name="Run 0001")).to_be_visible()
    run = p.runs()[-1]
    assert [t["prep"]["target.scale"] for t in run["trials"]] == ["none", "log"]
    form = page.locator("#main form").first
    expect(form.get_by_label("Learn the target as")).to_have_value(
        run["spec"].get("target_scale", {"scale": "none"})["scale"]
    )
    form.get_by_label("Learn the target as").select_option("both_sides")
    form.get_by_text("Also train without it, and keep what is better").click()
    form.get_by_label("The answers stand for").select_option("middle")
    form.get_by_role("button", name="Train", exact=True).click()
    expect(page.get_by_role("heading", name="Run 0002")).to_be_visible()
    assert p.runs()[-1]["spec"]["target_scale"] == {"scale": "both_sides", "answer": "middle"}
    expect(
        page.get_by_text(re.compile("answering with the (middle|average)|the target as it is")).first
    ).to_be_visible()
    if folder:
        page.screenshot(path=f"{folder}/scale2.png")
    assert not problems, problems


def test_outcomes_are_joined_in_the_target_dialog(page, workbench, tmp_path):
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    p = lc.create(tmp_path / "projects" / "towns", task="classification")
    cities(600).write_csv(tmp_path / "t.csv")
    p.add(tmp_path / "t.csv")
    p.roles("t", y="target", id="id")
    page.goto(workbench)
    page.evaluate("location.hash = '#/towns/data?table=t&choose=inputs'")
    box = page.get_by_role("dialog")
    expect(box.get_by_text("OSLO (", exact=False).first).to_be_visible()
    box.get_by_role("button", name="Join OSLO with Oslo").click()
    box.get_by_role("button", name="Join Trondhiem with Trondheim").click()
    box.get_by_text("Names of the 6 outcomes").click()
    box.get_by_label(re.compile(r"^bergen \(")).fill("")
    expect(box.get_by_text("Models learn 3 outcomes.")).to_be_visible()
    if folder := os.environ.get("LOWCODEML_SHOTS"):
        page.screenshot(path=f"{folder}/outcomes.png")
    box.get_by_role("button", name="Next", exact=True).click()
    expect(box.get_by_role("button", name=re.compile("Set .*aside"))).to_be_visible()
    assert p.outcomes("t")["names"] == {"OSLO": "Oslo", "Trondhiem": "Trondheim", "bergen": ""}
    assert p.split("t")["classes"] == ["Bergen", "Oslo", "Trondheim"]
    assert not problems, problems


def test_names_with_typing_errors_are_compared_by_their_pieces(page, workbench, tmp_path):
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    p = lc.create(tmp_path / "projects" / "makers", task="classification")
    makers(1200, 0).write_csv(tmp_path / "t.csv")
    p.add(tmp_path / "t.csv")
    p.roles("t", y="target")
    p.split("t", folds=3)
    page.goto(workbench)
    page.evaluate("location.hash = '#/makers/model'")
    form = page.locator("#main form").first
    expect(form.get_by_text("most used once. Compare them by their pieces?")).to_be_visible()
    form.get_by_role("button", name="Use pieces of letters: name").click()
    form.get_by_label("Columns made of the pieces").fill("20")
    if folder := os.environ.get("LOWCODEML_SHOTS"):
        page.screenshot(path=f"{folder}/pieces-form.png", full_page=True)
    form.get_by_role("button", name="Train", exact=True).click()
    expect(page.get_by_role("heading", name="Run 0001")).to_be_visible()
    assert p.runs()[-1]["spec"]["prep"]["columns"] == {"name": {"text": "pieces", "piece_columns": 20}}
    page.get_by_text("How the columns were prepared", exact=True).click()
    page.get_by_label("Show", exact=True).last.select_option(label="name: pieces of letters")
    expect(page.get_by_role("figure", name="Pieces of letters in name")).to_be_visible()
    expect(page.get_by_text("Written differently, nearly the same to the model")).to_be_visible()
    if folder:
        page.screenshot(path=f"{folder}/pieces-run.png", full_page=True)
    assert not problems, problems


def test_columns_that_say_the_same_are_left_out_with_a_tick(page, workbench, tmp_path):
    p = lc.create(tmp_path / "projects" / "ward", task="classification")
    ward(800).with_columns(cents=pl.col("luck") * 100).write_csv(tmp_path / "t.csv")
    p.add(tmp_path / "t.csv")
    p.roles("t", y="target", id="id")
    p.split("t")
    page.goto(workbench)
    page.evaluate("location.hash = '#/ward/model'")
    form = page.locator("#main form").first
    form.get_by_text("Preparation", exact=True).click()
    share = form.get_by_label(re.compile("Say the same from"))
    expect(share).to_be_hidden()
    form.get_by_label("Of columns that say the same, keep one").check()
    expect(share).to_have_value("0.98")
    if folder := os.environ.get("LOWCODEML_SHOTS"):
        page.screenshot(path=f"{folder}/copies-form.png", full_page=True)
    form.get_by_role("button", name="Train", exact=True).click()
    expect(page.get_by_role("heading", name="Run 0001")).to_be_visible()
    expect(page.get_by_text("cents almost the same as luck").first).to_be_visible()
    assert p.runs()[-1]["spec"]["prep"]["copies"] == "drop"


def test_cells_with_several_answers_and_dates_are_asked_about(page, workbench, tmp_path):
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    p = lc.create(tmp_path / "projects" / "ward", task="classification")
    ward(800).with_columns(admitted=flights(800)["departure"]).write_csv(tmp_path / "t.csv")
    p.add(tmp_path / "t.csv")
    p.roles("t", y="target", id="id")
    p.split("t")
    page.goto(workbench)
    page.evaluate("location.hash = '#/ward/model'")
    form = page.locator("#main form").first
    form.get_by_role("button", name="Split the answers: conditions").click()
    if folder := os.environ.get("LOWCODEML_SHOTS"):
        page.screenshot(path=f"{folder}/parts-form.png", full_page=True)
    form.get_by_role("button", name="Use hour, weekday and month: admitted").click()
    expect(form.get_by_label("What stands between the answers")).to_have_value("")
    form.get_by_label("Answers kept").fill("8")
    form.get_by_role("button", name="Train", exact=True).click()
    expect(page.get_by_role("heading", name="Run 0001")).to_be_visible()
    own = p.runs()[-1]["spec"]["prep"]["columns"]
    assert own == {"conditions": {"text": "answers", "max_answers": 8}, "admitted": {"dates": "parts"}}
    page.get_by_text("How the columns were prepared", exact=True).click()
    shown = page.get_by_label("Show", exact=True).last
    shown.select_option(label="conditions: answers")
    expect(page.get_by_role("figure", name=re.compile("^conditions: "))).to_be_visible()
    if folder:
        page.screenshot(path=f"{folder}/parts-run.png", full_page=True)
    shown.select_option(label="admitted: weekday")
    expect(page.get_by_role("figure", name=re.compile("^admitted, weekday"))).to_be_visible()
    assert not problems, problems


def test_a_predicted_number_has_a_range_on_every_page(page, workbench, tmp_path):
    """Chosen under More, said on the run, beside a row that is tried, and as two columns in the file."""
    problems = []
    page.on("pageerror", lambda e: problems.append(str(e)))
    rng = np.random.default_rng(2)
    size = rng.normal(size=400)
    homes = pl.DataFrame(
        {"home": range(400), "size": size, "price": 100 + 20 * size + rng.normal(size=400) * 9}
    )
    homes.write_csv(tmp_path / "homes.csv")
    homes[:30].drop("price").write_csv(tmp_path / "new.csv")
    p = lc.create(tmp_path / "projects" / "ranges", task="regression")
    p.add(tmp_path / "homes.csv")
    p.add(tmp_path / "new.csv")
    p.roles("homes", price="target", home="id")
    p.split("homes")
    page.goto(workbench)
    page.get_by_role("link", name="ranges").first.click()
    page.get_by_role("navigation").get_by_role("link", name="Model").click()
    page.get_by_text("More", exact=True).click()
    page.get_by_label("Range around each answer").select_option("off")
    expect(page.get_by_label("Width of the range")).to_be_hidden()
    page.get_by_label("Range around each answer").select_option("0.9")
    page.get_by_role("button", name="Train", exact=True).click()
    expect(page.get_by_role("heading", name="Run 0001")).to_be_visible()
    expect(page.get_by_text("should hold 90% of the real values")).to_be_visible()
    assert p.runs()[-1]["spec"]["range"] == {"share": 0.9, "width": "row"}
    page.get_by_role("link", name="Predict new rows").first.click()
    expect(page.get_by_label("Write", exact=True)).to_have_value("range")
    page.get_by_role("combobox", name="Rows").select_option("new")
    page.get_by_role("button", name="Predict", exact=True).click()
    for name in ("price_low", "price_high"):
        expect(page.get_by_role("columnheader", name=name)).to_be_visible()
    assert not problems


def test_totals_beside_the_series(page, workbench, tmp_path):
    """Choose what to add up by, see how good the totals are, and forecast one."""
    problems = []
    page.on("pageerror", lambda e: problems.append(str(e)))
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    regions = shops().with_columns(
        pl.col("shop").replace_strict({"Rome": "South"}, default="Other").alias("region")
    )
    p = start_forecast(tmp_path / "projects", regions)
    page.goto(workbench)
    page.get_by_role("link", name="p", exact=True).first.click()
    page.get_by_role("navigation").get_by_role("link", name="Model").click()
    page.get_by_text("Totals that add up", exact=True).click()
    page.get_by_role("group", name="Also show totals by").get_by_label("region").check()
    page.get_by_role("button", name="Set aside").click()
    page.get_by_role("button", name="Train", exact=True).click()
    expect(page.get_by_role("figure", name="How good the totals are")).to_contain_text("By region")
    page.get_by_label("Series", exact=True).select_option("region: South")
    expect(page.get_by_role("figure", name="sales, region: South: forecast")).to_be_visible()
    assert p.runs()[-1]["curves"]["levels"][2]["level"] == "region"
    page.get_by_role("link", name="Forecast", exact=True).click()
    page.get_by_role("button", name="Forecast", exact=True).click()
    page.get_by_label("Series", exact=True).select_option("All together")
    expect(page.get_by_role("figure", name="Forecast of sales, All together")).to_be_visible()
    assert not problems, problems


def test_networks_forecast_from_the_model_page(page, workbench, tmp_path, torch):
    """The ready-made network, then a drawn one: chosen, checked against the columns of the forecast, and trained."""
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    (tmp_path / "projects").mkdir(exist_ok=True)
    p = start_forecast(tmp_path / "projects", shops())
    p.split("sales", horizon=4, folds=3)
    p.save_network("mine", p.network("simple"))
    page.goto(workbench)
    page.get_by_role("link", name="p", exact=True).first.click()
    page.get_by_role("navigation").get_by_role("link", name="Model").click()
    take(page, "Model", "Neural network on past values")
    page.get_by_role("button", name="Train", exact=True).click()
    expect(page.get_by_role("heading", name="Run 0001")).to_be_visible()
    expect(page.get_by_role("figure", name="How the network learned")).to_be_visible()

    take(page, "Model", "Network of your own")
    expect(page.get_by_text(re.compile("weights learn from"))).to_be_visible()
    expect(page.get_by_text("Compare with")).to_have_count(0)  # forecasts are compared in the list of runs
    page.get_by_text("Settings of the training").click()
    page.locator('label.field:has(> span:text-is("Rounds, at most")) input').fill("5")
    page.get_by_role("button", name="Train", exact=True).click()
    expect(page.get_by_role("heading", name="Run 0002, PyTorch - Network mine, version 1")).to_be_visible()
    expect(page.get_by_role("heading", name="The network: mine, version 1")).to_be_visible()
    assert p.runs()[-1]["model"] == "custom_network"
    page.get_by_role("link", name="Reuse settings").or_(
        page.get_by_role("button", name="Open this drawing")
    ).first.wait_for()
    page.get_by_role("button", name="Open this drawing").click()
    expect(page.get_by_text("Ready to train.")).to_be_visible()
    assert not problems, problems


def test_a_network_over_the_whole_past_is_trained_and_drawn(page, workbench, tmp_path, torch):
    """How long it takes is said first. The same network opens as a drawing, with its blocks in words."""
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    (tmp_path / "projects").mkdir(exist_ok=True)
    promotions(4, 200, 7).write_csv(tmp_path / "sales.csv")
    p = lc.create(tmp_path / "projects" / "p", task="forecasting")
    p.add(tmp_path / "sales.csv")
    p.roles("sales", sales="target", day="time", shop="group", promo="ahead", kind="fixed")
    p.split("sales", horizon=7, folds=2)
    page.goto(workbench)
    page.get_by_role("link", name="p", exact=True).first.click()
    page.get_by_role("navigation").get_by_role("link", name="Model").click()
    take(page, "Model", "Neural network on the whole past")
    expect(page.get_by_text("The network learns anew at every start.")).to_be_visible()
    page.locator('label.field:has(> span:text-is("Rounds, at most")) input').fill("5")
    page.get_by_role("button", name="Train", exact=True).click()
    expect(page.get_by_role("heading", name="Run 0001")).to_be_visible()
    expect(page.get_by_role("figure", name="How the network learned")).to_be_visible()

    page.get_by_role("navigation").get_by_role("link", name="Model").click()
    page.get_by_role("link", name="Build a neural network").click()
    page.get_by_role("link", name="Whole past").click()
    expect(page.get_by_text("Ready to train.")).to_be_visible()
    boxes = page.locator(".net-canvas .net-box")
    boxes.filter(has=page.get_by_text("the periods ahead", exact=True)).click()
    expect(page.get_by_label("Part of the series", exact=True)).to_have_value("ahead")
    boxes.filter(has=page.get_by_text("8 for each period", exact=True)).click()
    page.get_by_label("Numbers for each", exact=True).fill("4")
    page.get_by_label("Numbers for each", exact=True).press("Tab")
    expect(boxes.filter(has=page.get_by_text("4 for each period", exact=True))).to_be_visible()
    expect(page.get_by_text("Ready to train.")).to_be_visible()
    assert not problems, problems


def test_a_forecast_is_corrected_by_hand_and_judged_later(page, workbench, tmp_path):
    """From the forecast to own numbers with a reason, through a file, and to both errors once it is known."""
    from test_corrections import day, history

    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    (tmp_path / "projects").mkdir(exist_ok=True)
    history(70).write_csv(tmp_path / "sales.csv")
    history(77, change={("s1", 70): 160.0}).write_csv(tmp_path / "later.csv")
    p = lc.create(tmp_path / "projects" / "p", task="forecasting")
    p.add(tmp_path / "sales.csv")
    p.roles("sales", sales="target", day="time", shop="group")
    p.split("sales", horizon=7, folds=3)
    p.train("baseline")
    p.add(tmp_path / "later.csv")
    page.goto(workbench)
    page.get_by_role("link", name="p", exact=True).first.click()
    page.get_by_role("navigation").get_by_role("link", name="Deploy").click()
    expect(page.get_by_text("Nothing kept yet.")).to_be_visible()
    page.get_by_role("button", name="Forecast", exact=True).click()
    page.get_by_role("button", name="Correct by hand").click()
    kept = page.locator("section").filter(has=page.get_by_role("heading", name="Corrected by hand"))
    page.get_by_label(f"Your number for {day(70)}").fill("150")
    page.get_by_role("textbox", name="Your name").first.fill("Ann")
    page.get_by_role("button", name="Save corrections").click()
    expect(page.get_by_text(f"Give a reason for {day(70)}")).to_be_visible()
    page.get_by_label(f"Reason for {day(70)}").fill("a fair")
    page.get_by_role("button", name="Save corrections").click()
    expect(page.get_by_text("1 change saved.")).to_be_visible()
    expect(page.get_by_role("figure", name="Forecast 0001 of sales, s1, corrected by hand")).to_be_visible()

    kept.get_by_label("Series").select_option("s2")
    expect(page.get_by_label(f"Your number for {day(70)}")).to_have_value("")
    expect(page.get_by_text("Correct it in Excel")).to_be_visible()
    page.get_by_text("Compare with what happened").click()
    page.get_by_label("Table with the new periods").select_option("later")
    page.get_by_role("button", name="Compare", exact=True).click()
    expect(page.get_by_text(re.compile("Your 1 correction lowered the error from"))).to_be_visible()
    page.get_by_role("button", name="All kept forecasts").click()
    expect(page.get_by_role("region", name="Kept forecasts")).to_contain_text(f"0001, {day(70)} to {day(76)}")
    page.get_by_role("button", name="0001").first.click()
    page.get_by_role("button", name="Delete…").click()
    page.get_by_role("dialog").get_by_role("button", name="Delete", exact=True).click()
    expect(page.get_by_text("Nothing kept yet.")).to_be_visible()
    assert not problems, problems


def test_the_pretrained_model_is_fetched_after_a_yes(page, workbench, tmp_path, made_up_weights):
    """The question names the size and the maker. A file that somebody has already does as well. The app runs on its
    own here and knows only the real weights, so its answers about them are made up."""
    from lowcodeml import pretrained

    problems, sent = [], []
    page.on("pageerror", lambda e: problems.append(str(e)))
    first = dt.date(2024, 1, 1)
    rows = [{"day": first + dt.timedelta(days=d), "sales": 100 + d % 7} for d in range(90)]
    pl.DataFrame(rows).write_csv(tmp_path / "sales.csv")
    p = lc.create(tmp_path / "projects" / "p", task="forecasting")
    p.add(tmp_path / "sales.csv")
    p.roles("sales", sales="target", day="time")
    p.split("sales", horizon=7, folds=3)

    def answer(route):
        request = route.request
        if request.method == "GET":
            return route.fulfill(json=pretrained.state())
        sent.append((request.method, request.post_data_buffer))
        if request.method == "PUT" and request.post_data_buffer != made_up_weights.read_bytes():
            title = "This is not the file of Chronos-3 Synth, tiny."
            return route.fulfill(status=422, json={"title": title, "code": "changed"})
        pretrained.remove() if request.method == "DELETE" else pretrained.add_file(made_up_weights)
        return route.fulfill(json=pretrained.state()[0])

    page.route(re.compile("/api/pretrained(?!/licence)"), answer)
    page.goto(workbench)
    page.get_by_role("link", name="p", exact=True).first.click()
    page.get_by_role("navigation").get_by_role("link", name="Model").click()
    take(page, "Model", re.compile("Pretrained model"))
    expect(page.get_by_text("from huggingface.co, once. Your data stays here.")).to_be_visible()
    page.get_by_role("button", name="Read the licence").click()
    expect(page.get_by_label("Licence", exact=True)).to_contain_text("Apache License")
    page.get_by_role("dialog").get_by_role("button", name="Close").click()
    assert sent == []

    other = tmp_path / "other.safetensors"
    other.write_bytes(b"something else")
    page.locator("input[accept='.safetensors']").set_input_files(other)
    expect(page.get_by_text("This is not the file of Chronos-3 Synth, tiny.")).to_be_visible()
    page.locator("input[accept='.safetensors']").set_input_files(made_up_weights)
    expect(page.get_by_text("It works without the internet")).to_be_visible()
    page.get_by_role("button", name="Remove it…").click()
    page.get_by_role("dialog").get_by_role("button", name="Remove", exact=True).click()
    page.get_by_role("button", name="Download", exact=True).click()
    expect(page.get_by_text("It works without the internet")).to_be_visible()
    assert sent[-1] == ("POST", b'{"yes":true}')

    run = p.train("pretrained")
    page.goto(f"{page.url.partition('#')[0]}#/p/model?run={run['id']}")
    expect(page.get_by_text("It learned nothing from your data.")).to_be_visible()
    assert not problems, problems


def test_a_smooth_curve_goes_on_where_nobody_was_watched(page, workbench, tmp_path):
    rng, problems = np.random.default_rng(0), []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    lasts = np.concatenate([rng.weibull(1.8, 200) * 40, rng.weibull(1.8, 200) * 60])
    rows = {
        "months": np.minimum(lasts, 36).round(1),
        "failed": np.where(lasts <= 36, "yes", "no"),
        "supplier": ["North"] * 200 + ["South"] * 200,
    }
    pl.DataFrame(rows).write_csv(tmp_path / "pumps.csv")
    p = lc.create(tmp_path / "projects" / "wear", task="analysis")
    p.add(tmp_path / "pumps.csv")
    page.goto(workbench)
    page.get_by_role("link", name="wear", exact=True).first.click()
    page.get_by_role("navigation").get_by_role("link", name="Explore").click()
    page.get_by_role("link", name="How long until it happens?").click()
    page.get_by_label("How long each row was watched").select_option("months")
    page.get_by_label("Column that says if it had happened").select_option("failed")
    page.get_by_label("Compare groups of").select_option("supplier")
    page.get_by_text("Options", exact=True).last.click()
    page.get_by_label("With a smooth curve").select_option("best")
    page.get_by_label("Read the curve at").fill("48")
    page.get_by_role("button", name="Show curves").click()
    expect(page.get_by_text("happens more and more often as time goes on").first).to_be_visible()
    expect(page.get_by_text("Nobody was watched up to 48").first).to_be_visible()
    curves = page.get_by_role("figure", name="How long until failed is yes")
    expect(
        page.get_by_text("It is dashed where nobody was watched any more, which is a guess.")
    ).to_be_visible()
    assert curves.locator("path[stroke-dasharray]").count() >= 2
    ends = page.get_by_role("figure", name="How long until failed is yes").locator("text.value.halo")
    expect(ends).to_have_text(["South", "North"])  # a dash means a guess here, so names tell the lines apart
    fits = page.get_by_role("figure", name="Does the smooth curve fit?")
    expect(fits).to_be_visible()
    assert not problems, problems


def test_a_table_for_a_paper_goes_into_the_report(page, workbench, tmp_path):
    rng, problems = np.random.default_rng(0), []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    arm, stage = rng.integers(0, 2, 400), rng.integers(0, 2, 400)
    lasts, stop = rng.weibull(1.2, 400) * 20 * np.exp(0.5 * arm - 0.4 * stage), rng.uniform(10, 40, 400)
    rows = {
        "months": np.minimum(lasts, stop).round(1),
        "worse": np.where(lasts <= stop, "yes", "no"),
        "arm": np.array(["standard", "new"])[arm],
        "stage": np.array(["I", "II"])[stage],
    }
    pl.DataFrame(rows).write_csv(tmp_path / "patients.csv")
    p = lc.create(tmp_path / "projects" / "trial", task="analysis")
    p.add(tmp_path / "patients.csv")
    page.goto(workbench)
    page.get_by_role("link", name="trial", exact=True).first.click()
    page.get_by_role("navigation").get_by_role("link", name="Explore").click()
    page.get_by_role("link", name="How long, as a table for a paper?").click()
    page.get_by_label("How long each row was watched").select_option("months")
    page.get_by_label("Column that says if it had happened").select_option("worse")
    page.get_by_label("A row for each").select_option("arm")
    page.get_by_label("Shares by these moments").fill("12, soon")
    page.get_by_role("button", name="Make the table").click()
    expect(page.get_by_text("Write the moments as numbers, such as 12, 24, 36.")).to_be_visible()
    page.get_by_label("Shares by these moments").fill("12, 24")
    page.get_by_role("group", name="Held equal in a second ratio").get_by_label("stage").check()
    page.get_by_role("button", name="Make the table").click()
    made = page.get_by_role("region", name="Table for a paper")
    expect(made).to_contain_text("By 24 (95% range)")
    expect(made).to_contain_text("Adjusted (95% range)")
    page.locator("#main").get_by_role("button", name="Add to report").first.click()
    expect(page.get_by_text("Added to the report").first).to_be_visible()
    page.get_by_role("navigation").get_by_role("link", name="Report").click()
    expect(page.locator("#main")).to_contain_text("Adjusted (95% range)")
    assert not problems, problems


def test_the_word_test_is_whole_in_the_row_strip(page, workbench, tmp_path):
    p = lc.create(tmp_path / "projects" / "whole", task="regression")
    long_tail(500).drop("w").write_csv(tmp_path / "t.csv")
    p.add(tmp_path / "t.csv")
    p.roles("t", price="target")
    p.split("t", folds=10, test_size=0.05)
    page.set_viewport_size({"width": 1360, "height": 900})
    page.goto(workbench)
    page.evaluate("location.hash = '#/whole/model'")
    mark = page.locator(".strip-bar > .test")
    expect(mark).to_be_visible()
    assert mark.evaluate("(n) => [n, n.lastElementChild].every((one) => one.scrollWidth <= one.clientWidth)")
    if folder := os.environ.get("LOWCODEML_SHOTS"):
        page.locator(".strip").screenshot(path=f"{folder}/strip.png")
