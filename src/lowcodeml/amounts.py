"""The numbers behind charts of amounts: areas, slopes, two values with their distance, leaning answers, bubbles, a
calendar, a treemap and a pie. Every chart counts all rows here, apart from bubbles, which are single rows."""

from __future__ import annotations

import datetime
import re
from typing import Any

import numpy as np
import polars as pl

from . import charts, codes, explore
from . import data as tables
from .charts import REST, SMALL
from .portable import ROW, PipelineError
from .project import Store
from .stats import show

SLOPES = 10  # lines that can still be told apart by their names
PAIRS = 40  # lines of a chart with a dot or two on each
CHOICES = 500  # labels that are offered for the two dots
ANSWERS = 7  # on a scale from one side to the other
BUBBLES, NAMED = 200, 30
YEARS = 8
SLICES = 5  # shares of a pie with a name of their own, and one for all others
PARTS, UPPER = 60, 3  # fields of a treemap, and the groups that get a colour of their own
TINY = 0.005  # a part of less than this share is too small to see
SAID = {"rows": "number of rows", "sum": "total", "mean": "average", "median": "median", "min": "lowest value",
        "max": "highest value", "unique": "number of different values"}  # fmt: skip

# The words of common scales, from one side to the other. The first that fits a label counts.
_SCALE = [
    (r"^(very|strongly|completely|extremely) (un|dis|bad|poor|low|unlikely|negative)|^never$|^(terrible|awful)$|^much worse", 0),
    (r"^(somewhat |rather |slightly )(un|dis|bad|poor|low|negative)|^rarely$|^(a little |slightly )worse", 2),
    (r"^(un(?!decided|sure|known)|dis|bad|poor|low|negative|worse|no$|against)", 1),
    (r"neutral|neither|undecided|unsure|^(medium|moderate|sometimes|average|same|ok|okay|maybe|fair|no change)$", 3),
    (r"^(somewhat |rather |slightly |a little )", 4),
    (r"^(very|strongly|completely|extremely) |^always$|^(excellent|perfect)$|^much better", 6),
    (r"^(agree|satisfied|good|high|likely|positive|better|often|yes|for)\b", 5),
]  # fmt: skip


def _figure(schema: pl.Schema, how: str, value: str | None) -> tuple[pl.Expr, str]:
    """What is computed for each group, and its name."""
    if how not in explore.AGGREGATES:
        raise PipelineError(f"Unknown summary '{how}'. Use one of: {', '.join(explore.AGGREGATES)}.")
    if how == "rows":
        return pl.len().cast(pl.Float64), "rows"
    if value not in schema:
        raise PipelineError("Choose a column to summarize.", "column_missing")
    if how != "unique" and not (schema[value].is_numeric() or schema[value] == pl.Boolean):
        raise PipelineError(f"'{value}' is not a number, so its {how} cannot be drawn.")
    return explore.AGGREGATES[how](pl.col(value)).cast(pl.Float64), f"{how} of {value}"


def _called(how: str, value: str | None) -> str:
    return SAID[how] if how == "rows" else f"{SAID[how]} of {value}"


def _parts_only(how: str, what: str) -> None:
    if how not in ("rows", "sum"):
        raise PipelineError(
            f"{what} shows parts of a whole, so it needs the number of rows or a total. Averages do not add up."
        )


def _above_zero(figures: pl.Series, value: str | None, what: str) -> None:
    if (figures < 0).any():
        raise PipelineError(f"Some values of {value} are below zero, so {what} cannot show them. Use bars.")


def _dated(lf: pl.LazyFrame, across: str) -> tuple[str, str, pl.Expr, list[str]]:
    """A date with its period, both apart, how to compute it, and what to say about it."""
    schema = lf.collect_schema()
    if across in schema and schema[across].is_temporal():
        across += ":fit"
    [across], notes = explore._fitting(lf, [across], schema)
    _column, _, period = across.rpartition(":")
    if across in schema or period not in explore.PERIODS:
        raise PipelineError(f"'{across}' is not a date with a period, such as signup:month.")
    return across, period, explore._key(across, schema)[1], notes


def _all_places(first: datetime.date, last: datetime.date, period: str) -> list[datetime.date]:
    places = [first]
    while places[-1] < last:
        places.append(explore._next(places[-1], period))
    return places


