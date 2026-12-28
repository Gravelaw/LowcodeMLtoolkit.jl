"""Which columns are blank together, and what goes with it.

Filling a blank is fair when the rows with a blank are like the others. So every group of columns that share their
blanks is compared with all other columns, in the way of links.py. A lab value that was only taken at some visits is
blank by plan, and is said to be."""

from __future__ import annotations

import numpy as np
import polars as pl

from . import codes, links, measures, samples
from . import data as tables
from .portable import ROW
from .project import Store

SHARED = 0.95  # of their blank rows, before columns are one group
FEWEST = 20  # blanks, and values, below which nothing is compared
ALMOST = 0.02  # a few values where a blank was planned do not matter
PLAN = 20  # different values, such as visits, that can say where a column is filled
GROUPS = 60
_BLANK = "__blank"


def together(df: pl.DataFrame, groups: list[dict]) -> list[dict]:
    """Groups of columns that are blank in the very same rows, joined when they share nearly all of them."""
    alone = [g for g in groups if not g["together"]]
    left = sorted((g for g in groups if g["together"]), key=lambda g: -g["rows"])
    if len(left) < 2:
        return groups
    masks = np.stack([df[g["columns"][0]].is_null().to_numpy() for g in left], 1).astype(np.float32)
    both = masks.T @ masks
    size = np.diag(both)
    shared = both / np.maximum(size[:, None] + size[None, :] - both, 1)
    out, used = [], set()
    for i, group in enumerate(left):
        if i in used:
            continue
        mine = [j for j in range(len(left)) if j not in used and (j == i or shared[i, j] >= SHARED)]
        used |= set(mine)
        parts = [left[j] for j in mine]
        columns = [c for part in parts for c in part["columns"]]
        weight = sum(len(part["columns"]) * part["share"] for part in parts) / len(columns)
        out.append({**group, "columns": columns, "share": weight, "nearly": len(parts) > 1})
    return sorted([*out, *alone], key=lambda g: -g["share"])


def _planned(lf: pl.LazyFrame, column: str, few: list[str]) -> tuple[str, list, list] | None:
    """A column of which every value says whether `column` is blank there: its values with and without."""
    for by in few:
        if by == column:
            continue
        seen = lf.group_by(by).agg(pl.len().alias("__rows"), pl.col(column).is_null().mean().alias("__share"))
        seen = seen.drop_nulls(by).sort(by).collect(engine="streaming")
        shares = seen["__share"].to_numpy()
        if seen.height < 2 or not ((shares <= ALMOST) | (shares >= 1 - ALMOST)).all():
            continue
        if seen["__rows"].min() < links.SMALL:
            continue
        filled, bare = seen.filter(pl.col("__share") <= ALMOST), seen.filter(pl.col("__share") > ALMOST)
        if filled.height and bare.height:
            return by, filled[by].to_list(), bare[by].to_list()
    return None


def _either(values: list[str], most: int = 6) -> str:
    if len(values) > most:
        return f"one of {len(values)} values, such as {values[0]}"
    return values[0] if len(values) == 1 else f"{', '.join(values[:-1])} or {values[-1]}"


def look(store: Store, table: str, suggested: dict, facts: list[dict]) -> list[dict]:
    """Every group of columns with blanks, with what its blanks go with. `suggested` is what cleaning found."""
    from . import overview as view

    groups = [g for f in suggested["found"] if f["kind"] == "blanks" for g in f["groups"]]
    if not groups:
        return []
    lf, _ = tables.scoped_scan(store, table)
    target, event = view._target(store, table)
    hidden = {c for c in (target, event) if c} if view._asleep(store, table) else set()
    names, _ = view._comparable(store, table, facts, hidden)
    schema = lf.collect_schema()
    person, moment = tables.person_of(store, table, lf), view._in_order(store, table, lf)
    first = [g["columns"][0] for g in groups]
    read = [*names, *first, *([person] if person else []), *([moment] if moment else [])]
    some = samples.some_rows(store, table, list(dict.fromkeys(read)), view.FINAL)
    groups = together(some, groups)
    known = codes.codes_of(store, table)
    words = [c for c, e in known.items() if e["kind"] == "labels" and c in some.columns]
    whole, df, _ = view._side_by_side(some.with_columns(pl.col(words).cast(pl.String)), names, person, moment)
    different = {f["name"]: f["unique"] for f in facts}
    labels = set(measures.mixed(store, table).values())
    few = [c for c in schema if c != ROW and c not in hidden and 2 <= different.get(c, 0) <= PLAN]
    few.sort(key=lambda c: (c not in labels, not measures._MOMENT.search(c), different[c]))
    looked, found = [], []
    for number, group in enumerate(groups[:GROUPS]):
        lead = group["columns"][0]
        blank = next(f["missing"] for f in facts if f["name"] == lead)
        rows = blank + next(f["count"] for f in facts if f["name"] == lead)
        if not group["together"] or blank < FEWEST or rows - blank < FEWEST:
            continue
        if plan := _planned(lf, lead, few):
            by, filled, bare = plan
            said = [codes.say(known, by, [view._text(v) for v in side]) for side in (filled, bare)]
            group["planned"] = {"by": by, "filled": said[0], "blank": said[1]}
        elif whole:
            mask = df[lead].is_null()
            if mask.sum() < FEWEST or (~mask).sum() < FEWEST:
                continue
            for i, link in enumerate(links.with_target(whole, mask)):
                if link.counts and names[i] not in group["columns"]:
                    looked.append((number, i))
                    found.append(link)
    if found:
        shown = links.listed(*(np.array([getattr(k, a) for k in found]) for a in ("strength", "p", "counts")))
        best: dict[int, int] = {}
        for at in np.argsort(-shown.low, kind="stable"):
            if shown.kept[at]:
                best.setdefault(looked[at][0], int(at))
        named = view._said(store, table, lf)
        for number, at in best.items():
            column = names[looked[at][1]]
            link = _in_amounts(
                store, table, view, named, groups[number], column, found[at], shown, at, different
            )
            if link["sides"]:  # an assistant gets none where a side is about a few people
                groups[number]["link"] = link
    for group in groups:
        group["compared"] = len(names)
        group["text"], group["clue"], group["why"] = _words(view, group)
    return groups


