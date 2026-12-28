"""Whether a query answers each row of its first table on its own, and which row each answer belongs to (FE-19).

Trying a query on some rows cannot show that: "earlier orders of this customer" looks harmless as long as the rows that
are tried are of different customers. So the query is read as well. `check` lets through only the forms that are known to
answer row by row, and refuses everything else, whatever a trial says. `numbered` lets a query carry the number of each
row along."""

from __future__ import annotations

import copy
import json
from collections.abc import Callable, Iterator
from functools import cache

import duckdb

from .portable import PipelineError

NUMBER = "__row_of_first"
TIED = "<same place>"  # stands around the name of a column in the error of a guarded query
_LIMITS = {"LIMIT_MODIFIER", "LIMIT_PERCENT_MODIFIER"}
_NODES = {"SELECT_NODE", "SET_OPERATION_NODE"}
_SOURCES = {"BASE_TABLE", "SUBQUERY", "JOIN", "EMPTY", "EXPRESSION_LIST"}
_CLASSES = {  # with FUNCTION, WINDOW and STAR, which have rules of their own
    "BETWEEN",
    "CASE",
    "CAST",
    "COLUMN_REF",
    "COMPARISON",
    "CONJUNCTION",
    "CONSTANT",
    "OPERATOR",
    "SUBQUERY",
    "TYPE",
}
_JOINS = {"INNER", "LEFT", "SEMI", "ANTI"}
# The same whatever the order of the rows is. All others need an order.
_TOTALS = {
    "sum",
    "count",
    "count_star",
    "count_if",
    "avg",
    "mean",
    "min",
    "max",
    "median",
    "bool_and",
    "bool_or",
}
_TOTALS |= {"stddev", "stddev_samp", "stddev_pop", "variance", "var_samp", "var_pop", "quantile_cont"}
_ORDERED = {"first", "last", "any_value", "arbitrary", "mode", "list", "array_agg", "string_agg"}
_BY_ORDER = {
    "arg_max",
    "arg_min",
    "argmax",
    "argmin",
    "max_by",
    "min_by",
}  # one row, chosen by another column
# Written without brackets, they look like columns.
_CLOCK = {"current_date", "current_time", "current_timestamp", "localtime", "localtimestamp"}
_PLACES = {"row_number", "rank", "dense_rank", "percent_rank", "cume_dist", "ntile", "lag", "lead"}
_PLACES |= {"first_value", "last_value", "nth_value", "first", "last"}


def _said(sentence: str) -> PipelineError:
    return PipelineError(sentence, "sources")


def parsed(query: str) -> dict:
    with duckdb.connect(":memory:") as parser:
        text = parser.execute("SELECT json_serialize_sql(?::VARCHAR)", [query]).fetchone()[0]
    found = json.loads(text)
    if found.get("error"):
        raise PipelineError(f"The query cannot be read: {found.get('error_message')}", "sql")
    return found


def _written(tree: dict) -> str:
    with duckdb.connect(":memory:") as parser:
        return parser.execute("SELECT json_deserialize_sql(?::JSON)", [json.dumps(tree)]).fetchone()[0]


def _own_ctes(node: dict) -> dict[str, dict]:
    return {e["key"].lower(): e["value"]["query_node"] for e in (node.get("cte_map") or {}).get("map") or []}


def _path(query: dict, names: list[str]) -> tuple[str, list[tuple[dict, dict[str, dict]]]]:
    """The table whose rows the result has, and the SELECTs from the outermost one down to it. Each comes with the
    named queries that it can use."""
    folded, out = {n.lower(): n for n in names}, []
    node, known = query["statements"][0]["node"], {}
    while True:
        known = {**known, **_own_ctes(node)}
        if node["type"] != "SELECT_NODE":
            raise _said(
                "The query puts rows of several tables under each other. New rows of one of them can be scored as they "
                "are."
            )
        out.append((node, known))
        part = _leftmost(node)
        name = str(part.get("table_name", "")).lower()
        if part.get("type") == "SUBQUERY":
            node = part["subquery"]["node"]
        elif name in known:
            node, known = known[name], {k: v for k, v in known.items() if k != name}
        elif name in folded:
            return folded[name], out
        else:
            raise _said("It is not clear which table the rows of the query come from.")


def _leftmost(node: dict) -> dict:
    part = node.get("from_table") or {}
    while part.get("type") == "JOIN":
        part = part["left"]
    return part


def first_table(query: str, names: list[str]) -> str:
    """The table whose rows the result has: the first one that the query reads from."""
    return _path(parsed(query), names)[0]


# ---- looking across rows


