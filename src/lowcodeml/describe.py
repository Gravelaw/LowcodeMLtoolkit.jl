"""The first table of a study: one row per column, one figure per group.

It describes and tests nothing unless asked. A person with several rows counts once.
"""

from __future__ import annotations

import math

import numpy as np
import polars as pl

from . import codes, counted, stats, testlog
from . import data as tables
from .explore import doubts, filtered, groups_of
from .portable import PipelineError
from .project import Store

USUAL_COLUMNS, MOST_COLUMNS, MOST_GROUPS = 15, 50, 6
MOST_LABELS = 20  # a column with more is described by how many different values it has
ALIKE = 0.1  # a standardized difference below this is usually taken for no difference
FEW = 5  # a cell with fewer rows can identify a person
FIGURES = ("median", "mean", "both")
ROWS = ("first", "last", "visit", "all")
GROUP, ORDER = "__group", "__order"


@testlog.logged
def describe_groups(
    store: Store,
    table: str,
    columns: list[str] | None = None,
    group: str | None = None,
    *,
    figures: str = "median",
    difference: bool | None = None,
    p_values: bool = False,
    one_row: str | None = None,
    visit_column: str | None = None,
    visit: str | None = None,
    where: str | None = None,
    family: str = "",
) -> dict:
    """Describe columns side by side for each group. `figures` of numbers: median (with quartiles), mean (with SD)
    or both. `difference` adds the standardized difference of two groups, `p_values` a test per column, which is
    logged. When a column with the role group shows that people have several rows, `one_row` says which one counts:
    first, last, visit (with `visit_column` and `visit`) or all.
    """
    if figures not in FIGURES:
        raise PipelineError(f"figures must be one of {', '.join(FIGURES)}.")
    if one_row not in (None, *ROWS):
        raise PipelineError(f"one_row must be one of {', '.join(ROWS)}.")
    if (one_row == "visit") != (visit_column is not None and visit is not None):
        raise PipelineError("Name the column of the visits and the visit, together with one_row = visit.")
    if p_values and not group:
        raise PipelineError("P-values compare groups. Choose a group column first.")
    known = codes.codes_of(store, table)
    wanted = [c for c in known if columns is None or c in (*columns, group, visit_column)]
    lf, scope = filtered(store, table, where, names=wanted, in_order=True)
    if visit is not None and visit_column in known:
        visit = codes.name_of(known[visit_column], visit)
    schema = lf.collect_schema()
    named = [*(columns or []), *([group] if group else []), *([visit_column] if visit_column else [])]
    if unknown := [c for c in named if c not in schema]:
        raise PipelineError(f"No column named {', '.join(unknown)}.", "column_missing")
    roles = store.table_entry(table)["roles"]
    person = person_of(lf, roles, group)
    if one_row and not person:
        raise PipelineError("No column with the use Group has repeated values, so every row counts already.")
    apart = {group, person, visit_column, tables.ROW}
    if columns:
        chosen = [c for c in dict.fromkeys(columns) if c != group]
    else:
        chosen = [c for c in schema if c not in apart and roles.get(c) != "id" and not tables.names_rows(c)]
        chosen = chosen[:USUAL_COLUMNS]
    if not chosen or len(chosen) > MOST_COLUMNS:
        raise PipelineError(f"Choose 1 to {MOST_COLUMNS} columns to describe.")

    checks: list[dict] = []
    if group:
        without = lf.select(pl.col(group).null_count()).collect().item()
        lf = lf.filter(pl.col(group).is_not_null())
        if without:
            checks.append(
                stats._check("rows without a group", False, f"{_rows(without)} without {group} left out.")
            )
    if person and one_row is None and _few_things(store, table, lf, person):
        text = f"Every row counts, so a {person} with more rows counts more. Say which row should count for each."
        checks.append(stats._check("one row for each", False, text))
        one_row = "all"
    if person and one_row != "all":
        lf, said = _one_each(lf, schema, person, group, one_row, visit_column, visit)
        checks += said
    lf, scope = groups_of(store, table, lf, scope, [group])
    lf = counted.labels(store, table, lf, chosen)
    if text := doubts(lf, chosen):
        checks.append(stats._check("codes and spellings", False, text))

    label = stats._label(group, schema[group]) if group else pl.lit("all rows")
    order = pl.col(group) if group else pl.lit(0)
    lf = lf.with_columns(label.alias(GROUP), order.alias(ORDER))
    if group:
        _few_groups(lf, group)
    kinds = {c: _kind(schema[c]) for c in chosen}
    measures = [x for i, c in enumerate(chosen) for x in _measures(i, c, kinds[c], schema[c])]
    found = lf.group_by(GROUP).agg(pl.len().alias("n"), pl.col(ORDER).min(), *measures).sort(ORDER).collect()
    if not found.height:
        raise PipelineError("No rows are left to describe.", "empty")
    groups = [{"group": g, "n": n} for g, n in found.select(GROUP, "n").iter_rows()]
    if group and len(groups) < 2 and (difference or p_values):
        raise PipelineError(f"'{group}' has only one value here, so there is nothing to compare.")
    if difference and len(groups) != 2:
        raise PipelineError("The standardized difference is between exactly two groups.")
    difference = len(groups) == 2 if difference is None else difference
    parts = [_part(found, i, c, kinds[c], schema[c]) for i, c in enumerate(chosen)]
    if difference:
        for part in parts:
            _differences(part)
    _for_assistants(store, table, lf, parts, [g["group"] for g in groups])

    wait = person if person and one_row in (None, "all") else None
    if wait and p_values:
        why = (
            f"Say which row stands for each {person} first."
            if one_row is None
            else f"Rows with the same {person} are not independent, and a test would count each of them."
        )
        checks.append(stats._check("p-values", False, f"No p-values are given. {why}"))
    question = f"How do the groups of {group} compare?" if group else f"What is in {table}?"
    if p_values and not wait:
        options = {"group": group, "one_row": one_row, "visit": visit and f"{visit_column} = {visit}"}
        if not person:  # nobody said which rows belong together, but a name may show it
            for check in stats._repeated_check(store, table, [group], where, several=True):
                more = " Or give that column the use Group, and choose here which row counts for each."
                checks.append(check | {"detail": check["detail"] + more})
        checks += _p_values(
            store, table, lf, parts, options | {"where": where}, scope, figures, family or question
        )
    checks += _small(parts, groups)
    used = sum(g["n"] for g in groups)
    if used != scope["total"]:
        scope["note"] += f"; {used:,} rows used"
    settings = {
        "group": group,
        "figures": figures if figures != "median" else None,
        "difference": False if len(groups) == 2 and not difference else None,
        "p_values": p_values or None,
        "one_row": one_row,
        "visit_column": visit_column,
        "visit": visit,
        "where": where,
    }
    listed = "".join(f", {k}={v!r}" for k, v in settings.items() if v is not None)
    return {
        "question": question,
        "sentence": _sentence(parts, groups, person if one_row != "all" else None, difference),
        "method": _method(figures, difference, p_values and not wait),
        "groups": groups,
        "parts": parts,
        "columns": _heads(groups, group, difference, p_values and not wait),
        "rows": _lines(parts, figures),
        "checks": checks,
        "choose_one_row": person if person and one_row is None else None,
        "person": person,
        "scope": scope | {"table": table, "used": used},
        "code": "import lowcodeml\n\n# Run this in the folder that holds the project.\n"
        f"p = lowcodeml.open({store.path.name!r})\n"
        f"p.describe_groups({table!r}, {chosen!r}{listed})\n",
    }