def area(
    store: Store,
    table: str,
    across: str,
    split: str | None = None,
    *,
    how: str = "rows",
    value: str | None = None,
    share: bool = False,
    where: str | None = None,
) -> dict:
    """What makes up a total over time: the three largest groups of `split` and all others, on top of each other.
    With `share` every period is 100%."""
    _parts_only(how, "An area chart")
    if share and not split:
        raise PipelineError("Shares need a column for the parts. Choose one under Colour.")
    lf, scope = explore.filtered(store, table, where, names=[split])
    dates = lf.collect_schema()
    across, period, start, notes = _dated(lf, across)
    lf = explore.with_parts(lf, [split])
    schema = lf.collect_schema()
    figure, measure = _figure(schema, how, value)
    if split:
        charts._label(schema, split)
    lf, scope = explore.groups_of(store, table, lf, scope, [across, split], value if how != "rows" else None)
    part = pl.col(split) if split else pl.lit("All rows")
    df = (
        lf.group_by(a=start, b=part)
        .agg(figure.alias("figure"), pl.len().alias("rows"))
        .collect(engine="streaming")
    )
    undated = int(df.filter(pl.col("a").is_null())["rows"].sum())
    df = df.drop_nulls("a")
    if not df.height:
        raise PipelineError(f"{across.rpartition(':')[0]} has no dates in these rows.", "empty")
    _above_zero(df["figure"], value, "an area chart")
    kept, names, others = charts._series(df.group_by("b").agg(n=pl.col("figure").sum()), "b")
    order = pl.DataFrame({"b": kept, "part": range(len(names))}, schema_overrides={"part": pl.Int64})
    cells = (
        df.join(order, on="b", how="left", nulls_equal=True)
        .with_columns(pl.col("part").fill_null(len(names)))
        .group_by("a", "part")
        .agg(pl.col("figure", "rows").sum())
    )
    places = _all_places(df["a"].min(), df["a"].max(), period)
    at = {day: i for i, day in enumerate(places)}
    series = [{"name": n, "values": [0.0] * len(places)} for n in [*names, *([REST] if others else [])]]
    for day, i, amount, _ in cells.select("a", "part", "figure", "rows").iter_rows():
        series[i]["values"][at[day]] = amount or 0.0
    total = float(df["figure"].sum())
    spans = explore._spans(lf, across.rpartition(":")[0], period)
    ends = explore.unfinished_ends(spans, period)
    notes += [text] if (text := explore._ends_words(ends, period, spans)) else []
    if undated:
        notes.append(
            f"{charts._rows(undated)} without a date {'is' if undated == 1 else 'are'} not in the chart."
        )
    if len(others) > 1:
        notes.append(f"{REST} are {len(others):,} values of {split}. The table has each of them.")
    whole = "all rows" if how == "rows" else f"the {_called(how, value)}"
    if split and total:
        sums = [(sum(s["values"]), s["name"]) for s in series if s["name"] != REST]
        most, name = max(sums, key=lambda s: s[0])
        sentence = f"{split} = {name} makes up {most / total:.0%} of {whole}."
    else:
        best = max(range(len(places)), key=lambda i: series[0]["values"][i])
        top = show(series[0]["values"][best])
        sentence = (
            f"The {_called(how, value)} is highest for {explore.period_name(places[best], period)} ({top})."
        )
    named = {across: pl.col("a").cast(pl.String)} | ({split: pl.col("b")} if split else {})
    rows = df.sort(["a", "b"], nulls_last=True).select(
        **named, **{measure: "figure"}, **({"n": "rows"} if how != "rows" else {})
    )
    return {
        "by": across,
        "split": split,
        "how": how,
        "measure": measure,
        "share": share,
        "places": [str(p) for p in places],
        "series": series,
        "rest": bool(others),
        "unfinished": list(ends),
        "columns": rows.columns,
        "rows": tables.json_rows(rows.head(explore.MAX_PLACES)),
        "pairs": rows.height,
        "sentence": sentence,
        "notes": notes,
        "scope": scope,
        "doubt": explore.doubts(lf, [c for c in (split, value) if c and c in dates]),
    }