def check(query: str, names: list[str], needed: list[str], alone: Callable[[list[str]], bool]) -> bool:
    """Refuse a query unless it is known that the values of a row do not depend on other rows of the first table.
    `needed` are the columns of the result that matter. `alone` says whether these columns of the first table together
    name one row of it: a total per patient id is then a total for one row. Returns whether the query puts rows of
    other tables in an order, in which two of them may have the same place."""
    tree = parsed(query)
    first, path = _path(tree, names)
    top = path[0][0]
    fine = {  # what the model does not read
        id(w)
        for item in top["select_list"]
        if _unused(item, top, needed)
        for w in _walk(item)
        if w.get("class") == "WINDOW"
    }
    totals = _aggregates()
    columns: dict[str, str] = _AsIs()  # of the first table, by the name they have in the SELECT
    for depth, (node, known) in reversed(list(enumerate(path))):
        part = _leftmost(node)
        called = str(part.get("alias") or part.get("table_name") or "").lower()
        if _reads(node, known, first.lower(), but=part):
            raise _said(
                f"The query reads {first} more than once, so a row can depend on other rows of it. {_INSTEAD}"
            )
        for join in (p for p in _walk(node.get("from_table")) if p.get("type") == "JOIN"):
            if join["join_type"] not in _JOINS:
                raise _unknown(f"a {join['join_type']} JOIN")
        if part.get("column_name_alias"):
            raise _unknown("other names for the columns of a table")
        same = _Same(called, columns, alone)
        _check_select(node, first, same, totals, needed if depth == 0 else None)
        if _one_group(node, same):  # then any value of a column of the first table is its only one
            fine |= {id(p) for p in _walk(node["select_list"]) if _the_only_value(p, same)}
        columns = same.passed(node["select_list"])
    return _only_known(tree["statements"][0]["node"], fine)


def _the_only_value(part: dict, same: _Same) -> bool:
    if str(part.get("function_name")).lower() not in ("any_value", "arbitrary", "first", "last"):
        return False
    return all(map(same.column, (a["expression"] for a in part["arguments"])))


def _unknown(what: str) -> PipelineError:
    return _said(
        f"The query uses {what}. The app does not know whether a row then gets the same values in a new file. {_INSTEAD}"
    )


def _only_known(part, fine: set[int]) -> bool:
    """Refuse everything that is not on the lists above, in the whole query. Returns whether rows are put in an order."""
    if isinstance(part, list):
        return any([_only_known(one, fine) for one in part])
    if not isinstance(part, dict):
        return False
    kind, sort, orders = part.get("class"), part.get("type"), False
    if part.get("sample"):
        raise _unknown("a sample")
    if part.get("aliases"):
        raise _unknown("other names for the columns of a table")
    if "cte_map" in part:
        if sort not in _NODES:
            raise _unknown("a query that calls itself")
        orders = _limited(part)
    elif kind == "WINDOW":
        orders = id(part) not in fine and _window(part)
    elif kind == "FUNCTION":
        orders = id(part) not in fine and _function(part)
    elif kind == "COLUMN_REF" and _reads_clock(part):
        raise _unknown(part["column_names"][0].lower())
    elif kind == "STAR":
        if part.get("columns") or part.get("expr"):
            raise _unknown("COLUMNS(...)")
    elif kind:
        if kind not in _CLASSES:
            raise _unknown(kind.lower().replace("_", " "))
    elif sort == "JOIN":
        if part["ref_type"] not in ("REGULAR", "CROSS", "ASOF") or part.get("nearest_count", 1) != 1:
            raise _unknown(f"a {part['ref_type']} JOIN")
        orders = part["ref_type"] == "ASOF"
        if orders:
            _asof_keys(part)
    elif "alias" in part and "query_location" in part and sort not in _SOURCES:
        raise _unknown(str(sort).lower().replace("_", " "))
    return any([orders, *(_only_known(one, fine) for one in part.values())])


def _limited(node: dict) -> bool:
    """Whether a SELECT keeps some rows by their order. Without an order, nobody knows which."""
    modifiers = {m["type"]: m for m in node.get("modifiers") or []}
    some = _LIMITS & modifiers.keys() or modifiers.get("DISTINCT_MODIFIER", {}).get("distinct_on_targets")
    if some and "ORDER_MODIFIER" not in modifiers:
        raise _unknown("some rows of several without an ORDER BY")
    return bool(some)


def _window(part: dict) -> bool:
    name = str(part["function_name"]).lower()
    if name not in _TOTALS | _PLACES:
        raise _unknown(f"{name}() OVER")
    orders = bool(part.get("orders"))
    if part.get("arg_orders"):
        raise _unknown(f"{name}() with an order of its own and OVER")
    whole_places = any(kind in part["start"] + part["end"] for kind in ("_RANGE", "_GROUPS"))
    if name in ("first_value", "first") and part["start"] == "UNBOUNDED_PRECEDING":
        whole_places = False
    if whole_places and name in ("first_value", "first", "last_value", "last", "nth_value"):
        rows = "ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING"
        raise _said(
            f"{name}() without ROWS BETWEEN stops at the row itself and at rows with the same place in the order. For "
            f"all rows, write {rows} after the ORDER BY inside OVER (...)."
        )
    if name in _PLACES and not orders:
        raise _unknown(f"{name}() without an ORDER BY")
    return orders


