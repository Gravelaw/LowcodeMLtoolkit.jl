"""Questions an analyst asks: summarize, plot, and explain why a number changed."""

from __future__ import annotations

import calendar
import datetime
import json
import keyword
import math
import re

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


def filtered(store: Store, table: str, where: str | None = None) -> tuple[pl.LazyFrame, dict]:
    """Rows to answer a question with, and `scope`: which rows those are, in words a report can print."""
    lf, scope = tables.scoped_scan(store, table)
    if where:
        lf = core.filter_rows(lf, where)
        kept = lf.select(pl.len()).collect().item()
        _, _, left_out = scope["note"].partition("; ")
        note = f"{kept:,} of {scope['total']:,} rows, where {where}"
        scope |= {"filter": where, "total": kept, "note": f"{note}; {left_out}" if left_out else note}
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
    lf, scope = filtered(store, table, where)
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
    store: Store,
    table: str,
    x: str,
    y: str,
    *,
    color: str | None = None,
    where: str | None = None,
    within: dict | None = None,
) -> dict:
    """Two numeric columns, with a repeatable sample when there are too many points to draw.

    `within` = {"x": [low, high], "y": [low, high]} keeps to a part of the chart, so that zooming in shows
    rows that the sample of the whole table left out. Either axis may be absent or None.
    """
    lf, scope = filtered(store, table, where)
    schema = lf.collect_schema()
    for c in (x, y, *([color] if color else [])):
        if c not in schema:
            raise PipelineError(f"No column named '{c}'.", "column_missing")
    for c in (x, y):
        if not schema[c].is_numeric():
            raise PipelineError(f"'{c}' is not a number, so it cannot be an axis here.")
    df = lf.select(list(dict.fromkeys([x, y, *([color] if color else [])]))).drop_nulls([x, y])
    for axis, column in (("x", x), ("y", y)):
        ends = (within or {}).get(axis)
        if ends is None:
            continue
        if not (
            isinstance(ends, (list, tuple))
            and len(ends) == 2
            and all(isinstance(v, (int, float)) and math.isfinite(v) for v in ends)
            and ends[0] <= ends[1]
        ):
            raise PipelineError("A part of the chart needs a lowest and a highest number per axis.")
        df = df.filter(pl.col(column).is_between(*ends))
    df = df.collect()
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
    how: str = "mean",
    where: str | None = None,
    family: str = "",
) -> dict:
    """Why did the average or the total of `value` change between two sets of rows, given as filters?

    The change is split into two parts that add up exactly, overall and for every segment.
    `how="mean"`: `mix` (a segment that differs from the average has more or fewer rows) and `rate` (the
    segment itself changed). `how="sum"`: `from_rows` (more or fewer rows) and `from_average`.
    """
    from . import stats

    if how not in ("mean", "sum"):
        raise PipelineError("how must be mean or sum.")
    lf, scope = filtered(store, table, where)
    schema = lf.collect_schema()
    if value not in schema or not (schema[value].is_numeric() or schema[value] == pl.Boolean):
        raise PipelineError(f"'{value}' must be a number or yes/no column.")
    for s in segments:
        if s not in schema:
            raise PipelineError(f"No column named '{s}'.", "column_missing")

    warnings, frames, periods = [], [], []
    for name, formula in (("Before", before), ("After", after)):
        rows = core.filter_rows(lf, formula)
        warnings += _mixed_years(rows, formula)
        df = rows.select(pl.col(value).cast(pl.Float64).alias("__value"), *[pl.col(s) for s in segments])
        df = df.collect()
        usable = df.drop_nulls("__value")
        usable = usable.with_columns(stats.words(usable[s]) for s in segments)
        if usable.height < 2:
            raise PipelineError(f"{name}: only {usable.height} row(s) match {formula}.", "empty")
        numbers = usable["__value"].to_numpy()
        frames.append(usable)
        periods.append(
            {
                "filter": formula,
                "rows": usable.height,
                "missing": df.height - usable.height,
                "mean": float(numbers.mean()),
                "sum": float(numbers.sum()),
            }
        )
    old, new = periods
    a, b = (df["__value"].to_numpy() for df in frames)
    both = core.filter_rows(core.filter_rows(lf, before), after).select(pl.len()).collect().item()
    if both:
        warnings.append(f"{both:,} rows are in both sets, so the two sets are not independent.")
    missing = old["missing"] + new["missing"]
    if missing:
        warnings.append(f"{missing:,} rows without a value of {value} are left out.")

    average = stats.mean_difference(b, a)
    is_share = set(np.unique(a)) | set(np.unique(b)) <= {0.0, 1.0}
    rows = []
    for segment in segments:
        rows += _contributions(*frames, segment, old["mean"], new["mean"], how)
    small = [r for r in rows if min(r["rows_before"], r["rows_after"]) < 30]
    if small:
        warnings.append(
            f"{len(small)} segment value(s) have fewer than 30 rows in a period. Read those with care."
        )
    if len(rows) > 10:
        warnings.append(f"{len(rows)} segment values were checked. Some will stand out by chance.")
    if how == "sum":
        warnings.append("A longer period has a larger total. Check that both periods are equally long.")
    warnings.append("This shows where the change happened. It does not prove what caused it.")

    used = old["rows"] + new["rows"]
    scope["note"] += f"; before is {before} ({old['rows']:,} rows), after is {after} ({new['rows']:,} rows)"
    # The log holds the comparison of the averages: that is the inference, also when totals are shown.
    recorded = stats._record(
        store,
        table,
        {
            "method": "Welch's t-test between two periods",
            **average,
            "n": {"supplied": used + missing, "used": used, "excluded": missing},
            "checks": [],
            "scope": scope,
        },
        {"value": value, "before": before, "after": after, "where": where},
        family,
    )
    warnings += [c["detail"] for c in recorded["checks"]]
    result = {
        "value": value,
        "how": how,
        "before": old,
        "after": new,
        **average,
        "average": average,
        "sentence": _change_sentence(value, is_share, average),
        "parts": None,
        "segments": sorted(rows, key=lambda r: -abs(r["contribution"])),
        "warnings": warnings,
        "n": recorded["n"],
        "scope": scope,
        "number": recorded["number"],
        "repeat_of": recorded["repeat_of"],
    }
    if how == "sum":
        parts = _total_parts(old["rows"], old["mean"], new["rows"], new["mean"])
        change = new["sum"] - old["sum"]
        result |= {"estimate": change, "interval": None, "statistic": None, "df": None, "p": None}
        result |= {"parts": parts, "sentence": _total_sentence(value, old, new, change, parts, average)}
    return result


