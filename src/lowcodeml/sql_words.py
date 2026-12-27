"""Mistakes in a query in plain words, and the words that the page offers while somebody writes one."""

from __future__ import annotations

import difflib
import functools
import re

import duckdb

from .portable import PipelineError

_KINDS = {
    "text": ("VARCHAR", "STRING_LITERAL", "ENUM"),
    "a whole number": ("INT", "UINT", "HUGE", "BIGINT", "SMALLINT", "TINYINT", "UBIGINT"),
    "a number": ("DOUBLE", "FLOAT", "DECIMAL", "BIGNUM"),
    "yes/no": ("BOOL",),
    "a date and time": ("TIMESTAMP",),
    "a date": ("DATE",),
    "a time": ("TIME",),
}
_STARTS = ("SELECT", "FROM", "WHERE", "GROUP", "HAVING", "ORDER", "LIMIT", "WITH", "JOIN", "LEFT", "DISTINCT")

_ALSO = {"average": "avg", "mean": "avg", "total": "sum", "highest": "max", "lowest": "min", "len": "length"}

# What the page suggests: the way to write it, and what it gives.
FUNCTIONS = {
    "count(*)": "number of rows",
    "count(DISTINCT x)": "how many different values",
    "sum(x)": "total",
    "avg(x)": "average",
    "min(x)": "lowest",
    "max(x)": "highest",
    "median(x)": "middle value",
    "mode(x)": "most common value",
    "stddev(x)": "spread around the average",
    "quantile_cont(x, 0.9)": "value that 90% stay below",
    "corr(x, y)": "correlation of two columns",
    "string_agg(x, ', ')": "values joined into one text",
    "any_value(x)": "one of the values",
    "round(x, 2)": "rounded to 2 decimals",
    "abs(x)": "without the minus sign",
    "floor(x)": "rounded down",
    "ceil(x)": "rounded up",
    "ln(x)": "natural logarithm",
    "greatest(x, y)": "the larger of two",
    "least(x, y)": "the smaller of two",
    "coalesce(x, 0)": "0 where x is blank",
    "nullif(x, 0)": "blank where x is 0",
    "TRY_CAST(x AS DOUBLE)": "text as a number, blank if it is none",
    "TRY_CAST(x AS DATE)": "text as a date, blank if it is none",
    "date_trunc('month', x)": "first day of the month",
    "year(x)": "year of a date",
    "month(x)": "month of a date, 1 to 12",
    "dayname(x)": "day of the week",
    "date_diff('day', x, y)": "days from x to y",
    "strftime(x, '%Y-%m')": "date written as text",
    "lower(x)": "text without capitals",
    "upper(x)": "text in capitals",
    "trim(x)": "text without spaces around it",
    "length(x)": "number of letters",
    "replace(x, 'a', 'b')": "a replaced by b",
    "contains(x, 'a')": "whether text contains a",
    "starts_with(x, 'a')": "whether text starts with a",
    "split_part(x, '-', 1)": "the part before the first -",
    "concat(x, ' ', y)": "texts put together",
    "row_number() OVER (ORDER BY x)": "number of the row in an order",
    "lag(x) OVER (ORDER BY y)": "value of the row before",
    "CASE WHEN x > 0 THEN 'yes' ELSE 'no' END": "one value or another",
}


STOPPED = (
    "The query met a value that it cannot work with. Which one is not sent. Use TRY_CAST in place of CAST, and "
    "leave out rows that do not fit with WHERE."
)
NOT_RUN = (
    "The query cannot run as it is written. Check the names of the columns and what each function works on."
)


@functools.cache
def words() -> dict:
    """The names that need quotes as a column, and the functions to suggest."""
    with duckdb.connect(":memory:") as connection:
        found = connection.execute(
            "SELECT keyword_name FROM duckdb_keywords() WHERE keyword_category <> 'unreserved' ORDER BY 1"
        ).fetchall()
    return {"reserved": [name for (name,) in found], "functions": FUNCTIONS}


