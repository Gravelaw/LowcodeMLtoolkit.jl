"""What stands out for one number: its largest groups, how it changed against an equal earlier time, and the part of the
rows that moved it."""

from __future__ import annotations

import datetime
from dataclasses import dataclass

import numpy as np
import polars as pl
import scipy  # its parts load when they are first used

from . import codes, counted, explore, links, overview
from . import data as tables
from .links import _codes
from .portable import PipelineError
from .profile import column_facts
from .project import Progress, Store, silent
from .stats import show

SPANS = (1, 3, 6, 12)  # months
FEWEST = 30  # rows behind a headline
SURE = 0.05  # shared by all groups that are looked at
LOOK = 30  # columns to look inside
SHOWN = 8
PEOPLE = 5  # an average of so few different people, counted by their rows, is no average of a group
WORDS = {"sum": "total", "mean": "average", "rows": "number of rows"}


def stands_out(
    store: Store,
    table: str,
    value: str | None = None,
    how: str = "sum",
    months: int | None = None,
    against: str = "before",
    where: str | None = None,
    *,
    progress: Progress = silent,
) -> dict:
    """`value` is a number, or nothing for the number of rows. `how` is sum or mean. The last `months` full months are
    set against as many months before them, or with `against="year"` against the same months one year earlier."""
    if how not in ("sum", "mean"):
        raise PipelineError("how must be sum or mean.", "usage")
    if against not in ("before", "year"):
        raise PipelineError("against must be before or year.", "usage")
    if months is not None and months not in SPANS:
        raise PipelineError(f"months must be one of {', '.join(map(str, SPANS))}.", "usage")
    how = how if value else "rows"
    lf, scope = explore.filtered(store, table, where)
    schema = lf.collect_schema()
    target, waits = overview._target(store, table)[0], overview._asleep(store, table)
    if value:
        if value not in schema:
            raise PipelineError(f"No column named '{value}'.", "column_missing")
        if not (schema[value].is_numeric() or schema[value] == pl.Boolean):
            raise PipelineError(f"'{value}' is not a number.", "usage")
        if waits and value == target:
            raise PipelineError(f"Set test rows aside, then see what stands out for {value}.", "no_split")
    progress("Finding the columns to look inside")
    facts = column_facts(store, table, progress)
    usable, _ = overview._comparable(store, table, facts, {value, *([target] if waits else [])} - {None})
    sides = [f["name"] for f in facts if f["name"] in usable and _makes_groups(store, table, f)][:LOOK]
    person = tables.person_of(store, table, lf)
    out: dict = {"value": value, "how": how, "where": where, "scope": scope, "sides": sides}
    amount = pl.col(value).cast(pl.Float64).fill_nan(None) if value else pl.lit(1.0)
    rows = lf.with_columns(__v=amount).filter(pl.col("__v").is_not_null())
    progress("Comparing the groups")
    out["largest"] = _largest(store, table, rows, sides, how)
    spans = _spans(store, table, rows, months, against)
    out |= {"period": None, "change": None, "moved": [], "groups": 0, "months": None, "against": against}
    if spans:
        progress("Comparing the periods")
        out |= {"months": spans.months, "spans": spans.fit, "date": spans.date}
        who = {*counted.people(store, table), *([person] if person else [])} & set(schema) - set(sides)
        read = rows.select("__v", *sides, *sorted(who), __now=spans.now)
        df = read.filter(pl.col("__now").is_not_null()).collect(engine="streaming")
        out |= _moved(store, table, df, sides, person, how, spans)
    out["chart"] = _chart(store, table, out, schema)
    return out | {"sentences": _sentences(out)}


def _makes_groups(store: Store, table: str, fact: dict) -> bool:
    if not 2 <= fact["unique"] <= links.LABELS:
        return False
    return fact["kind"] != "number" or codes.is_label(store, table, fact["name"])


# ---------------------------------------------------------------- the periods


@dataclass
class _Spans:
    date: str
    months: int
    fit: list[int]  # the lengths that the data has room for
    now: pl.Expr  # true in the later period, false in the earlier one, blank elsewhere
    label: str
    before: str
    first: datetime.date
    last: datetime.date