def _rows(count: int) -> str:
    return f"{count:,} row is" if count == 1 else f"{count:,} rows are"


# ---- which rows count


def person_of(lf: pl.LazyFrame, roles: dict[str, str], group: str | None) -> str | None:
    """The column that says which rows belong to one person, if somebody has several."""
    schema = lf.collect_schema()
    for wanted in ("group", "id"):
        for column in [c for c, role in roles.items() if role == wanted and c in schema and c != group]:
            values = pl.col(column).drop_nulls()
            if lf.select(values.len() > values.n_unique()).collect(engine="streaming").item():
                return column
    return None


def _few_things(store: Store, table: str, lf: pl.LazyFrame, column: str) -> bool:
    """Whether an assistant asks about a few things, such as four shops. With one row for each, nothing could be said."""
    fewest = counted.least(store)
    if fewest is None or column not in counted.things(store, table):
        return False
    return lf.select(pl.col(column).n_unique()).collect(engine="streaming").item() < fewest


def _one_each(
    lf, schema, person: str, group, one_row, visit_column, visit
) -> tuple[pl.LazyFrame, list[dict]]:
    checks = []
    before, blank = lf.select(pl.len(), pl.col(person).null_count().alias("blank")).collect().row(0)
    lf = lf.filter(pl.col(person).is_not_null())
    if blank:
        checks.append(
            stats._check("rows without a person", False, f"{_rows(blank)} without {person} left out.")
        )
    if group:
        sides = lf.group_by(person).agg(pl.col(group).n_unique().alias("sides"))
        several = sides.filter(pl.col("sides") > 1).select(pl.len()).collect(engine="streaming").item()
        if several:
            text = (
                f"{several:,} values of {person} are in more than one group of {group}. Each counts once, in "
                "the group of the row that is used."
            )
            checks.append(stats._check("separate groups", False, text))
    if one_row == "visit":
        lf = lf.filter(stats._label(visit_column, schema[visit_column]) == str(visit))
        rows, people = lf.select(pl.len(), pl.col(person).n_unique().alias("people")).collect().row(0)
        if not rows:
            raise PipelineError(f"No row has {visit_column} = {visit}.", "empty")
        if rows > people:
            raise PipelineError(
                f"{rows:,} rows have {visit_column} = {visit}, for only {people:,} different values of {person}. "
                "Choose the first or the last row instead."
            )
        which = f"the row with {visit_column} = {visit}"
    else:
        # The first row as a whole, so that all its columns come from one visit.
        keep = "last" if one_row == "last" else "first"
        lf = lf.unique(subset=person, keep=keep, maintain_order=True)
        people = lf.select(pl.len()).collect().item()
        which = f"the {keep} row in the order of the table"
    text = f"{before:,} rows became {people:,}: for each {person} {which}."
    if one_row is None:
        text += " Choose which row should count."
    return lf, [*checks, stats._check("one row for each", one_row is not None, text)]


