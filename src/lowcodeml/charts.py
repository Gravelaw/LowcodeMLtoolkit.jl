"""The numbers behind the everyday charts: histogram, boxes, bars of two labels and the density grid.

Every chart counts all rows here, so a browser only draws. Each answer has a sentence that says what the chart shows.
"""

from __future__ import annotations

import math

import numpy as np
import polars as pl

from . import data as tables
from .explore import AGGREGATES, doubts, filtered
from .portable import ROW, PipelineError
from .project import Store
from .stats import show, words

SERIES = 3  # as many as there are colours that are easy to tell apart
FEW_BARS, MANY_BARS = 5, 100
FIELDS = 50  # of a density grid, along each side
MOST_GROUPS = 30  # lines of a chart that can still be read
DOTS = 200  # rows of one group that are drawn one by one
ALL_DOTS = 2000
SMALL = 5  # a quarter of fewer rows than this says nothing
BLANK, REST = "(blank)", "All others"
_ROUND = (1, 2, 2.5, 5, 10)


def _number(schema: pl.Schema, column: str) -> pl.Expr:
    if column not in schema or column == ROW:
        raise PipelineError(f"No column named '{column}'.", "column_missing")
    if not schema[column].is_numeric():
        raise PipelineError(
            f"'{column}' is not a number, so this chart cannot show how its values are spread."
        )
    return pl.col(column)


def _label(schema: pl.Schema, column: str) -> str:
    if column not in schema or column == ROW:
        raise PipelineError(f"No column named '{column}'.", "column_missing")
    if schema[column].is_temporal():
        raise PipelineError(
            f"'{column}' is a date. For one figure per month or year use a summary, such as {column}:month."
        )
    return column


def _finite(schema: pl.Schema, column: str) -> pl.Expr:
    """Which rows have a value that can be drawn."""
    value = pl.col(column)
    return value.is_finite().fill_null(False) if schema[column].is_float() else value.is_not_null()


def _whole(schema: pl.Schema, column: str) -> bool:
    return schema[column].is_integer()


def _part(within: dict | None, axis: str) -> tuple[float, float] | None:
    """The part of an axis to look at, or None for all of it."""
    ends = (within or {}).get(axis)
    if ends is None:
        return None
    fine = isinstance(ends, (list, tuple)) and len(ends) == 2
    if not (
        fine and all(isinstance(v, (int, float)) and math.isfinite(v) for v in ends) and ends[0] < ends[1]
    ):
        raise PipelineError("A part of the chart needs a lowest and a highest number per axis.")
    return float(ends[0]), float(ends[1])


def _round_width(width: float, whole: bool, up: bool = False) -> float:
    """The nearest width that people count in: 1, 2, 2.5 or 5, times a power of ten. With `up` the next larger one."""
    base = 10.0 ** math.floor(math.log10(width))
    fitting = [m * base for m in _ROUND if not whole or (m * base >= 1 and float(m * base).is_integer())] or [
        1.0
    ]
    if up:
        return next((w for w in fitting if w >= width * (1 - 1e-9)), fitting[-1])
    return min(fitting, key=lambda w: abs(math.log(w / width)))


def _edges(low: float, high: float, width: float, whole: bool) -> np.ndarray:
    """Edges at multiples of `width` around these values. Those of whole numbers lie between two numbers, so that
    each class holds as many possible values as the next one."""
    first = math.floor(low / width + 1e-9)
    if whole:
        last = math.floor(high / width + 1e-9) + 1
        return np.arange(first, last + 1) * width - 0.5
    last = max(math.ceil(high / width - 1e-9), first + 1)
    digits = max(0, 2 - math.floor(math.log10(width)))
    return np.round(np.arange(first, last + 1) * width, min(digits, 15))


