"""Combining tables without writing SQL: add columns from another table, or put tables under each other.

A combination is a small recipe. It is turned into one query, and `sql.py` runs and keeps that query like any
other. What this file adds is the part that people get wrong: finding the columns to match on, and counting
the rows that find no match or would be repeated before anything is saved. A sample shows the finished rows
for a few rows that the user chooses, without working out the rest.
"""

from __future__ import annotations

import itertools
import math
import re
from collections.abc import Callable
from pathlib import Path

import duckdb
import polars as pl

from . import data, sql
from .portable import PipelineError
from .project import Store
from .sql import quoted

HOW = ("columns", "rows")
KEEP = ("all", "matching")
REPEATS = ("summary", "each")
MEASURES = {
    "average": "avg({})",
    "total": "sum({})",
    "lowest": "min({})",
    "highest": "max({})",
    "median": "median({})",
    "spread": "stddev_samp({})",
    "different": "count(DISTINCT {})",
    "most_common": "mode({})",
}
_FITS = {
    "number": list(MEASURES),
    "yes/no": ["average", "different", "most_common"],
    "date": ["lowest", "highest", "different"],
    "text": ["most_common", "different"],
}
SHOWN = 20  # rows of the preview, if nobody asks for more
MOST_SHOWN = 10_000  # what a browser can still hold
SAMPLES = ("first", "random", "chosen")
EACH = 5  # with repeated rows, this many of each are shown, so that a sample has more than one of them
ALIKE = 0.7  # tables of one kind share at least this part of their columns
EXAMPLES = 5
TOO_MANY = 100_000_000
_NR = '"__nr"'  # no column of a table can start with two underscores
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
    sample: dict | None = None,
    progress: Progress | None = None,
) -> dict:
    """What a combination would give, before anything is stored. Settings left out are suggested.

    how="columns" adds columns of `tables` to the rows of `base`. how="rows" puts `tables` under each other.
    Tables of different kinds are not added at once, because their rows would be mixed up. `alike` says that
    they are of one kind after all. The answer holds the finished recipe, how many rows match, warnings, the
    SQL and a preview. `sample` chooses the rows of the preview, see `_sample`.
    """
    say = progress or (lambda *_: None)
    recipe = _recipe(store, tables, base, how, on, keep, repeats, measures, columns, loose, alike)
    sample = _sample(sample)
    say("Reading the tables", None)
    with sql.workspace(store) as folder:
        names = [n for n in (recipe["base"], *recipe["tables"]) if n]
        with sql.session(store, names, Path(folder)) as (connection, notes, scope):
            kinds = [] if how == "rows" or alike else _kinds(connection, recipe["tables"])
            if len(kinds) > 1:
                return {"recipe": recipe, "scope": {"note": scope}, **_one_at_a_time(recipe, kinds)}
            plan = (_Rows if how == "rows" else _Columns)(connection, recipe, set(store.manifest()["tables"]))
            found = plan.look(say)
            found["warnings"] += notes + _twice(store, recipe["tables"])
            if found["ready"]:
                say("Making a preview", None)
                found["sql"] = plan.sql()
                found["preview"] = _shown(connection, plan, sample, Path(folder))
    if how == "columns" and store.manifest()["task"] != "analysis":
        found["warnings"] += _split_notes(store, plan.recipe, found)
    return {"recipe": plan.recipe, "scope": {"note": scope}, **found}


def try_sample(store: Store, sample: dict, progress: Progress | None = None, **recipe) -> dict:
    """Only the preview of a finished recipe, for other rows. Nothing is counted again, so it is quick."""
    recipe = _recipe(store, **{**dict.fromkeys(_SETTINGS), "how": "columns", "keep": "all", **recipe})
    sample = _sample(sample)
    if recipe["how"] == "columns" and not (recipe["on"] and recipe["repeats"]):
        raise PipelineError("Work out the combination first, then try it on other rows.")
    if progress:
        progress("Working out the sample", None)
    with sql.workspace(store) as folder:
        names = [n for n in (recipe["base"], *recipe["tables"]) if n]
        with sql.session(store, names, Path(folder)) as (connection, _, _):
            plan = _Rows if recipe["how"] == "rows" else _Columns
            plan = plan(connection, recipe, set(store.manifest()["tables"]))
            return _shown(connection, plan, sample, Path(folder))


