"""Questions an analyst asks: summarize, plot, and explain why a number changed."""

from __future__ import annotations

import numpy as np
import polars as pl

from . import data as tables
from . import portable as core
from .portable import ROW, PipelineError
from .project import Store

AGGREGATES = {
    "rows": lambda c: pl.len(),
    "sum": lambda c: c.sum(),
    "mean": lambda c: c.mean(),
    "median": lambda c: c.median(),
    "min": lambda c: c.min(),
    "max": lambda c: c.max(),
    "unique": lambda c: c.drop_nulls().n_unique(),
}
PERIODS = {"day": "1d", "week": "1w", "month": "1mo", "quarter": "1q", "year": "1y"}
MAX_POINTS = 2000


def _filtered(store: Store, table: str, where: str | None) -> tuple[pl.LazyFrame, dict]:
    lf, scope = tables.scoped_scan(store, table)
    if where:
        lf = lf.filter(core.compile_formula(where, lf.collect_schema().names()))
        kept = lf.select(pl.len()).collect().item()
        scope = {
            **scope,
            "filter": where,
            "total": kept,
            "note": f"{kept:,} rows match the filter, from {scope['note']}",
        }
    if not scope["total"]:
        raise PipelineError("No rows match the filter.", "empty")
    return lf, scope


def _key(item: str, schema: pl.Schema) -> tuple[str, pl.Expr]:
    """`region`, or a date rounded down: `signup:month`."""
    if item in schema:
        return item, pl.col(item)
    name, _, period = item.rpartition(":")
    if name in schema and period in PERIODS:
        if not schema[name].is_temporal():
            raise PipelineError(f"'{name}' is not a date, so it cannot be grouped by {period}.")
        return item, pl.col(name).dt.truncate(PERIODS[period]).cast(pl.Date).alias(item)
    raise PipelineError(f"No column named '{item}'.", "column_missing")


def summarize(
    store: Store,
    table: str,
    by: list[str],
    *,
    value: str | None = None,
    how: str = "rows",
    where: str | None = None,
    limit: int = 200,
) -> dict:
    """A pivot-style table: one row per group, with the number of rows behind every figure."""
    if how not in AGGREGATES:
        raise PipelineError(f"Unknown summary '{how}'. Use one of: {', '.join(AGGREGATES)}.")
    lf, scope = _filtered(store, table, where)
    schema = lf.collect_schema()
    if not 1 <= len(by) <= 3:
        raise PipelineError("Group by one to three columns.")
    if how != "rows":
        if value not in schema:
            raise PipelineError("Choose a column to summarize.", "column_missing")
        numeric = schema[value].is_numeric() or schema[value] == pl.Boolean
        if how in ("sum", "mean", "median") and not numeric:
            raise PipelineError(f"'{value}' is not a number, so its {how} cannot be computed.")
    keys = [_key(b, schema) for b in by]
    name = "rows" if how == "rows" else f"{how} of {value}"
    figures = [pl.len().alias("rows")]
    if how != "rows":
        figures += [AGGREGATES[how](pl.col(value)).alias(name), pl.col(value).null_count().alias("missing")]
    df = lf.group_by([e for _, e in keys]).agg(figures).collect()
    timed = any(schema.get(b.rpartition(":")[0]) is not None and b not in schema for b in by)
    timed = timed or schema.get(by[0], pl.String()).is_temporal()
    order = [n for n, _ in keys] if timed else [name, *[n for n, _ in keys]]
    df = df.sort(
        order, descending=[False] * len(order) if timed else [True] + [False] * len(keys), nulls_last=True
    )
    total = (
        lf.select(AGGREGATES[how](pl.col(value or ROW))).collect().item() if how != "rows" else scope["total"]
    )
    return {
        "by": by,
        "measure": name,
        "groups": df.height,
        "overall": total,
        "columns": df.columns,
        "rows": tables.json_rows(df.head(limit)),
        "ordered_by_time": timed,
        "scope": scope,
    }


def scatter(
    store: Store, table: str, x: str, y: str, *, color: str | None = None, where: str | None = None
) -> dict:
    """Two numeric columns, with a repeatable sample when there are too many points to draw."""
    lf, scope = _filtered(store, table, where)
    schema = lf.collect_schema()
    for c in (x, y, *([color] if color else [])):
        if c not in schema:
            raise PipelineError(f"No column named '{c}'.", "column_missing")
    for c in (x, y):
        if not schema[c].is_numeric():
            raise PipelineError(f"'{c}' is not a number, so it cannot be an axis here.")
    df = lf.select(list(dict.fromkeys([x, y, *([color] if color else [])]))).drop_nulls([x, y]).collect()
    drawn = df.sample(MAX_POINTS, seed=0) if df.height > MAX_POINTS else df
    note = f"{drawn.height:,} of {df.height:,} points drawn"
    return {
        "x": x,
        "y": y,
        "color": color,
        "points": tables.json_rows(drawn),
        "usable": df.height,
        "note": note,
        "scope": scope,
    }