def class_edges(
    values: np.ndarray, whole: bool, bars: int | None = None, widest: float | None = None
) -> np.ndarray:
    """Where the bars of a histogram begin and end.

    The width follows Freedman and Diaconis, twice the middle half divided by the cube root of the number of rows,
    and Sturges when the middle half has no spread. It is rounded to a width that people count in, and held so that
    there are 5 to 100 bars. `bars` asks for a number of bars, `widest` for bars that are not wider than this.
    """
    low, high = float(values.min()), float(values.max())
    span = high - low + (1 if whole else 0)
    if high == low or not math.isfinite(span):
        gap = 0.5 if whole or low == 0 else abs(low) * 0.05
        return np.array([low - gap, high + gap])
    if bars:
        if whole:
            return _edges(low, high, max(1, math.ceil(span / bars)), True)
        return np.linspace(low, high, bars + 1)
    quarter, three = np.quantile(values, (0.25, 0.75))
    width = 2 * (three - quarter) / len(values) ** (1 / 3)
    if not width > 0:
        width = span / (math.ceil(math.log2(len(values))) + 1)
    width = min(max(width, span / MANY_BARS), span / FEW_BARS, widest or math.inf)
    if whole:
        width = max(width, 1.0)
    found = _edges(low, high, _round_width(width, whole), whole)
    if len(found) - 1 > MANY_BARS:
        found = _edges(low, high, _round_width(width * 1.01, whole, up=True), whole)
    if len(found) - 1 < FEW_BARS and not (whole and found[1] - found[0] == 1):
        found = _edges(low, high, _round_width(width / 2, whole), whole)
    return found


def _span(start: float, end: float, whole: bool) -> str:
    if not whole:
        return f"{show(start)} to {show(end)}"
    start, end = start + 0.5, end - 0.5
    return show(start) if start == end else f"{show(start)} to {show(end)}"


def _rows(n: int) -> str:
    return f"{n:,} row{'' if n == 1 else 's'}"


def _names(values: pl.Series) -> list[str]:
    return words(values).fill_null(BLANK).to_list()


def _series(sizes: pl.DataFrame, column: str) -> tuple[pl.Series, list[str], list[str]]:
    """The largest groups in the order of a legend, their names, and the names of the others. `sizes` has a line per
    group and a column `n`. Numbers and yes/no keep their own order."""
    ranked = sizes.sort(["n", column], descending=[True, False], nulls_last=True)
    top, others = ranked.head(SERIES), ranked[SERIES:]
    if top.schema[column].is_numeric():
        top = top.sort(column, nulls_last=True)
    return top[column], _names(top[column]), _names(others[column])


def _left_out(names: list[str], rows: int) -> dict:
    return {"left_out": names[:12], "left_out_count": len(names), "left_out_rows": rows}


def histogram(
    store: Store,
    table: str,
    column: str,
    *,
    by: str | None = None,
    bars: int | None = None,
    where: str | None = None,
    within: dict | None = None,
) -> dict:
    """How the values of a number are spread: the rows in classes of equal width.

    With `by` the three largest groups are counted apart, in the same classes. `within` = {"x": [low, high]} looks
    at a part of the axis with finer classes.
    """
    lf, scope = filtered(store, table, where)
    schema = lf.collect_schema()
    _number(schema, column)
    if bars is not None and not (isinstance(bars, int) and 1 <= bars <= MANY_BARS):
        raise PipelineError(f"The number of bars must be a whole number from 1 to {MANY_BARS}.")
    if by == column:
        raise PipelineError("Split by another column than the one that is counted.")
    names = [column, *([_label(schema, by)] if by else [])]
    whole, part = _whole(schema, column), _part(within, "x")
    df = lf.select(names).filter(_finite(schema, column)).collect(engine="streaming")
    if not df.height:
        raise PipelineError(f"{column} has no values in these rows.", "empty")
    values = df[column].cast(pl.Float64).to_numpy()
    edges = class_edges(values, whole, bars)
    if part:
        inside = values[(values >= part[0]) & (values <= part[1])]
        if len(inside):
            finer = class_edges(inside, whole, bars, widest=float(edges[1] - edges[0]))
            # The part begins and ends inside a class, and that class is counted as a whole.
            width = finer[1] - finer[0]
            if not bars and len(finer) > 2:
                low, high = max(part[0], values.min()), min(part[1], values.max())
                finer = _edges(low, high, width, whole)
            edges = finer
    counts = np.histogram(values, edges)[0]
    quarters = [float(v) for v in np.quantile(values, (0.25, 0.5, 0.75))]
    out = {
        "column": column,
        "by": by,
        "edges": edges.tolist(),
        "counts": counts.tolist(),
        "whole": whole,
        "used": df.height,
        "blank": scope["total"] - df.height,
        "quartiles": quarters,
        "notes": [],
        "scope": scope,
        "doubt": doubts(lf, names),
    }
    top = int(counts.argmax())
    out["sentence"] = (
        f"Half of the values lie between {show(quarters[0])} and {show(quarters[2])}, with {show(quarters[1])} in "
        f"the middle. The highest bar, {_span(edges[top], edges[top + 1], whole)}, has {_rows(int(counts[top]))}."
        if df.height >= SMALL
        else f"There are only {_rows(df.height)} with a value, too few to see how it is spread."
    )
    if by:
        out |= _by_group(df, column, by, values, edges)
    return out


