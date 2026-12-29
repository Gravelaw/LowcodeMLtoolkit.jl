"""The Report page: writing between the results, choosing between old and new, and what "More" holds."""
# ruff: noqa: F811  (page is a fixture)

import json
import re

import pytest
from conftest import people
from playwright.sync_api import expect
from test_captions import faults
from test_ui import page, workbench  # noqa: F401

import lowcodeml as lc
from lowcodeml import library, report

SLOW = 60_000


@pytest.fixture
def team(tmp_path):
    p = lc.create(tmp_path / "projects" / "team")
    people(300).write_csv(tmp_path / "people.csv")
    p.add(tmp_path / "people.csv")
    p.add_to_report("Income by city", "compare_groups", table="people", value="income", group="city")
    p.add_to_report("Cities", "summarize", table="people", by=["city"], value="income", how="mean")
    return p


def open_page(page, workbench, name="report"):
    page.goto(workbench)
    page.wait_for_url(
        lambda now: "token=" not in now
    )  # in a tab with the app, the address loads the page again
    page.goto(f"{page.url.split('#')[0]}#/team/{name}")
    page.wait_for_load_state("networkidle")


def more(page, name):
    page.locator(".head").get_by_role("button", name="More").click()
    page.get_by_role("button", name=name).click()


def test_a_heading_and_a_text_with_a_number(page, workbench, team):
    open_page(page, workbench)
    page.get_by_role("button", name="Add at the beginning").click()
    page.get_by_role("button", name="Heading", exact=True).click()
    page.get_by_label("Heading", exact=True).fill("What we <b>found</b>")
    page.get_by_role("button", name="Add", exact=True).click()
    chapter = page.get_by_role("heading", name="What we <b>found</b>")
    expect(chapter).to_be_visible()
    size = "(e) => parseFloat(getComputedStyle(e).fontSize)"
    assert chapter.evaluate(size) > page.get_by_role("heading", name="Cities").evaluate(size)

    page.get_by_role("button", name="Add after Cities").click()
    page.get_by_role("button", name="Text", exact=True).click()
    box = page.get_by_label("Text", exact=True)
    box.fill("The chance is ")
    page.get_by_role("button", name="Insert number").click()
    page.get_by_label("Find").fill("income p")
    page.get_by_role("dialog").get_by_role("button", name=re.compile(r"^p ")).first.click()
    assert re.search(r"\{(1: )?p\}", box.input_value())
    page.get_by_role("button", name="Add", exact=True).click()
    said = team.report().numbers()["1"]["p"]
    expect(page.locator(".written")).to_contain_text(said)
    assert faults(page, "'main'") == []

    page.get_by_role("button", name=re.compile("^Move The chance is .* up$")).click()
    expect(page.locator("section h2, .written").nth(2)).to_contain_text("The chance is")
    page.get_by_role("button", name=re.compile("^Remove The chance is")).click()
    expect(page.locator(".written")).to_have_count(0)
    page.get_by_role("button", name="Undo").click()
    expect(page.locator(".written")).to_have_count(1)


def test_the_new_result_beside_the_old_one(page, workbench, team, tmp_path):
    open_page(page, workbench, "explore?q=chart&table=people")
    page.get_by_role("button", name="Add to report").first.click()
    expect(page.get_by_text("Added to the report.")).to_be_visible()
    team.report().text("The chance is {1: p}.")
    people(420, seed=8).write_csv(tmp_path / "people.csv")
    team.add(tmp_path / "people.csv", name="people")
    before = team.report().numbers()["1"]["p"]

    open_page(page, workbench)
    page.get_by_role("button", name="Update all 3").click()
    expect(page.get_by_role("group", name="New result for Cities")).to_be_visible(timeout=SLOW)
    expect(page.locator(".written")).to_contain_text(before)
    beside = page.get_by_role("group", name="New result for Income by city")
    expect(beside).to_contain_text(", was ")
    assert faults(page, "'main'") == []
    page.get_by_role("button", name="Keep the old one: Cities").click()
    expect(page.get_by_role("group", name="New result for Cities")).to_have_count(0)
    page.get_by_role("button", name="Take all new ones").click()
    now = page.locator(".written")
    expect(now).not_to_contain_text(before)
    first, second, chart = report.findings(team.store)
    assert first["updated"] and "updated" not in second
    assert chart["updated"] and "420" in chart["scope"] and "<svg" in chart["image"]