def _few_groups(lf: pl.LazyFrame, group: str) -> None:
    count = lf.select(pl.col(GROUP).n_unique()).collect(engine="streaming").item()
    if count > MOST_GROUPS:
        raise PipelineError(
            f"'{group}' has {count:,} values. This table shows at most {MOST_GROUPS} groups side by side. "
            "Filter the rows, or choose another column."
        )


# ---- the figures


def _kind(dtype: pl.DataType) -> str:
    if dtype.is_numeric():
        return "number"
    return "date" if dtype.is_temporal() else "label"


def _measures(i: int, column: str, kind: str, dtype: pl.DataType) -> list[pl.Expr]:
    value = pl.col(column)
    if kind == "label":
        value = stats._label(column, dtype)
        # Labels are counted in the same pass. A column of free text would make a list as long as the table.
        counts = value.drop_nulls().value_counts(sort=True, name="__rows")
        return [
            value.count().alias(f"{i} count"),
            value.drop_nulls().n_unique().alias(f"{i} different"),
            counts.head(MOST_LABELS + 1).alias(f"{i} labels"),
        ]
    if dtype.is_float():
        value = value.fill_nan(None)
    out = [value.count().alias(f"{i} count"), value.min().alias(f"{i} min"), value.max().alias(f"{i} max")]
    if kind == "number":
        value = value.cast(pl.Float64)
        out += [value.mean().alias(f"{i} mean"), value.std().alias(f"{i} sd")]
        out += [
            value.quantile(q, "linear").alias(f"{i} {name}")
            for q, name in ((0.25, "low"), (0.5, "median"), (0.75, "high"))
        ]
    return out


