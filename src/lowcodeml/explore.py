"""Questions an analyst asks: summarize, plot, and explain why a number changed."""

from __future__ import annotations

import calendar
import datetime
import json
import keyword
import math
import re
from collections.abc import Sequence

import numpy as np
import polars as pl

from . import codes, counted, testlog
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
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
PARTS = {"hour": 24, "weekday": 7}  # what comes round again, and how many there are
MAX_POINTS = 2000
MAX_PLACES = 20_000  # periods or groups in one chart
USEFUL = 8  # so few periods make a chart over time worth reading
MAX_SCALE = 200  # a scale such as the frames of a play has no more values than this
MAX_LINES = 3  # as many as there are colours that are easy to tell apart


def filtered(
    store: Store,
    table: str,
    where: str | None = None,
    *,
    names: list[str | None] | None = None,
    in_order: bool = False,
) -> tuple[pl.LazyFrame, dict]:
    """Rows to answer a question with, and `scope`: which rows those are, in words a report can print. The columns in
    `names` are used as labels, so their codes give way to the names that they have. A filter is about the codes."""
    tables.wait_for_yes(store, table)
    lf, scope = tables.scoped_scan(store, table)
    if where:
        lf = core.filter_rows(lf, where)
        kept = lf.select(pl.len()).collect().item()
        _, _, left_out = scope["note"].partition("; ")
        note = f"{kept:,} of {scope['total']:,} rows, where {where}"
        scope |= {"filter": where, "total": kept, "note": f"{note}; {left_out}" if left_out else note}
    if not scope["total"]:
        raise PipelineError("No rows match the filter.", "empty")
    known = codes.codes_of(store, table) if names else {}
    return codes.named(lf, known, names, in_order=in_order) if known else lf, scope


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


def not_named(columns: list[str], own: list[str]) -> None:
    """Refuse a column that has the name of one that the result has itself."""
    if taken := next((c for c in columns if c in own), None):
        raise PipelineError(
            f"The result has a column of its own that is called '{taken}'. Make a new column with the formula "
            f"{taken} and another name, and use that one."
        )


def groups_of(
    store: Store,
    table: str,
    lf: pl.LazyFrame,
    scope: dict,
    keys: list[str | None],
    value: str | None = None,
    sets: Sequence[pl.LazyFrame] = (),
) -> tuple[pl.LazyFrame, dict]:
    """The rows to put into groups by these keys, such as `region` and `signup:month`, and which rows those are. For an
    assistant the groups of a few people are gone, so that nothing made from the groups can tell of them: see
    `counted.enough`."""
    schema = lf.collect_schema()
    known = pl.col(value).is_not_null() if value else None
    kept = counted.enough(store, table, lf, [_key(k, schema)[1] for k in keys if k], known, sets)
    if kept is lf:
        return lf, scope
    total = kept.select(pl.len()).collect(engine="streaming").item()
    note = f"{scope['note']}; groups of fewer than {counted.least(store)} are left out"
    return kept, scope | {"total": total, "note": note}


def part_of(item: str | None, schema: pl.Schema) -> str | None:
    """`hour` or `weekday` when an item such as `signup:weekday` asks for a part of a date."""
    name, _, part = (item or "").rpartition(":")
    return part if item not in schema and name in schema and part in PARTS else None


def with_parts(lf: pl.LazyFrame, items: list[str | None]) -> pl.LazyFrame:
    """The rows with a column for each `signup:hour` and `signup:weekday` among these items."""
    schema, new = lf.collect_schema(), []
    for item in dict.fromkeys(items):
        part = part_of(item, schema)
        if not part:
            continue
        name = item.rpartition(":")[0]
        if not schema[name].is_temporal():
            raise PipelineError(f"'{name}' is not a date, so it cannot be grouped by {part}.")
        if part == "hour":
            if schema[name] == pl.Date:
                raise PipelineError(f"'{name}' has no time of day, so it cannot be grouped by hour.")
            new.append(pl.col(name).dt.hour().alias(item))
        else:
            day = (pl.col(name).dt.weekday() - 1).replace_strict(
                dict(enumerate(WEEKDAYS)), return_dtype=pl.Enum(WEEKDAYS)
            )
            new.append(day.alias(item))
    return lf.with_columns(new) if new else lf


