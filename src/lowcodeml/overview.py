"""What is in a table: up to eight findings, how sure each one is, and where each one leads.

The overview only reads. It puts together the facts of the columns, what cleaning would suggest, and the links that are
more than chance (links.py). It is kept in overviews/ beside the project's data under a key of everything that can
change it, holds no rows, and can be deleted at any time.
"""

from __future__ import annotations

import datetime
import hashlib
import itertools
import json
from typing import Any

import numpy as np
import polars as pl

from . import blanks, clean, codes, counted, explore, inside, links, measures, samples
from . import data as tables
from . import portable as core
from .portable import ROW, PipelineError
from .profile import could_predict, describe, profile
from .project import Progress, Store, now, read_json, silent, write_json
from .stats import show

RULES = 6  # goes up when the same table would get other findings
FIRST, FINAL = 20_000, 100_000  # rows for the first answer and for the final links
WIDEST = 300  # columns whose links with each other are compared
SHOWN, CLASSES = 8, 6
FEW_ROWS = 30
RARE, LONG_TAIL, MANY_LABELS, MANY_BLANKS = 0.05, 1.0, 20, 0.05
ALIKE = 0.9
NEARLY_ALL = 0.9  # of the rows have a date of their own, so each is a moment in time
KEPT_LINKS = 60


# ---- what is compared


def _task(store: Store) -> str:
    return store.manifest()["task"]


def _target(store: Store, table: str) -> tuple[str | None, str | None]:
    """The target and, for a time until something happens, the column that says if it did."""
    roles = store.table_entry(table)["roles"]
    target = next((c for c, r in roles.items() if r == "target"), None)
    event = next((c for c, r in roles.items() if r == "event"), None)
    return target, event if _task(store) == "survival" else None


def _asleep(store: Store, table: str) -> bool:
    """Whether the target must wait: in a project that predicts, before test rows are set aside."""
    active = store.manifest().get("active_split")
    return _task(store) != "analysis" and not (active and active["table"] == table)


def _in_order(store: Store, table: str, lf: pl.LazyFrame) -> str | None:
    """The time column, if every row has its own moment."""
    roles, schema = store.table_entry(table)["roles"], lf.collect_schema()
    column = next((c for c, r in roles.items() if r == "time" and c in schema), None)
    if not column:
        return None
    rows, different = (
        lf.select(pl.len(), pl.col(column).n_unique().alias("u")).collect(engine="streaming").row(0)
    )
    return column if rows == different else None


def _sources(store: Store, table: str) -> set[frozenset[str]]:
    """A formula and what it is made of always go together, so such a pair is no finding."""
    out = set()
    for step in store.table_entry(table)["steps"]:
        if step["op"] == "derive" and "formula" in step:
            for used in core.formula_columns(step["formula"]):
                out.add(frozenset((step["name"], used)))
    return out


def _comparable(
    store: Store, table: str, facts: list[dict], leave: set[str]
) -> tuple[list[str], dict[str, str]]:
    """Columns that can have a link, and why the others cannot."""
    roles, out = store.table_entry(table)["roles"], tables.left_out(store, table)
    mixed = measures.mixed(store, table)
    names, why = [], {}
    for f in facts:
        name, role = f["name"], roles.get(f["name"])
        if name in leave:
            continue
        if role in ("id", "group") or out.get(name, "empty") != "empty":
            why[name] = "It only tells rows apart."
        elif role == "ignore":
            why[name] = "It is left out."
        elif role == "weight":
            why[name] = "It says how much a row counts for in a model. Here each row counts once."
        elif name in mixed:
            why[name] = f"It is something else for each {mixed[name]}."
        elif f["unique"] < 2:
            why[name] = "Every row has the same value." if f["count"] else "It is empty."
        elif f["kind"] == "category" and f["unique"] > links.LABELS:
            why[name] = f"More than {links.LABELS} labels."
        else:
            names.append(name)
    return names, why


def strongest(
    store: Store, table: str, facts: list[dict], understand: str | None = None, most: int = FINAL
) -> dict:
    """The links that are more than chance, among all columns and with the column to understand."""
    lf, scope = tables.scoped_scan(store, table)
    if by := measures.mixed(store, table).get(understand or ""):
        out = strongest(store, table, facts, None, most)
        out["notes"].append(
            f"{understand} is something else for each {by}, so nothing is compared with it as one column."
        )
        return out
    target, event = _target(store, table)
    asleep = _asleep(store, table)
    aside = {c for c in (target, event) if c} if asleep or understand == target else set()
    aside |= {understand} if understand else set()
    if understand == target and event:
        aside.add(event)
    names, why = _comparable(store, table, facts, aside)
    out: dict[str, Any] = {
        "understand": understand,
        "links": [],
        "pairs": 0,
        "columns": len(names),
        "not_ranked": why,
        "too_few": 0,
        "smallest": None,
        "rows": scope["total"],
        "used": 0,
        "person": None,
        "most_rows": None,
        "in_order": None,
        "notes": [],
    }
    if understand and not asleep and understand == target and event:
        goal = [understand, event]
    else:
        goal = [understand] if understand else []
    if scope["total"] < FEW_ROWS or len(names) + bool(understand) < 2:
        out["notes"].append("Too few to look for links.")
        return out
    person, moment = tables.person_of(store, table, lf), _in_order(store, table, lf)
    if len(names) > WIDEST:
        blank = {f["name"]: f["missing"] for f in facts}
        among = set(sorted(names, key=lambda c: blank[c])[:WIDEST])
        out["notes"].append(
            f"Links between columns: the {WIDEST} of {len(names)} columns with the fewest blanks."
        )
    else:
        among = set(names)
    read = list(dict.fromkeys([*names, *goal, *([person] if person else []), *([moment] if moment else [])]))
    out |= {"person": person, "in_order": moment}
    if not moment and "time" not in store.table_entry(table)["roles"].values():
        schema = lf.collect_schema()
        dates = [f["name"] for f in facts if f["name"] in schema and schema[f["name"]].is_temporal()]
        own = {f["name"] for f in facts if f["unique"] >= NEARLY_ALL * scope["total"]}
        if date := next((c for c in dates if c in own), None):
            out["notes"].append(
                f"The rows may be in time order. Set the use Time for {date}, or links can be chance."
            )
    some = samples.some_rows(store, table, read, most)
    words = [
        c for c, e in codes.codes_of(store, table).items() if e["kind"] == "labels" and c in some.columns
    ]
    some = some.with_columns(pl.col(words).cast(pl.String))  # somebody said that these numbers have no order
    whole, df, per = _side_by_side(some, names, person, moment)
    if whole is None:
        out["notes"].append(f"Too few different values of {person} to look for links.")
        return out
    out |= {"used": df.height, "most_rows": per}
    if per:
        out["notes"].append(f"At most {per:,} rows per {person} were used.")
    if df.height < scope["total"] and scope["total"] > most:
        out["notes"].append(f"From {df.height:,} of {scope['total']:,} rows, picked at random.")
    known = _sources(store, table)

    pick = [i for i, c in enumerate(names) if c in among]
    part = links.Table(
        [whole.columns[i] for i in pick],
        [whole.numbers[i] for i in pick],
        whole.people,
        whole.in_order,
        [names[i] for i in pick],
    )
    found = links.between(part)
    own = np.array(
        [
            frozenset((part.names[a], part.names[b])) not in known
            for a, b in zip(found.first, found.second, strict=True)
        ],
        dtype=bool,
    )
    strength, p, counts = found.strength[own], found.p[own], found.counts[own]
    first, second = found.first[own], found.second[own]
    shown = links.listed(strength, p, counts)
    # What may be shown is calculated again from the rows that have both values.
    again = [i for i in np.argsort(-shown.low) if shown.kept[i]][: 4 * KEPT_LINKS]
    form = found.form[own].astype(object)
    blank = [
        bool(np.isnan(v).any() if n else (v < 0).any())
        for v, n in zip(part.columns, part.numbers, strict=True)
    ]
    if df.height <= links.BENDS:  # without blanks the first measure is already exact
        again = [i for i in again if blank[first[i]] or blank[second[i]]]
    measured = links.measure_all(part, [(int(first[i]), int(second[i])) for i in again])
    for i, exact in zip(again, measured, strict=True):
        strength[i], p[i], counts[i], form[i] = exact.strength, exact.p, exact.counts, exact.form
    fine = ~np.isnan(p)
    strength, p, counts, form, first, second = (a[fine] for a in (strength, p, counts, form, first, second))
    shown = links.listed(strength, p, counts)
    out |= {"pairs": len(p), "too_few": found.too_few, "smallest": shown.smallest}
    best = [i for i in np.argsort(-shown.low, kind="stable") if shown.kept[i]]
    out["found"] = len(best)
    place = {c: i for i, c in enumerate(schema_order(facts))}
    for i in best[:KEPT_LINKS]:
        pair = sorted((part.names[first[i]], part.names[second[i]]), key=place.get)
        out["links"].append(_link(pair, strength[i], shown.low[i], shown.high[i], counts[i], form[i], df))
    out["families"] = _families(part, strength, first, second, shown.kept)
    among = [
        f["name"]
        for f in facts
        if f["name"] in df.columns and (f["name"] in names or df[f["name"]].dtype.is_temporal())
    ]
    place_of = {c: i for i, c in enumerate(part.names)}
    pairs = [tuple(place_of[c] for c in k["columns"]) for k in out["links"]]
    for link, said in zip(out["links"], inside.notes(df, part, pairs, among), strict=True):
        link["inside"] = said

    if goal and not (asleep and understand == target):
        # Of a rare yes a sample holds few rows. More of them are read here, and only here.
        labels = (
            len(goal) == 1 and next(f for f in facts if f["name"] == understand)["unique"] <= links.OUTCOMES
        )
        more = {}
        if labels and scope["total"] > most > FIRST and not moment:
            rare, more = samples.rare_rows(store, table, understand, some, person)
            if rare is not None:
                whole, df, _ = _side_by_side(pl.concat([some, rare]).sort(ROW), names, person, moment)
        out |= _with_goal(df, whole, names, goal, understand, known)
        if len(goal) == 1:
            _inside_goal(df, whole, names, understand, out["with"], among)
        for value, n in more.items():
            out["notes"].append(
                f"For the links with {understand}, {n:,} more rows with {_text_of(value)} were read."
            )
    return out


