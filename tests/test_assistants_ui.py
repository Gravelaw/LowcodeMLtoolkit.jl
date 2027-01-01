"""Project settings: connecting an assistant, choosing what it may receive, and reading what it did."""
# ruff: noqa: F811  (page is a fixture)

import json
from concurrent.futures import ThreadPoolExecutor

import anyio
import polars as pl
from conftest import people, until
from mcp import Client, StdioServerParameters
from playwright.sync_api import expect
from test_captions import faults
from test_ui import page, workbench  # noqa: F401

import lowcodeml as lc
from lowcodeml import assistants, connections, counted


def open_settings(page, workbench):
    page.goto(workbench)
    page.goto(f"{page.url.split('#')[0]}#/team/project")
    expect(page.get_by_role("heading", name="Work with an assistant")).to_be_visible()


def test_a_first_answer_from_the_copied_text(page, workbench, tmp_path):
    """What stands on the page is enough: an app starts the server with it and gets an answer."""
    p = lc.create(tmp_path / "projects" / "team")
    open_settings(page, workbench)
    expect(page.get_by_text("none yet")).to_be_visible()
    expect(page.get_by_text(assistants.LIMITS)).to_be_visible()
    expect(page.get_by_text(assistants.CONNECTED)).to_be_visible()
    copied = json.loads(page.get_by_label("Text to copy").inner_text())["mcpServers"]["ithax-ml"]

    async def first() -> str:
        async with Client(StdioServerParameters(**copied)) as client:
            await client.call_tool("describe_project", {"project": "team"})
            return (await client.call_tool("list_projects", {})).content[0].text

    with ThreadPoolExecutor(1) as other:  # the browser already runs a loop in this thread
        assert '"project":"team"' in other.submit(anyio.run, first).result()
    page.reload()
    expect(page.get_by_text("Read what is in the project.")).to_be_visible()
    page.get_by_label("Which app?").select_option("code")
    line = page.get_by_label("Command to copy").inner_text()
    assert line.startswith("claude mcp add --scope user ithax-ml -- ")
    assert line in assistants.how_to_connect(p.store.path.parent)
    for told in (assistants.how_to_connect(p.store.path.parent), assistants.in_words(p.assistants())):
        assert assistants.LIMITS in told and assistants.CONNECTED in told


def test_the_page_says_what_can_be_read_in_a_database(page, workbench, tmp_path, monkeypatch):
    p = lc.create(tmp_path / "projects" / "team")
    open_settings(page, workbench)
    expect(page.get_by_text(assistants.DATABASES)).to_be_hidden()
    connections.save({"name": "shop", "kind": "clickhouse", "address": "db.test", "user": "reader"}, None)
    page.reload()
    expect(page.get_by_text(assistants.DATABASES)).to_be_visible()
    assert assistants.DATABASES in assistants.in_words(p.assistants())


