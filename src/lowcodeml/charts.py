"""The numbers behind the everyday charts: histogram, boxes, bars of two labels and the density grid.

Every chart counts all rows here, so a browser only draws. Each answer has a sentence that says what the chart shows.
"""

from __future__ import annotations

import math
from collections.abc import Sequence

import numpy as np
import polars as pl
import scipy

from . import counted
from . import data as tables
from .cluster import _tree
from .explore import (
    AGGREGATES,
    PARTS,
    WEEKDAYS,
    _fitting,
    _key,
    doubts,
    filtered,
    groups_of,
    has_order,
    not_named,
    part_of,
    period_name,
    with_parts,
)
from .portable import ROW, PipelineError
from .project import Store
from .stats import show, words
from .testlog import unweighted

SERIES = 3  # as many as there are colours that are easy to tell apart
FEW_BARS, MANY_BARS = 5, 100
CELLS = 40  # of a heatmap, along each side
FIELDS = 50  # of a density grid, along each side
HEXAGONS = (
    40,
    13,
)  # steps across and up. A step up holds two rows of hexagons, and these look regular on the page
MOST_GROUPS = 30  # lines of a chart that can still be read
DOTS = 200  # rows of one group that are drawn one by one
ALL_DOTS = 2000
MARKS = 2700  # rows that one chart draws one by one: with its lines it stays below 3,000 shapes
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
    if has_order(top.schema[column]):
        top = top.sort(column, nulls_last=True)
    return top[column], _names(top[column]), _names(others[column])


def _places(item: str | None, schema: pl.Schema) -> list | None:
    """All 24 hours or seven weekdays, when that is what `item` asks for, so that one without rows keeps its place."""
    part = part_of(item, schema)
    return {"hour": list(range(24)), "weekday": list(WEEKDAYS)}.get(part)


def _every(values: list, places: list | None) -> list:
    """The labels to draw. A part of a date that never comes up is among them, and a blank goes last."""
    return [*places, *(v for v in values if v is None)] if places else values


def _among(sentence: str, by: str | None, shown: Sequence | pl.DataFrame, others: pl.DataFrame) -> str:
    """A sentence about the largest groups must not speak for those that the chart leaves out."""
    if not others.height:
        return sentence
    return f"Among the {len(shown)} values of {by} with the most rows, {sentence[0].lower()}{sentence[1:]}"


def _left_out(names: list[str], rows: int) -> dict:
    return {"left_out": names[:12], "left_out_count": len(names), "left_out_rows": rows}


def _highest(store: Store, edges: np.ndarray, counts: np.ndarray, whole: bool) -> str:
    """Which bar is the highest. The outer ends of the first and the last are the lowest and the highest value, so an
    assistant only hears where such a bar ends inside."""
    top, last = int(counts.argmax()), len(counts) - 1
    where = _span(edges[top], edges[top + 1], whole)
    if counted.least(store) is not None and top in (0, last):
        if last == 0:
            return ""
        half = 0.5 if whole else 0  # the edges of whole numbers lie between them
        where = f"up to {show(edges[1] - half)}" if top == 0 else f"from {show(edges[top] + half)} up"
    return f" The highest bar, {where}, has {_rows(int(counts[top]))}."