def has_order(dtype: pl.DataType) -> bool:
    """Whether labels of this type stand in an order of their own: numbers, hours and weekdays."""
    return dtype.is_numeric() or isinstance(dtype, pl.Enum)


def _whole_weeks(lf: pl.LazyFrame, item: str) -> str | None:
    day = pl.col(item.rpartition(":")[0]).cast(pl.Date)
    first, last = lf.select(day.min().alias("a"), day.max().alias("b")).collect().row(0)
    if first is None or ((last - first).days + 1) % 7 == 0:
        return None
    return (
        f"{first} to {last} is not a whole number of weeks, so some weekdays come up once more than others."
    )


def doubts(lf: pl.LazyFrame, columns: list[str]) -> str | None:
    """What a figure from these columns may be wrong about: a code such as 999 that counts as an amount, or one
    label in two spellings. Only the columns in use are read, so this stays quick on a large table."""
    from . import clean  # the rules are those of "Clean this table"

    schema, found = lf.collect_schema(), []
    for name in dict.fromkeys(c for c in columns if c in schema):
        dtype = schema[name]
        if dtype.is_numeric():
            wanted, look = "unknown", clean._in_numbers
        elif dtype == pl.String:
            wanted, look = "spelling", lambda n, v: clean._in_text(n, v, None)
        else:
            continue
        values = lf.select(name).collect(engine="streaming")[name].drop_nulls()
        items = [f for f in look(name, values) if f["kind"] == wanted] if len(values) else []
        found += [f.get("text") or clean.scale_words(f) for f in items if clean.sure_of(f, lf)]
    if not found:
        return None
    more = len(found) - 2
    text = ". ".join(found[:2]) + "."
    if more > 0:
        text += f" The same kind of thing is in {more} more place{'s' if more > 1 else ''}."
    return text


def _missing_days(start: datetime.date, first: datetime.date, last: datetime.date, period: str) -> tuple:
    """How many days a period has before its first and after its last row."""
    end = _next(start, period)
    return (first - start).days, (end - last).days - 1