def slope(
    store: Store,
    table: str,
    across: str,
    split: str,
    *,
    how: str = "rows",
    value: str | None = None,
    where: str | None = None,
) -> dict:
    """Who rose and who fell between the first and the last whole period of a date, one line per label."""
    lf, scope = explore.filtered(store, table, where, names=[split])
    across, period, start, notes = _dated(lf, across)
    lf = explore.with_parts(lf, [split])
    schema = lf.collect_schema()
    charts._label(schema, split)
    figure, measure = _figure(schema, how, value)
    column = across.rpartition(":")[0]
    lf, scope = explore.groups_of(store, table, lf, scope, [across, split], value if how != "rows" else None)
    spans = explore._spans(lf, column, period)
    ends = explore.unfinished_ends(spans, period)
    whole = [
        s[0]
        for i, s in enumerate(spans)
        if not ((i == 0 and "first" in ends) or (i == len(spans) - 1 and "last" in ends))
    ]
    if len(whole) < 2:
        raise PipelineError(
            f"A slope chart compares two whole periods, and {column} has {len(whole)} by {period}. Choose a shorter one."
        )
    days = [whole[0], whole[-1]]
    if ends:
        notes.append("Periods at the ends that are not complete are left out.")
    df = (
        lf.group_by(a=start, b=pl.col(split))
        .agg(figure.alias("figure"), pl.len().alias("rows"))
        .filter(pl.col("a").is_in(days))
        .collect(engine="streaming")
    )
    found = {(b, a): (f, n) for a, b, f, n in df.select("a", "b", "figure", "rows").iter_rows()}
    sizes = (
        df.group_by("b")
        .agg(n=pl.col("rows").sum())
        .sort(["n", "b"], descending=[True, False], nulls_last=True)
    )
    lines, missing = [], []
    for label, name in zip(sizes["b"], charts._names(sizes["b"]), strict=True):
        one = [found.get((label, day), (None, 0)) for day in days]
        if how == "rows":  # no rows in a period is a zero, and no average
            one = [(f or 0.0, n) for f, n in one]
        if any(f is None for f, _ in one):
            missing.append(name)
        else:
            lines.append({"name": name, "values": [f for f, _ in one], "rows": [n for _, n in one]})
    if not lines:
        raise PipelineError(f"No value of {split} has rows in both periods.", "empty")
    shown = lines[:SLOPES]
    first, last = (explore.period_name(d, period) for d in days)
    if len(lines) > SLOPES:
        notes.append(
            f"Drawn are the {SLOPES} largest of {len(lines)} values of {split}. The table has them all."
        )
    if missing:
        some = ", ".join(missing[:12]) + (f" and {len(missing) - 12:,} more" if len(missing) > 12 else "")
        notes.append(f"Without a value in one of the two periods: {some}.")
    if thin := [one["name"] for one in shown if min(one["rows"]) < SMALL]:
        notes.append(f"Very few rows at one end: {', '.join(thin)}.")
    most = max(shown, key=lambda one: abs(one["values"][1] - one["values"][0]))
    a, b = most["values"]
    moved = "stays at" if a == b else "rises from" if b > a else "falls from"
    figures = show(a) if a == b else f"{show(a)} to {show(b)}"
    return {
        "by": across,
        "split": split,
        "how": how,
        "measure": measure,
        "ends": [first, last],
        "lines": shown,
        "rows": lines,
        "sentence": f"Largest change from {first} to {last}: {split} = {most['name']} {moved} {figures}.",
        "notes": notes,
        "scope": scope,
        "doubt": explore.doubts(lf, [c for c in (split, value) if c and c in schema]),
    }