def _text_of(value: str) -> str:
    return {"true": "yes", "false": "no"}.get(value, value)


def _side_by_side(
    df: pl.DataFrame, names: list[str], person: str | None, moment: str | None
) -> tuple[links.Table | None, pl.DataFrame, int | None]:
    """The columns ready to be compared, the rows they hold, and how many rows of one person were used at most.
    None instead of the columns when there are too few people."""
    if moment:
        df = df.sort(moment)
    people = per = None
    if person:
        df = df.filter(pl.col(person).is_not_null())
        people = df[person].rank("dense").cast(pl.Int64).to_numpy() - 1
        rows, per = links.rows_per_person(people)
        if rows is None:
            return None, df, None
        if per:
            df = df[rows]
            people = np.unique(people[rows], return_inverse=True)[1]
    ready = [links.values_of(df[c]) for c in names]
    return (
        links.Table([v for v, _ in ready], [n for _, n in ready], people, moment is not None, names),
        df,
        per,
    )


def schema_order(facts: list[dict]) -> list[str]:
    return [f["name"] for f in facts]


def _link(pair, strength, low, high, counts, form, df, target: str | None = None, kept: bool = True) -> dict:
    return {
        "columns": list(pair),
        "strength": round(float(strength), 4),
        "low": round(float(low), 4),
        "high": round(float(high), 4),
        "word": links.word(bool(kept), float(low)),
        "form": str(form),
        "rows": int(df.select(pl.all_horizontal(pl.col(c).is_not_null() for c in pair).sum()).item()),
        "counts": round(float(counts)),
        "target": target,
    }


def _with_goal(
    df, whole: links.Table, names: list[str], goal: list[str], understand: str, known: set
) -> dict:
    """Every column against the one to understand, as a list of its own."""
    if len(goal) == 2:
        time, event = goal
        value = tables.likely_event(tables.event_values(df[event]))
        if value is None:
            text = f"The values of {event} do not say which one means that it happened, so nothing is compared with it."
            return {"with": [], "with_found": 0, "with_compared": 0, "with_notes": [text]}
        happened = (df[event].cast(pl.String) == value).cast(pl.Float64).to_numpy()
        found = links.with_event(whole, core._as_float(df[time]), happened)
    else:
        if df[understand].n_unique() > links.LABELS and not df[understand].dtype.is_numeric():
            text = f"{understand} has too many labels to compare."
            return {"with": [], "with_found": 0, "with_compared": 0, "with_notes": [text]}
        found = links.with_target(whole, df[understand])
    ranked = [i for i, k in enumerate(found) if k.counts and frozenset((names[i], understand)) not in known]
    arrays = [np.array([getattr(found[i], a) for i in ranked]) for a in ("strength", "p", "counts")]
    shown = links.listed(*arrays) if ranked else links.listed(*(np.zeros(0),) * 3)
    best = [j for j in np.argsort(-shown.low, kind="stable") if shown.kept[j]] if ranked else []
    listed = [
        _link(
            (names[ranked[j]], understand),
            arrays[0][j],
            shown.low[j],
            shown.high[j],
            arrays[2][j],
            found[ranked[j]].form,
            df,
            understand,
        )
        for j in best[:KEPT_LINKS]
    ]
    return {
        "with": listed,
        "with_found": len(best),
        "with_compared": len(ranked),
        "with_smallest": shown.smallest,
    }


def _inside_goal(
    df: pl.DataFrame, whole: links.Table, names: list[str], understand: str, found: list[dict], among: list
) -> None:
    """The links with the column to understand, looked at again inside the groups of the others."""
    values, number = links.values_of(df[understand])
    few = links.OUTCOMES if number else links.LABELS
    if number and not df[understand].dtype.is_float() and df[understand].n_unique() <= few:
        values, number = (df[understand].rank("dense").cast(pl.Int64).fill_null(0).to_numpy() - 1), False
    table = links.Table(
        [*whole.columns, values], [*whole.numbers, number], whole.people, whole.in_order, [*names, understand]
    )
    pairs = [(names.index(k["columns"][0]), len(names)) for k in found]
    weight = None if number else inside.even(values)
    for link, said in zip(found, inside.notes(df, table, pairs, among, weight), strict=True):
        link["inside"] = said


