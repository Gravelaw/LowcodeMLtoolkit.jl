"""The dialog behind "Saved…" in a real browser: fixes, preparations, values to try and blocks."""

import re

import pytest

pytest.importorskip("playwright")
from conftest import people
from playwright.sync_api import expect
from test_ui import page, take, workbench  # noqa: F401

import lowcodeml as lc
from lowcodeml import library, training


@pytest.fixture
def two(tmp_path):
    """The same rows in two projects. The second one calls income by another name."""
    out = []
    for name, columns in (("first", {}), ("second", {"income": "Income 2024"})):
        p = lc.create(tmp_path / "projects" / name, task="classification")
        file = tmp_path / f"{name}.csv"
        people().rename(columns).write_csv(file)
        p.add(file, "people")
        p.roles("people", left="target", id="id", branch="ignore", day="ignore")
        p.split("people")
        out.append(p)
    return out


@pytest.fixture(autouse=True)
def quiet(page):  # noqa: F811
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    yield
    assert not problems


def at(page, workbench, place):  # noqa: F811
    page.goto(workbench)
    expect(page.get_by_role("link", name="second").first).to_be_visible()
    page.evaluate("(to) => { location.hash = to; }", f"#/{place}")


def test_fixes_go_from_one_project_to_another(page, workbench, two, tmp_path):  # noqa: F811
    first, second = two
    first.steps(
        "people",
        [
            {"op": "filter", "formula": "age > 20"},
            {"op": "derive", "name": "share", "formula": "round(income / age, 1)"},
        ],
    )

    def button(name):
        return page.get_by_role("button", name=name, exact=True)

    at(page, workbench, "first/data?table=people&view=clean")
    button("Saved…").first.click()
    expect(page.get_by_text("No fixes are saved yet.")).to_be_visible()
    button("Save the fixes of this table…").click()
    expect(page.get_by_text("fix 1: 20")).to_be_visible()  # a value that somebody typed
    page.get_by_label("Name", exact=True).fill("pay")
    page.get_by_label("Note").fill("pay by age")
    button("Save").click()
    expect(page.locator(".saved-list > li")).to_contain_text("pay by age")
    with page.expect_download() as got:
        page.get_by_role("dialog").get_by_role("button", name="More").click()
        button("Save as a file").click()
    got.value.save_as(tmp_path / "pay.json")

    at(page, workbench, "second/data?table=people&view=clean")
    button("Saved…").first.click()
    expect(page.locator(".saved-list > li")).to_contain_text("Not in people: income.")
    button("Use pay").click()
    expect(page.get_by_text("There is no income in people. Is it this one?")).to_be_visible()
    expect(page.get_by_label("income", exact=True)).to_have_value("Income 2024")
    expect(page.get_by_label("Rows after these fixes").locator("tbody tr")).to_have_count(5)
    button("Add to people").click()
    expect(page.get_by_text("Saved. 2 fixes from pay, version 1, are in people.").first).to_be_visible()
    assert second.frame("people")["share"].to_list() == first.frame("people")["share"].to_list()

    first.steps("people", [{"op": "derive", "name": "share", "formula": "round(income / age, 2)"}])
    first.save_for_all("fixes", "pay", table="people")
    page.reload()
    page.get_by_role("button", name=re.compile(r"^Changes \(")).click()
    expect(page.locator(".changes li").first).to_contain_text("from pay, version 1")
    button("Look at version 2 of pay").click()
    expect(page.get_by_text("It takes the place of the fixes")).to_be_visible()
    page.get_by_label("income", exact=True).select_option("Income 2024")
    button("Take this version").click()
    expect(page.locator(".changes ol > li")).to_have_count(1)
    assert second.frame("people")["share"].to_list() == first.frame("people")["share"].to_list()

    library.delete("fixes", "pay")
    button("Saved…").first.click()
    page.get_by_label("Choose a file").set_input_files(tmp_path / "pay.json")
    expect(page.get_by_role("heading", name="Add pay")).to_be_visible()
    button("Add").click()
    expect(page.locator(".saved-list > li")).to_contain_text("Version 3")  # numbers are never used twice
    page.get_by_role("dialog").get_by_role("button", name="More").click()
    button("Delete…").click()
    button("Delete").click()
    expect(page.get_by_text("No fixes are saved yet.")).to_be_visible()