def _shown(connection: duckdb.DuckDBPyConnection, plan: _Rows | _Columns, sample: dict, folder: Path) -> dict:
    query, about, notes = plan.sample(sample)
    file = sql.write(connection, query, folder / "preview.parquet", sample["rows"], [])
    df = pl.read_parquet(file, glob=False, memory_map=False)
    return {
        "columns": df.columns,
        "rows": data.json_rows(df),
        "about": about,
        "notes": notes,
        "sample": sample,
    }


def save(store: Store, name: str, progress: Progress | None = None, **recipe) -> dict:
    """Keep a combination as a table. Saving again under the same name uses the tables as they are today."""
    if "sample" in recipe:
        raise PipelineError("A saved table always has all rows. Leave out the sample.")
    before = (
        data.table_meta(store, name)["options"].get("combine") if name in store.manifest()["tables"] else None
    )
    if before and "alike" not in before and before["tables"] == recipe.get("tables"):
        recipe["alike"] = True  # made when tables of different kinds could still be added at once
    found = check(store, **recipe, progress=progress)
    if not found["ready"]:
        raise PipelineError(found["sentence"], "no_match")
    if found["rows"] > TOO_MANY and found["rows"] > 2 * found["largest"]:
        raise PipelineError(
            f"The result would have {found['rows']:,} rows, because rows are repeated for every match. "
            "Summarize the other table first, or match on more columns.",
            "too_large",
        )
    if progress:
        progress("Saving the table", None)
    recipe = found["recipe"]
    parts = recipe["tables"]
    label = f"{recipe['base']} with {_and(parts)}" if recipe["base"] else f"{_and(parts)}, under each other"
    summary = recipe["repeats"] == "summary"
    return sql.keep_result(
        store,
        found["sql"],
        name,
        label=label,
        options={"combine": recipe},
        warnings=[sql.TOTALS] if summary else [],
        defaults=_defaults(store, found),
        came_from=found["came_from"],
    )


def pairs(on: str | list | dict | None) -> list[list[str]] | None:
    """The columns to match on, however they were written: one name, several, or pairs."""
    if on is None:
        return None
    if isinstance(on, dict):
        return [list(pair) for pair in on.items()]
    return [[c, c] if isinstance(c, str) else list(c) for c in ([on] if isinstance(on, str) else on)]


# ---- the recipe


_SETTINGS = ("tables", "base", "on", "repeats", "measures", "columns", "loose", "alike")


def _recipe(store: Store, tables, base, how, on, keep, repeats, measures, columns, loose, alike) -> dict:
    for value, allowed, what in ((how, HOW, "how"), (keep, KEEP, "keep")):
        if value not in allowed:
            raise PipelineError(f"{what} must be one of: {', '.join(allowed)}.")
    if repeats not in (None, *REPEATS):
        raise PipelineError(f"repeats must be one of: {', '.join(REPEATS)}.")
    others = list(dict.fromkeys(tables or []))
    for name in filter(None, [base, *others]):
        store.table_entry(name)
    if how == "rows":
        if base:
            raise PipelineError("Tables under each other have no first table. List all of them in tables.")
        if len(others) < 2:
            raise PipelineError("Choose at least two tables to put under each other.")
    elif not base or not others:
        raise PipelineError("Choose the table to start from and at least one table to add.")
    elif base in others:
        raise PipelineError(f"'{base}' cannot be added to itself. Choose another table.")
    for column, asked in (measures or {}).items():
        wrong = [m for m in asked if m not in MEASURES]
        if wrong:
            raise PipelineError(f"Unknown summary '{wrong[0]}' for {column}. Use: {', '.join(MEASURES)}.")
    if on is not None and any(len(pair) != 2 for pair in on):
        raise PipelineError("Each match needs two columns: one of the first table and one of the other.")
    return {
        "how": how,
        "base": base,
        "tables": others,
        "on": [list(pair) for pair in on] if on else None,
        "keep": keep,
        "repeats": repeats,
        "measures": measures,
        "columns": columns,
        "loose": bool(loose),
        "alike": alike,
    }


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


