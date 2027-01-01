"""Combining tables without writing SQL: add columns from another table, or put tables under each other.

A combination is a small recipe. It is turned into one query, and `sql.py` runs and keeps that query like any
other. What this file adds is the part that people get wrong: finding the columns to match on, and counting
the rows that find no match or would be repeated before anything is saved. A sample shows the finished rows
for a few rows that the user chooses, without working out the rest.
"""

from __future__ import annotations

import itertools
import json
import math
import re
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

import duckdb
import polars as pl

from . import codes as named
from . import (
    data,
    formulas,
    in_time,
    matches,
    new_columns,
    origin,
    own_summary,
    past_rows,
    renames,
    sql,
    summaries,
)
from . import portable as core
from .explore import doubts
from .link_notes import KNOW, LOOK, WRONG, Note, one_and_many, sorted_out
from .portable import PipelineError
from .project import ACTOR, Store
from .similar import same_column
from .sql import quoted

if TYPE_CHECKING:
    from .groups import Groups

HOW = ("columns", "rows", "groups")
KEEP = ("all", "matching")
REPEATS = ("summary", "each", *in_time.ONE)
MEASURES = {
    "average": "avg({})",
    "total": "sum({})",
    "lowest": "min({})",
    "highest": "max({})",
    "median": "median({})",
    "spread": "stddev_samp({})",
    "different": "count(DISTINCT {})",
    "most_common": "mode({0} ORDER BY {0})",  # the first one when several are as common, so it is always the same
}
LAST = "last"  # only with a moment, because the order of rows in a file says nothing
ROWS_BACK = (
    "rows_back"  # not one number but several: the last rows before each row, side by side. See `in_time.py`
)
SUMMARIES = (*MEASURES, LAST, ROWS_BACK, *past_rows.MEASURES, *summaries.MEASURES)
_FITS = {
    "number": [
        *MEASURES,
        LAST,
        ROWS_BACK,
        "first",
        "slope",
        "change",
        "first_to_last",
        "average_of",
        "days_since",
    ],
    "yes/no": ["average", "different", "most_common", LAST, ROWS_BACK, "first", "share", "average_of"],
    "date": ["lowest", "highest", "different", LAST, "first", "days_since"],
    "text": ["most_common", "different", LAST, "first", "share"],
}
_FITS = {kind: [*dict.fromkeys(some + summaries.FITS[kind])] for kind, some in _FITS.items()}
SHOWN = 20  # rows of the preview, if nobody asks for more
MOST_SHOWN = 10_000  # what a browser can still hold
SAMPLES = ("first", "random", "chosen")
EACH = 5  # with repeated rows, this many of each are shown, so that a sample has more than one of them
ALIKE = 0.7  # tables of one kind share at least this part of their columns
EXAMPLES = 5
TOO_MANY = 100_000_000
MOST_SAME = 1_000  # names of one table that somebody says are names of the other one
MOST_SIDE_BY_SIDE = 2000  # columns that the last rows may add
# A number under such a name stands for a word, such as PTMEDNAM for a drug. NAM and TERM are usual in clinical tables.
_CODE_NAME = re.compile(r"([Nn]ame|[Cc]ode|[Tt]ype|[Cc]ategory|NAME|NAM|CODE|TYPE|CATEGORY|TERM)$")
# A number under such a name can say which row came first.
_ORDER_NAME = re.compile(
    r"(^|_)(day|date|time|week|month|year|visit|visitnum|cycle|period|step|seq|sequence|nr|no|number|order|hour|minute|second"
    r"|age|t)(_|$|\d*$)",
    re.IGNORECASE,
)
_GOES_ON = ("total", "lowest", "highest")  # summaries that stay true one table further: a total of totals
_NR, _and, _count = in_time.NR, in_time.listed, in_time.counted
Progress = Callable[[str, float | None], None]


# ---- for a project


def check(
    store: Store,
    tables: list[str] | None = None,
    base: str | None = None,
    how: str = "columns",
    on: list[list[str]] | None = None,
    keep: str = "all",
    repeats: str | None = None,
    measures: dict[str, list[str]] | None = None,
    columns: list[str] | None = None,
    loose: bool = False,
    alike: bool | None = None,
    links: list[dict] | None = None,
    fill: list[str] | None = None,
    ending: str | None = None,
    same: dict | None = None,
    rename: dict[str, dict[str, str]] | None = None,
    read: dict[str, Any] | None = None,
    sample: dict | None = None,
    progress: Progress | None = None,
    named: dict | None = None,
    equations: list[dict] | None = None,
    by: list[dict] | None = None,
    **time: Any,
) -> dict:
    """What a combination would give, before anything is stored. Settings left out are suggested.

    how="columns" adds columns of `tables` to the rows of `base`. how="rows" puts `tables` under each other. how="groups"
    summarizes `base` alone, with one row for each group of its rows. `by` says what a group is, see `grouping.py`:
    [{"column": "machine"}, {"column": "time", "way": "every", "number": 15, "unit": "minute", "empty": True},
    {"column": "temperature", "way": "limits", "limits": [20, 40, 60]}]. Of the settings below, `measures`, `order`, `own`
    and `equations` belong to it.

    Tables of different kinds are matched one by one, and tables of one kind, such as a file per year, are put
    under each other first. `alike` says that all of them are of one kind.

    Rows can also belong together in time, see `in_time.py`. repeats="latest" gives every row the last row of the other
    table, of the same match, that was known by then, "nearest" the nearest one in time, and "period" the one whose
    period it falls into. repeats="summary" with `known_by` and `dated` summarizes only the time before each row.
    `known_by` is the column with the moment of a row, `dated` that of the other table, and `until` the end of a period.
    `delay` is how long after `dated` a value was known. `back` is how old it may be, or how much time a summary covers,
    such as "8 hours", and `back_of` holds such limits for single columns. Days without a time count from the next day,
    or on the day itself with same_day. A summary counts only what came before the moment of the row, and with same_day
    also what came at that moment, except the target or what was made from it. `age` adds a column that says how old the value is. With an empty `on`, tables
    are matched by time alone.

    `rows_back` puts that many of the last rows before each row side by side, as speed_back_1 for the last one, speed_back_2
    for the one before it, and so on. It belongs to such a summary, for the columns that have "rows_back" among their measures,
    or for all numbers when `measures` is left out. Drawn networks read them in order.

    `base` can also be the only one of `tables`. Then each row gets figures from the earlier rows of the same table that
    match it, such as the visits before of the same patient, never from itself or from a row of the same moment. See
    `past_rows.py`, also for the measures first, share, slope, change, average_of and days_since.

    `fill` lists columns that both tables have. Their blanks get the value of the other table, instead of a second
    column. A value that is there is never changed.

    For tables under each other, `rename` gives a column of a table the name that the others use,
    {"feb": {"Quantity": "Qty"}}, and `read` says what to do with a column that is numbers in one table and text in
    another: {"amount": "number"} or {"amount": "text"}. A text that is no number becomes a blank, which is counted.

    `ending` stands in the names of new columns in place of the name of the other table.

    `same` pairs names that are spelled differently: {"customer": {"Acme Ltd.": "Acme Ltd"}}, a column to match on, its
    value in the first table and the one it stands for in the other. No table is changed. `alone.suggest_names` proposes
    pairs.

    `order` is the column of the other table that says which row came first, for summaries such as last without a match by
    time. `own` lists summaries in DuckDB SQL, see `own_summary.py`: [{"name": "range", "sql": "max(x) - min(x)"}].

    `equations` are new columns of the result, one value for each of its rows, see `new_columns.py`:
    [{"name": "bmi", "formula": "weight / height ** 2"}]. One that does not work says so and does not stop the rest.

    `links` says the same for each table on its own, and replaces the settings above: a list of {"tables": [...],
    "to": ..., "on", "keep", "repeats", "measures", "columns", "loose", ...}. `to` is the table that it is linked to,
    which can be one of another link. `named` belongs to a saved recipe and says which columns its names meant. An empty list for `on` means that it is not linked yet. The answer holds the finished recipe, how many rows match, warnings, the
    SQL and a preview. `sample` chooses the rows of the preview, see `_sample`.
    """
    say = progress or (lambda *_: None)
    if by and how != "groups":
        raise PipelineError("by is for how='groups', one row for each group of one table.")
    own = _link(
        store,
        tables,
        None,
        on,
        keep,
        repeats,
        measures,
        columns,
        loose,
        False,
        fill,
        ending,
        same,
        base,
        **time,
    )
    recipe = _by_new_names(store, _recipe(store, base, how, own, alike, links, rename, read, by), named)
    sample, equations = _sample(sample), new_columns.checked(equations)
    say("Reading the tables", None)
    with sql.workspace(store) as folder:
        names = _names(recipe)
        with sql.session(store, names, Path(folder)) as (connection, notes, scope):
            if how == "columns" and not links and not alike:
                recipe = _apart(connection, recipe)
            plan = _plan(store, connection, recipe)
            found = plan.look(say)
            if how == "groups" and found["ready"]:
                found["defaults"] = plan.defaults(found | {"recipe": plan.recipe})
            data.same_measure(store, plan.compared())
            noted = found.pop("noted", [])  # each warning with the link that it is about

            def note(texts: list[str], of: Callable[[str], int | None] | int | None = None) -> None:
                found["warnings"] += texts
                noted.extend((of(w) if callable(of) else of, w) for w in texts)

            note(_shorter(store, connection, plan.compared()), lambda w: _about(recipe, w))
            note(notes, 0 if how == "groups" else lambda w: _about(recipe, w, "'"))
            for i, t in enumerate(_added_tables(recipe)):
                note(_twice(store, t), i)
            if how == "rows":
                note(_names_under(store, plan.names, plan.renamed)[1])
            if how == "columns":
                note(_there_already(store, plan.recipe), lambda w: _about(recipe, w))
                for i, link in enumerate(plan.recipe.get("links", [plan.recipe])):
                    note(_doubtful(store, link), i)
            if how == "columns" and found["ready"]:
                roles = store.table_entry(recipe["base"])["roles"]
                found["later"] = plan.later(next((c for c, r in roles.items() if r == "time"), None))
            if found["ready"]:
                say("Making a preview", None)
                found["sql"] = plan.sql()
                found["preview"] = _shown(store, connection, plan, sample, Path(folder), equations)
    if how == "columns" and store.manifest()["task"] != "analysis":
        note(_split_notes(store, plan, found), next((i for i, x in plan.found.items() if x.repeated), None))
        note(found.get("later", []), lambda w: _about(recipe, w))
    if how == "groups" and store.manifest()["task"] != "analysis":
        note(found.get("later", []), 0)
    if how != "rows":
        found["notes"] = sorted_out(noted)
    found["warnings"] = [str(w) for w in found["warnings"]]
    if apart := data.rows_apart(store, names):
        found["sentence"] += f" {apart}"
    if "preview" in found and (made := found["preview"].pop("equations", None)):
        found["equations"] = made
    return {"recipe": plan.recipe, "scope": {"note": scope}, **found}


def _about(recipe: dict, text: str, mark: str = "") -> int | None:
    """The link whose table a text names first, if it names one."""
    places = [
        (found.start(), i)
        for i, names in enumerate(_added_tables(recipe))
        for n in dict.fromkeys((*names, _label(names) or names[0]))
        if (found := re.search(rf"(?<!\w){mark}{re.escape(n)}{mark}(?!\w)", text))
    ]
    return min(places)[1] if places else None


_kept: dict[
    str, tuple[pl.DataFrame, str, list[str]]
] = {}  # the last previews, for equations while they are written


def try_sample(
    store: Store,
    sample: dict,
    progress: Progress | None = None,
    equations: list[dict] | None = None,
    **recipe,
) -> dict:
    """Only the preview of a finished recipe, for other rows or other equations. Nothing is counted again, so it is
    quick."""
    equations = new_columns.checked(equations)
    given = {
        k: recipe.pop(k) for k in ("base", "how", "alike", "links", "rename", "read", "by") if k in recipe
    }
    recipe = _recipe(
        store, given.get("base"), given.get("how", "columns"), _link(store, **recipe, base=given.get("base")), given.get("alike"),
        given.get("links"), given.get("rename"), given.get("read"), given.get("by"),
    )  # fmt: skip
    sample = _sample(sample)
    specs = recipe.get("links", [recipe])
    if recipe["how"] == "columns" and not all(
        s["repeats"] for s in specs if s["on"] or "links" not in recipe
    ):
        raise PipelineError("Work out the combination first, then try it on other rows.")
    where = [f"{data.view_path(store, n)} {data.lock_of(store, n)}" for n in _names(recipe)]
    key = json.dumps([str(store.path), where, recipe, sample], sort_keys=True, default=str)
    if equations and key in _kept:
        return _told(store, recipe["base"], _kept[key], sample, equations)
    if progress:
        progress("Working out the sample", None)
    with sql.workspace(store) as folder:
        names = _names(recipe)
        with sql.session(store, names, Path(folder)) as (connection, _, _):
            plan = _plan(store, connection, recipe)
            data.same_measure(store, plan.compared())
            return _shown(store, connection, plan, sample, Path(folder), equations, key)


def _plan(store: Store, connection: duckdb.DuckDBPyConnection, recipe: dict) -> _Rows | _Columns | Groups:
    if recipe["how"] == "groups":
        from .groups import Groups

        return Groups(store, connection, recipe)
    known = set(store.manifest()["tables"])
    if recipe["how"] == "rows":
        return _Rows(connection, recipe, known)
    answers = origin.answers_of(store, recipe["base"], _names(recipe))
    steps = origin.steps_of(store, _names(recipe))
    return _Columns(connection, recipe, known, matches.kept(store), *answers, steps=steps)


def _shown(
    store: Store,
    connection: duckdb.DuckDBPyConnection,
    plan: _Rows | _Columns | Groups,
    sample: dict,
    folder: Path,
    equations: list[dict] | None,
    key: str | None = None,
) -> dict:
    query, about, notes = plan.sample(sample)
    file = sql.write(connection, query, folder / "preview.parquet", sample["rows"], [])
    rows = pl.read_parquet(file, glob=False, memory_map=False), about, notes
    if key:
        _kept[key] = rows
        while len(_kept) > 3:
            _kept.pop(next(iter(_kept)), None)
    return _told(store, plan.recipe.get("base"), rows, sample, equations)


def _told(store: Store, base: str | None, rows: tuple, sample: dict, equations: list[dict] | None) -> dict:
    df, about, notes = rows
    df, made = new_columns.add(store, base, df, equations or [])
    return {
        "columns": df.columns,
        "kinds": {c: formulas.kind_of(t) for c, t in df.schema.items()},
        "rows": data.json_rows(df),
        "about": about,
        "notes": notes,
        "sample": sample,
        **({"equations": made} if made else {}),
    }


def save(
    store: Store,
    name: str,
    progress: Progress | None = None,
    accept_blanks: bool | list[str] = False,
    own_types: bool | list[str] = False,
    tell: Callable[[dict], None] | None = None,
    equations: list[dict] | None = None,
    **recipe,
) -> dict:
    """Keep a combination as a table. Saving again under the same name uses the tables as they are today. Values that
    no longer fit the types from before are refused, see `data.import_table`. `tell` gets what `check` found. The
    `equations` replace those from before. Without them, the table keeps the ones that it has."""
    if "sample" in recipe:
        raise PipelineError("A saved table always has all rows. Leave out the sample.")
    before = (
        data.table_meta(store, name)["options"].get("combine") if name in store.manifest()["tables"] else None
    )
    if (
        before
        and before["how"] != "groups"
        and not {"alike", "links"} & before.keys()
        and before["tables"] == recipe.get("tables")
    ):
        recipe["alike"] = True  # made when tables of different kinds could still be added at once
    with data.made_again(name):
        found = check(store, **recipe, equations=equations, progress=progress)
    if not found["ready"]:
        raise PipelineError(found["sentence"], "no_match")
    new_columns.refuse_wrong(found.get("equations", []))
    if tell:
        tell(found)
    if found["rows"] > TOO_MANY and found["rows"] > 2 * found["largest"]:
        raise PipelineError(
            f"The result would have {found['rows']:,} rows, because rows are repeated for every match. "
            "Summarize the other table first, or match on more columns.",
            "too_large",
        )
    if progress:
        progress("Saving the table", None)
    recipe = found["recipe"]
    if recipe["how"] == "columns":
        used = [
            (s, f) for s, f in zip(recipe.get("links", [recipe]), found["links"], strict=True) if f["linked"]
        ]
    if "links" in recipe:  # what is not linked is no part of the table
        recipe = {
            **recipe,
            "links": [s for s, f in zip(recipe["links"], found["links"], strict=True) if f["linked"]],
        }
    recipe = recipe | {"named": {t: renames.names_kept(store, t) for t in _names(recipe)}}
    parts = [n for tables in _added_tables(recipe) for n in tables]
    parts = ["its earlier rows" if n == recipe["base"] else n for n in dict.fromkeys(parts)]
    if recipe["how"] == "groups":
        from .groups import longer_order

        label = f"{recipe['base']}, one row for each {_and([b['per'] for b in found['groups']['by']])}"
    elif recipe["base"]:
        label = f"{recipe['base']} with {_and(parts)}"
    else:
        label = f"{_and(parts)}, under each other"
    # A summary of only what was there before each row tells no row about a later one.
    summary = any(
        s["repeats"] == "summary" and not (s.get("known_by") and s.get("dated"))
        for s in recipe.get("links", [recipe])
    )
    # What the time left out would otherwise not be seen again: a blank does not say why it is one.
    timed = {"in_time": found["sentence"]} if any(x.get("time") for x in found.get("links", [])) else {}
    saved = sql.keep_result(
        store,
        found["sql"],
        name,
        label=label,
        options={"combine": recipe} | {k: found[k] for k in ("rules", "copied") if found.get(k)} | timed,
        warnings=[sql.TOTALS] if summary else [],
        later=found.get("later", [])
        + [w for x in found.get("links", []) for w in (x["time"] or x).get("almost", [])]
        + [said for x in found.get("links", []) if (said := (x["time"] or {}).get("ties"))]
        + _stays(found)
        + [
            said
            for x in found.get("links", [])
            for said in (x["picked"] or x["maybe"], x["whenever"])
            if said
        ],
        defaults=found.get("defaults") or _defaults(store, found),
        came_from=found["came_from"],
        made=found["made"],
        fits={"accept_blanks": accept_blanks, "own_types": own_types, "logged": _logged(recipe, found)},
    )
    if recipe["how"] == "groups":
        longer_order(store, name, found["defaults"])
    if equations is not None:
        saved["notes"] = [*saved.get("notes", []), *new_columns.keep(store, name, equations)]
    if recipe["how"] == "columns":
        matches.remember(store, recipe["base"], [u for u in used if u[0]["tables"] != [recipe["base"]]])
    return saved | ({"sentence": found["sentence"]} if timed else {})


def _stays(found: dict) -> list[str]:
    """What was doubtful about the summaries and was kept all the same. These notes stay with the table, so they name no
    row and give no number of them: a table can be read by those who may not see its rows."""
    out = []
    for note in found.get("notes") or []:
        if note["do"] != "summaries":
            continue
        if tie := re.search(r"two (first|last) rows$", note["short"]):
            out.append(f"For some, two rows could be the {tie[1]} one. {note['then']}")
        elif blank := re.search(r"gets? a blank in (.+)$", note["short"]):
            out.append(f"{blank[1].partition(', because')[0]} is blank for some that have a match.")
        else:
            out.append(f"{note['short']}. {note['then']}")
    return list(dict.fromkeys(out))