def _families(part: links.Table, strength, first, second, kept) -> list[list[str]]:
    """Columns that largely say the same: each is alike at 0.9 or more with another one of the family."""
    head = list(range(len(part.names)))

    def top(i: int) -> int:
        while head[i] != i:
            i = head[i]
        return i

    for a, b, s, k in zip(first, second, strength, kept, strict=True):
        if k and abs(s) >= ALIKE:
            head[top(int(b))] = top(int(a))
    found: dict[int, list[str]] = {}
    for i, name in enumerate(part.names):
        found.setdefault(top(i), []).append(name)
    return [names for names in found.values() if len(names) > 2]


# ---- amounts, because a strength says nothing to most people


def _out_of(*shares: float) -> list[str]:
    """Shares as "7 of 100", or of 1,000 or 10,000 rows when all of them are small."""
    base = next((b for b in (100, 1_000) if max(shares) * b >= 5), 10_000)
    return [
        f"{round(base * s):,} of {base:,}" if round(base * s) or not s else f"fewer than 1 of {base:,}"
        for s in shares
    ]


def _spread(lf: pl.LazyFrame, column: str) -> tuple[list[float], bool]:
    """Where the lowest and the highest fifth of a number end, and whether it is a date."""
    kind = lf.collect_schema()[column]
    value = pl.col(column).to_physical() if kind.is_temporal() else pl.col(column)
    value = value.cast(pl.Float64).fill_nan(None)
    ends = (
        lf.select(value.quantile(q, "nearest").alias(f"{i}") for i, q in enumerate((0.2, 0.8)))
        .collect(engine="streaming")
        .row(0)
    )
    return [float(e) for e in ends], kind.is_temporal()


def _outcome_of(lf: pl.LazyFrame, column: str) -> Any:
    """The label to count: the one that sounds like yes, or else the rarest of a few, or the most frequent of many."""
    counts = (
        lf.select(pl.col(column))
        .drop_nulls()
        .group_by(column)
        .len()
        .collect(engine="streaming")
        .sort(["len", column])
    )
    if counts.height == 2:
        if counts[column].dtype == pl.Boolean:
            return True
        yes = tables.likely_event(tables.event_values(counts[column]))
        return next((v for v in counts[column] if str(v) == yes), counts[column][0])
    return counts[column][-1]


def _text(value: Any) -> str:
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, datetime.datetime | datetime.date):
        return str(value)[:10]
    return show(value) if isinstance(value, float) else str(value)


def amounts(store: Store, table: str, lf: pl.LazyFrame, link: dict) -> dict:
    """What a link means in shares and averages: of the rows as they are, without weights. For a number the lowest and
    the highest fifth are compared, for labels the two that differ most."""
    schema = lf.collect_schema()
    a, b = link["columns"]

    def number(c: str) -> bool:
        return (schema[c].is_numeric() or schema[c].is_temporal()) and schema[c] != pl.Boolean

    if not number(b) and number(a) and not link["target"]:
        a, b = b, a  # averages of the number in each label
    whole = lf.drop_nulls([a, b])
    outcome = None
    if number(b) and not (link["target"] and link["form"] == "labels"):
        kind = schema[b]
        inner = pl.col(b).to_physical() if kind.is_temporal() else pl.col(b)
        what = inner.cast(pl.Float64).fill_nan(None).mean()
    else:
        outcome = _outcome_of(whole, b)
        what = (pl.col(b) == outcome).mean()
    if number(a):
        edges, dated = _spread(whole, a)
        inner = (pl.col(a).to_physical() if dated else pl.col(a)).cast(pl.Float64)
        parts = pl.when(inner <= edges[0]).then(0).when(inner >= edges[1]).then(1).otherwise(None)
        nothing = {"across": a, "of": b, "counted": outcome, "sides": []}
        try:
            rows = counted.enough(store, table, whole, [parts])
        except PipelineError:
            return nothing
        groups = rows.group_by(parts.alias("part")).agg(pl.len().alias("rows"), what.alias("value"))
        found = {r["part"]: r for r in groups.collect(engine="streaming").to_dicts()}
        ends = [found.get(0), found.get(1)]
        if None in ends or edges[0] == edges[1]:
            return nothing
        plain = (
            whole.select(
                pl.col(a).quantile(0.2, "nearest").alias("0"), pl.col(a).quantile(0.8, "nearest").alias("1")
            )
            .collect(engine="streaming")
            .row(0)
            if not dated
            else tuple(pl.Series(edges).cast(pl.Int64).cast(schema[a]).to_list())
        )
        # At the very end there is nothing lower or higher, such as "0 or less" for a count.
        last = whole.select(pl.col(a).min().alias("0"), pl.col(a).max().alias("1")).collect().row(0)
        sides = [
            {"name": name, "end": end, "rows": e["rows"], "value": e["value"], "only": end == edge}
            for name, end, e, edge in zip(("lowest", "highest"), plain, ends, last, strict=True)
        ]
        return {"across": a, "of": b, "counted": outcome, "sides": sides}
    try:
        rows = counted.enough(store, table, whole, [a])
    except PipelineError:  # no label that enough people share
        return {"across": a, "of": b, "counted": outcome, "sides": []}
    groups = (
        rows.group_by(a)
        .agg(pl.len().alias("rows"), what.alias("value"))
        .filter(pl.col("rows") >= links.SMALL)
    )
    table = groups.collect(engine="streaming").sort(["value", a])
    if table.height < 2:
        return {"across": a, "of": b, "counted": outcome, "sides": []}
    sides = [
        {"name": "label", "label": r[a], "rows": r["rows"], "value": r["value"]}
        for r in (table.row(-1, named=True), table.row(0, named=True))
    ]
    return {"across": a, "of": b, "counted": outcome, "sides": sides}


def in_words(amount: dict, link: dict, schema: pl.Schema) -> str:
    """The sentence of a link. Never a strength, and never that one column does something to the other."""
    a, b, sides = amount["across"], amount["of"], amount["sides"]
    if not sides:
        return f"{a} and {b} go together."
    if amount["counted"] is not None:
        first, last = sides
        small, large = _out_of(first["value"], last["value"])
        head = f"{b} is {_text(amount['counted'])} in"
        if first["name"] == "label":
            return (
                f"{head} {small} rows with {a} {_text(first['label'])}, "
                f"in {large} with {_text(last['label'])}."
            )
        return (
            f"{head} {large} rows with {a} {_text(last['end'])}{'' if last.get('only') else ' or more'}, "
            f"in {small} with {_text(first['end'])}{'' if first.get('only') else ' or less'}."
        )

    def said(v: float) -> str:
        if schema[b].is_temporal():
            return _text(pl.Series([v]).cast(pl.Int64).cast(schema[b])[0])
        return show(v)

    first, last = sides
    if first["name"] == "label":
        return (
            f"The average {b} is {said(first['value'])} where {a} is {_text(first['label'])} and "
            f"{said(last['value'])} where it is {_text(last['label'])}."
        )
    text = f"The average {b} is {said(first['value'])} in the lowest fifth of {a} and {said(last['value'])} in the highest."
    return text + (" In between it turns." if link["form"] == "curve" and abs(link["strength"]) else "")