def _function(part: dict) -> bool:
    name = str(part["function_name"]).lower()
    if name in _BY_ORDER:
        if len(part["arguments"]) != 2:
            raise _unknown(f"{name}() that returns several values")
        return True
    if name == "age" and len(part["arguments"]) == 1:
        raise _unknown("age() with one date, which counts up to today")
    if name in _TOTALS or _plain(name):
        return False
    if name in _ORDERED:
        if not (part.get("order_bys") or {}).get("orders"):
            raise _unknown(f"{name}() without an ORDER BY inside it")
        return True
    raise _unknown(f"{name}()")


def _reads_clock(part: dict) -> bool:
    names = part.get("column_names") or []
    return len(names) == 1 and names[0].lower() in _CLOCK


@cache
def _plain(name: str) -> bool:
    """Whether a function gives the same for the same values of one row, at any time."""
    with duckdb.connect(":memory:") as parser:
        found = parser.execute(
            "SELECT function_type, stability, macro_definition FROM duckdb_functions() WHERE lower(function_name) = ?",
            [name],
        ).fetchall()
    kinds = {kind for kind, _, _ in found}
    if kinds == {"macro"}:
        written = [parsed(f"SELECT {text}") for _, _, text in found]
        inside = {str(p["function_name"]).lower() for t in written for p in _all(t) if p.get("function_name")}
        clock = any(_reads_clock(p) for t in written for p in _all(t))
        return name not in inside and not clock and all(map(_plain, inside))
    return "scalar" in kinds and any(kind == "scalar" and how == "CONSISTENT" for kind, how, _ in found)


def _all(part) -> Iterator[dict]:
    for one in part if isinstance(part, list) else part.values() if isinstance(part, dict) else ():
        yield from _all(one)
    if isinstance(part, dict):
        yield part


_INSTEAD = "Put new files together in the project first, with the earlier rows that belong to them."


def _across(first: str, what: str) -> PipelineError:
    return _said(f"The query looks across the rows of {first}: {what}. {_INSTEAD}")


class _Same:
    """Which expressions of a SELECT are columns of the first table."""

    def __init__(self, called: str, columns: dict[str, str], alone: Callable[[list[str]], bool]):
        self.called, self.columns, self.alone = called, columns, alone

    def column(self, expression: dict) -> str | None:
        names = expression.get("column_names") or []
        if expression.get("class") != "COLUMN_REF" or not 1 <= len(names) <= 2:
            return None
        if len(names) == 2 and names[0].lower() != self.called:
            return None
        return self.columns.get(names[-1].lower())

    def star(self, expression: dict) -> bool:
        table = (expression.get("relation_name") or "").lower()
        return (
            expression.get("class") == "STAR"
            and not expression.get("columns")
            and not expression.get("replace_list")
            and not expression.get("rename_list")
            and table in ("", self.called)
        )

    def whole(self, expression: dict) -> bool:
        return self.star(expression) and not _excluded(expression)

    def one_row(self, expressions: list[dict]) -> bool:
        """Whether rows with the same values here are the same row of the first table."""
        found = [c for e in expressions if (c := self.column(e))]
        return bool(found) and self.alone(found)

    def passed(self, selected: list[dict]) -> dict[str, str]:
        """The columns of the first table that this SELECT hands on, by their new names."""
        plain, others, star = {}, set(), None
        for item in selected:
            if item.get("class") == "STAR":
                if not self.star(item) and star is None:
                    return {}  # names of another table may come first
                star = star or item
                continue
            name = item.get("alias") or (item.get("column_names") or [""])[-1]
            if column := self.column(item):
                plain[name.lower()] = column
            elif name:
                others.add(name.lower())
        if star:
            others |= _excluded(star) - plain.keys()
            plain = {**self.columns, **plain}
            if isinstance(self.columns, _AsIs):
                return _AsIs(plain, self.columns.others | others)
        return _less(plain, others)


def _excluded(star: dict) -> set[str]:
    names = [
        *(star.get("exclude_list") or []),
        *(q["column"] for q in star.get("qualified_exclude_list") or []),
    ]
    return {n.lower() for n in names}


def _less(columns: dict[str, str], others: set[str]) -> dict[str, str]:
    return {k: v for k, v in columns.items() if k not in others}


