"""One column of text as several: split at a mark, at places counted in letters, by a pattern, or a list by its entries.

It only proposes. Each new column is an ordinary formula, so it is worked out again for next month's file and for new rows
to predict. How many columns there are is fixed when they are saved.
"""

from __future__ import annotations

import json

import polars as pl

from . import counted, data
from . import portable as core
from .portable import PipelineError
from .project import Store

MOST = 20  # columns
MARKS = (", ", "; ", " - ", " / ", " | ", ",", ";", "|", "/", "\t", ":", "-", "_", " ")
LIST = r"^\s*\[(?s:.*)\]\s*$"  # a text that holds a list
USUAL = 0.05  # share of the rows that need so many parts before the app proposes as many columns
EXAMPLES = 6


def split_column(
    store: Store,
    table: str,
    column: str,
    mark: str | None = None,
    *,
    pattern: str | None = None,
    at: list[int] | None = None,
    entries: bool = False,
    into: int | list[str] | None = None,
) -> dict:
    """The steps that split a column, and how many rows have more or fewer parts than there are columns. `at` says after
    how many letters to cut, and `entries` takes a list such as ["a", "b"] apart. Without any of the four, the mark that
    most rows hold is taken, or the entries where the rows are lists. `into` is a number of columns or their names. With a
    mark the last column keeps what is left over, so nothing is lost."""
    if sum(x is not None for x in (mark, pattern, at, entries or None)) > 1:
        raise PipelineError(
            "Split at a mark, by a pattern, at places or a list by its entries: choose one of them.", "usage"
        )
    lf, scope = data.scoped_scan(store, table)
    schema = lf.collect_schema()
    if column not in schema:
        raise PipelineError(f"No column named {column}.", "column_missing")
    if schema[column] != pl.String:
        raise PipelineError(f"'{column}' does not hold text, so it cannot be split.")
    texts = lf.select(pl.col(column).alias("value")).drop_nulls()
    text, out = pl.col("value"), {"table": table, "column": column, "note": scope["note"]}
    if mark is None and pattern is None and at is None and not entries:
        entries = _are_lists(texts)
        mark = None if entries else _usual_mark(texts)
    if entries:
        there = [text.str.json_path_match(f"$[{n}]").is_not_null() for n in range(MOST + 1)]
        places = [pl.when(one).then(n) for n, one in enumerate(there, 1)]
        count, out["entries"] = pl.max_horizontal(pl.lit(0), *places), True
    elif at is not None:
        if (
            not at
            or any(isinstance(n, bool) or not isinstance(n, int) or n < 1 for n in at)
            or sorted({*at}) != at
        ):
            raise PipelineError("Say after how many letters to cut, from low to high, such as 3, 5.")
        starts = [0, *at]
        count = pl.sum_horizontal((text.str.len_chars() > s).cast(pl.Int64) for s in starts)
        out["at"] = at
    elif pattern is not None:
        core.check_replace({"values": {pattern: ""}, "match": "pattern"})
        if not pattern:
            raise PipelineError("Say by which pattern to split.")
        count, out["pattern"] = text.str.split(pattern, literal=False).list.len(), pattern
    else:
        if not mark:
            raise PipelineError("Say at which mark to split, such as a comma.")
        count, out["mark"] = text.str.split(mark).list.len(), mark
    each = texts.group_by(count.cast(pl.Int64).alias("parts")).agg(pl.len().alias("rows"))
    each = each.sort("parts").collect(engine="streaming")
    names = _names(
        column, into if into is not None else _usual_number(each, at), [c for c in schema if c != core.ROW]
    )
    if at is not None and len(names) != len(at) + 1:
        raise PipelineError(f"{len(at)} cuts give {len(at) + 1} columns, and {len(names)} are named.")
    rows = {k: int(each.filter(test)["rows"].sum()) for k, test in _beside(len(names)).items()}
    steps = [
        {"op": "derive", "name": n, "formula": f}
        for n, f in zip(names, _formulas(column, out, names), strict=True)
    ]
    data.check_steps(steps, store.table_entry(table)["roles"], store.manifest()["task"])
    if counted.least(store) is None:  # one person may be the only one with seven parts
        out |= {"parts": each.to_dicts()[: 2 * MOST], **rows}
    return out | {"steps": steps}


def _beside(columns: int) -> dict[str, pl.Expr]:
    return {"more": pl.col("parts") > columns, "fewer": pl.col("parts") < columns}


def _are_lists(texts: pl.LazyFrame) -> bool:
    share = pl.col("value").str.contains(LIST).mean()
    return (texts.select(share).collect(engine="streaming").item() or 0) >= 0.95


def _usual_mark(texts: pl.LazyFrame) -> str:
    held = texts.select(
        pl.col("value").str.contains(m, literal=True).sum().alias(f"{i}") for i, m in enumerate(MARKS)
    )
    seen = held.collect(engine="streaming").row(0)
    # The first of those that as good as all rows hold: ", " is also a comma and a space.
    best = max(seen)
    if not best:
        raise PipelineError(
            "Say at which mark to split: none of the usual ones is in this column.", "no_mark"
        )
    return next(m for m, n in zip(MARKS, seen, strict=True) if n >= 0.95 * best)


def _usual_number(each: pl.DataFrame, at: list[int] | None) -> int:
    if at is not None:
        return len(at) + 1
    reach = each.with_columns(pl.col("rows").reverse().cum_sum().reverse().alias("reach"))
    usual = reach.filter(pl.col("reach") >= USUAL * each["rows"].sum())["parts"].max() or 2
    return min(max(int(usual), 2), MOST)


def _names(column: str, into: int | list[str], taken: list[str]) -> list[str]:
    if isinstance(into, int) and not isinstance(into, bool):
        if not 2 <= into <= MOST:
            raise PipelineError(f"Split into 2 to {MOST} columns.")
        names, number = [], 0
        while len(names) < into:
            number += 1
            if (name := f"{column} {number}") not in taken:
                names.append(name)
        return names
    if not isinstance(into, list | tuple) or not all(isinstance(n, str) and n.strip() for n in into):
        raise PipelineError("into is a number of columns, or a list of their names.")
    names = [n.strip() for n in into]
    if not 2 <= len(names) <= MOST:
        raise PipelineError(f"Split into 2 to {MOST} columns.")
    if twice := sorted({n for n in names if n in taken or names.count(n) > 1}):
        raise PipelineError(
            f"There is already a column {' and '.join(twice)}. Choose another name.", "exists"
        )
    return names


def _formulas(column: str, how: dict, names: list[str]) -> list[str]:
    source, places = core.written(column), range(1, len(names) + 1)
    if "at" in how:
        ends = [*how["at"], None]
        return [
            f"cut({source}, {start + 1}{'' if end is None else f', {end}'})"
            for start, end in zip([0, *how["at"]], ends, strict=True)
        ]
    if "entries" in how:
        return [f"entry({source}, {n})" for n in places]
    if "pattern" in how:
        return [f"part_by({source}, {json.dumps(how['pattern'], ensure_ascii=False)}, {n})" for n in places]
    mark = json.dumps(how["mark"], ensure_ascii=False)
    return [f"{'rest' if n == len(names) else 'part'}({source}, {mark}, {n})" for n in places]