def _next(start: datetime.date, period: str) -> datetime.date:
    if period in ("day", "week"):
        return start + datetime.timedelta(days=7 if period == "week" else 1)
    months = {"month": 1, "quarter": 3, "year": 12}[period]
    at = start.year * 12 + start.month - 1 + months
    return datetime.date(at // 12, at % 12 + 1, 1)


def unfinished_ends(spans: list[tuple], period: str) -> dict[str, datetime.date]:
    """Whether the first and the last period are only partly there. `spans` has the start, the first day and the last
    day of each period, in order. Returns {"first": day, "last": day}, as far as it is so.

    A gap of a few days is a weekend. Data with few rows has larger gaps in every period, so an end only counts when
    its gap is also larger than nearly all others."""
    if period == "day" or not spans:
        return {}
    gaps = [_missing_days(*span, period) for span in spans]
    usual, out = 2 if period == "week" else 3, {}
    for side, at, name in ((0, 0, "first"), (1, -1, "last")):
        others = [g[side] for g in (gaps[1:] if at == 0 else gaps[:-1])]
        if gaps[at][side] > max(usual, float(np.quantile(others, 0.9)) if others else 0):
            out[name] = spans[at][1 + side]
    return out


def _ends_words(ends: dict[str, datetime.date], period: str, spans: list[tuple]) -> str | None:
    """The same in a sentence."""
    if ends and len(spans) == 1:
        [(start, first, last)] = spans
        return f"{period_name(start, period)} is not complete: its rows are from {first} to {last}."
    parts = [
        f"The {name} {period} is not complete: its rows {'begin' if name == 'first' else 'end'} on {day}"
        for name, day in ends.items()
    ]
    return ". ".join(parts) + "." if parts else None


def period_name(start: datetime.date, period: str) -> str:
    """Such as Sep 2022, Q3 2022 or 2022."""
    return {
        "month": f"{calendar.month_abbr[start.month]} {start.year}",
        "quarter": f"Q{(start.month + 2) // 3} {start.year}",
        "year": f"{start.year}",
    }.get(period, str(start))


def _is_scale(sizes: pl.DataFrame, column: str) -> bool:
    """Whether numbers in a column called something like frameId count steps, such as 1 to 60 in every play. Then
    there are no holes, and a later step never has more rows than the one before. The rows of an id go up and down."""
    known = sizes.drop_nulls(column).sort(column)
    if not known.schema[column].is_integer() or not 2 < known.height <= MAX_SCALE:
        return False
    steps, rows = known[column], known["rows"].cast(pl.Int64)
    whole = steps[-1] - steps[0] + 1 == known.height and rows[0] > 1
    return whole and not (rows.diff() > 0.01 * rows[0]).any()


def summarize(
    store: Store,
    table: str,
    by: list[str],
    *,
    value: str | None = None,
    how: str = "rows",
    where: str | None = None,
    limit: int = 200,
    chart: bool = False,
    scale: bool = False,
    without_rows: bool = False,
) -> dict:
    """A pivot-style table: one row per group, with the number of rows behind every figure. With `without_rows` the
    categories that somebody listed for a single column in `by` are there too when no row has them: they count 0, and
    their average stays empty.

    With `chart` nothing of a time series is cut off: there is room for every period, a longer period is taken when
    there are too many, and a date with a second column also gives `lines`, one for each of the largest groups.
    With `scale` the first column has steps in an order, such as visits, and gets the same lines.
    `signup:hour` and `signup:weekday` put the same hours or weekdays of all dates together.
    A date written as `signup:fit` gets the month, or the week or the day when there are few months.
    """
    if how not in AGGREGATES:
        raise PipelineError(f"Unknown summary '{how}'. Use one of: {', '.join(AGGREGATES)}.")
    lf, scope = filtered(store, table, where, names=by)
    tables_only = lf.collect_schema()
    lf = with_parts(lf, by)
    schema = lf.collect_schema()
    if not 1 <= len(by) <= 3:
        raise PipelineError("Group by one to three columns.")
    if how != "rows":
        if value not in schema:
            raise PipelineError("Choose a column to summarize.", "column_missing")
        numeric = schema[value].is_numeric() or schema[value] == pl.Boolean
        if how in ("sum", "mean", "median") and not numeric:
            raise PipelineError(f"'{value}' is not a number, so its {how} cannot be computed.")
    notes = []
    if chart:
        limit = MAX_PLACES
        by, longer = _fitting(lf, by, schema)
        notes += longer
    lf, scope = groups_of(store, table, lf, scope, by, value if how != "rows" else None)
    keys = [_key(b, schema) for b in by]
    name = "rows" if how == "rows" else f"{how} of {value}"
    not_named(by, [name, *(("rows", "missing") if how != "rows" else ())])
    figures = [pl.len().alias("rows")]
    if how != "rows":
        figures += [AGGREGATES[how](pl.col(value)).alias(name), pl.col(value).null_count().alias("missing")]
    df = lf.group_by([e for _, e in keys]).agg(figures).collect()
    dated = [b for b in by if b not in schema]
    timed = bool(dated) or schema[by[0]].is_temporal()
    # A number that is not an id has an order of its own, such as an age.
    counted = len(by) == 1 and not timed and has_order(schema[by[0]])
    if counted and tables.names_rows(by[0]):
        counted = _is_scale(df, by[0])
    if counted and df.height > limit:
        counted = False
    ordered = timed or counted
    order = [n for n, _ in keys] if ordered else [name, *[n for n, _ in keys]]
    df = df.sort(
        order,
        descending=[False] * len(order) if ordered else [True] + [False] * len(keys),
        nulls_last=True,
    )
    round_again = part_of(by[0], tables_only) if len(by) == 1 else None
    if chart and round_again:
        df = _every_place(df, by[0], round_again, name if how == "rows" else None)
    total = (
        lf.select(AGGREGATES[how](pl.col(value or ROW))).collect().item() if how != "rows" else scope["total"]
    )
    out = {
        "by": by,
        "measure": name,
        "groups": df.height,
        "overall": total,
        "columns": df.columns,
        "rows": tables.json_rows(df.head(limit)),
        "ordered_by_time": timed,
        "ordered_by_number": counted,
        "scope": scope,
    }
    if without_rows and not chart and len(by) == 1 and by[0] in schema:
        entry = codes.codes_of(store, table).get(by[0])
        if found := codes.not_there(entry, lf, by[0]):
            out["rows"] += none_of(found["names"], by[0], name, df.columns)
            out["groups"] += len(found["names"])
            out["absent"] = {"names": found["names"]}
            if counted:
                places = {n: i for i, n in enumerate(found["order"])}
                out["rows"].sort(key=lambda r: places.get(r[by[0]], len(places)))
    if dated:
        column, _, period = dated[0].rpartition(":")
        spans = _spans(lf, column, period)
        ends = unfinished_ends(spans, period)
        notes += [text] if (text := _ends_words(ends, period, spans)) else []
        out["unfinished"] = list(ends)
        if chart:
            out |= _lines(df, dated[0], next((b for b in by if b != dated[0]), None), name, how)
    if chart and scale and not dated:
        out |= _over_scale(df, by, name, how)
        out["ordered_by_number"] = True
        out["rows"] = tables.json_rows(df.sort([n for n, _ in keys], nulls_last=True).head(limit))
    weekday = next((b for b in by if part_of(b, tables_only) == "weekday"), None)
    if weekday and how in ("rows", "sum") and (text := _whole_weeks(lf, weekday)):
        notes.append(text)
    if df.height > limit:
        which = "first" if ordered else "highest"
        notes.append(f"These are the {limit:,} {which} of {df.height:,} groups.")
    notes += testlog.unweighted(store, table, *([value] if how != "rows" else []), *by)
    if text := doubts(lf, [c for c in (value if how != "rows" else None, *by) if c]):
        out["doubt"] = text
    return out | {"notes": notes}


def none_of(names: list[str], by: str, measure: str, columns: list[str]) -> list[dict]:
    """A line of a table for each category without rows."""
    counts = {"rows": 0, "missing": 0, "n": 0} | ({measure: 0} if measure == "rows" else {})
    return [{c: name if c == by else counts.get(c) for c in columns} for name in names]


def _over_scale(df: pl.DataFrame, by: list[str], measure: str, how: str) -> dict:
    """What a chart over the steps of a scale draws, such as visit 1 to 5: only the steps that there are."""
    known = df.drop_nulls(by[0]).sort(by[0])
    places = known[by[0]].unique(maintain_order=True)
    out: dict = {"scale": by[0], "places": [str(p) for p in places], "unfinished": []}
    if len(by) == 1:
        return out
    parts = _lines(known, by[0], by[1], measure, how, out["places"])
    for line in parts["lines"]:
        for row in line["rows"]:
            row[by[0]] = str(row[by[0]])
    return out | parts


def _every_place(df: pl.DataFrame, item: str, part: str, counted: str | None) -> pl.DataFrame:
    """All 24 hours or seven weekdays, also those without rows."""
    values = WEEKDAYS if part == "weekday" else range(PARTS[part])
    every = pl.DataFrame({item: pl.Series(values, dtype=df.schema[item])})
    blank = df.filter(pl.col(item).is_null())
    full = every.join(df, on=item, how="left", maintain_order="left").with_columns(
        pl.col("rows").fill_null(0)
    )
    if counted is None:
        full = full.with_columns(pl.col("missing").fill_null(0))
    return pl.concat([full.select(df.columns), blank]) if blank.height else full.select(df.columns)


def _spans(lf: pl.LazyFrame, column: str, period: str) -> list[tuple]:
    """The start, the first day and the last day of every period that has rows."""
    day = pl.col(column).cast(pl.Date)
    found = (
        lf.filter(day.is_not_null())
        .group_by(day.dt.truncate(PERIODS[period]).alias("start"))
        .agg(day.min().alias("first"), day.max().alias("last"))
        .sort("start")
    )
    return found.collect().rows()


def _places(first: datetime.date, last: datetime.date, period: str) -> int:
    days = (last - first).days
    return int(days / {"day": 1, "week": 7, "month": 30.4, "quarter": 91.3, "year": 365.2}[period]) + 1


def _fitting(lf: pl.LazyFrame, by: list[str], schema: pl.Schema) -> tuple[list[str], list[str]]:
    """The same groups, with a longer period where a chart has no room for each one, and a note that says so."""
    out, notes, names = [], [], list(PERIODS)
    for item in by:
        column, _, period = item.rpartition(":")
        known = period in PERIODS or period == "fit"
        if item not in schema and column in schema and known and schema[column].is_temporal():
            day = pl.col(column).cast(pl.Date)
            first, last = lf.select(day.min().alias("a"), day.max().alias("b")).collect().row(0)
            if period == "fit":  # nobody chose, so nothing has to be said
                some = (p for p in ("month", "week") if first and _places(first, last, p) >= USEFUL)
                period = next(some, "day" if first else "month")
                item = f"{column}:{period}"
            fits = period
            while first and fits != "year" and _places(first, last, fits) > MAX_PLACES:
                fits = names[names.index(fits) + 1]
            if fits != period:
                item = f"{column}:{fits}"
                notes.append(
                    f"Shown by {fits}, because {first} to {last} is too long for a chart by {period}. "
                    f"Look for a wrong date in {column} if that is a surprise."
                )
        out.append(item)
    return out, notes


def _lines(
    df: pl.DataFrame, time: str, label: str | None, measure: str, how: str, given: list[str] | None = None
) -> dict:
    """What a chart over time draws: every period from the first to the last, also those without rows, and with a
    second column the largest groups as a line each."""
    known = df.drop_nulls(time)
    if not known.height:
        return {"places": []}
    if given:
        places = given
    else:
        period = time.rpartition(":")[2]
        places, last = [known[time].min()], known[time].max()
        while places[-1] < last:
            places.append(_next(places[-1], period))
    out: dict = {"places": [str(p) for p in places]}
    if label is None:
        return out
    size = pl.col(measure).abs().sum() if how == "sum" else pl.col("rows").sum()
    sizes = known.group_by(pl.col(label)).agg(size.alias("size"))
    names = sizes.sort(["size", label], descending=[True, False], nulls_last=True)[label]
    said = [r[label] for r in tables.json_rows(names.to_frame())]
    lines = [
        {
            "name": said[i],
            "rows": tables.json_rows(
                known.filter(pl.col(label).eq_missing(n)).select(list(dict.fromkeys([time, measure, "rows"])))
            ),
        }
        for i, n in enumerate(names[:MAX_LINES])
    ]
    left = said[MAX_LINES:]
    return out | {"lines": lines, "left_out": left[:12], "left_out_count": len(left)}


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
    lf, scope = filtered(store, table, where, names=[color])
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
        "doubt": doubts(lf, [x, y, *([color] if color else [])]),
    }