def _mixed_years(rows: pl.LazyFrame, formula: str) -> list[str]:
    """`month(day) == 1` matches January of every year, which is seldom what was meant."""
    if not re.search(r"\b(month|day)\s*\(", formula) or re.search(r"\byear\s*\(", formula):
        return []
    schema, out = rows.collect_schema(), []
    for column in sorted(core.formula_columns(formula)):
        if schema[column].is_temporal():
            years = rows.select(pl.col(column).dt.year().unique().sort()).collect().to_series().to_list()
            if len(years) > 1:
                shown = ", ".join(map(str, years))
                out.append(
                    f"{formula} matches rows from {len(years)} years ({shown}). "
                    f"Add the year, such as year({_reference(column)}) == {years[-1]}."
                )
    return out


def _total_parts(rows_old: int, mean_old: float, rows_new: int, mean_new: float) -> dict:
    return {
        "from_rows": (rows_new - rows_old) * mean_old,
        "from_average": rows_new * (mean_new - mean_old),
    }


def _contributions(
    old: pl.DataFrame, new: pl.DataFrame, segment: str, mean_old: float, mean_new: float, how: str
) -> list[dict]:
    def table(df: pl.DataFrame) -> dict:
        grouped = df.group_by(pl.col(segment).fill_null("(missing)")).agg(pl.col("__value").mean(), pl.len())
        return {k: (m, n) for k, m, n in grouped.iter_rows()}

    first, second, out = table(old), table(new), []
    for key in sorted(set(first) | set(second)):
        share_old, share_new = (t.get(key, (0, 0))[1] / df.height for t, df in ((first, old), (second, new)))
        if how == "sum":
            # A segment that is new or gone changed in rows only, so its average is taken as unchanged.
            rate_old, n_old = first.get(key) or (second[key][0], 0)
            rate_new, n_new = second.get(key) or (rate_old, 0)
            parts = _total_parts(n_old, rate_old, n_new, rate_new)
            parts |= {"sum_before": n_old * rate_old, "sum_after": n_new * rate_new}
            contribution = parts["from_rows"] + parts["from_average"]
        else:
            rate_old, n_old = first.get(key, (mean_old, 0))
            rate_new, n_new = second.get(key, (rate_old, 0))
            mix = (share_new - share_old) * (rate_old - mean_old)
            parts = {"mix": mix, "rate": share_new * (rate_new - rate_old)}
            contribution = mix + parts["rate"]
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
                **parts,
                "contribution": contribution,
            }
        )
    return out


