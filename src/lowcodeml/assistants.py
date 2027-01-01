"""AI assistants and a project: what they may receive, what they did, and how to connect one."""

from __future__ import annotations

import contextlib
import importlib.util
import json
import re
import sys
import uuid
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import polars as pl

from . import connections, counted, data, doors, extras, holds, report, typed
from .portable import ROW, PipelineError
from .project import Store, append_line, file_lock, now, read_lines, write_atomic
from .words import listed, plural

SEND = {"results": "Results only", "rows": "Results and rows"}
USUAL = "results"
SECTION = "assistants"  # in project.toml
KEEP, LEAST_KEPT, MOST_KEPT = 90, 30, 3650  # days
FILE = "assistant.jsonl"
GOES_TO = "What it receives goes to the company behind its language model."
LIMITS = (
    "If you ticked every column that names people, an assistant gets totals, averages and middle values, but no names "
    "and no rows. Two answers together, such as everybody and then everybody without one ward, can still show the "
    "number of one person. A table with a column for each person is not protected."
)
CANNOT = (
    "This prevents sending rows by accident. It does not stop an assistant that tries to work them out. For data that "
    "must not leave, close the columns or use no assistant."
)
DATABASES = (
    "An assistant can read the names and explanations of tables and columns in the databases that you connected, whatever "
    "you choose here. A table with a column for each person shows those names. It reads no rows there, and copies only "
    "after your yes."
)
CONNECTED = (
    "This choice, the questions before something is removed and the list of what was done hold only for a chat that is "
    "connected to ithax-ml. An assistant that may open files or run commands on this computer can go around all three. "
    "So look first whether the chat lists ithax-ml among its tools. In Claude Code, /mcp shows it."
)


# ---- the choice of the project


def settings(store: Store) -> dict:
    """What may be sent, the columns that are closed, how long the record is kept, and the smallest group, which is
    that of the report."""
    found = store.manifest().get(SECTION) or {}
    chosen = found.get("send") in SEND
    return {
        "send": found["send"] if chosen else USUAL,
        "chosen": chosen,
        "never": list(found.get("never") or []),
        "things": [f"{t}.{c}" for t in store.manifest()["tables"] for c in sorted(counted.things(store, t))],
        "people": [f"{t}.{c}" for t in store.manifest()["tables"] for c in sorted(counted.persons(store, t))],
        "keep_days": found.get("keep_days", KEEP),
        "smallest": holds.settings_of(report.words(store))["smallest"],
        "allowed": allowed(store),
    }


def choose(
    store: Store,
    send: str | None = None,
    never: list[str] | None = None,
    keep_days: int | None = None,
    allow: list[str] | None = None,
    things: list[str] | None = None,
    people: list[str] | None = None,
) -> dict:
    """Save what assistants may receive. Only a person can call this: no tool of the MCP server leads here. `allow`
    names the tables whose numbers may be sent although nobody can tell how many people are behind them. It holds for
    their rows as they are now. `people` names the columns that name people, each as `table.column`, and with it answers
    for those tables; the name of a table alone says that it has none. `things` names columns that stand for things, such
    as shops. An answer holds for that column of that table, and for copies and joins of it. Both add to what was said."""
    if send is not None and send not in SEND:
        raise PipelineError(f"send must be one of: {', '.join(SEND)}.", "usage")
    if keep_days is not None and (
        isinstance(keep_days, bool)
        or not isinstance(keep_days, int)
        or not LEAST_KEPT <= keep_days <= MOST_KEPT
    ):
        raise PipelineError(f"Keep the record from {LEAST_KEPT} to {MOST_KEPT:,} days.", "usage")
    before = settings(store)
    if never is not None:
        known = {c for name in store.manifest()["tables"] for c in data.table_types(store, name)}
        if wrong := [c for c in never if c not in known and c not in before["never"]]:
            raise PipelineError(f"No table has a column '{wrong[0]}'.", "column_missing")

    if allow is not None:
        for table in allow:
            store.table_entry(table)
        if wrong := [t for t in allow if t not in counted.unsure(store)]:
            raise PipelineError(f"The numbers of {listed(wrong)} are sent already.", "usage")

    if things or people:
        counted.answer(store, people or (), things or ())
        report.count_again(store)

    def change(manifest: dict) -> None:
        new = {
            "tables": None
            if allow is None
            else [manifest["tables"][t]["snapshot"] for t in dict.fromkeys(allow)],
            "send": send,
            "never": None if never is None else list(dict.fromkeys(never)),
            "keep_days": keep_days,
        }
        manifest[SECTION] = {
            **(manifest.get(SECTION) or {}),
            **{k: v for k, v in new.items() if v is not None},
        }

    store.update(change)
    after = settings(store)
    if before != after:
        store.audit(
            "choice for assistants changed",
            send=after["send"],
            never=after["never"],
            keep=after["keep_days"],
            allowed=after["allowed"],
            things=after["things"],
            people=after["people"],
        )
    return after


