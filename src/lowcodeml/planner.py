"""Takes a query over several places apart: which columns and rows each table of a database has to send.

The query is read as DuckDB reads it, never as text. Every mention of a table becomes a part of its own, with the columns
that the query names and the conditions that the server may check. DuckDB then runs the whole query over the parts, with
all its conditions. So too many rows are harmless, and too few are a wrong answer: a condition is only sent when it has
one of the shapes below, and stands where leaving rows out early can change nothing. When in doubt, less is sent.

Nothing here connects or knows a project. `across.py` does the rest.
"""

from __future__ import annotations

import functools
import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import duckdb

from .portable import PipelineError

OWN = {"main", "memory", "temp", "system", "information_schema", "pg_catalog"}  # places inside DuckDB itself
_FLIP = {"=": "=", "!=": "!=", "<": ">", ">": "<", "<=": ">=", ">=": "<="}
_COMPARED = {
    "COMPARE_EQUAL": "=",
    "COMPARE_NOTEQUAL": "!=",
    "COMPARE_LESSTHAN": "<",
    "COMPARE_GREATERTHAN": ">",
    "COMPARE_LESSTHANOREQUALTO": "<=",
    "COMPARE_GREATERTHANOREQUALTO": ">=",
}
_TIMES = {
    *("now", "get_current_timestamp", "transaction_timestamp", "today", "current_date", "current_timestamp"),
    *("current_localtimestamp", "localtimestamp"),
}
# What a fixed value may be calculated with. All of these give the same answer each time.
_FIXED = _TIMES | {
    *("+", "-", "*", "date_trunc", "datetrunc", "make_date", "make_timestamp", "last_day", "trunc"),
    *("to_years", "to_months", "to_weeks", "to_days", "to_hours", "to_minutes", "to_seconds"),
}
_FILTERING = {"INNER", "LEFT", "RIGHT", "OUTER", "SEMI", "ANTI"}


@dataclass
class Column:
    """A column of a table in a database, as it is called here."""

    target: str  # as `sources.Rule.target`
    size: tuple[int, int] | None = None  # digits and decimals, where the server knows them


@dataclass
class Table:
    columns: dict[str, Column]

    def __post_init__(self) -> None:
        self.spelled = {c.lower(): c for c in self.columns}


@dataclass
class Part:
    """What one mention of a table needs. `where` has the form of `sources.checked`, with the names of here."""

    table: str
    path: tuple[str, ...] = ()  # the same as the query names it
    columns: list[str] = field(default_factory=list)
    where: list[dict] = field(default_factory=list)
    kept_here: list[str] = field(default_factory=list)  # conditions on this table alone that are not sent
    limit: int | None = None  # these many rows are enough, whichever they are


# ---- DuckDB as a reader


@functools.cache
def _reader() -> duckdb.DuckDBPyConnection:
    connection = duckdb.connect(":memory:")
    connection.execute("SET enable_external_access = false")
    connection.execute("SET timezone = 'UTC'")
    return connection


def read(sql: str) -> dict:
    """The query as a tree, with `error` when it cannot be read."""
    with _reader().cursor() as c:
        return json.loads(c.execute("SELECT json_serialize_sql(?::VARCHAR)", [sql]).fetchall()[0][0])


def written(tree: dict) -> str:
    with _reader().cursor() as c:
        return c.execute("SELECT json_deserialize_sql(?::JSON)", [json.dumps(tree)]).fetchall()[0][0]


def _alone(node: dict) -> dict:
    """An expression as a query of its own."""
    tree = read("SELECT 1")
    tree["statements"][0]["node"]["select_list"] = [node | {"alias": ""}]
    return tree


def _shown(node: dict) -> str:
    text = written(_alone(node)).removeprefix("SELECT ").rstrip("; \n")
    return text[1:-1] if text.startswith("(") and text.endswith(")") and _closes_last(text) else text


