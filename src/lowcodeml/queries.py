"""Queries without typing SQL: choices become SQL, and SQL that is no more than those choices is read back.

The SQL is the only thing that is kept. The choices are read from it again whenever they are needed, and
only when writing them down gives the same query. So a query that was changed by hand is either shown
completely or not at all, and never quietly loses a part.

A recipe holds `table`, `joins` ({"table", "to", "on", "keep"}), `filters` ({"column", "is", "values"}, of which
`match` all or any must hold), and then either `columns` (None for all) or, with show="groups", `groups`
({"column", "per"}), `measures` ({"how", "column"}) and `having`. `sort`, `distinct` and `limit` come last. A
column is always the pair [table, column].
"""

from __future__ import annotations

import json
import re
from datetime import date, time
from pathlib import Path

import duckdb
import polars as pl

from . import data, matches, sql, store_files
from .combine import MEASURES, _Link, _Table
from .portable import PipelineError
from .project import Store, file_lock, now, read_json, write_json
from .sql_words import plain_name, words

ROWS = "rows"  # the measure that counts rows
PARTS = ("day", "week", "month", "quarter", "year")
COMPARE = {"is": "=", "more": ">", "least": ">=", "less": "<", "most": "<="}
TEXT = {"contains": "contains", "starts": "starts_with", "ends": "ends_with"}
NO_VALUE = {"blank": "IS NULL", "filled": "IS NOT NULL"}
KEEP = {"all": "LEFT JOIN", "matching": "JOIN"}
FITS = {
    "number": [*(m for m in MEASURES)],
    "yes/no": ["average", "different", "most_common"],
    "date": ["lowest", "highest", "different", "most_common"],
    "datetime": ["lowest", "highest", "different", "most_common"],
    "time": ["lowest", "highest", "different", "most_common"],
    "text": ["different", "most_common", "lowest", "highest"],
}
MOST_VALUES = 50
RECENT = 20
Kinds = dict[str, dict[str, str]]


# ---- for a project


def write_query(store: Store, recipe: dict) -> dict:
    """The SQL of a recipe, or the `problem` that is in the way, and the kinds of the columns it can use."""
    kinds = _kinds(store, _tables(recipe))
    try:
        return {"sql": write(recipe, kinds), "kinds": kinds}
    except PipelineError as error:
        return {"problem": str(error), "kinds": kinds}


def read_query(store: Store, text: str) -> dict:
    """The recipe behind a query, or `beyond`: why the choices cannot show it."""
    sql._check(text)
    known = {n.lower(): n for n in store.manifest()["tables"]}
    try:
        node = _parsed(text)
        if re.search(r"--|/\*", re.sub(r"'[^']*'|\"[^\"]*\"", "", text)):
            raise _Beyond("It has a comment")
        for test, why in _REASONS:
            if test(node):
                raise _Beyond(why)
        found = _found(node, "BASE_TABLE")
        if any(sql.is_elsewhere(n) for n in found):
            raise _Beyond("It reads a table of a database")
        names = [known.get(n["table_name"].lower()) for n in found]
        if None in names:
            raise _Beyond("It names a table that is not there")
        kinds = _kinds(store, names)
        return {"recipe": read(node, kinds), "kinds": kinds}
    except _Beyond as why:
        return {"beyond": str(why)}


def try_query(store: Store, text: str, recipe: dict | None = None, limit: int = 200) -> dict:
    """The first rows of a query, at once. With its recipe, also how well each added table fits."""
    more = None
    if joins := (recipe or {}).get("joins"):

        def more(connection: duckdb.DuckDBPyConnection) -> dict:
            return {"links": [_fit(connection, join) for join in joins if join["on"]]}

    result = sql.quick(store, text, limit, more)
    return {"links": [], **result}