def histogram(
    store: Store,
    table: str,
    column: str,
    *,
    by: str | None = None,
    bars: int | None = None,
    where: str | None = None,
    within: dict | None = None,
    like: dict | None = None,
) -> dict:
    """How the values of a number are spread: the rows in classes of equal width.

    With `by` the three largest groups are counted apart, in the same classes. `within` = {"x": [low, high]} looks
    at a part of the axis with finer classes. `like` is a histogram of more rows, whose classes are used again.
    """
    lf, scope = filtered(store, table, where, names=[by])
    lf = with_parts(lf, [by])
    schema = lf.collect_schema()
    _number(schema, column)
    if bars is not None and not (isinstance(bars, int) and 1 <= bars <= MANY_BARS):
        raise PipelineError(f"The number of bars must be a whole number from 1 to {MANY_BARS}.")
    if by == column:
        raise PipelineError("Split by another column than the one that is counted.")
    names = [column, *([_label(schema, by)] if by else [])]
    lf, scope = groups_of(store, table, lf, scope, [by], column)
    whole, part = _whole(schema, column), _part(within, "x")
    df = lf.select(names).filter(_finite(schema, column)).collect(engine="streaming")
    if not df.height:
        raise PipelineError(f"{column} has no values in these rows.", "empty")
    values = df[column].cast(pl.Float64).to_numpy()
    edges = np.array(like["edges"]) if like else class_edges(values, whole, bars)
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
    value = pl.col(column).cast(pl.Float64)
    edges = np.array(
        counted.classes(store, table, lf.filter(_finite(schema, column)), value, edges.tolist(), by)
    )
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
        "notes": unweighted(store, table, column, by),
        "scope": scope,
        "doubt": doubts(lf, names),
    }
    out["sentence"] = (
        f"Half of the values lie between {show(quarters[0])} and {show(quarters[2])}, with {show(quarters[1])} in "
        f"the middle.{_highest(store, edges, counts, whole)}"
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
    said = [f"{show(g['median'])} for {by} = {g['name']}" for g in groups]
    listed = said[0] if len(said) == 1 else f"{', '.join(said[:-1])} and {said[-1]}"
    rest = df.height - sum(g["rows"] for g in groups)
    return {
        "groups": groups,
        "sentence": f"The middle value of {column} is {listed}.",
        **_left_out(others, rest),
    }


_NO_ROWS = {
    "rows": 0,
    **dict.fromkeys(("min", "q1", "median", "q3", "max", "mean", "low", "high")),
    "beyond": 0,
    "few": True,
    "all_points": False,
    "points": [],
    "steps": [],
}


def boxes(
    store: Store,
    table: str,
    column: str,
    by: str | None = None,
    *,
    steps: bool = False,
    where: str | None = None,
) -> dict:
    """The middle half, the middle value and the unusual values of a number, for each group of `by` or for all rows.

    The lines reach to the last value within 1.5 times the length of the box. `points` has the rows to draw one by
    one: all of a small group, else those beyond the lines, and at most 200 per group.

    With `steps`, groups from 200 rows on have further boxes around the first one, each with half of the rows that are
    left on either side, and no lines. Their number is log2(n) - 3, so the last one still rests on several rows.
    """
    lf, scope = filtered(store, table, where, names=[by])
    plain = lf.collect_schema()
    lf = with_parts(lf, [by])
    schema = lf.collect_schema()
    _number(schema, column)
    if by == column:
        raise PipelineError("Choose another column for the groups than the one with the values.")
    label = pl.col(_label(schema, by)) if by else pl.lit("All rows")
    lf, scope = groups_of(store, table, lf, scope, [by], column)
    rows = lf.filter(_finite(schema, column)).select(value=pl.col(column).cast(pl.Float64), label=label)
    out, used, others, room = _boxes(rows, steps)
    if out and (places := _places(by, plain)):
        known = {g["name"]: g for g in out}
        out = [known.get(str(p), _NO_ROWS | {"name": str(p)}) for p in places] + [
            g for g in out if g["name"] == BLANK
        ]
    if not out:
        raise PipelineError(f"{column} has no values in these rows.", "empty")
    notes = [
        "The box holds the middle half of the rows and the line in it is the middle value. The thin lines reach to "
        "the last value within 1.5 times the length of the box. Rings are values beyond that."
    ]
    if stepped := [g for g in out if g["steps"]]:
        notes = [
            "The widest box holds the middle half of the rows, and each narrower one half of the rows that are left on "
            "its side. The line is the middle value. Rings are values beyond the last box."
        ]
    if len(stepped) < len(out) and steps:
        notes.append(
            f"Groups with fewer than {DOTS} rows keep a plain box, with lines to the last usual value."
        )
    if any(g["all_points"] for g in out):
        notes.append(f"In groups of up to {room} rows each dot is a row.")
    if any(g["few"] and g["rows"] for g in out):
        notes.append(f"Groups with fewer than {SMALL} rows have no box, only their rows.")
    if any(g["beyond"] > room for g in out):
        notes.append(f"At most {room} of the unusual values are drawn per group.")
    notes += unweighted(store, table, column, by)
    result = {
        "column": column,
        "by": by,
        "groups": out,
        "used": used,
        "blank": scope["total"] - used,
        "sentence": _among(_box_sentence(column, by, out), by, out, others),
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


def _boxes(rows: pl.LazyFrame, steps: bool = False) -> tuple[list[dict], int, pl.DataFrame, int]:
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
    number = has_order(shown.schema["label"]) or shown.schema["label"] == pl.Boolean
    shown = shown.sort("label" if number else "median", descending=not number, nulls_last=True)
    reach = 1.5 * (pl.col("q3") - pl.col("q1"))
    room = max(50, min(DOTS, ALL_DOTS // max(shown.height, 1)))
    shown = shown.with_columns(
        place=pl.int_range(pl.len()),
        low=pl.col("q1") - reach,
        high=pl.col("q3") + reach,
        whole=pl.col("n") <= room,
    )
    levels = _levels(rows, shown) if steps else {}
    if levels:  # the last box takes the place of the lines
        place = pl.col("place")
        ends = [{p: pairs[-1][side] for p, pairs in levels.items()} for side in (0, 1)]
        stepped = place.is_in(list(levels))
        shown = shown.with_columns(
            low=pl.when(stepped).then(place.replace_strict(ends[0], default=None)).otherwise("low"),
            high=pl.when(stepped).then(place.replace_strict(ends[1], default=None)).otherwise("high"),
            whole=pl.col("whole") & ~stepped,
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
                "steps": levels.get(i, []),
            }
        )
    return out, int(groups["n"].sum()), others, room


def _levels(rows: pl.LazyFrame, shown: pl.DataFrame) -> dict[int, list[list[float]]]:
    """For each group with enough rows, by its place: the ends of its boxes, from the middle half outwards."""
    many = {p: int(math.log2(n)) - 3 for p, n in shown.select("place", "n").iter_rows() if n >= DOTS}
    if not many:
        return {}
    value, deepest = pl.col("value"), max(many.values())
    shares = [0.5 ** (k + 2) for k in range(deepest)]
    placed = rows.join(shown.select("label", "place").lazy(), on="label", how="inner", nulls_equal=True)
    ends = [
        value.quantile(q, "linear").alias(f"{side}{k}")
        for k, share in enumerate(shares)
        for side, q in (("low", share), ("high", 1 - share))
    ]
    found = placed.group_by("place").agg(ends).collect(engine="streaming")
    return {
        line["place"]: [[line[f"low{k}"], line[f"high{k}"]] for k in range(many[line["place"]])]
        for line in found.iter_rows(named=True)
        if line["place"] in many
    }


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
    among = f"Among groups with at least {SMALL} rows: " if len(known) < len(groups) else ""
    if most["median"] == least["median"] and not among:
        return f"The middle value of {column} is {show(most['median'])} in every group."
    return (
        f"{among}The middle value of {column} is highest for {by} = {most['name']} ({show(most['median'])}) and lowest for "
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
    lf, scope = filtered(store, table, where, names=[by, split])
    dates = lf.collect_schema()
    lf = with_parts(lf, [by, split])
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
    not_named([by, split], [measure, *(["n"] if how != "rows" else [])])
    lf, scope = groups_of(store, table, lf, scope, [by, split], value if how != "rows" else None)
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
    if has_order(schema[by]):
        shown = shown.sort("a", nulls_last=True)
    whole = form != "beside" and bool(others)
    amount = (
        pl.col("figure").sum() if adds_up else pl.col("figure").first()
    )  # a pair of labels is one line here
    cells = df.group_by("a", "part").agg(amount, pl.col("rows").sum())
    found = {(a, p): (f, n) for a, p, f, n in cells.select("a", "part", "figure", "rows").iter_rows()}
    series = [*names, *([REST] if whole else [])]
    groups = []
    for a in _every(shown["a"].to_list(), _places(by, dates)):
        name = _names(pl.Series([a], dtype=shown.schema["a"]))[0]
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
        *([pl.col("rows").alias("n")] if how != "rows" else []),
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
    notes += unweighted(store, table, *named)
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
            among = f"Among groups with at least {SMALL} rows: " if len(shares) < len(groups) else ""
            return (
                f"{among}The share of {split} = {first} is highest for {by} = {top} ({high:.0%}) and lowest for "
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


def _alike(sides: list, values: list[list], keeps: list[bool]) -> tuple[list, list[list], list[list]]:
    """Lines and columns of a crossing with like ones side by side, except along a side that has an order.

    Two groups are alike when their rows are shared out alike, whatever their size."""
    grid, trees = np.array(values, dtype=float), [[], []]
    for axis in (0, 1):
        lines = grid if axis == 0 else grid.T
        if keeps[axis] or min(lines.shape) < 3:
            continue
        size = np.abs(lines).sum(axis=1, keepdims=True)
        order, trees[axis] = _tree(scipy.spatial.distance.pdist(lines / np.where(size == 0, 1, size)))
        sides[axis] = sides[axis].gather(order)
        grid = np.take(grid, order, axis=axis)
    return sides, grid.tolist(), trees


def crossing(
    store: Store,
    table: str,
    by: str,
    split: str,
    *,
    how: str = "rows",
    value: str | None = None,
    where: str | None = None,
) -> dict:
    """One figure for each pair of two labels as a table of cells: the 40 largest values of each label."""
    r = grouped_bars(store, table, by, split, how=how, value=value, where=where)
    lf, scope = filtered(store, table, where, names=[by, split])
    dates = lf.collect_schema()
    lf = with_parts(lf, [by, split])
    lf, scope = groups_of(store, table, lf, scope, [by, split], value if how != "rows" else None)
    column = {"rows": pl.len(), **({how: AGGREGATES[how](pl.col(value))} if how != "rows" else {})}
    df = (
        lf.group_by(a=pl.col(by), b=pl.col(split))
        .agg(**{f"figure_{k}": e for k, e in column.items()})
        .collect()
    )
    figure = f"figure_{how}"
    sides, notes, keeps = [], [], []
    for key, name in (("a", by), ("b", split)):
        sizes = df.group_by(key).agg(n=pl.col("figure_rows").sum()).sort(["n", key], descending=[True, False])
        shown = sizes.head(CELLS)
        own = has_order(shown.schema[key])  # months, hours and ages stay in their order
        shown = shown.sort(key, nulls_last=True) if own else shown
        keeps.append(own)
        labels = _every(shown[key].to_list(), _places(name, dates))
        sides.append(pl.Series(key, labels, dtype=shown.schema[key]))
        if sizes.height > CELLS:
            notes.append(
                f"Drawn are the {CELLS} largest of {sizes.height:,} values of {name}. The table has them all."
            )
    found = {(a, b): v for a, b, v in df.select("a", "b", figure).iter_rows()}
    values = [[found.get((a, b), 0 if how in ("rows", "sum") else None) for b in sides[1]] for a in sides[0]]
    trees: list[list] = [[], []]
    if all(v is not None for row in values for v in row):
        sides, values, trees = _alike(sides, values, keeps)
    names = [_names(side) for side in sides]
    known = [(v, i, j) for i, row in enumerate(values) for j, v in enumerate(row) if v is not None]
    sentence = "No pair has a value."
    if known:
        v, i, j = max(known, key=lambda cell: cell[0])
        sentence = f"The highest value is {show(v)}, for {by} = {names[0][i]} and {split} = {names[1][j]}."
    drawn = {k: r[k] for k in ("by", "split", "measure", "how", "columns", "rows", "pairs", "doubt")}
    return drawn | {
        "row_names": names[0],
        "column_names": names[1],
        "row_tree": trees[0],
        "column_tree": trees[1],
        "values": values,
        "sentence": sentence,
        "notes": notes,
        "scope": scope,
    }


def averages(
    store: Store,
    table: str,
    value: str,
    by: str,
    *,
    shows: str = "range",
    where: str | None = None,
) -> dict:
    """The average of a number for each group or period, with how sure it is or how far the rows spread.

    `shows="range"` gives the 95% range of the average: t times the standard deviation divided by the root of the number
    of rows. For yes/no columns the figure is the share of yes, with the range of Wilson. `shows="spread"` gives one
    standard deviation to each side. `by` is a column, or a date with a period such as `signup:month` or `signup:fit`.
    """
    if shows not in ("range", "spread"):
        raise PipelineError("shows must be range or spread.")
    lf, scope = filtered(store, table, where, names=[by])
    dates = lf.collect_schema()
    lf = with_parts(lf, [by])
    schema = lf.collect_schema()
    share = schema.get(value) == pl.Boolean
    if not share:
        _number(schema, value)
    elif shows == "spread":
        raise PipelineError(f"'{value}' is yes or no, so it has a share and no spread. Show the 95% range.")
    if by == value:
        raise PipelineError("Choose another column for the groups than the one with the values.")
    if by in schema:
        _label(schema, by)
    [by], notes = _fitting(lf, [by], schema)
    lf, scope = groups_of(store, table, lf, scope, [by], value)
    key = _key(by, schema)[1].alias("group")
    known = lf.filter(pl.col(value).is_not_null() if share else _finite(schema, value))
    number = pl.col("value")
    found = (
        known.select(key, value=pl.col(value).cast(pl.Float64))
        .group_by("group")
        .agg(rows=pl.len(), mean=number.mean(), sd=number.std())
        .collect(engine="streaming")
    )
    if not found.height:
        raise PipelineError(f"{value} has no values in these rows.", "empty")
    used, dated = int(found["rows"].sum()), by not in schema
    overall = float((found["mean"] * found["rows"]).sum() / used)
    period, undated = by.rpartition(":")[2], 0
    if dated:
        undated = int(found.filter(pl.col("group").is_null())["rows"].sum())
        shown, others = found.drop_nulls("group").sort("group"), found.head(0)
        if undated:
            notes.append(
                f"{_rows(undated)} without a date {'is' if undated == 1 else 'are'} not in the chart."
            )
        if not shown.height:
            raise PipelineError(f"No row has both a date and a value of {value}.", "empty")
    else:
        ranked = found.sort(["rows", "group"], descending=[True, False], nulls_last=True)
        shown, others = ranked.head(MOST_GROUPS), ranked[MOST_GROUPS:]
        ordered = has_order(schema[by]) or schema[by] == pl.Boolean
        shown = shown.sort("group" if ordered else "mean", descending=not ordered, nulls_last=True)
    names = [period_name(d, period) for d in shown["group"]] if dated else _names(shown["group"])
    groups = [
        {"name": name, "start": line["group"].isoformat() if dated else None}
        | {k: line[k] for k in ("rows", "mean", "sd")}
        | dict(zip(("low", "high"), _reach(line, share, shows), strict=True))
        for name, line in zip(names, shown.iter_rows(named=True), strict=True)
    ]
    known_groups = groups
    if places := _places(by, dates):
        at = {g["name"]: g for g in groups}
        none = {"start": None, "rows": 0, **dict.fromkeys(("mean", "sd", "low", "high"))}
        groups = [at.get(str(p), {"name": str(p)} | none) for p in places]
        groups += [g for g in known_groups if g["name"] == BLANK]
    figure = "share of yes" if share else "average"
    if shows == "range":
        kind = (
            "Wilson's range" if share else "average plus and minus t times SD divided by the root of the rows"
        )
        notes.append(
            f"The lines are 95% ranges: how sure each {figure} is, not how far the rows spread ({kind}). More rows make "
            "them shorter."
        )
    else:
        notes.append(
            "The lines are one standard deviation to each side: how far the rows spread, not how sure the average is. "
            "More rows do not make them shorter."
        )
    single = sum(g["rows"] == 1 for g in groups)
    if single and not share:
        notes.append(f"{single:,} {'group has' if single == 1 else 'groups have'} one row, so no range.")
    if shows == "range":
        from .stats import _repeated_check

        plain = by.rpartition(":")[0] if dated or by.rpartition(":")[2] in PARTS else by
        notes += [
            c["detail"]
            .replace("The test counts", "The range counts")
            .replace("the test counts", "the range counts")
            .replace("its p-value is too small", "it is too short")
            .replace("its p-value can be far too small", "it can be far too short")
            for c in _repeated_check(store, table, [value, plain], where)
        ]
    notes += unweighted(store, table, value, by)
    return {
        "value": value,
        "by": by,
        "figure": figure,
        "shows": shows,
        "timed": dated,
        "groups": groups,
        "overall": overall,
        "used": used,
        "blank": scope["total"] - used,
        "sentence": _among(_average_sentence(value, by, known_groups, share, dated), by, shown, others),
        "notes": notes,
        "scope": scope,
        "doubt": doubts(lf, [value, *([by] if not dated else [])]),
    } | _left_out(_names(others["group"]), int(others["rows"].sum()))


def _reach(line: dict, share: bool, shows: str) -> tuple[float | None, float | None]:
    """The two ends of the range of one group. A single row has none, except for a share."""
    import scipy

    n, mean, sd = line["rows"], line["mean"], line["sd"]
    if share:
        found = scipy.stats.binomtest(round(mean * n), n).proportion_ci(0.95, method="wilson")
        return float(found.low), float(found.high)
    if n < 2:
        return None, None
    reach = sd if shows == "spread" else float(scipy.stats.t.ppf(0.975, n - 1)) * sd / math.sqrt(n)
    return mean - reach, mean + reach


def _average_sentence(value: str, by: str, groups: list[dict], share: bool, dated: bool) -> str:
    def said(group: dict) -> str:
        figure = f"{group['mean']:.0%}" if share else show(group["mean"])
        return f"{figure} in {group['name']}" if dated else f"{figure} for {by} = {group['name']}"

    what = f"The share of {value}" if share else f"The average of {value}"
    if len(groups) == 1:
        return f"{what} is {said(groups[0])}."
    top, low = (pick(groups, key=lambda g: g["mean"]) for pick in (max, min))
    if top["mean"] == low["mean"]:
        return f"{what} is the same everywhere."
    return f"{what} is highest, {said(top)}, and lowest, {said(low)}."


def density(
    store: Store,
    table: str,
    x: str,
    y: str,
    *,
    form: str = "squares",
    where: str | None = None,
    within: dict | None = None,
    like: dict | None = None,
) -> dict:
    """Where most rows lie for two numbers: how many rows are in each field of a grid of at most 50 by 50.

    `within` = {"x": [low, high], "y": [low, high]} makes a finer grid of a part. Only fields with rows are listed.
    With `form="hexagons"` the fields are hexagons, listed by their middle, and `field` has their width and height.
    `like` is such a grid of more rows, whose fields are used again.
    """
    if form not in ("squares", "hexagons"):
        raise PipelineError("form must be squares or hexagons.")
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
    shared = {"x": x, "y": y, "form": form, "used": n, "scope": scope, "doubt": doubts(lf, [x, y])}
    shared["usable"] = used = usable if usable is not None else n
    shared["blank"] = scope["total"] - used
    if form == "hexagons":
        return shared | _hexagons(rows, n, ends, (x, y), like)
    edges = {}
    for axis, column, (low, high) in (("x", x, ends[:2]), ("y", y, ends[2:])):
        whole = _whole(schema, column)
        if like:
            edges[axis] = np.array(like[f"{axis}_edges"])
            continue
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
    return shared | {
        "x_edges": edges["x"].tolist(),
        "y_edges": edges["y"].tolist(),
        "cells": [list(row) for row in cells.select("i", "j", "n").iter_rows()],
        "most": fullest["n"],
        "sentence": f"Half of the rows lie in {half:,} of the {fields:,} fields. The fullest one has "
        f"{_rows(fullest['n'])}: {x} {spans[0]} and {y} {spans[1]}.",
        "notes": [
            "The strength of the colour follows the logarithm of the number of rows. Empty fields stay empty."
        ],
    }


def _hexagons(
    rows: pl.LazyFrame, n: int, ends: list[float], names: tuple[str, str], like: dict | None
) -> dict:
    """Each row goes to the nearest middle of two grids of points that lie half a step apart: that makes hexagons."""
    steps, middles = [], []
    for (low, high), across in zip((ends[:2], ends[2:]), HEXAGONS, strict=True):
        steps.append((high - low) / across or abs(low) * 0.1 or 1.0)
        middles.append(low if high > low else low - steps[-1])
    if like:  # the middle of any hexagon begins the same grid
        steps, middles = like["field"], like["cells"][0][:2]
    a, b = ((pl.col(c) - start) / step for c, start, step in zip("xy", middles, steps, strict=True))
    i, j, halfway_i, halfway_j = a.round(), b.round(), a.floor() + 0.5, b.floor() + 0.5
    nearer = (a - i) ** 2 + 3 * (b - j) ** 2 < (a - halfway_i) ** 2 + 3 * (b - halfway_j) ** 2
    cells = (
        rows.select(
            i=pl.when(nearer).then(i).otherwise(halfway_i), j=pl.when(nearer).then(j).otherwise(halfway_j)
        )
        .group_by("i", "j")
        .agg(n=pl.len())
        .collect(engine="streaming")
        .sort("j", "i")
        .select(x=pl.col("i") * steps[0] + middles[0], y=pl.col("j") * steps[1] + middles[1], n="n")
    )
    half = int((cells["n"].sort(descending=True).cum_sum() < n / 2).sum()) + 1
    x, y, most = cells.row(int(cells["n"].arg_max()))
    edge = steps[0] / 2, steps[1] / 3
    return {
        "x_edges": [cells["x"].min() - edge[0], cells["x"].max() + edge[0]],
        "y_edges": [cells["y"].min() - edge[1], cells["y"].max() + edge[1]],
        "cells": [list(row) for row in cells.iter_rows()],
        "field": steps,
        "most": most,
        "sentence": f"Half of the rows lie in {half:,} of the {cells.height:,} hexagons that hold any. The fullest one "
        f"has {_rows(most)}, around {names[0]} {show(x)} and {names[1]} {show(y)}.",
        "notes": [
            "The strength of the colour follows the logarithm of the number of rows. Empty fields stay empty."
        ],
    }