class _AsIs(dict):
    """All columns of the first table under their own names, except for some."""

    def __init__(self, plain: dict[str, str] | None = None, others: set[str] | None = None):
        self.others = others or set()
        super().__init__(_less(plain or {}, self.others))

    def get(self, name, default=None):
        return super().get(name, default if name in self.others else name)


def _check_select(node: dict, first: str, same: _Same, totals: set[str], needed: list[str] | None) -> None:
    for modifier in node.get("modifiers") or []:
        if modifier["type"] in _LIMITS:
            raise _across(first, "it keeps only a certain number of them")
        on = modifier.get("distinct_on_targets")
        if modifier["type"] == "DISTINCT_MODIFIER" and on and not same.one_row(on):
            raise _across(first, "it keeps one row of several")
    selected = [i for i in node["select_list"] if not _unused(i, node, needed)]
    places = [*selected, node.get("qualify"), node.get("having"), node.get("where_clause")]
    total = node.get("group_expressions") or node.get("aggregate_handling") == "FORCE_AGGREGATES"
    for item in places:
        alias = (item or {}).get("alias") or "__"
        name = "a value is" if alias.startswith("__") else f"{alias} is"
        for part in _walk(item, windows=False):
            if part.get("class") == "WINDOW" and not same.one_row(part.get("partitions") or []):
                raise _across(first, f"{name} worked out from several of them")
            if part.get("class") == "FUNCTION" and str(part.get("function_name")).lower() in totals:
                total = True
                if not _one_group(node, same):
                    raise _across(first, f"{name} a total over several of them")
    if total and not _one_group(node, same):
        raise _across(first, "it makes one row of several")


def _unused(item: dict, node: dict, needed: list[str] | None) -> bool:
    """Whether a column of the result that the model does not read is used for nothing else either."""
    if needed is None or not (name := item.get("alias")) or name in needed:
        return False
    rest = [i for i in node["select_list"] if i is not item]
    rest += [node.get(k) for k in ("qualify", "having", "where_clause", "group_expressions")]
    return not any(
        name.lower() in map(str.lower, part.get("column_names") or []) for one in rest for part in _walk(one)
    )


def _one_group(node: dict, same: _Same) -> bool:
    """Whether every group is one row of the first table."""
    if len(node.get("group_sets") or []) > 1:
        return False
    keys, selected = [], node["select_list"]
    for key in node.get("group_expressions") or []:
        number = key.get("class") == "CONSTANT" and _whole(key)
        keys.append(selected[number - 1] if number and number <= len(selected) else key)
    if node.get("aggregate_handling") == "FORCE_AGGREGATES":  # GROUP BY ALL
        keys = selected
    if any(map(same.whole, keys)):
        return True
    return same.one_row(keys)


def _whole(constant: dict) -> int:
    value = constant.get("value") or constant.get("literal") or {}
    text = str(value.get("value", value.get("text", "")))
    return int(text) if text.isdigit() else 0


def _aggregates() -> set[str]:
    with duckdb.connect(":memory:") as parser:
        rows = parser.execute(
            "SELECT DISTINCT lower(function_name) FROM duckdb_functions() WHERE function_type = 'aggregate'"
        ).fetchall()
    return {name for (name,) in rows}


def _walk(part, windows: bool = True) -> Iterator[dict]:
    """Every part of an expression or a FROM, without the queries inside it."""
    if isinstance(part, list):
        for one in part:
            yield from _walk(one, windows)
    elif isinstance(part, dict):
        if part.get("type") == "SELECT_NODE":
            return
        yield part
        if windows or part.get("class") != "WINDOW":
            for one in part.values():
                yield from _walk(one, windows)


def _reads(part, known: dict[str, dict], first: str, but: dict | None = None) -> bool:
    """Whether a part of a query reads the first table. `but` is the place where it may."""
    if part is but:
        return False
    if isinstance(part, list):
        return any(_reads(one, known, first, but) for one in part)
    if not isinstance(part, dict):
        return False
    if own := _own_ctes(part):
        known = {**known, **own}
    if part.get("type") == "BASE_TABLE":
        name = part["table_name"].lower()
        if name in known:
            return _reads(known[name], {k: v for k, v in known.items() if k != name}, first, but)
        return name == first
    return any(_reads(one, known, first, but) for key, one in part.items() if key != "cte_map")


# ---- rows at the same place in an order