# ---- what an assistant did


def begin(store: Store, tool: str, app: str, names: dict[str, list[str]]) -> str:
    """Note a call before it runs. Two lines belong to each call, so that one cut off by a crash still shows."""
    key = uuid.uuid4().hex[:12]
    _write(
        store, {"id": key, "time": now(), "app": app, "tool": tool, **{k: v for k, v in names.items() if v}}
    )
    return key


def end(
    store: Store, key: str, result: str, *, rows: int = 0, masked: int = 0, made: dict | None = None
) -> None:
    """`result`: done, refused, declined, asked or error. `masked`: how many names of people were found in the answer
    at the last moment and not sent."""
    counts = {k: n for k, n in (("rows", rows), ("masked", masked)) if n}
    _write(store, {"id": key, "result": result, **counts, **(made or {})})


def _write(store: Store, entry: dict) -> None:
    path = store.path / FILE
    with file_lock(store.path / ".assistant.lock"):
        lines = read_lines(path)
        keep = (store.manifest().get(SECTION) or {}).get(
            "keep_days", KEEP
        )  # `settings` looks through all tables
        limit = (datetime.now(UTC) - timedelta(days=keep)).isoformat()
        if lines and json.loads(lines[0]).get("time", "") < limit:
            gone = {e["id"] for e in map(json.loads, lines) if e.get("time", limit) < limit}
            kept = [line for line in lines if json.loads(line)["id"] not in gone]
            write_atomic(path, "".join(f"{line}\n" for line in kept))
        append_line(path, entry)


def record(store: Store) -> list[dict]:
    """Every call, the oldest first, with its result."""
    calls: dict[str, dict] = {}
    for line in read_lines(store.path / FILE):
        with contextlib.suppress(ValueError):
            entry = json.loads(line)
            calls.setdefault(entry["id"], {"result": "cut off"}).update(entry)
    out: list[dict] = []
    for call in calls.values():
        if "tool" not in call:
            continue
        # A question to the person ends the call, and the same call comes back with the answer. By then it can also name
        # the table that it made.
        before = out[-1] if out else {}
        if (
            before.get("result") == "asked"
            and before["tool"] == call["tool"]
            and all({*before.get(k, ())} <= {*call.get(k, ())} for k in _NAMES)
        ):
            out.pop()
        out.append(call)
    return out


_NAMES = ("tables", "columns", "runs")
RESULTS = {
    "done": "",
    "refused": "Refused",
    "declined": "Not done, the person said no",
    "asked": "Waits for a yes",
    "error": "Did not work",
    "cut off": "Was cut off",
}


def said(call: dict) -> str:
    """A call in words: "Trained a model: people, run 0007." """
    did = doors.did(call["tool"])
    names = [*call.get("tables", []), *call.get("columns", []), *(f"run {r}" for r in call.get("runs", []))]
    about = f": {', '.join(names)}" if names else ""
    sent = f" {plural(call['rows'], 'row')} sent." if call.get("rows") else ""
    if n := call.get("masked"):
        sent += f" {plural(n, 'name')} or codes of people taken out at the last moment."
    if call["result"] == "done":
        return f"{did}{about}.{sent}"
    return f"{RESULTS.get(call['result'], call['result'])}: {did[0].lower()}{did[1:]}{about}."


def log(store: Store) -> list[dict]:
    """The record for a person, the oldest first: each call in words, and whether it can change something."""
    return [{**call, "said": said(call), "changes": call["tool"] in doors.CHANGES} for call in record(store)]