def _spans(store: Store, table: str, rows: pl.LazyFrame, months: int | None, against: str) -> _Spans | None:
    """The last full months, and as many before them. A month that is not over yet is in neither."""
    try:
        found = explore.last_periods(store, table)
    except PipelineError:
        return None
    date = found["date"]
    spans = explore._spans(rows, date, "month")
    ends = explore.unfinished_ends(spans, "month")
    full = [s[0] for s in spans]
    full = full["first" in ends : len(full) - ("last" in ends)]
    if len(full) < 2:
        return None
    last, first = full[-1], full[0]
    apart = (last.year - first.year) * 12 + last.month - first.month + 1
    fit = [n for n in SPANS if (2 * n if against == "before" else 12 + n) <= apart]
    if not fit:
        return None
    length = months or (3 if 3 in fit else fit[-1])
    if length not in fit:
        raise PipelineError(
            f"The table has {apart} full months, too few to set {length} against an earlier time.", "usage"
        )
    end = _after(last, 1)
    start = _after(end, -length)
    back = _after(start, -length if against == "before" else -12)
    day = pl.col(date).cast(pl.Date)
    now = (
        pl.when((day >= start) & (day < end))
        .then(True)
        .when((day >= back) & (day < _after(back, length)))
        .then(False)
    )
    return _Spans(date, length, fit, now, _called(start, length), _called(back, length), start, last)