def gaps(
    store: Store,
    table: str,
    by: str,
    *,
    split: str | None = None,
    also: str | None = None,
    how: str = "mean",
    value: str | None = None,
    one: bool = False,
    dots: list | None = None,
    where: str | None = None,
) -> dict:
    """One or two values for each label, as dots. Two values come from two groups of `split`, the `dots` or else the two
    largest, or from two numbers, `value` and `also`. With `one` there is a single dot, and a line from zero to it."""
    lf, scope = explore.filtered(store, table, where, names=[by, split])
    dates = lf.collect_schema()
    lf = explore.with_parts(lf, [by, split])
    schema = lf.collect_schema()
    charts._label(schema, by)
    figure, measure = _figure(schema, how, value)
    notes: list[str] = []
    choices: list[str] = []
    for number in dict.fromkeys([value if how != "rows" else None, also]):
        lf, scope = explore.groups_of(store, table, lf, scope, [by, None if also else split], number)
    if one:
        df = (
            lf.group_by(a=pl.col(by))
            .agg(figure.alias("f0"), pl.len().alias("n0"))
            .collect(engine="streaming")
        )
        ends = [_called(how, value)]
    elif also:
        other, _ = _figure(schema, how, also)
        counted = [pl.col(c).count().alias(n) for c, n in ((value, "n0"), (also, "n1"))]
        df = lf.group_by(a=pl.col(by)).agg(figure.alias("f0"), other.alias("f1"), *counted)
        df, ends = df.collect(engine="streaming"), [value, also]
        measure = f"{SAID[how]} of {value} and {also}"
    elif split:
        charts._label(schema, split)
        sizes = lf.group_by(pl.col(split)).agg(n=pl.len()).drop_nulls(split).collect(engine="streaming")
        ranks = sizes.sort(["n", split], descending=[True, False])
        known = dict(zip(charts._names(ranks[split]), ranks[split], strict=True))
        if dots:
            two = _chosen(store, table, by, split, dots, known, value if how != "rows" else None)
            if absent := [name for name in two if name not in known]:
                notes.append(f"No row has {split} = {' or '.join(absent)} here.")
        elif sizes.height < 2:
            raise PipelineError(f"{split} needs two values for a distance, and has {sizes.height}.")
        else:
            two = charts._names(ranks.head(2)[split].sort())
            if sizes.height > 2:
                both = " and ".join(two)
                notes.append(f"Compared are the two largest of {sizes.height:,} values of {split}: {both}.")
        choices = list(dict.fromkeys([*two, *list(known)[:CHOICES]]))
        never = pl.col(split).is_null() & pl.col(split).is_not_null()
        masks = [pl.col(split) == known[name] if name in known else never for name in two]
        cells = [
            piece
            for i, mask in enumerate(masks)
            for piece in (
                figure_of(schema, how, value, mask).alias(f"f{i}"),
                mask.sum().alias(f"n{i}"),
            )
        ]
        df = lf.group_by(a=pl.col(by)).agg(cells).collect(engine="streaming")
        ends = [f"{split} = {name}" for name in two]
    else:
        raise PipelineError(
            "Choose what the two dots are: a label with two values under Colour, or a second number."
        )
    count = 1 if one else 2
    df = df.with_columns(size=pl.sum_horizontal([f"n{i}" for i in range(count)]))
    ranked = df.sort(["size", "a"], descending=[True, False], nulls_last=True).head(PAIRS)
    if df.height > PAIRS:
        notes.append(
            f"Drawn are the {PAIRS} largest of {df.height:,} values of {by}. The table has them all."
        )
    if explore.has_order(schema[by]):
        ranked = ranked.sort("a", nulls_last=True)
        places = charts._places(by, dates)
    else:
        ranked = ranked.sort(f"f{count - 1}", descending=True, nulls_last=True)
        places = None

    def lines(frame: pl.DataFrame) -> list[dict]:
        out = []
        for row, name in zip(frame.iter_rows(named=True), charts._names(frame["a"]), strict=True):
            values, rows = [row[f"f{i}"] for i in range(count)], [row[f"n{i}"] for i in range(count)]
            if how != "rows":
                values = [v if n else None for v, n in zip(values, rows, strict=True)]
            out.append({"name": name, "values": values, "n": rows})
        return out

    groups = lines(ranked)
    if places:
        known = {g["name"]: g for g in groups}
        none = {"values": [None] * count, "n": [0] * count}
        groups = [known.pop(str(p), {"name": str(p), **none}) for p in places] + list(known.values())
    full = [g for g in groups if all(v is not None for v in g["values"])]
    sure = [g for g in full if min(g["n"]) >= SMALL] or full
    among = f"Among groups with at least {SMALL} rows: " if len(sure) < len(full) else ""
    if not full:
        sentence = "No group has a value at both ends." if count == 2 else "No group has a value."
    elif one:
        top, low = (f(sure, key=lambda g: g["values"][0]) for f in (max, min))
        sentence = (
            f"{among}The {ends[0]} is highest for {by} = {top['name']} ({show(top['values'][0])}) and lowest for "
            f"{by} = {low['name']} ({show(low['values'][0])})."
        )
    else:
        most = max(sure, key=lambda g: abs(g["values"][1] - g["values"][0]))
        a, b = most["values"]
        sentence = f"{among}Largest gap: {by} = {most['name']}, {show(min(a, b))} to {show(max(a, b))}."
    if thin := [g["name"] for g in full if min(g["n"]) < SMALL]:
        notes.append(
            f"Fewer than {SMALL} rows: {', '.join(thin[:12])}{' and more' if len(thin) > 12 else ''}."
        )
    return {
        "by": by,
        "split": split,
        "also": also,
        "how": how,
        "measure": measure,
        "ends": ends,
        "choices": choices,
        "groups": groups,
        "rows": lines(df.sort("a", nulls_last=True)),
        "sentence": sentence,
        "notes": notes,
        "scope": scope,
        "doubt": explore.doubts(lf, [c for c in (by, split, value if how != "rows" else None, also) if c]),
    }


def _chosen(
    store: Store, table: str, by: str, split: str, dots: list, known: dict, value: str | None
) -> list[str]:
    """The names of the two groups that somebody chose. One that only a filter took away keeps its dot, without a
    value, so that a chart on a dashboard does not break."""
    now = [codes.name_now(store, table, split, name) for name in dots]
    if all(name in known for name in now):
        return now
    lf, scope = explore.filtered(store, table, names=[by, split])
    lf = explore.with_parts(lf, [by, split])
    lf, _ = explore.groups_of(store, table, lf, scope, [by, split], value)
    there = charts._names(lf.select(pl.col(split).drop_nulls().unique()).collect(engine="streaming")[split])
    if gone := next((name for name in now if name not in there), None):
        some = ", ".join(sorted(there)[:12]) + (" and more" if len(there) > 12 else "")
        raise PipelineError(f"{split} has no value '{gone}'. It has: {some}.")
    return now