def overview(store: Store, folder: str | Path, roots: Iterable[str | Path] = (), last: int = 300) -> dict:
    """Everything about assistants and this project, for the page and the command line."""
    calls = log(store)
    return {
        **settings(store),
        "columns": sorted({c for t in store.manifest()["tables"] for c in data.table_types(store, t)}),
        "unsure": counted.unsure(store),
        "asks": (asks := waiting(store)),
        "question": counted.question(store, asks) if asks else None,
        "about": _about(store, asks),
        "total": len(calls),
        "calls": calls[-last:][::-1],
        "seen": {k: calls[-1][k] for k in ("app", "time")} if calls else None,
        "refused": any(c["result"] == "refused" for c in calls),
        "connect": connection(folder, roots),
        "groups": [{"key": k, "title": v, "tools": doors.count(k)} for k, v in doors.GROUPS.items()],
        "goes_to": GOES_TO,
        "cannot": CANNOT,
        "connected": CONNECTED,
        "limits": LIMITS,
        "databases": DATABASES if connections.names() else None,
    }


# ---- how to connect one


def installed() -> bool:
    return importlib.util.find_spec("mcp") is not None


def missing() -> str:
    return f"The part for AI assistants is not installed. {extras.how_to_install('mcp', 'mcp')}"


def connection(
    folder: str | Path,
    roots: Iterable[str | Path] = (),
    read_only: bool = False,
    tools: Iterable[str] | None = None,
) -> dict:
    """What to paste into an assistant's app. Full paths, because apps start programs from their own folder. With
    `read_only` or `tools`, the assistant gets fewer tools: see `doors.offered`."""
    args = ["-P", "-m", "lowcodeml.cli", "mcp", str(Path(folder).resolve())]
    for root in dict.fromkeys(Path(r).resolve() for r in roots):
        if root != Path(folder).resolve():
            args += ["--root", str(root)]
    args += ["--read-only"] if read_only else []
    args += ["--tools", ",".join(tools)] if tools else []
    config = {"mcpServers": {"ithax-ml": {"command": sys.executable, "args": args}}}
    command = " ".join(f'"{a}"' if re.search(r"[\s\\&()']", a) else a for a in [sys.executable, *args])
    return {
        "installed": installed(),
        "install": None if installed() else missing(),
        "code": f"claude mcp add --scope user ithax-ml -- {command}",
        "desktop": json.dumps(config, indent=2, ensure_ascii=False),
        "try": "Which projects do I have in Ithax-ML, and what is in them?",
        "steps": {
            "code": [
                "Copy this line, paste it into a terminal and press Enter. Once is enough.",
                "Start Claude Code with: claude",
                "Ask it something.",
            ],
            "desktop": [
                "In Claude Desktop, open Settings, Developer, Edit Config. Put this text into the file. If it lists other "
                "servers, add only the ithax-ml part.",
                "Save the file. Quit Claude Desktop and open it again.",
                "Ask it something.",
            ],
        },
    }


def allowed(store: Store) -> list[str]:
    """The tables without a column of people whose numbers a person allows to be sent."""
    return [t for t in counted.unsure(store) if not counted.is_unsure(store, t)]


def how_to_connect(
    folder: str | Path,
    roots: Iterable[str | Path] = (),
    read_only: bool = False,
    tools: Iterable[str] | None = None,
) -> str:
    """The steps of the page as text, for `ithax-ml mcp --setup`."""
    for place in (folder, *roots):
        if not Path(place).is_dir():  # the app would only say that the server does not start
            raise PipelineError(
                f"There is no folder {Path(place).absolute()}. Make it, or name the right one, and run this again.",
                "not_found",
            )
    how, lines = connection(folder, roots, read_only, tools), []
    if how["install"]:
        lines += [how["install"], ""]
    for name, title in (("code", "Claude Code"), ("desktop", "Claude Desktop, Cursor and most other apps")):
        first, *rest = how["steps"][name]
        lines += [title, f"1. {first}", "", how[name], "", *(f"{i}. {s}" for i, s in enumerate(rest, 2))]
        lines += [f"   For example: {how['try']}", ""]
    lines += [f"Results only: {LIMITS}", CONNECTED]
    lines.append(
        f"{GOES_TO} Projects send results only, no rows. To change that: ithax-ml assistants -p PROJECT"
    )
    if tools is None:
        lines.append(
            "An app that loads every tool at once chooses better among fewer, and some refuse more than 128. Then add "
            "--tools, such as --tools data,explore"
        )
    return "\n".join(lines)


