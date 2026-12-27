"""What there is to know about one column, or about two of them, below the chart that shows them."""

from __future__ import annotations

import numpy as np
import polars as pl

from . import blanks, clean, codes, explore, inside, links, measures, overview, samples
from . import data as tables
from . import portable as core
from .portable import PipelineError
from .profile import profile
from .project import Progress, Store, silent
from .stats import show

PARTNERS = 5
BESIDE = 20  # columns in whose groups a link is looked at again


def about(
    store: Store,
    table: str,
    column: str,
    second: str | None = None,
    where: str | None = None,
    *,
    progress: Progress = silent,
) -> dict:
    """One column: its blanks, odd values, the five columns that go with it most and its last months. With `second`,
    how strongly the two go together, in one sentence, and whether that is more than chance."""
    tables.wait_for_yes(store, table)
    where = overview._only_where(store, table, where)
    with tables.only_rows(table, where):
        lf, scope = tables.scoped_scan(store, table)
        schema = lf.collect_schema()
        for name in filter(None, (column, second)):
            if name not in schema or name == core.ROW:
                raise PipelineError(f"No column named '{name}'.", "column_missing")
        if second == column:
            raise PipelineError("Choose two different columns.", "usage")
        asleep = overview._asleep(store, table)
        target = overview._target(store, table)[0]
        if second:
            if asleep and target in (column, second):
                text = f"Set test rows aside, then see how strongly {target} goes with the other column."
                return {"columns": [column, second], "link": None, "note": text, "scope": scope}
            return _two(store, table, lf, column, second) | {"scope": scope, "where": where}
        progress("Reading the column")
        found = _one(store, table, lf, scope, column, asleep and column == target, progress)
        return found | {"scope": scope, "where": where}


def _one(store: Store, table: str, lf, scope: dict, column: str, waits: bool, progress: Progress) -> dict:
    samples.prepare(store, table)
    facts = profile(store, table, progress=progress)
    fact = next(f for f in facts["columns"] if f["name"] == column)
    out: dict = {"columns": [column], "note": None, "blanks": None, "odd": [], "with": [], "time": None}
    progress("Looking for faults")
    suggested = clean.suggest(store, table)
    if fact["missing"]:
        share = overview._share(fact["missing"] / max(scope["total"], 1))
        text = f"Blank in {overview._plural(fact['missing'], 'row')}, {share} of all."
        groups = [
            f | {"groups": [g for g in f["groups"] if column in g["columns"]]}
            for f in suggested["found"]
            if f["kind"] == "blanks"
        ]
        seen = blanks.look(store, table, {"found": groups}, facts["columns"]) if groups else []
        clue = next((g["clue"] for g in seen if g["clue"]), None)
        out["blanks"] = f"{text} {clue}" if clue else text
    skip = {"blanks", "no target"}
    out["odd"] = [f["text"] for f in suggested["found"] if f["kind"] not in skip and column in f["columns"]][
        :3
    ]
    mixed, usable = (
        measures.mixed(store, table),
        overview._comparable(store, table, facts["columns"], set())[0],
    )
    if column in usable and not codes.is_label(store, table, column):
        shape = overview._shape(store, table, lf, facts["columns"], [column])
        out["odd"] += [f["sentence"] for f in shape if f["sentence"] not in out["odd"]][:2]
    if waits:
        out["note"] = f"Set test rows aside, then see what goes with {column}."
    elif column in mixed:
        out["note"] = f"{column} is something else for each {mixed[column]}, so nothing is compared with it."
    elif column in usable:
        progress("Looking for columns that go with it")
        found = overview.strongest(store, table, facts["columns"], column)
        out["compared"] = found.get("with_compared") or 0
        for link in found.get("with", [])[:PARTNERS]:
            other = next(c for c in link["columns"] if c != column)
            out["with"].append(
                {k: link[k] for k in ("strength", "low", "high", "word", "inside")} | {"column": other}
            )
    if column in usable:
        out["time"] = _lately(store, table, lf, column, fact)
    return overview._plain(out)


