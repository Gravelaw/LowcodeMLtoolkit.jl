"""What a run is worth on the Model page: two runs side by side, weak spots, and what comes next, in a real browser."""

import os
import re

import pytest

import lowcodeml as lc

pytest.importorskip("playwright")
from playwright.sync_api import expect
from test_ui import page, workbench  # noqa: F401


def picture(page, name):  # noqa: F811
    if where := os.environ.get("LOWCODEML_PICTURES"):
        page.screenshot(path=f"{where}/{name}.png", full_page=True)


@pytest.fixture
def shop(tmp_path, workbench, csv):  # noqa: F811
    p = lc.create(tmp_path / "projects" / "shop", task="classification")
    p.add(csv)
    p.roles("people", left="target", id="id", branch="ignore", day="ignore")
    p.split("people")
    return p


@pytest.fixture
def opened(page, workbench, shop):  # noqa: F811
    """Opens a page of the project, and looks for errors at the end."""
    problems = []
    page.on("pageerror", lambda e: problems.append(str(e)))
    page.goto(workbench)

    def go(where):
        page.goto(workbench.split("#")[0] + f"#/shop/{where}")
        return page.locator("#main")

    yield go
    assert not problems, problems


def test_two_runs_side_by_side(page, opened, shop):  # noqa: F811
    shop.train("logistic")
    shop.train("logistic", prep={"columns": {"age": {"numeric_missing": "mean"}}})
    shop.train("lightgbm", params={"n_estimators": 20})
    main = opened("model?run=0002")
    main.get_by_role("button", name="Compare in detail").click()
    part = main.locator("[data-does=pair]")
    expect(part.get_by_text(re.compile("^Right in both"))).to_be_visible()
    second = part.get_by_role("combobox", name="Second")
    second.select_option("0001")
    settings = part.get_by_role("region", name="Settings of both runs")
    expect(settings.get_by_role("row")).to_have_count(2)
    expect(settings).to_contain_text("Fill missing numbers with: age")
    part.get_by_label("Differences only").uncheck()
    expect(settings).to_contain_text("Extreme numbers")
    part.get_by_label("Differences only").check()
    picture(page, "pair")
    part.get_by_role("combobox", name="Second").select_option("0003")
    expect(settings).to_contain_text("Other kind of model")
    part.get_by_role("button", name="Add to report").click()
    expect(page.get_by_text("Added to the report.")).to_be_visible()
    picture(page, "pair-kinds")
    page.set_viewport_size({"width": 360, "height": 780})  # a long name of a model does not widen the page
    page.wait_for_function("document.documentElement.scrollWidth <= 360")
    page.set_viewport_size({"width": 1360, "height": 860})
    opened("report")
    expect(main.get_by_text("Runs 0002 and 0003 side by side").first).to_be_visible()
    picture(page, "pair-report")
    opened("model?run=0002&beside=0003")
    part.get_by_role("button", name="Close the comparison").click()
    expect(part).to_have_count(0)


@pytest.mark.parametrize("how_many", [1500])
def test_groups_with_ranges_worst_rows_and_weak_spots(page, opened, shop):  # noqa: F811
    shop.train("logistic")
    main = opened("model?run=0001")
    by = main.get_by_role("combobox", name="Column", exact=True).first
    by.select_option("city")
    expect(main.get_by_role("region", name="Scores by city")).to_contain_text(re.compile(r"\d to \d"))
    expect(main.get_by_role("img", name=re.compile("by city"))).to_be_visible()
    picture(page, "slices")
    by.select_option(label="Where is it weakest?")
    part = main.locator("[data-does=weak]")
    expect(part).to_be_visible()
    picture(page, "weak")
    part.get_by_role("button", name="Add to report").click()
    expect(page.get_by_text(re.compile("In the report|Added")).first).to_be_visible()
    main.get_by_role("button", name="Show the largest errors").click()
    expect(main.get_by_role("region", name="Largest errors")).to_contain_text("income")
    picture(page, "errors")


def test_the_next_step_names_its_run_and_deploy_starts_with_the_best(page, opened, shop):  # noqa: F811
    shop.train("logistic")
    shop.train("lightgbm", params={"n_estimators": 1, "learning_rate": 0.001})
    main = opened("model")
    following = page.locator(".next")
    expect(following).to_contain_text("Run 0001 is the best of 2 by")
    expect(following).to_contain_text("Score the test rows once with run 0001")
    main = opened("deploy")
    expect(main.get_by_role("combobox", name="Model")).to_have_value("run:0001")
    expect(main).to_contain_text("Run 0001 is the best of 2 by")


def test_a_card_is_completed_and_a_file_traced(page, opened, shop):  # noqa: F811
    shop.train("logistic")
    main = opened("model?run=0001")
    main.get_by_role("button", name="Register…").click()
    box = page.get_by_role("dialog")
    box.get_by_label("Meant for", exact=True).fill("calling customers")
    picture(page, "register")
    box.get_by_role("button", name="Register").click()
    main.get_by_role("button", name="Read the card of shop version 1").click()
    box = page.get_by_role("dialog")
    expect(box).to_contain_text("Not answered yet: not meant for, whom to ask.")
    expect(box.get_by_role("listitem").first).to_be_visible()
    box.get_by_label("Not meant for").fill("prices")
    box.get_by_label("Whom to ask").fill("the churn team")
    picture(page, "card")
    box.get_by_role("button", name="Save answers").click()
    expect(box).to_have_count(0)
    main.get_by_role("button", name="Promote shop version 1").click()
    expect(page.get_by_role("dialog").get_by_role("row", name="says what it is for")).to_contain_text(
        "passed"
    )

    from lowcodeml.actions import run_action

    run_action(shop.store, "score", {"model": "shop@1", "source": "people", "name": "out.csv"})
    main = opened("deploy?tab=use")
    main.get_by_text("Where does a prediction file come from?").click()
    main.get_by_role("combobox", name="File of this project").select_option("out.csv")
    expect(main.get_by_role("region", name="Origin of out.csv")).to_contain_text("Learned from")
    picture(page, "origin")


def test_a_version_beside_the_live_one(page, opened, shop):  # noqa: F811
    said = {"meant_for": "calls", "not_meant_for": "prices", "contact": "Ada"}
    shop.register(shop.train("logistic", features=["age"]), "churn", **said)
    shop.promote("churn", 1, by="Ada", reason="first", waive=True)
    shop.split("people", seed=7)
    shop.register(shop.train("logistic"), "churn")
    main = opened("deploy?tab=versions")
    main.get_by_role("button", name="Compare churn version 2 with the live version").click()
    box = page.get_by_role("dialog")
    box.get_by_label("Your name").fill("Ada")
    box.get_by_label("Open the locked test rows for both versions").check()
    box.get_by_role("button", name="Compare", exact=True).click()
    expect(box).to_have_count(0)
    part = main.get_by_role("heading", name="Version 2 beside version 1, in production")
    expect(part).to_be_visible()
    picture(page, "beside-live")