def _after(day: datetime.date, months: int) -> datetime.date:
    at = day.year * 12 + day.month - 1 + months
    return datetime.date(at // 12, at % 12 + 1, 1)


def _called(start: datetime.date, months: int) -> str:
    first, last = explore.period_name(start, "month"), explore.period_name(_after(start, months - 1), "month")
    return first if months == 1 else f"{first} to {last}"


# ---------------------------------------------------------------- the groups


def _largest(store: Store, table: str, rows: pl.LazyFrame, sides: list[str], how: str) -> list[dict]:
    """The group of every column with the most of the total, or with the highest average."""
    out, known = [], codes.codes_of(store, table)
    most = "__mean" if how == "mean" else "__sum"  # a column of the table may be named "sum" or "rows"
    figures = [
        pl.len().alias("__rows"),
        pl.col("__v").sum().alias("__sum"),
        pl.col("__v").mean().alias("__mean"),
    ]
    whole = rows.select(figures).collect(engine="streaming").row(0, named=True)
    if not whole["__rows"]:
        return out
    for column in sides:
        known_rows = rows.filter(pl.col(column).is_not_null())
        try:
            known_rows = counted.enough(store, table, known_rows, [column])
        except PipelineError:  # nobody shares a label with enough others
            continue
        df = known_rows.group_by(column).agg(figures).collect(engine="streaming")
        df = df.filter(pl.col("__rows") >= FEWEST).sort([most, column], descending=[True, False])
        if not df.height:
            continue
        top = df.row(0, named=True)
        one = {
            "column": column,
            "label": _said(known, column, top[column]),
            "rows": top["__rows"],
            "figure": top[most],
            "whole": whole[most],
            "of_rows": top["__rows"] / whole["__rows"],
        }
        one["share"] = one["figure"] / one["whole"] if how != "mean" and one["whole"] > 0 else None
        out.append(one)
    # First the group that has much more than its rows would give it.
    more = {
        True: lambda g: abs(g["figure"] - g["whole"]) * np.sqrt(g["rows"]),
        False: lambda g: g["share"] or 0,
    }
    return sorted(out, key=more[how == "mean"], reverse=True)


def _said(known: dict, column: str, label: object) -> str:
    text = {True: "yes", False: "no"}[label] if isinstance(label, bool) else str(label)
    return codes.say(known, column, [text])[0]


def _moved(
    store: Store, table: str, df: pl.DataFrame, sides: list[str], person: str | None, how: str, spans: _Spans
) -> dict:
    """The groups that changed in another way than the rest, and by more than chance explains, the largest first."""
    v, now = df["__v"].to_numpy(), df["__now"].to_numpy().astype(bool)
    rows = [int((~now).sum()), int(now.sum())]
    period = {"now": spans.label, "before": spans.before, "rows": rows[1], "rows_before": rows[0]}
    if min(rows) < FEWEST:
        return {"period": period, "change": None, "moved": [], "groups": 0}
    who = None
    if person:
        who = _codes(df[person].cast(pl.String).rank("dense").cast(pl.Int64).fill_null(0).to_numpy())
    whole = _figure(v, now, np.ones(len(v), dtype=bool), how)
    known, looked, found = codes.codes_of(store, table), 0, []
    for column in sides:
        sets = [df.lazy().filter(pl.col("__now") == side) for side in (True, False)]
        try:
            shared = counted.enough(store, table, df.lazy(), [column], sets=sets).select(column).collect()
        except PipelineError:
            continue
        labels = shared[column].drop_nulls().unique().sort().to_list()
        for label in labels:
            inside = (df[column] == label).fill_null(False).to_numpy()
            count = [int((inside & ~now).sum()), int((inside & now).sum())]
            if max(count) < FEWEST or inside.all():
                continue
            looked += 1
            own, p = _figure(v, now, inside, how), _by_chance(v, now, inside, who, how)
            part = own["now"] - own["before"]
            if how == "mean":  # what this group did to the average of all
                part = part * count[1] / rows[1]
            found.append(
                {"column": column, "label": label, **own, "rows": count[1], "rows_before": count[0]}
                | {"p": p, "part": part, "apart": _apart(own, whole, count, rows, how)}
            )
    kept = [f for f in found if f["p"] < SURE / max(looked, 1) and f["now"] != f["before"]]
    kept.sort(key=lambda f: -abs(f["apart"]))
    for f in kept:
        f["where"] = f"{explore._reference(f['column'])} == {_literal(f['label'])}"
        f["label"] = _said(known, f["column"], f["label"])
        del f["p"]
    sure = _by_chance(v, now, None, who, how) < SURE
    return {"period": period, "change": whole | {"sure": bool(sure)}, "moved": kept[:SHOWN], "groups": looked}


def _literal(label: object) -> str:
    if isinstance(label, bool | int | float):
        return str(label)
    return '"' + str(label).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _figure(v: np.ndarray, now: np.ndarray, inside: np.ndarray, how: str) -> dict:
    a, b = v[inside & now], v[inside & ~now]
    if how == "mean":
        return {"now": float(a.mean()) if len(a) else 0.0, "before": float(b.mean()) if len(b) else 0.0}
    return {"now": float(a.sum()), "before": float(b.sum())}


def _apart(own: dict, whole: dict, count: list[int], rows: list[int], how: str) -> float:
    """How much of the change is this group's alone: more than it would have had by moving like all others."""
    if how == "mean":
        return ((own["now"] - own["before"]) - (whole["now"] - whole["before"])) * count[1] / rows[1]
    share = own["before"] / whole["before"] if whole["before"] else 0.0
    return (own["now"] - own["before"]) - share * (whole["now"] - whole["before"])


def _spread(parts: np.ndarray, who: np.ndarray | None) -> float:
    """The standard error of a sum over rows. Rows of one person count together."""
    if who is not None:
        parts = np.bincount(who, parts)
    return float(np.sqrt((parts**2).sum()))


def _by_chance(v: np.ndarray, now: np.ndarray, inside: np.ndarray | None, who, how: str) -> float:
    """How likely a group moves this far away from the others by chance alone, or without `inside` all rows from their
    earlier figure."""
    if how == "mean":
        cells = [(now, 1), (~now, -1)]
        if inside is not None:
            cells = [(side & when, a * b) for side, a in ((inside, 1), (~inside, -1)) for when, b in cells]
        return _means_apart(v, cells, who)
    if inside is None:
        parts = np.where(now, v, -v)
    else:
        whole, own = v[~now].sum(), v[~now & inside].sum()
        share = own / whole if whole else 0.0
        # The totals after, each less its share: what is left is this group's alone.
        growth = v[now].sum() / whole if whole else 1.0
        parts = v * (inside - share) * np.where(now, 1.0, -growth)
    error = _spread(parts, who)
    return float(2 * scipy.stats.norm.sf(abs(parts.sum()) / error)) if error else 1.0


def _means_apart(v: np.ndarray, cells: list[tuple[np.ndarray, int]], who: np.ndarray | None) -> float:
    """The p-value of a sum of averages, each with its sign. People with many rows weigh more in an average, so it rests
    on fewer people than it has: their number is counted from the shares of the rows, and t takes the place of the
    normal curve. Each person is set against the average of the others, else a large one would hide its own share."""
    gap, sizes, fewest = 0.0, [], []
    parts = np.zeros(len(v) if who is None else int(who.max()) + 1)
    for at, sign in cells:
        rows = int(at.sum())
        if rows < 2:
            return 1.0
        middle = v[at].mean()
        gap += sign * middle
        if who is None:
            own, people = (v[at] - middle) / rows, rows
            parts[at] = sign * own
        else:
            share = np.bincount(who[at], minlength=len(parts)) / rows
            people = 1 / (share**2).sum()
            if people < PEOPLE:
                return 1.0
            own = np.bincount(who[at], v[at] - middle, len(parts)) / rows / (1 - share)
            parts += sign * own
        sizes.append(float((own**2).sum()))
        fewest.append(people - 1)
    error = float(np.sqrt((parts**2).sum()))
    if not error:
        return 1.0
    if who is not None:  # the same people before and after are not twice as many
        sizes = [sum(two) for two in zip(sizes[::2], sizes[1::2], strict=True)]
        fewest = [min(two) for two in zip(fewest[::2], fewest[1::2], strict=True)]
    free = sum(sizes) ** 2 / sum(s**2 / f for s, f in zip(sizes, fewest, strict=True))
    return float(2 * scipy.stats.t.sf(abs(gap) / error, free))


# ---------------------------------------------------------------- in words


def _turned(figure: dict, how: str) -> str:
    """Such as "fell by 50%, from 1,200 to 600"."""
    old, new = figure["before"], figure["now"]
    verb = "rose" if new > old else "fell"
    if old > 0 and new >= 0:
        share = abs(new - old) / old
        said = f"{share:.0%}" if share >= 0.01 else f"{share:.1%}"
        return f"{verb} by {said}, from {show(old)} to {show(new)}"
    return f"{verb} from {show(old)} to {show(new)}"


def _named(out: dict) -> str:
    return f"The {WORDS[out['how']]}{' of ' + out['value'] if out['value'] else ''}"


def _sentences(out: dict) -> list[str]:
    said, name, change = [], _named(out), out["change"]
    lower = name[0].lower() + name[1:]
    for one in out["moved"][:1]:
        when = f"{out['period']['now']}, compared with {out['period']['before']}"
        said.append(
            f"Where {one['column']} is {one['label']}, {lower} {_turned(one, out['how'])}, in {when}."
        )
    if change:
        when = "" if said else f" in {out['period']['now']}, compared with {out['period']['before']}"
        if change["now"] == change["before"]:
            text = f"{name} is the same as before{when}."
        else:
            text = f"{name} of all rows {_turned(change, out['how'])}{when}."
            text += "" if change["sure"] else " That may be chance."
        said.append(text)
        if not out["moved"]:
            said.append(f"None of {out['groups']} groups moved in another way than the rest.")
    elif out["period"]:
        said.append(f"One of the two periods has fewer than {FEWEST} rows, so they are not compared.")
    for one in out["largest"][:2]:
        if out["how"] == "mean":
            said.append(
                f"{one['column']} = {one['label']} has the highest average, {show(one['figure'])}. "
                f"Over all rows it is {show(one['whole'])}."
            )
        elif one["share"] is not None:
            of = f" with {one['of_rows']:.0%} of the rows" if out["value"] else ""
            total = f"the total of {out['value']}" if out["value"] else "all rows"
            said.append(f"{one['column']} = {one['label']} makes up {one['share']:.0%} of {total}{of}.")
    return said or ["Nothing stands out."]


def _chart(store: Store, table: str, out: dict, schema: pl.Schema) -> dict | None:
    """The first sentence over time: the number each month, in the group that moved."""
    if not out["period"]:
        return None
    chart = {"across": f"{out['date']}:month"}
    if out["value"]:
        chart |= {"up": out["value"], "summary": out["how"]}
    own = out["moved"][0]["where"] if out["moved"] else None
    where = " and ".join(f"({w})" for w in (out["where"], own) if w)
    return chart | ({"where": where} if where else {})