def test_a_person_says_which_columns_name_people(page, workbench, tmp_path):
    """All tables that nobody answered for, with one button. What was said can be changed later."""
    rows = [
        {"Werkster": f"{'abcd'[i % 4]}{i % 14:03}", "line": "xy"[i % 2], "pay": 9.5 + i} for i in range(280)
    ]
    pl.DataFrame(rows).write_csv(tmp_path / "staff.csv")
    pl.DataFrame({"shop": [f"s{i % 9}" for i in range(90)]}).write_csv(tmp_path / "shops.csv")
    pl.DataFrame({"width": [i / 7 for i in range(90)]}).write_csv(tmp_path / "sizes.csv")
    p = lc.create(tmp_path / "projects" / "team")
    for name in ("staff", "shops", "sizes"):
        p.add(tmp_path / f"{name}.csv", name)
    asked = page.get_by_text("Which columns identify people in staff, shops, sizes?")
    page.goto(workbench)
    page.goto(f"{page.url.split('#')[0]}#/team/data")
    expect(page.get_by_role("heading", name="staff").first).to_be_visible()
    expect(asked).to_have_count(0)  # nobody needs to say it before an assistant was here
    assistants.end(p.store, assistants.begin(p.store, "describe_project", "Claude", {}), "done")
    page.reload()
    expect(asked).to_be_visible()
    assert faults(page, '"#main"') == []
    page.get_by_role("link", name="Answer…").click()
    expect(page.get_by_role("heading", name="Work with an assistant")).to_be_visible()
    assert asked.bounding_box()["y"] < 720, "in sight without scrolling"
    expect(asked).to_be_visible()
    expect(page.get_by_text("sizes has no column that could identify people.")).to_be_visible()
    staff, shops = (page.get_by_role("group", name=n, exact=True) for n in ("staff", "shops"))
    expect(staff.get_by_role("checkbox", name="Werkster, such as a000, b001, c002")).to_be_checked()
    expect(staff.get_by_role("checkbox", name="line")).not_to_be_checked()
    expect(shops.get_by_role("checkbox", name="shop")).not_to_be_checked()
    expect(staff.get_by_role("checkbox", name="pay")).to_have_count(0)
    assert "--people staff.Werkster shops sizes" in assistants.in_words(p.assistants())
    assert faults(page, '"#main"') == []
    page.get_by_role("button", name="Save the choice").click()
    expect(page.get_by_text("Saved. It holds from the next question on.")).to_be_visible()
    expect(asked).to_have_count(0)
    found = p.assistants()
    assert (found["asks"], found["people"], found["things"]) == ({}, ["staff.Werkster"], [])
    assert counted.people(p.store, "staff") == ["Werkster"]

    page.get_by_text("Columns that identify people").click()
    none = page.get_by_text("None ticked in staff: rows are counted there, not people.")
    expect(none).to_have_count(0)
    assert faults(page, '"#main"') == []
    staff.get_by_role("checkbox", name="Werkster").uncheck()
    expect(none).to_be_visible()
    shops.get_by_role("checkbox", name="shop").check()
    page.get_by_role("button", name="Save the choice").click()
    until(lambda: p.assistants()["people"] == ["shops.shop"])
    assert p.assistants()["things"] == ["staff.Werkster"]
    log = page.get_by_role("grid", name="Audit log")
    expect(log).to_contain_text("Identify people: shops.shop; No longer identify people: staff.Werkster")
    expect(page.get_by_text("Log is unbroken")).to_be_visible()
    expect(log.get_by_role("button", name="Copy the check sum").first).to_be_visible()

    # A newer file brings a column. Its name is confirmed with the next save, and the answers stay.
    pl.DataFrame([{**r, "extra": r["pay"] / 7} for r in rows]).write_csv(tmp_path / "staff.csv")
    p.add(tmp_path / "staff.csv", "staff")
    page.reload()
    new = page.get_by_text("New columns of staff: extra.")
    expect(new).to_be_visible()
    assert faults(page, '"#main"') == []
    page.get_by_role("button", name="Save the choice").click()
    expect(new).to_have_count(0)
    found = p.assistants()
    assert (found["people"], found["things"]) == (["shops.shop"], ["staff.Werkster"])
    assert not counted.new_names(p.store, "staff")


def test_the_choice_and_the_record(page, workbench, tmp_path):
    people(50).write_csv(tmp_path / "people.csv")
    p = lc.create(tmp_path / "projects" / "team")
    p.add(tmp_path / "people.csv", "people")
    for tool, result in (("query", "refused"), ("save_query", "done")):
        assistants.end(p.store, assistants.begin(p.store, tool, "Claude", {"tables": ["people"]}), result)
    open_settings(page, workbench)
    expect(page.get_by_text("One asked for rows and was refused")).to_be_visible()
    expect(page.get_by_text("Refused: asked with SQL: people.")).to_be_visible()
    page.get_by_label("Show", exact=True).select_option("changes")
    expect(page.get_by_text("Refused: asked with SQL: people.")).to_have_count(0)
    expect(page.get_by_text("Saved a query as a table: people.")).to_be_visible()
    assert faults(page, '"#main"') == []
    expect(page.get_by_text(assistants.LIMITS)).to_be_visible()
    page.get_by_role("radio", name="Results and rows").check()
    expect(page.get_by_text(assistants.LIMITS)).to_be_hidden()  # they are those of the other choice
    page.get_by_text("More choices").click()
    page.get_by_role("checkbox", name="income").check()
    page.get_by_role("button", name="Save the choice").click()
    expect(page.get_by_text("More choices: 1 column never sent")).to_be_visible()
    expect(page.get_by_text("One asked for rows and was refused")).to_have_count(0)
    found = p.assistants()
    assert (found["send"], found["never"], found["chosen"]) == ("rows", ["income"], True)
    page.get_by_role("link", name="Open people").first.click()
    expect(page.get_by_role("heading", name="people")).to_be_visible()