def _one_at_a_time(recipe: dict, kinds: list[list[str]]) -> dict:
    return {
        "ready": False,
        "sentence": f"{_and(recipe['tables'])} hold different things, so their rows cannot be added to "
        f"{recipe['base']} at once. Add them one after another.",
        "warnings": [],
        "kinds": kinds,
    }


def _defaults(store: Store, found: dict) -> dict:
    """Types and roles that the new table takes over from its sources.

    A column that was made a category stays one, even if its labels look like numbers. Roles come from the
    first table, except an identifier that is no longer different on every row.
    """
    types, roles = {}, {}
    for column, (table, source) in found["came_from"].items():
        kind = data.table_types(store, table).get(source)
        if kind in ("category", "text"):
            types[column] = kind
        role = store.table_entry(table)["roles"].get(source)
        if role and table == found["main"] and not (role == "id" and found["multiplied"]):
            roles[column] = role
    return {"types": types, "roles": roles}


def _twice(store: Store, names: list[str]) -> list[str]:
    """Rows that would be counted twice, because one of the tables already holds another."""
    notes = []
    for name in names:
        inside = [n for n in data.table_meta(store, name)["source"].get("inputs", {}) if n in names]
        if inside:
            notes.append(f"{name} was made from {_and(inside)}, so the same rows would be counted twice.")
    files: dict[str, list[str]] = {}
    for name in names:
        files.setdefault(data.table_meta(store, name)["source"]["sha256"], []).append(name)
    same = [
        f"{_and(n)} are the same data, so its rows would be counted twice." for n in files.values() if n[1:]
    ]
    return notes + same


def _split_notes(store: Store, recipe: dict, found: dict) -> list[str]:
    if not found["ready"] or not found["multiplied"]:
        return []
    key = recipe["on"][0][0]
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


