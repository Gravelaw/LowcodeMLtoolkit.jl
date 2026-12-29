"""Another program than ours asks the server for assistants: the MCP Inspector, at the version of `second-client`.

Once: `npm ci --ignore-scripts --prefix tests/second-client`. CI sets LOWCODEML_NEED_INSPECTOR, so there nothing is
skipped."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import people

import lowcodeml as lc
from lowcodeml import doors

HERE = Path(__file__).parent / "second-client"
INSPECTOR = HERE / "node_modules" / "@modelcontextprotocol" / "inspector"


@pytest.fixture
def ask(tmp_path):
    node = shutil.which("node")
    if (node is None or not INSPECTOR.is_dir()) and not os.environ.get("LOWCODEML_NEED_INSPECTOR"):
        pytest.skip(
            "needs Node.js and the MCP Inspector: npm ci --ignore-scripts --prefix tests/second-client"
        )
    start = json.loads((INSPECTOR / "package.json").read_text("utf-8"))["bin"]["mcp-inspector"]
    p = lc.create(tmp_path / "work" / "team", task="classification")
    people(300).write_csv(tmp_path / "people.csv")
    p.add(tmp_path / "people.csv")
    server = [sys.executable, "-P", "-m", "lowcodeml.cli", "mcp", str(tmp_path / "work")]

    def run(*args: str, options: tuple[str, ...] = ()) -> dict:
        done = subprocess.run(
            [node, str(INSPECTOR / start), "--cli", *server, *options, *args],
            capture_output=True,
            encoding="utf-8",
            timeout=120,
        )
        return json.loads(done.stdout.strip() or done.stderr)

    run.project = p
    return run


def test_it_lists_every_tool_and_calls_three(ask):
    tools = ask("--method", "tools/list")["tools"]
    assert {t["name"] for t in tools} == set(doors.TOOLS)
    call = ("--method", "tools/call", "--tool-name")
    found = ask(*call, "list_projects")
    assert "team" in found["content"][0]["text"]
    look = (*call, "profile_table", "--tool-arg", "project=team", "table=people")
    before = ask(*look)
    ask.project.assistants(people=["people"])
    found = ask(*look)
    assert not before.get("isError") and not found.get("isError")
    assert "income" not in before["content"][0]["text"], "nobody has said yet which columns name people"
    assert "income" in found["content"][0]["text"]
    found = ask(*call, "add_metric", "--tool-arg", "project=team", "name=costs", "kind=guess")
    assert found["isError"]


def test_it_sees_only_the_tools_that_are_offered(ask):
    options = ("--read-only", "--tools", "data")
    names = {t["name"] for t in ask("--method", "tools/list", options=options)["tools"]}
    assert "profile_table" in names and not names & doors.CHANGES
    assert {doors.TOOLS[n][0] for n in names} == {"projects", "data"}
    before = {f: f.read_bytes() for f in ask.project.store.path.rglob("*") if f.is_file()}
    refused = ask(
        *(
            "--method",
            "tools/call",
            "--tool-name",
            "create_project",
            "--tool-arg",
            "name=new",
            "task=regression",
        ),
        options=options,
    )
    assert refused["error"]["code"] == "tool_not_found"
    after = {f: f.read_bytes() for f in ask.project.store.path.rglob("*") if f.is_file()}
    assert {f.name for f in after if after[f] != before.get(f)} <= {"assistant.jsonl"}