def _in_amounts(
    store, table, view, lf: pl.LazyFrame, group: dict, column: str, link, shown, at: int, different: dict
):
    """How often the group is blank for low and high values of the other column, or for two of its labels."""
    rows = lf.with_columns(pl.col(group["columns"][0]).is_null().alias(_BLANK))
    if different.get(column, 0) <= PLAN and not rows.collect_schema()[column].is_temporal():
        rows = rows.with_columns(pl.col(column).cast(pl.String))
    amount = view.amounts(
        store, table, rows, {"columns": [column, _BLANK], "target": _BLANK, "form": "groups"}
    )
    return {
        "column": column,
        "strength": round(float(link.strength), 4),
        "low": round(float(shown.low[at]), 4),
        "high": round(float(shown.high[at]), 4),
        "sides": view._plain(amount["sides"]),
    }


def _words(view, group: dict) -> tuple[str, str | None, str | None]:
    """The blanks of a group in one sentence, what goes with them, and what that means for filling."""
    columns, share = group["columns"], view._share(group["share"])
    many = len(columns) > 1
    if not many:
        text = f"The column {columns[0]} is blank in {share} of the rows."
    elif group["together"]:
        nearly = "nearly " if group.get("nearly") else ""
        text = f"The columns {view._several(columns)} are blank in {nearly}the same rows: {share} of all."
    else:
        text = (
            f"The columns {view._several(columns)} are blank in different rows: {share} of all, on average."
        )
    if plan := group.get("planned"):
        clue = (
            f"{'They are' if many else 'It is'} only filled where {plan['by']} is {_either(plan['filled'])}."
        )
        return text, clue, "That looks planned. Filling would make up values that nobody measured."
    if link := group.get("link"):
        why = "The rows with a blank are not like the others, so an average of all rows is a poor guess for them."
        if not link["sides"]:
            return text, f"It goes with {link['column']}.", why
        one, two = sorted(link["sides"], key=lambda s: -s["value"])
        many_, few_ = view._out_of(one["value"], two["value"])

        def where(side: dict) -> str:
            if side["name"] == "label":
                return f"{link['column']} {view._text(side['label'])}"
            return f"{link['column']} {side['end']} or {'more' if side['name'] == 'highest' else 'less'}"

        last = where(two).removeprefix(f"{link['column']} ")
        verb = "They are" if many else "It is"
        return text, f"{verb} blank in {many_} rows with {where(one)}, in {few_} with {last}.", why
    return text, None, None


def patterns(store: Store, table: str, progress=lambda stage, share=None: None) -> dict:
    """The groups of columns with blanks for the page, Python and the command line."""
    from . import clean
    from .profile import profile

    tables.wait_for_yes(store, table)
    progress("Reading the table")
    facts = profile(store, table, progress=progress)
    progress("Looking for blanks")
    groups = look(store, table, clean.suggest(store, table), facts["columns"])
    out = [{k: v for k, v in g.items() if k != "together"} for g in groups]
    quiet = [g for g in out if not g["clue"]]
    note = "No other column says which rows are blank. That does not prove that it is chance."
    return {"table": table, "groups": out, "note": note if quiet else None, "scope": facts["note"]}