def _and(names: list[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def _count(n: int, word: str = "row") -> str:
    return f"{n:,} {word}{'' if n == 1 else 's'}"


def _label(names: list[str]) -> str | None:
    """One name for tables such as sales_2023 and sales_2024: sales."""
    if len(names) == 1:
        return names[0]
    common = re.sub(r"[\W_\d]+$", "", _same_start(names))
    return common if len(common) > 2 else None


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
        self.kinds = {
            n: {c: _kind(t) for c, t in zip(r.columns, r.types, strict=True)}
            for n in self.names
            for r in [connection.table(quoted(n))]
        }
        self.columns: dict[str, list[str]] = {}  # lower case name: the tables that have it
        self.spelled: dict[str, str] = {}
        for name in self.names:
            for column in self.kinds[name]:
                self.columns.setdefault(column.lower(), []).append(name)
                self.spelled.setdefault(column.lower(), column)
        self.source = _free("from_table", set(self.columns))
        recipe |= dict.fromkeys(("on", "repeats", "measures", "columns"))

    def look(self, say: Progress) -> dict:
        say("Counting the rows", None)
        counts = {
            n: self.db.execute(f"SELECT count(*) FROM {quoted(n)}").fetchall()[0][0] for n in self.names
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
        warnings = []
        for c, having in self.columns.items():
            kinds = {n: next(k for x, k in self.kinds[n].items() if x.lower() == c) for n in having}
            if len(set(kinds.values())) > 1:
                words = ", ".join(f"{k} in {n}" for n, k in kinds.items())
                warnings.append(f"{self.spelled[c]} is not the same kind everywhere: {words}.")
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
            "columns": list(self.spelled.values()),
            "shared": len(shared),
            "label": _label(self.names),
            "came_from": {
                self.spelled[c]: (having[0], self.spelled[c]) for c, having in self.columns.items()
            },
            "main": self.names[0],
            "multiplied": True,  # an identifier of one table can come back in the next
        }

    def sample(self, sample: dict) -> tuple[str, str, list[str]]:
        """Rows of every table, because the first table alone would fill the preview."""
        column, wanted = sample["column"], sample["values"]
        inner, notes = {}, []
        for name in self.names:
            own = next((c for c in self.kinds[name] if column and c.lower() == column.lower()), None)
            which = _which(quoted(own), self.kinds[name][own], wanted) if own else "NULL"
            numbered = f"SELECT row_number() OVER () AS nr, {which} AS which FROM {quoted(name)}"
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
            f"FROM (SELECT row_number() OVER () AS {_NR}, * FROM {quoted(n)}) "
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
        return [f"SELECT *, {_words(n)} AS {quoted(self.source)}\nFROM {quoted(n)}" for n in self.names]


def _words(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


# ---- columns from another table


class _Columns:
    def __init__(self, connection: duckdb.DuckDBPyConnection, recipe: dict, known: set[str]):
        self.db, self.recipe = connection, recipe
        self.base, self.others = recipe["base"], recipe["tables"]
        self.other = _label(self.others) or _and(self.others)
        self.ending = _label(self.others) or "other"  # for the names of new columns
        self.from_other = _under(self.others)
        left, right = connection.table(quoted(self.base)), connection.sql(self.from_other)
        self.left = dict(zip(left.columns, map(_kind, left.types), strict=True))
        self.right = dict(zip(right.columns, map(_kind, right.types), strict=True))
        self.decimals = [
            {c for c, t in zip(side.columns, side.types, strict=True) if t.id in ("double", "float")}
            for side in (left, right)
        ]
        self.copies: list[str] = []
        # Names for parts of the query that no table has.
        self.parts = {p: _free(p, known) for p in ("first", "other", "summary")}
        for a, b in recipe["on"] or []:
            for column, kinds, where in ((a, self.left, self.base), (b, self.right, self.other)):
                if column not in kinds:
                    raise PipelineError(f"{where} has no column named '{column}'.", "column_missing")

    # -- how two columns are compared

    def _keys(self, side: int, alias: str = "") -> list[str]:
        """The columns to match on, in a form that is equal on both sides."""
        out = []
        for pair in self.recipe["on"]:
            kinds = (self.left[pair[0]], self.right[pair[1]])
            out.append(self._comparable(f"{alias}{quoted(pair[side])}", kinds))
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
                if same or names(a, self.base) & names(b, self.other):
                    pairs.append((a, b))
        fits = [(a, b) for a, b in pairs if not self._measured(a, b)]
        # A column called only "id" counts the rows of its own table, so it is the last choice.
        weak = [p for p in fits if _plain_id(p)]
        good = sorted((p for p in fits if p not in weak), key=lambda p: not _is_id(p[0]))
        return [list(p) for p in [*good, *weak][:8]]

    def _measured(self, a: str, b: str) -> bool:
        """Prices and weights with decimals can be equal by chance. They do not say which rows belong together."""
        return (a in self.decimals[0] or b in self.decimals[1]) and not (_is_id(a) and _is_id(b))

    def suggest(self) -> list[list[str]]:
        """One column that names the rows of a table if there is one, otherwise the columns that do so together.

        Capitals and spaces do not count here. If they matter, the user is told how many rows they cost.
        """
        useful, loose = [], self.recipe["loose"]
        self.recipe["loose"] = True
        for pair in self._candidates():
            self.recipe["on"] = [pair]
            left, right = self._keys(0)[0], self._keys(1)[0]
            a, a_rows, b, b_rows, both = self.db.execute(
                f"WITH l AS (SELECT {left} AS k, count(*) AS n FROM {quoted(self.base)} WHERE k IS NOT NULL GROUP BY k), "
                f"r AS (SELECT {right} AS k, count(*) AS n FROM ({self.from_other}) WHERE k IS NOT NULL GROUP BY k) "
                "SELECT (SELECT count(*) FROM l), (SELECT sum(n) FROM l), (SELECT count(*) FROM r), "
                "(SELECT sum(n) FROM r), (SELECT count(*) FROM l SEMI JOIN r USING (k))"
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
        # The number of different visit ids is the number of visits, which is there anyway.
        ids = [c for c in self.right if _is_id(c) and c not in used]
        own = set()
        if ids:
            counts = ", ".join(f"approx_count_distinct({quoted(c)})" for c in ids)
            rows, *different = self.db.execute(
                f"SELECT count(*), {counts} FROM ({self.from_other})"
            ).fetchall()[0]
            own = {c for c, n in zip(ids, different, strict=True) if n > 0.8 * rows}
        out: dict[str, list[str]] = {}
        for column, kind in self.right.items():
            if column in used or column in own:
                continue
            if _is_id(column):
                out[column] = ["different"]
            elif kind in ("number", "yes/no"):
                out[column] = ["average"]
        return out

    # -- the facts

    def look(self, say: Progress) -> dict:
        recipe = self.recipe
        suggested = not recipe["on"]
        if suggested:
            say("Finding columns that match", None)
            recipe["on"] = self.suggest()
        options = {
            "left": self.left,
            "right": self.right,
            "other": self.other,
            "fits": {c: _FITS[k] for c, k in self.right.items()},
        }
        if not recipe["on"]:
            sentence = (
                f"No column with a similar name and the same values was found in {self.base} and {self.other}. "
                "Choose the columns that hold the same thing, such as a customer number."
            )
            return {"ready": False, "sentence": sentence, "warnings": [], "options": options}
        say(f"Matching on {_and([a for a, _ in recipe['on']])}", None)
        facts = self._facts()
        if recipe["repeats"] is None:
            recipe["repeats"] = "summary" if facts["most_per_key"] > 1 else "each"
        if recipe["repeats"] == "summary":
            recipe["measures"] = self._valid_measures(recipe["measures"])
            facts["rows"] = facts["left"]["matched"]
        else:
            recipe["measures"] = None
            if recipe["columns"] is None and facts["right"]["most"] == 1:
                self._leave_out_copies()
        if recipe["keep"] == "all":
            facts["rows"] += facts["left"]["rows"] - facts["left"]["matched"]
        self.added = self._added()
        multiplied = recipe["repeats"] == "each" and facts["rows"] > facts["left"]["rows"]
        warnings = self._warnings(facts, multiplied)
        ready = facts["left"]["matched"] > 0
        width = len(self.left) + len(self.added)
        key = _and([a for a, _ in recipe["on"]])
        if ready:
            left = facts["left"]
            alone, one = left["rows"] - left["matched"], left["matched"] == 1
            who = (
                f"All {_count(left['rows'])}"
                if not alone
                else f"{left['matched']:,} of the {_count(left['rows'])}"
            )
            rest = "The other one" if alone == 1 else f"The other {alone:,}"
            stays, are = ("stays", "is") if alone == 1 else ("stay", "are")
            then = {
                "all": f" {rest} {stays} in, "
                + (
                    "with a count of 0 and blanks in the other new columns."
                    if recipe["repeats"] == "summary"
                    else "with blanks in the new columns."
                ),
                "matching": f" {rest} {are} left out.",
            }[recipe["keep"]]
            sentence = (
                f"{who} of {self.base} find{'s' if one else ''} a match in {self.other}.{then if alone else ''} "
                f"The result has {_count(facts['rows'])} and {_count(width, 'column')}."
            )
        else:
            sentence = (
                f"No row matches: {self.base} and {self.other} have no {key} in common. Choose other columns."
            )
        return {
            "ready": ready,
            "sentence": sentence,
            "warnings": warnings,
            "largest": max(facts["left"]["rows"], facts["right"]["rows"]),
            "came_from": {c: (self.base, c) for c in self.left}
            | {
                new: (self.others[0], old)
                for new, old, how in self.added
                if old and how in (None, "most_common")
            },
            "main": self.base,
            "multiplied": multiplied,
            "options": options,
            "suggested": suggested,
            **facts,
        }

    def _facts(self) -> dict:
        """Rows with and without a match on both sides, counted per key, so nothing large is built."""
        width = len(self.recipe["on"])
        ks = ", ".join(f"k{i}" for i in range(width))
        for name, side, source in (("l", 0, quoted(self.base)), ("r", 1, f"({self.from_other})")):
            keys = self._keys(side)
            chosen = ", ".join(f"{k} AS k{i}" for i, k in enumerate(keys))
            shown = ", ".join(
                f"any_value({quoted(p[side])}) AS s{i}" for i, p in enumerate(self.recipe["on"])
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
                "table": self.base if name == "l" else self.other,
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
        out["rows"] = self.db.execute(
            f"SELECT coalesce(sum(l.n::HUGEINT * r.n), 0)::BIGINT FROM __l l JOIN __r r USING ({ks})"
        ).fetchall()[0][0]
        out["most_per_key"] = out["right"]["most"]
        out["would_match"] = self._would_match()
        return out

    def _leave_out_copies(self) -> None:
        """Do not add a second display_name when it says the same in every row that matches."""
        used, mine = {b for _, b in self.recipe["on"]}, {c.lower(): c for c in self.left}
        twice = [c for c in self.right if c not in used and c.lower() in mine]
        if not twice:
            return
        same = " AND ".join(
            f"{a} = {b}" for a, b in zip(self._keys(0, "l."), self._keys(1, "r."), strict=True)
        )
        # As text, because the two columns may be of different kinds. The worst case is a second column.
        differs = ", ".join(
            f"coalesce(bool_or(CAST(l.{quoted(mine[c.lower()])} AS VARCHAR) "
            f"IS DISTINCT FROM CAST(r.{quoted(c)} AS VARCHAR)), true)"
            for c in twice
        )
        found = self.db.execute(
            f"SELECT {differs} FROM {quoted(self.base)} l JOIN ({self.from_other}) r ON {same}"
        ).fetchall()[0]
        self.copies = [c for c, other in zip(twice, found, strict=True) if not other]
        self.recipe["columns"] = [c for c in self.right if c not in used and c not in self.copies]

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

    def _warnings(self, facts: dict, multiplied: bool) -> list[str]:
        recipe, left, right = self.recipe, facts["left"], facts["right"]
        key = _and([a for a, _ in recipe["on"]])
        out = []
        if multiplied:
            out.append(
                f"Rows of {self.base} are repeated: one {key} has up to {right['most']:,} rows in {self.other}. "
                f"Totals and averages of {self.base} columns would count the same row more than once."
            )
        for a, b in recipe["on"]:
            if self.left[a] != self.right[b]:
                compared = {
                    frozenset(("number", "text")): "They are compared as numbers, so 7 and 007 are the same.",
                    frozenset(("date", "text")): "They are compared as dates.",
                }.get(frozenset((self.left[a], self.right[b])), "They are compared as text.")
                out.append(
                    f"{a} is {self.left[a]} in {self.base}, and {b} is {self.right[b]} in {self.other}. {compared}"
                )
        if facts["would_match"]:
            out.append(
                f"{_count(facts['would_match'], 'more row')} would match if capitals and spaces were ignored."
            )
        if self.copies:
            out.append(
                f"{_and(self.copies)} {'says' if len(self.copies) == 1 else 'say'} the same in both tables, so "
                f"{'it is' if len(self.copies) == 1 else 'they are'} not added a second time."
            )
        if left["blank"]:
            out.append(f"{_count(left['blank'])} of {self.base} have no {key}, so they cannot match.")
        return out

    # -- the query

    def _valid_measures(self, asked: dict[str, list[str]] | None) -> dict[str, list[str]]:
        if asked is None:
            return self._suggest_measures()
        out = {}
        for column, wanted in asked.items():
            if column not in self.right:
                raise PipelineError(f"{self.other} has no column named '{column}'.", "column_missing")
            wrong = [m for m in wanted if m not in _FITS[self.right[column]]]
            if wrong:
                raise PipelineError(
                    f"{column} holds {self.right[column]}, so it has no {wrong[0].replace('_', ' ')}. "
                    f"Use: {', '.join(_FITS[self.right[column]])}."
                )
            if wanted:
                out[column] = list(dict.fromkeys(wanted))
        return out

    def _added(self) -> list[tuple[str, str | None, str | None]]:
        """New columns: their name, the column they come from and the summary. No column means the row count."""
        taken, out = set(self.left), []

        def add(wanted: str, column: str | None, how: str | None) -> None:
            name = _free(wanted, taken)
            taken.add(name)
            out.append((name, column, how))

        if self.recipe["repeats"] == "summary":
            add(f"number_of_{self.ending}", None, None)
            for column, measures in self.recipe["measures"].items():
                for measure in measures:
                    add(f"{measure}_{column}", column, measure)
            return out
        keys = {b for _, b in self.recipe["on"]}
        chosen = self.recipe["columns"]
        for column in chosen if chosen is not None else [c for c in self.right if c not in keys]:
            if column not in self.right:
                raise PipelineError(f"{self.other} has no column named '{column}'.", "column_missing")
            clash = column.lower() in {t.lower() for t in taken}
            add(f"{column}_{self.ending}" if clash else column, column, None)
        return out

    def sample(self, sample: dict) -> tuple[str, str, list[str]]:
        """The result for a few rows of the first table. Summaries still use every row that belongs to them."""
        recipe = self.recipe
        if not hasattr(self, "added"):  # a finished recipe, tried on other rows
            if recipe["repeats"] == "summary":
                recipe["measures"] = self._valid_measures(recipe["measures"])
            self.added = self._added()
        width = range(len(recipe["on"]))
        ks = ", ".join(f"k{i}" for i in width)
        base, column, wanted = quoted(self.base), sample["column"], sample["values"]
        if column and column not in self.left:
            raise PipelineError(f"{self.base} has no column named '{column}'.", "column_missing")
        which = _which(quoted(column), self.left[column], wanted) if column else "0"
        mine = ", ".join(f"{k} AS k{i}" for i, k in enumerate(self._keys(0)))
        theirs = ", ".join(f"{k} AS k{i}" for i, k in enumerate(self._keys(1)))
        other = f"SELECT {theirs} FROM ({self.from_other})"
        rows = f"(SELECT row_number() OVER () AS nr, {mine}, {which} AS which FROM {base})"
        only = f" SEMI JOIN ({other}) USING ({ks})" if recipe["keep"] == "matching" else ""
        if column:
            rows = f"({_TURNS} FROM {rows}{only} WHERE which IS NOT NULL)"
        self.db.execute(
            f"CREATE OR REPLACE TEMP TABLE __picked AS SELECT *, row_number() OVER (ORDER BY {_order(sample)}) AS place "
            f"FROM {rows}{'' if column else only} ORDER BY place LIMIT {sample['rows']}"
        )
        # Which of the wanted values were found, and which only have no match.
        notes = self._not_found(sample, bool(only)) if column else []
        shown = {w for (w,) in self.db.execute("SELECT DISTINCT which FROM __picked").fetchall()}
        wanted = [v for i, v in enumerate(wanted or []) if i in shown]
        each = None
        if recipe["repeats"] == "each":
            picked, results = self.db.execute(
                f"SELECT count(*), coalesce(sum(greatest(coalesce(n, 0), 1)), 0) FROM __picked LEFT JOIN "
                f"(SELECT {ks}, count(*) AS n FROM ({other}) GROUP BY {ks}) USING ({ks})"
            ).fetchall()[0]
            if results > sample["rows"]:
                usual = min(EACH, float(results) / picked)
                picked = min(picked, math.ceil(sample["rows"] / usual))
                each = math.ceil(sample["rows"] / picked)
                self.db.execute(f"DELETE FROM __picked WHERE place > {picked}")
        picks = self.db.execute("SELECT count(*) FROM __picked").fetchall()[0][0]
        first = (
            f"SELECT nr AS {_NR}, * EXCLUDE (nr) FROM (SELECT row_number() OVER () AS nr, * FROM {base}) "
            "SEMI JOIN __picked USING (nr)"
        )
        same = " AND ".join(f"{k} = p.k{i}" for i, k in enumerate(self._keys(1, "o.")))
        some = f"SELECT o.* FROM ({self.from_other}) o SEMI JOIN __picked p ON {same}"
        if each:  # the first few of each, in the order of the table
            numbered = f"SELECT row_number() OVER () AS {_NR}, * FROM ({self.from_other})"
            by = ", ".join(self._keys(1, "o."))
            some = (
                f"SELECT o.* EXCLUDE ({_NR}) FROM ({numbered}) o SEMI JOIN __picked p ON {same} "
                f"QUALIFY row_number() OVER (PARTITION BY {by} ORDER BY o.{_NR}) <= {each} ORDER BY o.{_NR}"
            )
        about = {
            "first": f"The first {_count(picks)} of {self.base}",
            "random": f"{_count(picks, 'random row')} of {self.base}",
            "chosen": f"{_count(picks)} of {self.base}{_with(wanted, column)}",
        }[sample["how"]]
        if sample["how"] != "chosen" and picks < sample["rows"] and not each:
            about = f"All {_count(picks)} of {self.base}{' that find a match' if only else ''}"
        if recipe["repeats"] == "summary":
            about += f". The summaries use every row of {self.other} that belongs to them."
        else:
            most = "1 match" if each == 1 else f"up to {each} matches"
            about += f", each with {most}." if each else "."
        return self._query(first, some), about, notes

    def _not_found(self, sample: dict, only: bool) -> list[str]:
        seen = {w for (w,) in self.db.execute("SELECT DISTINCT which FROM __picked").fetchall()}
        gone = [v for i, v in enumerate(sample["values"]) if i not in seen]
        if not gone:
            return []
        column, kind = sample["column"], self.left[sample["column"]]
        there = ", ".join(f"coalesce(bool_or({_equals(quoted(column), kind, v)}), false)" for v in gone)
        found = self.db.execute(f"SELECT {there} FROM {quoted(self.base)}").fetchall()[0]
        missing = [v for v, is_there in zip(gone, found, strict=True) if not is_there]
        alone = [v for v, is_there in zip(gone, found, strict=True) if is_there]
        out = [f"{self.base} has no {_or(missing)} in {column}."] if missing else []
        if alone and only:
            out.append(f"Left out, because there is no match in {self.other}: {_and(alone)}.")
        return out

    def sql(self) -> str:
        """One readable query. The rows stay in the order of the first table."""
        first = f"SELECT row_number() OVER () AS {_NR}, * FROM {quoted(self.base)}"
        return self._query(
            first, "\n  UNION ALL BY NAME\n  ".join(f"SELECT * FROM {quoted(n)}" for n in self.others)
        )

    def _query(self, start: str, rows: str) -> str:
        first, other, summary = (quoted(self.parts[p]) for p in ("first", "other", "summary"))
        join = "LEFT JOIN" if self.recipe["keep"] == "all" else "JOIN"
        head = f"WITH {first} AS (\n  {start}\n), {other} AS (\n  "
        if self.recipe["repeats"] == "each":
            plain = f"SELECT * FROM {quoted(self.others[0])}"
            source = quoted(self.others[0]) if rows == plain else f"(\n  {rows}\n  )"
            body = f"{head}SELECT row_number() OVER () AS {_NR}, * FROM {source}\n)"
            joined, order = other, f"{first}.{_NR}, {other}.{_NR}"
            right = self._keys(1, f"{other}.")
            new = [f"{other}.{quoted(c)} AS {quoted(n)}" for n, c, _ in self.added]
        else:
            lines = [f"{k} AS key{i}" for i, k in enumerate(self._keys(1), 1)]
            for i, (_, column, measure) in enumerate(self.added):
                if column is None:
                    lines.append("count(*) AS v0")
                    continue
                value = quoted(column)
                if self.right[column] == "yes/no" and measure == "average":
                    value = f"CAST({value} AS INTEGER)"
                lines.append(f"{MEASURES[measure].format(value)} AS v{i}")
            grouped = ", ".join(str(i + 1) for i in range(len(self.recipe["on"])))
            body = f"{head}{rows}\n), {summary} AS (\n  SELECT\n    " + ",\n    ".join(lines)
            body += f"\n  FROM {other}\n  GROUP BY {grouped}\n)"
            joined, order = summary, f"{first}.{_NR}"
            right = [f"{summary}.key{i}" for i in range(1, len(self.recipe["on"]) + 1)]
            new = [
                f"{f'coalesce({summary}.v0, 0)' if c is None else f'{summary}.v{i}'} AS {quoted(n)}"
                for i, (n, c, _) in enumerate(self.added)
            ]
        chosen = ",\n  ".join([f"{first}.* EXCLUDE ({_NR})", *new])
        match = " AND ".join(f"{a} = {b}" for a, b in zip(self._keys(0, f"{first}."), right, strict=True))
        return f"{body}\nSELECT\n  {chosen}\nFROM {first}\n{join} {joined} ON {match}\nORDER BY {order}"


def _plain_id(pair: list[str] | tuple[str, str]) -> bool:
    return all(name.lower() == "id" for name in pair)


def _is_id(name: str) -> bool:
    return bool(
        re.search(r"(^|[^a-z])id$|[a-z](Id|ID)$", name) or re.search(r"(^|_)(ID|key|code|no|nr)$", name)
    )