def _about(store: Store, asks: dict[str, dict[str, bool]]) -> list[dict]:
    """For the page: each column of which a person says whether it names people, with a few of its values. What is open
    comes first."""
    out = []
    for table, columns in counted.named(store).items():
        lf, _ = data.scoped_scan(store, table)
        schema = {c: kind for c, kind in lf.collect_schema().items() if c != ROW}
        there = [c for c in columns if c in schema]
        looked = lf.select(pl.col(there)).head(1000).collect(engine="streaming") if there else None
        lines = [
            {
                "column": c,
                "people": columns[c],
                "values": [str(v) for v in looked[c].drop_nulls().unique(maintain_order=True).head(3)],
            }
            for c in sorted(there, key=lambda c: not columns[c])
        ]
        out.append(
            {
                "table": table,
                "open": table in asks,
                "columns": lines,
                "names": list(schema),
                "new": counted.new_names(store, table),
            }
        )
    return sorted(out, key=lambda one: not one["open"])


def waiting(store: Store) -> dict[str, dict[str, bool]]:
    """The tables of which a person has to say which columns name people, before their numbers are sent."""
    out: dict[str, dict[str, bool]] = {}
    for table in store.manifest()["tables"]:
        out |= counted.waits(store, table)
    return out


def open_question(store: Store) -> list[str]:
    """The tables of which a person has to say which columns name people, once an assistant has been in the project."""
    if settings(store)["send"] == "rows" or not (store.path / FILE).is_file():
        return []
    return [
        t
        for t in store.manifest()["tables"]
        if counted.is_imported(store, t) and counted.is_waiting(store, t)
    ]


def in_words(found: dict) -> str:
    """The choice of a project, for the command line."""
    lines = [f"An assistant receives: {SEND[found['send']]}. {GOES_TO}"]
    lines += [LIMITS, CONNECTED] if found["send"] == "results" else [CONNECTED]
    if found["databases"]:
        lines.append(found["databases"])
    if found["never"]:
        lines.append(f"Never sent, not even the name: {', '.join(found['never'])}.")
    if found["things"]:
        lines.append(
            f"Things and not people: {', '.join(found['things'])}. Their values are sent like any label."
        )
    if found["people"]:
        lines.append(f"People: {', '.join(found['people'])}. They are counted, and never named.")
    if found["question"]:
        lines += [f"Columns of {t['table']}: {', '.join(t['names'])}." for t in found["about"] if t["open"]]
        # Written for the assistant. Here the person reads it.
        said = found["question"].replace(" Ask the user, only they can answer.", " Only you can answer.")
        lines.append(
            said.replace("They answer once for all tables, under", "Answer once for all tables, under")
        )
    for one in (t for t in found["about"] if t["new"]):
        lines.append(
            f"New columns of {one['table']}: {', '.join(one['new'])}. An assistant gets their places, not their names. "
            f"If these are names and no data, confirm them: {typed.command(None, 'assistants', '--people', one['table'])}"
        )
    if held := [t for t in found["unsure"] if t not in found["allowed"]]:
        lines.append(
            f"No numbers are sent about {listed(held)}: nobody can tell how many people are behind them. "
            "If you allow it, its answers can show values of one person: "
            + typed.command(None, "assistants", "--allow", *found["allowed"], *held)
        )
    lines.append(f"Smallest group: {found['smallest']}, as in the report. {CANNOT}")
    seen = found["seen"]
    lines.append(f"Last seen: {seen['app']}, {seen['time']}" if seen else "Last seen: none yet")
    lines.append(f"What assistants did is kept for {found['keep_days']} days: ithax-ml log --assistant")
    return "\n".join(lines)


def names_in(store: Store, asked: Any) -> dict[str, list[str]]:
    """The tables, columns and runs that a call names. Nothing else of it is kept: it could hold a value."""
    tables = store.manifest()["tables"]
    columns = {c for t in tables for c in data.table_types(store, t)}
    words: list[str] = []

    def look(node: Any) -> None:
        if isinstance(node, str):
            words.append(node)
        elif isinstance(node, dict):
            for k, v in node.items():
                words.append(str(k))
                look(v)
        elif isinstance(node, list | tuple):
            for v in node:
                look(v)

    for value in (
        asked.values() if isinstance(asked, dict) else [asked]
    ):  # its keys are inputs of the tool, such as `name`
        look(value)
    runs = {p.name for p in (store.path / "runs").iterdir()} if (store.path / "runs").is_dir() else set()
    words = list(dict.fromkeys(words))
    return {
        "tables": [w for w in words if w in tables],
        "columns": [w for w in words if w in columns and w not in tables][:30],
        "runs": [w for w in words if w in runs],
    }