def figure_of(schema: pl.Schema, how: str, value: str | None, mask: pl.Expr) -> pl.Expr:
    """The figure of only those rows of a group that `mask` picks."""
    if how == "rows":
        return mask.sum().cast(pl.Float64)
    _figure(schema, how, value)
    return explore.AGGREGATES[how](pl.col(value).filter(mask)).cast(pl.Float64)


def _on_scale(names: list[str]) -> list[str] | None:
    """These answers from one side to the other, or None when their words do not say it."""
    places = {}
    for name in names:
        plain = re.sub(r"[_\s]+", " ", name.strip().lower())
        place = next((at for words, at in _SCALE if re.search(words, plain)), None)
        if place is None:
            return None
        places[name] = place
    return sorted(names, key=places.__getitem__) if len(set(places.values())) == len(names) else None


def lean(
    store: Store,
    table: str,
    by: str,
    answers: str,
    *,
    how: str = "rows",
    value: str | None = None,
    middle: str | None = None,
    where: str | None = None,
) -> dict:
    """How answers on a scale lean: the share of each answer, to the left and to the right of the middle one. `middle`
    names the answer that stands in the middle, else the one that was chosen for the column. A scale with an even number of answers has none, unless you name one."""
    _parts_only(how, "A chart of answers")
    lf, scope = explore.filtered(store, table, where, names=[by, answers])
    dates = lf.collect_schema()
    lf = explore.with_parts(lf, [by, answers])
    schema = lf.collect_schema()
    charts._label(schema, by), charts._label(schema, answers)
    if by == answers:
        raise PipelineError("Choose two different columns.")
    figure, measure = _figure(schema, how, value)
    lf, scope = explore.groups_of(store, table, lf, scope, [by, answers], value if how != "rows" else None)
    known = pl.col(answers).is_not_null()
    df = (
        lf.filter(known)
        .group_by(a=pl.col(by), b=pl.col(answers))
        .agg(figure.alias("figure"), pl.len().alias("rows"))
        .collect(engine="streaming")
    )
    blank = scope["total"] - int(df["rows"].sum())
    _above_zero(df["figure"], value, "a chart of answers")
    values = df["b"].unique().sort()
    if not 2 <= len(values) <= ANSWERS:
        raise PipelineError(
            f"{answers} has {len(values):,} different values. A chart of answers needs a scale of 2 to {ANSWERS}, such "
            "as unhappy, neutral and happy."
        )
    names, notes = charts._names(values), []
    if not explore.has_order(schema[answers]) and schema[answers] != pl.Boolean:
        order = _on_scale(names)
        if order is None:
            notes.append(
                f"The answers stand in the order of their names, because the words of {answers} do not say another one."
            )
        names = order or names
    if middle in (None, ""):
        entry = codes.codes_of(store, table).get(answers, {})
        chosen = codes.name_of(entry, entry["middle"]) if "middle" in entry else None
        inside = names[1:-1]  # rows left out by a filter can put it at the end
        middle = chosen if chosen in inside else names[len(names) // 2] if len(names) % 2 else None
    elif middle not in names:
        raise PipelineError(f"{answers} has no value '{middle}'. It has: {', '.join(names)}.")
    if middle in (names[0], names[-1]):
        raise PipelineError("The middle needs an answer on each side of it.")
    found = {}
    for a, f, n, b in zip(df["a"], df["figure"], df["rows"], charts._names(df["b"]), strict=True):
        found[a, b] = (f or 0.0, n)
    sizes = (
        df.group_by("a")
        .agg(n=pl.col("rows").sum())
        .sort(["n", "a"], descending=[True, False], nulls_last=True)
    )
    shown = sizes.head(charts.MOST_GROUPS)
    if sizes.height > shown.height:
        notes.append(
            f"The chart shows the {shown.height} largest of {sizes.height:,} values of {by}. The table has them all."
        )
    if explore.has_order(schema[by]):
        shown = shown.sort("a", nulls_last=True)
    half = names.index(middle) if middle else len(names) / 2
    groups = []
    for a, name in zip(shown["a"], charts._names(shown["a"]), strict=True):
        cells = [found.get((a, n), (0.0, 0)) for n in names]
        total = sum(f for f, _ in cells)
        parts = [f / total if total else 0.0 for f, _ in cells]
        left = sum(p for i, p in enumerate(parts) if i < half and names[i] != middle)
        right = sum(p for i, p in enumerate(parts) if i >= half and names[i] != middle)
        groups.append(
            {
                "name": name,
                "shares": parts,
                "rows": [n for _, n in cells],
                "total": total,
                "left": left,
                "right": right,
            }
        )
    if not explore.has_order(schema[by]) and not charts._places(by, dates):
        groups.sort(key=lambda g: g["left"] - g["right"])
    sure = [g for g in groups if sum(g["rows"]) >= SMALL] or groups
    among = f"Among groups with at least {SMALL} rows: " if len(sure) < len(groups) else ""
    most = max(sure, key=lambda g: abs(g["right"] - g["left"]))
    side = names[-1] if most["right"] >= most["left"] else names[0]
    share = max(most["right"], most["left"])
    if blank:
        notes.append(f"{charts._rows(blank)} without an answer {'is' if blank == 1 else 'are'} left out.")
    rows = df.sort(["a", "b"], nulls_last=True).select(
        **{by: "a", answers: "b", measure: "figure"}, **({"n": "rows"} if how != "rows" else {})
    )
    return {
        "by": by,
        "split": answers,
        "how": how,
        "measure": measure,
        "answers": names,
        "middle": middle,
        "groups": groups,
        "columns": rows.columns,
        "rows": tables.json_rows(rows.head(20_000)),
        "pairs": rows.height,
        "sentence": f"{among}{by} = {most['name']} leans most: {share:.0%} are on the side of {answers} = {side}.",
        "notes": notes,
        "scope": scope,
        "doubt": explore.doubts(lf, [by, answers]),
    }


def bubbles(
    store: Store,
    table: str,
    x: str,
    y: str,
    size: str | None,
    *,
    colour: str | None = None,
    where: str | None = None,
) -> dict:
    """Three numbers of each row: two for its place and one for the area of its circle."""
    lf, scope = explore.filtered(store, table, where, names=[colour])
    schema = lf.collect_schema()
    if not size:
        raise PipelineError("Bubbles need a third number, for their size. Choose one under Size.")
    for c in (x, y, size):
        charts._number(schema, c)
    if len({x, y, size}) < 3:
        raise PipelineError("Choose three different numbers.")
    if colour:
        charts._label(schema, colour)
    full = pl.all_horizontal(charts._finite(schema, c) for c in (x, y, size))
    lf = lf.filter(full).select([x, y, size, *([colour] if colour else [])])
    many, lowest = lf.select(pl.len().alias("n"), pl.col(size).min().alias("low")).collect().row(0)
    if not many:
        raise PipelineError("No row has all three numbers.", "empty")
    if lowest < 0:
        raise PipelineError(
            f"Some values of {size} are below zero, and a circle has no negative area. Choose another number."
        )
    df = lf.collect()
    link = df.select(pl.corr(x, y, method="spearman")).item() if many > 2 else None
    notes = []
    if many > BUBBLES:
        df = df.sample(BUBBLES, seed=0)
        notes.append(f"Drawn are {BUBBLES} of {many:,} rows, chosen at random. Points show more of them.")
    each = bool(colour) and df.height <= NAMED and df[colour].drop_nulls().n_unique() == df.height
    if link is None or link != link:
        sentence = "Too few rows to say how the numbers go together."
    elif abs(link) < 0.1:
        sentence = f"{y} neither rises nor falls steadily with {x} (rank correlation {link:.2f})."
    else:
        sentence = (
            f"{y} tends to {'rise' if link > 0 else 'fall'} as {x} rises (rank correlation {link:.2f})."
        )
    return {
        "x": x,
        "y": y,
        "size": size,
        "colour": colour,
        "named": each,
        "points": tables.json_rows(df.sort(size, descending=True)),
        "usable": many,
        "blank": scope["total"] - many,
        "sentence": sentence,
        "notes": notes,
        "scope": scope,
        "doubt": explore.doubts(lf, [x, y, size, *([colour] if colour else [])]),
    }


def calendar(
    store: Store,
    table: str,
    column: str,
    *,
    how: str = "rows",
    value: str | None = None,
    week: str = "monday",
    where: str | None = None,
) -> dict:
    """One figure for each day, for up to eight years. A day without rows has no figure, which is not a zero."""
    if week not in ("monday", "sunday"):
        raise PipelineError("week must be monday or sunday.")
    lf, scope = explore.filtered(store, table, where)
    schema = lf.collect_schema()
    column = column if column in schema else column.rpartition(":")[0]
    if column not in schema or not schema[column].is_temporal():
        raise PipelineError(f"'{column}' is not a date, so it has no calendar.")
    figure, measure = _figure(schema, how, value)
    lf, scope = explore.groups_of(
        store, table, lf, scope, [f"{column}:day"], value if how != "rows" else None
    )
    df = (
        lf.group_by(day=pl.col(column).cast(pl.Date))
        .agg(figure.alias("figure"), pl.len().alias("rows"))
        .collect(engine="streaming")
        .sort("day")
    )
    undated = int(df.filter(pl.col("day").is_null())["rows"].sum())
    df = df.drop_nulls("day")
    if not df.height:
        raise PipelineError(f"{column} has no dates in these rows.", "empty")
    notes, first, last = [], df["day"].min(), df["day"].max()
    if last.year - first.year >= YEARS:
        df = df.filter(pl.col("day").dt.year() > last.year - YEARS)
        notes.append(f"Drawn are the last {YEARS} years. The table begins in {first.year}.")
        first = df["day"].min()
    if undated:
        notes.append(
            f"{charts._rows(undated)} without a date {'is' if undated == 1 else 'are'} not in the chart."
        )
    empty = (last - first).days + 1 - df.height
    if empty:
        notes.append(
            f"{empty:,} day{' has' if empty == 1 else 's have'} no rows between the first and the last one."
        )
    known = df.filter(pl.col("figure").is_finite())
    if known.height:
        best = known.sort("figure", descending=True).row(0, named=True)
        weekday = explore.WEEKDAYS[best["day"].weekday()]
        sentence = f"Highest {_called(how, value)}: {weekday}, {best['day']} ({show(best['figure'])})."
    else:
        sentence = "No day has a value."
    return {
        "column": column,
        "how": how,
        "measure": measure,
        "week": week,
        "days": [[str(d), v, n] for d, v, n in df.select("day", "figure", "rows").iter_rows()],
        "sentence": sentence,
        "notes": notes,
        "scope": scope,
        "doubt": explore.doubts(lf, [value]) if how != "rows" and value else None,
    }


def treemap(
    store: Store,
    table: str,
    by: str,
    split: str | None = None,
    *,
    how: str = "rows",
    value: str | None = None,
    where: str | None = None,
    called: str = "treemap",
    most: int = PARTS,
) -> dict:
    """Which parts are large: a field for each value of `by`, or for each value of `split` inside those of `by`."""
    _parts_only(how, f"A {called}")
    lf, scope = explore.filtered(store, table, where, names=[by, split])
    lf = explore.with_parts(lf, [by, split])
    schema = lf.collect_schema()
    charts._label(schema, by)
    if split:
        charts._label(schema, split)
    figure, measure = _figure(schema, how, value)
    lf, scope = explore.groups_of(store, table, lf, scope, [by, split], value if how != "rows" else None)
    keys = {"a": pl.col(by)} | ({"b": pl.col(split)} if split else {})
    df = lf.group_by(**keys).agg(figure.alias("figure"), pl.len().alias("rows")).collect(engine="streaming")
    _above_zero(df["figure"], value, f"a {called}")
    df = df.with_columns(pl.col("figure").fill_null(0.0)).sort(
        ["figure", *keys], descending=[True, *[False] * len(keys)], nulls_last=True
    )
    total = float(df["figure"].sum())
    if not total:
        raise PipelineError(f"All values of {value} are zero, so there are no parts to show.", "empty")
    sums = (
        df.group_by("a")
        .agg(pl.col("figure").sum())
        .sort(["figure", "a"], descending=[True, False], nulls_last=True)
    )
    upper = dict(zip(sums["a"], charts._names(sums["a"]), strict=True))
    fits = df.head(most - (min(len(upper), UPPER + 1) if split else 1)).filter(
        pl.col("figure") >= TINY * total
    )
    if df.height == fits.height + 1:  # one part alone keeps its name
        fits = df
    # Two levels: the three largest groups of the upper one have a colour, and the others share the fourth.
    tops = [*sums["a"].head(UPPER)] if split else []
    fields: list[dict[str, Any]] = []
    names = charts._names(fits["b" if split else "a"])
    for row, name in zip(fits.iter_rows(named=True), names, strict=True):
        top = tops.index(row["a"]) if row["a"] in tops else UPPER
        one = {"name": name, "value": row["figure"], "rows": row["rows"], "group": top if split else 0}
        fields.append(one | ({"upper": upper[row["a"]]} if split else {}))
    if not split and not fits.height:
        raise PipelineError(
            f"No value of {by} makes up {TINY:.1%} or more, so all {df.height:,} would be one field. "
            "A bar chart shows the largest of them, and its table has the others."
        )
    small = df[fits.height :] if fits.height < df.height else df.clear()
    if small.height:
        place = pl.Series(
            [tops.index(a) if a in tops else UPPER for a in small["a"]] if split else [0] * small.height
        )
        for (group,), own in small.with_columns(group=place).group_by("group", maintain_order=True):
            one = {
                "name": f"{own.height:,} more",
                "value": own["figure"].sum(),
                "rows": int(own["rows"].sum()),
            }
            fields.append(
                one
                | {"group": group, "more": own.height}
                | ({"upper": upper[tops[group]] if group < len(tops) else REST} if split else {})
            )
    whole = "all rows" if how == "rows" else f"the {_called(how, value)}"
    name, most = charts._names(sums["a"].head(1))[0], sums["figure"][0]
    share = f"{most / total:.0%}" if most >= 0.01 * total else f"{most / total:.1%}"
    rows = df.select(
        **{by: "a"},
        **({split: "b"} if split else {}),
        **{measure: "figure"},
        **({"n": "rows"} if how != "rows" else {}),
    )
    return {
        "by": by,
        "split": split,
        "how": how,
        "measure": measure,
        "total": total,
        "groups": [upper[a] for a in tops] + ([REST] if len(upper) > UPPER else []) if split else [],
        "fields": fields,
        "columns": rows.columns,
        "rows": tables.json_rows(rows.head(20_000)),
        "pairs": rows.height,
        "sentence": f"{by} = {name} makes up {share} of {whole}.",
        "notes": [f"{small.height:,} small parts are drawn together. The table has each of them."]
        if small.height
        else [],
        "scope": scope,
        "doubt": explore.doubts(lf, [c for c in (by, split, value if how != "rows" else None) if c]),
    }


def pie(store: Store, table: str, by: str, *, ring: bool = False, **figure: Any) -> dict:
    """The largest shares of a whole and all others together, the largest first. With `ring`, the total stands inside."""
    called = "doughnut chart" if ring else "pie chart"
    r = treemap(store, table, by, called=called, most=SLICES + 1, **figure)
    notes = ["Small differences are easier to see in a bar chart."]
    if more := r["fields"][-1].get("more"):
        r["fields"][-1]["name"] = REST
        notes.append(f"“{REST}” are {more:,} smaller shares. The table has each of them.")
    return r | {"notes": notes}


def matrix(store: Store, table: str, columns: list[str] | None = None, *, where: str | None = None) -> dict:
    """Every pair of three to five numbers: some rows as points, how each is spread, and how strongly pairs go
    together by rank."""
    lf, scope = explore.filtered(store, table, where)
    schema = lf.collect_schema()
    roles = store.table_entry(table)["roles"]
    if columns is None:
        plain = [
            c for c in schema if c != ROW and schema[c].is_numeric() and roles.get(c) not in ("id", "ignore")
        ]
        columns = [c for c in plain if not tables.names_rows(c)][:4]
    columns = list(dict.fromkeys(columns))
    for c in columns:
        charts._number(schema, c)
    if not 3 <= len(columns) <= 5:
        raise PipelineError(
            f"A scatter matrix needs 3 to 5 numbers, and has {len(columns)}. Two numbers make a chart of points."
        )
    df = lf.select(pl.when(charts._finite(schema, c)).then(pl.col(c)).alias(c) for c in columns).collect(
        engine="streaming"
    )
    full = df.with_row_index("row").drop_nulls()
    if not full.height:
        raise PipelineError("No row has all of these numbers.", "empty")
    drawn = full.sample(BUBBLES, seed=0).sort("row") if full.height > BUBBLES else full
    spread = []
    for c in columns:
        values = df[c].drop_nulls()
        edges = charts.class_edges(values.to_numpy(), schema[c].is_integer(), bars=None)
        spread.append(
            {
                "edges": edges.tolist(),
                "counts": np.histogram(values.to_numpy(), edges)[0].tolist(),
                "rows": len(values),
            }
        )
    pairs = []
    for i, a in enumerate(columns):
        for b in columns[i + 1 :]:
            both = df.select(a, b).drop_nulls()
            r = both.select(pl.corr(a, b, method="spearman")).item() if both.height > 2 else None
            pairs.append(
                {"first": a, "second": b, "value": None if r is None or r != r else r, "rows": both.height}
            )
    known = [p for p in pairs if p["value"] is not None]
    best = max(known, key=lambda p: abs(p["value"])) if known else None
    notes = [f"Each point is a row, {drawn.height:,} of {full.height:,}, chosen at random." if full.height > drawn.height else "Each point is a row.",
             "The numbers are rank correlations of all rows: 1 or -1 is a steady rise or fall, 0 is none."]  # fmt: skip
    return {
        "columns": columns,
        "points": drawn.select(columns).rows(),
        "usable": full.height,
        "spread": spread,
        "pairs": pairs,
        "sentence": f"{best['first']} and {best['second']} go together most (rank correlation {best['value']:.2f})."
        if best
        else "No two of these numbers can be compared.",
        "notes": notes,
        "scope": scope,
        "doubt": explore.doubts(lf, columns),
    }
