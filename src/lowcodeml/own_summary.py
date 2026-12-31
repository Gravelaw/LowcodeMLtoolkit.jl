"""Summaries that somebody writes: one DuckDB SQL expression that gives one value for each group of rows, such as
max(heart_rate) - min(heart_rate).

The text is read by DuckDB's own parser and walked piece by piece. Only what is on the lists here gets through, and what
runs is written anew from the tree, never the text itself. So it reads the group and nothing else: no file, no other table,
no setting, and nothing that gives another value the next time.
"""

from __future__ import annotations

import difflib
from collections.abc import Callable, Iterator
from dataclasses import dataclass

import duckdb

from . import one_row, sql
from .portable import PipelineError
from .store_files import quoted

LONGEST = 2000  # letters
MOST = 50  # own summaries of one table
BY = ("person", "assistant", "saved")  # who added one
# Their answer does not depend on the order of the rows, so it is the same each time.
TOTALS = one_row._TOTALS | {
    *("quantile_disc", "corr", "covar_samp", "covar_pop", "regr_slope", "regr_intercept", "regr_r2"),
    *("skewness", "kurtosis", "mad", "product", "geometric_mean", "geomean", "entropy"),
}
_SIGNS = {
    *("+", "-", "*", "/", "//", "%", "^", "**", "||", "~~", "!~~", "~~*", "!~~*", "~"),
}
_OF_A_ROW = _SIGNS | {
    *(
        "abs",
        "round",
        "floor",
        "ceil",
        "ceiling",
        "trunc",
        "sqrt",
        "cbrt",
        "exp",
        "ln",
        "log",
        "log2",
        "log10",
    ),
    *("pow", "power", "sign", "mod", "greatest", "least", "nullif", "if", "isfinite", "isinf", "isnan", "pi"),
    *("sin", "cos", "tan", "asin", "acos", "atan", "atan2", "radians", "degrees", "fdiv", "fmod"),
    *("lower", "upper", "trim", "ltrim", "rtrim", "length", "len", "left", "right", "substring", "substr"),
    *("replace", "contains", "starts_with", "ends_with", "prefix", "suffix", "concat", "split_part"),
    *("regexp_matches", "regexp_extract", "regexp_replace", "like_escape", "not_like_escape"),
    *(
        "year",
        "month",
        "day",
        "hour",
        "minute",
        "second",
        "quarter",
        "week",
        "weekday",
        "dayofweek",
        "isodow",
    ),
    *("dayofyear", "dayofmonth", "epoch", "epoch_ms", "date_part", "datepart", "date_diff", "datediff"),
    *("date_sub", "datesub", "date_trunc", "datetrunc", "make_date", "last_day", "to_years", "to_months"),
    *("to_weeks", "to_days", "to_hours", "to_minutes", "to_seconds", "try_strptime", "strptime"),
}
_ANEW = {
    *(
        "random",
        "uuid",
        "gen_random_uuid",
        "uuidv4",
        "uuidv7",
        "now",
        "today",
        "current_date",
        "get_current_time",
    ),
    *("current_time", "current_timestamp", "localtime", "localtimestamp", "transaction_timestamp", "setseed"),
    *("get_current_timestamp", "current_localtime", "current_localtimestamp", "txid_current", "nextval"),
}
_BY_ORDER = {
    *(
        "first",
        "last",
        "any_value",
        "arbitrary",
        "arg_max",
        "arg_min",
        "argmax",
        "argmin",
        "max_by",
        "min_by",
    ),
    *("mode", "list", "array_agg", "string_agg", "group_concat", "listagg"),
}
_PIECES = {
    "BETWEEN",
    "CASE",
    "CAST",
    "COLUMN_REF",
    "COMPARISON",
    "CONJUNCTION",
    "CONSTANT",
    "FUNCTION",
    "OPERATOR",
}
_PIECES |= {"TYPE"}
_OPERATORS = {
    *("OPERATOR_NOT", "OPERATOR_IS_NULL", "OPERATOR_IS_NOT_NULL", "OPERATOR_COALESCE"),
    *("COMPARE_IN", "COMPARE_NOT_IN"),
}
_START = "SELECT "


@dataclass(frozen=True)
class Own:
    sql: str  # as it runs, with the names as the table has them
    columns: tuple[str, ...]  # what it reads, in the order of the text
    uses: tuple[tuple[str, str], ...] = ()  # each function over the group, with a column that it reads


def refused(text: str, code: str = "sql", at: dict | None = None) -> PipelineError:
    """`at`: the letters it is about, {from, to, near} and perhaps `instead`."""
    return PipelineError(text, code, [at] if at else None)


