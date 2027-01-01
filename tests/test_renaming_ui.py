"""Renaming a project from its menu, in a real browser."""

import os
import re

import pytest

import lowcodeml as lc

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import expect
from test_ui import page, workbench  # noqa: F401


def test_renaming_a_project_from_its_menu(page, workbench, csv, tmp_path):  # noqa: F811
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    home = tmp_path / "projects"
    p = lc.create(home / "demo", task="classification")
    p.add(csv)
    p.roles("people", left="target", id="id", branch="ignore", day="ignore")
    p.split("people")
    p.train("logistic")
    p.register(1, "churn", meant_for="tests", not_meant_for="use", contact="nobody")
    p.promote("churn", 1, by="Ada", reason="test", waive=True)
    lc.create(home / "other")

    page.goto(workbench)
    page.get_by_role("link", name="demo").first.click()
    page.goto(page.url.split("#")[0] + "#/demo/data?view=sql")
    page.get_by_role("textbox").first.fill("SELECT 1 AS typed_and_never_run")
    page.get_by_role("button", name="Project demo").click()
    page.get_by_role("button", name="Rename this project…").click()
    asked = page.get_by_role("dialog", name="Rename demo")
    name = asked.get_by_label("Name")
    expect(name).to_be_focused()
    expect(name).to_have_value("demo")
    expect(asked).to_contain_text("churn is live, in version 1")
    if picture := os.environ.get("PICTURE"):
        page.screenshot(path=picture)
    name.fill("other")
    name.press("Enter")
    expect(asked).to_contain_text("already something called other")
    assert problems and all("409" in p for p in problems)  # the browser notes the refusal
    problems.clear()
    name.fill("shop 2025")
    asked.get_by_role("button", name="Rename").click()
    expect(page.get_by_role("button", name="Project shop 2025")).to_be_visible()
    expect(page.get_by_text("demo is now shop 2025.")).to_be_visible()
    expect(page).to_have_url(re.compile(r"#/shop%202025/data\?view=sql"))
    expect(page.get_by_role("textbox").first).to_have_value(
        re.compile("typed_and_never_run")
    )  # it goes along
    assert not problems and not (home / "demo").exists()

    page.goto(page.url.split("#")[0] + "#/shop%202025/project")
    expect(page.get_by_role("button", name="Rename…", exact=True)).to_be_visible()
    expect(page.get_by_role("gridcell", name="Project renamed")).to_be_visible()