# ---- the findings


def _named(kind: str, columns: list[str], target: str | None, where: str | None = None) -> str:
    parts = [kind, sorted(columns), target, *([where] if where else [])]
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:12]


def aside_after(aside: dict, names: dict[str, str]) -> dict:
    """The findings of a table that were set aside, after its columns got other names. Questions keep their id: they
    are asked again anyway when the table changes."""
    out = {}
    for finding, note in aside.items():
        if "kind" in note:
            note = note | {"columns": [names.get(c, c) for c in note["columns"]]}
            if target := note.get("target"):
                note["target"] = names.get(target, target)
            if where := note.get("where"):
                note["where"] = core.rename_in_formula(where, names)
            finding = _named(note["kind"], note["columns"], note.get("target"), note.get("where"))
        out[finding] = note
    return out


def _finding(kind: str, group: int, columns: list[str], sentence: str, weight: float, **more: Any) -> dict:
    """One finding. `id` is the same next month, so a finding that was set aside stays aside."""
    return {
        "id": _named(kind, columns, more.get("target")),
        "kind": kind,
        "class": group,
        "columns": columns,
        "sentence": sentence,
        "weight": weight,
        "next": [],
        **more,
    }


def _plural(n: int, one: str) -> str:
    return f"{n:,} {one}" + ("" if n == 1 else "s")


def _share(share: float) -> str:
    return f"{100 * share:.0f}%" if share >= 0.01 else "under 1%"


def _wrong(suggested: dict, facts: list[dict], total: int, chosen: set[str]) -> list[dict]:
    """What makes the rest wrong. Each comes with the step that cleaning would take. That a column of the filter
    (`chosen`) has one value is no news."""
    out = []
    for item in suggested["found"]:
        ready = {k: item[k] for k in ("steps", "types", "roles") if item.get(k)}
        if item["kind"] in ("blanks", "no target") or (
            item["kind"] == "constant" and chosen & {*item["columns"]}
        ):
            continue
        text = item["text"]
        # The name of a column stays as it is, so it does not begin a sentence.
        named_first = any(text.startswith(f"{c} ") for c in item["columns"])
        text = f"The column {text}" if named_first else text[:1].upper() + text[1:]
        rows = item.get("rows") or 0
        out.append(
            _finding(
                item["kind"],
                1,
                item["columns"],
                text.rstrip(".") + ".",
                rows / max(total, 1),
                why=item.get("why"),
                rows=rows,
                next=[{"do": "clean", "text": "Look at it on Clean", **ready}],
            )
        )
    named = {c for f in out for c in f["columns"]} | chosen
    empty = [f["name"] for f in facts if not f["count"] and f["name"] not in named]
    same = [f["name"] for f in facts if f["unique"] == 1 and not f["missing"] and f["name"] not in named]
    for kind, columns, one, many in (
        ("empty", empty, "is empty", "are empty"),
        ("constant", same, "has the same value in every row", "have the same value in every row"),
    ):
        if columns:
            text = f"The {'column' if len(columns) == 1 else 'columns'} {_several(columns)} {one if len(columns) == 1 else many}."
            step = [{"do": "clean", "text": "Leave it out" if len(columns) == 1 else "Leave them out"}]
            out.append(_finding(kind, 1, columns, text, len(columns) / len(facts) / 10, next=step))
    return out


def _several(columns: list[str], most: int = 3) -> str:
    if len(columns) <= most:
        return columns[0] if len(columns) == 1 else f"{', '.join(columns[:-1])} and {columns[-1]}"
    return f"{', '.join(columns[:most])} and {len(columns) - most:,} more"


def _sure(link: dict, found: dict) -> dict:
    """What stands below the sentence, and what the record keeps."""
    kept = {k: link[k] for k in ("strength", "low", "high", "word", "form", "rows", "counts")}
    return kept | {
        "hint": f"{abs(link['strength']):.2f}, likely {link['low']:.2f} to {link['high']:.2f}",
        "rows_per_person": found["most_rows"],
        "sample": found["used"] < found["rows"],
    }


def _link_finding(
    store: Store, table: str, lf: pl.LazyFrame, schema: pl.Schema, link: dict, found: dict, group: int
) -> dict:
    amount = amounts(store, table, lf, link)
    a, b = amount["across"], amount["of"]
    labels = codes.only_labels(store, table, [a, b])
    numbers = {
        c: (schema[c].is_numeric() or schema[c].is_temporal()) and schema[c] != pl.Boolean and c not in labels
        for c in (a, b)
    }
    if numbers[a] and numbers[b]:
        chart, test = {"across": a, "up": b}, {"question": "relate", "first": a, "second": b}
    elif numbers[a]:
        chart, test = {"across": b, "up": a}, {"question": "groups", "value": a, "group": b}
    elif numbers[b]:
        chart, test = {"across": a, "up": b}, {"question": "groups", "value": b, "group": a}
    else:
        chart, test = {"across": a, "colour": b}, {"question": "relate", "first": a, "second": b}
    return _finding(
        "link",
        group,
        link["columns"],
        in_words(amount, link, schema),
        link["low"],
        target=link["target"],
        chart=chart,
        amounts=_plain(amount),
        inside=link.get("inside"),
        **_sure(link, found),
        next=[{"do": "test", "text": "Test whether it is real", **test}],
    )


def _plain(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_plain(v) for v in value]
    if isinstance(value, datetime.date | datetime.datetime | datetime.time | datetime.timedelta):
        return str(value)
    return value if value is None or isinstance(value, str | bool | int | float) else str(value)


def _about_target(store: Store, table: str, facts: dict[str, dict], understand: str | None) -> list[dict]:
    """The column of interest by itself: a rare yes, or a long tail."""
    fact, out = facts.get(understand or ""), []
    if not fact or (fact["kind"] == "number" and codes.is_label(store, table, understand)):
        return out
    if fact["kind"] == "category" and 2 <= fact["unique"] <= links.OUTCOMES and fact["count"]:
        least = min(fact["top"], key=lambda t: t["count"]) if fact.get("top") else None
        rows = tables.scoped_scan(store, table)[0]
        if least and not counted.is_enough(
            store, table, rows.filter(pl.col(understand).cast(pl.String) == str(least["value"]))
        ):
            return out
        if least and least["count"] / fact["count"] < RARE:
            said = codes.say(codes.codes_of(store, table), understand, [least["value"]])[0]
            if (
                tables.table_types(store, table).get(understand) in core.YES_NO_TYPES
            ):  # as in every other sentence
                said = {"true": "yes", "false": "no"}.get(said.lower(), said)
            text = f"Only {_plural(least['count'], 'row')} of {fact['count']:,} have {understand} = {said}."
            out.append(
                _finding(
                    "rare",
                    2,
                    [understand],
                    text,
                    1 - least["count"] / fact["count"],
                    chart={"across": understand},
                )
            )
    elif fact["kind"] == "number" and abs(fact.get("skew") or 0) > LONG_TAIL and fact["unique"] > 2:
        side = "high" if fact["skew"] > 0 else "low"
        middle, end = fact["quantiles"]["50%"], fact["quantiles"]["95%" if side == "high" else "5%"]
        lf = tables.scoped_scan(store, table)[0]
        if not all(counted.on_both_sides(store, table, lf, understand, [(None, middle), (None, end)])):
            return out
        text = f"A few rows have a very {side} {understand}: the middle value is {show(middle)}, the {'highest' if side == 'high' else 'lowest'} 5% go beyond {show(end)}."
        out.append(_finding("long tail", 2, [understand], text, 0.0, chart={"across": understand}))
    return out