def read(text: str, columns: list[str], alias: str = "", rename: dict[str, str] | None = None) -> Own:
    """Check an expression and write it anew. `columns` are those of the table, or tables, that it may read. `alias`
    stands before each of them, for a query in which several tables have a column of that name."""
    if not isinstance(text, str) or not (text := text.strip().rstrip(";").strip()):
        raise refused("Write the summary first, such as max(x) - min(x).")
    if len(text) > LONGEST:
        raise refused(
            f"This is longer than {LONGEST:,} letters. Split it into several summaries.", "too_large"
        )
    query = _START + text
    parsed = sql.syntax(query)
    if parsed["error"]:
        if parsed.get("error_type") == "parser":
            found = sql.unreadable(query, parsed["error_message"], int(parsed.get("position", 0)))
            said = str(found).replace("The SQL cannot be read", "This cannot be read")
            raise refused(said, "sql", _moved(query, found.details))
        raise refused(_ONLY, "forbidden")
    if len(parsed["statements"]) != 1:
        raise refused(_ONLY, "forbidden")
    node = parsed["statements"][0]["node"]
    if node.get("type") != "SELECT_NODE" or (node.get("from_table") or {}).get("type") != "EMPTY":
        raise refused(_ONLY, "forbidden")
    others = ("modifiers", "where_clause", "group_expressions", "group_sets", "having", "sample", "qualify")
    if any(node.get(k) for k in others) or node["cte_map"]["map"]:
        raise refused(_ONLY, "forbidden")
    if len(node["select_list"]) != 1:
        raise refused("One summary gives one value. Add a second one for the part after the comma.")
    [tree] = node["select_list"]
    tree["alias"] = ""
    known = {c.lower(): c for c in columns}
    reads: list[str] = []
    seen = {"total": False, "bare": None}
    uses: list[tuple[str, str]] = []

    def place(part: dict, near: str) -> dict:
        at = len(query.encode()[: part.get("query_location", 0)].decode(errors="ignore")) - len(_START)
        found = text.lower().find(near.lower(), max(at, 0))
        at = found if found >= 0 else max(at, 0)
        return {"from": at, "to": at + len(near), "near": near}

    def walk(part, inside: str) -> None:
        if isinstance(part, list):
            for one in part:
                walk(one, inside)
            return
        if not isinstance(part, dict):
            return
        kind = part.get("class")
        if kind == "COLUMN_REF":
            return column(part, inside)
        if kind is not None and kind not in _PIECES:
            raise refused(
                _NOT_HERE.get(kind, "This part cannot stand in a summary."), "forbidden", place(part, "")
            )
        if kind == "OPERATOR" and part["type"] not in _OPERATORS:
            raise refused(
                "Lists and brackets such as x[1] cannot stand in a summary.", "forbidden", place(part, "")
            )
        if kind == "FUNCTION":
            inside = function(part, inside)
        for key, one in part.items():
            if key != "type_expr":  # what chooses or orders the rows is not calculated with
                walk(one, "rows" if inside and key in ("filter", "order_bys") else inside)

    def column(part: dict, inside: str) -> None:
        names = part["column_names"]
        if len(names) > 1:
            raise refused(
                f"Write {names[-1]} alone, without '{names[0]}.' in front. A summary reads the columns of its own table.",
                "forbidden",
                place(part, names[0]),
            )
        name = known.get(names[0].lower())
        if name is None:
            if names[0].lower() in _ANEW:
                raise refused(_changes(names[0]), "forbidden", place(part, names[0]))
            near = difflib.get_close_matches(names[0].lower(), known, n=1, cutoff=0.6)
            hint = f" Did you mean {known[near[0]]}?" if near else ""
            at = place(part, names[0])
            if near:
                at["instead"] = quoted_if_needed(known[near[0]])
            raise refused(f"There is no column {names[0]}.{hint}", "column_missing", at)
        name = (rename or {}).get(name, name)
        if name not in reads:
            reads.append(name)
        if not inside and seen["bare"] is None:
            seen["bare"] = place(part, names[0])
        if inside and (inside, name) not in uses:
            uses.append((inside, name))
        part["column_names"] = [alias, name] if alias else [name]

    def function(part: dict, inside: str) -> str:
        """The function over the whole group that reads what stands in its brackets, if there is one."""
        name = str(part["function_name"]).lower()
        if part.get("schema") or part.get("catalog"):
            front = part.get("schema") or part.get("catalog")
            raise refused(f"Write {name}({front}), not {front}.{name}().", "sql", place(part, front))
        if name in TOTALS:
            if inside:
                raise refused(
                    f"{name}( ) stands inside another summary. Each one reads the rows of the group, so they cannot be nested.",
                    "sql",
                    place(part, name),
                )
            seen["total"] = True
            return name
        if name in _ANEW:
            raise refused(_changes(f"{name}()"), "forbidden", place(part, name))
        if name in _BY_ORDER:
            raise refused(
                f"{name}() depends on the order of the rows, and two rows can be equal in it. Choose first, last or most "
                "common from the summaries instead.",
                "forbidden",
                place(part, name),
            )
        if name not in _OF_A_ROW:
            close = difflib.get_close_matches(name, [*TOTALS, *(_OF_A_ROW - _SIGNS)], n=1, cutoff=0.75)
            at = place(part, name)
            if close:
                at["instead"] = close[0]
            hint = (
                f" Did you mean {close[0]}()?"
                if close
                else " A summary can only calculate with the rows of its group."
            )
            raise refused(f"{name}() is not available here.{hint}", "forbidden", at)
        if part.get("filter") or (part.get("order_bys") or {}).get("orders") or part.get("distinct"):
            raise refused(
                f"FILTER, ORDER BY and DISTINCT belong to a summary such as avg( ), not to {name}()."
            )
        return inside

    walk(tree, "")
    if seen["bare"] and (seen["total"] or reads):
        said = "This gives one value per row. Put avg( ) or max( ) around it."
        if seen["total"]:
            near = seen["bare"]["near"]
            said = f"{near} has a value in each row, beside a summary of all rows. Put avg( ) or max( ) around it."
        raise refused(said, "each_row" if not seen["total"] else "sql", seen["bare"])
    if not reads:
        raise refused("This reads no column. The number of rows is added anyway.")
    return Own(_written(parsed), tuple(reads), tuple(uses))