def explain_change(
    store: Store,
    table: str,
    value: str,
    before: str,
    after: str,
    segments: list[str],
    *,
    where: str | None = None,
) -> dict:
    """Why did the average of `value` change between two sets of rows, given as filters?

    For every segment the change is split into `mix` (more or fewer rows in a segment that differs from
    the average) and `rate` (the segment itself changed). The parts add up exactly to the total change.
    """
    lf, scope = _filtered(store, table, where)
    schema = lf.collect_schema()
    if value not in schema or not (schema[value].is_numeric() or schema[value] == pl.Boolean):
        raise PipelineError(f"'{value}' must be a number or yes/no column.")
    for s in segments:
        if s not in schema:
            raise PipelineError(f"No column named '{s}'.", "column_missing")
    names = lf.collect_schema().names()
    keep = [pl.col(value).cast(pl.Float64).alias("__value"), *[pl.col(s) for s in segments]]
    old, new = (
        lf.filter(core.compile_formula(f, names)).select(keep).drop_nulls("__value").collect()
        for f in (before, after)
    )
    if old.height < 2 or new.height < 2:
        raise PipelineError(
            f"Too few rows to compare: {old.height:,} before and {new.height:,} after.", "empty"
        )
    from .stats import mean_difference, words

    old, new = (df.with_columns(words(df[s]) for s in segments) for df in (old, new))
    a, b = old["__value"].to_numpy(), new["__value"].to_numpy()
    overall = mean_difference(b, a)
    rows = []
    for segment in segments:
        rows += _contributions(old, new, segment, float(a.mean()), float(b.mean()))
    warnings = []
    small = [r for r in rows if min(r["rows_before"], r["rows_after"]) < 30]
    if small:
        warnings.append(
            f"{len(small)} segment value(s) have fewer than 30 rows in a period. Read those with care."
        )
    if len(rows) > 10:
        warnings.append(f"{len(rows)} segment values were checked. Some will stand out by chance.")
    warnings.append("This shows where the change happened. It does not prove what caused it.")
    return {
        "value": value,
        "before": {"filter": before, "rows": old.height, "mean": float(a.mean())},
        "after": {"filter": after, "rows": new.height, "mean": float(b.mean())},
        **overall,
        "sentence": _change_sentence(value, a, b, overall),
        "segments": sorted(rows, key=lambda r: -abs(r["contribution"])),
        "warnings": warnings,
        "scope": scope,
    }


def _contributions(
    old: pl.DataFrame, new: pl.DataFrame, segment: str, mean_old: float, mean_new: float
) -> list[dict]:
    def table(df: pl.DataFrame) -> dict:
        grouped = df.group_by(pl.col(segment).fill_null("(missing)")).agg(pl.col("__value").mean(), pl.len())
        return {k: (m, n) for k, m, n in grouped.iter_rows()}

    first, second, out = table(old), table(new), []
    for key in sorted(set(first) | set(second)):
        rate_old, n_old = first.get(key, (mean_old, 0))
        rate_new, n_new = second.get(key, (rate_old, 0))
        share_old, share_new = n_old / old.height, n_new / new.height
        mix = (share_new - share_old) * (rate_old - mean_old)
        rate = share_new * (rate_new - rate_old)
        out.append(
            {
                "segment": segment,
                "value": key,
                "rows_before": n_old,
                "rows_after": n_new,
                "share_before": share_old,
                "share_after": share_new,
                "mean_before": first[key][0] if key in first else None,
                "mean_after": second[key][0] if key in second else None,
                "mix": mix,
                "rate": rate,
                "contribution": mix + rate,
            }
        )
    return out


def _change_sentence(value: str, a: np.ndarray, b: np.ndarray, result: dict) -> str:
    share = set(np.unique(a)) | set(np.unique(b)) <= {0.0, 1.0}
    size, (low, high) = result["estimate"], result["interval"]

    from .stats import show as show_number

    def show(v: float) -> str:
        return f"{100 * v:.1f} points" if share else show_number(v)

    if size == 0:
        return f"The average of {value} did not change."
    word = "rose" if size > 0 else "fell"
    first, last = (low, high) if size > 0 else (-high, -low)
    text = f"The average of {value} {word} by {show(abs(size))} (95% range {show(first)} to {show(last)})."
    if low <= 0 <= high:
        return text + " The range includes no change, so this could be chance."
    return text + " A change this size is unlikely to be chance alone."