def _closes_last(text: str) -> bool:
    depth = 0
    for i, c in enumerate(re.sub(r"'[^']*'|\"[^\"]*\"", lambda m: "x" * len(m[0]), text)):
        depth += (c == "(") - (c == ")")
        if depth == 0:
            return i == len(text) - 1
    return False


@functools.cache
def _one_row_each() -> frozenset[str]:
    """Functions that give one value for one row."""
    with _reader().cursor() as c:
        kinds: dict[str, set[str]] = {}
        for name, kind in c.execute("SELECT function_name, function_type FROM duckdb_functions()").fetchall():
            kinds.setdefault(name, set()).add(kind)
    return frozenset(n for n, k in kinds.items() if k == {"scalar"} and n != "unnest")


def _row_by_row(node: Any) -> bool:
    return not any(
        n.get("class") in ("WINDOW", "SUBQUERY", "LAMBDA")
        or (_kind(n) == "FUNCTION" and n["function_name"].lower() not in _one_row_each())
        for n in _inside(node)
    )


# ---- walking through the tree


def _inside(node: Any):
    """Every part of the tree below this one, and itself."""
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from _inside(value)
    elif isinstance(node, list):
        for value in node:
            yield from _inside(value)


def _kind(node: Any) -> str:
    return node.get("type", "") if isinstance(node, dict) else ""


def _path(ref: dict) -> tuple[str, ...]:
    return tuple(p for p in (ref.get("catalog_name"), ref.get("schema_name"), ref["table_name"]) if p)


def outside(tree: dict) -> list[tuple[str, ...]]:
    """The tables with a place in front, such as ("shop", "orders"), each once."""
    found = (n for n in _inside(tree.get("statements")) if _kind(n) == "BASE_TABLE")
    return list(dict.fromkeys(p for n in found if len(p := _path(n)) > 1 and p[0].lower() not in OWN))


def passed_on(tree: dict, columns: list[str]) -> dict[str, str] | None:
    """What each column of the answer is in the one table with these `columns` that a query reads, for columns taken as
    they are. None when a row of the answer is not simply one row of that table."""
    node = tree["statements"][0]["node"]
    if _kind(node) != "SELECT_NODE" or _kind(node["from_table"]) != "BASE_TABLE":
        return None
    if (
        node["cte_map"]["map"]
        or node["group_expressions"]
        or node["group_sets"]
        or node["aggregate_handling"] != "STANDARD_HANDLING"
        or node["having"] is not None
        or node["qualify"] is not None
        or node["from_table"].get("column_name_alias")
        or not _row_by_row([node["select_list"], node["where_clause"], node["modifiers"]])
    ):
        return None
    spelled, out, given = {c.lower(): c for c in columns}, {}, []
    for one in node["select_list"]:
        if _kind(one) == "STAR":
            if one["replace_list"] or one["rename_list"] or one["expr"] or one["columns"]:
                return None
            gone = {c.lower() for c in one["exclude_list"]}
            gone |= {c["column"].lower() for c in one["qualified_exclude_list"]}
            found = [(c, c) for c in columns if c.lower() not in gone]
        elif _kind(one) == "COLUMN_REF" and (c := spelled.get(one["column_names"][-1].lower())):
            found = [(one["alias"] or c, c)]
        else:
            found = [(one.get("alias") or "", "")]
        given += [n.lower() for n, _ in found]
        out |= {n: c for n, c in found if c}
    # Two columns of one name get other names on the way.
    return {n: c for n, c in out.items() if given.count(n.lower()) == 1}


# ---- fixed values


def _is_fixed(node: Any, taken: set[str]) -> bool:
    """Whether an expression has the same value for every row. `taken` are names of columns: `current_date` can be one."""
    kind = _kind(node)
    if kind == "VALUE_CONSTANT":
        return True
    if kind == "OPERATOR_CAST":
        return _is_fixed(node["child"], taken)
    if kind == "COLUMN_REF":
        name = node["column_names"][-1].lower()
        return len(node["column_names"]) == 1 and name in _TIMES and name not in taken
    if kind == "FUNCTION":
        return (
            node["function_name"].lower() in _FIXED
            and not node.get("distinct")
            and node.get("filter") is None
            and all(_is_fixed(a["expression"], taken) for a in node["arguments"])
        )
    return False