def test_what_more_holds(page, workbench, team, tmp_path):
    open_page(page, workbench)
    page.get_by_role("button", name="Save as HTML").click()
    with page.expect_download() as file:
        page.get_by_role("button", name="Save the file").click()
    saved = file.value.path().read_text("utf-8")
    assert "Income by city" in saved and "How this was done" in saved
    more(page, "Saved files")
    with page.expect_download() as again:
        page.get_by_role("button", name="Download file 1").click()
    assert again.value.path().read_text("utf-8") == saved
    page.get_by_role("button", name="Close", exact=True).click()

    page.get_by_role("button", name="Change how this was done").click()
    page.get_by_label("How the rows were collected").fill("By phone")
    page.get_by_role("button", name="Save", exact=True).click()
    expect(page.get_by_text("How the rows were collected: By phone")).to_be_visible()

    more(page, "Copy this report")
    page.get_by_role("dialog").get_by_label("Title").fill("For the board")
    page.get_by_role("button", name="Copy", exact=True).click()
    which = page.locator(".head").get_by_label("Report")
    # With one report there is nothing to choose, so once this shows the copy is on the disk.
    expect(which).to_be_visible()
    expect(which).to_have_value(team.report()["reports"][1]["id"])
    expect(page.get_by_role("heading", name="Cities")).to_be_visible()
    more(page, "Delete this report")
    page.get_by_role("button", name="Delete it").click()
    expect(which).to_have_count(0)

    more(page, "Folder to repeat it")
    expect(page.get_by_role("dialog", name="Folder to repeat it")).to_contain_text(
        "ithax-ml repeat", timeout=SLOW
    )


def test_a_result_is_copied_for_word(page, workbench, team):
    page.context.grant_permissions(["clipboard-read", "clipboard-write"])
    open_page(page, workbench)
    part = page.locator("section").filter(has=page.get_by_role("heading", name="Cities"))
    part.get_by_role("button", name="More").click()
    part.get_by_role("button", name="Copy for Word").click()
    expect(page.get_by_text(re.compile("^Copied: the sentence"))).to_be_visible()
    html = page.evaluate(
        "navigator.clipboard.read().then(async ([one]) => (await one.getType('text/html')).text())"
    )
    assert "<table" in html and "Oslo" in html and 'src="data:image/png;base64,' in html


def test_an_assistant_can_get_fewer_tools(page, workbench, team):
    open_page(page, workbench, "project")
    page.get_by_text("Give it fewer tools").click()
    page.get_by_role("checkbox", name=re.compile("^It may only read")).check()
    page.get_by_role("checkbox", name=re.compile(r"^Models \(")).uncheck()
    text = page.get_by_label("Text to copy")
    expect(text).to_contain_text("projects,data,explore,deploy,report")
    args = json.loads(text.inner_text())["mcpServers"]["ithax-ml"]["args"]
    assert "--read-only" in args and args[args.index("--tools") + 1] == "projects,data,explore,deploy,report"


def test_a_report_goes_to_another_project_as_a_pattern(page, workbench, team, tmp_path):
    own = team.report()
    own.heading("Pay")
    own.heading("Oslo in 2024")
    page.goto(workbench)
    page.goto(f"{page.url.split('#')[0]}#/team/explore?table=people&q=chart")
    page.get_by_role("button", name="Add to report").first.click()
    expect(page.get_by_text("Added to the report")).to_be_visible()
    team.add_to_report("Oslo", "summarize", table="people", by=["city"], where="city == 'Oslo'")
    second = lc.create(tmp_path / "projects" / "second")
    people(200, seed=5).write_csv(tmp_path / "staff.csv")
    second.add(tmp_path / "staff.csv", name="staff")
    second.add(tmp_path / "people.csv", name="fewer")

    open_page(page, workbench)
    more(page, "Patterns for all projects")
    box = page.get_by_role("dialog")
    box.get_by_role("button", name="Save this report as a pattern…").click()
    expect(box).to_contain_text("Result: Oslo")
    expect(box).to_contain_text("Asks about people.")
    texts = box.get_by_role("group", name="Titles and texts to save")
    expect(texts.get_by_role("checkbox", name="Heading: Pay")).to_be_checked()
    expect(texts.get_by_role("checkbox", name="Heading: Oslo in 2024")).not_to_be_checked()
    title = texts.get_by_role("checkbox", name="Title of a result: Oslo")
    expect(title).not_to_be_checked()
    title.check()
    expect(box).to_contain_text("Oslo: Oslo")
    assert not faults(page)
    box.get_by_label("Name").fill("monthly pay")
    box.get_by_role("button", name="Save", exact=True).click()
    expect(box.get_by_role("button", name="Use monthly pay")).to_be_visible()

    page.goto(f"{page.url.split('#')[0]}#/second/report")
    expect(page.get_by_role("button", name="Project second")).to_be_visible()
    page.wait_for_load_state("networkidle")
    more(page, "Patterns for all projects")
    page.get_by_role("button", name="Use monthly pay").click()
    box = page.get_by_role("dialog", name="New report from monthly pay")
    expect(box).to_be_visible()
    assert not faults(page)
    box.get_by_label("Table in place of people").select_option("staff")
    box.get_by_role("button", name="Make the report").click()
    expect(page.get_by_role("heading", name="Income by city")).to_be_visible(timeout=SLOW)
    expect(page.locator("main svg[role=img]").first).to_be_visible()
    kept = report.findings(second.store)
    assert [f["title"] for f in kept][:2] == ["Income by city", "Cities"] and kept[-1]["title"] == "Oslo"
    assert [e["text"] for e in second.report()["entries"] if "text" in e] == ["Pay"]
    drawn = kept[2]
    assert drawn["image"] and drawn["chart"] and drawn["table"] == "staff" and "drawing" not in drawn
    assert "team" not in library.as_file("report", "monthly pay")["text"]