def _two_periods(last: str, now_: float, first: str, then: float) -> dict:
    sides = [
        {"name": "label", "label": last, "value": now_},
        {"name": "label", "label": first, "value": then},
    ]
    return {"across": None, "of": None, "counted": None, "sides": sides}


def _over_time(store: Store, table: str, understand: str | None, schema: pl.Schema) -> list[dict]:
    """The last full month against the one before. A plain count, never a test."""
    try:
        found = explore.last_periods(store, table)
    except PipelineError:
        return []
    before, after = found["before"], found["after"]
    if not (before and after and before["full"] and after["full"]):
        return []
    date = found["date"]
    change = abs(after["rows"] - before["rows"]) / max(before["rows"], 1)
    out = [
        _finding(
            "period",
            4,
            [date],
            f"{after['label']} has {_plural(after['rows'], 'row')}, {before['label']} had {before['rows']:,}. Not tested.",
            change,
            chart={"across": f"{date}:month"},
            amounts=_two_periods(after["label"], after["rows"], before["label"], before["rows"]),
            next=[
                {
                    "do": "change",
                    "text": "Why did it change?",
                    "before": before["formula"],
                    "after": after["formula"],
                }
            ],
        )
    ]
    if understand in schema and schema[understand].is_numeric():
        lf, _ = tables.scoped_scan(store, table)
        parts = [core.filter_rows(lf, p["formula"]) for p in (before, after)]
        if not all(counted.is_enough(store, table, p, pl.col(understand).is_not_null()) for p in parts):
            return out
        means = [
            p.select(pl.col(understand).cast(pl.Float64).fill_nan(None).mean()).collect().item()
            for p in parts
        ]
        if None not in means:
            text = f"The average {understand} is {show(means[1])} in {after['label']} and {show(means[0])} in {before['label']}. Not tested."
            out.append(
                _finding(
                    "period average",
                    4,
                    [date, understand],
                    text,
                    change,
                    amounts=_two_periods(after["label"], means[1], before["label"], means[0]),
                    chart={"across": f"{date}:month", "up": understand, "summary": "mean"},
                    next=[
                        {
                            "do": "change",
                            "text": "Why did it change?",
                            "value": understand,
                            "before": before["formula"],
                            "after": after["formula"],
                        }
                    ],
                )
            )
    return out


def _of_measures(several: list[dict], total: int) -> list[dict]:
    """Results that were entered twice, and tests whose results come in several units."""
    out = []
    for m in several:
        if m["repeats"]:
            first, count = m["repeats"][0], m["repeated"]
            text = f"Entered twice: {first['text']}"
            text += (
                f" {count - 1:,} more {'was' if count == 2 else 'were'} entered twice." if count > 1 else ""
            )
            why = "Only one can be right, or they were taken at different times. All of them stand under each measure."
            weight = count / max(total, 1)
            out.append(
                _finding("entered twice", 1, [m["column"], m["by"]], text, weight, why=why, rows=count)
            )
        for part in m["parts"]:
            if len(units := part.get("units") or []) > 1:
                text = f"The results of {part['label']} come in {len(units)} units: {_several(units)}."
                why = "Their numbers cannot be compared before all have the same unit."
                columns = [m["column"], m["unit"]]
                found = _finding("two units", 1, columns, text, part["rows"] / max(total, 1), why=why)
                out.append(found | {"id": f"{found['id']}-{_short(part['label'])}"})
    return out


def _short(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:6]


def _blank(groups: list[dict]) -> list[dict]:
    """Blanks that are many, or that go with something."""
    out = []
    for g in groups:
        if g["share"] <= MANY_BLANKS and not g["clue"]:
            continue
        text = f"{g['text']} {g['clue']}" if g["clue"] else g["text"]
        step = [{"do": "blanks", "text": "Where are the blanks?"}]
        more = {k: g[k] for k in ("planned", "link") if g.get(k)}
        out.append(
            _finding(
                "blanks",
                5,
                g["columns"],
                text,
                g["share"],
                rows=g["rows"],
                next=step,
                **more,
                **({"why": g["why"]} if g["why"] else {}),
            )
        )
    return out


def _shape(store: Store, table: str, lf: pl.LazyFrame, facts: list[dict], names: list[str]) -> list[dict]:
    """Values far beyond the others, and columns with many labels."""
    out, limits = [], {}
    for f in facts:
        if f["name"] not in names:
            continue
        if f["kind"] == "category" and f["unique"] > MANY_LABELS:
            text = f"The column {f['name']} has {f['unique']:,} different labels."
            out.append(_finding("many labels", 6, [f["name"]], text, 0.0, chart={"across": f["name"]}))
        elif f["kind"] == "number" and f["unique"] > 10:
            low, high = _far(f)
            if low < high and (f["min"] < low or f["max"] > high):
                limits[f["name"]] = (low, high)
    if limits:
        found = (
            lf.select(
                *((pl.col(c) < low).sum().alias(f"{c} low") for c, (low, _) in limits.items()),
                *((pl.col(c) > high).sum().alias(f"{c} high") for c, (_, high) in limits.items()),
            )
            .collect(engine="streaming")
            .row(0, named=True)
        )
        count = {f["name"]: f["count"] for f in facts}
        for c, (low, high) in limits.items():
            below, above = found[f"{c} low"], found[f"{c} high"]
            if not counted.is_enough(store, table, lf.filter((pl.col(c) < low) | (pl.col(c) > high))):
                continue
            sides = [f"below {show(low)}"] * bool(below) + [f"above {show(high)}"] * bool(above)
            verb = "has" if below + above == 1 else "have"
            text = f"{_plural(below + above, 'row')} {verb} a value of {c} far from the others: {' or '.join(sides)}."
            chart = {"across": c, "kind": "box"}
            weight = (below + above) / count[c]
            out.append(_finding("far values", 6, [c], text, weight, rows=below + above, chart=chart))
    return out


def _in_turn(found: list[dict]) -> list[dict]:
    """The best of each class in turn, then the second of each, and so on."""
    classes = [
        sorted((f for f in found if f["class"] == k), key=lambda f: -f["weight"])
        for k in range(1, CLASSES + 1)
    ]
    return [f for turn in itertools.zip_longest(*classes) for f in turn if f]