@testlog.logged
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
    # A segment of a few people in one of the two sets stays out of both, or its figure there would be theirs.
    for s in segments:
        sets = [core.filter_rows(lf, formula) for formula in (before, after)]
        lf, scope = groups_of(store, table, lf, scope, [s], value, sets)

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
                "label": _ready(formula)[0],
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

    if text := doubts(lf, [value, *segments]):
        warnings.insert(0, text)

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
    warnings.append("This shows where the change happened. It does not prove what caused it.")

    used = old["rows"] + new["rows"]
    scope["note"] += f"; before is {before} ({old['rows']:,} rows), after is {after} ({new['rows']:,} rows)"
    # The log holds the comparison of the averages: that is the inference, also when totals are shown.
    recorded = testlog.record(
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
    # Which of the two is cut short changes how the answer is read, so the sentence itself says it.
    cut = "".join(f" {text}" for formula in (before, after) if (text := _cut_short(lf, formula)))
    if how == "sum" and not cut:
        warnings.insert(-1, "A longer period has a larger total. Check that both periods are equally long.")
    result = {
        "value": value,
        "how": how,
        "before": old,
        "after": new,
        **average,
        "average": average,
        "sentence": _change_sentence(value, is_share, average) + cut,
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
        result |= {"parts": parts, "sentence": _total_sentence(value, old, new, change, parts, average) + cut}
    return result


_ONE_PERIOD = re.compile(r'(.+) >= "(\d{4}-\d\d-\d\d)" and (.+) < "(\d{4}-\d\d-\d\d)"')


def _ready(formula: str) -> tuple[str | None, datetime.date | None, str | None]:
    """The name, first day and kind of one of the ready periods of `last_periods`, such as Sep 2022."""
    found = _ONE_PERIOD.fullmatch(formula.strip())
    if not found or found[1] != found[3]:
        return None, None, None
    try:
        start, end = (datetime.date.fromisoformat(found[i]) for i in (2, 4))
    except ValueError:
        return None, None, None
    for period in ("month", "quarter", "year"):
        if start.day == 1 and _next(start, period) == end:
            return period_name(start, period), start, period
    return None, None, None


def _cut_short(lf: pl.LazyFrame, formula: str) -> str | None:
    """A sentence when `formula` is one of the ready periods of `last_periods` and has rows for a part of it only."""
    said, start, period = _ready(formula)
    if said is None:
        return None
    try:
        [column] = core.formula_columns(formula)
    except ValueError:
        return None
    if not lf.collect_schema()[column].is_temporal():
        return None
    spans = _spans(lf, column, period)
    here, ends = [s[0] for s in spans], unfinished_ends(spans, period)
    parts = [("begin", ends.get("first") if here[:1] == [start] else None)]
    parts += [("end", ends.get("last") if here[-1:] == [start] else None)]
    said = " and ".join(f"{verb} on {day}" for verb, day in parts if day)
    return f"{period_name(start, period)} is not complete: its rows {said}." if said else None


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
    from .stats import ranged
    from .stats import show as show_number

    size, (low, high) = result["estimate"], result["interval"]

    def show(v: float) -> str:
        return f"{100 * v:.1f} points" if is_share else show_number(v)

    if size == 0:
        return f"The average of {value} did not change."
    span = ranged(low, high, size, "lower", "higher", show)
    text = f"The average of {value} {'rose' if size > 0 else 'fell'} by {show(abs(size))} ({span})."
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
    """Every month, quarter and year in the data as a ready filter, and the last two full months as `before` and
    `after`."""
    lf, _ = filtered(store, table)
    schema = lf.collect_schema()
    if date_column is None:
        roles = store.table_entry(table)["roles"]
        dates = [c for c, kind in schema.items() if kind in (pl.Date, pl.Datetime)]
        dates = counted.left_open(store, dates)
        dates.sort(key=lambda c: roles.get(c) != "time")
        if not dates:
            raise PipelineError("This table has no date column.", "column_missing")
        date_column = dates[0]
    elif date_column not in schema:
        raise PipelineError(f"No column named '{date_column}'.", "column_missing")
    elif not schema[date_column].is_temporal():
        raise PipelineError(f"'{date_column}' is not a date.")

    def filters(period: str) -> list[dict]:
        try:
            rows = counted.enough(store, table, lf, [_key(f"{date_column}:{period}", schema)[1]])
        except (
            PipelineError
        ):  # such as two years, one of them with a few people: the months can still be said
            return []
        return _filters(rows, date_column, period)

    months, quarters, years = map(filters, ("month", "quarter", "year"))
    full = [m for m in months if m["full"]]
    before, after = (full if len(full) >= 2 else months)[-2:] if len(months) >= 2 else (None, None)
    return {
        "date": date_column,
        "months": months,
        "quarters": quarters,
        "years": years,
        "before": before,
        "after": after,
    }


def _filters(lf: pl.LazyFrame, column: str, period: str) -> list[dict]:
    spans, name, out = _spans(lf, column, period), _reference(column), []
    ends = unfinished_ends(spans, period)
    day = pl.col(column).cast(pl.Date)
    counted = lf.group_by(day.dt.truncate(PERIODS[period]).alias("start")).agg(pl.len()).collect()
    rows = dict(counted.iter_rows())
    for i, (start, _, _) in enumerate(spans):
        cut = (i == 0 and "first" in ends) or (i == len(spans) - 1 and "last" in ends)
        out.append(
            {
                "label": period_name(start, period),
                "formula": f'{name} >= "{start}" and {name} < "{_next(start, period)}"',
                "rows": rows[start],
                "full": not cut,
            }
        )
    return out