def guarded(query: str, needed: list[str], columns: list[str], works: Callable[[str], bool]) -> list[str]:
    """The query twice, so that it stops at rows that share a place in an order and differ in a column that the query
    reads: two visits on the last day are both the last one. The second query is slower and names the column in its
    error (`TIED`). `needed` are the columns of the result that matter, `columns` all columns of the tables. `works` says
    whether a query fits the tables. Empty when no order in the query can choose between rows."""
    chosen: list[list[int]] = []
    out = []
    for naming in (False, True):
        tree = parsed(query)
        for at, place in enumerate(_places(tree, needed, columns)):
            if not naming:
                place.put([(_sql("1"), "")], naming)
                if not works(_written(tree)):
                    raise _unknown("an ORDER BY in which rows at the same place cannot be looked for")
                chosen.append([])
                for number, one in enumerate(place.columns):
                    place.put([one], naming)
                    if works(_written(tree)):
                        chosen[-1].append(number)
            place.put([place.columns[number] for number in chosen[at]], naming)
        out.append(_written(tree))
    if any(chosen) and not works(out[1]):
        raise _unknown("an ORDER BY in which rows at the same place cannot be looked for")
    return out if any(chosen) else []


class _Place:
    """An expression that depends on an order, and what goes there instead. `ties` gives the condition under which rows
    that differ in some columns share a place."""

    def __init__(self, part: dict, columns: list[tuple[dict, str]], ties: Callable[[list[dict]], dict]):
        self.part, self.columns, self.ties = part, columns, ties
        self.before = {**part, "alias": ""}
        self.alias = part.get("alias", "")

    def put(self, columns: list[tuple[dict, str]], naming: bool) -> None:
        new = self.before
        if columns:
            said = _sql(f"'{TIED}'")
            if naming:
                for one, name in columns:
                    name = name.replace("'", "''")
                    said = _sql(
                        f"CASE WHEN __ties THEN '{TIED}{name}{TIED}' ELSE __other END",
                        ties=self.ties([one]),
                        other=said,
                    )
            new = _sql(
                "CASE WHEN __ties THEN error(__said) ELSE __value END",
                ties=self.ties([one for one, _ in columns]),
                said=said,
                value=self.before,
            )
        self.part.clear()
        self.part.update({**new, "alias": self.alias})


def _sql(text: str, **parts) -> dict:
    """An expression, in which `__name` stands for a part or for a list of parts or orders."""

    def filled(part):
        if isinstance(part, list):
            out = []
            for one in part:
                inside = one.get("expression", one) if isinstance(one, dict) else one
                many = parts.get(_hole(inside))
                if not isinstance(many, list):
                    out.append(filled(one))
                elif "null_order" in one or inside is one:
                    out += copy.deepcopy(many)
                else:
                    out += [{**one, "expression": copy.deepcopy(m)} for m in many]
            return out
        if not isinstance(part, dict):
            return part
        if (name := _hole(part)) in parts:
            return copy.deepcopy(parts[name])
        return {k: filled(v) for k, v in part.items()}

    return filled(copy.deepcopy(_template(text)))


@cache
def _template(text: str) -> dict:
    return parsed(f"SELECT {text}")["statements"][0]["node"]["select_list"][0]


def _hole(part) -> str:
    names = part.get("column_names") if isinstance(part, dict) else None
    return names[0][2:] if names and len(names) == 1 and names[0].startswith("__") else ""


def _places(tree: dict, needed: list[str], columns: list[str]) -> Iterator[_Place]:
    """Each order that chooses between rows, the innermost first, because what is put there is copied further out."""
    tables = {str(p.get(k)).lower() for p in _all(tree) if "table_name" in p for k in ("alias", "table_name")}
    tables |= {  # a subquery that is a table, not a value
        p["alias"].lower()
        for p in _all(tree)
        if p.get("type") == "SUBQUERY" and "class" not in p and p.get("alias")
    }
    names = dict.fromkeys(n.lower() for n in needed)
    for written in (p["column_names"] for p in _all(tree) if p.get("class") == "COLUMN_REF"):
        names |= dict.fromkeys(
            n.lower() for at, n in enumerate(written) if at or len(written) == 1 or n.lower() not in tables
        )
    names |= dict.fromkeys(n.lower() for p in _all(tree) for n in p.get("using_columns") or [])
    # A table's name on its own, as in to_json(v), is its whole row. So is * where only different rows are kept.
    whole_rows = bool(tables & names.keys()) or (
        any(p.get("class") == "STAR" for p in _all(tree))
        and any(
            p.get("type") == "SET_OPERATION_NODE"
            or p.get("aggregate_handling") == "FORCE_AGGREGATES"
            or (p.get("type") == "DISTINCT_MODIFIER" and not p.get("distinct_on_targets"))
            for p in _all(tree)
        )
    )
    if whole_rows:  # then a column that nobody names decides how many rows there are
        names |= dict.fromkeys(c.lower() for c in columns)
    aliases = {} if whole_rows else _numbers(tree, needed)
    yield from _in_node(tree["statements"][0]["node"], list(names), aliases, _compared(tree))