def _for_assistants(store: Store, table: str, lf: pl.LazyFrame, parts: list[dict], groups: list[str]) -> None:
    """Take away what tells of a few people: the figures of a group where few have a value, and quartiles that
    are the value of one of a few. For a person nothing changes."""
    fewest = counted.least(store)
    if fewest is None:
        return
    for part in parts:
        if part["kind"] == "date":  # the first and the last day are those of two people
            part["kind"] = "held"
            for cell in part["cells"]:
                cell |= dict.fromkeys(("min", "max"))
    people = [p for p in counted.people(store, table) if p in lf.collect_schema()]
    for part in (p for p in parts if p["cells"] and "mean" in p["cells"][0]):
        column, cells = part["column"], part["cells"]
        sizes = lf.group_by(GROUP).agg(n=counted.size(people, pl.col(column).is_not_null()))
        behind = dict(sizes.collect(engine="streaming").iter_rows())
        marks = [(pl.col(GROUP) == g, c[k]) for g, c in zip(groups, cells, strict=True) for k in QUARTILES]
        fine = iter(counted.on_both_sides(store, table, lf, column, marks))
        for group, cell in zip(groups, cells, strict=True):
            cell |= {k: cell[k] if ok else None for k, ok in zip(QUARTILES, fine, strict=False)}
            if behind.get(group, 0) < fewest:
                cell |= dict.fromkeys(("mean", "sd", "min", "max", *QUARTILES))
                part |= {k: None for k in ("difference",) if k in part}


QUARTILES = ("low", "median", "high")


def _part(found: pl.DataFrame, i: int, column: str, kind: str, dtype: pl.DataType) -> dict:
    """What one column has in each group."""
    prefix = f"{i} "
    cells = [
        {k.removeprefix(prefix): v for k, v in row.items() if k.startswith(prefix)}
        for row in found.iter_rows(named=True)
    ]
    for cell, n in zip(cells, found["n"], strict=True):
        cell["blank"] = n - cell["count"]
    part: dict = {"column": column, "kind": kind, "cells": cells}
    if kind == "number":
        for cell in cells:
            for name in ("mean", "sd", "low", "median", "high"):
                cell[name] = cell[name] if cell[name] is not None and math.isfinite(cell[name]) else None
        lows, highs = ([c[k] for c in cells if c[k] is not None] for k in ("min", "max"))
        if lows and isinstance(lows[0], int) and max(highs) == min(lows) + 1:
            # 0 and 1, or 1 and 2: a yes or no in numbers, where the share says more than the quartiles.
            low = min(lows)
            counts = [round((c["mean"] - low) * c["count"]) if c["count"] else 0 for c in cells]
            part = {"column": column, "kind": "label", "cells": cells}
            part["labels"] = [{"label": str(low + 1), "counts": counts}]
            part["others"] = [
                {"label": str(low), "counts": [c["count"] - k for c, k in zip(cells, counts, strict=True)]}
            ]
    elif kind == "label":
        counted = [{v[column]: v["__rows"] for v in cell.pop("labels")} for cell in cells]
        places = {name: i for i, name in enumerate(dtype.categories)} if isinstance(dtype, pl.Enum) else {}
        names = sorted({name for c in counted for name in c}, key=lambda n: (places.get(n, 0), n))
        if max(cell["different"] for cell in cells) > MOST_LABELS or len(names) > MOST_LABELS:
            part["kind"] = "many"
        else:
            labels = [{"label": n, "counts": [c.get(n, 0) for c in counted]} for n in names]
            # Of two labels the second says it all: yes rather than no.
            part["labels"], part["others"] = (labels[1:], labels[:1]) if len(labels) == 2 else (labels, [])
    return part


def _differences(part: dict) -> None:
    """The gap between two groups in standard deviations, which does not grow with the number of rows."""

    def gap(a: float | None, b: float | None, spread: tuple) -> float | None:
        if None in (a, b, *spread):
            return None
        middle = math.sqrt(sum(spread) / 2)
        return (a - b) / middle if middle else (0.0 if a == b else None)

    first, second = part["cells"]
    if part["kind"] == "number":
        spread = tuple(None if c["sd"] is None else c["sd"] ** 2 for c in (first, second))
        part["difference"] = gap(first["mean"], second["mean"], spread)
    elif part["kind"] == "label":
        for item in part["labels"]:
            shares = [
                k / c["count"] if c["count"] else None
                for k, c in zip(item["counts"], part["cells"], strict=True)
            ]
            spread = tuple(None if s is None else s * (1 - s) for s in shares)
            item["difference"] = gap(*shares, spread)