def plain_name(name: str) -> str:
    """A name as people write it: in quotes only where SQL needs them."""
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) and name.lower() not in _reserved():
        return name
    return '"' + name.replace('"', '""') + '"'


@functools.cache
def _reserved() -> frozenset[str]:
    return frozenset(words()["reserved"])


def unreadable(sql: str, message: str, position: int | None) -> PipelineError:
    """For SQL that is no SQL. `position` counts bytes, as DuckDB does."""
    at = len(sql.encode()[:position].decode(errors="ignore")) if position is not None else None
    found = re.search(r'at or near "(.*)"$', message, re.S)
    if at is None or not found:
        hint = " A ' or \" that opens a text or a name is never closed." if "unterminated" in message else ""
        return PipelineError(f"The SQL cannot be read: {message}.{hint}", "sql", _place(sql, at, ""))
    near = found[1]
    before = sql[:at].rstrip()
    after = _without_comments(sql[at + len(near) :]).strip(" \t\r\n;")
    said, instead = f'The SQL cannot be read: syntax error at "{near}".', None
    last = re.search(r"\w+$", before)  # in "SELECT a FORM t" DuckDB stumbles over t, not over FORM
    typed = [w for w in (near, last[0] if last else "") if w.upper() not in _STARTS]
    close = next(
        ((w, c[0]) for w in typed if (c := difflib.get_close_matches(w.upper(), _STARTS, 1, 0.75))), None
    )
    if close:
        at = at if close[0] == near else len(before) - len(close[0])
        near, instead = close
        said = f'The SQL cannot be read: syntax error at "{near}". Did you mean {instead}?'
    elif not after and _missing(before + near):
        said = "The SQL cannot be read: a bracket is never closed."
    elif not after:
        said = f'The SQL cannot be read: syntax error at the end. Something is missing after "{near}".'
    elif near == "," or before.endswith(","):
        said += " There is a comma too many."
    else:
        said += " A comma, a quote or a word such as AND may be missing before it."
    return PipelineError(said, "sql", _place(sql, at, near, instead))


def explained(
    error: duckdb.Error, sql: str = "", columns: dict[str, list[str]] | None = None, careful: bool = False
) -> PipelineError:
    """What is wrong in a query that could be read. `columns` are those of every table of the project. With `careful`
    nothing that DuckDB says about the rows is passed on, because it can name a value."""
    if isinstance(error, duckdb.OutOfMemoryException):
        return PipelineError(
            "The query needs more memory than it may use. Read fewer columns or rows.", "memory"
        )
    if isinstance(error, duckdb.InterruptException):
        return PipelineError("The query took too long and was stopped.", "slow")
    # These two come before any row is read.
    if careful and not isinstance(error, duckdb.BinderException | duckdb.CatalogException):
        return PipelineError(STOPPED, "sql")
    raw = str(error)
    if found := re.search(r"Table with name (.*?) does not exist", raw):
        return _no_table(found[1], list(columns or {}), sql)
    for pattern, answer in _ANSWERS:
        if found := re.search(pattern, raw, re.S):
            text, near, instead = answer(found, sql, columns or {})
            return PipelineError(text, "sql", _place(sql, _find(sql, near), near, instead))
    if careful:
        return PipelineError(NOT_RUN, "sql")
    message = " ".join(raw.split("\n\nLINE ")[0].split())
    return PipelineError(f"SQL: {message[:500]}", "sql")


def _other_clock(found: re.Match, sql: str, columns: dict) -> tuple[str, str, None]:
    text = (
        "Times with and without a time zone meet here. Say in which zone those without one are: "
        "timezone('Europe/Berlin', the_column). For the day of a time with a zone write date_trunc('day', the_column)."
    )
    return text, "", None