def _compared(tree: dict) -> dict[int, tuple[dict, set[int]]]:
    """What is only asked whether it is 1, at most 3, or between 2 and 4, with the places that decide the answer."""
    out = {}
    for part in _all(tree):
        kind = part.get("type")
        if kind in ("COMPARE_EQUAL", "COMPARE_LESSTHANOREQUALTO", "COMPARE_LESSTHAN"):
            asked, ends = part["left"], [part["right"]]
        elif part.get("class") == "BETWEEN" and kind == "COMPARE_BETWEEN":
            asked, ends = part["input"], [part["lower"], part["upper"]]
        else:
            continue
        numbers = {end.get("class") == "CONSTANT" and _whole(end) for end in ends}
        if kind == "COMPARE_LESSTHAN":  # below 3 is at most 2
            numbers = {number and number - 1 for number in numbers}
        if all(numbers):
            out[id(asked)] = (asked, numbers)
    return out


def _numbers(tree: dict, needed: list[str]) -> dict[str, set[int]]:
    """The names that a query only compares with whole numbers, with these numbers."""
    out, compared = {}, _compared(tree)
    others = {n.lower() for n in needed} | {
        n.lower() for p in _all(tree) for n in p.get("using_columns") or []
    }
    for part in _all(tree):
        if part.get("class") == "COLUMN_REF":
            if id(part) in compared:
                out.setdefault(part["column_names"][-1].lower(), set()).update(compared[id(part)][1])
                others |= {n.lower() for n in part["column_names"][:-1]}
            else:
                others |= {n.lower() for n in part["column_names"]}
    return {name: numbers for name, numbers in out.items() if name not in others}


def _in_node(node: dict, names: list[str], aliases: dict, compared: dict) -> Iterator[_Place]:
    for entry in (node.get("cte_map") or {}).get("map") or []:
        yield from _in_node(entry["value"]["query_node"], names, aliases, compared)
    for child in node.get("children") or []:
        yield from _in_node(child, names, aliases, compared)
    modifiers = {m["type"]: m for m in node.get("modifiers") or []}
    some = _limited(node)
    if node["type"] != "SELECT_NODE":
        if some:
            raise _unknown("LIMIT after UNION, INTERSECT or EXCEPT")
        return
    parts = list(_walk([v for k, v in node.items() if k not in ("cte_map", "children")]))
    for part in parts:
        if isinstance(part.get("node"), dict):
            yield from _in_node(part["node"], names, aliases, compared)
    for part in reversed(parts):  # what is inside comes after what is around it
        if part.get("class") == "FUNCTION" and (ties := _in_function(part)):
            yield _Place(part, [(part["arguments"][0]["expression"], _label(part))], ties)
    for part in parts:
        if part.get("ref_type") == "ASOF":
            table, ties = _tables(part["right"])[0], _of_a_moment(part)
            node["where_clause"] = node["where_clause"] or _sql("true")
            yield _Place(node["where_clause"], [(_column(table, n), n) for n in names], ties)
    columns = [(_column(table, n), n) for n in names for table in _tables(node.get("from_table"))]
    columns += [(_column(n), n) for n in names]
    items = [i for i in node["select_list"] if i.get("class") != "STAR"]
    keys = [k for k in node.get("group_expressions") or [] if k.get("class") != "CONSTANT"]
    columns += [
        ({**i, "alias": ""}, _label(i))
        for i in [*items, *keys]
        if not any(p.get("class") == "WINDOW" for p in _walk(i))
    ]
    for part in parts:
        if part.get("class") == "WINDOW" and _chooses(part):
            name = str(part["function_name"]).lower()
            if name in ("first_value", "first") and _from_the_first(part):
                value = part["arguments"][0]["expression"]
                yield _Place(part, [(value, _label(part))], _either(part, "orders", [value]))
                continue
            numbers = set()
            if name == "row_number" and id(part) in compared:
                numbers = compared[id(part)][1]
            elif name == "row_number":
                numbers = aliases.get(_called(part), set())
            yield _Place(part, columns, _in_window(part, numbers))
    if some:
        yield _Place(*_kept(node, modifiers, columns))


def _label(part: dict) -> str:
    named = [p["column_names"][-1] for p in _all(part) if p.get("class") == "COLUMN_REF"]
    return part.get("alias") or (named[-1] if named else "a value")


def _column(*names: str) -> dict:
    return {
        "class": "COLUMN_REF",
        "type": "COLUMN_REF",
        "alias": "",
        "query_location": 0,
        "column_names": [*names],
    }


def _called(item: dict) -> str:
    return (item.get("alias") or "").lower()


def _tables(part: dict | None) -> list[str]:
    """What the tables in a FROM are called."""
    if not part:
        return []
    if part.get("type") == "JOIN":
        return [*_tables(part["left"]), *_tables(part["right"])]
    return [n] if (n := part.get("alias") or part.get("table_name")) else []


