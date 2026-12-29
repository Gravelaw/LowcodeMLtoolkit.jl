"""Deleting a project on "Project settings", in a real browser."""

import os
import re

import pytest

import lowcodeml as lc

pytest.importorskip("playwright.sync_api")
from playwright.sync_api import expect
from test_ui import page, workbench  # noqa: F401


def test_deleting_a_project_on_its_settings(page, workbench, csv, tmp_path):  # noqa: F811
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
    p.save_file("people", "people.csv")
    (p.store.path / "steps.py").write_text("# mine\n")
    lc.create(home / "other")

    page.goto(workbench)
    page.get_by_role("link", name="demo").first.click()
    page.goto(page.url.split("#")[0] + "#/demo/data?view=sql")
    page.get_by_role("textbox").first.fill("SELECT 1 AS typed_and_never_run")
    page.goto(page.url.split("#")[0] + "#/other/data")
    expect(page.get_by_role("button", name="Project other")).to_be_visible()
    page.goto(page.url.split("#")[0] + "#/demo/data?view=sql")
    expect(page.get_by_role("textbox").first).to_have_value(
        re.compile("typed_and_never_run")
    )  # it is remembered
    page.goto(page.url.split("#")[0] + "#/demo/project")
    page.get_by_text("Delete this project", exact=True).click()
    commands = (
        "sudo systemctl disable --now ithax-ml-churn\nsudo rm /etc/systemd/system/ithax-ml-churn.service"
    )

    def with_a_service(route):
        way = {"text": "The model churn answers over HTTP on this computer.", "commands": commands}
        route.fulfill(json={**route.fetch().json(), "in_the_way": [way]})

    page.route("**/deletion", with_a_service)
    page.get_by_role("button", name="Delete this project…").click()
    first = page.get_by_role("dialog", name="Stop what uses demo first")
    expect(first.locator("pre")).to_have_text(commands)
    expect(first.get_by_role("button", name="Delete project")).to_have_count(0)
    if picture := os.environ.get("PICTURE"):
        page.screenshot(path=picture)
    page.unroute("**/deletion")
    first.get_by_role("button", name="Look again").click()
    asked = page.get_by_role("dialog", name="Delete demo?")
    expect(asked.get_by_role("button", name="Cancel")).to_be_focused()
    expect(asked).to_contain_text("1 table, 1 run, 1 model")
    expect(asked).to_contain_text("Ithax-ML did not make it: steps.py")
    expect(asked).to_contain_text("churn is live, in version 1")
    asked.get_by_role("button", name="Cancel").click()
    assert (p.store.path / "project.toml").is_file()

    page.get_by_role("button", name="Delete this project…").click()
    asked.get_by_role("button", name="Delete project").click()
    expect(asked).to_be_visible()  # nothing happens before the box is ticked
    asked.get_by_label("I understand what is lost").check()
    asked.get_by_label(re.compile("Keep the exports folder")).check()
    asked.get_by_role("button", name="Delete project").click()
    expect(page.get_by_role("heading", name="Projects", exact=True)).to_be_visible()
    expect(page.get_by_text("demo is deleted")).to_be_visible()
    expect(page.locator("#main").get_by_role("link", name="other")).to_be_visible()
    expect(page.locator("#main").get_by_role("link", name="demo")).to_have_count(0)
    assert sorted(f.name for f in p.store.path.iterdir()) == ["exports", "steps.py"]
    assert not problems

    # A new project of the same name does not find what was typed in the old one, and nothing asks about it.
    (p.store.path / "steps.py").unlink()
    (p.store.path / "exports" / "people.csv").unlink()
    for left in (p.store.path / "exports").iterdir():
        left.unlink()
    (p.store.path / "exports").rmdir()
    again = lc.create(home / "demo")
    again.add(csv)
    page.goto(page.url.split("#")[0] + "#/demo/data?view=sql")
    expect(page.get_by_role("textbox").first).to_be_visible()
    expect(page.locator("#main")).not_to_contain_text("typed_and_never_run")
    assert "typed_and_never_run" not in page.get_by_role("textbox").first.input_value()