def two_clocks(sql: str, said: str, at: int, zone: str) -> PipelineError:
    """For times without a zone beside times with one."""
    text = f"{said} has" if said else "One of the columns has"
    return PipelineError(
        f"{text} times without a time zone, and here they meet times in a zone. In which zone are they? Choose it as the "
        f"type of the column on the Data page, or write it here: timezone('{zone}', {said or 'the_column'}).",
        "sql",
        _place(sql, at if said else None, said),
    )


def two_units(sql: str, sides: list[tuple[str, str]], node: dict) -> PipelineError:
    """For lengths of time in two units."""
    (one, unit), (other, second) = sides[:2]
    return PipelineError(
        f"{one or 'One column'} holds {unit}, and {other or 'the other'} holds {second}, so the same number does not mean the "
        f"same. Bring one of them to the unit of the other in the query, such as {one or 'took'} * 60.",
        "sql",
        _place(sql, node.get("query_location") if one else None, one),
    )


def _no_table(name: str, known: list[str], sql: str) -> PipelineError:
    close = _closest(name, known)
    if not close:  # names that ran into each other, such as trainUSUBJID
        close = next((k for k in sorted(known, key=len)[::-1] if name.lower().startswith(k.lower())), None)
    text = f"No table named '{name}'."
    text += f" Did you mean {close}?" if close else ""
    text += f" Tables: {', '.join(known) or 'none yet'}."
    details = _place(sql, _find(sql, name), name, plain_name(close) if close else None)
    return PipelineError(text, "not_found", details)


# ---- one answer for each kind of mistake: (what to say, the word it is about, what to write instead)


def _no_column(found, sql: str, columns: dict) -> tuple:
    name = found[1]
    own = (
        re.findall(r'"([^"]+)"', raw.split("andidate bindings", 1)[1])
        if "andidate" in (raw := found.string)
        else []
    )
    used = [t for t in columns if _find(sql, t) is not None]
    all_ = list(dict.fromkeys([*(c for t in used for c in columns[t]), *own]))
    text = f'There is no column "{name}".'
    if close := _closest(name, all_):
        return f'{text} Did you mean "{close}"?', name, plain_name(close)
    if having := [t for t in columns if t not in used and name.lower() in map(str.lower, columns[t])]:
        return f"{text} {having[0]} has it, but that table is not in the query.", name, None
    if f'"{name}"' in sql:
        text += f" If it is a text, write it in single quotes: '{name}'."
        return text, name, "'" + name.replace("'", "''") + "'"
    return text, name, None


def _no_table_here(found, sql: str, columns: dict) -> tuple:
    name = found[1]
    known = next((t for t in columns if t.lower() == name.lower()), None)
    more = "Add it after FROM or with JOIN." if known else "Use the name or the short name given after FROM."
    return f'"{name}" is used, but it is not one of the tables of this query. {more}', name, None


def _two_tables(found, sql: str, columns: dict) -> tuple:
    options = re.findall(r"'([^']+)'", found[2])
    return (
        f'"{found[1]}" is in more than one table. Say which one you mean: {" or ".join(options)}.',
        found[1],
        options[0] if options else None,
    )


def _not_grouped(found, sql: str, columns: dict) -> tuple:
    name = found[1]
    text = f'"{name}" can have many values in one group. Add it to GROUP BY, or summarize it, such as max({name}).'
    return text, name, f"max({plain_name(name)})"


def _no_function(found, sql: str, columns: dict) -> tuple:
    name = found[1]
    known = {re.match(r"\w+", f)[0].lower() for f in FUNCTIONS}
    close = _closest(name, [*_ALSO, *sorted(known)])
    close = _ALSO.get(close, close) or found[2]
    return f"There is no function {name}().{f' Did you mean {close}()?' if close else ''}", name, close


def _wrong_kind(found, sql: str, columns: dict) -> tuple:
    name, given = found[1], [_kind(k) for k in re.split(r",\s*(?![^(]*\))", found[2]) if k.strip()]
    if not name[0].isalnum() and len(given) == 2:
        text = f"{name} does not work with {given[0]} and {given[1]}."
    else:
        text = f"{name}() does not work with {' and '.join(given) or 'nothing in its brackets'}."
    if "text" in given:
        text += " If the text holds numbers, use TRY_CAST(column AS DOUBLE)."
    elif "yes/no" in given:
        text += " To count yes as 1 and no as 0, use CAST(column AS INTEGER)."
    return text, name, None