def _chooses(window: dict) -> bool:
    """Whether the order of a window tells rows at the same place apart. For ranks and running totals over RANGE they
    count together."""
    name = str(window["function_name"]).lower()
    if not window.get("orders") or name in ("rank", "dense_rank", "percent_rank", "cume_dist"):
        return False
    return name in _PLACES or "_ROWS" in window["start"] + window["end"]


def _from_the_first(window: dict) -> bool:
    """Whether the first row of the order is in every frame."""
    return (
        window["start"] == "UNBOUNDED_PRECEDING"
        and "PRECEDING" not in window["end"]
        and window["exclude_clause"] == "NO_OTHER"
        and not window.get("filter_expr")
    )


_SHARED = "min(hash(__columns)) OVER (PARTITION BY __keys, __places) <> max(hash(__columns)) OVER (PARTITION BY __keys, __places)"
_FIRST = "rank() OVER (PARTITION BY __keys ORDER BY __orders)"
_LAST = f"{_FIRST} + count(*) OVER (PARTITION BY __keys, __places) - 1"


def _ordered(text: str, keys: list[dict], orders: list[dict]) -> Callable[[list[dict]], dict]:
    parts = {"keys": keys, "orders": orders, "places": [o["expression"] for o in orders]}
    parts = copy.deepcopy(parts)
    return lambda columns: _sql(text, columns=columns, **parts)


def _in_window(part: dict, numbers: set[int]) -> Callable[[list[dict]], dict]:
    name, text = str(part["function_name"]).lower(), _SHARED
    if numbers:  # rows elsewhere in the order have another number, whichever of them comes first
        near = " OR ".join(f"({_FIRST} <= {n} AND {_LAST} >= {n})" for n in sorted(numbers))
        text = f"({near}) AND {_SHARED}"
    elif name not in (
        "row_number",
        "ntile",
    ):  # the value of a row then depends on other rows, which may be left out
        text = (
            "count(DISTINCT hash(hash(__places), hash(__columns))) OVER (PARTITION BY __keys) "
            "<> count(DISTINCT hash(__places)) OVER (PARTITION BY __keys)"
        )
    return _ordered(text, part["partitions"], part["orders"])


def _kept(node: dict, modifiers: dict[str, dict], columns: list) -> tuple:
    """The first expression of an ORDER BY that keeps some rows, and when rows share the last place that is kept."""
    on = modifiers.get("DISTINCT_MODIFIER")
    limits = _LIMITS & modifiers.keys()
    if on is not None and limits:
        raise _unknown("DISTINCT together with LIMIT")
    named = {_called(i): i for i in node["select_list"] if _called(i)}

    def meant(expression: dict) -> dict:
        number = expression.get("class") == "CONSTANT" and _whole(expression)
        if number and number <= len(node["select_list"]):
            expression = node["select_list"][number - 1]
        elif len(expression.get("column_names") or []) == 1:
            expression = named.get(expression["column_names"][0].lower(), expression)
        return {**copy.deepcopy(expression), "alias": ""}

    orders = modifiers["ORDER_MODIFIER"]["orders"]
    for order in orders:
        order["expression"] = meant(order["expression"])
    if on is not None:
        ties = _ordered(f"{_FIRST} = 1 AND {_SHARED}", list(map(meant, on["distinct_on_targets"])), orders)
        return orders[0]["expression"], columns, ties
    text, limit = _SHARED, modifiers.get("LIMIT_MODIFIER") or {}
    if limits == {"LIMIT_MODIFIER"}:
        ends = [limit.get("limit"), limit.get("offset")]
        if all(e is None or _whole(e) for e in ends):
            before = _whole(ends[1]) if ends[1] else 0
            cuts = {before, before + _whole(ends[0])} if ends[0] else {before}
            near = " OR ".join(f"({_FIRST} <= {n} AND {_LAST} > {n})" for n in sorted(cuts))
            text = f"({near}) AND {_SHARED}"
    return orders[0]["expression"], columns, _ordered(text, [], orders)


def _either(part: dict, where: str, values: list[dict], name: str = "") -> Callable[[list[dict]], dict]:
    """Whether a value differs when rows at the same place are taken by the smallest or by the largest of the values
    themselves. That finds every difference, because nothing else decides between them."""
    ways = []
    for way in (("ASCENDING", "NULLS LAST"), ("DESCENDING", "NULLS FIRST")):
        one = {**copy.deepcopy(part), "alias": ""}
        orders = one["order_bys"]["orders"] if where == "order_bys" else one["orders"]
        orders += [
            {"type": way[0], "null_order": way[1], "expression": copy.deepcopy(v)}
            for v in values
            if v.get("class") != "CONSTANT"
        ]
        ways.append(one)
    return lambda _: _sql("__one IS DISTINCT FROM __other", one=ways[0], other=ways[1])