def _hand_over(store: Store, table: str, findings: list[dict], target: str | None) -> None:
    """What the Model page can take from a finding, with exact settings. Nothing is set before somebody asks for it."""
    if (task := _task(store)) == "analysis":
        return
    for f in findings:
        first, prep = f["columns"][0] if f["columns"] else None, None
        if f["kind"] == "far values" and first != target:
            prep, text = {"outliers": "far"}, "Pull them in for models"
        elif f["kind"] == "many labels" and first != target:
            prep, text = {"categories": "target"}, "Replace each label by its average outcome in models"
        elif f["kind"] == "link" and f["form"] == "curve" and f["target"] == target and first != target:
            prep, text = {"bins": 5}, "Give models five groups of it"
        if prep:
            f["next"].append({"do": "prepare", "text": text, "prep": {"columns": {first: prep}}})
        elif f["kind"] == "long tail" and first == target and task == "regression":
            f["next"].append({"do": "train", "text": "Learn its logarithm", "options": {"log_target": True}})
        elif f["kind"] == "rare" and first == target and task == "classification":
            f["next"].append({"do": "train", "text": "Score by pr_auc", "options": {"metric": "pr_auc"}})


# ---- the overview


def _key(store: Store, table: str, understand: str | None, where: str | None) -> str:
    """Everything that can change an overview."""
    entry = store.table_entry(table)
    path, _, _ = tables.scoped_file(store, table)
    parts = [
        RULES,
        str(path.relative_to(store.path)),
        entry["roles"],
        entry.get("known_before"),
        entry.get("codes"),
        entry.get("measures"),
        _task(store),
        understand,
        _split(store, table),
        *([counted.least(store), counted.people(store, table)] if counted.least(store) else []),
        *([where] if where else []),
        *([{"unsure": unsure}] if (unsure := tables.unsure(store, table)) else []),
    ]
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()[:16]


def _split(store: Store, table: str) -> str | None:
    active = store.manifest().get("active_split")
    return active["id"] if active and active["table"] == table else None


def _locked(store: Store, table: str) -> str | None:
    """Which rows of the table are test rows of other tables. A person's yes changes nothing about that."""
    held = {k: v for k, v in (store.table_entry(table).get("locked") or {}).items() if k != "fine"}
    return tables.digest([tables.lock_of(store, table), held]) if held else tables.lock_of(store, table)


def _place(store: Store, table: str, understand: str | None, where: str | None = None):
    return samples.folder(store) / f"{table}-{_key(store, table, understand, where)}.json"


def _asked(store: Store, table: str, understand: str | None) -> str | None:
    schema = tables.scoped_scan(store, table)[0].collect_schema()
    if understand is None:
        target, _ = _target(store, table)
        return target if target in schema and not _asleep(store, table) else None
    if understand not in schema or understand == ROW:
        raise PipelineError(f"No column named '{understand}'.", "column_missing")
    if understand == _target(store, table)[0] and _asleep(store, table):
        raise PipelineError("Set test rows aside, then see what goes with the target.", "no_split")
    return understand


def _only_where(store: Store, table: str, where: str | None) -> str | None:
    """The filter as it is kept, or nothing. The target must not choose rows before test rows are set aside."""
    where = (where or "").strip() or None
    if where:
        schema = tables.scoped_scan(store, table)[0].collect_schema()
        target = _target(store, table)[0]
        if target in core.formula_columns(where) and _asleep(store, table):
            raise PipelineError("Set test rows aside, then filter by the target.", "no_split")
        core.filter_rows(pl.LazyFrame(schema=schema), where)  # says what is wrong with it
    return where


def overview(
    store: Store,
    table: str,
    understand: str | None = None,
    where: str | None = None,
    *,
    progress: Progress = silent,
) -> dict:
    """What is in a table: at most eight findings, each with how sure it is and where it leads, and the facts of every
    column. `understand` is the column whose links come first; a project that predicts takes its target once test rows
    are set aside. With `where`, only of the rows for which this formula is true."""
    understand, where = _asked(store, table, understand), _only_where(store, table, where)
    place = _place(store, table, understand, where)
    if place.is_file():  # it was counted when it was made: the same rows for the same kind of reader
        counted.note(table, ["kept"])
        return _shown(store, read_json(place))
    if where:
        progress("Reading only the rows of the filter")
    with tables.only_rows(table, where):
        result = _look(store, table, understand, where, progress)
    result = _about(result, where)
    write_json(place, result | ({"small_groups_out": True} if counted.least(store) else {}))
    return _shown(store, result)


def alike_within(lf: pl.LazyFrame, person: str | None, facts: list[dict]) -> dict:
    """How many rows count for as much as one row would if every row came from another person: for each count that an
    overview gives, and at most (`rows`). Next month's count can only be compared with this known."""
    if not person:
        return {}
    marks = {}
    for f in facts:
        c = pl.col(f["name"])
        if f["name"] == person:
            continue
        if f["missing"] and f["count"]:
            marks[f"blanks {f['name']}"] = c.is_null()
        if f["kind"] == "number" and f["unique"] > 10:
            low, high = _far(f)
            if low < high and (f["min"] < low or f["max"] > high):
                marks[f"far values {f['name']}"] = (c < low) | (c > high)
        elif f["kind"] == "category" and 2 <= f["unique"] <= links.OUTCOMES and f.get("top"):
            least = min(f["top"], key=lambda t: t["count"])
            marks[f"rare {f['name']}"] = c.cast(pl.String) == str(least["value"])
    names = list(marks)
    each = (
        lf.filter(pl.col(person).is_not_null())
        .group_by(person)
        .agg(pl.len().alias("__rows"), *(marks[k].sum().alias(f"__m{i}") for i, k in enumerate(names)))
        .collect(engine="streaming")
    )
    rows = each["__rows"].to_numpy().astype(float)
    if len(rows) < 2:
        return {}
    most, out = float((rows**2).sum() / rows.sum()), {}
    for i, name in enumerate(names):
        marked = each[f"__m{i}"].to_numpy().astype(float)
        share = marked.sum() / rows.sum()
        if 0 < share < 1:
            apart = ((marked - share * rows) ** 2).sum() / (share * (1 - share) * rows.sum())
            out[name] = float(max(apart * len(rows) / (len(rows) - 1), 1.0))
    return {"persons": len(rows), "rows": most, "each": out}


def _far(fact: dict) -> tuple[float, float]:
    """The limit "far" of the preparation."""
    q1, q3 = fact["quantiles"]["25%"], fact["quantiles"]["75%"]
    return q1 - 3 * (q3 - q1), q3 + 3 * (q3 - q1)


def _about(result: dict, where: str | None) -> dict:
    """Every finding says of which rows it is, and its next steps ask about the same rows."""
    if not where:
        return result | {"where": None}
    findings = []
    for f in result["findings"]:
        same = _named(f["kind"], f["columns"], f.get("target"))
        named = _named(f["kind"], f["columns"], f.get("target"), where)
        steps = []
        for step in f["next"]:
            if step["do"] == "test":
                step = step | {"where": where}
            elif step["do"] == "change":
                step = (
                    step | {k: f"({step[k]}) and ({where})" for k in ("before", "after")} | {"where": where}
                )
            steps.append(step)
        chart = {"chart": f["chart"] | {"where": where}} if f.get("chart") else {}
        findings.append(f | {"id": f["id"].replace(same, named), "where": where, "next": steps} | chart)
    return result | {"where": where, "findings": findings}