def _logged(recipe: dict, found: dict) -> dict:
    """What the log says about it: which summaries, who wrote those of its own, and what was known to be doubtful. Never a
    value from the data, so a label becomes a mark."""
    own, chosen = [], []
    for link in recipe.get("links", [recipe]):
        if link["repeats"] != "summary":
            continue
        for column, some in link["measures"].items():
            chosen += [f"{summaries.plain(m).replace('_', ' ')} of {column}" for m in some]
        own += [o | {"sql": re.sub(r"'(?:[^']|'')*'", "'…'", o["sql"])} for o in link.get("own") or []]
    doubtful = _stays(found)
    equations = [f"{e['name']} from {', '.join(e['reads'])}" for e in found.get("equations", [])]
    more = {"own": own, "duckdb": duckdb.__version__} if own else {}
    more |= {"equations": equations} if equations else {}
    more |= {"passed_over": doubtful} if doubtful else {}
    return ({"summaries": chosen} if chosen else {}) | more


def again(store: Store, like: str, base: str, tables: list[str]) -> dict:
    """The recipe of a saved combination for other tables of the same kind, such as the rows of this month."""
    recipe = dict(data.table_meta(store, like)["options"].get("combine") or {})
    if recipe.get("how") == "groups":
        if [t for t in tables if t != base]:
            raise PipelineError(f"'{like}' was made from {recipe['base']} alone. Name one table.")
        kept = recipe.pop("named", {})
        more = {"equations": made} if (made := new_columns.of_table(store, like)) else {}
        return {**recipe, "base": base, "named": {base: kept.get(recipe["base"])}} | more
    if not recipe or recipe["how"] != "columns":
        raise PipelineError(f"'{like}' was not made by adding columns in Combine tables.", "not_found")
    before = [n for names in _added_tables(recipe) for n in names if n != recipe["base"]]
    if len(before) != len(tables):
        raise PipelineError(
            f"'{like}' was made from {recipe['base']} with {_and(before or ['its earlier rows'])}. Name as many tables, in "
            "that order."
        )
    now = dict(zip([recipe["base"], *before], [base, *tables], strict=True))
    named = {now[t]: kept for t, kept in recipe.pop("named", {}).items()} if "named" in recipe else None
    more = {"equations": made} if (made := new_columns.of_table(store, like)) else {}
    links = [
        {
            **link,
            "tables": [now[n] for n in link["tables"]],
            "to": now.get(link.get("to")),
            "ending": _ending(link),  # a model asks for the names that it learned with
        }
        for link in recipe.get("links", [recipe])
    ]
    if "links" in recipe:
        return {"how": "columns", "base": base, "links": links, "named": named} | more
    return (
        {"named": named} | more | {k: v for k, v in {**recipe, **links[0], "base": base}.items() if k != "to"}
    )


def pairs(on: str | list | dict | None) -> list[list[str]] | None:
    """The columns to match on, however they were written: one name, several, or pairs."""
    if on is None:
        return None
    if isinstance(on, dict):
        return [list(pair) for pair in on.items()]
    return [[c, c] if isinstance(c, str) else list(c) for c in ([on] if isinstance(on, str) else on)]


# ---- the recipe


_LINK = (
    "tables",
    "on",
    "keep",
    "repeats",
    "measures",
    "columns",
    "loose",
    "fill",
    "ending",
    *in_time.SETTINGS,
)


_LATER = ("same", "order", "own")


def _settings(link: dict) -> dict:
    """What came later is only there when somebody chose it, so that older combinations stay the same ones."""
    return {k: link[k] for k in _LINK} | {k: link[k] for k in (*_LATER, *in_time.MORE) if link.get(k)}


def _same_names(on: list[list[str]] | None, same: dict | None) -> dict[str, dict[str, str]] | None:
    """The pairs of names by the column of the first table. With one column to match on it need not be said."""
    if not same:
        return None
    if not on:
        raise PipelineError("With same, also say what to match on. The names belong to that column.")
    if all(isinstance(v, str) for v in same.values()):
        if len(on) > 1:
            raise PipelineError(
                f'Say which column the names belong to: same = {{"{on[0][0]}": {{name here: name there}}}}.'
            )
        same = {on[0][0]: same}
    out = {}
    for column, names in same.items():
        if column not in [a for a, _ in on]:
            raise PipelineError(
                f"same names '{column}', but the rows are not matched on it.", "column_missing"
            )
        if not isinstance(names, dict) or not all(isinstance(v, str) for v in (*names, *names.values())):
            raise PipelineError(f"same for {column} must be pairs of names: {{name here: name there}}.")
        if len(names) > MOST_SAME:
            raise PipelineError(
                f"At most {MOST_SAME:,} pairs of names fit into one combination.", "too_large"
            )
        if pairs := {a: b for a, b in names.items() if a != b}:
            out[column] = pairs
    return out or None


def _recipe(store: Store, base, how, link: dict, alike, links, rename=None, read=None, by=None) -> dict:
    if how not in HOW:
        raise PipelineError(f"how must be one of: {', '.join(HOW)}.")
    if how != "rows" and (rename or read):
        raise PipelineError("rename and read are for tables under each other.")
    if how == "groups":
        from .groups import recipe_of

        if links or alike:
            raise PipelineError("Summarizing one table needs no links. Leave out links and alike.")
        return recipe_of(store, base, by, link)
    if links:
        if how == "rows" or any(v for k, v in _settings(link).items() if k not in ("keep", "loose", "age")):
            raise PipelineError(
                "With links, every link has its own tables and settings. Only base goes beside it."
            )
        links = [_link(store, **link, base=base) for link in links]
        names = [n for link in links for n in link["tables"]]
        if not base or not names:
            raise PipelineError("Choose the table to start from and at least one table to add.")
        store.table_entry(base)
        others = [n for link in links if link["tables"] != [base] for n in link["tables"]]
        if twice := [n for n in dict.fromkeys(others) if others.count(n) > 1 or n == base]:
            raise PipelineError(f"'{twice[0]}' is there more than once. Every table can be added once.")
        for link in links:
            if link["to"] not in (None, base, *names):
                raise PipelineError(f"'{link['to']}' is not one of the tables here.")
        return {"how": how, "base": base, "links": links}
    others = link["tables"]
    if base:
        store.table_entry(base)
    if how == "rows":
        if base:
            raise PipelineError("Tables under each other have no first table. List all of them in tables.")
        if len(others) < 2:
            raise PipelineError("Choose at least two tables to put under each other.")
    elif not base or not others:
        raise PipelineError("Choose the table to start from and at least one table to add.")
    elif base in others and others != [base]:
        raise PipelineError(
            f"'{base}' is among the tables to add. To add figures from its own earlier rows, give it alone or as a link "
            "of its own."
        )
    return {
        "how": how,
        "base": base,
        **_settings(link),
        # Empty means matched by time alone, if time is used at all. Left out means that columns are suggested.
        "on": None if link["on"] == [] and not in_time.used(link) else link["on"],
        "alike": alike,
        **({"rename": rename} if rename else {}),
        **({"read": read} if read else {}),
    }


def _link(
    store: Store,
    tables=None,
    to=None,
    on=None,
    keep="all",
    repeats=None,
    measures=None,
    columns=None,
    loose=False,
    renew=False,
    fill=None,
    ending=None,
    same=None,
    base=None,
    order=None,
    own=None,
    **time,
) -> dict:
    """One checked link with all its settings. An `on` that is empty stays so: somebody took the lines away.

    `renew`: the tables behind this one changed, so what to do with the columns they pass on is suggested again.
    """
    if keep not in KEEP:
        raise PipelineError(f"keep must be one of: {', '.join(KEEP)}.")
    if repeats not in (None, *REPEATS):
        raise PipelineError(f"repeats must be one of: {', '.join(REPEATS)}.")
    tables = list(dict.fromkeys(tables or []))
    for name in tables:
        store.table_entry(name)
    if base and tables == [base]:
        found = past_rows.checked(
            store, base, {**time, "to": to, "on": on, "repeats": repeats, "ending": ending}
        )
        to, on, repeats, ending = (found.pop(k) for k in ("to", "on", "repeats", "ending"))
        time = found
    for column, asked in (measures or {}).items():
        wrong = [m for m in asked if past_rows.plain(m) not in SUMMARIES]
        if wrong:
            raise PipelineError(f"Unknown summary '{wrong[0]}' for {column}. Use: {', '.join(SUMMARIES)}.")
    if on is not None and any(len(pair) != 2 for pair in on):
        raise PipelineError("Each match needs two columns: one of the first table and one of the other.")
    if repeats is None and time.get("rows_back") is not None:
        repeats = "summary"
    if repeats is None and any(v for k, v in time.items() if k != "age"):
        repeats = "period" if time.get("until") else "latest"
    time = in_time.checked(repeats, time)
    same, own = _same_names(on, same), own_summary.checked(own)
    if own and ACTOR.get():  # nobody but a person can say that a person wrote it
        own = [o | {"by": "assistant"} for o in own]
    if own and repeats not in (None, "summary"):
        raise PipelineError(
            f"An own summary needs repeats='summary'. With '{repeats}' there is nothing to summarize."
        )
    if repeats not in (None, "summary") and (idle := [c for c, m in (measures or {}).items() if m]):
        way = "takes every row" if repeats == "each" else "takes one row of the other table"
        raise PipelineError(
            f"measures need repeats='summary'. repeats='{repeats}' {way}, so {_and(idle)} would not be summarized. Leave "
            "measures out, or choose summary."
        )
    if repeats == "summary" and fill:
        raise PipelineError("A summary cannot fill blanks. Use repeats='each' or 'latest' with fill.")
    return {
        "tables": tables,
        "to": to,
        "on": [list(pair) for pair in on] if on is not None else None,
        "keep": keep,
        "repeats": repeats,
        "measures": measures,
        "columns": columns,
        "loose": bool(loose),
        "renew": bool(renew),
        "fill": [fill] if isinstance(fill, str) else fill,
        "ending": ending,
        **time,
        **{k: v for k, v in (("same", same), ("order", order), ("own", own)) if v},
    }


def saved(store: Store, name: str) -> dict | None:
    """The recipe of a saved table, by the names that the columns of its tables have today."""
    recipe = data.table_meta(store, name)["options"].get("combine")
    if not recipe or not {*_names(recipe)} <= store.manifest()["tables"].keys():
        return recipe
    now = _by_new_names(store, {k: v for k, v in recipe.items() if k != "named"}, renames.kept_by(recipe))
    if made := new_columns.of_table(store, name):
        names = _result_names(store, name, recipe)
        made = [e | {"formula": core.rename_in_formula(e["formula"], names)} for e in made]
    return now | ({"equations": made} if made else {})


def _result_names(store: Store, name: str, recipe: dict) -> dict[str, str]:
    """The new columns that the recipe calls otherwise today, because a column behind them got a new name: average_speed is
    average_pace then."""
    kept = renames.kept_by(recipe) or {}
    new, out = {t: renames.since(store, t, kept.get(t)) for t in _names(recipe)}, {}
    for column, made in (data.table_meta(store, name)["source"].get("made") or {}).items():
        old = now = made.get("called", column)
        for table, source in made["from"]:
            if (later := new.get(table, {}).get(source, source)) != source:
                now = re.sub(
                    rf"(?<![^\W_]){re.escape(source)}(?![^\W_])", lambda _, to=later: to, now, count=1
                )
                break
        if now != old:
            out[old] = now
    return out


def _by_new_names(store: Store, recipe: dict, named: dict | None = None) -> dict:
    """A combination that was saved before a column of its tables was renamed uses the new name. `named` is what
    `renames.names_kept` said about its tables then."""
    new = {t: renames.since(store, t, (named or {}).get(t)) for t in _names(recipe)}

    def of_link(link: dict) -> dict:
        ours = new.get(link.get("to") or recipe["base"], {}) if recipe["base"] else {}
        theirs = {a: b for t in link["tables"] for a, b in new[t].items()}
        if not ours and not theirs:
            return link
        out = dict(link)
        if link["on"]:
            out["on"] = [[ours.get(a, a), theirs.get(b, b)] for a, b in link["on"]]
        if link.get("same"):
            out["same"] = {ours.get(c, c): names for c, names in link["same"].items()}
        for key, now in (("known_by", ours), ("dated", theirs), ("until", theirs)):
            out[key] = now.get(link[key], link[key])
        for key in ("columns", "fill"):
            if link[key]:
                out[key] = [theirs.get(c, c) for c in link[key]]
        if link.get("order"):
            out["order"] = theirs.get(link["order"], link["order"])
        if link.get("own") and theirs:
            columns = {c for t in link["tables"] for c in data.table_types(store, t)} | {*theirs}
            out["own"] = [
                o | {"sql": own_summary.read(o["sql"], [*columns], rename=theirs).sql}
                if {*own_summary.read(o["sql"], [*columns]).columns} & {*theirs}
                else o
                for o in link["own"]
            ]
        for key in ("measures", "back_of"):
            if link[key]:
                out[key] = {theirs.get(c, c): v for c, v in link[key].items()}
        return out

    if recipe["how"] == "groups":
        from .groups import by_new_names

        ours = new[recipe["base"]]
        return (
            by_new_names(recipe, ours, [*data.table_types(store, recipe["base"]), *ours]) if ours else recipe
        )
    if "links" in recipe:
        return {**recipe, "links": [of_link(link) for link in recipe["links"]]}
    if recipe.get("rename"):
        now = {t: new[t] for t in recipe["rename"] if t in new}
        return recipe | {
            "rename": {
                t: {now.get(t, {}).get(c, c): name for c, name in names.items()}
                for t, names in recipe["rename"].items()
            }
        }
    return of_link(recipe)


def _added_tables(recipe: dict) -> list[list[str]]:
    """The tables besides the first one. Those in one list are put under each other."""
    return [link["tables"] for link in recipe["links"]] if "links" in recipe else [recipe["tables"]]


def _names(recipe: dict) -> list[str]:
    names = (recipe["base"], *(n for tables in _added_tables(recipe) for n in tables))
    return [n for n in dict.fromkeys(names) if n]


def summarised_together(recipe: dict, target: str | None, columns: list[str]) -> list[str]:
    """The other columns that were summarised from the same rows as `target`, such as the average next to the
    total. Whoever has them for a new row has the answer too."""
    if (
        recipe.get("how") == "groups"
    ):  # a total and an average of one column, but not what is known of the others
        same = {}
        for column, wanted in (recipe.get("measures") or {}).items():
            same |= {past_rows.name_of(column, m, recipe): column for m in wanted}
        return [c for c in columns if c != target and target in same and same.get(c) == same[target]]
    links = recipe.get("links", [recipe])

    def endings(link: dict) -> list[str] | None:
        """What can stand behind the names of its columns, or None when a summary nearer to the first table holds
        them already."""
        own, to = [_ending(link)], link.get("to")
        for _ in links:
            if to in (None, recipe.get("base")):
                return own
            above = next((x for x in links if to in x["tables"]), None)
            if above is None or above.get("repeats") == "summary":
                return None
            own, to = [*own, _ending(above)], above.get("to")
        return None

    for link in links:
        if link.get("repeats") != "summary" or (behind := endings(link)) is None:
            continue
        passes = any(x.get("to") in link["tables"] for x in links)
        names = {f"number_of_{behind[0]}"}
        for column, measures in (link.get("measures") or {}).items():
            names |= {past_rows.name_of(column, m, link) for m in measures if m != ROWS_BACK}
            if ROWS_BACK in measures:
                names |= {f"{column}_back_{i}" for i in range(1, (link.get("rows_back") or 0) + 1)}
        names |= {o["name"] for o in link.get("own") or []}
        for column, measures in (link.get("measures") or {}).items():
            # `_called` keeps the name of a total that comes from a table further on.
            if passes and column.startswith(("number_of_", *(f"{m}_" for m in measures if m in _GOES_ON))):
                names.add(column)
        added = names | {f"{n}_{e}" for n in names for e in behind}  # longer when two tables have the same
        if target in added:
            return [c for c in columns if c in added and c != target]
    return []


def _apart(connection: duckdb.DuckDBPyConnection, recipe: dict) -> dict:
    """A link for each kind of table. Settings for a column go to the tables that have it."""
    kinds = _kinds(connection, recipe["tables"])
    if len(kinds) == 1:
        return recipe
    links = []
    asked = [*(recipe["measures"] or {}), *(recipe["columns"] or []), *(recipe["fill"] or [])]
    for names in kinds:
        there = {c for n in names for c in connection.table(quoted(n)).columns}
        asked = [c for c in asked if c not in there]
        own = {
            "measures": {c: m for c, m in (recipe["measures"] or {}).items() if c in there} or None,
            "columns": [c for c in recipe["columns"] if c in there]
            if recipe["columns"] is not None
            else None,
            "fill": [c for c in recipe["fill"] if c in there] if recipe["fill"] is not None else None,
            "order": recipe["order"] if recipe.get("order") in there else None,
            "own": [o for o in recipe.get("own") or [] if _reads_only(o["sql"], there)] or None,
        }
        own = {k: v for k, v in own.items() if v or k not in ("order", "own")}
        links.append({"to": None, **_settings(recipe), "tables": names, **own, "renew": False})
    if asked:
        raise PipelineError(f"None of the added tables has a column named '{asked[0]}'.", "column_missing")
    return {"how": "columns", "base": recipe["base"], "links": links}


def _reads_only(text: str, columns: set[str]) -> bool:
    try:
        return bool(own_summary.read(text, [*columns]))
    except PipelineError as error:
        if error.code == "column_missing":
            return False
        raise


def _sample(asked: dict | None) -> dict:
    """Which rows the preview shows: the first ones, random ones, or those with certain values in a column.

    Keys: rows (how many), how, seed (another number gives other random rows), column and values.
    """
    asked = {k: v for k, v in (asked or {}).items() if v is not None}
    if unknown := asked.keys() - {"rows", "how", "seed", "column", "values"}:
        raise PipelineError(f"Unknown setting of the sample: {', '.join(sorted(unknown))}.")
    column, values = asked.get("column"), asked.get("values")
    how = asked.get("how", "chosen" if column else "first")
    if how not in SAMPLES:
        raise PipelineError(f"how must be one of: {', '.join(SAMPLES)}.")
    rows = asked.get("rows", SHOWN)
    if not isinstance(rows, int) or not 1 <= rows <= MOST_SHOWN:
        raise PipelineError(f"A sample can have 1 to {MOST_SHOWN:,} rows.")
    if how != "chosen":
        return {"rows": rows, "how": how, "seed": int(asked.get("seed", 0)), "column": None, "values": None}
    values = [str(v).strip() for v in ([values] if isinstance(values, str | int | float) else values or [])]
    values = list({v.lower(): v for v in reversed(values) if v}.values())[::-1]
    if not column or not values:
        raise PipelineError("Choose a column and at least one value to look for.")
    if len(values) > min(rows, 200):
        raise PipelineError(f"Look for at most {min(rows, 200)} values at once.")
    return {"rows": rows, "how": how, "seed": 0, "column": column, "values": values}


def _with(values: list[str] | None, column: str | None) -> str:
    return f" with {_or(values)} in {column}" if values else ""


def _kinds(connection: duckdb.DuckDBPyConnection, names: list[str]) -> list[list[str]]:
    """The tables in groups that have most of their columns in common."""
    columns = {n: {c.lower() for c in connection.table(quoted(n)).columns} for n in names}
    groups: list[list[str]] = []
    for name in names:
        mine = columns[name]
        for group in groups:
            other = columns[group[0]]
            if len(mine & other) >= ALIKE * max(len(mine), len(other)):
                group.append(name)
                break
        else:
            groups.append([name])
    return groups