def _in_function(part: dict) -> Callable[[list[dict]], dict] | None:
    name = str(part["function_name"]).lower()
    values = [a["expression"] for a in part["arguments"]]
    if name in _BY_ORDER:  # the same as first(value ORDER BY by) over the rows that have both
        there = "__value IS NOT NULL AND __by IS NOT NULL" + (" AND __only" if part.get("filter") else "")
        down = "DESC" if "max" in name else "ASC"
        same = _sql(
            f"first(__value ORDER BY __by {down} NULLS LAST) FILTER (WHERE {there})",
            value=values[0],
            by=values[1],
            only=part.get("filter"),
        )
        return _either(same, "order_bys", values[:1])
    if name in _ORDERED and (part.get("order_bys") or {}).get("orders"):
        return _either(part, "order_bys", values)
    return None


def _asof_keys(join: dict) -> list[dict]:
    """The columns of the right table by which an ASOF JOIN finds its row."""
    table = (_tables(join["right"]) or [""])[0]
    if join["right"]["type"] == "JOIN" or not table:
        raise _unknown("an ASOF JOIN with more than one table on its right")
    if join.get("using_columns"):
        return [_column(table, name) for name in join["using_columns"]]
    condition, out = join["condition"], []
    for part in condition["children"] if condition["class"] == "CONJUNCTION" else [condition]:
        sides = [part.get("left"), part.get("right")]
        mine = [s for s in sides if (refs := _refs(s)) and all(r[0].lower() == table.lower() for r in refs)]
        others = [
            s
            for s in sides
            if s not in mine and all(r[0] and r[0].lower() != table.lower() for r in _refs(s))
        ]
        if part["class"] != "COMPARISON" or len(mine) != 1 or len(others) != 1:
            raise _unknown(
                "an ASOF JOIN whose conditions do not each name a column of both tables, such as v.day <= p.day"
            )
        out += mine
    return out


def _refs(part) -> list[list[str]]:
    return [
        p["column_names"] if len(p["column_names"]) > 1 else ["", *p["column_names"]]
        for p in _all(part or {})
        if p.get("class") == "COLUMN_REF"
    ]


def _of_a_moment(join: dict) -> Callable[[list[dict]], dict]:
    """Whether the right table of an ASOF JOIN has another row with the keys and the moment of the one that was found."""
    table, keys, other = _tables(join["right"])[0], _asof_keys(join), "__other_row"
    right = {**copy.deepcopy(join["right"]), "alias": other}

    def renamed(part):
        if isinstance(part, list):
            return [renamed(one) for one in part]
        if not isinstance(part, dict):
            return part
        names = part.get("column_names")
        if names and len(names) > 1 and names[0].lower() == table.lower():
            return {**part, "column_names": [other, *names[1:]]}
        return {k: renamed(v) for k, v in part.items()}

    def ties(columns: list[dict]) -> dict:
        same = " AND ".join(f"__mine{n} = __their{n}" for n in range(len(keys)))
        pairs = {f"mine{n}": key for n, key in enumerate(keys)}
        pairs |= {f"their{n}": key for n, key in enumerate(renamed(keys))}
        out = _sql(
            f"EXISTS (SELECT 1 FROM x WHERE {same} AND hash(__columns) <> hash(__others))",
            columns=columns,
            others=renamed(columns),
            **pairs,
        )
        next(p for p in _all(out) if p.get("type") == "SELECT_NODE")["from_table"] = right
        return out

    return ties


# ---- which row an answer belongs to


def numbered(query: str, names: list[str], columns: list[str]) -> tuple[str, str] | None:
    """The query with one more column that hands on the number of each row of the first table, and what it is called.
    None when the query has a form in which that cannot be written."""
    name = NUMBER
    while name in query.lower() or name in map(str.lower, columns):
        name += "_"
    tree = parsed(query)
    for node, _ in _path(tree, names)[1]:
        called = _leftmost(node)
        called = str(called.get("alias") or called.get("table_name") or "").lower()
        if any(p.get("class") == "STAR" and p.get("columns") for p in _walk(node["select_list"])):
            return None
        reference = {
            "class": "COLUMN_REF",
            "type": "COLUMN_REF",
            "alias": "",
            "query_location": 0,
            "column_names": [name],
        }
        if not any(
            i.get("class") == "STAR" and (i.get("relation_name") or "").lower() in ("", called)
            for i in node["select_list"]
        ):
            node["select_list"].append(reference)
        if node.get("group_expressions"):
            if len(node.get("group_sets") or []) != 1:
                return None
            node["group_sets"][0].append(len(node["group_expressions"]))
            node["group_expressions"].append(reference)
    try:
        return _written(tree), name
    except duckdb.Error:
        return None