def suggest_link(store: Store, table: str, to: list[str]) -> dict:
    """The columns that linked a table to one of `to` before, otherwise those that most likely do, by their names and
    values."""
    kinds, before = _kinds(store, [*to, table]), matches.kept(store)
    for name in to:
        link = matches.between(before, name, table)
        if link and link["on"] and matches.fits(link, kinds[name], kinds[table]):
            return {"to": name, "on": link["on"], "before": True}
    with (
        sql.workspace(store) as folder,
        sql.session(store, [*to, table], Path(folder)) as (connection, _, _),
    ):
        other = _Table(connection, [table])
        for name in to:
            link = _Link({"on": None, "loose": False}, _Table(connection, [name]), other)
            if pairs := link.suggest():
                return {"to": name, "on": pairs}
    return {"to": to[0], "on": []}


def column_values(store: Store, table: str, column: str) -> dict:
    """The most common values of a column, to choose from."""
    kinds = _kinds(store, [table])
    value = _column([table, column], kinds, False)
    text = f"SELECT CAST({value} AS VARCHAR) AS value, count(*) AS rows FROM {plain_name(table)} "
    text += f"WHERE {value} IS NOT NULL GROUP BY 1 ORDER BY rows DESC, 1 LIMIT {MOST_VALUES + 1}"
    # A page asks for several columns at once, and needs each answer.
    rows = sql.quick(store, text, MOST_VALUES + 1, lane=None)["rows"]
    return {"values": rows[:MOST_VALUES], "more": len(rows) > MOST_VALUES}


# -- queries that are kept: `saved` by name, and the `recent` ones


def queries(store: Store) -> dict:
    path = store.path / "queries.json"
    return read_json(path) if path.is_file() else {"saved": {}, "recent": []}


def _change(store: Store, change) -> dict:
    with file_lock(store.path / ".queries.lock"):
        found = queries(store)
        change(found)
        write_json(store.path / "queries.json", found)
    return found


def keep_query(store: Store, text: str, name: str, replace: bool = False) -> dict:
    """Keep the text of a query under a name. Nothing is run."""
    name = " ".join(name.split())
    if not name or len(name) > 80:
        raise PipelineError("Give the query a name of 1 to 80 letters.")
    if not text.strip():
        raise PipelineError("Write a query first.")

    def change(found: dict) -> None:
        if name in found["saved"] and not replace:
            raise PipelineError(
                f"There is a query named '{name}' already. Choose another name, or replace it.", "exists"
            )
        found["saved"][name] = {"sql": text.strip(), "saved": now()}

    return _change(store, change)


def _on_top(found: dict, text: str) -> None:
    others = [r for r in found["recent"] if r["sql"] != text]
    found["recent"] = [{"sql": text, "at": now()}, *others][:RECENT]


def drop_query(store: Store, name: str) -> dict:
    """Forget the name. The text goes on top of the recent queries, so that nothing written is lost."""

    def change(found: dict) -> None:
        if name not in found["saved"]:
            raise PipelineError(f"No saved query named '{name}'.", "not_found")
        _on_top(found, found["saved"].pop(name)["sql"])

    return _change(store, change)


def remember_query(store: Store, text: str) -> dict:
    """Put a query on top of the recent ones."""
    text = text.strip()
    return _change(store, lambda found: _on_top(found, text)) if text else queries(store)


# ---- choices to SQL


def write(recipe: dict, kinds: Kinds) -> str:
    """One readable query. Refuses what is not finished or does not fit the columns."""
    names = _tables(recipe)
    if len(set(names)) < len(names):
        raise PipelineError("Every table can be used once.")
    many, groups = len(names) > 1, recipe.get("show") == "groups"
    outputs = _outputs(recipe, kinds)
    lines = [f"  {text}{f' AS {plain_name(name)}' if name else ''}" for text, name, _ in outputs]
    start = "SELECT DISTINCT" if recipe.get("distinct") and not groups else "SELECT"
    out = [f"{start} {lines[0].strip()}" if len(lines) == 1 else f"{start}\n" + ",\n".join(lines)]
    out.append(f"FROM {plain_name(recipe['table'])}")
    there = [recipe["table"]]
    for join in recipe.get("joins") or []:
        out.append(_join(join, there, kinds))
        there.append(join["table"])
    if tests := [
        _test(f, _column(f["column"], kinds, many), _kind(f["column"], kinds))
        for f in recipe.get("filters") or []
    ]:
        if recipe.get("match") not in (None, "all", "any"):
            raise PipelineError("match must be all or any.")
        out.append("WHERE " + ("\n  OR " if recipe.get("match") == "any" else "\n  AND ").join(tests))
    if groups:
        if by := [text for text, _, what in outputs if what == "group"]:
            out.append("GROUP BY " + ", ".join(by))
        measures = [text for text, _, what in outputs if what == "measure"]
        if having := [_test(h, measures[h["measure"]], "number") for h in recipe.get("having") or []]:
            out.append("HAVING " + "\n  AND ".join(having))
    if order := [_sorted(s, outputs, kinds, many, groups) for s in recipe.get("sort") or []]:
        out.append("ORDER BY " + ", ".join(order))
    if (limit := recipe.get("limit")) is not None:
        if not isinstance(limit, int) or limit < 1:
            raise PipelineError("The number of lines must be 1 or more.")
        out.append(f"LIMIT {limit}")
    return "\n".join(out)