def _names_under(
    store: Store, names: list[str], renamed: dict[str, dict[str, str]] | None = None
) -> tuple[dict[str, dict], list[str]]:
    """The names for codes of tables under each other, and a warning for each column where they contradict."""
    held: dict[str, list[tuple[str, dict]]] = {}
    for table in names:
        for column, entry in store.table_entry(table).get("codes", {}).items():
            column = (renamed or {}).get(table, {}).get(column, column)
            held.setdefault(column.lower(), []).append((table, entry))
    out, warnings = {}, []
    for column, entries in held.items():
        one, twice = named.joined([entry for _, entry in entries])
        if one:
            out[column] = one
        if one and named.orders_differ([entry for _, entry in entries]):
            told = " and ".join(dict.fromkeys(t for t, e in entries if e.get("order")))
            warnings.append(
                f"{told} have the steps of {column} in orders that do not make one. The new table gets the names without "
                "an order. Say in its Data page what the column means, or give the tables the same order first."
            )
        for code, said in twice.items():
            tables = [next(t for t, e in entries if e["names"].get(code) == name) for name in said]
            told = " and ".join(f"'{n}' in {t}" for n, t in zip(said, tables, strict=True))
            warnings.append(
                f"{code} of {column} is {told}, so the new table gets no names for these codes. Give it one name in "
                "each table, if they mean the same."
            )
    return out, warnings


def _defaults(store: Store, found: dict) -> dict:
    """Types, roles and names for codes that the new table takes over from its sources.

    A column that was made a category stays one, even if its labels look like numbers. Roles come from the
    first table, except an identifier that is no longer different on every row.
    """
    types, roles, codes, titles = {}, {}, {}, {}
    for column, (table, source) in found["came_from"].items():
        kind = data.table_types(store, table).get(source)
        if kind in core.WORD_TYPES or kind in core.LENGTHS or core.zone_of(kind or ""):
            types[column] = kind
        role = store.table_entry(table)["roles"].get(source)
        again = "made" in found and found["made"][column]["how"]  # from an earlier row of the first table
        if role and table == found["main"] and not again and not (role == "id" and found["multiplied"]):
            roles[column] = role
        if names := store.table_entry(table).get("codes", {}).get(source):
            codes[column] = names
        if title := store.table_entry(table).get("titles", {}).get(source):
            titles[column] = title
    if found["recipe"]["how"] == "rows":
        recipe = found["recipe"]
        together, _ = _names_under(store, recipe["tables"], recipe.get("rename"))
        codes = {c: together[c.lower()] for c in found["came_from"] if c.lower() in together}
    return {"types": types, "roles": roles, "codes": codes, "titles": titles}


def _twice(store: Store, names: list[str]) -> list[str]:
    """Rows that would be counted twice, because one of the tables already holds another."""
    notes = []
    for name in names:
        inside = [n for n in data.table_meta(store, name)["source"].get("inputs", {}) if n in names]
        if inside:
            text = f"{name} was made from {_and(inside)}, so the same rows would be counted twice."
            notes.append(Note(text, weight=WRONG))
    files: dict[str, list[str]] = {}
    for name in names:
        files.setdefault(data.table_meta(store, name)["source"]["sha256"], []).append(name)
    same = [
        Note(f"{_and(n)} are the same data, so its rows would be counted twice.", weight=WRONG)
        for n in files.values()
        if n[1:]
    ]
    return notes + same


def _there_already(store: Store, recipe: dict) -> list[str]:
    """Tables whose columns the first table already has, because it was made from them."""
    inside = data.table_meta(store, recipe["base"])["source"].get("inputs", {})
    again = [n for names in _added_tables(recipe) for n in names if n in inside]
    if not again:
        return []
    return [
        f"{recipe['base']} was already made from {_and(again)}, so the same columns would come in a second time. Start "
        "from the table it was made from, or leave out what is there."
    ]


def _doubtful(store: Store, link: dict) -> list[str]:
    """A code such as -9 or 999 counts as an amount in every average, and nobody can take it out afterwards."""
    out: list[str] = []
    columns = [
        c
        for c, m in (link.get("measures") or {}).items()
        if {past_rows.plain(x) for x in m}
        - {"different", "most_common", LAST, "first", "days_since", *summaries.SHARES}
        - {"filled", "share_blank", "days_between"}
    ]
    if link.get("own"):
        there = [c for t in link["tables"] for c in data.table_types(store, t)]
        for one in link["own"]:
            uses = own_summary.read(one["sql"], there).uses
            columns += [c for f, c in uses if f in summaries.AS_CHOSEN and c not in columns]
    if link.get("repeats") != "summary" or not columns:
        return out
    for name in link["tables"]:
        lf, _ = data.scoped_scan(store, name)
        schema = lf.collect_schema()
        if text := doubts(lf, [c for c in columns if c in schema and schema[c].is_numeric()]):
            out.append(
                Note(
                    f"In {name}, {text} Clean {name} first, or it counts in the averages.",
                    f"{name} may hold codes among its amounts",
                    "They count in the averages.",
                    LOOK,
                    "clean",
                )
            )
    return out


def _split_notes(store: Store, plan: _Columns, found: dict) -> list[str]:
    if not found["ready"] or not found["multiplied"]:
        return []
    key = next(link.recipe["on"][0][0] for link in plan.root.links if link.repeated)
    if store.table_entry(found["main"])["roles"].get(key) == "group":
        return []
    return [
        f"A repeated row can end up on both sides of a split. Before you set test rows aside, set the use of {key} to Group. "
        f"Then all rows of one {key} stay together."
    ]


# ---- helpers for both kinds


def _kind(dtype) -> str:
    name = dtype.id
    if name == "boolean":
        return "yes/no"
    if name.startswith(("date", "timestamp")):
        return "date"
    return "text" if name in ("varchar", "enum") else "number"


def _free(wanted: str, taken: set[str]) -> str:
    """A name that nothing else has. SQL does not tell capitals apart."""
    name, copy, used = wanted, 2, {t.lower() for t in taken}
    while name.lower() in used:
        name, copy = f"{wanted}_{copy}", copy + 1
    return name


def _label(names: list[str]) -> str | None:
    """One name for tables such as sales_2023 and sales_2024: sales."""
    if len(names) == 1:
        return names[0]
    common = re.sub(r"[\W_\d]+$", "", _same_start(names))
    return common if len(common) > 2 else None


def _ending(link: dict) -> str:
    """What the new columns of a link are called after."""
    return link.get("ending") or _label(link["tables"]) or "other"


def _same_start(names: list[str]) -> str:
    same = itertools.takewhile(lambda letters: len(set(letters)) == 1, zip(*names, strict=False))
    return "".join(letters[0] for letters in same)


def _under(names: list[str]) -> str:
    return " UNION ALL BY NAME ".join(f"SELECT * FROM {quoted(n)}" for n in names)


def _equals(value: str, kind: str, wanted: str) -> str:
    """Whether a value is what somebody typed. Capitals do not matter, and a day also finds its times."""
    if kind == "number":
        return f"TRY_CAST({value} AS DECIMAL(38, 6)) = TRY_CAST({_words(wanted)} AS DECIMAL(38, 6))"
    if kind == "date":
        return f"starts_with(CAST({value} AS VARCHAR), {_words(wanted)})"
    if kind == "yes/no":
        wanted = {"yes": "true", "no": "false"}.get(wanted.lower(), wanted)
    return f"lower(trim(CAST({value} AS VARCHAR))) = lower({_words(wanted)})"


def _which(value: str, kind: str, wanted: list[str]) -> str:
    """The position of the first wanted value that a row has."""
    return (
        "CASE " + " ".join(f"WHEN {_equals(value, kind, v)} THEN {i}" for i, v in enumerate(wanted)) + " END"
    )


def _order(sample: dict) -> str:
    """What comes first in a sample. Every chosen value gets its turn, however many rows the first one has."""
    if sample["how"] == "random":
        return f"hash(nr, {sample['seed']}), nr"
    return "turn, nr" if sample["how"] == "chosen" else "nr"


_TURNS = "SELECT *, row_number() OVER (PARTITION BY which ORDER BY nr) AS turn"


def _or(names: list[str]) -> str:
    few = names if len(names) < 6 else [*names[:4], f"{len(names) - 4} more"]
    return few[0] if len(few) == 1 else f"{', '.join(few[:-1])} or {few[-1]}"


# ---- tables under each other