def _lately(store: Store, table: str, lf: pl.LazyFrame, column: str, fact: dict) -> dict | None:
    """The last full month against the one before: the average of a number, or the share of its most frequent label."""
    try:
        found = explore.last_periods(store, table)
    except PipelineError:
        return None
    before, after, date = found["before"], found["after"], found["date"]
    if column == date or not (before and after and before["full"] and after["full"]):
        return None
    dtype, chart = lf.collect_schema()[column], {"across": f"{date}:month"}
    if dtype.is_numeric() and not codes.is_label(store, table, column):
        value, chart = (
            pl.col(column).cast(pl.Float64).fill_nan(None).mean(),
            chart | {"up": column, "summary": "mean"},
        )
        name, say = f"The average {column}", show
    elif fact.get("top"):
        most = fact["top"][0]["value"]
        value, chart = (pl.col(column).cast(pl.String) == str(most)).mean(), chart | {"colour": column}
        said = codes.say(codes.codes_of(store, table), column, [str(most)])[0]
        name, say = f"The share of {column} = {said}", lambda v: f"{v:.0%}"
    else:
        return None
    then, now = (core.filter_rows(lf, p["formula"]).select(value).collect().item() for p in (before, after))
    if then is None or now is None:
        return None
    text = f"{name} is {say(now)} in {after['label']} and {say(then)} in {before['label']}. Not tested."
    return {"text": text, "chart": chart}


def _two(store: Store, table: str, lf: pl.LazyFrame, first: str, second: str) -> dict:
    """The one measure for links, for this pair alone. An overview that listed the pair compared many, and says so."""
    pair = [first, second]
    out: dict = {"columns": pair, "link": None, "note": None, "text": None, "inside": None, "test": None}
    mixed = measures.mixed(store, table)
    if by := next((mixed[c] for c in pair if c in mixed), None):
        return out | {"note": f"One of them is something else for each {by}, so they are not compared."}
    facts = profile(store, table)["columns"]
    names, why = overview._comparable(store, table, facts, set())
    if gone := next((c for c in pair if c not in names), None):
        return out | {"note": f"{gone} is not compared with others. {why[gone]}"}
    schema = lf.collect_schema()
    person, moment = tables.person_of(store, table, lf), overview._in_order(store, table, lf)
    if schema[first].is_temporal() or schema[second].is_temporal() or moment in pair:
        return out  # over time everything moves together
    others = [c for c in names if c not in pair and c != overview._target(store, table)[0]]
    few = [f["name"] for f in facts if f["name"] in others and f["unique"] <= links.LABELS][:BESIDE]
    dated = [c for c in schema if schema[c].is_temporal()][:1]
    read = [*pair, *few, *dated, *(c for c in (person, moment) if c)]
    some = samples.some_rows(store, table, list(dict.fromkeys(read)), overview.FINAL)
    words = [
        c for c, e in codes.codes_of(store, table).items() if e["kind"] == "labels" and c in some.columns
    ]
    some = some.with_columns(pl.col(words).cast(pl.String))
    whole, df, per = overview._side_by_side(some, pair, person, moment)
    if whole is None:
        return out | {"note": f"Too few different values of {person} to say how strongly they go together."}
    found = links.measure(whole, 0, 1)
    if not found.counts or np.isnan(found.p):
        return out | {"note": "Too few rows have both to say how strongly they go together."}
    shown = links.listed(*(np.array([getattr(found, a)]) for a in ("strength", "p", "counts")))
    kept = bool(shown.kept[0])
    link = overview._link(
        pair, found.strength, shown.low[0], shown.high[0], found.counts, found.form, df, None, kept
    )
    if kept:
        link["inside"] = inside.notes(df, whole, [(0, 1)], [*few, *dated])[0]
    named = overview._said(store, table, lf)
    rows = {"most_rows": per, "used": df.height, "rows": df.height}
    said = overview._link_finding(store, table, named, named.collect_schema(), link, rows, 3)
    out |= {k: said[k] for k in ("word", "hint", "rows")}
    test = said["next"][0]
    out["test"] = (
        {"q": "groups", "a": test["value"], "b": test["group"]}
        if test["question"] == "groups"
        else {"q": "relate", "a": first, "b": second}
    )
    more = "" if kept else " A difference this small, or larger, comes up by chance too."
    return overview._plain(
        out | {"link": link, "text": f"{said['sentence']}{more}", "inside": link.get("inside")}
    )