def _compared(found, sql: str, columns: dict) -> tuple:
    a, b = _kind(found[1]), _kind(found[2])
    text = f"{a[0].upper()}{a[1:]} is compared with {b}."
    if "text" in (a, b):
        text += " Write a text in single quotes, such as '3'. If a column holds numbers as text, use TRY_CAST(column AS DOUBLE)."
    return text, "", None


def _converted(found, sql: str, columns: dict) -> tuple:
    return f"Could not convert '{found[1]}' to {_kind(found[2])}.", found[1], None


def _summary_too_early(found, sql: str, columns: dict) -> tuple:
    text = (
        "WHERE looks at one row at a time, so it cannot use a summary such as count(*). "
        "Put that condition in HAVING, after GROUP BY."
    )
    return text, "WHERE", None


_ANSWERS = [
    (r"without an explicit time zone has been disabled", _other_clock),
    (r'Table "[^"]*" does not have a column named "([^"]+)"', _no_column),
    (r'Referenced column "([^"]+)"', _no_column),
    (r'Referenced table "([^"]+)" not found', _no_table_here),
    (r'Ambiguous reference to column name "([^"]+)" \(use: (.*)\)', _two_tables),
    (r'column "([^"]+)" must appear in the GROUP BY', _not_grouped),
    (r'Function with name (\S+) does not exist!(?:.*Did you mean "(\w+)")?', _no_function),
    (r"No function matches the given name and argument types '([^(]+)\((.*?)\)'\. ", _wrong_kind),
    (r"Cannot compare values of type (\S+) and type (\S+)", _compared),
    (r"Could not convert string '(.*?)' to (\w+)", _converted),
    (r"WHERE clause cannot contain aggregates", _summary_too_early),
    (
        r'(?:invalid|field) .*?field format: "(.*?)"',
        lambda f, *_: (f"'{f[1]}' is not a date. Write dates as '2024-12-31'.", f[1], None),
    ),
    (
        r"same number of result columns",
        lambda *_: ("UNION needs the same number of columns in every part.", "UNION", None),
    ),
]


# ---- helpers


def _kind(name: str) -> str:
    plain = name.strip().upper()
    return next((word for word, starts in _KINDS.items() if plain.startswith(starts)), name.strip().lower())


def _closest(name: str, known: list[str]) -> str | None:
    folded = {k.lower(): k for k in reversed(known)}
    close = difflib.get_close_matches(name.lower(), folded, 1, 0.75)
    return folded[close[0]] if close else None


def _find(sql: str, word: str) -> int | None:
    """Where a word stands on its own, first as it is spelled and then with other capitals."""
    if not word:
        return None
    own = rf"(?<!\w){re.escape(word)}(?!\w)"
    found = re.search(own, sql) or re.search(own, sql, re.I)
    return found.start() if found else None


def _place(sql: str, at: int | None, near: str, instead: str | None = None) -> list[dict]:
    """The place of a mistake, for the page to mark and for people to read."""
    if at is None:
        return []
    if near and instead and sql[at - 1 : at] == '"' and sql[at + len(near) : at + len(near) + 1] == '"':
        at, near = at - 1, f'"{near}"'
    start = sql.rfind("\n", 0, at) + 1
    place = {"line": sql.count("\n", 0, at) + 1, "column": at - start + 1, "near": near}
    return [place | ({"instead": instead} if instead else {})]


def _without_comments(sql: str) -> str:
    return re.sub(r"--[^\n]*|/\*.*?\*/", "", sql, flags=re.S)


def _missing(sql: str) -> bool:
    plain = re.sub(r"'[^']*'|\"[^\"]*\"", "", sql)
    return plain.count("(") > plain.count(")")