def _look(store: Store, table: str, understand: str | None, where: str | None, progress: Progress) -> dict:
    target, _ = _target(store, table)
    if sources := tables.unsure(store, table):
        return _wait(store, table, understand, sources, progress)
    chosen = core.formula_columns(where) if where else set()
    progress("Picking some rows for a quick look")
    samples.prepare(store, table)
    facts = profile(store, table, progress=progress)
    lf, scope = tables.scoped_scan(store, table)
    schema, by_name = lf.collect_schema(), {f["name"]: f for f in facts["columns"]}
    progress("Looking for links between columns")
    found = strongest(store, table, facts["columns"], understand)
    mixed = measures.mixed(store, table)
    own = None if (understand or target) in mixed else understand or target
    findings = _about_target(store, table, by_name, own) + _together(
        store, table, _said(store, table, lf), found
    )
    progress("Looking for faults")
    suggested = clean.suggest(store, table)
    findings += _wrong(suggested, facts["columns"], scope["total"], chosen)
    several = measures.describe(store, table, found["person"]) if mixed else []
    findings += _of_measures(several, scope["total"])
    findings += _over_time(store, table, None if understand in mixed else understand, schema)
    progress("Looking at the blanks")
    findings += _blank(blanks.look(store, table, suggested, facts["columns"]))
    usable, _ = _comparable(store, table, facts["columns"], set())
    usable = [c for c in usable if not codes.is_label(store, table, c)]
    findings += _shape(store, table, lf, facts["columns"], usable)
    findings = _in_turn(findings)
    _hand_over(store, table, findings, target)
    person = tables.person_of(store, table, lf)
    several_in_one, unseen = measures.look(store, table, facts["columns"], person)
    if unseen:
        found["notes"].append(
            f"{_plural(unseen, 'column')} may hold several measures and {'was' if unseen == 1 else 'were'} not looked at closer, "
            "because it would take too long."
        )
    questions = _questions(store, table, facts, several_in_one, person, target)
    more = {"columns": facts["columns"], "maybe_codes": facts["maybe_codes"], "questions": questions}
    more["measures"] = several
    more["could_predict"] = []
    if not target and not understand:
        leave = set(tables.derived_columns(store, table)) | set(mixed)
        goes: dict[str, int] = {}
        for link in found["links"]:
            for c in link["columns"]:
                goes[c] = goes.get(c, 0) + 1
        roles = store.table_entry(table)["roles"]
        more["could_predict"] = could_predict(facts["columns"], roles, leave, goes)
    more["alike"] = alike_within(lf, person, facts["columns"])
    return _put_together(store, table, understand, scope, found, findings) | _plain(more)


def _wait(store: Store, table: str, understand: str | None, sources: list[str], progress: Progress) -> dict:
    """No finding about a table that can show locked test rows, until a person says that it is fine."""
    facts = profile(store, table, progress=progress)
    _, scope = tables.scoped_scan(store, table)
    whose, found = " and ".join(sources), {"links": [], "pairs": 0, "notes": []}
    question = {
        "kind": "unsure",
        "columns": [],
        "text": f"May {table} be explored with test rows of {whose}?",
        "why": f"It was made before test rows of {whose} were set aside, and uses the column to predict in "
        "another form, so the app cannot tell which rows to leave out. Best make the table again: then it comes without them. "
        "Findings about it now would spoil the last check of a model.",
        "answers": [{"text": "Yes, show the findings", "action": "may_explore", "params": {}}],
    }
    question["id"] = _named("unsure", sources, None)
    more = {
        "columns": facts["columns"],
        "maybe_codes": [],
        "questions": [question],
        "measures": [],
        "could_predict": [],
    }
    out = _put_together(store, table, understand, scope, found, []) | _plain(more)
    return out | {"nothing": f"Nothing is said about {table} yet, because it can show test rows of {whose}."}


def first_look(
    store: Store, table: str, understand: str | None = None, where: str | None = None
) -> dict | None:
    """An answer within a few seconds for a large table: the columns and their links in 20,000 rows. Without what needs
    every row, such as odd values and counts. None when the table is so small that the overview is as quick, or when no
    rows of it were set apart yet. Nothing of it is kept."""
    understand, where = _asked(store, table, understand), _only_where(store, table, where)
    with tables.only_rows(table, where):
        result = _first(store, table, understand)
    return _shown(store, _about(result, where)) if result else None


def _first(store: Store, table: str, understand: str | None) -> dict | None:
    lf, scope = tables.scoped_scan(store, table)
    if scope["total"] <= FIRST or not samples.ready(store, table) or tables.unsure(store, table):
        return None
    schema, types = lf.collect_schema(), tables.table_types(store, table)
    names = [c for c in schema if c != ROW]
    some = samples.some_rows(store, table, names, FIRST)
    facts = [{"name": c, "type": types.get(c, "derived"), **describe(some[c])} for c in names]
    found = strongest(store, table, facts, understand, FIRST)
    findings = _in_turn(_together(store, table, _said(store, table, some.lazy()), found))
    _hand_over(store, table, findings, _target(store, table)[0])
    more = {"columns": facts, "maybe_codes": [], "questions": [], "first": some.height}
    return _put_together(store, table, understand, scope, found, findings) | _plain(more)


def _said(store: Store, table: str, lf: pl.LazyFrame) -> pl.LazyFrame:
    """The rows with the names of codes, for the sentences."""
    known = codes.codes_of(store, table)
    return codes.named(lf, known, list(known), in_order=True)


def _together(store: Store, table: str, lf: pl.LazyFrame, found: dict) -> list[dict]:
    """The findings about links: with the column to understand, between others, and families that say the same."""
    schema, families = lf.collect_schema(), found.get("families", [])
    apart = [k for k in found["links"] if not any(set(k["columns"]) <= set(f) for f in families)]
    out = [_link_finding(store, table, lf, schema, k, found, 2) for k in found.get("with", [])[:4]]
    out += [_link_finding(store, table, lf, schema, k, found, 3) for k in apart[:4]]
    for names in families:
        text = f"The columns {_several(names)} say nearly the same."
        out.append(
            _finding("family", 3, names, text, ALIKE, next=[{"do": "together", "text": "See them together"}])
        )
    return out


def _put_together(
    store: Store, table: str, understand: str | None, scope: dict, found: dict, findings: list[dict]
) -> dict:
    target, _ = _target(store, table)
    roles = store.table_entry(table)["roles"].items()
    unused = [
        f"The column {c} is not used: here each row counts once." for c, role in roles if role == "weight"
    ]
    result = {
        "table": table,
        "rules": RULES,
        "made": now(),
        "split": _split(store, table),
        "locked": _locked(store, table),
        "made_of": tables.fingerprint(store, table),
        "understand": understand,
        "target": target,
        "asleep": bool(target) and _asleep(store, table),
        "scope": scope,
        "findings": findings,
        "nothing": _nothing(found, understand),
        "links": found["links"],
        "families": found.get("families", []),
        "with": found.get("with", []),
        "looked": {
            k: found.get(k)
            for k in (
                "pairs",
                "too_few",
                "smallest",
                "columns",
                "not_ranked",
                "rows",
                "used",
                "person",
                "most_rows",
                "in_order",
                "with_compared",
                "with_smallest",
                "found",
                "with_found",
            )
        },
        "notes": found["notes"] + found.get("with_notes", []) + unused,
    }
    return _plain(result)


