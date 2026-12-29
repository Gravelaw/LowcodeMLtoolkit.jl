"""Change against a base column for many columns at once, such as every later visit against the first one."""

from __future__ import annotations

import polars as pl

from . import data as tables
from . import portable as core
from .portable import ROW, PipelineError
from .project import Store
from .words import listed, plural

MOST = 200  # new columns that need no second look
SHOWN = 5  # rows and new columns that are shown before saving
NAMES = {False: "{}_change", True: "{}_change_percent"}


def steps_for(base: str, columns: list[str], percent: bool = False) -> list[dict]:
    """One new column for each of these. In percent a base of 0 has no answer, so it gives a blank."""
    first, out = core.written(base), []
    for column in columns:
        away = f"{core.written(column)} - {first}"
        formula = f"if_else({first} != 0, 100 * ({away}) / {first}, None)" if percent else away
        out.append({"op": "derive", "name": NAMES[percent].format(column), "formula": formula})
    return out


def _checked(kinds: pl.Schema, base: str, columns: list[str], percent: bool, many: bool) -> list[str]:
    columns = list(dict.fromkeys(c for c in columns if c != base))
    if not columns:
        raise PipelineError(f"Choose at least one column to compare with {base}.", "usage")
    if absent := [c for c in (base, *columns) if c not in kinds]:
        raise PipelineError(f"No column named {listed(absent)}.", "column_missing")
    if other := [c for c in (base, *columns) if not kinds[c].is_numeric()]:
        raise PipelineError(
            f"{listed(other)} {'does' if len(other) == 1 else 'do'} not hold numbers, so there is no change to work out."
        )
    if taken := [n for c in columns if (n := NAMES[percent].format(c)) in kinds]:
        raise PipelineError(
            f"There is already a column named {listed(taken)}. Undo that one first, or leave its column out.",
            "exists",
        )
    if len(columns) > MOST and not many:
        raise PipelineError(
            f"This makes {len(columns):,} new columns. Say that so many are right, or choose fewer.",
            "many",
            {"columns": len(columns), "most": MOST},
        )
    return columns


def change_columns(
    store: Store,
    table: str,
    base: str,
    columns: list[str],
    percent: bool = False,
    many: bool = False,
    save: bool = False,
    revision: int | None = None,
) -> dict:
    """What the change of `columns` against `base` gives, and with `save` one new column for each, as ordinary fixes."""
    lf, scope = tables.scoped_scan(store, table)
    columns = _checked(lf.collect_schema(), base, columns, percent, many)
    steps, entry = steps_for(base, columns, percent), store.table_entry(table)
    tables.check_steps(
        [*entry["steps"], *steps], entry["roles"], store.manifest()["task"], kept=entry["steps"]
    )
    made, _ = core.apply_steps(lf.select(ROW, base, *columns).collect(), steps)
    names = [s["name"] for s in steps]
    unit = " in percent" if percent else ""
    sentence = f"{plural(len(names), 'new column')}: {listed(columns, 3)}, each minus {base}{unit}."
    if percent:
        sentence = (
            f"{plural(len(names), 'new column')}: the change of {listed(columns, 3)} from {base}, in percent."
        )
    zero = int((made[base] == 0).sum()) if percent else 0
    facts = made.select(
        pl.struct(
            rows=pl.col(n).count(),
            average=pl.col(n).mean(),
            low=pl.col(n).quantile(0.25),
            middle=pl.col(n).median(),
            high=pl.col(n).quantile(0.75),
        ).alias(n)
        for n in names
    ).row(0, named=True)
    notes = []
    if zero:
        notes.append(
            f"{base} is 0 in {plural(zero, 'row')}. A change in percent has no answer there, so "
            f"{'it is' if zero == 1 else 'they are'} blank."
        )
    if blank := made[base].null_count():
        notes.append(f"{base} is blank in {plural(blank, 'row')}, and so is every new column there.")
    out = {
        "table": table,
        "base": base,
        "percent": percent,
        "sentence": sentence,
        "names": names,
        "rows": made.height,
        "base_zero": zero,
        "base_blank": blank,
        "notes": notes,
        "note": scope["note"],
        "changes": [{"column": c, "name": n, **facts[n]} for c, n in zip(columns, names, strict=True)],
        "examples": tables.json_rows(made.select(base, *columns[:2], *names[:SHOWN]).head(SHOWN)),
        "saved": False,
    }
    if save:
        tables.set_steps(store, table, [*entry["steps"], *steps], revision)
        out["saved"] = True
    return out