def _tables(recipe: dict) -> list[str]:
    return [recipe["table"], *(j["table"] for j in recipe.get("joins") or [])]


def _outputs(recipe: dict, kinds: Kinds) -> list[tuple[str, str | None, str]]:
    """The columns of the result: the SQL, its new name if it needs one, and what it is."""
    names = _tables(recipe)
    many, taken = len(names) > 1, set()

    def called(wanted: str, table: str | None, own: str | None, plain: bool = False) -> str | None:
        name, copy = own or wanted, 2
        if name.lower() in taken and table and not own:
            name = f"{wanted}_{table}"
        base = name
        while name.lower() in taken:
            name, copy = f"{base}_{copy}", copy + 1
        taken.add(name.lower())
        return None if plain and name == wanted else name

    if recipe.get("show") != "groups":
        chosen = recipe.get("columns")
        if chosen is not None:
            if not chosen:
                raise PipelineError("Choose at least one column.")
            named = recipe.get("names") or [None] * len(chosen)
            return [
                (_column(c, kinds, many), called(c[1], c[0], own, True), "column")
                for c, own in zip(chosen, named, strict=True)
            ]
        if not many:
            return [("*", None, "all")]
        out = [(f"{plain_name(recipe['table'])}.*", None, "all")]
        for join in recipe["joins"]:  # the linked column says the same as the one that is there
            twice = [plain_name(b) for a, b in join["on"] if a.lower() == b.lower()]
            rest = f" EXCLUDE ({', '.join(twice)})" if twice else ""
            out.append((f"{plain_name(join['table'])}.*{rest}", None, "all"))
        return out
    out = []
    for group in recipe.get("groups") or []:
        (table, column), per = group["column"], group.get("per")
        text, kind = _column(group["column"], kinds, many), _kind(group["column"], kinds)
        if per:
            if per not in PARTS or kind not in ("date", "datetime"):
                raise PipelineError(f"{column} cannot be grouped per {per}.")
            text = f"CAST(date_trunc('{per}', {text}) AS DATE)"
        name = called(f"{column}_{per}" if per else column, table, group.get("name"), not per)
        out.append((text, name, "group"))
    for measure in recipe.get("measures") or []:
        how, own = measure["how"], measure.get("name")
        if how == ROWS:
            out.append(("count(*)", called("number_of_rows", None, own), "measure"))
            continue
        (table, column), kind = measure["column"], _kind(measure["column"], kinds)
        if how not in FITS[kind]:
            raise PipelineError(f"{column} holds {kind}, so it has no {how.replace('_', ' ')}.")
        value = _column(measure["column"], kinds, many)
        value = f"CAST({value} AS INTEGER)" if kind == "yes/no" and how == "average" else value
        out.append((MEASURES[how].format(value), called(f"{how}_{column}", table, own), "measure"))
    if not out:
        raise PipelineError("Choose something to group by or to summarize.")
    return out


