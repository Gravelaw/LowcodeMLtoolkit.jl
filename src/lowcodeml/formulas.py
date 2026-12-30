"""Help while a formula is written: what each function does, and at once what a formula gives or what is wrong."""

from __future__ import annotations

import ast
import difflib
import re

import polars as pl

from . import data as tables
from . import portable as core
from .portable import ROW, PipelineError
from .project import Store
from .words import plural

LOOK_AT = 1000  # rows, so that the answer comes while somebody types
SHOWN = 5

# name: (how to write it, what it gives). In the first, {number}, {date}, {text} stand for a column of that kind, {date2}
# and {number2} for a second one. The page and `functions` put the columns of the table there.
HELP = {
    "abs": ("abs({number})", "the number without its sign"),
    "amount": ("amount({text})", "the number in a text with a currency, such as €1.50"),
    "average": ("average({number}, {number2})", "the average of the values in a row that are not blank"),
    "ceil": ("ceil({number})", "the next whole number above"),
    "concat": ('concat({text}, " ", {number})', "texts one after the other"),
    "contains": ('contains({text}, "a")', "whether the text holds these letters"),
    "cut": ("cut({text}, 1, 3)", "the letters from one place to another, here the first three"),
    "date": ('{date} >= date("2024-02-01")', "a fixed date, written as year-month-day"),
    "day": ("day({date})", "the day of the month"),
    "day_of_year": ("day_of_year({date})", "the day of the year, 1 to 366"),
    "days_between": ("days_between({date}, {date2})", "days from the first date to the second"),
    "distance_km": (
        "distance_km({latitude}, {longitude}, 48.8566, 2.3522)",
        "kilometres between two places, in a straight line over the surface: latitude and longitude of each, in degrees",
    ),
    "ends_with": ('ends_with({text}, "a")', "whether the text ends with these letters"),
    "exp": ("exp({number})", "e to the power of the number"),
    "extract": ('extract({text}, "([A-Za-z]+)")', "the part of the text that a pattern finds in brackets"),
    "filled": ("filled({number}, {number2})", "how many of these columns have a value in the row"),
    "floor": ("floor({number})", "the next whole number below"),
    "from_unix": ("from_unix({number})", "date and time from seconds since 1970"),
    "hour": ("hour({time})", "the hour, 0 to 23"),
    "hours_between": ("hours_between({date}, {date2})", "hours from the first moment to the second"),
    "if_else": (
        'if_else({number} > 0, "yes", "no")',
        "one value where a test is true, another where it is not",
    ),
    "if_missing": ("if_missing({number}, 0)", "another value where this one is blank"),
    "in_unit": ('in_unit({text}, "kg")', "numbers with units, all in one unit"),
    "inside": ('inside({text}, "(", ")")', "what stands between two marks"),
    "is_missing": ("is_missing({number})", "whether the value is blank"),
    "join": (
        'join(" ", {text}, {number})',
        "columns as one text with a mark between them, without the blank ones",
    ),
    "join_all": (
        'join_all(",", {text}, {number})',
        "the same, but a blank between two values keeps its place",
    ),
    "length": ("length({text})", "how many letters the text has"),
    "log": ("log({number})", "the natural logarithm"),
    "log1p": ("log1p({number})", "the logarithm of 1 more, which also works for 0"),
    "lower": ("lower({text})", "the text in small letters"),
    "max": ("max({number}, {number2})", "the highest of several values in a row"),
    "min": ("min({number}, {number2})", "the lowest of several values in a row"),
    "entry": ("entry({text}, 1)", 'the first entry of a list such as ["a", "b"]'),
    "month": ("month({date})", "the month, 1 to 12"),
    "months_between": ("months_between({date}, {date2})", "full months from the first date to the second"),
    "number": ("number({text})", "a text as a number, blank where it is none"),
    "number_in": ("number_in({text}, 1)", 'the first number in a text; number_in({text}, 1, ",") for 1,5'),
    "part": ('part({text}, ", ", 1)', "the first part of a text that is split at a mark"),
    "part_by": ('part_by({text}, "[,;] *", 1)', "the first part of a text that is split by a pattern"),
    "quarter": ("quarter({date})", "the quarter, 1 to 4"),
    "read_date": ('read_date({text}, "dd/mm/yyyy")', "a text as a date, when you say how it is written"),
    "replace": ('replace({text}, "a", "b")', "the text with some letters replaced"),
    "rest": ('rest({text}, ", ", 2)', "the second part of a text that is split at a mark, and all after it"),
    "round": (
        "round({number}, 1)",
        "rounded to so many decimals; a half goes to the even number, so 2.5 becomes 2",
    ),
    "sqrt": ("sqrt({number})", "the square root"),
    "start_of_month": ("start_of_month({date})", "the first day of the month of the date"),
    "starts_with": ('starts_with({text}, "a")', "whether the text begins with these letters"),
    "strip": ("strip({text})", "the text without spaces around it"),
    "text": ("text({number})", "a number or date as text"),
    "total": ("total({number}, {number2})", "the sum of the values in a row that are not blank"),
    "upper": ("upper({text})", "the text in large letters"),
    "wave": (
        "wave(month({date}), 12)",
        "a value that comes back after a period, as a curve between -1 and 1, so that December lies beside January",
    ),
    "week": ("week({date})", "the week of the year by the ISO rule, 1 to 53"),
    "weekday": ("weekday({date})", "the day of the week, 1 for Monday to 7 for Sunday"),
    "whole": (
        "whole({number})",
        "rounded to a whole number, a half to the even one, which text() writes without .0",
    ),
    "with_time": ("with_time({date}, {text})", "a date with a time from another column"),
    "words": ("words({text})", "how many words the text has"),
    "year": ("year({date})", "the year"),
    "years_between": (
        "years_between({date}, {date2})",
        "full years from the first date to the second, as an age",
    ),
}
KINDS = {
    "number": "a number",
    "text": "text",
    "yes/no": "yes or no",
    "date": "a date",
    "time": "a date with a time",
}


