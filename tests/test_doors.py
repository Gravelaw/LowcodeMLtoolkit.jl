"""Everything the program can do is on one list, with the tool that does it for an assistant, or why there is none."""

import argparse
import inspect
from pathlib import Path

import pytest

from lowcodeml import actions, doors, gate, mcp_server
from lowcodeml.api import Workspace
from lowcodeml.cli import build_parser
from lowcodeml.mcp_server import Server

pytestmark = pytest.mark.anyio
GUIDE = Path(__file__).parents[1] / "docs" / "guide.md"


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


async def test_the_guide_lists_the_tools(tools):
    """To write it anew: print(doors.table(tools))."""
    assert doors.table(tools) in GUIDE.read_text("utf-8")