def _join(join: dict, there: list[str], kinds: Kinds) -> str:
    if join["to"] not in there:
        raise PipelineError(f"{join['table']} is linked to a table that comes later or is not there.")
    if not join["on"]:
        raise PipelineError(f"Choose which columns link {join['table']} to {join['to']}.", "no_link")
    for a, b in join["on"]:
        mine, other = (
            _kind([t, c], kinds).replace("datetime", "date") for t, c in ((join["to"], a), (join["table"], b))
        )
        if mine != other:
            raise PipelineError(
                f"{a} holds {mine} in {join['to']}, but {b} holds {other} in {join['table']}. Choose other columns, "
                "or use Combine tables, which can compare them.",
                "no_link",
            )
    same = [
        f"{_column([join['to'], a], kinds, True)} = {_column([join['table'], b], kinds, True)}"
        for a, b in join["on"]
    ]
    return f"{KEEP[join.get('keep') or 'all']} {plain_name(join['table'])} ON " + " AND ".join(same)


def _sorted(sort: dict, outputs: list, kinds: Kinds, many: bool, groups: bool) -> str:
    if groups:
        text, name, _ = outputs[sort["result"]]
        text = plain_name(name) if name else text
    else:
        text = _column(sort["column"], kinds, many)
    return f"{text} DESC" if sort.get("down") else text


def _column(pair: list[str], kinds: Kinds, many: bool) -> str:
    _kind(pair, kinds)
    return f"{plain_name(pair[0])}.{plain_name(pair[1])}" if many else plain_name(pair[1])


def _kind(pair: list[str], kinds: Kinds) -> str:
    table, column = pair
    if table not in kinds:
        raise PipelineError(f"{table} is not one of the tables here.")
    if column not in kinds[table]:
        raise PipelineError(f"{table} has no column named '{column}'.", "column_missing")
    return kinds[table][column]


def _test(test: dict, value: str, kind: str) -> str:
    """One condition. Blanks are never left out by surprise: "is not Rome" keeps rows without a city."""
    how, values = test["is"], [str(v) for v in test.get("values") or []]
    if how in NO_VALUE:
        return f"{value} {NO_VALUE[how]}"
    if not values or any(v == "" for v in values) or (how == "between" and len(values) != 2):
        raise PipelineError("A condition needs a value.", "no_value")
    if how in TEXT and kind == "text":
        return f"{TEXT[how]}(lower({value}), {_quoted(values[0].lower())})"
    value = f"CAST({value} AS DATE)" if kind == "datetime" else value
    values = [_constant(v, kind) for v in values]
    if how == "between":
        return f"{value} BETWEEN {values[0]} AND {values[1]}"
    if how in COMPARE and (how == "is" or kind in ("number", "date", "datetime", "time")):
        return f"{value} {COMPARE[how]} {values[0]}"
    if how == "not":
        return f"{value} IS DISTINCT FROM {values[0]}"
    if how == "in":
        return f"{value} IN ({', '.join(values)})"
    if how == "none":
        return f"({value} IS NULL OR {value} NOT IN ({', '.join(values)}))"
    raise PipelineError(f"'{how}' does not work with {kind}.")


def _constant(value: str, kind: str) -> str:
    if kind == "number":
        if not re.fullmatch(r"-?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?", value.strip()):
            raise PipelineError(f"'{value}' is not a number. Write it as 1234.5.", "no_value")
        return value.strip()
    if kind in ("date", "datetime"):
        try:
            return f"DATE '{date.fromisoformat(value.strip())}'"
        except ValueError:
            raise PipelineError(f"'{value}' is not a date. Write it as 2024-12-31.", "no_value") from None
    if kind == "time":
        try:
            return f"TIME '{time.fromisoformat(value.strip())}'"
        except ValueError:
            raise PipelineError(f"'{value}' is not a time of day. Write it as 16:30.", "no_value") from None
    if kind == "yes/no":
        return "true" if value.lower() in ("yes", "true") else "false"
    return _quoted(value)