def _uses_time(node: dict) -> bool:
    return any(
        (_kind(n) == "FUNCTION" and n["function_name"].lower() in _TIMES)
        or (_kind(n) == "COLUMN_REF" and n["column_names"][-1].lower() in _TIMES)
        for n in _inside(node)
    )


def _worked_out(node: dict) -> tuple[str, str] | None:
    """The value of a fixed expression as text, and its type."""
    try:
        with _reader().cursor() as c:
            c.execute("SET timezone = 'UTC'")
            sql = written(_alone(node)).rstrip("; \n")
            found = c.execute(f'SELECT v::VARCHAR, typeof(v) FROM ({sql}) t("v")').fetchall()
    except duckdb.Error:
        return None
    [(value, kind)] = found
    return None if value is None else (value, kind)


def _cast(value: str, kind: str) -> str | None:
    try:
        with _reader().cursor() as c:
            c.execute("SET timezone = 'UTC'")
            return c.execute(f"SELECT TRY_CAST(? AS {kind})::VARCHAR", [value]).fetchall()[0][0]
    except duckdb.Error:
        return None


_NUMBER = re.compile(r"-?\d+(\.\d+)?|-?\.\d+")


def _value(node: dict, column: Column, taken: set[str]) -> str | None:
    """A fixed value as the text that `sources` takes for this column, or None when DuckDB might compare it otherwise."""
    if not _is_fixed(node, taken):
        return None
    literal = node.get("literal") if _kind(node) == "VALUE_CONSTANT" else None
    if _kind(node) == "VALUE_CONSTANT" and (not literal or literal.get("text") is None):
        return None  # NULL
    text, kind = (literal["text"], literal["kind"]) if literal else _worked_out(node) or ("", "")
    if column.target in ("integer", "number", "exact"):
        if kind not in ("INTEGER", "NUMERIC", "BIGINT", "HUGEINT") and not kind.startswith("DECIMAL"):
            return None
        if not _NUMBER.fullmatch(text):
            return None  # 1e3 is a binary fraction, and compares the neighbours of a large number as equal
        whole, _, rest = text.lstrip("-").partition(".")
        if column.target == "number" and not column.size:
            return text if len((whole + rest).lstrip("0")) <= 15 else None
        digits, decimals = column.size or ((20, 0) if column.target == "integer" else (19, 0))
        fits = max(digits - decimals, len(whole)) + max(decimals, len(rest)) <= 38
        return text if fits else None
    if column.target == "boolean":
        return text.lower() if kind == "BOOLEAN" else None
    if column.target == "text":
        return text if kind in ("STRING", "VARCHAR") and "\0" not in text and "\ufffd" not in text else None
    if column.target not in ("date", "datetime", "moment"):
        return None
    if re.search(r"\.\d{7}", text):
        return None  # finer than what is compared here
    if kind in ("STRING", "VARCHAR"):
        kind = "DATE" if column.target == "date" else "TIMESTAMP"
        text = _cast(text, kind) or ""
    if kind == "TIMESTAMP WITH TIME ZONE":  # worked out in UTC
        kind, text = "TIMESTAMP", re.sub(r"[+-]\d\d(:\d\d)*$", "", text)
    if kind not in ("DATE", "TIMESTAMP"):
        return None
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:  # infinity, or before Christ
        return None
    if column.target == "date":
        return moment.date().isoformat() if moment.time() == moment.min.time() else None
    return moment.isoformat(sep=" ")