class _Rows:
    def __init__(self, connection: duckdb.DuckDBPyConnection, recipe: dict, known: set[str]):
        self.db, self.recipe, self.names = connection, recipe, recipe["tables"]
        own = {n: connection.table(quoted(n)) for n in self.names}
        self.renamed = self._checked_names({n: r.columns for n, r in own.items()})
        self.kinds = {
            n: {self.renamed.get(n, {}).get(c, c): _kind(t) for c, t in zip(r.columns, r.types, strict=True)}
            for n, r in own.items()
        }
        self.read = self._checked_reading()
        self.sources = {n: self._source(n) for n in self.names}
        self.columns: dict[str, list[str]] = {}  # lower case name: the tables that have it
        self.spelled: dict[str, str] = {}
        for name in self.names:
            for column in self.kinds[name]:
                self.columns.setdefault(column.lower(), []).append(name)
                self.spelled.setdefault(column.lower(), column)
        self.source = _free("from_table", set(self.columns))
        recipe |= dict.fromkeys(("on", "repeats", "measures", "columns", "fill"))

    def look(self, say: Progress) -> dict:
        say("Counting the rows", None)
        counts = {
            n: self.db.execute(f"SELECT count(*) FROM {self.sources[n]}").fetchall()[0][0] for n in self.names
        }
        shared = [c for c, having in self.columns.items() if len(having) == len(self.names)]
        partly = [
            {
                "column": self.spelled[c],
                "in": having,
                "missing_in": [n for n in self.names if n not in having],
            }
            for c, having in self.columns.items()
            if len(having) < len(self.names)
        ]
        total = sum(counts.values())
        self.source_of = {c: having[0] for c, having in self.columns.items()}
        warnings, mixed = self._lost(), []
        for c, having in self.columns.items():
            kinds = {n: next(k for x, k in self.kinds[n].items() if x.lower() == c) for n in having}
            if len(set(kinds.values())) > 1:
                self._without_values(c, having, kinds)
            if self.read.get(c) == "text":
                continue
            if set(kinds.values()) == {"number", "text"} and (one := self._as_numbers(c, kinds)):
                mixed.append(one)
            elif len(set(kinds.values())) > 1:
                words = ", ".join(f"{k} in {n}" for n, k in kinds.items())
                warnings.append(f"{self.spelled[c]} is not the same kind everywhere: {words}.")
        perhaps = self._perhaps(partly)
        warnings += [one["said"] for one in (*perhaps, *mixed)]
        ready = bool(shared)
        if not ready:
            sentence = (
                f"{_and(self.names)} have no column with the same name, so they do not belong under each other. "
                "To put them side by side, add columns instead."
            )
        else:
            sentence = f"The result has {_count(total)} and {_count(len(self.columns) + 1, 'column')}. Every row is kept."
            if partly:
                warnings.insert(
                    0,
                    f"{_count(len(partly), 'column')} {'is' if len(partly) == 1 else 'are'} not in every table. "
                    "The rows of the other tables are blank there.",
                )
        return {
            "ready": ready,
            "sentence": sentence,
            "warnings": warnings,
            "rows": total,
            "largest": max(counts.values()),
            "tables": [{"table": n, "rows": counts[n], "columns": len(self.kinds[n])} for n in self.names],
            "partly": partly,
            "perhaps": perhaps,
            "mixed": mixed,
            "columns": list(self.spelled.values()),
            "shared": len(shared),
            "label": _label(self.names),
            "came_from": {
                self.spelled[c]: (n, self._own(n, next(x for x in self.kinds[n] if x.lower() == c)))
                for c, n in self.source_of.items()
            },
            "made": _from(self.db, self.names, self.spelled.values(), self.renamed)
            | (
                {self.source: {"from": [[n, None] for n in self.names], "how": ["name"]}}
                if self.source
                else {}
            ),
            "main": self.names[0],
            "multiplied": True,  # an identifier of one table can come back in the next
        }

    def compared(self) -> list[tuple]:
        """The dates and the numbers that come under each other, each as (table, column)."""
        return [
            ((a, self._own(a, x)), (b, self._own(b, y))) for (a, x), (b, y) in _under_each_other(self.kinds)
        ]

    def _without_values(self, column: str, having: list[str], kinds: dict[str, str]) -> None:
        """A column that is blank in all rows of a table counts as text there. It has no say in what the column is."""
        for name in [n for n in having if kinds[n] == "text"]:
            own = next(x for x in self.kinds[name] if x.lower() == column)
            if (
                len(kinds) > 1
                and not self.db.execute(f"SELECT count({quoted(own)}) FROM {self.sources[name]}").fetchall()[
                    0
                ][0]
            ):
                del kinds[name]
        self.source_of[column] = next(iter(kinds))

    def sample(self, sample: dict) -> tuple[str, str, list[str]]:
        """Rows of every table, because the first table alone would fill the preview."""
        column, wanted = sample["column"], sample["values"]
        inner, notes = {}, []
        for name in self.names:
            own = next((c for c in self.kinds[name] if column and c.lower() == column.lower()), None)
            which = _which(quoted(own), self.kinds[name][own], wanted) if own else "NULL"
            numbered = f"SELECT row_number() OVER () AS nr, {which} AS which FROM {self.sources[name]}"
            inner[name] = (
                f"FROM ({f'{_TURNS} FROM ({numbered}) WHERE which IS NOT NULL' if column else numbered})"
            )
        if column and column.lower() not in self.columns:
            raise PipelineError(f"No table has a column named '{column}'.", "column_missing")
        counts, seen = {}, set()
        for name in self.names:
            counts[name], found = self.db.execute(
                f"SELECT count(*), list(DISTINCT which) {inner[name]}"
            ).fetchall()[0]
            seen |= set(found or [])
        if column and (gone := [v for i, v in enumerate(wanted) if i not in seen]):
            notes.append(f"No table has {_or(gone)} in {column}.")
            wanted = [v for v in wanted if v not in gone]
        left, takes = sample["rows"], {}
        for i, name in enumerate(sorted(self.names, key=counts.__getitem__)):  # what a small one leaves over
            takes[name] = min(counts[name], -(-left // (len(self.names) - i)))
            left -= takes[name]
        parts = [
            f"(SELECT * EXCLUDE ({_NR}), {_words(n)} AS {quoted(self.source)} "
            f"FROM (SELECT row_number() OVER () AS {_NR}, * FROM {self.sources[n]}) "
            f"WHERE {_NR} IN (SELECT nr {inner[n]} ORDER BY {_order(sample)} LIMIT {takes[n]}) ORDER BY {_NR})"
            for n in self.names
        ]
        rows = _count(sum(takes.values()))
        about = {
            "first": f"The first rows of each table, {rows} in all.",
            "random": f"Random rows of each table, {rows} in all.",
            "chosen": f"{rows}{_with(wanted, column)}.",
        }[sample["how"]]
        return "\nUNION ALL BY NAME\n".join(parts), about, notes

    def sql(self) -> str:
        return "\nUNION ALL BY NAME\n".join(self._parts())

    def _parts(self) -> list[str]:
        return [f"SELECT *, {_words(n)} AS {quoted(self.source)}\nFROM {self.sources[n]}" for n in self.names]

    # -- columns with other names, and numbers that are text in some tables

    def _checked_names(self, columns: dict[str, list[str]]) -> dict[str, dict[str, str]]:
        out = {}
        for table, names in (self.recipe.get("rename") or {}).items():
            if table not in columns:
                raise PipelineError(f"rename names '{table}', which is not one of these tables.", "not_found")
            if gone := [c for c in names if c not in columns[table]]:
                raise PipelineError(f"{table} has no column named '{gone[0]}'.", "column_missing")
            now = [names.get(c, c).lower() for c in columns[table]]
            if twice := next((names[c] for c in names if now.count(names[c].lower()) > 1), None):
                raise PipelineError(f"{table} would have two columns named '{twice}'.", "exists")
            out[table] = dict(names)
        return out

    def _checked_reading(self) -> dict[str, Any]:
        """For each column "text", or the way in which its text is written in each table where it is text."""
        out: dict[str, Any] = {}
        for column, how in (self.recipe.get("read") or {}).items():
            texts = {
                n: c for n in self.names for c, k in self.kinds[n].items() if c.lower() == column.lower()
            }
            if not texts:
                raise PipelineError(f"No table has a column named '{column}'.", "column_missing")
            texts = {n: c for n, c in texts.items() if self.kinds[n][c] == "text"}
            if how == "text":
                out[column.lower()] = how
                continue
            ways = how if isinstance(how, dict) else {}
            if (how != "number" and not ways) or (wrong := [w for w in ways.values() if w not in _WRITTEN]):
                given = wrong[0] if ways else how
                raise PipelineError(f"read for {column} must be number or text, not '{given}'.")
            out[column.lower()] = {n: ways.get(n) or self._way(n, c)[0] for n, c in texts.items()}
        if out:
            spelled = {c.lower(): c for c in self.recipe["read"]}
            self.recipe["read"] = {spelled[c]: how for c, how in out.items()}
        return out

    def _way(self, table: str, column: str) -> tuple[str, int, int, list[str]]:
        """How the numbers in a text are written, how many texts there are, how many are none, and some of those."""
        source, own = quoted(table), quoted(self._own(table, column))
        counts = ", ".join(f"count({_number(own, way)})" for way in _WRITTEN)
        every, *fits = self.db.execute(f"SELECT count({own}), {counts} FROM {source}").fetchall()[0]
        way = max(zip(fits, [-i for i in range(len(fits))], _WRITTEN, strict=True))[2]
        lost = self.db.execute(
            f"SELECT {own}, count(*) FROM {source} WHERE {own} IS NOT NULL AND {_number(own, way)} IS NULL "
            f"GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT {EXAMPLES}"
        ).fetchall()
        return way, every, every - max(fits), [v for v, _ in lost]

    def _own(self, table: str, column: str) -> str:
        """The name that a column has in its table."""
        return next((a for a, b in self.renamed.get(table, {}).items() if b == column), column)

    def _source(self, table: str) -> str:
        """The table itself, unless a column gets another name or is read as numbers."""
        read = {
            c: how[table]
            for c in self.kinds[table]
            if isinstance(how := self.read.get(c.lower()), dict) and table in how
        }
        names = self.renamed.get(table)
        if not read and not names:
            return quoted(table)
        chosen = "*"
        if read:
            own = {quoted(self._own(table, c)): way for c, way in read.items()}
            chosen += f" REPLACE ({', '.join(f'{_number(c, way)} AS {c}' for c, way in own.items())})"
            for column in read:
                self.kinds[table][column] = "number"
        if names:
            chosen += f" RENAME ({', '.join(f'{quoted(a)} AS {quoted(b)}' for a, b in names.items())})"
        return f"(SELECT {chosen} FROM {quoted(table)})"

    def _lost(self) -> list[str]:
        """Texts that became blanks because they are no numbers."""
        out = []
        for column, how in self.read.items():
            for table, way in how.items() if isinstance(how, dict) else ():
                name = next(c for c in self.kinds[table] if c.lower() == column)
                own = quoted(self._own(table, name))
                rows = self.db.execute(
                    f"SELECT {own}, count(*) FROM {quoted(table)} WHERE {own} IS NOT NULL AND {_number(own, way)} "
                    "IS NULL GROUP BY 1 ORDER BY 2 DESC, 1"
                ).fetchall()
                if rows:
                    n = sum(k for _, k in rows)
                    out.append(
                        f"{_count(n, 'value')} of {name} in {table} {'is' if n == 1 else 'are'} no number and "
                        f"{'becomes a blank' if n == 1 else 'become blanks'}: {_or([v for v, _ in rows])}."
                    )
        return out

    def _as_numbers(self, column: str, kinds: dict[str, str]) -> dict | None:
        """What reading the texts of a column as numbers would give, for the tables where it is text."""
        found = []
        for table in [n for n, k in kinds.items() if k == "text"]:
            name = next(c for c in self.kinds[table] if c.lower() == column)
            _, every, lost, examples = self._way(table, name)
            source = f"SELECT DISTINCT {quoted(name)} AS v FROM {self.sources[table]}"
            shown = self.db.execute(
                f"SELECT v FROM ({source}) WHERE v IS NOT NULL ORDER BY v LIMIT 3"
            ).fetchall()
            found.append(
                {
                    "table": table,
                    "values": every,
                    "lost": lost,
                    "lost_such_as": examples,
                    "such_as": [v for (v,) in shown],
                }
            )
        if not any(f["lost"] < f["values"] for f in found):
            return None
        numbers, name = [n for n, k in kinds.items() if k == "number"], self.spelled[column]
        texts = "; ".join(f"text in {f['table']}, such as {_and(f['such_as'])}" for f in found)
        lost, every = sum(f["lost"] for f in found), sum(f["values"] for f in found)
        none = (
            f"{lost:,} of its {_count(every, 'text')} {'is' if lost == 1 else 'are'} no number."
            if lost
            else ""
        )
        said = f"{name} is number in {_and(numbers)} and {texts}. {none}".strip()
        return {"column": name, "numbers_in": numbers, "text_in": found, "said": said}

    def _perhaps(self, partly: list[dict]) -> list[dict]:
        """Two columns that may be the same one: no table has both, the names are alike and the kinds fit."""
        out = []
        for a, b in itertools.combinations(partly, 2):
            if set(a["in"]) & set(b["in"]) or not same_column(a["column"], b["column"]):
                continue
            kinds = {
                next(k for x, k in self.kinds[n].items() if x.lower() == c["column"].lower())
                for c in (a, b)
                for n in c["in"]
            }
            if len(kinds) == 1 or kinds == {"number", "text"}:
                keep, other = (a, b) if len(a["in"]) >= len(b["in"]) else (b, a)
                out.append(
                    {
                        "column": keep["column"],
                        "in": keep["in"],
                        "other": other["column"],
                        "other_in": other["in"],
                        "said": f"Only in {_and(other['in'])}: {other['column']}. Only in {_and(keep['in'])}: "
                        f"{keep['column']}. Are they the same?",
                    }
                )
        names = [n for one in out for n in (one["column"], one["other"])]
        return [one for one in out if names.count(one["column"]) == names.count(one["other"]) == 1]


def _shorter(store: Store, connection: duckdb.DuckDBPyConnection, pairs: list[tuple]) -> list[str]:
    """Notes about exact decimals that become usual numbers, because the column beside them holds these."""
    kinds = {t: data.table_types(store, t) for pair in pairs for t, _ in pair}
    said = {}
    for pair in pairs:
        for (table, column), (other, theirs) in (pair, pair[::-1]):
            mine, beside = kinds[table].get(column), kinds[other].get(theirs)
            if (table, column) in said or not sql.shortened(connection, table, column):
                continue
            if (
                mine in core.WHOLE_TYPES
                and beside in core.NUMERIC_TYPES - core.WHOLE_TYPES - core.EXACT_TYPES
            ):
                said[table, column] = (
                    f"{column} has whole numbers of more than 15 digits in {table}, and usual numbers in {other}, which "
                    "hold about 15. Different ones can become the same, so rows can be matched wrongly. Give both the type "
                    "Text on the Data page first."
                )
            elif mine in core.EXACT_TYPES and beside not in core.EXACT_TYPES:
                said[table, column] = (
                    f"{column} is an exact decimal in {table} and a usual number in {other}. Together they are usual "
                    "numbers, which hold about 15 digits, so longer values are rounded. To keep every digit, give both "
                    "the same exact type on the Data page first."
                )
    return [*said.values()]


def _under_each_other(kinds: dict[str, dict[str, str]]) -> list[tuple]:
    found: dict[tuple[str, str], list[tuple[str, str]]] = {}
    for name, columns in kinds.items():
        for column, kind in columns.items():
            if kind in ("date", "number"):
                found.setdefault((column.lower(), kind), []).append((name, column))
    return [pair for same in found.values() for pair in itertools.combinations(same, 2)]


def _words(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


# How a text can hold a number, as `portable.cast_expr` reads it: 1.5, or $1,200.50, or 1.200,50.
_WRITTEN = ("number", "amount", "amount_comma")
_DIGITS = {
    "number": r"^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$",
    "amount": r"^[+-]?(\d{1,3}(,\d{2,3})*,\d{3}(\.\d+)?|(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?)$",
    "amount_comma": r"^[+-]?(\d{1,3}(\.\d{3})+|\d+)(,\d+)?$",
}


def _number(value: str, way: str) -> str:
    text = f"trim({value})"
    if way != "number":
        text = (
            f"regexp_replace(regexp_replace({text}, '[$€£¥₹%\\s\\x{{A0}}]', '', 'g'), '^\\((.*)\\)$', '-\\1')"
        )
    plain = {
        "number": text,
        "amount": f"replace({text}, ',', '')",
        "amount_comma": f"replace(replace({text}, '.', ''), ',', '.')",
    }[way]
    read = f"TRY_CAST({plain} AS DOUBLE)"
    return f"CASE WHEN regexp_matches({text}, '{_DIGITS[way]}') AND isfinite({read}) THEN {read} END"


def _from(
    connection: duckdb.DuckDBPyConnection,
    names: list[str],
    columns,
    renamed: dict[str, dict[str, str]] | None = None,
) -> dict[str, dict]:
    """The table and column behind each column. With tables under each other, those of all of them."""
    out: dict[str, dict] = {c: {"from": [], "how": []} for c in columns}
    spelled = {c.lower(): c for c in out}
    for name in names:
        for column in connection.sql(f"SELECT * FROM {quoted(name)}").columns:
            now = (renamed or {}).get(name, {}).get(column, column).lower()
            if now in spelled:
                out[spelled[now]]["from"].append([name, column])
    return out


# ---- columns from other tables


class _Table:
    """A table, or several of one kind under each other, with the links that hang from it."""

    def __init__(self, connection: duckdb.DuckDBPyConnection, names: list[str]):
        self.db, self.names = connection, names
        self.label = _label(names) or _and(names)
        self.ending = _label(names) or "other"  # for the names of new columns
        self.source = quoted(names[0]) if len(names) == 1 else f"({_under(names)})"
        self.own = connection.sql(f"SELECT * FROM {self.source}")
        self.kinds = dict(zip(self.own.columns, map(_kind, self.own.types), strict=True))
        self.decimals = {
            c for c, t in zip(self.own.columns, self.own.types, strict=True) if t.id in ("double", "float")
        }
        self.whole = {c for c, t in zip(self.own.columns, self.own.types, strict=True) if "int" in t.id}
        self.dates = {
            c: t.id == "date"
            for c, t in zip(self.own.columns, self.own.types, strict=True)
            if self.kinds[c] == "date"
        }  # and whether they are days without a time
        self.zoned = {
            c
            for c, t in zip(self.own.columns, self.own.types, strict=True)
            if t.id == "timestamp with time zone"
        }  # moments that a clock can show twice, or in another order
        self.wide = self.kinds  # also with the columns that its links add
        self.origin = {c: (names[0], c) for c in self.kinds}
        self.made = _from(connection, names, self.kinds)
        self.answers: set[str] = set()  # the target, or made from it
        self.targets: set[str] = set()  # by their use in this table
        self.maybe: dict[
            str, str
        ] = {}  # what only equal values say about its columns, see `origin.answers_of`
        self.own: dict[
            str, set[str]
        ] = {}  # the dates that say when a value worked out with an answer was there
        self.asked = False  # whether the first table of all has a target
        self.links: list[_Link] = []
        self.steady = True  # its links neither repeat rows nor leave some out
        self.again = False  # the first table once more, for its earlier rows
        self.steps: dict[str, dict | None] = {}  # dates that name a step of time, see `origin.steps_of`

    def count(self) -> int:
        return self.db.execute(f"SELECT count(*) FROM {self.source}").fetchall()[0][0]

    def only_days(self, column: str) -> bool:
        """Whether a date never has a time, also when it is stored as a moment."""
        if not self.dates[column]:
            value = f"CAST({quoted(column)} AS TIMESTAMP)"
            found = self.db.execute(
                f"SELECT bool_and({value} = date_trunc('day', {value})) FROM {self.source}"
            ).fetchall()[0][0]
            self.dates[column] = found is not False
        return self.dates[column]

    def finish(self, known: set[str]) -> None:
        """Give the new columns their names, once all links of this table are worked out."""
        self.known = known
        wanted = [name.lower() for link in self.links for name, *_ in link.wanted()]
        taken = {c.lower() for c in self.kinds}
        twice = {n for n in wanted if n in taken or wanted.count(n) > 1}
        for link in self.links:
            link.added = []
            for name, column, how in link.wanted():
                name = _free(f"{name}_{link.other.ending}" if name.lower() in twice else name, taken)
                taken.add(name.lower())
                link.added.append((name, column, how))
                if column in link.other.origin and (how or "").split(" ")[0] in (
                    "",
                    "most_common",
                    LAST,
                    ROWS_BACK,
                    "first",
                ):
                    self.origin[name] = link.other.origin[column]
                reads = link.reads(column, how)
                behind = link.other.made.get(column) or {
                    "from": [[n, None] for n in link.other.names],
                    "how": [],
                }
                for more in reads[1:]:  # an own summary can read several columns
                    also = link.other.made[more]
                    behind = behind | {
                        "from": [*behind["from"], *(x for x in also["from"] if x not in behind["from"])]
                    }
                self.made[name] = behind | {"how": [how or "rows" if column is None else how, *behind["how"]]}
                self.made[name]["how"] = [h for h in self.made[name]["how"] if h]
                self.made[name]["how"] = [link.own_name(h) or h for h in self.made[name]["how"]]
                if link.time and all(
                    map(link.time.earlier, reads)
                ):  # only what came before the moment of the row
                    self.made[name]["earlier"] = "before"
                elif {*reads} & link.answers:
                    self.answers.add(name)
                if {*reads} & {*link.wrongly_dated()}:
                    self.answers.add(name)
                    self.own[name] = set()
                if link.picked:
                    self.answers.add(name)
            for column in link.recipe["fill"] or []:
                own, more = self.made[column], link.other.made[link.fills[column]]
                self.made[column] = own | {"from": [*own["from"], *more["from"]], "filled": True}
                if column in link.hollow and link.fills[column] in link.other.origin:
                    self.origin[column] = link.other.origin[link.fills[column]]
        if self.links:
            result = self.db.sql(self.query())
            self.wide = dict(zip(result.columns, map(_kind, result.types), strict=True))
        self.steady = not any(link.repeated or link.recipe["keep"] == "matching" for link in self.links)

    def passed(self) -> dict[str, str | None]:
        """The columns that the links add, each with the summary that goes on with it: a total of totals is a total,
        and an average of them would be no figure anybody asked for. None: a plain value of another table."""
        out: dict[str, str | None] = {}
        for link in self.links:
            before = link.other.passed()
            if link.repeated:  # a repeated total would count twice
                before = {c: "repeated" if how == "total" else how for c, how in before.items()}
            for name, column, how in link.added:
                if how and how.split()[0] in ("age", ROWS_BACK):  # no figure that could be summed up
                    how = None
                elif column is None:
                    how = "total"  # the number of rows
                elif how is None:
                    how = before.get(column)
                out[name] = how
        return out

    def rows(self) -> str:
        """A query for all rows, with the columns that the links add."""
        if self.links:
            return self.query()
        if self.again:
            return f"SELECT * FROM {past_rows.once_more(self.names[0])}"
        return "\n  UNION ALL BY NAME\n  ".join(f"SELECT * FROM {quoted(n)}" for n in self.names)

    @staticmethod
    def _in(link: _Link, i: int, count: str, first: str, joined: str) -> str:
        """One new column of a summary of the time before each row."""
        _, column, how = link.added[i]
        if column is None:
            return count
        if how == "days_since":
            return link.time.since(first, f"{joined}.v{i}")
        return link.time.beside(column, how, first, joined) if in_time.place(how) else f"{joined}.v{i}"

    def numbered(self) -> str:
        if self.links:
            return self.query(numbered=True)
        rows = self.source if len(self.names) == 1 else f"(\n  {self.rows()}\n  )"
        return f"SELECT row_number() OVER () AS {_NR}, * FROM {rows}"

    def query(
        self,
        ordered: bool = False,
        numbered: bool = False,
        start: str | None = None,
        only: dict[_Link, str] | None = None,
    ) -> str:
        """One readable query. `start` and `only` replace the rows of this table and of the others."""
        parts: dict[str, str] = {}

        def part(wanted: str, at: int, text: str) -> str:
            taken = self.known | {n.strip('"') for n in parts}  # a table can be called "other", too
            name = quoted(_free(wanted if at == 0 else f"{wanted}_{at + 1}", taken))
            parts[name] = text
            return name

        first = part("first", 0, start or f"SELECT row_number() OVER () AS {_NR}, * FROM {self.source}")
        chosen, joins, order, where = [], [], [f"{first}.{_NR}"], []
        filled: dict[str, list[str]] = {}  # columns of this table, and where their blanks find a value
        for at, link in enumerate(self.links):
            some = (only or {}).get(link)
            on = range(1, len(link.pairs) + 1)
            if link.recipe["repeats"] == "each":
                rows = f"SELECT row_number() OVER () AS {_NR}, * FROM (\n  {some}\n  )" if some else None
                joined = part("other", at, rows or link.other.numbered())
                order.append(f"{joined}.{_NR}")
                right = link.keys(1, f"{joined}.")
                chosen += [f"{joined}.{quoted(c)} AS {quoted(n)}" for n, c, _ in link.added]
                for c in link.recipe["fill"] or []:
                    filled.setdefault(c, []).append(f"{joined}.{quoted(link.fills[c])}")
            elif link.recipe["repeats"] in in_time.ONE:
                time = link.time
                source = part("other", at, some or link.other.numbered())
                joined = part(link.recipe["repeats"], at, time.candidates(source))
                chosen += [f"{time.value(c, first, joined)} AS {quoted(n)}" for n, c, _ in link.added]
                for c in link.recipe["fill"] or []:
                    filled.setdefault(c, []).append(time.value(link.fills[c], first, joined))
                joins.append(time.join(first, joined))
                if link.recipe["keep"] == "matching":
                    where.append(time.reached(first, joined))
                continue
            elif link.time:
                rows = some or link.other.rows()
                if in_time.ordered(link.added):  # the order in the file decides between equal moments
                    rows = f"SELECT row_number() OVER () AS {_NR}, * FROM (\n  {rows}\n  )"
                joined = part("before", at, link.time.before(first, part("other", at, rows)))
                # Nothing in that time is a count of 0. Without a moment, nobody can say.
                moment = f"{first}.{quoted(link.recipe['known_by'])}"
                count = f"CASE WHEN {moment} IS NOT NULL THEN coalesce({joined}.v0, 0) END"
                chosen += [
                    f"{self._in(link, i, count, first, joined)} AS {quoted(n)}"
                    for i, (n, *_) in enumerate(link.added)
                ]
                how = "LEFT JOIN" if link.recipe["keep"] == "all" else "JOIN"
                joins.append(f"{how} {joined} ON {first}.{_NR} = {joined}.nr")
                continue
            else:
                source = part("other", at, some or link.other.rows())
                joined = part("summary", at, link.summary(source))
                right = [f"{joined}.key{i}" for i in on]
                chosen += [
                    f"{f'coalesce({joined}.v0, 0)' if c is None else f'{joined}.v{i}'} AS {quoted(n)}"
                    for i, (n, c, _) in enumerate(link.added)
                ]
            same = " AND ".join(f"{a} = {b}" for a, b in zip(link.keys(0, f"{first}."), right, strict=True))
            joins.append(f"{'LEFT JOIN' if link.recipe['keep'] == 'all' else 'JOIN'} {joined} ON {same}")
        hollow = {c for link in self.links for c in link.hollow}
        own = ", ".join(
            f"coalesce({', '.join(v if c in hollow else [f'{first}.{quoted(c)}', *v])}) AS {quoted(c)}"
            for c, v in filled.items()
        )
        chosen.insert(0, f"{first}.* EXCLUDE ({_NR}){f' REPLACE ({own})' if own else ''}")
        by = ", ".join(order)
        if numbered:
            chosen.insert(0, f"row_number() OVER (ORDER BY {by}) AS {_NR}")
        head = ", ".join(f"{name} AS (\n  {text}\n)" for name, text in parts.items())
        body = f"WITH {head}\nSELECT\n  " + ",\n  ".join(chosen) + "\n" + "\n".join([f"FROM {first}", *joins])
        if where:
            body += f"\nWHERE {' AND '.join(where)}"
        return body + (f"\nORDER BY {by}" if ordered else "")


class _Link:
    """How the rows of one table find theirs in another one, and which columns that adds."""

    alone = False  # whether it is one table that is summarized, see `groups.py`

    def __init__(self, recipe: dict, table: _Table, other: _Table):
        self.db, self.recipe, self.table, self.other = table.db, recipe, table, other
        self.base = table.label
        self.copies: list[str] = []
        self.compared: dict[
            str, tuple[int, int]
        ] = {}  # columns that both have: blanks to fill, and other values
        self.added: list[tuple[str, str | None, str | None]] = []
        self.codes: list[str] = []  # numbers that look like names, so their most common value was suggested
        self.suggested = self.repeated = self.before = False
        self.disagree: list[str] = []  # rows of the two tables that do not say the same
        self.unused: list[str] = []  # own summaries where nothing is summarized
        self.idle: list[str] = []  # measures there
        self.unclear: list[str] = []  # summaries that stay blank, and rows that two could be the last of
        self.ahead, self.dates = 0, ("", "")  # rows that get something dated later, and the two dates
        self.fills: dict[str, str] = {}  # columns that both tables have, by their name in the first one
        self.hollow: set[str] = set()  # those without a single value in the first table
        # Summaries that somebody wrote: how each was given, as it was read, what it gives, and if that can be endless.
        self.own: list[tuple[dict, own_summary.Own, str, bool]] = []
        self._whats: dict[str, str] = {}
        self.time: in_time.InTime | None = None
        self.facts: dict = {}
        for a, b in recipe["on"] or []:
            for column, side in ((a, table), (b, other)):
                if column not in side.kinds:
                    raise PipelineError(f"{side.label} has no column named '{column}'.", "column_missing")
            if a in recipe.get("same", {}) and not table.kinds[a] == other.kinds[b] == "text":
                raise PipelineError(f"same pairs names, and {a} = {b} is not text in both tables.")

    @property
    def answers(self) -> set[str]:
        """The columns of the other table that hold what the project wants to find out, or were made from it. Without
        a target in the first table, one row of the other table may be just where people get it from."""
        return self.other.answers if self.other.asked or self.recipe["repeats"] == "summary" else set()

    @property
    def picked(self) -> bool:
        """Whether what the project wants to find out decided which rows the other table has. Then the number of its rows
        and the age of one can tell the answer, also from a row of another moment: with one row kept per day, the other
        row of that day is only found where it won."""
        columns = [self.recipe["dated"]] if self.time else [b for _, b in self.recipe["on"] or []]
        return self.other.asked and any(c in self.other.answers for c in columns)

    @property
    def targets(self) -> set[str]:
        """The target, and the event, of the table that gets the new columns."""
        return self.table.targets

    @property
    def pairs(self) -> list[list[str] | None]:
        """What the rows are matched on. Tables that share only the time have one match for all rows."""
        return self.recipe["on"] or [None]

    @property
    def left(self) -> dict[str, str]:
        return self.table.kinds

    @property
    def right(self) -> dict[str, str]:
        return self.other.wide

    def from_other(self) -> str:
        return f"({self.other.rows()})"

    # -- how two columns are compared

    def keys(self, side: int, alias: str = "") -> list[str]:
        """The columns to match on, in a form that is equal on both sides."""
        out = []
        for pair in self.pairs:
            if pair is None:
                out.append("1")
                continue
            kinds = (self.left[pair[0]], self.other.kinds[pair[1]])
            value = f"{alias}{quoted(pair[side])}"
            if side == 0 and (names := self.recipe.get("same", {}).get(pair[0])):
                which = " ".join(f"WHEN {_words(a)} THEN {_words(b)}" for a, b in names.items())
                value = f"CASE {value} {which} ELSE {value} END"
            out.append(self._comparable(value, kinds))
        return out

    def _comparable(self, value: str, kinds: tuple[str, str]) -> str:
        if kinds == ("text", "text"):
            return f"lower(trim({value}))" if self.recipe["loose"] else value
        if kinds[0] == kinds[1]:
            return value
        if set(kinds) == {"number", "text"}:  # 7 and "007" are the same number
            return f"TRY_CAST({value} AS DECIMAL(38, 6))"
        if set(kinds) == {"date", "text"}:
            return f"TRY_CAST({value} AS TIMESTAMP)"
        return f"CAST({value} AS VARCHAR)"

    # -- suggestions

    def _candidates(self) -> list[list[str]]:
        """Pairs whose names say that they hold the same thing."""

        def plain(name: str) -> str:
            return re.sub(r"[\W_]+", "", name.lower())

        def names(column: str, table: str) -> set[str]:
            """nflId and nfl_id are the same, and so are customer_id and the id of customers."""
            name, owner = plain(column), re.sub(r"\d+$", "", plain(table))
            owner = re.sub(r"(ies|s)$", lambda m: "y" if m[0] == "ies" else "", owner)
            if name == "id":
                return {f"{owner}id"}
            return {name, name.removesuffix("id")} if len(name) > 4 and name.endswith("id") else {name}

        pairs = []
        for a in self.left:
            for b in self.right:
                same = plain(a) == plain(b)
                if same or names(a, self.base) & names(b, self.other.label):
                    pairs.append((a, b))
        fits = [(a, b) for a, b in pairs if not self._measured(a, b)]
        # A column called only "id" counts the rows of its own table, so it is the last choice.
        weak = [p for p in fits if _plain_id(p)]
        good = sorted((p for p in fits if p not in weak), key=lambda p: not _is_id(p[0]))
        return [list(p) for p in [*good, *weak][:8]]

    def _measured(self, a: str, b: str) -> bool:
        """Prices and weights with decimals can be equal by chance. They do not say which rows belong together."""
        return (a in self.table.decimals or b in self.other.decimals) and not (_is_id(a) and _is_id(b))

    def as_before(self, links: list[dict]) -> bool:
        """Match the rows as in the last combination of these tables, if their columns are still there."""
        for a, b in ((a, b) for a in self.table.names for b in self.other.names):
            link = matches.between(links, a, b)
            if not link or not matches.fits(link, self.left, self.other.kinds):
                continue
            self.recipe |= {"on": link["on"], "loose": self.recipe["loose"] or link.get("loose", False)}
            if self.recipe["repeats"] is None and not any(self.recipe[k] for k in matches.TIME):
                self.recipe |= {k: link[k] for k in matches.TIME if k in link}
            self.before = self.suggested = True
            return True
        return False

    def suggest(self) -> list[list[str]]:
        """One column that names the rows of a table if there is one, otherwise the columns that do so together.

        Capitals and spaces do not count here. If they matter, the user is told how many rows they cost.
        """
        useful, loose = [], self.recipe["loose"]
        self.recipe["loose"] = True
        for pair in self._candidates():
            self.recipe["on"] = [pair]
            left, right = self.keys(0)[0], self.keys(1)[0]
            a, a_rows, b, b_rows, both = self.db.execute(
                f"WITH __l AS (SELECT {left} AS k, count(*) AS n FROM {self.table.source} WHERE k IS NOT NULL GROUP BY k), "
                f"__r AS (SELECT {right} AS k, count(*) AS n FROM {self.from_other()} WHERE k IS NOT NULL GROUP BY k) "
                "SELECT (SELECT count(*) FROM __l), (SELECT sum(n) FROM __l), (SELECT count(*) FROM __r), "
                "(SELECT sum(n) FROM __r), (SELECT count(*) FROM __l SEMI JOIN __r USING (k))"
            ).fetchall()[0]
            if both:
                one = a == a_rows or b == b_rows
                useful.append({"pair": pair, "one": one, "share": both / min(a, b), "id": _is_id(pair[0])})
        self.recipe |= {"on": None, "loose": loose}
        single = [u for u in useful if u["one"] and (u["id"] or u["share"] >= 0.5)]
        if single:
            return [max(single, key=lambda u: (not _plain_id(u["pair"]), u["id"], u["share"]))["pair"]]
        ids = [u["pair"] for u in useful if u["id"]]
        return ids or [u["pair"] for u in useful if u["share"] >= 0.5]

    def _suggest_measures(self) -> dict[str, list[str]]:
        used = {b for _, b in self.recipe["on"]}
        if self.other.again:
            # Earlier answers have to be asked for, with the time after which they are known.
            rest = [c for c in self.right if not self._says_which(c) and c not in self.answers]
            found = {c: [LAST] for c in rest if self.right[c] in ("number", "yes/no")}
            return found | {self.recipe["dated"]: ["days_since"]}
        # The number of different visit ids is the number of visits, which is there anyway.
        ids = [c for c in self.right if _is_id(c) and c not in used]
        own = set()
        if ids:
            counts = ", ".join(f"approx_count_distinct({quoted(c)})" for c in ids)
            rows, *different = self.db.execute(
                f"SELECT count(*), {counts} FROM {self.from_other()}"
            ).fetchall()[0]
            own = {c for c, n in zip(ids, different, strict=True) if n > 0.8 * rows}
        out: dict[str, list[str]] = {}
        passed, usual = self.other.passed(), LAST if self.time else "most_common"
        for column, kind in self.right.items():
            if column in used:
                continue
            if passed.get(column) in _GOES_ON:
                out[column] = [passed[column]]
            elif passed.get(column) or column in own:  # an average of averages is not the average of all rows
                continue
            elif _is_id(column):
                if not self.picked:  # as good as the number of rows
                    out[column] = ["different"]
            elif kind in ("number", "yes/no"):
                out[column] = ["average"]
            elif column in passed and kind == "text":  # it was chosen, so it does not disappear on the way
                out[column] = [usual]
        self.codes = self._maybe_codes([c for c, m in out.items() if m == ["average"]])
        return out | {c: [usual] for c in self.codes}

    def _maybe_codes(self, columns: list[str]) -> list[str]:
        """Whole numbers from 1 up with few different values often stand for names, such as 1 = left. An average of
        those means nothing. With a 0 among them they are more likely counts, such as the number of children."""
        columns = [c for c in columns if c in self.other.whole]
        if not columns:
            return []
        ask = ", ".join(
            f"approx_count_distinct({c}), count({c}), min({c}), max({c})" for c in map(quoted, columns)
        )
        facts = self.db.execute(f"SELECT {ask} FROM {self.from_other()}").fetchall()[0]
        out = []
        for i, column in enumerate(columns):
            different, filled, low, high = facts[4 * i : 4 * i + 4]
            few = 3 <= different <= min(20, filled / 20) and low >= 1 and high <= 99
            few = few and summaries.by_name(column) == "number"  # dose_mg with 10, 20 and 40 is an amount
            if filled and (few or (different > 2 and _CODE_NAME.search(column))):
                out.append(column)
        return out

    # -- the facts

    def work(self, say: Progress) -> None:
        """Count what matches and fill in what the recipe leaves open."""
        recipe = self.recipe
        on = _and([a for a, _ in recipe["on"]] or ["time"])
        say(f"Matching {self.base} and {self.other.label} on {on}", None)
        self.facts = facts = self._facts()
        asked = recipe["repeats"] is not None
        if not asked:
            recipe["repeats"] = "summary" if facts["most_per_key"] > 1 else "each"
            # Many rows on both sides, both with a moment: a log, and results that come in now and then.
            if facts["most_per_key"] > 1 and facts["left"]["most"] > 1 and all(in_time.InTime.moments(self)):
                recipe["repeats"] = "latest"
                if facts["right"]["usual"] >= 3 * facts["left"]["usual"]:  # the log is the other one
                    recipe["repeats"] = "summary"
                    recipe |= {
                        k: c[0]
                        for k, c in zip(("known_by", "dated"), in_time.InTime.moments(self), strict=True)
                    }
                    self._settle_time()
                    self.time.suggest_back()
        if recipe["repeats"] == "each" and facts["most_per_key"] == 1 and all(in_time.InTime.moments(self)):
            self.ahead, rows, dated = self._not_known_yet()
            # One result per product, in the middle of its log: it stays blank until then.
            if not asked and 0 < self.ahead < rows and facts["left"]["most"] > 1:
                recipe |= {"repeats": "latest", "dated": dated}
                self.ahead = 0
        self._settle_time()
        self._pair_up()
        if recipe["repeats"] in in_time.ONE:
            say(f"Comparing the times of {self.base} and {self.other.label}", None)
            self.time.look()
        if self.other.again and recipe["on"] and facts["right"]["most"] == 1:
            past_rows.refuse_single(self)
        if recipe["repeats"] in in_time.ONE or facts["right"]["most"] == 1:
            self._leave_out_copies()
        self.settle(anew=False)
        if self.time and recipe["repeats"] == "summary":
            say(f"Looking at the time before each row of {self.base}", None)
            self.time.look()
        self.repeated = recipe["repeats"] == "each" and facts["most_matched"] > 1
        if not self.time:
            facts["almost"] = self._tells_the_target()
        self.disagree = [] if self.time else [*self._several(), *self._different()]
        self.unclear = self._try_out() if recipe["repeats"] == "summary" else []

    def told_by_rows(self) -> str | None:
        """What to know if the target chose the rows of the other table. Then whether a row finds one at all, and so
        whether a new column is blank, goes with the answer, however far apart the two rows are."""
        if not self.picked:
            return None
        each, waits = self.recipe["repeats"] == "each", self.time and self.time.waits()
        so = [f"no row of the same {'day' if self.time.by_day else 'moment'} counts"] if waits else []
        if not each:
            so.append(f"{'no age and ' if self.time else ''}no number of rows is added")
        return (
            f"Which rows {self.other.label} has depends on what the project wants to find out. "
            + (f"So {', and '.join(so)}. " if so else "")
            + f"Each of its columns can {'' if each else 'still '}tell a model the answer, also by a blank"
            + (" or by the number of rows" if each else "")
            + ". Leave them out unless they are known by then."
        )

    def maybe_told(self) -> str | None:
        """What to know if a column with the values of the target chose the rows, or was used for a column. That can be
        chance, so nothing else changes."""
        if self.picked or not self.other.asked or not self.other.maybe:
            return None
        other, maybe = self.other.label, self.other.maybe
        if said := maybe.get(""):
            return (
                f"{said}. So which rows {other} has may depend on what the project wants to find out, and each of its "
                "columns may tell a model the answer, also by a blank, the age or the number of rows. Leave them out "
                "unless they are known by then."
            )
        if not (columns := [c for c in dict.fromkeys(c for _, c, _ in self.wanted()) if c in maybe]):
            return None
        it = "it" if len(columns) == 1 else "them"
        return (
            f"{maybe[columns[0]]}. So {in_time.few(columns)} of {other} may tell a model the answer. Leave {it} out unless "
            f"{'it is' if len(columns) == 1 else 'they are'} known by then."
        )

    def wrongly_dated(self) -> list[str]:
        """Columns that a query worked out with the target, and that are matched by a date which is not the one of
        their values, such as the first one of each person. No comparison of moments keeps the answer out of them."""
        if not self.time or self.picked or not self.other.asked:
            return []
        own, columns = self.other.own, [c for _, c, _ in self.wanted()]
        columns += [
            self.fills[c] for c in self.recipe["fill"] or [] if c in self.fills and c not in self.targets
        ]
        return [c for c in dict.fromkeys(columns) if c in own and self.recipe["dated"] not in own[c]]

    def told_whenever(self) -> str | None:
        if not (columns := self.wrongly_dated()):
            return None
        one = len(columns) == 1
        return (
            f"{in_time.few(columns)} of {self.other.label} {'was' if one else 'were'} worked out with what the project "
            f"wants to find out, and {self.recipe['dated']} does not say when {'its' if one else 'their'} values were "
            f"there. So {'it' if one else 'they'} can tell a model the answer, whichever row counts. Leave "
            f"{'it' if one else 'them'} out unless {'it is' if one else 'they are'} known by then."
        )

    def in_short(self, ask: str) -> str:
        """The first words of what `told_by_rows`, `later` and the others say."""
        ahead = (self.time.facts.get("ahead") if self.time else self.ahead) if ask == "later" else 0
        return f"{_count(ahead)} get values from after their own time" if ahead else _SHORT.get(ask, "")

    def _tells_the_target(self) -> list[str]:
        """Columns that would hand a model the answer, in a match without time. The user knows if they come in time."""
        if not self.targets or not self.recipe["on"] or self.picked:  # `told_by_rows` speaks for all of them
            return []
        other, columns = (
            self.other.label,
            list(dict.fromkeys(c for _, c, _ in self.wanted() if c is not None)),
        )
        made, out = [c for c in columns if c in self.answers], []
        same, almost = in_time.like_a_target(self, [c for c in columns if c not in made])
        if made := [c for c in columns if c in made or c in same]:
            one = len(made) == 1
            out.append(
                f"{in_time.few(made)} of {other} {'is' if one else 'are'} what the project wants to find out, or can be made from it. "
                f"A model would learn the answer from {'it' if one else 'them'}, so leave {'it' if one else 'them'} out "
                f"unless {'it is' if one else 'they are'} known by then."
            )
        same_on = _and([a for a, _ in self.recipe["on"]])
        return out + [
            in_time.almost_the_target(column, other, target, f"for the same {same_on}", alike)
            for column, (target, alike) in almost.items()
        ]

    def _several(self) -> list[str]:
        """When most matches have one row in the other table and a few have more, those few may be mistakes. And when
        most have several rows on both sides, every row of one meets every row of the other."""
        width, matched = range(len(self.recipe["on"])), self.facts["right"]["matched_keys"]
        ks, key = ", ".join(f"k{i}" for i in width), _and([a for a, _ in self.recipe["on"]])
        if self.facts["most_matched"] < 2:
            return []
        more, both = self.db.execute(
            f"SELECT count(*) FILTER (__r.n > 1), count(*) FILTER (__r.n > 1 AND __l.n > 1) FROM __r JOIN __l USING ({ks})"
        ).fetchall()[0]
        other = self.other.label
        if 2 * both > matched:
            text = (
                f"{both:,} of {matched:,} matches have several rows in {self.base} and in {other}. A further column, "
                "such as a date, may be missing in the match."
            )
            short = f"{both:,} matches have several rows in both tables"
            return [Note(text, short, "A further column, such as a date, may be missing.", WRONG, "match")]
        own = [c for c in self.right if c not in {b for _, b in self.recipe["on"]}]
        if not more or 2 * more >= matched or not own:
            return []
        keys = ", ".join(f"{k} AS k{i}" for i, k in enumerate(self.keys(1)))
        several = f"(SELECT {ks} FROM __r SEMI JOIN __l USING ({ks}) WHERE n > 1)"
        rows = self.db.execute(
            f"SELECT any_value(s), max(n), {', '.join(f'count(DISTINCT v{i})' for i in range(len(own)))} FROM ("
            f"SELECT {keys}, concat_ws(' / ', {', '.join(f'CAST({quoted(b)} AS VARCHAR)' for _, b in self.recipe['on'])}) "
            f"AS s, count(*) OVER (PARTITION BY {', '.join(self.keys(1))}) AS n, "
            f"{', '.join(f'{quoted(c)} AS v{i}' for i, c in enumerate(own))} FROM {self.from_other()}"
            f") SEMI JOIN {several} USING ({ks}) GROUP BY {ks} ORDER BY {ks}"
        ).fetchall()
        summed = self.recipe["measures"] if self.recipe["repeats"] == "summary" else None
        apart = [
            c for c in own if summed is not None and c not in summed
        ]  # one value for several rows has no meaning
        rows = [r for r in rows if max(r[2:]) > 1]
        if not rows:
            return []
        differ = [c for i, c in enumerate(own) if any(r[2 + i] > 1 for r in rows)]
        shown = [*differ[:4], f"{len(differ) - 4} more columns"] if len(differ) > 5 else differ
        names = [str(r[0]) for r in rows]
        names = [*names[:3], f"{len(names) - 3:,} more"] if len(names) > 4 else names
        most = "two rows" if max(r[1] for r in rows) == 2 else f"up to {max(r[1] for r in rows):,} rows"
        mixed = " The new columns mix them." if self.recipe["repeats"] == "summary" else ""
        if mixed and apart:
            named = [*apart[:4], f"{len(apart) - 4} more columns"] if len(apart) > 5 else apart
            mixed = (" The new numbers mix them." if summed else "") + f" Not added: {_and(named)}."
        one, has = len(rows) == 1, "has" if len(rows) == 1 else "have"
        text = (
            f"{len(rows):,} of {matched:,} values of {key} {has} {most} in {other}, with "
            f"different {_and(shown)}: {_and(names)}.{mixed} If only one of these rows is right, take the others out of "
            f"{other} first, with a filter step."
        )
        then = "Their values are mixed into one row." if summed else ""
        if self.repeated or self.recipe["repeats"] == "each":
            then = f"Rows of {self.base} are repeated for them."
        return [Note(text, f"{len(rows):,} {self.each()[not one]} {has} {most}", then, LOOK, "rows")]

    def _different(self) -> list[str]:
        """A column that both tables have and that differs in a few rows only."""
        if self.recipe["repeats"] != "each" or self.facts["right"]["most"] != 1:
            return []
        used, mine = {b for _, b in self.recipe["on"]}, {c.lower(): c for c in self.left}
        added = self.recipe["columns"] if self.recipe["columns"] is not None else list(self.right)
        used |= {
            self.fills[c] for c in self.recipe["fill"] or [] if c in self.fills
        }  # these get no second column
        twice = [c for c in added if c in self.right and c not in used and c.lower() in mine]
        if not twice:
            return []
        same = " AND ".join(f"{a} = {b}" for a, b in zip(self.keys(0, "l."), self.keys(1, "r."), strict=True))
        differs = ", ".join(
            f"count(*) FILTER (CAST(l.{quoted(mine[c.lower()])} AS VARCHAR) <> CAST(r.{quoted(c)} AS VARCHAR))"
            for c in twice
        )
        rows, *found = self.db.execute(
            f"SELECT count(*), {differs} FROM {self.table.source} l JOIN {self.from_other()} r ON {same}"
        ).fetchall()[0]
        return [
            Note(
                f"{c} differs in {n:,} of {rows:,} matched rows, so the one of {self.other.label} is added as a second "
                "column. Find out which one is right.",
                f"{c} differs in {_count(n, 'matched row')}",
                "It is added as a second column.",
            )
            for c, n in zip(twice, found, strict=True)
            if 0 < 2 * n < rows
        ]

    def _not_known_yet(self) -> tuple[int, int, str]:
        """How many rows come before the one row they match, of how many, and the date that says so."""
        recipe = self.recipe
        self.recipe = recipe | in_time.ORIGINAL | {"repeats": "latest"}
        try:
            way = in_time.InTime(self)
        finally:
            self.recipe = recipe
        same = " AND ".join(f"{a} = {b}" for a, b in zip(self.keys(0, "l."), self.keys(1, "r."), strict=True))
        dated = f"r.{quoted(way.recipe['dated'])}"
        now, then = way._now("l"), way._known(dated) if way.step else way._then(dated)
        ahead, rows = self.db.execute(
            f"SELECT count(*) FILTER ({then} > {now}), count({then} > {now}) "
            f"FROM {self.table.source} l JOIN {self.other.source} r ON {same}"
        ).fetchall()[0]
        self.dates = way.recipe["known_by"], way.recipe["dated"]
        return ahead, rows, way.recipe["dated"]

    def later(self) -> str | None:
        """Why a model must not learn from this, if it has to answer at the moment of each row."""
        if self.time:
            return self.time.later()
        almost = self.facts.get("almost", [])
        if not self.ahead:
            return " ".join(almost) or None
        mine, dated = self.dates
        after = f"{dated} is after {mine}"
        if self.other.steps.get(dated):
            after = f"{dated} names the start of a step, and its values were known at the end"
        late = (
            f"{_count(self.ahead)} of {self.base} get values of {self.other.label} that are dated later than the row "
            f'({after}). If they were not known yet, choose "The last one known by then".'
        )
        return " ".join([*almost, late])

    def settle(self, anew: bool = True) -> None:
        if anew:
            self._settle_time()
            self._pair_up()
        self._check_fill()
        summary = self.recipe["repeats"] == "summary"
        if self.recipe.get("renew"):
            self._renew()
        if not summary and (idle := [c for c, m in (self.recipe["measures"] or {}).items() if m]):
            self.idle = [
                f"The measures of {_and(idle)} are left out, because the rows of {self.other.label} are not summarized here: "
                f"repeats is {self.recipe['repeats']}. Set repeats to summary to have them."
            ]
        self.recipe["measures"] = self._valid_measures(self.recipe["measures"]) if summary else None
        if not summary:
            self.recipe.pop("order", None)
        self._read_own()
        if self.time:
            self.time.settle()

    def _renew(self) -> None:
        recipe, own = self.recipe, self.other.kinds
        recipe["renew"] = False
        if recipe["measures"] is not None:
            passed = {c: m for c, m in self._suggest_measures().items() if c not in own}
            recipe["measures"] = {c: m for c, m in recipe["measures"].items() if c in own} | passed
        if recipe["columns"] is not None:
            passed = [c for c in self.right if c not in own]
            recipe["columns"] = [c for c in recipe["columns"] if c in own] + passed

    def _settle_time(self) -> None:
        self.time = in_time.InTime(self) if in_time.used(self.recipe) else None
        if not self.time:
            self.recipe |= in_time.ORIGINAL

    def taken(self) -> list[str]:
        """The columns of the other table that the result needs."""
        wanted = [
            c for _, column, how in self.wanted() if column is not None for c in self.reads(column, how)
        ]
        return list(dict.fromkeys(wanted + [self.fills[c] for c in self.recipe["fill"] or []]))

    def each(self) -> tuple[str, str]:
        """What one match is about, for one and for several, such as patient and patients."""
        return one_and_many(self.recipe["on"], self.base, self.facts["left"]["most"] <= 1)

    # -- blanks of a column that both tables have

    def _pair_up(self) -> None:
        """Columns of the same name and kind. One without any value has no kind of its own."""
        used = {c for pair in self.recipe["on"] for c in pair}
        if self.time:
            used |= {self.recipe["known_by"], *self.time.not_added()}
        self.fills, self.hollow = {}, set()
        if self.recipe["repeats"] == "summary":
            return
        theirs = {c.lower(): c for c in self.right if c not in used}
        same = {c: theirs[c.lower()] for c in self.left if c not in used and c.lower() in theirs}
        for mine, other in same.items():
            empty = (
                self.left[mine] == "text"
                and not self.db.execute(f"SELECT count({quoted(mine)}) FROM {self.table.source}").fetchall()[
                    0
                ][0]
            )
            if empty:
                self.hollow.add(mine)
            if empty or self.left[mine] == self.right[other]:
                self.fills[mine] = other

    def _check_fill(self) -> None:
        asked = self.recipe["fill"]
        if self.recipe["repeats"] == "summary":
            self.recipe["fill"] = None
            return
        for column in asked or []:
            if column not in self.fills:
                raise PipelineError(
                    f"The blanks of '{column}' cannot be filled from {self.other.label}. Both tables need a column with "
                    "that name and the same kind of values, and it cannot be one that the rows are matched on.",
                    "column_missing",
                )
        self.recipe["fill"] = list(dict.fromkeys(asked or []))

    def sentence(self) -> str:
        left, recipe = self.facts["left"], self.recipe
        if self.other.again:
            return past_rows.sentence(self)
        if self.time and left["shared"]:
            return self.time.sentence()
        if not left["matched"]:
            key = _and([a for a, _ in recipe["on"]] or ["time"])
            return f"No row matches: {self.base} and {self.other.label} have no {key} in common. Choose other columns."
        alone, one = left["rows"] - left["matched"], left["matched"] == 1
        who = f"{left['matched']:,} of the {_count(left['rows'])}" if alone else f"All {_count(left['rows'])}"
        rest = "The other one" if alone == 1 else f"The other {alone:,}"
        stays, are = ("stays", "is") if alone == 1 else ("stay", "are")
        blanks = (
            "with a count of 0 and blanks in the other new columns."
            if recipe["repeats"] == "summary"
            else "with blanks in the new columns."
        )
        then = f" {rest} {stays} in, {blanks}" if recipe["keep"] == "all" else f" {rest} {are} left out."
        return f"{who} of {self.base} find{'s' if one else ''} a match in {self.other.label}.{then if alone else ''}"

    def copied(self) -> dict:
        """What this link writes from one row of the other table to many rows. An empty `by` means the time alone."""
        columns = [name for name, *_ in self.added] + (self.recipe["fill"] or [])
        by = [a for a, _ in self.recipe["on"]]
        out = {"by": by, "table": self.other.label, "columns": columns, "moment": self.recipe["known_by"]}
        return out | ({"later": later} if (later := self.later()) else {})

    def rules(self) -> dict[str, str]:
        """How each new column was made. Whoever asks a model about new rows has to make it in the same way."""
        same = _and([a if a == b else f"{a} = {b}" for a, b in self.recipe["on"]] or [""])
        rows = f"{self.other.label}{f' with the same {same}' if same else ''}{f', {self.time.rule()}' if self.time else ''}"
        out = {}
        for name, column, how in self.added:
            if (own := own_summary.number(how)) is not None:
                given = self.recipe["own"][own]
                whose = {"assistant": "proposed by an assistant", "saved": "saved for all projects"}
                out[name] = (
                    f"own summary in DuckDB {duckdb.__version__}: {given['sql']}, {whose.get(given['by'], 'written by a person')}, in {rows}"
                )
                continue
            if said := past_rows.told(column, how, self):
                out[name] = f"{said} {rows}{self._ordered_by(how)}"
                continue
            way, _, place = (how or "").partition(" ")
            what = "how old the value is" if how == "age" else "number of rows" if column is None else column
            if place:
                which = "the last row" if place == "1" else f"row {place} counted back"
                what = f"{'how old it is' if way == 'age' else column} in {which}"
            elif how and how != "age" and column:
                what = f"{how.replace('_', ' ')} of {column}"
            out[name] = (
                f"{what}{' in' if (how and how != 'age') or (column is None and how is None) else ', from'} {rows}"
                + self._ordered_by(how or "")
            )
        limits = self.recipe["back_of"] or {}
        for name, column, _ in self.added:
            if column in limits:
                out[name] += f"; {name} at most {in_time.in_words(limits[column], self.time.dates)}"
        out |= {c: f"blanks filled with {self.fills[c]}, from {rows}" for c in self.recipe["fill"] or []}
        apart = self.time.apart() if self.time else set()
        for name, column in [*((n, c) for n, c, _ in self.added), *self.fills.items()]:
            if column in apart and name in out:
                out[name] += f"; {name} never from the same {'day' if self.time.by_day else 'moment'}"
        if said := [
            f"{a} counts as {b}" for names in self.recipe.get("same", {}).values() for a, b in names.items()
        ]:
            more = f" and {len(said) - 3} more" if len(said) > 3 else ""
            out = {c: f"{text}; {', '.join(said[:3])}{more}" for c, text in out.items()}
        return out

    def about(self) -> dict:
        """What the page needs to draw this link and its settings."""
        fits = {c: _FITS[k] for c, k in self.right.items()}
        out = {
            "tables": self.other.names,
            "to": self.table.names[0],
            "other": self.other.label,
            "options": {"left": self.left, "right": self.right, "other": self.other.label, "fits": fits},
            "own": list(self.other.kinds),
            "moments": in_time.InTime.moments(self) if self.recipe["on"] is not None else ([], []),
            "time": self.time.facts | {"by_day": self.time.by_day, "dates": self.time.dates}
            if self.time
            else None,
            "fills": list(self.fills),
            "suggested": self.suggested,
            "before": self.before,
            "picked": self.told_by_rows(),
            "maybe": self.maybe_told(),
            "whenever": self.told_whenever(),
            "linked": bool(self.facts),
            "repeated": self.repeated,
            "each": self.each() if self.facts else None,
        }
        if self.facts and self.recipe["repeats"] == "summary":
            what = {c: self.what(c) for c in self.right}
            out |= {
                "what": what,
                "doubts": {c: found for c, w in what.items() if (found := summaries.doubts(w, c))},
                "orders": self.orders(),
                "written": {
                    o["name"]: {"kind": kind, "reads": [*own.columns]} for o, own, kind, _ in self.own
                },
                "from": self.recipe.get("order") or self.recipe["dated"],
            }
        return out | self.facts | ({"sentence": self.sentence()} if self.facts else {})

    def _facts(self) -> dict:
        """Rows with and without a match on both sides, counted per key, so nothing large is built."""
        width = len(self.pairs)
        ks = ", ".join(f"k{i}" for i in range(width))
        other = self.other.source if self.other.steady else self.from_other()
        for name, side, source in (("l", 0, self.table.source), ("r", 1, other)):
            keys = self.keys(side)
            chosen = ", ".join(f"{k} AS k{i}" for i, k in enumerate(keys))
            shown = ", ".join(
                f"any_value({quoted(p[side]) if p else 1}) AS s{i}" for i, p in enumerate(self.pairs)
            )
            self.db.execute(
                f"CREATE OR REPLACE TEMP TABLE __{name} AS SELECT {chosen}, {shown}, count(*) AS n "
                f"FROM {source} GROUP BY {', '.join(str(i + 1) for i in range(width))}"
            )
        known = " AND ".join(f"k{i} IS NOT NULL" for i in range(width))
        out: dict = {}
        for name, other in (("l", "r"), ("r", "l")):
            rows, blank, distinct, most, median = self.db.execute(
                f"SELECT coalesce(sum(n), 0)::BIGINT, coalesce(sum(n) FILTER (NOT ({known})), 0)::BIGINT, "
                f"count(*) FILTER ({known}), coalesce(max(n) FILTER ({known}), 0), "
                f"median(n) FILTER ({known}) FROM __{name}"
            ).fetchall()[0]
            matched, keys = self.db.execute(
                f"SELECT coalesce(sum(n), 0)::BIGINT, count(*) FROM __{name} SEMI JOIN __{other} USING ({ks})"
            ).fetchall()[0]
            shown = ", ".join(f"CAST(s{i} AS VARCHAR)" for i in range(width))
            examples = self.db.execute(
                f"SELECT {shown} FROM (SELECT * FROM __{name} WHERE {known}) ANTI JOIN __{other} USING ({ks}) "
                f"ORDER BY n DESC, {ks} LIMIT {EXAMPLES}"
            ).fetchall()
            out["left" if name == "l" else "right"] = {
                "table": self.base if name == "l" else self.other.label,
                "rows": rows,
                "blank": blank,
                "matched": matched,
                "alone": rows - blank - matched,
                "keys": distinct,
                "matched_keys": keys,
                "most": most,
                "usual": median,
                "examples": [" / ".join(e) for e in examples],
            }
        out["most_per_key"] = out["right"]["most"]
        out["most_matched"], out["times"] = self.db.execute(
            f"SELECT coalesce(max(__r.n), 0), coalesce(sum(__l.n * __r.n) / sum(__l.n), 1)::DOUBLE "
            f"FROM __r JOIN __l USING ({ks})"
        ).fetchall()[0]
        self.db.execute(f"CREATE TEMP TABLE {self.counts()} AS SELECT {ks}, n FROM __r WHERE {known}")
        out["would_match"] = self._would_match()
        return out

    def counts(self) -> str:
        """The table that holds the number of rows per key."""
        return f"__n{id(self)}"

    def _leave_out_copies(self) -> None:
        """Do not add a second display_name when it says the same in every row that matches. When it only has more
        values, fill the blanks of the first one."""
        recipe = self.recipe
        used = {b for _, b in recipe["on"]}
        if self.time:
            used |= self.time.not_added()
        mine = {c.lower(): c for c in self.left}
        twice = [c for c in self.right if c not in used and c.lower() in mine]
        if not twice:
            return
        if self.time:
            before = {k: recipe[k] for k in ("columns", "fill")}
            recipe |= {"columns": twice, "fill": None}
            found = '"__a"'
            rows = (
                f"WITH {', '.join(self.time.parts('__a'))} SELECT %s FROM {self.table.source} l "
                f"{self.time.join('l', found)} WHERE {self.time.reached('l', found)}"
            )
            values = {c: self.time.value(c, "l", found) for c in twice}
            recipe |= before
        else:
            same = " AND ".join(
                f"{a} = {b}" for a, b in zip(self.keys(0, "l."), self.keys(1, "r."), strict=True)
            )
            rows = f"SELECT %s FROM {self.table.source} l JOIN {self.from_other()} r ON {same}"
            values = {c: f"r.{quoted(c)}" for c in twice}
        # As text, because the two columns may be of different kinds. The worst case is a second column.
        ask = []
        for c in twice:
            own, new = f"CAST(l.{quoted(mine[c.lower()])} AS VARCHAR)", f"CAST({values[c]} AS VARCHAR)"
            ask += [
                f"count(*) FILTER ({own} IS NULL AND {new} IS NOT NULL)",
                f"count(*) FILTER ({own} <> {new})",
            ]
            ask.append(f"count(*) FILTER ({own} IS NOT NULL AND {new} IS NULL)")
        found = self.db.execute(rows % ", ".join(ask)).fetchall()[0]
        facts = {mine[c.lower()]: found[3 * i : 3 * i + 3] for i, c in enumerate(twice)}
        self.compared = {c: (more, other) for c, (more, other, _) in facts.items()}
        if recipe["fill"] is None:
            asked = {c.lower() for c in recipe["columns"] or []}
            recipe["fill"] = [
                c for c, (more, other) in self.compared.items()
                if more and not other and c in self.fills and c.lower() not in asked
            ]  # fmt: skip
        if recipe["columns"] is None:
            self.copies = [c for c in twice if facts[mine[c.lower()]] == (0, 0, 0)]
            used |= {*self.copies, *(self.fills[c] for c in recipe["fill"] if c in self.fills)}
            recipe["columns"] = [c for c in self.right if c not in used]

    def _would_match(self) -> int:
        """Values left alone that differ from one on the other side only in capitals or spaces."""
        texts = [i for i, (a, b) in enumerate(self.recipe["on"]) if self.left[a] == self.right[b] == "text"]
        if not texts or self.recipe["loose"]:
            return 0
        width = range(len(self.recipe["on"]))
        ks = ", ".join(f"k{i}" for i in width)
        eased = ", ".join(f"lower(trim(k{i})) AS k{i}" if i in texts else f"k{i}" for i in width)
        return self.db.execute(
            f"SELECT coalesce(sum(n), 0)::BIGINT FROM (SELECT {eased}, n FROM __l ANTI JOIN __r USING ({ks})) "
            f"SEMI JOIN (SELECT {eased} FROM __r) USING ({ks})"
        ).fetchall()[0][0]

    def warnings(self) -> list[str]:
        recipe, facts, other = self.recipe, self.facts, self.other.label
        left, right = facts["left"], facts["right"]
        key = _and([a for a, _ in recipe["on"]] or ["time"])
        out = []
        if self.repeated:
            text = (
                f"Rows of {self.base} are repeated: one {key} has up to {right['most']:,} rows in {other}. "
                f"Totals and averages of {self.base} columns would count the same row more than once."
            )
            then = f"One {self.each()[0]} has up to {right['most']:,} rows here, so totals of {self.base} are too high."
            out.append(Note(text, f"Rows of {self.base} are repeated", then, WRONG, "rows"))
        for a, b in recipe["on"]:
            if self.left[a] != self.right[b]:
                compared = {
                    frozenset(("number", "text")): "They are compared as numbers, so 7 and 007 are the same.",
                    frozenset(("date", "text")): "They are compared as dates.",
                }.get(frozenset((self.left[a], self.right[b])), "They are compared as text.")
                text = (
                    f"{a} is {self.left[a]} in {self.base}, and {b} is {self.right[b]} in {other}. {compared}"
                )
                out.append(Note(text, weight=KNOW))
        out += self._not_ended()
        out += self._names_nowhere()
        if facts["would_match"]:
            more = _count(facts["would_match"], "more row")
            text = f"{more} would match if capitals and spaces were ignored."
            out.append(
                Note(text, f"{more} would match", "If capitals and spaces were ignored.", LOOK, "loose")
            )
        if codes := [c for c in self.codes if (recipe["measures"] or {}).get(c) in (["most_common"], [LAST])]:
            usual = "last" if self.time else "most common"
            text = (
                f"{_and(codes)} may hold codes, such as 1 = left and 2 = right. So the {usual} value is suggested, "
                "not the average. If they are amounts, choose the average under the summaries."
            )
            short = f"{in_time.few(codes)} may hold codes"
            out.append(Note(text, short, f"So the {usual} value is suggested.", LOOK, "summaries"))
        if self.copies:
            text = (
                f"{_and(self.copies)} {'says' if len(self.copies) == 1 else 'say'} the same in both tables, so "
                f"{'it is' if len(self.copies) == 1 else 'they are'} not added a second time."
            )
            out.append(Note(text, weight=KNOW))
        if recipe["fill"]:
            out += [Note(text, weight=KNOW) for text in self._fill_words()]
        out += self._unfit()
        if self.time:
            out += self.idle
            return out + [w if isinstance(w, Note) else Note(w, weight=KNOW) for w in self.time.notes()]
        if left["blank"]:
            out.append(f"{_count(left['blank'])} of {self.base} have no {key}, so they cannot match.")
        return out + self.disagree + self.unclear + self.unused + self.idle

    def _not_ended(self) -> list[str]:
        """The hour of a row matched to the average of that hour, which nobody knew before it was over."""
        for a, b in self.recipe["on"]:
            if self.other.steps.get(b) and self.table.steps.get(a) != self.other.steps[b]:
                text = (
                    f"{b} of {self.other.label} names the start of a step of time, and the values were known at its end. So rows "
                    f"of {self.base} get values from after their own time. For a model, match them by time instead, with "
                    '"The last one known by then".'
                )
                short = "Its values were known at the end of their step"
                return [Note(text, short, 'Choose "The last one known by then".', WRONG, "rows")]
        return []

    def _names_nowhere(self) -> list[str]:
        """Names that `same` points to and that the other table does not have. An assistant is not told, because that
        would say who is in the table."""
        out: list[str] = []
        for a, b in [] if ACTOR.get() else self.recipe["on"]:
            if not (names := self.recipe.get("same", {}).get(a)):
                continue
            kinds, there = ("text", "text"), list(dict.fromkeys(names.values()))
            given = ", ".join(f"({n}, {_words(name)})" for n, name in enumerate(there))
            lost = self.db.execute(
                f"SELECT n FROM (VALUES {given}) AS g(n, name) WHERE {self._comparable('name', kinds)} NOT IN (SELECT "
                f"{self._comparable(quoted(b), kinds)} FROM {self.from_other()} WHERE {quoted(b)} IS NOT NULL) ORDER BY n"
            ).fetchall()
            lost = [there[n] for (n,) in lost]
            if lost:
                more = f" and {len(lost) - 3} more" if len(lost) > 3 else ""
                shown = ", ".join(f"'{n}'" for n in lost[:3])
                out.append(
                    f"{b} of {self.other.label} has no {shown}{more}. Names that should count as "
                    f"{'this one' if len(lost) == 1 else 'these'} find no match."
                )
        return out

    def _fill_words(self) -> list[str]:
        out, other = [], self.other.label
        for column in self.recipe["fill"]:
            if column not in self.compared:
                out.append(
                    f"Blanks of {column} are filled from {other}. Values that are there stay as they are."
                )
                continue
            more, differ = self.compared[column]
            text = f"{_count(more, 'blank')} of {column} {'is' if more == 1 else 'are'} filled from {other}."
            if differ:
                text += f" {_count(differ, 'value')} that {other} has otherwise {'stays' if differ == 1 else 'stay'} as it is."
            out.append(text)
        return out

    # -- the new columns

    def _valid_measures(self, asked: dict[str, list[str]] | None) -> dict[str, list[str]]:
        if asked is None:
            if not self.recipe["rows_back"]:
                return self._suggest_measures()
            asked = {
                c: [ROWS_BACK]
                for c, kind in self.right.items()
                if ROWS_BACK in _FITS[kind]
                and not self._says_which(c)
                and not (self.other.again and c in self.answers)  # earlier answers have to be asked for
            }
        out = {}
        for column, wanted in asked.items():
            if column not in self.right:
                raise PipelineError(f"{self.other.label} has no column named '{column}'.", "column_missing")
            wrong = [m for m in wanted if past_rows.plain(m) not in _FITS[self.right[column]]]
            if wrong:
                raise PipelineError(
                    f"{column} holds {self.right[column]}, so it has no {wrong[0].replace('_', ' ')}. "
                    f"Use: {', '.join(_FITS[self.right[column]])}.",
                    "summary",
                    [{"column": column, "measure": wrong[0]}],
                )
            past_rows.check_measures(self, column, wanted)
            if wanted:
                out[column] = list(dict.fromkeys(wanted))
        self._settle_order(out)
        past_rows.settle(self, out)
        several = [c for c, wanted in out.items() if ROWS_BACK in wanted]
        if several and not self.time:
            raise PipelineError(
                "The last rows side by side need to know what came last. Say known_by and dated, the two columns with "
                "the moments."
            )
        if self.time:
            self.recipe["rows_back"] = (self.recipe["rows_back"] or in_time.USUAL_BACK) if several else None
        if several and (wide := (len(several) + 1) * self.recipe["rows_back"]) > MOST_SIDE_BY_SIDE:
            raise PipelineError(
                f"This would add {wide:,} columns. Choose fewer rows side by side, or fewer columns.",
                "too_large",
            )
        return out

    # -- summaries that need an order, and those that somebody wrote

    def by_dates(self) -> bool:
        """Whether the order of the rows of the other table is one of dates."""
        return self.time.dates if self.time else self.right[self.recipe["order"]] == "date"

    def orders(self) -> list[str]:
        """The columns that can say which row came first, the likeliest first."""
        used = {b for _, b in self.recipe["on"] or []}
        dates = [c for c in in_time.InTime.moments(self)[1] if c not in used]
        dates += [c for c, k in self.right.items() if k == "date" and c not in {*dates, *used}]
        return dates + [
            c for c, k in self.right.items() if k == "number" and c not in used and _ORDER_NAME.search(c)
        ]

    def _settle_order(self, measures: dict[str, list[str]]) -> None:
        """Which column says what came last, for the summaries that ask it."""
        asked = [
            (c, m) for c, wanted in measures.items() for m in wanted if m == LAST or m in past_rows.DATED
        ]
        order = self.recipe.get("order")
        if self.time or not asked:
            self.recipe.pop("order", None)
            return
        column, measure = asked[0]
        if order is None:
            found = self.orders()
            if len(found) != 1:
                which = f" It can be {_or(found[:4])}." if found else ""
                raise PipelineError(
                    f"The {measure.replace('_', ' ')} {column} needs to know which row came last. Choose the column that "
                    f"says so with order, or the dates with known_by and dated.{which}",
                    "order",
                )
            order = found[0]
        if order not in self.right:
            raise PipelineError(f"{self.other.label} has no column named '{order}'.", "column_missing")
        if self.right[order] not in ("date", "number"):
            raise PipelineError(
                f"{order} holds {self.right[order]}. Only a date or a number can give the order."
            )
        self.recipe["order"] = order

    def _ordered_by(self, how: str) -> str:
        dated = how == LAST or how in past_rows.DATED
        return f", in the order of {self.recipe['order']}" if dated and not self.time else ""

    def _in_order(self, source: str) -> str:
        """The rows with their place, if a summary asks for it."""
        if self.time or not self.recipe.get("order"):
            return source
        return f"(SELECT row_number() OVER () AS {_NR}, {quoted(self.recipe['order'])} AS {in_time.THEN}, * FROM {source})"

    def _read_own(self) -> None:
        self.own = []
        if self.recipe["repeats"] != "summary":
            if own := self.recipe.pop("own", None):
                self.unused = [
                    f"{_and([o['name'] for o in own])} {'is' if len(own) == 1 else 'are'} left out, because the rows of "
                    f"{self.other.label} are not summarized here. Set repeats to summary to have {'it' if len(own) == 1 else 'them'}."
                ]
            return
        for given, own in own_summary.each(self.recipe.get("own"), [*self.right]):
            try:
                self.own.append((given, own, *own_summary.gives(self.db.sql, own, self.from_other())))
            except (duckdb.Error, PipelineError) as error:
                raise self._blamed(given, error) from error

    def _blamed(self, given: dict, error: Exception) -> PipelineError:
        """An own summary that does not work, by its name."""
        if isinstance(error, duckdb.Error):
            error = sql.explained(error, careful=bool(ACTOR.get()))
        said = str(error).removeprefix("SQL: ").rstrip(".")
        return PipelineError(
            f"Your summary {given['name']} of {self.other.label} cannot be worked out: {said}. Change it, or leave it out.",
            "own_summary",
            [{"own": given["name"]}],
        )

    def reads(self, column: str | None, how: str | None) -> list[str]:
        """The columns of the other table behind a new one."""
        if (i := own_summary.number(how)) is not None:
            return [*self.own[i][1].columns]
        return [] if column is None else [column]

    def own_name(self, how: str | None) -> str | None:
        """What the origin of a column says about an own summary."""
        i = own_summary.number(how)
        return None if i is None else f"own summary {self.own[i][0]['name']}"

    def _try_out(self) -> list[str]:
        """What the summaries leave blank, and whether two rows could both be the last one. An own summary that fails is
        found here, before anything is saved."""
        lone = ("spread", "slope", "change", "first_to_last")
        figures = [
            (self._called(c, m), self.calculated(c, m), False)
            for c, wanted in self.recipe["measures"].items()
            for m in wanted
            if m in lone and not self.time
        ]
        own = [
            (given["name"], self.calculated(o.columns[0], f"own {i}"), True)
            for i, (given, o, *_) in enumerate(self.own)
        ]
        out = self._ties() if self.recipe.get("order") else []
        if not figures and not own:
            return out
        keys, source = self.keys(1), self._in_order(self.from_other())
        there = self.there(keys)

        # What a person wrote may work with one row, such as max - min. Then a missing value is the reason, not the one row.
        holes = {
            given["name"]: " OR ".join(f"{quoted(c)} IS NULL" for c in o.columns) for given, o, *_ in self.own
        }

        def counted(some: list[tuple]) -> tuple:
            asked = ", ".join(
                f"{text} AS v{i}, count(*) FILTER ({holes[name] if written else False}) AS h{i}"
                for i, (name, text, written) in enumerate(some)
            )
            blank = ", ".join(
                f"count(*) FILTER (v{i} IS NULL), count(*) FILTER (v{i} IS NULL AND n = 1 AND h{i} = 0)"
                for i in range(len(some))
            )
            return self.db.execute(
                f"SELECT count(*), {blank} FROM (SELECT count(*) AS n, {asked} FROM {source} WHERE {there} "
                f"GROUP BY {', '.join(keys)})"
            ).fetchall()[0]

        try:
            groups, *found = counted(figures + own)
        except duckdb.Error:
            for (given, *_), one in zip(self.own, own, strict=True):
                try:
                    counted([one])
                except duckdb.Error as error:
                    raise self._blamed(given, error) from error
            raise
        if self.time:
            return out
        one, several = self.each()
        for (name, _, written), blank, alone in zip(figures + own, found[::2], found[1::2], strict=True):
            if not blank:
                continue
            if ACTOR.get():  # a small number can be that of one person
                text = f"Some {several} in {self.other.label} get a blank in {name}, because they have one row or no value."
                out.append(Note(text, weight=LOOK if written else KNOW, do="summaries"))
                continue
            said = summaries.blank_words(blank, alone, name, written)
            text = f"{blank:,} of {groups:,} {several} in {self.other.label} {said}."
            short = f"{blank:,} {several if blank > 1 else one} {said.partition(',')[0]}"
            then = f"{'They have' if blank > 1 else 'It has'} one row." if alone == blank else ""
            out.append(Note(text, short, then, LOOK if written else KNOW, "summaries"))
        return out

    def stepped(self) -> str | None:
        """The time whose steps are the matches. Only a table that is summarized alone has one."""
        return None

    def there(self, keys: list[str]) -> str:
        """Which rows can find a match at all."""
        return " AND ".join(f"{k} IS NOT NULL" for k in keys)

    def who(self) -> list[str]:
        """What one match is called, as SQL for the rows of the other table."""
        return [quoted(b) for _, b in self.recipe["on"]]

    def _ties(self) -> list[str]:
        """Matches in which two rows have the same place in the order, at the end that a summary looks at."""
        used = {m for wanted in self.recipe["measures"].values() for m in wanted}
        ends = [
            (word, f)
            for word, f, some in (
                ("last", "max", {LAST, "change", "first_to_last", "average_of"}),
                ("first", "min", {"first", "first_to_last"}),
            )
            if used & some
        ]
        order, keys, out = quoted(self.recipe["order"]), self.keys(1), []
        for word, f in ends:
            shown = ", ".join(f"CAST({v} AS VARCHAR)" for v in self.who())
            rows = self.db.execute(
                f"SELECT any_value(concat_ws(' / ', {shown})) AS s, {f}({order}, 2) AS e FROM {self.from_other()} "
                f"WHERE {self.there(keys)} GROUP BY {', '.join(keys)} "
                f"HAVING e[1] = e[2] ORDER BY s"
            ).fetchall()
            if not rows:
                continue
            names = [str(r[0]) for r in rows]
            names = [*names[:3], f"{len(names) - 3:,} more"] if len(names) > 4 else names
            has, who = "has" if len(rows) == 1 else "have", self.each()[len(rows) > 1]
            low = "lower" if word == "last" else "upper"
            if ACTOR.get():
                text = f"Some {self.each()[1]} have two rows with the same {self.recipe['order']} at the {'end' if word == 'last' else 'start'}."
                then = f"The {low} one in {self.other.label} counts as the {word}."
                out.append(
                    Note(
                        f"{text} {then}",
                        f"Some {self.each()[1]} have two {word} rows",
                        then,
                        LOOK,
                        "summaries",
                    )
                )
                continue
            text = (
                f"{len(rows):,} {who} {has} two rows with the same {self.recipe['order']} at the {'end' if word == 'last' else 'start'}: "
                f"{_and(names)}. The {low} one in {self.other.label} counts as the {word}."
            )
            short = f"{len(rows):,} {who} {has} two {word} rows"
            out.append(Note(text, short, f"The {low} one in the table counts.", LOOK, "summaries"))
        return out

    def what(self, column: str) -> str:
        """What a column is, as far as its type, its name and its values say so."""
        if not self._whats:
            used = {b for _, b in self.recipe["on"] or []}
            order = self.recipe.get("order") or self.recipe["dated"]
            codes = {
                *self._maybe_codes([c for c, k in self.right.items() if k == "number" and c not in used])
            }
            for c, kind in self.right.items():
                what = {"text": "label", "number": summaries.by_name(c)}.get(kind, kind)
                what = "code" if c in codes else what
                self._whats[c] = "id" if _is_id(c) else "order" if c == order and kind == "number" else what
        return self._whats[column]

    def _unfit(self) -> list[str]:
        """Summaries that were chosen although they say little for such a column."""
        out = []
        if self.recipe["repeats"] != "summary":
            return out

        def say(names: str, column: str, why: str, whose: str = "You chose") -> None:
            text = f"{whose} {names} of {column}. {why}"
            out.append(Note(text, f"{names} of {column} may mean little", why, LOOK, "summaries"))

        for given, own, *_ in self.own:
            for function, column in own.uses:
                if why := self._doubt(column, summaries.AS_CHOSEN.get(function, "")):
                    say(function, column, why, f"Your summary {given['name']} has")
        for column, wanted in self.recipe["measures"].items():
            passed = self.other.passed().get(column)
            if chosen := [m for m in wanted if m != passed and self._doubt(column, m)]:
                say(_and([m.replace("_", " ") for m in chosen]), column, self._doubt(column, chosen[0]))
        return out

    def _doubt(self, column: str, measure: str) -> str | None:
        """Why a figure may mean little: what the column is, or that it is an average already."""
        made = self.other.made.get(column, {}).get("how") or [""]
        if measure == "average" and made[0] == "average":
            return (
                f"{column} is an average already. An average of averages counts each of them the same, however many rows "
                "are behind it."
            )
        return summaries.doubt(self.what(column), column, measure)

    def _says_which(self, column: str) -> bool:
        """Whether a column only names things or says what belongs together, so that it is nothing to measure."""
        return _is_id(column) or column in ({b for _, b in self.recipe["on"]} | {self.recipe["dated"]})

    def wanted(self) -> list[tuple[str, str | None, str | None]]:
        """New columns: their name, the column they come from and the summary. No column means the row count."""
        age = self.recipe["age"] and not self.picked
        if self.recipe["repeats"] == "summary":
            out = [] if self.picked else [(f"number_of_{self.other.ending}", None, None)]
            places = range(1, (self.recipe["rows_back"] or 0) + 1)
            for column, measures in self.recipe["measures"].items():
                for measure in measures:
                    if (
                        measure == ROWS_BACK
                    ):  # 1 is the last one, so the names stay true however many there are
                        out += [(f"{column}_back_{i}", column, f"{ROWS_BACK} {i}") for i in places]
                    elif not (measure == "days_since" and self.picked):
                        out.append((self._called(column, measure), column, measure))
            for i, (given, own, *_) in enumerate(self.own):
                out.append((given["name"], own.columns[0], f"own {i}"))
            if age:
                out += [
                    (f"{self.time.age_name()}_back_{i}", self.recipe["dated"], f"age {i}") for i in places
                ]
            return out
        keys, chosen = {b for _, b in self.recipe["on"]}, self.recipe["columns"]
        keys |= self.time.not_added() if self.time else set()
        chosen = chosen if chosen is not None else [c for c in self.right if c not in keys]
        for column in chosen:
            if column not in self.right:
                raise PipelineError(f"{self.other.label} has no column named '{column}'.", "column_missing")
        filled = {self.fills[c] for c in self.recipe["fill"] or [] if c in self.fills}
        out: list = [(column, column, None) for column in chosen if column not in filled]
        return [*out, (self.time.age_name(), None, "age")] if self.time and age else out

    def _called(self, column: str, measure: str) -> str:
        """total_price, also for the total of the column total_price that another link made."""
        same = measure in ("total", "lowest", "highest") and self.other.passed().get(column) == measure
        return column if same else past_rows.name_of(column, measure, self.recipe)

    def lost(self) -> str | None:
        """Columns that were chosen in a table behind this one and end here, because no summary uses them."""
        if self.recipe["repeats"] != "summary":
            return None
        gone = [
            (name, link.other.label)
            for link in self.other.links
            for name, *_ in link.added
            if name not in self.recipe["measures"] and name in self.right
        ]
        if not gone:
            return None
        other, passed, out = self.other.label, self.other.passed(), []
        for again in (True, False):  # those that are summaries already, and plain values
            some = [(n, t) for n, t in gone if bool(passed.get(n)) == again]
            if not some:
                continue
            names, tables = [n for n, _ in some], _and(list(dict.fromkeys(t for _, t in some)))
            few = names if len(names) < 6 else [*names[:4], f"{len(names) - 4} more"]
            out.append(
                f"{_and(few)} of {tables} {'is' if len(names) == 1 else 'are'} not in the result, because "
            )
            out[-1] += (
                f"a summary of summaries would not be the figure for all rows of {tables}. To get that, combine {tables} "
                f"with {other} first, starting from {tables}, and add the new table to {self.base}."
                if again
                else f"one row of {self.base} can have many. Choose a summary under {other}, or start from {other}."
            )
        return " ".join(out)

    def twice_summed(self) -> str | None:
        """Summaries of summaries that somebody chose. They are right only as figures per row of the other table."""
        passed, other = self.other.passed(), self.other.label
        names = [n for n, c, m in self.added if m and passed.get(c) and passed[c] not in _GOES_ON]
        if not names:
            return None
        return (
            f"{_and(names)} {'counts' if len(names) == 1 else 'count'} every row of {other} once, however many rows are "
            "behind it. That is not the figure for all rows behind them."
        )

    def calculated(self, column: str, measure: str, alias: str = "", over: str = "") -> str:
        """`over` is the window that the figure is taken over, if it is not the group."""
        value = f"{alias}{quoted(column)}"
        if (i := own_summary.number(measure)) is not None:
            given, _, _, endless = self.own[i]
            text = own_summary.read(given["sql"], [*self.right], alias.rstrip(".")).sql
            return f"CASE WHEN isfinite({text}) THEN {text} END" if endless else text
        if past_rows.plain(measure) in past_rows.MEASURES:
            return past_rows.figure(self, column, measure, alias, over)
        if summaries.plain(measure) in summaries.MEASURES:
            return summaries.figure(self, column, measure, alias, over)
        if self.right[column] == "yes/no" and measure == "average":
            value = f"CAST({value} AS INTEGER)"
        if measure == LAST:  # a blank is no value. Of equal moments, the lower row of the table
            there = "" if self.time else f" FILTER ({alias}{in_time.THEN} IS NOT NULL)"
            return f"arg_max({value}, ({alias}{in_time.THEN}, {alias}{_NR})){there}{over}"
        return MEASURES[measure].format(value) + over

    def summary(self, source: str) -> str:
        lines = [f"{k} AS key{i}" for i, k in enumerate(self.keys(1), 1)]
        for i, (_, column, measure) in enumerate(self.added):
            if column is None:
                lines.append("count(*) AS v0")
                continue
            lines.append(f"{self.calculated(column, measure)} AS v{i}")
        grouped = ", ".join(str(i + 1) for i in range(len(self.pairs)))
        source = self._in_order(source)
        return "SELECT\n    " + ",\n    ".join(lines) + f"\n  FROM {source}\n  GROUP BY {grouped}"


# What a link says besides its warnings, and how serious that is.
_FURTHER = {
    "told_by_rows": WRONG,
    "maybe_told": LOOK,
    "told_whenever": WRONG,
    "later": WRONG,
    "lost": LOOK,
    "twice_summed": LOOK,
}
_SHORT = {
    "told_by_rows": "Its rows depend on what you want to find out",
    "maybe_told": "It may tell a model the answer",
    "told_whenever": "It can tell a model the answer",
}


class _Columns:
    """One table, and others that are linked to it or to each other."""

    def __init__(
        self,
        connection: duckdb.DuckDBPyConnection,
        recipe: dict,
        known: set[str],
        before: list[dict] | None = None,
        answers: dict[str, set[str]] | None = None,
        targets: dict[str, set[str]] | None = None,
        maybe: dict[str, dict[str, str]] | None = None,
        own: dict[str, dict[str, set[str]]] | None = None,
        *,
        steps: dict[str, dict[str, dict | None]],
    ):
        self.db, self.asked, self.known, self.before = connection, recipe, known, before or []
        self.root = _Table(connection, [recipe["base"]])
        self.root.targets = (targets or {}).get(recipe["base"], set())
        # A short recipe describes its only link itself.
        self.specs = recipe["links"] if "links" in recipe else [{"to": None} | _settings(recipe)]
        self.others = [_Table(connection, spec["tables"]) for spec in self.specs]
        for spec, other in zip(self.specs, self.others, strict=True):
            other.ending = _ending(spec)
            other.answers = {c for name in other.names for c in (answers or {}).get(name, ())}
            other.targets = {c for name in other.names for c in (targets or {}).get(name, ())}
            other.maybe = {c: said for name in other.names for c, said in (maybe or {}).get(name, {}).items()}
            for column, dates in (x for name in other.names for x in (own or {}).get(name, {}).items()):
                other.own[column] = other.own.get(column, dates) & dates
            other.asked = bool(self.root.targets)
            other.again = spec["tables"] == [recipe["base"]]
            if not other.again:  # its earlier steps have ended when the one of the row begins
                other.steps = in_time.longest_steps(steps, other.made)
        self.root.steps = in_time.longest_steps(steps, self.root.made)
        self.found: dict[int, _Link] = {}  # the links by their place in the recipe

    @property
    def recipe(self) -> dict:
        if "links" in self.asked:
            return self.asked
        spec = {k: v for k, v in self.specs[0].items() if k != "to"}
        return {**self.asked, **spec, "on": spec["on"] or []}

    def _target(self, name: str | None) -> _Table | None:
        """The table that a link starts from, if that one is linked itself."""
        reached = [self.root, *(self.others[i] for i in self.found)]
        return next((t for t in reached if (name or self.asked["base"]) in t.names), None)

    def attach(self, suggest: bool = True) -> None:
        """Hang every table on the one it is linked to, beginning with the first table."""
        tried: set[tuple[int, int]] = set()
        sizes: dict[int, int] = {}
        more, far = True, False
        while more:
            more = False
            for i, spec in enumerate(self.specs):
                alone = spec["on"] == [] and not in_time.used(spec)
                if i in self.found or alone or (spec["on"] is None and not suggest):
                    continue
                if spec["on"] is not None or spec["to"]:
                    targets = [self._target(spec["to"])]
                elif far:
                    for at in self.found:
                        sizes.setdefault(at, self.others[at].count())
                    targets = [self.root, *(self.others[at] for at in sorted(self.found, key=sizes.get))]
                elif nears := self._linked_before(self.others[i]):
                    targets = [self._target(name) for name in nears]
                else:
                    targets = [self.root]
                for table in targets:
                    if table is None or (i, id(table)) in tried:
                        continue
                    tried.add((i, id(table)))
                    link = _Link(spec, table, self.others[i])
                    if spec["on"] is None:
                        if not link.as_before(self.before):
                            if not (pairs := link.suggest()):
                                continue
                            spec["on"], link.suggested = pairs, True
                        self._renew_up_to(table)
                    spec["to"] = table.names[0]
                    table.links.append(link)
                    self.found[i] = link
                    more = True
                    break
            if not more and not far:  # what does not fit the first table may fit one of the others
                more = far = True

    def _linked_before(self, other: _Table) -> list[str]:
        """The tables here that this one was linked to in a combination that was kept, the first table first."""
        here = [t.names for t in (self.root, *self.others) if t is not other]
        return [a for names in here for a in names for b in other.names if matches.between(self.before, a, b)]

    def compared(self) -> list[tuple]:
        """The dates and the numbers that are compared or fill each other, each as (table, column)."""
        out = []
        for table in [self.root, *self.others]:
            if len(table.names) > 1:
                out += _under_each_other(
                    {
                        n: {c: _kind(t) for c, t in zip(r.columns, r.types, strict=True)}
                        for n in table.names
                        for r in [self.db.table(quoted(n))]
                    }
                )
        for link in self.found.values():
            spec = link.recipe
            both = [*(spec["on"] or []), *((c, link.fills[c]) for c in spec["fill"] or [] if c in link.fills)]
            if link.time:
                both += [(spec["known_by"], spec[k]) for k in ("dated", "until") if spec[k]]
            for a, b in both:
                here, there = link.table.origin.get(a), link.other.origin.get(b)
                kinds = (link.left.get(a), link.right.get(b) or link.other.kinds.get(b))
                if here and there and kinds in (("date", "date"), ("number", "number")):
                    out.append((here, there))
        return out

    def _renew_up_to(self, table: _Table) -> None:
        """A table got new columns to pass on. Those between it and the first table have to know."""
        while table is not self.root:
            link = next(link for link in self.found.values() if link.other is table)
            link.recipe["renew"], table = True, link.table

    def _settle(self, table: _Table, say: Progress | None) -> None:
        """Work out the far tables first, because the near ones pass their columns on."""
        table.links.sort(key=self._place)
        for link in table.links:
            self._settle(link.other, say)
            link.work(say) if say else link.settle()
        table.finish(self.known)

    def _place(self, link: _Link) -> int:
        return next(i for i, other in self.found.items() if other is link)

    def look(self, say: Progress) -> dict:
        say("Finding columns that match", None)
        self.attach()
        self._settle(self.root, say)
        links = [self._link_info(i) for i in range(len(self.specs))]
        base, alone = self.asked["base"], len(links) == 1
        found: dict = {"links": links, "columns": list(self.root.kinds)} | (links[0] if alone else {})
        found |= {"ready": False, "warnings": []}
        lost = [i for i in range(len(self.specs)) if i not in self.found]
        if not self.found:
            other = _and([self.others[i].label for i in lost])
            sentence = (
                f"No column with a similar name and the same values was found in {base} and {other}. "
                "Choose the columns that hold the same thing, such as a customer number."
            )
            then = "Draw a line to the column that holds the same."
            noted = [(i, Note(sentence, "Not linked yet", then, LOOK, "match")) for i in lost]
            return found | {"sentence": sentence, "noted": noted}
        rows, own = self._rows(), self.root.links[0].facts["left"]["rows"]
        size = f"{_count(rows)} and {_count(len(self.root.wide), 'column')}"
        if alone:
            sentence = links[0]["sentence"]
            if links[0]["left"]["matched"]:
                sentence += f" The result has {size}."
        elif rows == own and self.root.steady:
            sentence = f"The result has {size}: one row for each row of {base}."
        else:
            sentence = f"The result has {size}. {base} has {_count(own)}."
        noted: list[tuple[int | None, str]] = [
            (i, w) for i in sorted(self.found) for w in self.found[i].warnings()
        ]
        for ask, weight in _FURTHER.items():
            noted += [
                (
                    i,
                    Note(
                        w, self.found[i].in_short(ask), weight=weight, do="rows" if ask == "later" else None
                    ),
                )
                for i in sorted(self.found)
                if (w := getattr(self.found[i], ask)())
            ]
        warnings = [w for _, w in noted]
        if lost:
            names = _and([self.others[i].label for i in lost])
            one = len(lost) == 1
            text = (
                f"{names} {'is' if one else 'are'} not linked to the other tables, so {'it is' if one else 'they are'} "
                "left out."
            )
            warnings.insert(0, text)
            then = "So it is left out. Draw a line to the column that holds the same."
            noted += [(i, Note(text, "Not linked yet", then, LOOK, "match")) for i in lost]
        matched = [x["left"]["matched"] for x in links if x["linked"]]
        return found | {
            "ready": rows > 0 and any(matched),
            "sentence": sentence,
            "warnings": warnings,
            "noted": noted,
            "rows": rows,
            "largest": max(x[side]["rows"] for x in links if x["linked"] for side in ("left", "right")),
            "came_from": {c: self.root.origin[c] for c in self.root.wide if c in self.root.origin},
            "main": base,
            "multiplied": any(link.repeated for link in self.root.links),
            "rules": {name: text for link in self.root.links for name, text in link.rules().items()},
            "made": {c: self.root.made[c] for c in self.root.wide},
            "copied": [link.copied() for link in self.root.links if link.recipe["repeats"] != "summary"],
        }

    def later(self, moment: str | None) -> list[str]:
        """Summaries that count rows dated after the row they are added to. A model that has to answer on that day
        would learn from the future. `moment` is the date that counts, otherwise every date of the first table does.
        It compares what the clocks showed, so in the night when they go back the number can be a few rows off."""
        dates, out = [moment] if moment in self.root.dates else [*self.root.dates], []
        for link in self.root.links if dates else ():
            if link.time:  # its rows are matched by their moments, and `_Link.later` speaks for them
                continue
            query, found = _latest(link, False)
            known = [d for d in dates if d not in {a for a, _ in link.recipe["on"]}]
            for label in dict.fromkeys(label for label, *_ in found):
                asked = [
                    (mine, c, i, self.root.dates[mine] or day)
                    for mine in known
                    for i, (of, c, day) in enumerate(found)
                    if of == label
                ]
                if not asked:
                    continue
                counts = ", ".join(
                    "count(*) FILTER ({0} > {1}), count({0})".format(
                        *(
                            f"CAST({v} AS {'DATE' if day else 'TIMESTAMP'})"
                            for v in (f"o.d{i}", f"l.{quoted(m)}")
                        )
                    )
                    for m, _, i, day in asked
                )
                same = " AND ".join(f"{k} = o.k{j}" for j, k in enumerate(link.keys(0, "l."))) or "true"
                facts = self.db.execute(
                    f"SELECT {counts} FROM {self.root.source} l JOIN ({query}) o ON {same}"
                ).fetchall()[0]
                worst: dict[str, tuple[int, int, str]] = {}
                for (mine, column, *_), n, of in zip(asked, facts[::2], facts[1::2], strict=True):
                    if n > worst.get(mine, (0,))[0]:
                        worst[mine] = n, of, column
                if not worst:
                    continue
                parts = [
                    f"after {mine} for {n:,} of {_count(of)} (by {column})"
                    for mine, (n, of, column) in sorted(worst.items(), key=lambda w: w[1][0])[:3]
                ]
                text = (
                    f"The summary of {label} also counts rows dated {_and(parts)}. {data.NOT_KNOWN_YET}, and scores look "
                    'too good. Then choose "A summary of the time before" (known_by and dated).'
                )
                short = f"It also counts rows dated after {min(worst, key=lambda mine: worst[mine][0])}"
                then = "A model that answers on that day would learn from the future."
                out.append(Note(text, short, then, LOOK, "rows"))
        return out

    def _link_info(self, i: int) -> dict:
        link = self.found.get(i) or _Link({**self.specs[i], "on": None}, self.root, self.others[i])
        return link.about()

    def _rows(self) -> int:
        """The rows of the result, from the counts per key, so that a result that explodes is never built."""
        counted, joins, source = [], [], self.root.source
        for i, link in enumerate(self.root.links):
            if link.time:
                if link.recipe["keep"] == "matching":
                    source = f"(SELECT row_number() OVER () AS {_NR}, * FROM {self.root.source})"
                    joins.append(
                        f"SEMI JOIN ({link.time.rows_found(self.root.source)}) c{i} ON l.{_NR} = c{i}.nr"
                    )
            elif link.repeated or link.recipe["keep"] == "matching":
                same = " AND ".join(f"{k} = c{i}.k{j}" for j, k in enumerate(link.keys(0, "l.")))
                join = "JOIN" if link.recipe["keep"] == "matching" else "LEFT JOIN"
                joins.append(f"{join} {link.counts()} c{i} ON {same}")
                if link.repeated:
                    counted.append(f"coalesce(c{i}.n, 1)")
        total = " * ".join(["1::HUGEINT", *counted])
        return self.db.execute(
            f"SELECT coalesce(sum({total}), 0)::BIGINT FROM {source} l {' '.join(joins)}"
        ).fetchall()[0][0]

    def sql(self) -> str:
        """The rows stay in the order of the first table."""
        return self.root.query(ordered=True)

    def sample(self, sample: dict) -> tuple[str, str, list[str]]:
        """The result for a few rows of the first table. Summaries still use every row that belongs to them."""
        if not self.found:  # a finished recipe, tried on other rows
            self.attach(suggest=False)
            self._settle(self.root, None)
        root, links = self.root, self.root.links
        if not links:
            raise PipelineError("Link at least one table first.")
        column, wanted = sample["column"], sample["values"]
        if column and column not in root.kinds:
            raise PipelineError(f"{root.label} has no column named '{column}'.", "column_missing")
        names = [[f"k{j}_{i}" for i in range(len(x.pairs))] for j, x in enumerate(links)]
        mine, theirs = (
            [
                ", ".join(f"{k} AS {n}" for k, n in zip(link.keys(side), own, strict=True))
                for link, own in zip(links, names, strict=True)
            ]
            for side in (0, 1)
        )
        which = _which(quoted(column), root.kinds[column], wanted) if column else "0"
        rows = f"(SELECT row_number() OVER () AS nr, {', '.join(mine)}, {which} AS which FROM {root.source})"
        matching = [j for j, link in enumerate(links) if link.recipe["keep"] == "matching"]
        plain = [
            link.other.source if link.other.steady and link.facts else link.from_other() for link in links
        ]
        only = "".join(
            f" SEMI JOIN (SELECT {theirs[j]} FROM {plain[j]}) USING ({', '.join(names[j])})" for j in matching
        )
        if column:
            rows, limited = f"({_TURNS} FROM {rows}{only} WHERE which IS NOT NULL)", ""
        else:
            limited = only
        for j in matching:  # a row can have its match, but at another time
            if time := links[j].time:
                reach = f" SEMI JOIN ({time.rows_found(root.source)}) USING (nr)"
                rows, limited = (
                    (f"(SELECT * FROM {rows}{reach})", limited) if column else (rows, limited + reach)
                )
        self.db.execute(
            f"CREATE OR REPLACE TEMP TABLE __picked AS SELECT *, row_number() OVER (ORDER BY {_order(sample)}) AS place "
            f"FROM {rows}{limited} ORDER BY place LIMIT {sample['rows']}"
        )
        notes = self._not_found(sample, [links[j].other.label for j in matching]) if column else []
        shown = {w for (w,) in self.db.execute("SELECT DISTINCT which FROM __picked").fetchall()}
        wanted = [v for i, v in enumerate(wanted or []) if i in shown]
        each, repeated = self._thin_out(sample["rows"], names, theirs, plain)
        picks = self.db.execute("SELECT count(*) FROM __picked").fetchall()[0][0]
        first = (
            f"SELECT nr AS {_NR}, * EXCLUDE (nr) FROM (SELECT row_number() OVER () AS nr, * FROM {root.source}) "
            "SEMI JOIN __picked USING (nr)"
        )
        some = {}
        for j, link in enumerate(links):
            same = " AND ".join(f"{k} = p.{n}" for k, n in zip(link.keys(1, "o."), names[j], strict=True))
            some[link] = f"SELECT o.* FROM {link.from_other()} o SEMI JOIN __picked p ON {same}"
            if link.recipe["repeats"] in in_time.ONE:
                some[link] = f"SELECT o.* FROM ({link.other.numbered()}) o SEMI JOIN __picked p ON {same}"
            if j in repeated:  # the first few of each, in the order of the table
                by, most = ", ".join(link.keys(1, "o.")), math.ceil(each ** (1 / len(repeated)) - 1e-9)
                some[link] = (
                    f"SELECT o.* EXCLUDE ({_NR}) FROM ({link.other.numbered()}) o SEMI JOIN __picked p ON {same} "
                    f"QUALIFY row_number() OVER (PARTITION BY {by} ORDER BY o.{_NR}) <= {most} ORDER BY o.{_NR}"
                )
        about = {
            "first": f"The first {_count(picks)} of {root.label}",
            "random": f"{_count(picks, 'random row')} of {root.label}",
            "chosen": f"{_count(picks)} of {root.label}{_with(wanted, column)}",
        }[sample["how"]]
        if sample["how"] != "chosen" and picks < sample["rows"] and not each:
            about = f"All {_count(picks)} of {root.label}{' that find a match' if only else ''}"
        if each:
            about += f", each with up to {_count(each, 'matching row')}"
        about += "."
        if summed := [link.other.label for link in links if link.recipe["repeats"] == "summary"]:
            about += f" The summaries use every row of {_and(summed)} that belongs to them."
        if timed := [link.other.label for link in links if link.recipe["repeats"] in in_time.ONE]:
            about += f" Every row of {_and(timed)} was looked at to find the right one."
        return root.query(ordered=True, start=first, only=some), about, notes

    def _thin_out(self, most: int, names: list, theirs: list, plain: list) -> tuple[int | None, list[int]]:
        """With repeated rows, take fewer rows of the first table, so that several of each can be seen.

        Returns how many of each to show, and the links that repeat rows.
        """
        links = [j for j, link in enumerate(self.root.links) if link.recipe["repeats"] == "each"]
        if not links:
            return None, []
        joins = " ".join(
            f"LEFT JOIN (SELECT {', '.join(names[j])}, count(*) AS n{j} FROM (SELECT {theirs[j]} FROM {plain[j]}) "
            f"GROUP BY ALL) USING ({', '.join(names[j])})"
            for j in links
        )
        product = " * ".join(["1::DOUBLE", *(f"coalesce(n{j}, 1)" for j in links)])
        largest = ", ".join(f"coalesce(max(n{j}), 0)" for j in links)
        picked, results, *tops = self.db.execute(
            f"SELECT count(*), coalesce(sum({product}), 0), {largest} FROM __picked {joins}"
        ).fetchall()[0]
        if results <= most:
            return None, []
        fewer = min(picked, math.ceil(most / min(EACH, results / picked)))
        self.db.execute(f"DELETE FROM __picked WHERE place > {fewer}")
        return math.ceil(most / fewer), [j for j, top in zip(links, tops, strict=True) if top > 1]

    def _not_found(self, sample: dict, only: list[str]) -> list[str]:
        """Which of the wanted values are not there, and which only have no match."""
        seen = {w for (w,) in self.db.execute("SELECT DISTINCT which FROM __picked").fetchall()}
        gone = [v for i, v in enumerate(sample["values"]) if i not in seen]
        if not gone:
            return []
        column, table = sample["column"], self.root
        there = ", ".join(
            f"coalesce(bool_or({_equals(quoted(column), table.kinds[column], v)}), false)" for v in gone
        )
        found = self.db.execute(f"SELECT {there} FROM {table.source}").fetchall()[0]
        missing = [v for v, is_there in zip(gone, found, strict=True) if not is_there]
        alone = [v for v, is_there in zip(gone, found, strict=True) if is_there]
        out = [f"{table.label} has no {_or(missing)} in {column}."] if missing else []
        if alone and only:
            out.append(f"Left out, because there is no match in {_or(only)}: {_and(alone)}.")
        return out


def _latest(link: _Link, summed: bool) -> tuple[str, list[tuple[str, str, bool]]]:
    """The latest date per key in the rows that a link summarises, also of the tables behind it. With the query come
    its columns: the table, the name, and whether it is a day without a time."""
    summed = summed or link.recipe["repeats"] == "summary"
    other, keys = link.other, {b for _, b in link.recipe["on"]}
    found = [(other.label, c, day) for c, day in other.dates.items() if summed and c not in keys]
    values, joins = [f"max(r.{quoted(c)})" for _, c, _ in found], []
    for n, behind in enumerate(other.links):
        if behind.time:
            continue
        query, more = _latest(behind, summed)
        if more:
            same = " AND ".join(f"{k} = b{n}.k{j}" for j, k in enumerate(behind.keys(0, "r.")))
            joins.append(f"LEFT JOIN ({query}) b{n} ON {same}")
            values += [f"max(b{n}.d{i})" for i in range(len(more))]
            found += more
    columns = [f"{k} AS k{j}" for j, k in enumerate(link.keys(1, "r."))]
    columns += [f"{v} AS d{i}" for i, v in enumerate(values)]
    by = ", ".join(str(j + 1) for j in range(len(link.recipe["on"])))
    return (
        f"SELECT {', '.join(columns)} FROM {other.source} r {' '.join(joins)} GROUP BY {by or 'ALL'}",
        found,
    )


def _plain_id(pair: list[str] | tuple[str, str]) -> bool:
    return all(name.lower() == "id" for name in pair)


def _is_id(name: str) -> bool:
    return bool(
        re.search(r"(^|[^a-z])id$|[a-z](Id|ID)$", name) or re.search(r"(^|_)(ID|key|code|no|nr)$", name)
    )
