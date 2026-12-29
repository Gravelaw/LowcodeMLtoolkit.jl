"""Which columns of a table can hold something of the target of a split, through every query, copy and combination that
lies between. Only so can its test rows be kept out of a table that calls the target otherwise. In doubt a column counts
as one that does: then the rows are looked for by the other columns, or a person is asked."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any

import duckdb

from . import data as tables
from . import portable as core
from . import sql as queries
from .project import Store

# Where a query takes every column without naming it: SELECT *, t.*, COLUMNS(...), UNPIVOT, or FROM alone; or where it
# goes by the place of a column or gives all of them other names.
_EVERY = re.compile(
    r"\bselect\s+(?:distinct\s+|all\s+)?\*|[,.]\s*\*|\bcolumns\s*\(|\bunpivot\b|\bpivot\b"
    r"|(?:^|\(|\bunion|\ball)\s*from\b|(?<!\w)#\d"
    r"|\b(?:from|join)\s+[\w.\"]+\s+(?:as\s+)?\w+\s*\(",
    re.IGNORECASE,
)
_ROWS = re.compile(r"\b(?:where|having|qualify|on|using)\b", re.IGNORECASE)


@dataclass
class Held:
    """What a table has of the target, by the names its columns have when a query reads them."""

    columns: set[str] = field(default_factory=set)
    every: set[str] = field(default_factory=set)  # all its columns
    changed: bool = False  # since it was read, so it can have had a column that is gone
    unknown: bool = False  # nobody can say what it was, or which column a name meant
    moved: bool = False  # values of the target can stand in other rows than their own
    stacked: bool = False  # these rows stand in it more than once, below each other
    mixed: bool = False  # and other rows too


def _made(source: dict) -> bool:
    """Made from other tables, not read from a file."""
    return any(k in source for k in ("inputs", "copied", "of_run", "origins"))


def in_prepared(meta: dict, targets: set[str]) -> set[str]:
    """The columns of a table that a model got which hold the target, or something that was worked out from it."""
    found = meta["source"].get("found", {})
    return {c for c in meta["types"] if targets & {c, *found.get(c, ())}}


class _Search:
    def __init__(self, store: Store, split: dict, targets: set[str], there: Callable | None):
        self.store, self.split, self.targets, self.there = store, split, targets, there
        self.known = store.manifest()["tables"]
        self.open: list[str] = []

    def before(self, meta: dict) -> dict[str, Held]:
        """The tables that this one was made from, with what they have of the target."""
        source, files = meta["source"], tables.origins(meta)
        copied = source.get("copied") or source.get("of_run")
        made_from = {**source.get("inputs", {}), **source.get("made_from", {})}
        if copied:
            made_from.setdefault(copied["table"], None)
        out = {}
        for name, was in made_from.items():
            if name not in self.known or name in self.open:
                out[name] = Held(unknown=True)
                continue
            there = tables.table_meta(self.store, name)
            changed = bool(was) and was != tables.fingerprint(self.store, name)
            shared = files.keys() & tables.origins(there).keys()
            if not shared:  # another table has this name now, or it never had anything of these files
                if changed or not was:
                    out[name] = Held(unknown=True)
                continue
            if all(self.split["id"] in files[sha] for sha in shared):
                continue  # its test rows were left out when it was read
            exact = copied and copied["table"] == name
            out[name] = self.of(name, there, copied["steps"] if exact else self.known[name]["steps"])
            out[name].changed = changed
            # Made again since: a query of the same name can give the same names to other columns.
            again = _made(there["source"]) and there["imported"] >= meta["imported"]
            out[name].unknown |= changed and (
                again or any(s["op"] in ("rename", "derive", "python") for s in self.known[name]["steps"])
            )
        return out

    def of(self, name: str, meta: dict, steps: list[dict]) -> Held:
        self.open.append(name)
        try:
            raw = self.raw(name, meta)
        finally:
            self.open.pop()
        held = after(raw, steps)
        if name == self.split["table"] or meta["id"] == self.split["snapshot"]:
            held.columns |= self.targets | after(raw, self.split["steps"]).columns
        return held

    def raw(self, name: str, meta: dict) -> Held:
        """The same by the names in its file, before any fix."""
        columns, source = set(meta["types"]), meta["source"]
        if "prepared" in source:  # its rows are found by their number
            found = self.there(name, meta) if self.there else in_prepared(meta, self.targets)
            return Held(found or set(), columns)
        made = _made(source)
        mine = not made and tables.origins(meta).keys() & self.split.get("origins", {}).keys()
        if meta["id"] == self.split["snapshot"] or mine:
            now = core.names_after(self.split["steps"], meta["types"])
            return Held({c for c in columns if {c, now.get(c, c)} & self.targets}, columns)
        if not made and self.there and (found := self.there(name, meta)):
            return Held(found, columns)
        return self.taken(meta) if made else Held(every=columns)

    def taken(self, meta: dict) -> Held:
        """What the recipe of a table takes from those before it."""
        columns, source = set(meta["types"]), meta["source"]
        before = self.before(meta)
        out = Held(
            every=columns,
            moved=any(h.moved for h in before.values()),
            stacked=any(h.stacked for h in before.values()),
            mixed=any(h.mixed for h in before.values()),
        )
        everything = replace(out, columns=set(columns))
        text = meta["options"].get("sql")
        if text and any(h.columns for h in before.values()):
            moves, parts, mixed = self.reads(text, before)
            out.stacked, out.mixed = out.stacked or parts > 1, out.mixed or mixed
            everything = replace(out, columns=set(columns))
        if not any(h.columns or h.unknown or h.changed for h in before.values()):
            # Only the files are known, not how it was made of them, such as the rows that differ between two tables.
            told = any(k in source for k in ("inputs", "copied", "of_run"))
            return out if told else everything
        if any(h.unknown for h in before.values()):
            return everything
        if copied := source.get("copied") or source.get("of_run"):
            held = before[copied["table"]].columns
            found = source.get("found", {})
            out.columns = {c for c in columns if held & {c, *found.get(c, ())}}
        elif made := source.get("made"):
            for column in columns:
                read = made.get(column, {}).get("from")
                if read is None or any(
                    c in before[t].columns or c not in {None, *before[t].every}
                    for t, c in read
                    if t in before
                ):
                    out.columns.add(column)
        elif not text:
            return everything
        else:
            out.columns = self.by_query(text, columns, before)
            out.moved |= bool(out.columns) and (moves or not any(h.columns for h in before.values()))
        return out

    def by_query(self, text: str, columns: set[str], before: dict[str, Held]) -> set[str]:
        names = set().union(*(h.columns for h in before.values()))
        rest = _without_left_out(names, text)
        named = _mentions(names, rest) or _EVERY.search(rest) or _whole_row(before, rest)
        if not named and not any(h.changed for h in before.values()):
            return set()
        rows = _ROWS.search(rest)
        if rows and _mentions(names, rest[rows.start() :]):
            return columns  # which rows are there tells something too
        low = {n.lower() for n in names}
        every = low | {c.lower() for h in before.values() for c in h.every}
        read = queries.columns_read(text, sorted(columns), every)
        return {c for c in columns if c not in read or read[c] & low}

    def reads(self, text: str, before: dict[str, Held]) -> tuple[bool, int, bool]:
        """Whether a query can put the target of one row beside the values of another: with a window function that
        reads it, or by reading these rows twice, unless both are matched by the id of a row. Then how many parts with
        these rows it puts below each other, and whether it puts others there too."""
        with duckdb.connect(":memory:") as parser:
            said = json.loads(parser.execute("SELECT json_serialize_sql(?::VARCHAR)", [text]).fetchone()[0])
        if said["error"]:
            return True, 1, False
        names = {n.lower() for h in before.values() for n in h.columns}
        roles = self.known.get(self.split["table"], {}).get("roles", {})  # none when the table was removed
        ids = {c.lower() for c, r in roles.items() if r == "id"}
        # Only in a table that no query made is the id surely that of the row.
        plain = {t.lower() for t in before if not _made(tables.table_meta(self.store, t)["source"])}
        files = {t: tables.origins(tables.table_meta(self.store, t)).keys() for t in before}
        held = set().union(*(files[t] for t, h in before.items() if h.columns))
        whole = {t.lower() for t in before if files[t] & held}  # a table with only other rows moves nothing

        def table(node: Any) -> str | None:
            return node["table_name"].lower() if node.get("type") == "BASE_TABLE" else None

        def by_id(join: dict) -> bool:
            if {table(join["left"]), table(join["right"])} - plain or join["ref_type"] != "REGULAR":
                return False
            condition = join.get("condition")
            parts = (
                condition["children"] if (condition or {}).get("type") == "CONJUNCTION_AND" else [condition]
            )
            pairs = [
                [side["column_names"] for side in (p["left"], p["right"])]
                for p in parts
                if p
                and p["type"] == "COMPARE_EQUAL"
                and p["left"]["class"] == p["right"]["class"] == "COLUMN_REF"
            ]
            using = {c.lower() for c in join.get("using_columns") or []}
            return bool(using & ids) or any(
                a[-1].lower() == b[-1].lower() and a[-1].lower() in ids and a[:-1] != b[:-1] for a, b in pairs
            )

        stacks: list[tuple[int, bool]] = []

        def reads(node: Any) -> bool:
            """Whether something in a window function is the target, or every column, or a whole row."""
            if isinstance(node, list):
                return any(map(reads, node))
            if not isinstance(node, dict):
                return False
            named = [c.lower() for c in node.get("column_names") or []]
            one = len(named) == 1 and named[0] in rows  # a whole row as one value
            return one or bool({*named} & names) or any(map(reads, node.values()))

        def times(node: Any, known: dict[str, int]) -> int:
            """How many times these rows are read for one row of the result. Parts of a UNION stand below each other."""
            if isinstance(node, list):
                return sum(times(n, known) for n in node)
            if not isinstance(node, dict):
                return 0
            if node.get("cte_map"):
                known = dict(known)
                for one in node["cte_map"]["map"]:
                    known[one["key"].lower()] = times(one["value"]["query_node"], known)
            if (name := table(node)) is not None:
                return known.get(name, 0)
            rest = [v for k, v in node.items() if k != "cte_map"]
            if node.get("type") == "SET_OPERATION_NODE":
                each = [times(n, known) for n in node["children"]]
                stacks.append((sum(map(bool, each)), not all(each)))
                return max(each)
            return sum(times(v, known) for v in rest) - (node.get("type") == "JOIN" and by_id(node))

        def inside(node: Any) -> list[dict]:
            nodes = node.values() if isinstance(node, dict) else node if isinstance(node, list) else []
            return ([node] if isinstance(node, dict) else []) + [n for item in nodes for n in inside(item)]

        query = said["statements"][0]["node"]
        parts = inside(query)
        rows = whole | {n["alias"].lower() for n in parts if n.get("ref_type") or table(n) if n.get("alias")}
        given = [n for n in parts if n.get("class") and n.get("alias")]
        while new := {n["alias"].lower() for n in given if reads(n)} - names:
            names |= new  # the target under a name that the query itself gives
        moves = any(n.get("class") == "WINDOW" and reads(n) for n in parts)
        moves |= times(query, dict.fromkeys(whole, 1)) > 1
        return moves, max((n for n, _ in stacks), default=1), any(mixed for _, mixed in stacks)


def after(held: Held, steps: list[dict]) -> Held:
    """What the fixes of a table make of it."""
    has, every = set(held.columns), set(held.every)
    for step in steps:
        if step["op"] == "python":
            has = set(every) if has else has
        elif step["op"] == "rename":
            has, every = ({step["names"].get(c, c) for c in names} for names in (has, every))
        elif step["op"] == "columns":
            has, every = (names - set(step.get("leave_out", [])) for names in (has, every))
        elif step["op"] == "derive":
            every.add(step["name"])
            if core.formula_columns(step["formula"]) & has:
                has.add(step["name"])
            else:
                has.discard(step["name"])
        elif (core.step_columns(step) or set()) & has:
            has |= core.changes(step) & every
    return replace(held, columns=has, every=every)


def _mentions(names: set[str], text: str) -> bool:
    return any(re.search(rf"(?<!\w){re.escape(n)}(?!\w)", text, re.IGNORECASE) for n in names)


def new_names(text: str) -> set[str] | None:
    """The names that a query gives to something else than the column of that name, in small letters. None where that
    cannot be told: when it cannot be read, names columns by a pattern, or puts parts with other columns in the same
    place below each other."""
    with duckdb.connect(":memory:") as parser:
        said = json.loads(parser.execute("SELECT json_serialize_sql(?::VARCHAR)", [text]).fetchone()[0])
    if said["error"]:
        return None
    found: set[str] = set()

    def places(node: dict) -> list:
        """What stands in each place of a part. A star stands for the columns of the tables that are read."""
        while node["type"] == "SET_OPERATION_NODE":
            node = node["children"][0]
        items = node.get("select_list")
        if items is None:
            return [node]
        out = [(i["alias"] or (i.get("column_names") or [str(i)])[-1]).lower() for i in items]
        stars = any(i["class"] == "STAR" for i in items)
        return [
            *(("*" if i["class"] == "STAR" else o) for i, o in zip(items, out, strict=True)),
            *([_without_places(node["from_table"])] if stars else []),
        ]

    def clear(node: Any) -> bool:
        if isinstance(node, list):
            return all([clear(n) for n in node])
        if not isinstance(node, dict):
            return True
        if name := node.get("alias") if node.get("class") else None:
            if node["class"] == "STAR":
                return False
            if (node.get("column_names") or [""])[-1].lower() != name.lower():
                found.add(name.lower())
        found.update(n.lower() for key in ("aliases", "column_name_alias") for n in node.get(key) or [])
        found.update(r["key"].lower() for r in node.get("replace_list") or [])
        found.update(r["value"].lower() for r in node.get("rename_list") or [])
        if node.get("type") == "SET_OPERATION_NODE" and node["setop_type"] != "UNION_BY_NAME":
            first, *others = map(places, node["children"])
            if any(other != first for other in others):
                return False
        return all([clear(n) for n in node.values()])

    return found if clear(said["statements"]) else None


def _without_places(node: Any) -> Any:
    """A part of a query without where it stands in the text."""
    if isinstance(node, list):
        return [_without_places(n) for n in node]
    if not isinstance(node, dict):
        return node
    return {k: _without_places(v) for k, v in node.items() if not k.startswith("query_location")}


def _whole_row(before: dict[str, Held], text: str) -> bool:
    """Whether a query takes a whole row as one value: `SELECT to_json(o) FROM orders o`."""
    called = {
        n
        for t in before
        for n in re.findall(rf'(?<!\w){re.escape(t)}"?\s+(?:as\s+)?"?(\w+)', text, re.IGNORECASE)
    }
    return any(
        re.search(
            rf'(?:\bselect|\bby|,|\w\()\s*"?{re.escape(t)}"?\s*(?:,|\)|\bas\b|\bfrom\b)', text, re.IGNORECASE
        )
        for t in {*before, *called}
    )


def _without_left_out(names: set[str], text: str) -> str:
    """The query without the columns that it only leaves out, and their star: SELECT * EXCLUDE (churn)."""
    for name in names:
        word = re.escape(name)
        for left_out in (
            rf'\bexclude\s*\([^)]*(?<!\w)"?{word}"?(?!\w)[^)]*\)',
            rf'\bexclude\s+"?{word}"?(?!\w)',
        ):
            text = re.sub(rf"(\w+\.)?\*\s*{left_out}", " ", text, flags=re.IGNORECASE)
    return text


def of_table(store: Store, split: dict, targets: set[str], table: str) -> Held:
    """What a table of the project holds of the target, by the names its columns have now."""
    steps = store.manifest()["tables"][table]["steps"]
    return _Search(store, split, targets, None).of(table, tables.table_meta(store, table), steps)


def uses(store: Store, meta: dict, split: dict, targets: set[str], there: Callable | None = None) -> Held:
    """What a table can hold of the target of a split, taken directly or through tables between.

    `there` says for another file what its target is called, when it holds test rows of the split too."""
    source = meta["source"]
    search = _Search(store, split, targets, there)
    if not any(k in source for k in ("inputs", "copied", "of_run", "origins")):
        shared = tables.origins(meta).keys() & split.get("origins", {}).keys()
        return search.raw("", meta) if shared else Held()
    return search.taken(meta)