def _mixed(nodes: list[dict], column: Column) -> bool:
    """Whether texts stand beside real times. DuckDB then reads the texts as the kind of the others: with their zone in
    BETWEEN '2026-04-02 00:00+05:30' AND now(), and without it when both ends are texts."""
    if column.target not in ("date", "datetime", "moment"):
        return False
    kinds = [(n.get("literal") or {}).get("kind") or (_worked_out(n) or ("", ""))[1] for n in nodes]
    texts = [k in ("STRING", "VARCHAR") for k in kinds]
    return any(texts) and not all(texts)


# ---- one query


class _Split:
    def __init__(
        self, tree: dict, there: dict[tuple[str, ...], Table], here: dict[str, list[str]], prefix: str
    ):
        self.tree, self.prefix = tree, prefix
        self.there = {path: (path, table) for path, table in there.items()}
        self.here = {n.lower(): {c.lower() for c in columns} for n, columns in here.items()}
        self.parts: dict[str, Part] = {}
        self.of_part: dict[str, Table] = {}
        self.all: set[str] = set()  # parts of which every column is needed
        self.words: set[str] = set()
        self.moments: dict[
            str, tuple[str, str]
        ] = {}  # what the time of now was, for each expression that uses it
        self.plain_rows = False
        self.wider = False  # a condition was sent that lets more rows through than the one in the query
        self.taken = {c for _, t in self.there.values() for c in t.spelled}
        self.taken |= {c for columns in self.here.values() for c in columns}

    def run(self) -> tuple[str, dict[str, Part]]:
        statement = self.tree["statements"][0]
        self.keep_names(statement["node"])
        nodes = list(_inside(statement))
        for node in nodes:  # a name given by WITH hides a table of the project
            if "cte_map" in node:
                for entry in node["cte_map"]["map"]:
                    self.here.pop(entry["key"].lower(), None)
        plain = not any(_kind(n) == "PIVOT" for n in nodes)
        for node in nodes:
            if _kind(node) == "SELECT_NODE":
                self.select(node, plain)
        for node in nodes:  # what is no part of a SELECT
            if _kind(node) == "BASE_TABLE" and self.place(node):
                self.all.add(self.replace(node))
        self.names(list(_inside(statement)))  # a condition that was sent is written anew
        if not plain:
            self.all |= {*self.parts}
        self.enough(statement["node"])
        for name, part in self.parts.items():
            columns = self.of_part[name].columns
            wanted = [c for c in columns if name in self.all or c.lower() in self.words]
            part.columns = wanted or [min(columns, key=lambda c: _WIDTH.get(columns[c].target, 9))]
        return written(self.tree), self.parts

    def keep_names(self, node: dict) -> None:
        """A column without a name is called like its text. That should be the text that somebody wrote."""
        while _kind(node) != "SELECT_NODE":
            first = node.get("left") or next(iter(node.get("children") or []), None)
            if not isinstance(first, dict):
                return
            node = first
        for one in node["select_list"]:
            inside = [n for n in _inside(one) if _kind(n) == "BASE_TABLE"]
            if not one.get("alias") and any(self.place(n) for n in inside):
                one["alias"] = written(_alone(one)).removeprefix("SELECT ").rstrip("; \n")

    def place(self, ref: dict) -> tuple[tuple[str, ...], Table] | None:
        return self.there.get(tuple(_path(ref)))

    def replace(self, ref: dict) -> str:
        """Let a mention of a table read its part. Its name stays, for the columns that are written behind it."""
        path, table = self.place(ref)
        name = f"{self.prefix}{len(self.parts)}"
        self.parts[name], self.of_part[name] = Part(".".join(path), path), table
        ref["alias"] = ref["alias"] or ref["table_name"]
        ref.update(table_name=name, schema_name="", catalog_name="", qualified_name={"path": [name]})
        return name

    def path_of(self, part: str) -> tuple[str, ...]:
        return self.parts[part].path

    # ---- which columns

    def names(self, nodes: list[dict]) -> None:
        """Every name in the query counts for every table. That may take a column too many, never one too few."""
        tables = {(n.get("alias") or n["table_name"]).lower() for n in nodes if _kind(n) == "BASE_TABLE"}
        for node in nodes:
            kind = _kind(node)
            if kind == "COLUMN_REF":
                self.shorten(node, tables)
                self.words.update(c.lower() for c in node["column_names"])
            if kind == "BASE_TABLE" and node.get("column_name_alias"):
                self.all |= {node["table_name"]} & {*self.parts}  # new names by position
            self.words.update(c.lower() for c in node.get("using_columns") or [])
        alone = {
            n["column_names"][0].lower()
            for n in nodes
            if _kind(n) == "COLUMN_REF" and len(n["column_names"]) == 1
        }
        paths = [[p.lower() for p in path] for path, _ in self.there.values()]
        named = [[c.lower() for c in n["column_names"]] for n in nodes if _kind(n) == "COLUMN_REF"]
        if alone & tables or any(n in paths for n in named):  # SELECT o FROM orders o stands for whole rows
            self.all |= {*self.parts}

    def shorten(self, ref: dict, tables: set[str]) -> None:
        """shop.orders.amount, or shop.public.orders.amount, is orders.amount now."""
        names = ref["column_names"]
        for path, _ in self.there.values():
            size = len(path)
            if len(names) > size and [n.lower() for n in names[:size]] == [p.lower() for p in path]:
                if path[-1].lower() in tables:
                    ref["column_names"] = names[size - 1 :]
                return

    # ---- which rows

    def select(self, node: dict, plain: bool) -> None:
        refs: list[tuple[dict, bool]] = []  # each with whether a blank row can take its place
        joins: list[tuple[dict, list]] = []
        fine = (
            self.sources(node.get("from_table"), refs, joins, False) and node.get("sample") is None and plain
        )
        known: dict[str, tuple[str | None, set[str] | None, bool]] = {}
        clear = True
        for ref, blank in refs:
            if _kind(ref) != "BASE_TABLE":
                clear = False
                continue
            alias = (ref.get("alias") or ref["table_name"]).lower()
            part = self.replace(ref) if self.place(ref) else None
            columns = (
                {*self.of_part[part].spelled} if part else self.here.get(ref["table_name"].lower())
                if len(_path(ref)) == 1 else None
            )  # fmt: skip
            if ref.get("column_name_alias"):
                columns = None
            if alias in known:
                if part or known[alias][0]:
                    raise PipelineError(
                        f"Two tables in this query are called {alias}. Give each a short name of its own, such as "
                        f"FROM {'.'.join(self.path_of(part or known[alias][0]))} AS a.",
                        "sql",
                    )
                columns, clear = None, False
            known[alias] = (part, columns, blank)
            clear = clear and columns is not None
        mine = {part for part, _, _ in known.values() if part}
        if not mine:
            return
        if any(_kind(n) in ("STAR", "POSITIONAL_REFERENCE") for n in self.own(node)) or any(
            n.get("ref_type") == "NATURAL" for n in self.own(node)
        ):
            self.all |= mine
        if not fine:
            return
        scope = (known, clear)
        if (where := node.get("where_clause")) is not None:
            node["where_clause"] = self.push(where, scope, None)
        for join, below in joins:
            if join.get("condition") is not None:
                join["condition"] = self.push(join["condition"], scope, {id(r) for r in below})

    def own(self, node: Any, top: bool = True):
        """The parts of this SELECT that belong to no SELECT inside it."""
        if isinstance(node, dict):
            if not top and _kind(node) == "SELECT_NODE":
                return
            yield node
            for value in node.values():
                yield from self.own(value, False)
        elif isinstance(node, list):
            for value in node:
                yield from self.own(value, False)

    def sources(self, ref: dict | None, refs: list, joins: list, blank: bool) -> bool:
        """The tables of one FROM. False when a row that is left out early can change which other rows are matched."""
        if ref is None or _kind(ref) == "EMPTY":
            return True
        if _kind(ref) != "JOIN":
            refs.append((ref, blank))
            return ref.get("sample") is None
        kind = ref["join_type"]
        fine = ref["ref_type"] in ("REGULAR", "CROSS", "NATURAL") and kind in _FILTERING
        left, right = [], []
        a = self.sources(ref["left"], left, joins, blank or kind in ("RIGHT", "OUTER"))
        b = self.sources(ref["right"], right, joins, blank or kind in ("LEFT", "OUTER"))
        # A condition of the join itself chooses the rows of the side that only has to match. Tables further down
        # count only where nothing but plain joins lies between.
        below = []
        if kind in ("INNER", "LEFT", "SEMI", "ANTI"):
            below += self.straight(ref["right"])
        if kind in ("INNER", "RIGHT"):
            below += self.straight(ref["left"])
        joins.append((ref, below))
        refs += left + right
        return fine and a and b

    def straight(self, ref: dict) -> list[dict]:
        if _kind(ref) == "BASE_TABLE":
            return [ref]
        if _kind(ref) == "JOIN" and ref["join_type"] == "INNER" and ref["ref_type"] in ("REGULAR", "CROSS"):
            return self.straight(ref["left"]) + self.straight(ref["right"])
        return []

    def push(self, where: dict, scope: tuple, below: set[int] | None) -> dict:
        """Send what may be sent. Returns the condition, with the time of now written into what was sent."""
        if _kind(where) == "CONJUNCTION_AND":
            where["children"] = [self.push(c, scope, below) for c in where["children"]]
            return where
        found = self.condition(where, scope, below)
        if found is None:
            about = [self.column(n, scope) for n in _inside(where) if _kind(n) == "COLUMN_REF"]
            parts = {a and a[0] for a in about}
            if len(parts) == 1 and None not in parts:
                self.parts[parts.pop()].kept_here.append(_shown(where))
            return where
        part, conditions = found
        self.parts[part].where += [c for c in conditions if c not in self.parts[part].where]
        return self.at_one_moment(where)

    def at_one_moment(self, node: Any) -> Any:
        """The same condition with the time it was sent with, so that it means the same when DuckDB checks it later."""
        if isinstance(node, list):
            return [self.at_one_moment(n) for n in node]
        if not isinstance(node, dict):
            return node
        if "class" in node and _is_fixed(node, self.taken) and _uses_time(node):
            value = self.moments.get(json.dumps(node, sort_keys=True))
            if value:
                text, kind = value
                made = read(f"SELECT CAST('{text}' AS {kind})")
                return made["statements"][0]["node"]["select_list"][0]
        return {k: self.at_one_moment(v) for k, v in node.items()}

    def value(self, node: dict, column: Column) -> str | None:
        if _is_fixed(node, self.taken) and _uses_time(node):
            key = json.dumps(node, sort_keys=True)
            if key not in self.moments and (now := _worked_out(node)):
                self.moments[key] = now
            if key not in self.moments:
                return None
            text, kind = self.moments[key]
            made = read(f"SELECT CAST('{text}' AS {kind})")
            node = made["statements"][0]["node"]["select_list"][0]
        return _value(node, column, self.taken)

    def column(self, node: dict, scope: tuple) -> tuple[str, str, Column, bool] | None:
        """The part and the column that a name means, when nothing else can be meant."""
        if _kind(node) != "COLUMN_REF":
            return None
        known, clear = scope
        names = [n.lower() for n in node["column_names"]]
        if len(names) > 2:
            before = list(node["column_names"])
            self.shorten(node, {*known})
            names, node["column_names"] = [n.lower() for n in node["column_names"]], before
        if len(names) == 2:
            columns = [c for _, c, _ in known.values() if c]
            if names[0] not in known or any(names[0] in c for c in columns):
                return None  # a field inside of a column can be written like this, too
            at = [known[names[0]]]
        elif len(names) == 1 and clear:
            at = [k for k in known.values() if names[0] in k[1]]
        else:
            return None
        if len(at) != 1 or at[0][0] is None or at[0][1] is None or names[-1] not in at[0][1]:
            return None
        part, _, blank = at[0]
        name = self.of_part[part].spelled[names[-1]]
        return part, name, self.of_part[part].columns[name], blank

    def condition(self, node: dict, scope: tuple, below: set[int] | None) -> tuple[str, list[dict]] | None:
        """The part that a condition is about, and what to send. None when it stays here."""
        found = self.shape(node, scope)
        if not found:
            return None
        (part, _, _, blank), conditions = found
        if below is None:
            if blank and any(c["op"] == "blank" for c in conditions):
                return None  # WHERE b.x IS NULL also finds the rows that have no match
            return part, conditions
        return (part, conditions) if part in self.names_of(below) else None

    def names_of(self, below: set[int]) -> set[str]:
        return {
            n["table_name"] for n in _inside(self.tree) if _kind(n) == "BASE_TABLE" and id(n) in below
        } & {*self.parts}

    def shape(self, node: dict, scope: tuple) -> tuple[tuple, list[dict]] | None:
        kind = _kind(node)

        def one(at: tuple, op: str, *value: Any) -> tuple[tuple, list[dict]]:
            return at, [{"column": at[1], "op": op, **({"value": value[0]} if value else {})}]

        if kind in _COMPARED:
            for a, b, op in (
                (node["left"], node["right"], _COMPARED[kind]),
                (node["right"], node["left"], _FLIP[_COMPARED[kind]]),
            ):
                if at := self.column(a, scope):
                    said = self.compared(at, op, b)
                    return (at, [said]) if said else None
            return None
        if kind == "COMPARE_BETWEEN" and (at := self.column(node["input"], scope)):
            if _mixed([node["lower"], node["upper"]], at[2]):
                return None
            sides = [self.compared(at, ">=", node["lower"]), self.compared(at, "<=", node["upper"])]
            return (at, sides) if all(sides) else None
        if kind in ("COMPARE_IN", "COMPARE_NOT_IN"):
            first, *rest = node["children"]
            if not (at := self.column(first, scope)) or not rest or _mixed(rest, at[2]):
                return None
            values = [self.value(v, at[2]) for v in rest]
            if None in values:
                return None
            if kind == "COMPARE_IN":
                return one(at, "in", values)
            self.wider = True  # blanks come along
            return at, [{"column": at[1], "op": "!=", "value": v} for v in values]
        if kind in ("OPERATOR_IS_NULL", "OPERATOR_IS_NOT_NULL") and (
            at := self.column(node["children"][0], scope)
        ):
            return one(at, "blank" if kind == "OPERATOR_IS_NULL" else "not_blank")
        if kind == "COLUMN_REF" and (at := self.column(node, scope)) and at[2].target == "boolean":
            return one(at, "=", "true")
        if kind == "OPERATOR_NOT" and (at := self.column(node["children"][0], scope)):
            return one(at, "=", "false") if at[2].target == "boolean" else None
        if kind == "CONJUNCTION_OR":
            found = [self.shape(c, scope) for c in node["children"]]
            if not all(found) or len({(f[0][0], f[0][1]) for f in found}) > 1:
                return None
            if any(len(f[1]) > 1 or f[1][0]["op"] not in ("=", "in") for f in found):
                return None
            values = [
                v for f in found for w in [f[1][0]["value"]] for v in (w if isinstance(w, list) else [w])
            ]
            return one(found[0][0], "in", list(dict.fromkeys(values)))
        if kind == "FUNCTION" and node["function_name"] in ("~~", "starts_with", "prefix", "^@"):
            return self.begins(node, scope)
        return None

    def compared(self, at: tuple, op: str, node: dict) -> dict | None:
        column = at[2]
        if column.target == "boolean" and op not in ("=", "!="):
            return None
        value = self.value(node, column)
        if value is None and column.target == "date" and op not in ("=", "!="):
            # A day against a time of day: that day comes along, and DuckDB decides.
            value = self.value(node, Column("datetime"))
            op, value = op[0] + "=", value and value[:10]
            self.wider = True
        if value is None:
            return None
        self.wider = self.wider or op == "!="
        return {"column": at[1], "op": op, "value": value}

    def begins(self, node: dict, scope: tuple) -> tuple[tuple, list[dict]] | None:
        """Texts that begin with something, as a stretch of the order of texts."""
        if len(node["arguments"]) != 2 or node.get("filter") is not None:
            return None
        first, second = (a["expression"] for a in node["arguments"])
        at = self.column(first, scope)
        text = at and at[2].target == "text" and self.value(second, at[2])
        if not text:
            return None
        if node["function_name"] == "~~":
            text = re.match(r"[^%_]*", text)[0] if "\\" not in text else ""
        if not text or not " " <= text[-1] < "\ud7ff":
            return None
        after = text[:-1] + chr(ord(text[-1]) + 1)
        return at, [
            {"column": at[1], "op": ">=", "value": text},
            {"column": at[1], "op": "<", "value": after},
        ]

    # ---- how many rows

    def enough(self, node: dict) -> None:
        """When a query only shows rows of one table, any so many of them are an answer to LIMIT."""
        ref = node.get("from_table")
        if _kind(node) != "SELECT_NODE" or _kind(ref) != "BASE_TABLE" or ref["table_name"] not in self.parts:
            return
        limits = [m for m in node["modifiers"] if m["type"] == "LIMIT_MODIFIER"]
        if (
            len(self.parts) > 1
            or len(limits) < len(node["modifiers"])
            or len(limits) > 1
            or node["cte_map"]["map"]
            or node["group_expressions"]
            or node["group_sets"]
            or node["aggregate_handling"] != "STANDARD_HANDLING"
            or any(node.get(k) is not None for k in ("having", "sample", "qualify"))
            or ref.get("sample") is not None
            or self.parts[ref["table_name"]].kept_here
        ):
            return
        if not _row_by_row([node["select_list"], node["where_clause"]]):
            return
        if self.wider or not self.all_sent(node.get("where_clause")):
            return
        if limits:
            limit, offset = limits[0]["limit"], limits[0]["offset"]
            counts = [_whole(limit), 0 if offset is None else _whole(offset)]
            if limits[0].get("limit_type") != "ROW_COUNT" or None in counts:
                return
            self.parts[ref["table_name"]].limit = max(1, sum(counts))
        self.plain_rows = True

    def all_sent(self, where: dict | None) -> bool:
        """Without this, rows that arrive could still drop out, and then so many are not enough."""
        if where is None:
            return True
        ref = next(n for n in _inside(self.tree) if _kind(n) == "BASE_TABLE")
        part = ref["table_name"]
        scope = ({ref["alias"].lower(): (part, {*self.of_part[part].spelled}, False)}, True)
        conditions = where["children"] if _kind(where) == "CONJUNCTION_AND" else [where]
        return all(_kind(c) != "CONJUNCTION_AND" and self.shape(c, scope) for c in conditions)


_WIDTH = {"boolean": 0, "integer": 1, "date": 2, "datetime": 3, "moment": 3, "number": 4}


def _whole(node: dict | None) -> int | None:
    literal = (node or {}).get("literal") or {}
    return int(literal["text"]) if literal.get("kind") == "INTEGER" else None


@dataclass
class Plan:
    sql: str  # reads the parts in place of the tables
    parts: dict[str, Part]
    plain_rows: bool  # shows rows of one table one by one, so that the first ones are enough for a look


def split(
    sql: str,
    there: dict[tuple[str, ...], Table],
    here: dict[str, list[str]],
    prefix: str = "__part_",
    tree: dict | None = None,
) -> Plan:
    """`there` are the tables of databases by the names that the query gives them, and `here` the columns of the tables
    of the project."""
    work = _Split(tree or read(sql), there, here, prefix)
    text, parts = work.run()
    return Plan(text, parts, work.plain_rows)