def _by_group(df: pl.DataFrame, column: str, by: str, values: np.ndarray, edges: np.ndarray) -> dict:
    kept, names, others = _series(df.group_by(by).agg(n=pl.len()), by)
    groups = []
    for value, name in zip(kept, names, strict=True):
        mask = df[by].is_null() if value is None else (df[by] == value).fill_null(False)
        own = values[mask.to_numpy()]
        counts = np.histogram(own, edges)[0].tolist()
        groups.append({"name": name, "rows": len(own), "median": float(np.median(own)), "counts": counts})
    said = [f"{show(g['median'])} for {g['name']}" for g in groups]
    listed = said[0] if len(said) == 1 else f"{', '.join(said[:-1])} and {said[-1]}"
    rest = df.height - sum(g["rows"] for g in groups)
    return {
        "groups": groups,
        "sentence": f"The middle value of {column} is {listed}.",
        **_left_out(others, rest),
    }


def boxes(store: Store, table: str, column: str, by: str | None = None, *, where: str | None = None) -> dict:
    """The middle half, the middle value and the unusual values of a number, for each group of `by` or for all rows.

    The lines reach to the last value within 1.5 times the length of the box. `points` has the rows to draw one by
    one: all of a small group, else those beyond the lines, and at most 200 per group.
    """
    lf, scope = filtered(store, table, where)
    schema = lf.collect_schema()
    _number(schema, column)
    if by == column:
        raise PipelineError("Choose another column for the groups than the one with the values.")
    label = pl.col(_label(schema, by)) if by else pl.lit("All rows")
    rows = lf.filter(_finite(schema, column)).select(value=pl.col(column).cast(pl.Float64), label=label)
    out, used, others, room = _boxes(rows)
    if not out:
        raise PipelineError(f"{column} has no values in these rows.", "empty")
    notes = [
        "The box holds the middle half of the rows and the line in it is the middle value. The thin lines reach to "
        "the last value within 1.5 times the length of the box. Rings are values beyond that."
    ]
    if any(g["all_points"] for g in out):
        notes.append(f"In groups of up to {room} rows each dot is a row.")
    if any(g["few"] for g in out):
        notes.append(f"Groups with fewer than {SMALL} rows have no box, only their rows.")
    if any(g["beyond"] > room for g in out):
        notes.append(f"At most {room} of the unusual values are drawn per group.")
    result = {
        "column": column,
        "by": by,
        "groups": out,
        "used": used,
        "blank": scope["total"] - used,
        "sentence": _box_sentence(column, by, out),
        "notes": notes,
        "scope": scope,
        "doubt": doubts(lf, [column, *([by] if by else [])]),
    }
    return result | _left_out(_names(others["label"]), int(others["n"].sum()))


def boxes_of(groups: dict[str, np.ndarray]) -> list[dict]:
    """The boxes of values that have been read already, such as those of a test."""
    parts = [
        pl.DataFrame({"value": v.astype(float)}).with_columns(label=pl.lit(g)) for g, v in groups.items()
    ]
    return _boxes(pl.concat(parts).lazy())[0]