def kept_overview(
    store: Store, table: str, understand: str | None = None, old: bool = False, where: str | None = None
) -> dict | None:
    """The overview of the table as it is now, if it was made before. With `old`, the last one from before a change
    will do and is marked; not one from before another split, because it may tell of rows that are test rows now."""
    understand, where = _asked(store, table, understand), _only_where(store, table, where)
    place = _place(store, table, understand, where)
    if place.is_file():  # it was counted when it was made: the same rows for the same kind of reader
        counted.note(table, ["kept"])
        return _shown(store, read_json(place))
    earlier = [read_json(p) for p in samples.folder(store).glob(f"{table}-*.json")] if old else []
    same = [
        e
        for e in earlier
        if e.get("small_groups_out", False) == bool(counted.least(store))  # an assistant's has fewer findings
        and (e["table"], e["understand"], e.get("where"), e["split"], e.get("locked"))
        == (table, understand, where, _split(store, table), _locked(store, table))
    ]
    return _shown(store, max(same, key=lambda e: e["made"])) | {"old": True} if same else None


def _questions(
    store: Store, table: str, facts: dict, several: list[dict], person: str | None, target: str | None
) -> list[dict]:
    """What only a person knows and what changes the findings, the most important first, each with its answers."""
    out = []
    for one in several:
        column, by, (low, high) = one["column"], one["by"], one["example"]
        out.append(
            {
                "kind": "measures",
                "columns": [column, by],
                "text": f"Is {column} something else for each {by}?",
                "why": f"The middle value is {show(low['median'])} for {low['label']} and {show(high['median'])} for "
                f"{high['label']}. If these are different measures, an average of all of them says nothing.",
                "answers": [
                    {
                        "text": f"Yes, one measure per {by}",
                        "action": "measures",
                        "params": {"columns": {column: by}},
                    },
                    {
                        "text": "No, it is one measure",
                        "action": "measures",
                        "params": {"columns": {column: False}},
                    },
                ],
            }
        )
    if person and store.table_entry(table)["roles"].get(person) != "group":
        fact = next(f for f in facts["columns"] if f["name"] == person)
        out.append(
            {
                "kind": "together",
                "columns": [person],
                "text": f"Do the rows with the same {person} belong together?",
                "why": f"{fact['unique']:,} different values stand in {fact['count']:,} rows. Rows of one person or thing "
                "are alike, so they count for less, and a model must not be tested on something it has seen.",
                "answers": [
                    {
                        "text": "Yes, keep them together",
                        "action": "roles",
                        "params": {"roles": {person: "group"}},
                    }
                ],
            }
        )
    for w in facts["warnings"]:
        if w["kind"] != "answer":
            continue
        column = w["column"]
        out.append(
            {
                "kind": "answer",
                "columns": [column],
                "text": f"Do you know {column} before {target}?",
                "why": f"{w['evidence']} If you only learn it afterwards, it says nothing about a new row.",
                "answers": [
                    {
                        "text": "Yes, I know it before",
                        "action": "known_before",
                        "params": {"columns": [column]},
                    },
                    {
                        "text": "No, leave it out",
                        "action": "roles",
                        "params": {"roles": {column: "ignore"}},
                    },
                ],
            }
        )
    for q in out:
        q["id"] = hashlib.sha256(json.dumps([q["kind"], q["columns"], target]).encode()).hexdigest()[:10]
    return out


def _shown(store: Store, result: dict) -> dict:
    """What a door shows of an overview: at most eight findings, without those that were set aside."""
    aside = store.table_entry(result["table"]).get("aside", {})
    left = [f for f in result["findings"] if not _still_aside(aside.get(f["id"]), f, result["made_of"])]
    gone = len(result["findings"]) - len(left)
    nothing = None if left else f"Nothing else stands out. {gone} set aside." if gone else result["nothing"]
    more = len(left) - SHOWN
    later = {k for k, kept in aside.items() if kept["made_of"] == result["made_of"]}
    open_ = [q for q in result["questions"] if q["id"] not in later]
    shown = {"findings": left[:SHOWN], "more": max(more, 0), "aside": gone, "nothing": nothing}
    return {k: v for k, v in {**result, **shown, "questions": open_}.items() if k != "alike"}


def _still_aside(kept: dict | None, finding: dict, made_of: str) -> bool:
    """It comes back only when the table changed and the finding is now stronger or weaker than it was."""
    if not kept:
        return False
    return (
        kept["made_of"] == made_of
        or kept["low"] <= finding.get("strength", finding["weight"]) <= kept["high"]
    )


def set_aside(
    store: Store,
    table: str,
    finding: str,
    understand: str | None = None,
    aside: bool = True,
    where: str | None = None,
    revision=None,
) -> dict:
    """Leave a finding out of the overview of this table from now on, or take that back. An open question can be set
    aside too, and comes again when the table changes."""
    if aside:
        place = _place(store, table, _asked(store, table, understand), _only_where(store, table, where))
        made = read_json(place) if place.is_file() else {"findings": [], "questions": []}
        found = next((f for f in [*made["findings"], *made["questions"]] if f["id"] == finding), None)
        if not found:
            raise PipelineError("This finding is not in the overview of the table as it is now.", "not_found")
        low, high = found.get("low"), found.get("high")
        if low is None and "weight" in found:
            low, high = 0.8 * found["weight"], 1.25 * found["weight"]
        note = {
            "date": now(),
            **({} if low is None else {"low": low, "high": high}),
            "made_of": made["made_of"],
            "columns": found["columns"],
            # A new name for one of the columns gives the finding another id.
            **(
                {k: found[k] for k in ("kind", "target", "where") if found.get(k)}
                if "weight" in found
                else {}
            ),
        }

    def change(manifest: dict) -> None:
        entry = manifest["tables"][table]
        if aside:
            entry.setdefault("aside", {})[finding] = note
        elif not entry.get("aside", {}).pop(finding, None):
            raise PipelineError("This finding was not set aside.", "not_found")

    store.table_entry(table)
    store.update(change, revision)
    return {"aside": sorted(store.table_entry(table).get("aside", {}))}


def looked_at(store: Store, table: str, first: str, second: str) -> int:
    """How many pairs an overview compared before it listed this one, or 0 when no overview listed it."""
    pair, most = {first, second}, 0
    folder = store.path / "overviews"
    for path in folder.glob("*.json") if folder.is_dir() else []:
        made = read_json(path)
        if made["table"] != table:
            continue
        for links_, compared in (
            (made["links"], made["looked"]["pairs"]),
            (made["with"], made["looked"]["with_compared"]),
        ):
            if any(set(k["columns"]) == pair for k in links_):
                most = max(most, compared or 0)
    return most


def same_rows(store: Store, table: str, first: str, second: str) -> str | None:
    """What a test must say when its question came from the overview."""
    if not (pairs := looked_at(store, table, first, second)):
        return None
    return (
        f"This question came from looking at {_plural(pairs, 'pair')} in the same rows. "
        "The p-value does not confirm it."
    )


def _nothing(found: dict, understand: str | None) -> str:
    if understand:
        return f"Nothing stands out. {_plural(found.get('with_compared') or 0, 'column')} were compared with {understand}."
    return f"Nothing stands out. {_plural(found['pairs'], 'pair')} of columns were compared."
