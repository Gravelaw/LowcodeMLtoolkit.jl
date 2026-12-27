"""Project settings: connecting an assistant, choosing what it may receive, and reading what it did."""
# ruff: noqa: F811  (page is a fixture)

import json
from concurrent.futures import ThreadPoolExecutor

import anyio
from conftest import people
from mcp import Client, StdioServerParameters
from playwright.sync_api import expect
from test_captions import faults
from test_ui import page, workbench  # noqa: F401

import lowcodeml as lc
from lowcodeml import assistants


def open_settings(page, workbench):
    page.goto(workbench)
    page.goto(f"{page.url.split('#')[0]}#/team/project")
    expect(page.get_by_role("heading", name="Work with an assistant")).to_be_visible()


def test_a_first_answer_from_the_copied_text(page, workbench, tmp_path):
    """What stands on the page is enough: an app starts the server with it and gets an answer."""
    p = lc.create(tmp_path / "projects" / "team")
    open_settings(page, workbench)
    expect(page.get_by_text("none yet")).to_be_visible()
    expect(page.get_by_text(assistants.TESTED)).to_be_visible()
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
        assert assistants.TESTED in told


def test_a_person_says_that_a_column_stands_for_things(page, workbench, tmp_path):
    people(50).write_csv(tmp_path / "people.csv")
    p = lc.create(tmp_path / "projects" / "team")
    p.add(tmp_path / "people.csv", "people")
    p.roles("people", age="group")
    open_settings(page, workbench)
    group = page.get_by_role("group", name="Columns that stand for things, not people")
    group.get_by_role("checkbox", name="age").check()
    assert faults(page, '"#main"') == []
    page.get_by_role("button", name="Save the choice").click()
    expect(page.get_by_text("Saved. It holds from the next question on.")).to_be_visible()
    assert p.assistants()["things"] == ["people.age"]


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
    page.get_by_role("radio", name="Results and rows").check()
    page.get_by_text("More choices").click()
    page.get_by_role("checkbox", name="income").check()
    page.get_by_role("button", name="Save the choice").click()
    expect(page.get_by_text("More choices: 1 column never sent")).to_be_visible()
    expect(page.get_by_text("One asked for rows and was refused")).to_have_count(0)
    found = p.assistants()
    assert (found["send"], found["never"], found["chosen"]) == ("rows", ["income"], True)
    page.get_by_role("link", name="Open people").first.click()
    expect(page.get_by_role("heading", name="people")).to_be_visible()