def _change_sentence(value: str, is_share: bool, result: dict) -> str:
    from .stats import _same_sign
    from .stats import show as show_number

    size, (low, high) = result["estimate"], result["interval"]

    def show(v: float) -> str:
        return f"{100 * v:.1f} points" if is_share else show_number(v)

    if size == 0:
        return f"The average of {value} did not change."
    first, last = _same_sign(low, high, size)
    text = f"The average of {value} {'rose' if size > 0 else 'fell'} by {show(abs(size))} (95% range {show(first)} to {show(last)})."
    if low <= 0 <= high:
        return text + " The range includes no change, so this could be chance."
    return text + " A change this size is unlikely to be chance alone."


def _total_sentence(value: str, old: dict, new: dict, change: float, parts: dict, average: dict) -> str:
    from .stats import show

    if change == 0:
        return f"The total of {value} did not change ({show(old['sum'])})."

    def signed(v: float) -> str:
        return f"{'+' if v >= 0 else '-'}{show(abs(v))}"

    text = (
        f"The total of {value} {'rose' if change > 0 else 'fell'} by {show(abs(change))}, from "
        f"{show(old['sum'])} to {show(new['sum'])}. The number of rows ({old['rows']:,} to {new['rows']:,}) "
        f"accounts for {signed(parts['from_rows'])} and the average per row ({show(old['mean'])} to "
        f"{show(new['mean'])}) for {signed(parts['from_average'])}."
    )
    if average["interval"][0] <= 0 <= average["interval"][1]:
        text += " The change in the average could be chance."
    return text


# ---- ready-made periods


def _reference(column: str) -> str:
    """How to write a column in a formula."""
    if column.isidentifier() and not keyword.iskeyword(column) and column not in {*core.FUNCTIONS, "col"}:
        return column
    return f"col({json.dumps(column, ensure_ascii=False)})" if set("[]") & set(column) else f"[{column}]"


def last_periods(store: Store, table: str, date_column: str | None = None) -> dict:
    """Every month in the data as a ready filter, and the last two full ones as `before` and `after`."""
    lf, _ = filtered(store, table)
    schema = lf.collect_schema()
    if date_column is None:
        roles = store.table_entry(table)["roles"]
        dates = [c for c, kind in schema.items() if kind in (pl.Date, pl.Datetime)]
        dates.sort(key=lambda c: roles.get(c) != "time")
        if not dates:
            raise PipelineError("This table has no date column.", "column_missing")
        date_column = dates[0]
    elif date_column not in schema:
        raise PipelineError(f"No column named '{date_column}'.", "column_missing")
    elif not schema[date_column].is_temporal():
        raise PipelineError(f"'{date_column}' is not a date.")
    day = pl.col(date_column).cast(pl.Date)
    found = (
        lf.filter(day.is_not_null())
        .group_by(day.dt.truncate("1mo").alias("start"))
        .agg(pl.len().alias("rows"), day.max().alias("last"))
        .sort("start")
        .collect()
    )
    name, months = _reference(date_column), []
    for start, rows, last in found.iter_rows():
        length = calendar.monthrange(start.year, start.month)[1]
        end = start + datetime.timedelta(days=length)
        months.append(
            {
                "label": f"{calendar.month_abbr[start.month]} {start.year}",
                "formula": f'{name} >= "{start}" and {name} < "{end}"',
                "rows": rows,
                # Only the newest month can still be growing; a gap of a few days is a weekend.
                "full": start != found["start"][-1] or (end - last).days <= 4,
            }
        )
    full = [m for m in months if m["full"]]
    before, after = (full if len(full) >= 2 else months)[-2:] if len(months) >= 2 else (None, None)
    return {"date": date_column, "months": months, "before": before, "after": after}