def kind_of(dtype: pl.DataType) -> str:
    if dtype == pl.Boolean:
        return "yes/no"
    if dtype.is_numeric():
        return "number"
    if isinstance(dtype, pl.Datetime):
        return "time"
    return "date" if dtype.is_temporal() else "text"


def functions(store: Store, table: str) -> dict[str, dict]:
    """What every function does, with an example of the columns of this table. Without a column of the right kind the
    example keeps a word such as `date`."""
    schema = tables.scoped_scan(store, table)[0].collect_schema()
    columns = {c: kind_of(t) for c, t in schema.items() if c != ROW}
    have: dict[str, list[str]] = {}
    for column, kind in columns.items():
        have.setdefault(kind, []).append(column)
    have["date"] = [*have.get("date", []), *have.get("time", [])]
    numbers = have.get("number", [])
    have |= {
        word: [c for c in numbers if c.lower().startswith(word[:3])] for word in ("latitude", "longitude")
    }

    def fill(found: re.Match) -> str:
        kind, second = found[1].rstrip("2"), found[1].endswith("2")
        some = have.get(kind, [])
        if not some:
            return found[1]
        return core.written(some[1] if second and len(some) > 1 else some[0])

    return {n: {"example": re.sub(r"\{(\w+)\}", fill, how), "gives": what} for n, (how, what) in HELP.items()}


def _where(formula: str, schema: pl.Schema) -> dict | None:
    """The part of a formula that cannot be right: {from, to} in letters, or None when no single place is to blame."""

    def at(word: str) -> dict | None:
        # Not inside quotes, where a word is only text.
        bare = re.sub(r"\"[^\"]*\"|'[^']*'", lambda m: "\0" * len(m[0]), formula)
        found = re.search(rf"(?<!\w){re.escape(word)}(?!\w)", bare) or re.search(re.escape(word), formula)
        return found and {"from": found.start(), "to": found.end(), "near": word}

    try:
        tree = core._parse_formula(formula)
    except PipelineError:
        opened = [m.start() for m in re.finditer(r"[(\[]", formula)]
        closed = len(re.findall(r"[)\]]", formula))
        if len(opened) > closed:
            return {"from": opened[-1], "to": opened[-1] + 1, "near": formula[opened[-1]]}
        return None
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "id", "col") not in {*core.FUNCTIONS, "col"}:
            return at(node.func.id)
    for name in sorted(core.formula_columns(formula) - set(schema)):
        return at(name)
    return None


def check_formula(
    store: Store, table: str, formula: str, filters: bool = False, at: int | None = None
) -> dict:
    """What a formula gives, from the first rows: its kind, the columns it reads and a few results. A formula that
    cannot work comes back with `wrong`, one sentence, and `at`, the letters it is about. Nothing is saved. With
    `filters` it has to be true or false. With `at` it is the formula of that saved step, counted from 0."""
    if at is None:
        lf, scope = tables.scoped_scan(store, table)
        note = scope["note"]
    else:
        lf, note = tables.rows_at(store, table, at)
    return {
        **look(formula, lf, store.table_entry(table)["roles"], store.manifest()["task"], filters),
        "note": note,
    }


