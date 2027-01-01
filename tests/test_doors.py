"""Everything the program can do is on one list, with the tool that does it for an assistant, or why there is none."""

import argparse
import inspect

import pytest

from lowcodeml import actions, doors, gate, mcp_server, registry
from lowcodeml.api import Workspace
from lowcodeml.cli import build_parser
from lowcodeml.mcp_server import Server

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def tools(tmp_path):
    """Every tool of the server: whether it changes something, and whether it asks the person."""
    mcp = Server(Workspace(tmp_path)).mcp
    return {
        t.name: {
            "changes": not t.annotations.read_only_hint,
            "asks": "answer" in inspect.signature(mcp._tool_manager.get_tool(t.name).fn).parameters,
        }
        for t in await mcp.list_tools()
    }


def missing(names, listed: dict[str, str]) -> list[str]:
    """Names without an entry, and entries that lead to no tool and give no reason."""
    wrong = [n for n in names if n not in listed]
    return wrong + [n for n, door in listed.items() if door not in doors.TOOLS and door not in doors.WHY]


def commands() -> list[str]:
    [found] = [a for a in build_parser()._actions if isinstance(a, argparse._SubParsersAction)]
    return list(found.choices)


async def test_every_door_leads_to_a_tool_or_a_reason(tools):
    known = {**actions.IMMEDIATE, **actions.BACKGROUND}
    assert missing(known, doors.ACTIONS) == []
    assert set(doors.ACTIONS) == set(known)
    assert missing(commands(), doors.COMMANDS) == []
    assert set(doors.COMMANDS) == set(commands())
    assert set(doors.TOOLS) == set(tools)
    assert {t for t, traits in tools.items() if traits["changes"]} == doors.CHANGES
    assert {group for group, _ in doors.TOOLS.values()} == set(doors.GROUPS)


def test_a_new_action_without_an_entry_fails():
    assert missing({**actions.IMMEDIATE, "made_up": print}, doors.ACTIONS) == ["made_up"]


def test_the_gate_knows_only_tools_that_exist():
    named = {*gate.SHAPES, *gate.OF_VALUES, *gate.PLAIN, *gate.ROWS_OF, *mcp_server.NEXT}
    assert named - set(doors.TOOLS) == set()


async def test_a_connection_that_only_reads_changes_nothing(tmp_path):
    """Tools that change something are neither listed nor carried out, and only the record of the calls grows."""
    from conftest import people
    from mcp import Client

    import lowcodeml as lc

    p = lc.create(tmp_path / "work" / "team")
    people(200).write_csv(tmp_path / "people.csv")
    p.add(tmp_path / "people.csv")
    before = {f: f.read_bytes() for f in p.store.path.rglob("*") if f.is_file()}
    server = Server(Workspace(tmp_path / "work"), read_only=True, groups=["projects", "data", "report"])
    async with Client(server.mcp) as client:
        listed = {t.name for t in (await client.list_tools()).tools}
        answers = [
            await client.call_tool(tool, {"project": "team", **more})
            for tool, more in (
                ("profile_table", {"table": "people"}),
                ("split_data", {"table": "people"}),
                ("write_report", {"text": "Hello"}),
                ("overview", {"table": "people"}),
            )
        ]
    assert not listed & doors.CHANGES and {doors.TOOLS[t][0] for t in listed} == {
        "projects",
        "data",
        "report",
    }
    assert [bool(a.is_error) for a in answers] == [False, True, True, True]
    assert "only reads" in answers[2].content[0].text and "disk space" in server.mcp.instructions
    assert not listed & {"train_model", "tune_model", "compare_models"}
    after = {f: f.read_bytes() for f in p.store.path.rglob("*") if f.is_file()}
    changed = {f.relative_to(p.store.path) for f in after if after[f] != before.get(f)}
    # What it worked out is kept to be faster next time, and the overview was a job.
    assert {f.parts[0] for f in changed} <= {"assistant.jsonl", "data", "jobs"}, changed
    assert all(after.get(f) == content for f, content in before.items())


@pytest.mark.parametrize("command", ["promote", "rollback", "withdraw", "putback"])
def test_the_command_line_can_say_all_that_going_live_takes(command):
    """A door has to lead to the same thing with the same inputs: `promote` once had no way to say which version was
    live when somebody decided."""
    function = getattr(registry, {"putback": "put_back"}.get(command, command))
    takes = {name for name, p in inspect.signature(function).parameters.items() if p.kind is p.KEYWORD_ONLY}
    args = ["model", command, "churn@1", "--by", "Ann", "--reason", "x"]
    known = vars(build_parser().parse_args(args))
    assert takes <= known.keys()