def _p_values(store, table, lf, parts, options: dict, scope: dict, figures: str, family: str) -> list[dict]:
    """The tests of "Is a difference real?" and "Do two things go together?", each with its entry in the log."""
    checks, group = [], options.pop("group")
    by_rank = figures == "median"
    tested = [p for p in parts if p["kind"] in ("number", "label")]
    df = lf.select(GROUP, *[p["column"] for p in tested]).collect()
    skipped, apart, rough = [], [], []
    for part in tested:
        column = part["column"]
        used = df.select(GROUP, column).drop_nulls()
        if part["kind"] == "number":
            values = used[column].cast(pl.Float64).to_numpy()
            names = used[GROUP].to_numpy()
            data = {str(g): values[names == g] for g in used[GROUP].unique(maintain_order=True).sort()}
            if len(data) < df[GROUP].n_unique() or min(map(len, data.values())) < 2 or np.ptp(values) == 0:
                skipped.append(column)
                continue
            if not by_rank and len(data) > 2 and any(stats.flat(v) for v in data.values()):
                skipped.append(column)
                continue
            if by_rank:
                found = stats._by_rank(data, False)
            else:
                found = stats._two_groups(data) if len(data) == 2 else stats._many_groups(data)
            variables = {"value": column, "group": group}
        else:
            counts = np.array([[*i["counts"]] for i in part["labels"] + part["others"]])
            counts = counts[counts.sum(1) > 0]
            if len(counts) < 2 or (counts.sum(0) == 0).any():
                skipped.append(column)
                continue
            found = stats.label_test(counts.T)
            if stats.few_expected(counts):
                rough.append(column)
            variables = {"first": group, "second": column}
        result = {"estimate": None, "interval": None, **found, "n": {"used": used.height}}
        result |= {"scope": dict(scope), "checks": []}
        testlog.record(store, table, result, variables | options, family)
        part["p"], part["test"] = result["p"], result["method"]
        if part["p"] is None:
            apart.append(column)
        checks = result["checks"]  # the last test knows how many were run
    if rough:
        text = f"{', '.join(rough)}: many combinations expect fewer than 5 rows, so the p-value is rough. "
        text += "'Do two things go together?' has an exact test."
        checks = [*checks, stats._check("few rows", False, text)]
    if apart:
        text = f"{', '.join(apart)}: the groups do not overlap, which this test cannot put a number on."
        checks = [*checks, stats._check("no p-value", False, text)]
    if skipped:
        text = f"{', '.join(skipped)}: too few rows, or the same value everywhere, or in a whole group."
        checks = [*checks, stats._check("no p-value", False, text)]
    return checks


# ---- in words


def _small(parts: list[dict], groups: list[dict]) -> list[dict]:
    cells = [f"{g['group']} ({g['n']})" for g in groups if g["n"] < FEW]
    for part in parts:
        for item in part.get("labels", []) + part.get("others", []):
            cells += [
                f"{part['column']} = {item['label']} in {g['group']} ({k})"
                for g, k in zip(groups, item["counts"], strict=True)
                if 0 < k < FEW
            ]
    if not cells:
        return []
    more = f" and {len(cells) - 3} more" if len(cells) > 3 else ""
    text = (
        f"Fewer than {FEW} rows can identify a person. Think before you share: {', '.join(cells[:3])}{more}."
    )
    return [stats._check("small numbers", False, text)]