_ONLY = (
    "Only one calculation can stand here, such as max(x) - min(x). It reads the rows of its group: no files, no other tables "
    "and no settings."
)
_NOT_HERE = {
    "SUBQUERY": "A summary cannot read another table. It has the rows of its group.",
    "WINDOW": "OVER belongs to a query. A summary has the rows of its group already.",
    "STAR": "Name one column. * only stands in count(*).",
    "LAMBDA": "Lists cannot stand in a summary.",
}


def _changes(name: str) -> str:
    return f"{name} gives another value each time, so the result could not be repeated. Use a date of the table instead."


def _moved(query: str, places: list[dict]) -> dict | None:
    """A place that is told by line and column, counted in the text without what stands before it."""
    if not places:
        return None
    [place] = places
    before = sum(len(line) for line in query.splitlines(keepends=True)[: place["line"] - 1])
    at = max(0, before + place["column"] - 1 - len(_START))
    out = {"from": at, "to": at + len(place["near"]), "near": place["near"]}
    return out | ({"instead": place["instead"]} if "instead" in place else {})


def _written(parsed: dict) -> str:
    return one_row._written(parsed).strip().rstrip(";").removeprefix(_START).strip()


def quoted_if_needed(name: str) -> str:
    return name if name.isidentifier() and name.isascii() and name.lower() == name else quoted(name)


# ---- the list in a recipe


def checked(own: list | None) -> list[dict] | None:
    """The own summaries of a link, as they were given. Which columns there are is checked later."""
    if not own:
        return None
    if not isinstance(own, list) or not all(isinstance(o, dict) for o in own):
        raise PipelineError(
            'own is a list of summaries, such as [{"name": "range", "sql": "max(x) - min(x)"}].'
        )
    if len(own) > MOST:
        raise PipelineError(f"At most {MOST} own summaries fit into one table.", "too_large")
    out = []
    for one in own:
        if unknown := one.keys() - {"name", "sql", "by", "saved"}:
            raise PipelineError(f"Unknown setting of an own summary: {', '.join(sorted(unknown))}.")
        name = str(one.get("name") or "").strip()
        if not name or len(name) > 100 or name.startswith("__") or not name.isprintable():
            raise PipelineError(
                "Give each own summary a name of at most 100 letters. It names the new column.", "name"
            )
        if name.lower() in {o["name"].lower() for o in out}:
            raise PipelineError(
                f"Two own summaries are called {name}. Give one of them another name.", "exists"
            )
        by = one.get("by") if one.get("by") in BY else "person"
        out.append({"name": name, "sql": str(one.get("sql") or ""), "by": by})
        if isinstance(one.get("saved"), dict):
            out[-1]["saved"] = {
                k: one["saved"][k] for k in ("name", "version", "checksum") if k in one["saved"]
            }
    return out


def number(how: str | None) -> int | None:
    """2 for "own 2", as the third own summary is called among the new columns."""
    way, _, place = (how or "").partition(" ")
    return int(place) if way == "own" and place else None


def each(own: list[dict] | None, columns: list[str]) -> Iterator[tuple[dict, Own]]:
    for one in own or []:
        try:
            yield one, read(one["sql"], columns)
        except PipelineError as error:
            raise PipelineError(
                f"Your summary {one['name']}: {error}", "own_summary", [{"own": one["name"]}]
            ) from error


def gives(run: Callable[[str], duckdb.DuckDBPyRelation], own: Own, source: str) -> tuple[str, bool]:
    """The kind of value that comes out, and whether it can be endless or no number. No row is read."""
    kind = run(f"SELECT {own.sql} AS v FROM {source}").types[0].id
    if kind == "boolean":
        return "yes/no", False
    if kind in ("varchar", "enum"):
        return "text", False
    if kind.startswith("timestamp") or kind == "date":
        return "date", False
    if ("int" in kind and kind != "interval") or kind in ("double", "float", "decimal"):
        return "number", kind in ("double", "float")
    raise refused(
        f"This gives {'a length of time' if kind == 'interval' else kind}, which no column can hold. "
        "Use date_diff('day', first, second) for the days between two dates."
    )
