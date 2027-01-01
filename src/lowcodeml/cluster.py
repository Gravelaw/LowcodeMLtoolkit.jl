"""Clustermaps: a table of numbers as colours, with alike rows and columns next to each other."""

from __future__ import annotations

import warnings

import numpy as np
import polars as pl
import scipy  # its parts load when they are first used

from . import counted, links
from . import portable as core
from .data import names_rows
from .explore import doubts, filtered, groups_of
from .portable import ROW, PipelineError
from .project import Store, Threads
from .stats import _label, cramers_v, words

METHODS = ("spearman", "pearson", "strength")
MAX_COLUMNS = 40
MAX_GROUPS = 40
MAX_LABELS = 50  # a column with more labels is closer to a name than to a group
MAX_ROWS = 20_000
MIN_PAIR = 5  # rows with both values
LINKED = 0.7  # columns at least this strongly related are treated as saying the same thing


def clustermap(
    store: Store,
    table: str,
    columns: list[str] | None = None,
    *,
    by: str | None = None,
    method: str = "spearman",
    where: str | None = None,
) -> dict:
    """Which columns move together, or with `by`, how the groups of a column differ.

    Without `by`, a cell is the relation between two columns. `spearman` and `pearson` are correlations of
    numbers, from -1 to 1. `strength` also takes labels and runs from 0 to 1. With `by`, a cell says how
    many standard deviations the average of a group lies from the average of all rows.
    """
    if method not in METHODS:
        raise PipelineError(f"method must be one of: {', '.join(METHODS)}.")
    lf, scope = filtered(store, table, where)
    schema = lf.collect_schema()
    roles = store.table_entry(table)["roles"]
    for c in [*(columns or []), *([by] if by else [])]:
        if c not in schema or c == ROW:
            raise PipelineError(f"No column named '{c}'.", "column_missing")
    labels_too = by is None and method == "strength"
    skipped = [c for c in columns or [] if not labels_too and not core._is_numeric(schema[c])]
    if skipped:
        hint = "" if by else ' Use the method "strength" to include labels.'
        raise PipelineError(f"Not a number: {', '.join(skipped)}.{hint}")
    usable = [
        c
        for c in schema
        if c not in (ROW, by)
        and roles.get(c) not in ("id", "ignore")
        and (labels_too or core._is_numeric(schema[c]))
    ]
    usual = [c for c in usable if c in roles or not names_rows(c)]
    chosen, notes = [c for c in dict.fromkeys(columns or usual) if c != by], []
    found = len(chosen)
    if not columns and len(usual) < len(usable):
        left = ", ".join(c for c in usable if c not in usual)
        notes.append(f"Left out, because they only name the rows: {left}.")
    if len(chosen) > MAX_COLUMNS:
        if columns:
            raise PipelineError(f"Choose at most {MAX_COLUMNS} columns.")
        notes.append(f"The first {MAX_COLUMNS} of {len(chosen)} columns.")
        chosen = chosen[:MAX_COLUMNS]
    if counted.least(store) is not None and (who := counted.names_people(store, table).intersection(chosen)):
        if columns:
            raise PipelineError(f"{', '.join(sorted(who))}: this says who a row is about, and is no amount.")
        chosen = [c for c in chosen if c not in who]
        notes.append(f"Left out, because they say who a row is about: {', '.join(sorted(who))}.")
    if thin := counted.thin(store, table, lf, chosen):
        notes.append(
            f"Left out, because too few people have a value: {', '.join(c for c in chosen if c in thin)}."
        )
        chosen = [c for c in chosen if c not in thin]
    doubt = doubts(lf, [*([by] if by else []), *chosen])
    if by:
        lf, scope = groups_of(store, table, lf, scope, [by])
    result = (
        _groups(store, table, lf, chosen, by)
        if by
        else _pairs(store, table, lf, chosen, method, scope["total"])
    )
    return {
        "by": by,
        "method": None if by else method,
        **result,
        "looked_at": len(chosen),
        "of_columns": found,
        "notes": notes + result["notes"],
        "doubt": doubt,
        "scope": scope,
    }


# ---- columns against columns