def _boxes(rows: pl.LazyFrame) -> tuple[list[dict], int, pl.DataFrame, int]:
    """One box for each `label` of the `value`s, the number of rows, the groups left out, and how many dots a group
    may have."""
    value = pl.col("value")
    groups = (
        rows.group_by("label")
        .agg(
            n=pl.len(),
            q1=value.quantile(0.25, "linear"),
            median=value.median(),
            q3=value.quantile(0.75, "linear"),
            mean=value.mean(),
            min=value.min(),
            max=value.max(),
        )
        .collect(engine="streaming")
    )
    ranked = groups.sort(["n", "label"], descending=[True, False], nulls_last=True)
    shown, others = ranked.head(MOST_GROUPS), ranked[MOST_GROUPS:]
    number = shown.schema["label"].is_numeric() or shown.schema["label"] == pl.Boolean
    shown = shown.sort("label" if number else "median", descending=not number, nulls_last=True)
    reach = 1.5 * (pl.col("q3") - pl.col("q1"))
    room = max(50, min(DOTS, ALL_DOTS // max(shown.height, 1)))
    shown = shown.with_columns(
        place=pl.int_range(pl.len()),
        low=pl.col("q1") - reach,
        high=pl.col("q3") + reach,
        whole=pl.col("n") <= room,
    )
    fences = shown.select("label", "place", "low", "high", "whole").lazy()
    placed = rows.join(fences, on="label", how="inner", nulls_equal=True)
    held = value.is_between("low", "high")
    ends = (
        placed.group_by("place")
        .agg(low=value.filter(held).min(), high=value.filter(held).max(), beyond=(~held).sum())
        .collect(engine="streaming")
        .sort("place")
    )
    dots = (
        placed.filter(pl.col("whole") | ~held)
        .select("place", "value", unusual=~held)
        .collect(engine="streaming")
    )
    points = {}
    for (place,), some in dots.group_by("place"):
        if some.height > room:  # those furthest out always stay
            some = some.sort("value")
            some = pl.concat([some[[0, -1]], some[1:-1].sample(room - 2, seed=0)])
        points[place] = [[v, u] for v, u in some.sort("value").select("value", "unusual").iter_rows()]
    names = _names(shown["label"])
    out = []
    for i, line in enumerate(shown.iter_rows(named=True)):
        few = line["n"] < SMALL
        low, high, beyond = ends.row(i)[1:]
        out.append(
            {
                "name": names[i],
                "rows": line["n"],
                **{k: line[k] for k in ("min", "q1", "median", "q3", "max", "mean")},
                "low": low,
                "high": high,
                "beyond": beyond,
                "few": few,
                "all_points": line["whole"],
                "points": points.get(i, []),
            }
        )
    return out, int(groups["n"].sum()), others, room


def _box_sentence(column: str, by: str | None, groups: list[dict]) -> str:
    known = [g for g in groups if not g["few"]]
    if not known:
        return f"Every group has fewer than {SMALL} rows, too few to see how {column} is spread."
    if len(known) == 1:
        one = known[0]
        where = f"{by} = {one['name']}: half" if by else "Half"
        text = f"{where} of the values lie between {show(one['q1'])} and {show(one['q3'])}, with {show(one['median'])} "
        return (
            f"{text}in the middle. {_rows(one['beyond'])} {'lies' if one['beyond'] == 1 else 'lie'} far out."
        )
    most, least = (pick(known, key=lambda g: g["median"]) for pick in (max, min))
    if most["median"] == least["median"]:
        return f"The middle value of {column} is {show(most['median'])} in every group."
    return (
        f"The middle value of {column} is highest for {by} = {most['name']} ({show(most['median'])}) and lowest for "
        f"{by} = {least['name']} ({show(least['median'])})."
    )


FORMS = ("beside", "stacked", "share")


def grouped_bars(
    store: Store,
    table: str,
    by: str,
    split: str,
    *,
    how: str = "rows",
    value: str | None = None,
    form: str = "beside",
    where: str | None = None,
    turn: bool = False,
) -> dict:
    """One figure for each pair of two labels: bars `beside` each other, `stacked`, or as a `share` of 100%.

    The three largest groups of `split` get a bar of their own. Stacked, the others are one more part, so that a bar
    is as long as its total. Averages cannot be stacked, because they do not add up. With `turn` the two labels change
    places when only `by` has few enough values to get a colour each.
    """
    if form not in FORMS:
        raise PipelineError(f"form must be one of: {', '.join(FORMS)}.")
    if how not in AGGREGATES:
        raise PipelineError(f"Unknown summary '{how}'. Use one of: {', '.join(AGGREGATES)}.")
    adds_up = how in ("rows", "sum")
    if form != "beside" and not adds_up:
        raise PipelineError(
            "Only numbers of rows and totals can be stacked: the parts must add up to the whole. "
            "Put the bars beside each other, or choose the number of rows or the total."
        )
    lf, scope = filtered(store, table, where)
    schema = lf.collect_schema()
    _label(schema, by), _label(schema, split)
    if by == split:
        raise PipelineError("Choose two different columns.")
    figures = [pl.len().alias("rows")]
    measure = "rows"
    if how != "rows":
        if value not in schema:
            raise PipelineError("Choose a column to summarize.", "column_missing")
        if how in ("sum", "mean", "median") and not (
            schema[value].is_numeric() or schema[value] == pl.Boolean
        ):
            raise PipelineError(f"'{value}' is not a number, so its {how} cannot be computed.")
        measure = f"{how} of {value}"
        figures += [AGGREGATES[how](pl.col(value)).alias("figure")]
    df = lf.group_by(a=pl.col(by), b=pl.col(split)).agg(figures).collect(engine="streaming")
    if how == "rows":
        df = df.with_columns(figure=pl.col("rows"))
    if form != "beside" and (df["figure"] < 0).any():
        raise PipelineError(
            f"Some totals of {value} are below zero, so they are not parts of a whole. Put the bars beside each other."
        )
    if turn and df["b"].n_unique() > SERIES >= df["a"].n_unique():
        by, split = split, by
        df = df.rename({"a": "b", "b": "a"})
    kept, names, others = _series(df.group_by("b").agg(n=pl.col("rows").sum()), "b")
    parts = pl.DataFrame({"b": kept, "part": list(range(len(names)))}, schema_overrides={"part": pl.Int64})
    df = df.join(parts, on="b", how="left", nulls_equal=True).with_columns(
        pl.col("part").fill_null(len(names))
    )
    lines = df.group_by("a").agg(rows=pl.col("rows").sum())
    ranked = lines.sort(["rows", "a"], descending=[True, False], nulls_last=True)
    shown, rest = ranked.head(MOST_GROUPS), ranked[MOST_GROUPS:]
    if schema[by].is_numeric():
        shown = shown.sort("a", nulls_last=True)
    whole = form != "beside" and bool(others)
    amount = (
        pl.col("figure").sum() if adds_up else pl.col("figure").first()
    )  # a pair of labels is one line here
    cells = df.group_by("a", "part").agg(amount, pl.col("rows").sum())
    found = {(a, p): (f, n) for a, p, f, n in cells.select("a", "part", "figure", "rows").iter_rows()}
    series = [*names, *([REST] if whole else [])]
    groups = []
    for a, name in zip(shown["a"], _names(shown["a"]), strict=True):
        one = [found.get((a, p)) for p in range(len(series))]
        total = sum(f for f, _ in filter(None, one) if f is not None) if adds_up else None
        groups.append(
            {
                "name": name,
                "values": [None if c is None else c[0] for c in one],
                "rows": [0 if c is None else c[1] for c in one],
                "total": total,
            }
        )
    table_rows = df.sort(["a", "b"], nulls_last=True).select(
        pl.col("a").alias(by),
        pl.col("b").alias(split),
        pl.col("figure").alias(measure),
        pl.col("rows").alias("n"),
    )
    notes = []
    if others and not whole:
        some = ", ".join(others[:12]) + (f" and {len(others) - 12:,} more" if len(others) > 12 else "")
        notes.append(
            f"Drawn are the {len(names)} largest of {len(names) + len(others):,} values of {split}. "
            f"Not drawn: {some}. The table has them all."
        )
    if rest.height:
        notes.append(
            f"The chart shows the {shown.height} largest of {ranked.height:,} values of {by}. The table has them all."
        )
    named = [by, split, *([value] if how != "rows" else [])]
    result = {
        "by": by,
        "split": split,
        "measure": measure,
        "how": how,
        "form": form,
        "series": series,
        "rest": whole,
        "groups": groups,
        "columns": [by, split, measure, *(["n"] if how != "rows" else [])],
        "rows": tables.json_rows(table_rows.head(20_000)),
        "pairs": df.height,
        "sentence": _bars_sentence(by, split, groups, series, form),
        "notes": notes,
        "scope": scope,
        "doubt": doubts(lf, list(dict.fromkeys(named))),
    }
    hidden = scope["total"] - sum(sum(g["rows"]) for g in groups)
    return result | _left_out(others if not whole else [], hidden)


def _bars_sentence(by: str, split: str, groups: list[dict], series: list[str], form: str) -> str:
    if form == "share":
        # The part at the axis is the one that can be compared, so the sentence is about it.
        first = series[0]
        shares = [
            ((g["values"][0] or 0) / g["total"], g["name"])
            for g in groups
            if g["total"] and sum(g["rows"]) >= SMALL
        ]
        if len(shares) > 1 and max(shares)[0] > min(shares)[0]:
            (high, top), (low, bottom) = max(shares), min(shares)
            return (
                f"The share of {split} = {first} is highest for {by} = {top} ({high:.0%}) and lowest for "
                f"{by} = {bottom} ({low:.0%})."
            )
        return f"The share of {split} = {first} is the same in every group with at least {SMALL} rows."
    cells = [
        (v, g["name"], s)
        for g in groups
        for v, s in zip(g["values"], series, strict=True)
        if v is not None and s != REST
    ]
    if not cells:
        return "There is no value to compare."
    most = max(cells, key=lambda c: c[0])
    return f"The largest bar is {by} = {most[1]} with {split} = {most[2]}: {show(most[0])}."


def density(
    store: Store, table: str, x: str, y: str, *, where: str | None = None, within: dict | None = None
) -> dict:
    """Where most rows lie for two numbers: how many rows are in each field of a grid of at most 50 by 50.

    `within` = {"x": [low, high], "y": [low, high]} makes a finer grid of a part. Only fields with rows are listed.
    """
    lf, scope = filtered(store, table, where)
    schema = lf.collect_schema()
    for column in (x, y):
        _number(schema, column)
    if x == y:
        raise PipelineError("Choose two different columns.")
    parts = {"x": _part(within, "x"), "y": _part(within, "y")}
    rows = lf.filter(_finite(schema, x), _finite(schema, y)).select(
        x=pl.col(x).cast(pl.Float64), y=pl.col(y).cast(pl.Float64)
    )
    usable = rows.select(pl.len()).collect(engine="streaming").item() if within else None
    for axis, part in parts.items():
        if part:
            rows = rows.filter(pl.col(axis).is_between(*part))
    n, *ends = (
        rows.select(pl.len(), a=pl.min("x"), b=pl.max("x"), c=pl.min("y"), d=pl.max("y"))
        .collect(engine="streaming")
        .row(0)
    )
    if not n:
        raise PipelineError(f"No row has a value of both {x} and {y} here.", "empty")
    edges = {}
    for axis, column, (low, high) in (("x", x, ends[:2]), ("y", y, ends[2:])):
        whole = _whole(schema, column)
        if low == high:
            edges[axis] = class_edges(np.array([low]), whole)
            continue
        width = _round_width((high - low + whole) / FIELDS, whole, up=True)
        found = _edges(low, high, width, whole)
        if len(found) - 1 > FIELDS:  # the values begin and end inside a field
            found = _edges(low, high, _round_width(width * 1.01, whole, up=True), whole)
        edges[axis] = found
    place = [
        ((pl.col(a) - e[0]) / (e[1] - e[0]) + 1e-9).floor().clip(0, len(e) - 2).cast(pl.Int64).alias(name)
        for name, (a, e) in zip(("i", "j"), edges.items(), strict=True)
    ]
    cells = rows.select(place).group_by("i", "j").agg(n=pl.len()).collect(engine="streaming").sort("j", "i")
    ordered = cells["n"].sort(descending=True)
    half = int((ordered.cum_sum() < n / 2).sum()) + 1
    fullest = cells.row(int(cells["n"].arg_max()), named=True)
    fields = (len(edges["x"]) - 1) * (len(edges["y"]) - 1)
    spans = [
        _span(e[k], e[k + 1], _whole(schema, c))
        for e, k, c in ((edges["x"], fullest["i"], x), (edges["y"], fullest["j"], y))
    ]
    used = usable if usable is not None else n
    return {
        "x": x,
        "y": y,
        "x_edges": edges["x"].tolist(),
        "y_edges": edges["y"].tolist(),
        "cells": [list(row) for row in cells.select("i", "j", "n").iter_rows()],
        "most": fullest["n"],
        "used": n,
        "usable": used,
        "blank": scope["total"] - used,
        "sentence": f"Half of the rows lie in {half:,} of the {fields:,} fields. The fullest one has "
        f"{_rows(fullest['n'])}: {x} {spans[0]} and {y} {spans[1]}.",
        "notes": [
            "The strength of the colour follows the logarithm of the number of rows. Empty fields stay empty."
        ],
        "scope": scope,
        "doubt": doubts(lf, [x, y]),
    }