def _sentence(parts: list[dict], groups: list[dict], person: str | None, difference: bool) -> str:
    used, what = sum(g["n"] for g in groups), f"different values of {person}" if person else "rows"
    if len(groups) == 1:
        return f"{used:,} {what}, described by {len(parts)} column{'s' if len(parts) != 1 else ''}."
    sizes = ", ".join(f"{g['n']:,} in '{g['group']}'" for g in groups)
    text = f"{used:,} {what}: {sizes}."
    if difference:
        gaps = [(p["difference"], p["column"]) for p in parts if p.get("difference") is not None]
        gaps += [
            (i["difference"], f"{p['column']} = {i['label']}")
            for p in parts
            for i in p.get("labels", [])
            if i.get("difference") is not None
        ]
        if gaps:
            gap, name = max(gaps, key=lambda g: abs(g[0]))
            if abs(gap) < ALIKE:
                return f"{text} No column differs by {ALIKE:g} standard deviations or more."
            text += f" They differ most in {name}, by {abs(gap):.2f} standard deviations."
    return text


def _method(figures: str, difference: bool, tested: bool) -> str:
    text = {
        "median": "Numbers: median (quartiles).",
        "mean": "Numbers: mean (standard deviation).",
        "both": "Numbers: median (quartiles) and mean (standard deviation).",
    }[figures]
    text += " Labels: rows (share of the rows with a value)."
    if difference:
        text += (
            " Standardized difference: first group minus second, divided by the square root of their average "
            "variance."
        )
    if tested:
        text += (
            f" P-values: {'ranks' if figures == 'median' else 'Welch'} for numbers, chi-squared for labels, "
            "not adjusted for their number. The test log shows adjusted ones."
        )
    return text


def _heads(groups: list[dict], group: str | None, difference: bool, tested: bool) -> list[dict]:
    heads = [{"key": "name", "label": "column"}]
    for i, g in enumerate(groups):
        name = f"{group} = {g['group']}" if group else "all rows"
        heads.append({"key": f"g{i}", "label": f"{name} ({g['n']:,})", "num": True})
    if difference:
        heads.append({"key": "difference", "label": "standardized difference", "num": True})
    return [*heads, {"key": "p", "label": "p-value", "num": True}] if tested else heads


def _lines(parts: list[dict], figures: str) -> list[dict]:
    """The table as people read it, the same on the page, in a report, a file and a terminal."""

    def line(name: str, texts: list[str], gap: float | None = None, p: float | None = None) -> dict:
        out = {"name": name, **{f"g{i}": t for i, t in enumerate(texts)}}
        out["difference"] = "" if gap is None else f"{gap:.2f}"
        out["p"] = "" if p is None else "< 0.0001" if p < 0.0001 else f"{p:.4f}"
        return out

    def middle(cell: dict) -> str:
        if cell["median"] is None:
            return "–"
        low, high = ("–" if cell[k] is None else stats.show(cell[k]) for k in ("low", "high"))
        return f"{stats.show(cell['median'])} ({low} to {high})"

    def mean(cell: dict) -> str:
        if cell["mean"] is None:
            return "–"
        return f"{stats.show(cell['mean'])} ({'–' if cell['sd'] is None else stats.show(cell['sd'])})"

    out = []
    for part in parts:
        name, cells, gap, p = part["column"], part["cells"], part.get("difference"), part.get("p")
        if part["kind"] == "number":
            if figures != "mean":
                out.append(line(f"{name}, median (quartiles)", [middle(c) for c in cells], gap, p))
            if figures == "mean":
                out.append(line(f"{name}, mean (SD)", [mean(c) for c in cells], gap, p))
            elif figures == "both":
                out.append(line(f"{name}, mean (SD)", [mean(c) for c in cells]))
        elif part["kind"] == "date":
            texts = ["–" if c["min"] is None else f"{c['min']} to {c['max']}" for c in cells]
            out.append(line(f"{name}, first to last", texts))
        elif part["kind"] == "many":
            out.append(line(f"{name}, different values", [f"{c['different']:,}" for c in cells]))
        for k, item in enumerate(part.get("labels", [])):
            texts = [
                f"{n:,} ({n / c['count']:.1%})" if c["count"] else "–"
                for n, c in zip(item["counts"], cells, strict=True)
            ]
            out.append(line(f"{name} = {item['label']}", texts, item.get("difference"), None if k else p))
        if any(c["blank"] for c in cells):
            out.append(line(f"{name}, blank", [f"{c['blank']:,}" for c in cells]))
    return out


__all__ = ["describe_groups"]