def _few_behind(store: Store, table: str, lf: pl.LazyFrame, columns: list[str]) -> np.ndarray:
    """Which pairs of columns only a few people have both values of, for whoever may not hear about those."""
    few, fewest = np.zeros((len(columns), len(columns)), dtype=bool), counted.least(store)
    if fewest is None:
        return few
    schema = lf.collect_schema()
    who = [c for c in counted.people(store, table) if c in schema]
    there = [counted.there(c, schema) for c in columns]
    sizes = [
        counted.size(who, there[i] & there[j]).alias(f"{i} {j}")
        for i in range(len(columns))
        for j in range(i)
    ]
    for at, found in lf.select(sizes).collect(engine="streaming").row(0, named=True).items() if sizes else ():
        i, j = map(int, at.split())
        few[i, j] = few[j, i] = found < fewest
    counted.note(table, ["pairs of columns"])
    return few


def _pairs(store: Store, table: str, lf: pl.LazyFrame, columns: list[str], method: str, total: int) -> dict:
    notes = []
    if total > MAX_ROWS:
        step = np.sort(np.random.default_rng(0).choice(total, MAX_ROWS, replace=False))
        lf = lf.with_row_index("__at").filter(
            pl.col("__at").is_in(pl.Series(step, dtype=pl.UInt32).implode())
        )
        notes.append(f"Calculated from {MAX_ROWS:,} rows picked at random, the same ones each time.")
    few = _few_behind(store, table, lf, columns)
    df = lf.select(columns).collect(engine="streaming")
    values, rows = _strengths(df) if method == "strength" else associations(df, method)
    values[few], rows[few] = np.nan, 0
    # A column that says nothing about itself has one value only, or a label for nearly every row.
    empty = np.isnan(np.diag(values))
    if empty.any():
        left = ", ".join(c for c, e in zip(columns, empty, strict=True) if e)
        notes.append(f"Left out, because every value is the same or there are too many labels: {left}.")
        columns = [c for c, e in zip(columns, empty, strict=True) if not e]
        values, rows = values[~empty][:, ~empty], rows[~empty][:, ~empty]
    if len(columns) < 2:
        raise PipelineError("A clustermap needs at least two columns with different values.")
    order, tree = _tree(scipy.spatial.distance.squareform(_distance(values), checks=False))
    pairs = [
        {"first": columns[i], "second": columns[j], "value": _plain(values[i, j]), "rows": int(rows[i, j])}
        for i in range(len(columns))
        for j in range(i)
    ]
    pairs.sort(key=lambda p: -abs(p["value"] or 0))
    names = [columns[i] for i in order]
    return {
        "rows": names,
        "columns": names,
        "values": _cells(values[np.ix_(order, order)]),
        "row_tree": tree,
        "column_tree": tree,
        "pairs": pairs,
        "notes": notes,
    }


def _strengths(df: pl.DataFrame) -> tuple[np.ndarray, np.ndarray]:
    """The strength of every two columns as the overview measures it (links.py), and the rows with both values."""
    ready = [links.values_of(df[c]) for c in df.columns]
    table = links.Table([v for v, _ in ready], [number for _, number in ready], None, False)
    there = np.array([np.isfinite(v) if number else v >= 0 for v, number in ready], dtype=float)
    rows = (there @ there.T).astype(int)
    out = np.full(rows.shape, np.nan)
    for i, (values, number) in enumerate(ready):
        different = len(np.unique(values[there[i] > 0]))
        if rows[i, i] >= MIN_PAIR and different > 1 and (number or different <= MAX_LABELS):
            out[i, i] = 1.0
    fit = [i for i in range(len(ready)) if out[i, i] == 1]
    pairs = [(i, j) for i in fit for j in fit if j < i]
    with Threads() as pool:
        found = pool.map(lambda pair: abs(links.measure(table, *pair).strength), pairs)
        for (i, j), strength in zip(pairs, found, strict=True):
            out[i, j] = out[j, i] = strength
    return out, rows