def look(formula: str, lf: pl.LazyFrame, roles: dict[str, str], task: str, filters: bool = False) -> dict:
    """The same for any rows, whose columns can have a role."""
    schema = pl.Schema({c: t for c, t in lf.collect_schema().items() if c != ROW})
    try:
        used = core.formula_columns(formula)
        reads = [*(c for c in schema if c in used), *sorted(used - set(schema))]
        core.check_kinds(formula, schema)
        if filters:
            core.filter_rows(lf.head(0).select(list(schema)), formula)
        else:
            tables.check_steps(
                [{"op": "derive", "name": "result", "formula": formula}],
                roles,
                task,
            )
        rows = lf.head(LOOK_AT).collect()
        made, _ = core.apply_steps(rows, [{"op": "derive", "name": "__result", "formula": formula}])
    except PipelineError as error:
        text = str(error).removeprefix("Step 1: ").replace("Step 1 uses", "The formula uses")
        missing = [c for c in _names(formula) if c not in schema]
        near = difflib.get_close_matches(missing[0], list(schema), n=1) if missing else []
        hint = f" Did you mean {core.written(near[0])}?" if near and "not a column" in text else ""
        return {"wrong": f"{text}{hint}", "at": _where(formula, schema)}
    result = made["__result"]
    # Different results say more than the same one five times.
    first = (
        made.select(*reads[:4], pl.col("__result").alias("result")).unique(maintain_order=True).head(SHOWN)
    )
    return {
        "kind": KINDS[kind_of(result.dtype)],
        "reads": reads,
        "blank": result.null_count(),
        "looked_at": rows.height,
        **places(formula, rows),
        "examples": tables.json_rows(first),
    }


NO_PLACE = "a latitude beyond 90 or a longitude beyond 180. The distance is blank there."


def places(formula: str, rows: pl.DataFrame) -> dict:
    """What is wrong with the places of a distance: how many are none, and whether the two numbers are swapped."""
    tree, outside, swapped = core._parse_formula(formula), 0, False
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and getattr(node.func, "id", "") == "distance_km"):
            continue
        if len(node.args) != 4:
            continue
        found = rows.select(
            core.compile_formula(ast.unparse(a), rows.schema).cast(pl.Float64).alias(str(i))
            for i, a in enumerate(node.args)
        )
        size = [pl.col(str(i)).abs() for i in range(4)]
        off = pl.any_horizontal(
            (s > most).fill_null(False) for s, most in zip(size, (90, 180) * 2, strict=True)
        )
        outside += int(found.select(off.sum()).item() or 0) if found.height else 0
        for at in (0, 2):  # as a latitude it is none, as a longitude it would be one
            turned = (size[at] > 90) & (size[at] <= 180) & (size[at + 1] <= 90)
            if found.select((turned.sum() * 2 > size[at].count()).fill_null(False)).item():
                node.args[at], node.args[at + 1] = node.args[at + 1], node.args[at]
                swapped = True
    out: dict = {}
    if choices := [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "if_else" and n.args
    ]:
        kinds = rows.head(0)
        open_ = [core.compile_formula(ast.unparse(n.args[0]), kinds.schema).is_null() for n in choices]
        unsure = int(rows.select(pl.any_horizontal(open_).sum()).item() or 0) if rows.height else 0
        if unsure:
            out["notes"] = [
                f"In {plural(unsure, 'row')} a blank leaves the condition of if_else open. These get its last value. For a "
                "blank there, put if_else(is_missing(…), None, …) around it."
            ]
    if outside:
        out.setdefault("notes", []).append(
            f"{plural(outside, 'row')} {'has' if outside == 1 else 'have'} {NO_PLACE}"
        )
    if swapped:
        other = re.sub(r"\bcol\('([^'\"\[\]\\]+)'\)", r"[\1]", ast.unparse(tree))
        out["asks"] = {
            "text": "Most of these latitudes can only be longitudes. Are the two swapped?",
            "formula": other,
        }
    return out


def _names(formula: str) -> list[str]:
    try:
        return sorted(core.formula_columns(formula))
    except PipelineError:
        return []