def _quoted(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _kinds(store: Store, names: list[str]) -> Kinds:
    """What each column holds, as SQL sees it. Numbers are one kind, and dates with a time are their own, and so are
    times of day."""
    out = {}
    for name in names:
        store.table_entry(name)
        path, hidden, _ = data.scoped_file(store, name)
        schema = store_files.schema(path, exact=True)
        out[name] = {c: _word(t) for c, t in schema.items() if c not in hidden}
    return out


def _word(kind: pl.DataType) -> str:
    if kind.is_numeric():
        return "number"
    if kind == pl.Date:
        return "date"
    if kind == pl.Time:
        return "time"
    return "datetime" if kind == pl.Datetime else "yes/no" if kind == pl.Boolean else "text"


# ---- SQL to choices


class _Beyond(Exception):
    """The choices cannot show this query. The text says what is in the way."""


def _parsed(text: str) -> dict:
    with duckdb.connect(":memory:") as parser:
        parsed = json.loads(parser.execute("SELECT json_serialize_sql(?::VARCHAR)", [text]).fetchall()[0][0])
    return parsed["statements"][0]["node"]


def _found(node, kind: str) -> list[dict]:
    if isinstance(node, list):
        return [f for item in node for f in _found(item, kind)]
    if not isinstance(node, dict):
        return []
    return [node] * (node.get("type") == kind) + [f for item in node.values() for f in _found(item, kind)]


_REASONS = [  # what a query can have that no choice stands for, most telling first
    (lambda n: n["type"] == "SET_OPERATION_NODE", "It puts queries together with UNION"),
    (lambda n: n["type"] != "SELECT_NODE" or n["cte_map"]["map"], "It starts with WITH"),
    (lambda n: _found(n, "SUBQUERY"), "It has a query inside the query"),
    (lambda n: any(w["type"].startswith("WINDOW") for w in _classes(n, "WINDOW")), "It uses OVER"),
    (lambda n: _classes(n, "CASE"), "It uses CASE"),
    (lambda n: n["qualify"], "It uses QUALIFY"),
    (lambda n: any(m.get("offset") for m in n["modifiers"]), "It uses OFFSET"),
]


def _classes(node, kind: str) -> list[dict]:
    if isinstance(node, list):
        return [f for item in node for f in _classes(item, kind)]
    if not isinstance(node, dict):
        return []
    return [node] * (node.get("class") == kind) + [f for item in node.values() for f in _classes(item, kind)]


def read(node: dict, kinds: Kinds) -> dict:
    """The recipe of a parsed query. Whatever it leaves out is noticed at the end, by writing it down again."""
    try:
        recipe = _Reader(node, kinds).recipe()
        again = _parsed(write(recipe, kinds))
        if not _same(_Reader(node, kinds).plain(), _Reader(again, kinds).plain()):
            raise _Beyond("It has parts that the choices do not know")
    except (
        KeyError,
        IndexError,
        TypeError,
        StopIteration,
        ValueError,
    ) as error:  # not a shape that `write` makes
        raise _Beyond("It has parts that the choices do not know") from error
    return recipe


class _Reader:
    def __init__(self, node: dict, kinds: Kinds):
        self.node, self.kinds = node, kinds
        self.spelled = {t.lower(): t for t in kinds}
        self.short: dict[str, str] = {}  # what a table is called in this query: its name
        for table in _found(node["from_table"], "BASE_TABLE"):
            name = self.spelled[table["table_name"].lower()]
            if name in self.short.values():
                raise _Beyond(f"It uses {name} twice")
            self.short[(table["alias"] or name).lower()] = name
        self.items = node["select_list"]
        self.names = [
            i["alias"] or (i["column_names"][-1] if i["class"] == "COLUMN_REF" else "") for i in self.items
        ]

    # -- one query in one spelling, to compare two of them

    def column(self, names: list[str]) -> list[str]:
        if len(names) > 2:
            raise _Beyond("It has parts that the choices do not know")
        tables = [self.short[names[0].lower()]] if len(names) == 2 else list(self.short.values())
        found = [(t, c) for t in tables for c in self.kinds[t] if c.lower() == names[-1].lower()]
        if len(found) != 1:
            raise _Beyond(f"It is not clear which column {names[-1]} is")
        return list(found[0])

    def result(self, node: dict) -> int | None:
        """The place in the result that ORDER BY or GROUP BY means: a number, a new name or the same formula."""
        if node["class"] == "CONSTANT":
            return int(node["literal"]["text"]) - 1
        if node["class"] == "COLUMN_REF" and len(node["column_names"]) == 1:
            low = node["column_names"][0].lower()
            for i, item in enumerate(self.items):
                if item["alias"].lower() == low:
                    return i
        same = self.tidy(node)
        return next(
            (i for i, item in enumerate(self.items) if item["class"] != "STAR" and self.tidy(item) == same),
            None,
        )

    def tidy(self, node):
        if isinstance(node, list):
            return [self.tidy(n) for n in node]
        if not isinstance(node, dict):
            return node
        if node.get("class") == "COLUMN_REF":
            return {"column": self.column(node["column_names"])}
        if node.get("type") == "BASE_TABLE":
            return {"table": self.spelled[node["table_name"].lower()], "sample": node["sample"]}
        if node.get("class") == "STAR":
            kept = {k: v for k, v in node.items() if not k.startswith("query_loc") and k != "alias"}
            return kept | {"relation_name": self.short.get(node["relation_name"].lower(), "")}
        out = {k: self.tidy(v) for k, v in node.items() if not k.startswith("query_loc") and k != "alias"}
        if "type_name" in out:
            out |= {"type_name": out["type_name"].upper(), "qualified_name": None}
        if node.get("type") == "COMPARE_EQUAL" and "column" in out["left"] and "column" in out["right"]:
            return {"same": sorted([out["left"]["column"], out["right"]["column"]])}
        # day > '2024-01-01' means the same as day > DATE '2024-01-01'
        if node.get("class") in ("COMPARISON", "BETWEEN"):
            sides = ("left", "right") if node["class"] == "COMPARISON" else ("input", "lower", "upper")
            column = out[sides[0]].get("column")
            if column and self.kinds[column[0]][column[1]] == "date":
                for side in sides[1:]:
                    text = node[side].get("literal", {})
                    if text.get("kind") == "STRING" and re.fullmatch(r"\d{4}-\d\d-\d\d", text["text"]):
                        out[side] = {"date": text["text"]}
        if (
            node.get("class") == "CAST"
            and out["type_expr"]["type_name"] == "DATE"
            and node["child"]["class"] == "CONSTANT"
        ):
            return {"date": node["child"]["literal"]["text"]}
        return out

    def plain(self) -> dict:
        out = {
            k: self.tidy(v)
            for k, v in self.node.items()
            if k not in ("modifiers", "group_expressions", "group_sets")
        }
        out["names"] = self.names
        out["grouped"] = [
            self.result(g) if self.result(g) is not None else self.tidy(g)
            for g in self.node["group_expressions"]
        ]
        out["sets"] = self.node["group_sets"]
        out["modifiers"] = []
        for modifier in self.node["modifiers"]:
            if modifier["type"] == "ORDER_MODIFIER":
                orders = [
                    (
                        o["type"] == "DESCENDING",
                        o["null_order"],
                        self.result(e) if self.result(e) is not None else self.tidy(e),
                    )
                    for o in modifier["orders"]
                    for e in [o["expression"]]
                ]
                out["modifiers"].append(orders)
            else:
                out["modifiers"].append(self.tidy(modifier))
        return out

    # -- the choices

    def recipe(self) -> dict:
        node, modifiers = self.node, {m["type"]: m for m in self.node["modifiers"]}
        out = {
            "joins": [],
            "show": "rows",
            "columns": None,
            "distinct": "DISTINCT_MODIFIER" in modifiers,
            "limit": None,
        }
        out |= {"groups": [], "measures": [], "having": [], "sort": []}
        out["table"] = self._tables(node["from_table"], out["joins"])
        out["match"], out["filters"] = "all", []
        if where := node["where_clause"]:
            tests = [where]
            if where["class"] == "CONJUNCTION" and not self._none(where):
                tests, out["match"] = where["children"], "any" if where["type"].endswith("OR") else "all"
            out["filters"] = [self._filter(t) for t in tests]
        summary = bool(node["group_expressions"] or any(self._measure(i) for i in self.items))
        if summary:
            out["show"] = "groups"
            for item in self.items:
                if measure := self._measure(item):
                    out["measures"].append(measure | self._named(item))
                else:
                    out["groups"].append(self._group(item) | self._named(item))
            if having := node["having"]:
                tests = having["children"] if having["type"] == "CONJUNCTION_AND" else [having]
                out["having"] = [self._having(t, out["measures"]) for t in tests]
        elif not all(i["class"] == "STAR" for i in self.items):
            out["columns"] = [self.column(i["column_names"]) for i in self.items]
            if any(i["alias"] for i in self.items):
                out["names"] = [i["alias"] or None for i in self.items]
        for order in modifiers.get("ORDER_MODIFIER", {}).get("orders", []):
            at, down = self.result(order["expression"]), order["type"] == "DESCENDING"
            if summary:
                places = [i for i, item in enumerate(self.items) if not self._measure(item)]
                places += [i for i, item in enumerate(self.items) if self._measure(item)]
                out["sort"].append({"result": places.index(at), "down": down})
            else:
                source = self.items[at] if at is not None else order["expression"]
                out["sort"].append({"column": self.column(source["column_names"]), "down": down})
        if limit := modifiers.get("LIMIT_MODIFIER"):
            out["limit"] = int(limit["limit"]["literal"]["text"])
        return out

    @staticmethod
    def _named(item: dict) -> dict:
        return {"name": item["alias"]} if item["alias"] else {}

    def _tables(self, node: dict, joins: list) -> str:
        if node["type"] == "BASE_TABLE":
            return self.spelled[node["table_name"].lower()]
        if node["type"] != "JOIN" or node["using_columns"] or node["ref_type"] != "REGULAR":
            raise _Beyond("It links tables in another way than column = column")
        first = self._tables(node["left"], joins)
        table = self._tables(node["right"], [])
        tests = node["condition"]
        tests = tests["children"] if tests["type"] == "CONJUNCTION_AND" else [tests]
        pairs = []
        for test in tests:
            if test["type"] != "COMPARE_EQUAL":
                raise _Beyond("It links tables in another way than column = column")
            a, b = self.column(test["left"]["column_names"]), self.column(test["right"]["column_names"])
            pairs.append((b, a) if a[0] == table else (a, b))
        keep = {"LEFT": "all", "INNER": "matching"}[node["join_type"]]
        joins.append(
            {"table": table, "to": pairs[0][0][0], "on": [[a[1], b[1]] for a, b in pairs], "keep": keep}
        )
        return first

    def _measure(self, item: dict) -> dict | None:
        if item["class"] != "FUNCTION" or item["function_name"] == "date_trunc":
            return None
        name = item["function_name"].lower()
        if name == "count_star":
            return {"how": ROWS, "column": None}
        how = (
            "different"
            if name == "count" and item["distinct"]
            else {text.split("(")[0]: key for key, text in MEASURES.items() if key != "different"}[name]
        )
        value = item["arguments"][0]["expression"]
        return {
            "how": how,
            "column": self.column((value["child"] if value["class"] == "CAST" else value)["column_names"]),
        }

    def _group(self, item: dict) -> dict:
        if item["class"] == "COLUMN_REF":
            return {"column": self.column(item["column_names"]), "per": None}
        part, value = (a["expression"] for a in item["child"]["arguments"])
        return {"column": self.column(value["column_names"]), "per": part["literal"]["text"]}

    def _having(self, test: dict, measures: list) -> dict:
        value = test["input"] if test["class"] == "BETWEEN" else test["left"]
        at = self.result(value)
        found = [i for i, item in enumerate(self.items) if self._measure(item)]
        return {"measure": found.index(at), **self._tested(test)}

    def _none(self, test: dict) -> bool:
        children = test.get("children", [])
        return (
            test["type"] == "CONJUNCTION_OR"
            and [c["type"] for c in children] == ["OPERATOR_IS_NULL", "OPERATOR_NOT"]
            and children[1]["children"][0]["type"] == "COMPARE_IN"
            and self.tidy(children[0]["children"][0]) == self.tidy(children[1]["children"][0]["children"][0])
        )

    def _filter(self, test: dict) -> dict:
        kind = test["class"]
        if self._none(test):
            inner = test["children"][1]["children"][0]["children"]
            return {
                "column": self._tested_column(inner[0]),
                "is": "none",
                "values": [self._text(v) for v in inner[1:]],
            }
        if kind == "FUNCTION":
            how = {f: k for k, f in TEXT.items()}[test["function_name"]]
            value, text = (a["expression"] for a in test["arguments"])
            column = self.column(value["arguments"][0]["expression"]["column_names"])
            return {"column": column, "is": how, "values": [self._text(text)]}
        value = {"COMPARISON": "left", "BETWEEN": "input"}.get(kind)
        column = self._tested_column(test[value] if value else test["children"][0])
        found = self._tested(test)
        if self.kinds[column[0]][column[1]] == "yes/no":
            found["values"] = [{"true": "yes", "false": "no"}[v] for v in found["values"]]
        return {"column": column, **found}

    def _tested_column(self, value: dict) -> list[str]:
        return self.column((value["child"] if value["class"] == "CAST" else value)["column_names"])

    def _tested(self, test: dict) -> dict:
        kind = test["type"]
        if kind in ("OPERATOR_IS_NULL", "OPERATOR_IS_NOT_NULL"):
            return {"is": "blank" if kind == "OPERATOR_IS_NULL" else "filled", "values": []}
        if kind == "COMPARE_IN":
            return {"is": "in", "values": [self._text(v) for v in test["children"][1:]]}
        if kind == "COMPARE_BETWEEN":
            return {"is": "between", "values": [self._text(test["lower"]), self._text(test["upper"])]}
        how = {
            "COMPARE_EQUAL": "is",
            "COMPARE_DISTINCT_FROM": "not",
            "COMPARE_GREATERTHAN": "more",
            "COMPARE_GREATERTHANOREQUALTO": "least",
            "COMPARE_LESSTHAN": "less",
            "COMPARE_LESSTHANOREQUALTO": "most",
        }[kind]
        return {"is": how, "values": [self._text(test["right"])]}

    @staticmethod
    def _text(node: dict) -> str:
        return (node["child"] if node["class"] == "CAST" else node)["literal"]["text"]


def _same(a, b) -> bool:
    """Whether two queries are one. A column that had no name of its own may have got one."""
    names = [a.pop("names"), b.pop("names")]
    return a == b and all(x.lower() == y.lower() or not x for x, y in zip(*names, strict=True))


# ---- how well a table fits


def _fit(connection: duckdb.DuckDBPyConnection, join: dict) -> dict:
    """How many rows of `to` find a match, and how many matches one of them can have, in both directions."""
    q = sql.quoted
    left = ", ".join(f"{q(a)} AS k{i}" for i, (a, _) in enumerate(join["on"]))
    right = ", ".join(f"{q(b)} AS k{i}" for i, (_, b) in enumerate(join["on"]))
    keys = ", ".join(f"k{i}" for i in range(len(join["on"])))
    rows, matched, most, back = connection.execute(
        f"WITH l AS (SELECT {left}, count(*) AS n FROM {q(join['to'])} GROUP BY ALL), "
        f"r AS (SELECT {right}, count(*) AS m FROM {q(join['table'])} GROUP BY ALL) "
        f"SELECT sum(n)::BIGINT, coalesce(sum(n) FILTER (m IS NOT NULL), 0)::BIGINT, coalesce(max(m), 0), "
        f"coalesce(max(n) FILTER (m IS NOT NULL), 0)::BIGINT "
        f"FROM l LEFT JOIN r USING ({keys})"
    ).fetchall()[0]
    # The other way round: how many rows of `to` one row of the added table is written beside.
    return {
        "table": join["table"],
        "to": join["to"],
        "rows": rows or 0,
        "matched": matched,
        "most": most,
        "most_back": back,
    }


def query_words(store: Store) -> dict:
    """What the page offers while somebody types or chooses."""
    return {**words(), "fits": FITS, "parts": PARTS}