def associations(df: pl.DataFrame, method: str) -> tuple[np.ndarray, np.ndarray]:
    """How strongly every two columns go together, and the rows behind each number. NaN: not defined.

    `strength` here is the measure that groups columns for the model page, and has its own limit: the size of Spearman's correlation for two numbers, the bias-corrected Cramér's V for
    two sets of labels, and the root of epsilon squared of the ranks (Kruskal-Wallis) for a mix.
    """
    data = []
    for c in df.columns:
        number = core._is_numeric(df[c].dtype)
        values = core._as_float(df[c]) if number else words(df[c]).rank("dense").cast(pl.Float64).to_numpy()
        values = np.where(np.isfinite(values), values, np.nan)
        full = not np.isnan(values).any()
        ranks = scipy.stats.rankdata(values) if number and full and method != "pearson" else None
        data.append((values, number, full, ranks))
    size = len(data)
    out, rows = np.full((size, size), np.nan), np.zeros((size, size), dtype=int)
    for i in range(size):
        for j in range(i + 1):
            (a, a_number, a_full, a_ranks), (b, b_number, b_full, b_ranks) = data[i], data[j]
            complete = a_full and b_full
            keep = None if complete else ~(np.isnan(a) | np.isnan(b))
            n = len(a) if complete else int(keep.sum())
            rows[i, j] = rows[j, i] = n
            if n < MIN_PAIR:
                continue
            if not complete:
                a, b, a_ranks, b_ranks = a[keep], b[keep], None, None
            if method != "pearson":
                a = a_ranks if a_ranks is not None else scipy.stats.rankdata(a) if a_number else a
                b = b_ranks if b_ranks is not None else scipy.stats.rankdata(b) if b_number else b
            if a_number and b_number:
                value = _correlation(a, b)
                value = abs(value) if method == "strength" else value
            elif a_number or b_number:
                value = _spread(a, b) if a_number else _spread(b, a)
            else:
                value = _labels(a, b)
            out[i, j] = out[j, i] = value
    return out, rows


def _correlation(a: np.ndarray, b: np.ndarray) -> float:
    if np.ptp(a) == 0 or np.ptp(b) == 0:
        return np.nan
    return float(np.clip(np.corrcoef(a, b)[0, 1], -1, 1))


def _codes(labels: np.ndarray) -> tuple[np.ndarray, int]:
    names, codes = np.unique(labels, return_inverse=True)
    return codes, len(names)


def _spread(ranks: np.ndarray, labels: np.ndarray) -> float:
    codes, k = _codes(labels)
    n = len(ranks)
    if not 2 <= k <= min(MAX_LABELS, n - 1) or np.ptp(ranks) == 0:
        return np.nan
    counts, middle = np.bincount(codes), ranks.mean()
    between = counts @ (np.bincount(codes, ranks) / counts - middle) ** 2
    share = between / ((ranks - middle) ** 2).sum()
    return float(np.sqrt(np.clip(1 - (1 - share) * (n - 1) / (n - k), 0, 1)))


def _labels(a: np.ndarray, b: np.ndarray) -> float:
    (a, k), (b, m) = _codes(a), _codes(b)
    if min(k, m) < 2 or max(k, m) > MAX_LABELS:
        return np.nan
    counts = np.bincount(a * m + b, minlength=k * m).reshape(k, m)
    value = cramers_v(scipy.stats.chi2_contingency(counts, correction=False).statistic, counts)
    return np.nan if value is None else min(value, 1.0)


def linked(df: pl.DataFrame, limit: float = LINKED) -> list[list[str]]:
    """Groups of columns that largely say the same thing: on average, related at least as strongly as `limit`."""
    if df.width < 2:
        return []
    distance = scipy.spatial.distance.squareform(_distance(associations(df, "strength")[0]), checks=False)
    group = scipy.cluster.hierarchy.fcluster(
        scipy.cluster.hierarchy.linkage(distance, "average"), 1 - limit, "distance"
    )
    found = [[c for c, g in zip(df.columns, group, strict=True) if g == k] for k in np.unique(group)]
    return [names for names in found if len(names) > 1]


# ---- groups against columns