def test_a_preparation_and_values_to_try_are_used_in_another_project(page, workbench, two):  # noqa: F811
    first, second = two

    def button(name):
        return page.get_by_role("button", name=name, exact=True)

    first.save_for_all("preparation", "calm", table="people", prep={"outliers": "far", "bins": 5})
    first.save_for_all(
        "search",
        "small",
        model="lightgbm",
        search={"trials": 2, "space": {"num_leaves": {"from": 4, "to": 9}, "prep.bins": [0, 3]}},
        params={"n_estimators": 15},
    )
    at(page, workbench, "second/model")
    take(page, "Model", "LightGBM - Gradient-boosted trees")
    page.get_by_text("Preparation", exact=True).click()
    button("Saved…").click()
    button("Use calm").click()
    expect(page.get_by_text("From calm, version 1.")).to_be_visible()
    expect(page.get_by_label("Extreme numbers")).to_have_value("far")
    page.get_by_label("Put numbers in groups").select_option("8")
    expect(page.get_by_text("From calm, version 1, with changes.")).to_be_visible()
    page.get_by_label("Put numbers in groups").select_option("5")
    expect(page.get_by_text("From calm, version 1.")).to_be_visible()

    page.locator("select").filter(has_text="Search for good ones").select_option("search")
    page.get_by_text("Where to look", exact=True).click()
    button("Saved…").first.click()
    button("Use small").click()
    expect(page.get_by_text("It also tries prep.bins (0, 3).")).to_be_visible()
    expect(page.get_by_label("Trials, at most")).to_have_value("2")
    button("Train").click()
    expect(page.get_by_role("heading", name="Score")).to_be_visible(timeout=60_000)
    run = training.get_run(second.store, training.list_runs(second.store)[-1]["id"])
    assert run["spec"]["prep_from"]["name"] == "calm"
    assert run["tuning"]["saved"] == library.stamp(library.get("search", "small"))
    assert run["tuning"]["space"]["lightgbm"] == {"num_leaves": {"from": 4, "to": 9}, "prep.bins": [0, 3]}


def test_saved_preparations_are_compared_in_one_run(page, workbench, two):  # noqa: F811
    _, second = two
    second.save_for_all("preparation", "calm", table="people", prep={"outliers": "far", "bins": 5})
    at(page, workbench, "second/model")
    take(page, "Model", "Logistic")
    page.get_by_text("Try other preparations too", exact=True).click()
    page.get_by_label("calm, version 1", exact=True).check()
    page.get_by_role("button", name="Train", exact=True).click()
    expect(page.get_by_role("heading", name="Score")).to_be_visible(timeout=60_000)
    run = training.get_run(second.store, training.list_runs(second.store)[-1]["id"])
    assert len(run["trials"]) == 2


def test_values_for_each_kind_of_model_are_kept_and_used(page, workbench, two):  # noqa: F811
    _, second = two

    def button(name):
        return page.get_by_role("button", name=name, exact=True)

    def leaves(end):
        return page.get_by_label(f"LightGBM - Gradient-boosted trees, Leaves per tree: {end}")

    def form():
        take(page, "Model", "Find the best model")
        page.get_by_text("Kinds of models", exact=True).click()
        page.get_by_text("LightGBM - Gradient-boosted trees", exact=True).last.click()

    given = {
        "search": {
            "trials": 3,
            "models": ["lightgbm", "logistic"],
            "space": {"lightgbm.num_leaves": {"from": 4, "to": 9}},
        },
        "params": {"class_weight": "balanced", "lightgbm.learning_rate": 0.2},
    }
    second.save_for_all("search", "few kinds", model="auto", **given)
    at(page, workbench, "second/model")
    form()
    leaves("to").fill("77")
    button("Saved…").first.click()
    button("Use few kinds").click()
    expect(page.get_by_text("From few kinds, version 1.")).to_be_visible()
    expect(leaves("to")).to_have_value("9")
    expect(page.get_by_label("LightGBM - Gradient-boosted trees, Size of a step: value")).to_have_value("0.2")
    expect(
        page.get_by_label("LightGBM - Gradient-boosted trees, Share of rows per tree", exact=True)
    ).to_have_value("usual")
    expect(page.get_by_label("How much outcomes count, for all of them")).to_have_value("balanced")
    expect(page.get_by_role("checkbox", name=re.compile("Random forest"))).not_to_be_checked()
    button("Train").click()
    expect(page.get_by_role("heading", name="Run 0001")).to_be_visible(timeout=60_000)
    run = training.get_run(second.store, training.list_runs(second.store)[-1]["id"])
    assert run["tuning"]["saved"] == library.stamp(library.get("search", "few kinds"))
    assert run["tuning"]["space"]["lightgbm"] == {"num_leaves": {"from": 4, "to": 9}}
    assert run["tuning"]["fixed"]["logistic"] == {"class_weight": "balanced"}
    assert run["tuning"]["fixed"]["lightgbm"]["learning_rate"] == 0.2