def _groups(store: Store, table: str, lf: pl.LazyFrame, columns: list[str], by: str) -> dict:
    if not columns:
        raise PipelineError("Choose at least one column with numbers to compare the groups on.")
    df = lf.select(by, *columns).collect(engine="streaming")
    label, notes = words(df[by]).fill_null("(missing)").alias("__group"), []
    numbers = pl.DataFrame({c: core._as_float(df[c]) for c in columns}, nan_to_null=True)
    whole = numbers.select(pl.all().mean()).row(0), numbers.select(pl.all().std()).row(0)
    kept = [i for i, sd in enumerate(whole[1]) if sd]
    if len(kept) < len(columns):
        notes.append(
            f"Left out, because every value is the same: {', '.join(c for i, c in enumerate(columns) if i not in kept)}."
        )
    if not kept:
        raise PipelineError("None of these columns has different values.")
    columns = [columns[i] for i in kept]
    mean, sd = (np.array([part[i] for i in kept], dtype=float) for part in whole)
    grouped = (
        numbers.select(columns)
        .with_columns(label)
        .group_by("__group")
        .agg(pl.len().alias("__rows"), pl.all().mean())
        .sort(["__rows", "__group"], descending=[True, False])
    )
    if grouped.height < 2:
        raise PipelineError(f"'{by}' has only one value, so there is nothing to compare.")
    if grouped.height > MAX_GROUPS:
        notes.append(f"The {MAX_GROUPS} largest of {grouped.height:,} groups.")
        grouped = grouped.head(MAX_GROUPS)
    averages = grouped.select(columns).to_numpy().astype(float)
    if (fewest := counted.least(store)) is not None:  # an average of a few people is not said
        people = [p for p in counted.people(store, table) if p in lf.collect_schema()]
        sizes = [counted.size(people, pl.col(c).is_not_null()).alias(c) for c in columns]
        behind = lf.group_by(_label(by, lf.collect_schema()[by]).fill_null("(missing)").alias("__group")).agg(
            sizes
        )
        behind = grouped.select("__group").join(
            behind.collect(), on="__group", how="left", maintain_order="left"
        )
        averages[behind.select(columns).to_numpy() < fewest] = np.nan
    values = (averages - mean) / sd
    order, tree = _tree(scipy.spatial.distance.pdist(np.nan_to_num(values)))
    across, column_tree = _tree_of_columns(values)
    names, sizes = grouped["__group"].to_list(), grouped["__rows"].to_list()
    return {
        "rows": [names[i] for i in order],
        "columns": [columns[j] for j in across],
        "values": _cells(values[np.ix_(order, across)]),
        "averages": _cells(averages[np.ix_(order, across)]),
        "sizes": [sizes[i] for i in order],
        "row_tree": tree,
        "column_tree": column_tree,
        "notes": notes,
    }


# ---- ordering


def _distance(relation: np.ndarray) -> np.ndarray:
    """0 for columns that say the same, also when one falls as the other rises. 1 when unrelated or unknown."""
    out = 1 - np.abs(np.nan_to_num(relation))
    np.fill_diagonal(out, 0)
    return out


def _tree(distance: np.ndarray) -> tuple[list[int], list[dict]]:
    """An order that puts alike things together, and the lines of its tree.

    `at` counts places in the new order from 0, and `height` is a share of the largest distance.
    """
    if not len(distance):
        return [0], []
    links = scipy.cluster.hierarchy.linkage(np.maximum(distance, 0), "average", optimal_ordering=True)
    drawn, top = scipy.cluster.hierarchy.dendrogram(links, no_plot=True), links[-1, 2] or 1.0
    lines = [
        {"at": [(p - 5) / 10 for p in at], "height": [h / top for h in height]}
        for at, height in zip(drawn["icoord"], drawn["dcoord"], strict=True)
    ]
    return drawn["leaves"], lines


def _tree_of_columns(values: np.ndarray) -> tuple[list[int], list[dict]]:
    """Columns that are high and low in the same rows come together."""
    with warnings.catch_warnings(), np.errstate(all="ignore"):
        warnings.simplefilter("ignore")
        relation = np.atleast_2d(np.corrcoef(np.nan_to_num(values), rowvar=False))
    distance = 1 - np.clip(np.nan_to_num(relation), -1, 1)
    np.fill_diagonal(distance, 0)
    return _tree(
        (scipy.spatial.distance.squareform(distance, checks=False)) if len(distance) > 1 else np.array([])
    )


def cluster_rows(values: np.ndarray) -> dict:
    """Order and trees for a table where a row is a case and a column an input, such as SHAP values."""
    rows, row_tree = _tree(scipy.spatial.distance.pdist(values))
    columns, column_tree = _tree_of_columns(values)
    return {"rows": rows, "columns": columns, "row_tree": row_tree, "column_tree": column_tree}


def _plain(value: float) -> float | None:
    return None if np.isnan(value) else float(value)


def _cells(values: np.ndarray) -> list[list[float | None]]:
    return [[_plain(v) for v in row] for row in values]
