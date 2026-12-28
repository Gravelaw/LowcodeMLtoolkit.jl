"""Facts about every column, and columns that would make a model look better than it is."""

from __future__ import annotations

import contextlib
import re
from pathlib import Path

import numpy as np
import polars as pl

from . import data as tables
from . import portable as core
from . import store_files
from .data import MAX_CLASSES
from .folds import at_once, free_memory
from .portable import ROW, PipelineError
from .project import Progress, Store, Threads, digest, read_json, silent, write_json
from .words import listed

SAMPLE = 200_000  # rows used for relationships between columns; column facts always use every row
QUANTILES = (0.05, 0.25, 0.5, 0.75, 0.95)
_TARGET_NAMES = re.compile(r"(^|[^a-z])(target|label|outcome|response|class|y)$", re.IGNORECASE)
NEARLY_SAME = 0.99  # of the rows with one value leave nothing to learn
FEW_CLASSES = 20
_VERSION = digest([core.sha256_file(__file__), pl.__version__, np.__version__], 8)


def profile(
    store: Store,
    table: str,
    *,
    columns: list[str] | None = None,
    scoring_table: str | None = None,
    progress: Progress = silent,
) -> dict:
    """Describe each column from all rows in scope. The facts are kept next to the rows, so asking again is free."""
    progress("Reading the table")
    # One look for the file and its rows: a fix that is saved meanwhile leads to another file, and facts are kept by file.
    rows, hidden, scope = tables.scoped_file(store, table)
    lf = store_files.scan(rows).drop(set(hidden) - {ROW})
    schema = lf.collect_schema()
    names = columns or [c for c in schema if c != ROW]
    facts = _facts(store, table, rows, lf, names, progress)
    roles = store.table_entry(table)["roles"]
    target = next((c for c, r in roles.items() if r == "target"), None)
    task = store.manifest()["task"]
    event = next((c for c, r in roles.items() if r == "event"), None) if task == "survival" else None
    out = {"table": table, **scope, "columns": facts, "target": target, "warnings": []}
    if target and target in schema:
        progress(f"Comparing the columns with {target}")
        found = leakage_warnings(store, lf, schema, target, roles, scope["total"], scoring_table, event)
        known = tables.known_before(store, table, target)
        vouched = [w for w in found if w["kind"] == "answer" and w["column"] in known]
        out["warnings"] = [w for w in found if w not in vouched]
        out["answered"] = vouched  # for whoever takes the answer "known before the outcome" back
        out["target_relation"] = _relations(lf, schema, target, scope["total"], event)
    out["warnings"] += _shape_warnings(facts, roles, scope["total"])
    for fact in facts:
        if task != "analysis" and (why := _unfit_target(fact, task)):
            fact["unfit_target"] = why
    out["likely_targets"] = _likely_targets(facts, task)
    out["maybe_codes"] = _maybe_codes(facts, roles)
    return out


def column_facts(store: Store, table: str, progress: Progress = silent) -> list[dict]:
    """Only the facts of each column in scope, for whoever needs no comparison with the target and no warnings."""
    progress("Reading the table")
    rows, hidden, _ = tables.scoped_file(store, table)
    lf = store_files.scan(rows).drop(set(hidden) - {ROW})
    return _facts(store, table, rows, lf, [c for c in lf.collect_schema() if c != ROW], progress)


def _facts(
    store: Store, table: str, rows: Path, lf: pl.LazyFrame, names: list[str], progress: Progress
) -> list[dict]:
    schema = lf.collect_schema()
    if unknown := [c for c in names if c not in schema]:
        raise PipelineError(f"No column named {', '.join(unknown)}.", "column_missing")
    types, measured = tables.table_types(store, table), _measure(rows, lf, names, progress)
    return [{"name": n, "type": types.get(n, "derived"), **measured[n]} for n in names]


def _unfit_target(fact: dict, task: str) -> str | None:
    """Why this column cannot be predicted in a project of this kind, or None when it can."""
    if fact["unique"] < 2:
        return "Every row has the same value." if fact["count"] else "Every value is missing."
    if task == "classification" and fact["unique"] > MAX_CLASSES:
        return f"{fact['unique']:,} different values. At most {MAX_CLASSES} outcomes can be predicted."
    if task in ("regression", "forecasting") and fact["kind"] != "number":
        return "It does not hold numbers."
    if task == "survival" and fact["kind"] != "number":
        return "It does not hold numbers. Choose the column with how long each row was watched."
    return None


_TIME_NAMES = re.compile(r"(days?|weeks?|months?|years?|time|duration|tenure|survival)$", re.IGNORECASE)


def _likely_targets(facts: list[dict], task: str) -> list[dict]:
    """Columns that people often want to predict, by their name or place. A guess: the values cannot tell."""
    if task == "analysis":
        return []
    if task == "survival":
        times = [f["name"] for f in facts if _TIME_NAMES.search(f["name"]) and "unfit_target" not in f]
        return [{"column": name, "why": "Its name sounds like a length of time."} for name in times[:5]]
    named = [(f, "Its name says so.") for f in facts if _TARGET_NAMES.search(f["name"])]
    last = [(f, "It is the last column, where the answer often is.") for f in facts[-1:]]
    found: dict[str, dict] = {}
    for fact, why in named + last:
        if "unfit_target" not in fact and not tables.names_rows(fact["name"]):
            found.setdefault(fact["name"], {"column": fact["name"], "why": why})
    return list(found.values())[:5]


def could_predict(facts: list[dict], roles: dict, leave: set[str], links_of: dict[str, int]) -> list[dict]:
    """Columns that a model could predict in a table without a target, each with the reason. Never what names a row, is
    (nearly) the same everywhere, or was worked out from others (`leave`). `links_of` says how many columns go with
    each, because what goes with nothing cannot be predicted."""
    found = {}
    fit = {}
    for f in facts:
        name = f["name"]
        if name in leave or tables.names_rows(name) or roles.get(name) in ("id", "group", "ignore", "weight"):
            continue
        most = max((t["count"] for t in f.get("top") or []), default=0)
        if f["unique"] < 2 or most > NEARLY_SAME * max(f["count"], 1) or f["count"] < 2 * f["missing"]:
            continue
        if f["kind"] == "number":
            fit[name] = "regression" if f["unique"] > 2 else "classification"
        elif f["kind"] == "category" and f["unique"] <= FEW_CLASSES:
            fit[name] = "classification"
    last = facts[-1]["name"] if facts else None
    several = sorted((c for c in fit if links_of.get(c, 0) > 1), key=lambda c: -links_of[c])
    named = [c for c in fit if _TARGET_NAMES.search(c)]
    for name in [*named, *([last] if last in fit else []), *several]:
        n = links_of.get(name, 0)
        goes = f"{n} other column{' goes' if n == 1 else 's go'} with it." if n else ""
        why = (
            "Its name says so."
            if name in named
            else "It is the last column, where the answer often is."
            if name == last
            else ""
        )
        found.setdefault(name, {"column": name, "why": f"{why} {goes}".strip(), "task": fit[name]})
    return list(found.values())[:5]


def _maybe_codes(facts: list[dict], roles: dict) -> list[str]:
    """Whole numbers with few different values may stand for names, such as 1 = Asian. They may also be counts
    or steps on a scale, so this is only a question for the user. With two values it makes no difference."""
    return [
        f["name"]
        for f in facts
        if f["type"] in core.WHOLE_TYPES
        and f["kind"] == "number"
        and 3 <= f["unique"] <= min(20, f["count"] / 20)
        and roles.get(f["name"]) in (None, "feature")
    ]


def known_facts(rows: Path) -> dict[str, dict]:
    """What was measured before in this file with rows. Nothing if it was damaged or another version wrote it."""
    kept = rows.with_suffix(".facts")
    with contextlib.suppress(OSError, ValueError, AttributeError, KeyError):
        stored = read_json(kept) if kept.is_file() else {}
        return dict(stored["columns"]) if stored.get("version") == _VERSION else {}
    return {}


def _measure(rows: Path, lf: pl.LazyFrame, names: list[str], progress: Progress) -> dict[str, dict]:
    """The facts of these columns. Files with rows never change, so facts that were found once stay true."""
    known = known_facts(rows)
    missing = [n for n in names if n not in known]
    if not missing:
        return known

    def look(name: str) -> dict:
        return describe(lf.select(name).collect().to_series())

    # Sorting a column takes one core and up to 80 bytes per row. Beside a training, one at a time.
    fit = int(free_memory() / (lf.select(pl.len()).collect().item() * 80 + 1))
    with Threads(max(1, min(at_once(), fit))) as pool:
        found = [pool.submit(look, n) for n in missing]
        try:
            for done, (name, one) in enumerate(zip(missing, found, strict=True)):
                progress(f"Column {done + 1} of {len(missing)}: {name}", done / len(missing))
                known[name] = one.result()
        finally:
            pool.shutdown(cancel_futures=True)
    with contextlib.suppress(OSError):  # only a shortcut: without it the next call measures again
        write_json(rows.with_suffix(".facts"), {"version": _VERSION, "columns": known})
    return known


def describe(column: pl.Series) -> dict:
    total, missing = column.len(), column.null_count()
    out = {"count": total - missing, "missing": missing, "missing_pct": 100 * missing / max(total, 1)}
    present = column.drop_nulls()
    if present.len() == 0:
        return {**out, "unique": 0, "kind": "empty"}
    dtype = column.dtype
    if dtype.is_numeric():
        return {**out, **_describe_numbers(present)}
    if dtype.is_temporal():
        out["unique"] = present.n_unique()
        days = core._as_float(present)
        counts, edges = np.histogram(days, bins=min(20, max(out["unique"], 1)))
        labels = (
            pl.from_epoch(pl.Series(edges * 86400).cast(pl.Int64), time_unit="s").dt.date().cast(pl.String)
        )
        return {
            **out,
            "kind": "date",
            "min": str(present.min()),
            "max": str(present.max()),
            "histogram": {"edges": labels.to_list(), "counts": counts.tolist()},
        }
    texts = present.cast(pl.String).alias("value").to_frame().lazy()
    counts = texts.group_by("value").agg(pl.len().alias("count")).collect(engine="streaming")
    # Sorting every label is slow when there are many, so first keep those that can be among the ten.
    top = counts.filter(pl.col("count") >= counts["count"].top_k(10).min())
    shown = top.sort(["count", "value"], descending=[True, False]).head(10)
    return {
        **out,
        "unique": counts.height,
        "kind": "category",
        "top": [{"value": v, "count": c} for v, c in shown.iter_rows()],
        "other": int(present.len() - shown["count"].sum()),
        "longest": int(counts["value"].str.len_chars().max()),
    }


def _bar_edges(order: np.ndarray, unique: int) -> np.ndarray:
    """At most 20 bars of one width. For whole numbers each bar holds as many possible values as the next one: with
    any other width some bars would hold one value and some two, which looks like a step in the data."""
    low, high = order[0], order[-1]
    if unique < 2 or high - low >= 2**52 or (order != np.floor(order)).any():
        return np.histogram_bin_edges(order[[0, -1]], bins=min(20, unique) if unique > 1 else 1)
    each = max(1, int(np.ceil((high - low + 1) / 20)))
    return low - 0.5 + each * np.arange(int(np.ceil((high - low + 1) / each)) + 1)


def _in_sorted(order: np.ndarray, shares: tuple[float, ...]) -> np.ndarray:
    """np.quantile without its search, which is not needed in sorted values."""
    if np.isnan(order[-1]):
        return np.full(len(shares), np.nan)
    places = np.array(shares) * (len(order) - 1)
    below = np.floor(places).astype(int)
    low, high = order[below], order[np.minimum(below + 1, len(order) - 1)]
    return np.where(low == high, low, low + (high - low) * (places - below))


def _describe_numbers(present: pl.Series) -> dict:
    """Sorts once, and reads the quantiles, the bars and the number of different values from that."""
    values = present.cast(pl.Float64).to_numpy()
    order = np.sort(values)
    # Whole numbers beyond 2^53 can differ and still be the same decimal number.
    exact = np.abs(order[[0, -1]]).max() < 2**53 if present.dtype.is_integer() else not np.isnan(order[-1])
    unique = 1 + int(np.count_nonzero(order[1:] != order[:-1])) if exact else present.n_unique()
    mean, sd = float(values.mean()), float(values.std(ddof=1)) if len(values) > 1 else None
    skew = None
    if sd:
        z = (values - mean) / sd
        skew = float(np.mean(z * z * z))
    edges = _bar_edges(order, unique)
    below = np.append(np.searchsorted(order, edges[:-1], side="left"), len(order))
    return {
        "unique": unique,
        "kind": "number",
        "min": float(order[0]),
        "max": float(order[-1]),
        "mean": mean,
        "sd": sd,
        "skew": skew,
        "zeros": int(np.count_nonzero(values == 0)),
        "quantiles": {
            f"{int(q * 100)}%": float(v) for q, v in zip(QUANTILES, _in_sorted(order, QUANTILES), strict=True)
        },
        "histogram": {"edges": edges.tolist(), "counts": np.diff(below).tolist()},
    }


def _sampled(lf: pl.LazyFrame, columns: list[str], total: int) -> pl.DataFrame:
    """Up to `SAMPLE` rows picked at random, the same ones each time. Every n-th row could always be the same machine or
    the same weekday."""
    if total > SAMPLE:
        some = np.sort(np.random.default_rng(0).choice(total, SAMPLE, replace=False))
        lf = lf.with_row_index("__at").filter(
            pl.col("__at").is_in(pl.Series(some, dtype=pl.get_index_type()).implode())
        )
    return lf.select(columns).collect(engine="streaming")


def _target_numbers(column: pl.Series) -> np.ndarray:
    """The target as columns of numbers. Labels give one 0/1 column for each of the ten most common, and
    only one when there are two labels, because the second would say the same."""
    if core._is_numeric(column.dtype):
        return core._as_float(column)[:, None]
    text = column.cast(pl.String)
    counts = (
        text.drop_nulls().value_counts(name="__rows").sort(["__rows", column.name], descending=[True, False])
    )
    names = counts[column.name].head(10 if counts.height > 2 else 1)
    return np.column_stack([(text == name).cast(pl.Float64).to_numpy() for name in names])


def _strength(values: np.ndarray, target: np.ndarray) -> float:
    """Largest absolute rank correlation with a target column; 0 when either side does not vary."""
    from scipy.stats import rankdata

    if len(values) < 10 or np.ptp(values) == 0:
        return 0.0
    ranks = rankdata(values)
    links = [np.corrcoef(ranks, rankdata(t))[0, 1] for t in target.T if np.ptp(t) > 0]
    return float(max(map(abs, links), default=0.0))


def _told_apart(values: np.ndarray, outcome: np.ndarray) -> float:
    """How often a row of one outcome lies on its own side of a row of the other: 0.5 by chance, 1 when one
    limit splits them (the area under the ROC curve). 0 with fewer than 10 rows of either outcome.
    A rank correlation cannot say this, because with two outcomes it stays below 0.87 even then."""
    from scipy.stats import rankdata

    high = outcome == outcome.max()
    n, others = int(high.sum()), int((~high).sum())
    if min(n, others) < 10:
        return 0.0
    share = (rankdata(values)[high].sum() - n * (n + 1) / 2) / (n * others)
    return float(max(share, 1 - share))


def _relations(
    lf: pl.LazyFrame, schema: pl.Schema, target: str, total: int, event: str | None = None
) -> list[dict]:
    """How strongly each column goes with the target, on the scale of the overview (links.py). With an `event`, the
    goal is whether it happened sooner or later than usual, because a time that was cut short is not the real one."""
    from . import links

    both = [target, event] if event in schema else [target]
    names = [c for c in schema if c not in (ROW, *both)]
    df = _sampled(lf, [*both, *names], total).drop_nulls(both)
    if df.height < links.FEWEST:
        return []
    ready = {c: links.values_of(df[c]) for c in names}
    # A text with thousands of values is closer to a name. A table with a column for each would fill the memory.
    names = [c for c, (values, number) in ready.items() if number or values.max(initial=0) < links.LABELS]
    ready = [ready[c] for c in names]
    table = links.Table([v for v, _ in ready], [number for _, number in ready], names=names)
    if len(both) == 2 and core._is_numeric(df[target].dtype):
        value = tables.likely_event(tables.event_values(df[event]))
        if value is None:  # sooner or later than usual is not known before somebody says what happened
            return []
        happened = (df[event].cast(pl.String) == value).cast(pl.Float64).to_numpy()
        found = links.with_event(table, core._as_float(df[target]), happened)
    else:
        found = links.with_target(table, df[target])
    out = [
        {"column": name, "strength": abs(link.strength), "form": link.form}
        for name, link in zip(names, found, strict=True)
        if not np.isnan(link.strength)
    ]
    return sorted(out, key=lambda r: -r["strength"])


def leakage_warnings(
    store, lf, schema, target, roles, total, scoring_table=None, event: str | None = None
) -> list[dict]:
    """Columns that may contain the answer, with the evidence. Nothing is removed automatically."""
    both = [target, event] if event in schema else [target]
    names = [c for c in schema if c not in (ROW, *both) and roles.get(c) not in ("ignore", "weight")]
    df = _sampled(lf, [*both, *names], total).drop_nulls(both)
    if df.height < 30:
        return []
    found = _for_each(both, df, names, roles)
    if len(both) == 1:  # as after training, so it is asked before a model learns
        inputs = [c for c in names if roles.get(c) not in ("id", "group", "time")]
        within = next((c for c, role in roles.items() if role == "group"), None)
        told = {w["column"] for w in found if w["kind"] == "answer"}
        added = {c: e for c, e in _add_up(df, target, inputs, within).items() if c not in told}
        found = [w for w in found if w["column"] not in added]
        found += [{"column": c, "kind": "answer", "evidence": e} for c, e in added.items()]
    if scoring_table:
        found += _scoring_differences(store, lf, schema, names, scoring_table)
    return found


def _for_each(targets: list[str], df: pl.DataFrame, names: list[str], roles: dict) -> list[dict]:
    """Warnings about the answer. With a time and an event there are two answers, and a column gets one warning."""
    found: dict[str, dict] = {}
    for target in targets:
        for one in answer_warnings(df, target, names, roles):
            if len(targets) > 1:
                one["evidence"] = f"Compared with {target}: {one['evidence'][0].lower()}{one['evidence'][1:]}"
            if one["column"] not in found or (one["kind"], found[one["column"]]["kind"]) == ("answer", "id"):
                found[one["column"]] = one
    return list(found.values())


def suspects(df: pl.DataFrame, targets: list[str], names: list[str], within: str | None = None) -> list[dict]:
    """The inputs of a model that may give the answer away, with the evidence, from the rows it learns from. `within`
    is the column that says which rows belong together."""
    if df.height > SAMPLE:
        df = df.gather_every(df.height // SAMPLE)
    df = df.drop_nulls(targets)
    if df.height < 30:
        return []
    found = {w["column"]: w["evidence"] for w in _for_each(targets, df, names, {}) if w["kind"] == "answer"}
    if len(targets) == 1:
        found |= {c: e for c, e in _add_up(df, targets[0], names, within).items() if c not in found}
    return [{"column": c, "evidence": e} for c, e in found.items()]


def _add_up(df: pl.DataFrame, target: str, names: list[str], within: str | None) -> dict[str, str]:
    """Numbers that give the target exactly when they are added or subtracted, though none does alone: the last day
    less today is the time that is left. Then today is known, and only the last day, one value for the whole
    series, is asked about."""
    if not df[target].dtype.is_numeric() or df[target].n_unique() <= MOST_OUTCOMES:
        return {}
    numbers = [c for c in names if df[c].dtype.is_numeric() and df[c].null_count() <= 0.5 * df.height][:60]
    rows = df.select(target, *numbers).drop_nulls()
    # Many rows at the lowest or highest value: the target may have been cut there, such as at most 130 days left.
    low, high = rows[target].min(), rows[target].max()
    cut = [v for v in (low, high) if (rows[target] == v).mean() >= HEAPED] if low != high else []
    at_ends = rows.filter(pl.col(target).is_in(cut)).head(2000)
    rows = rows.filter(~pl.col(target).is_in(cut)).head(2000)
    if len(numbers) < 2 or rows.height < max(50, 3 * len(numbers)):
        return {}
    y = core._as_float(rows[target])
    x = np.column_stack([core._as_float(rows[c]) for c in numbers])
    spread = x.std(axis=0)
    if not np.isfinite(x).all() or not np.isfinite(y).all() or not y.std():
        return {}
    middle, unit = x.mean(axis=0), np.where(spread > 0, spread, 1.0)
    x = (x - middle) / unit
    goal = (y - y.mean()) / y.std()

    def exact(kept: list[int]) -> bool:
        part = x[:, kept]
        return bool(np.abs(goal - part @ np.linalg.lstsq(part, goal)[0]).max() < 2e-3)

    kept = [i for i in range(len(numbers)) if spread[i] > 0]
    if not kept or not exact(kept):
        return {}
    for i in [*reversed(kept)]:
        if len(kept) > 1 and exact(rest := [k for k in kept if k != i]):
            kept = rest
    if len(kept) < 2:
        return {}
    if cut:  # there the sum has to lie beyond the value where it was cut, or be that value
        there = np.column_stack([core._as_float(at_ends[numbers[i]]) for i in kept])
        gives = ((there - middle[kept]) / unit[kept]) @ np.linalg.lstsq(x[:, kept], goal)[0]
        limit = (core._as_float(at_ends[target]) - y.mean()) / y.std()
        beyond = np.where(at_ends[target].to_numpy() == high, gives - limit, limit - gives)
        if not (beyond > -2e-3).all():
            return {}
        if (beyond < 2e-3).all():
            cut = []
    called = asked = [numbers[i] for i in kept]
    if within in df.columns:
        steady = df.group_by(within).agg(pl.col(called).drop_nulls().n_unique()).select(called).max().row(0)
        asked = [c for c, n in zip(called, steady, strict=True) if n <= 1] or called
    else:  # without a group: one that holds still over many rows while another one moves on
        moves = df.select((pl.col(c) != pl.col(c).shift()).mean() for c in called).row(0)
        asked = [c for c, m in zip(called, moves, strict=True) if m <= 0.5 * max(moves)] or called
    ends = listed([{low: "lowest", high: "highest"}[v] for v in cut])
    at_end = f", except where {target} was cut at its {ends} value" if cut else ""
    said = {
        c: f"Together with {listed([o for o in called if o != c])} it gives {target} exactly, by adding and subtracting"
        f"{at_end}."
        for c in asked
    }
    for i in set(range(len(numbers))) - set(
        kept
    ):  # the same numbers once more, such as the days and the last day
        for k in [k for k in kept if numbers[k] in asked and spread[i] > 0]:
            if min(np.abs(x[:, i] - x[:, k]).max(), np.abs(x[:, i] + x[:, k]).max()) < 1e-6:
                said[numbers[i]] = said[numbers[k]]
    return said


def answer_warnings(df: pl.DataFrame, target: str, names: list[str], roles: dict) -> list[dict]:
    goal, found = _target_numbers(df[target]), []
    if np.ptp(goal, axis=0).max() == 0:
        return []
    kinds = df[target].n_unique()
    two = kinds == 2

    numeric_goal = core._is_numeric(df[target].dtype) and df[target].n_unique() > 20
    outcome = None if numeric_goal else df[target].cast(pl.String).replace(_YES_NO)

    several = 2 < kinds <= MOST_OUTCOMES and not numeric_goal

    def warn(column: str, kind: str, evidence: str) -> None:
        found.append({"column": column, "kind": kind, "evidence": evidence})

    def single(name: str) -> None:
        said = found and found[-1]["column"] == name
        if outcome is not None and not said and (text := _single_values(df[name], outcome, len(names))):
            warn(name, "answer", text)

    for name in names:
        column = df[name]
        present = column.is_not_null().to_numpy()
        blank = (~present).astype(float)
        if 0.01 < blank.mean() < 0.99 and (link := _strength(blank, goal)) > 0.8:
            warn(
                name,
                "answer",
                f"Whether it is filled in almost gives the target away (correlation {link:.2f}).",
            )
            continue
        if present.sum() < 30:
            single(name)
            continue
        if core._is_numeric(column.dtype):
            link = _strength(core._as_float(column.filter(present)), goal[present])
            whole = column.dtype.is_integer() and column.drop_nulls().n_unique() == present.sum()
            sure = 0.0
            if two and not names_rows_by_name(name, roles):
                sure = _told_apart(core._as_float(column.filter(present)), goal[present, 0])
            if link > 0.95:
                warn(name, "answer", f"Almost the same as the target (rank correlation {link:.2f}).")
            elif sure > 0.98:  # strong measurements that are known before the outcome stay below this
                text = (
                    f"Its value alone tells the two outcomes apart (right for {sure:.1%} of pairs of rows)."
                )
                warn(name, "answer", text)
            elif (roles.get(name) == "id" or whole) and link > max(0.1, 4 / np.sqrt(present.sum())):
                warn(
                    name,
                    "id",
                    f"This identifier goes with the target (rank correlation {link:.2f}). Row order may leak.",
                )
        said = found and found[-1]["column"] == name
        look = several and not said and not names_rows_by_name(name, roles)
        if look and (text := _one_apart(column, df[target].cast(pl.String))):
            warn(name, "answer", text)
        # A number can be a code for the outcome without going up and down with it.
        if not (found and found[-1]["column"] == name):
            pairs = pl.DataFrame({"k": column.cast(pl.String), "y": df[target].cast(pl.String)}).drop_nulls()
            levels = pairs["k"].n_unique()
            if levels <= pairs.height / 5:
                best = (
                    pairs.group_by("k", "y").len().group_by("k").agg(pl.col("len").max())["len"].sum()
                    / pairs.height
                )
                usual = pairs["y"].value_counts()["count"].max() / pairs.height
                if not numeric_goal and best > 0.98 and best - usual > 0.02:
                    warn(name, "answer", f"Its value alone predicts the target for {best:.1%} of rows.")
        single(name)
    return found


HEAPED = 0.05  # of the rows at the lowest or highest value of a target: it may have been cut there
MOST_OUTCOMES = 20  # with more, one of them is told apart by chance too easily


def names_rows_by_name(name: str, roles: dict) -> bool:
    return roles.get(name) == "id" or tables.names_rows(name)


def _one_apart(column: pl.Series, outcome: pl.Series) -> str | None:
    """Whether a column alone separates one of several outcomes from all others, in words. A model that is good at
    that outcome may then only repeat the column, although the others stay hard."""
    pairs = pl.DataFrame({"value": column, "outcome": outcome}).drop_nulls()
    sizes = {
        o: n for o, n in pairs["outcome"].value_counts().iter_rows() if n >= max(30, 0.05 * pairs.height)
    }
    if len(pairs) < 100:
        return None
    levels = pairs["value"].n_unique()
    best = (0.0, "", "")
    for one, size in sorted(sizes.items()):
        mine = (pairs["outcome"] == one).to_numpy()
        if core._is_numeric(column.dtype) and levels > 20:
            sure, unit = _told_apart(core._as_float(pairs["value"]), mine.astype(float)), "pairs of rows"
        elif levels <= pairs.height / 5:
            each = pairs.select("value", mine=pl.Series(mine)).group_by("value").agg(pl.len(), pl.sum("mine"))
            right = each.select(pl.max_horizontal("mine", pl.col("len") - pl.col("mine")).sum()).item()
            sure, unit = right / pairs.height, "rows"
            if sure - max(size, pairs.height - size) / pairs.height <= 0.02:
                continue
        else:
            continue
        best = max(best, (sure, one, unit))
    if best[0] <= 0.98:
        return None
    return f"Its value alone tells {best[1]} from all other outcomes (right for {best[0]:.1%} of {best[2]})."


_YES_NO = {"true": "yes", "false": "no"}


def _single_values(column: pl.Series, outcome: pl.Series, columns: int) -> str | None:
    """Values that always go with one outcome, in words, or None. A value counts when it covers at least 20 rows and
    1% of them, and when chance would hardly ever do this in any of the columns.

    A column can give the answer away in a few of its values only, such as "Death" as the reason why a study ended,
    while the others say nothing. "Blank" and "filled in" are looked at as values too."""
    values = column.cast(pl.String).replace(_YES_NO) if column.dtype == pl.Boolean else column.cast(pl.String)
    filled = values.is_not_null()
    pairs = pl.DataFrame({"value": values, "outcome": outcome})
    share = dict(outcome.value_counts(normalize=True, name="__rows").iter_rows())
    enough = max(20, 0.01 * len(outcome))
    kept = pairs.with_columns(pl.when(pl.len().over("value") >= enough).then("value").alias("value"))
    groups = [((f'the {n:,} rows with "{v}"'), n, o) for v, n, o in _pure(kept.drop_nulls("value"), "value")]
    if filled.any() and not filled.all():
        words = {True: "rows where it is filled in", False: "rows where it is blank"}
        halves = pairs.with_columns(filled.alias("value"))
        # A value that says it already needs no second sentence about the same rows.
        groups = [
            *((f"the {n:,} {words[v]}", n, o) for v, n, o in _pure(halves, "value") if n >= enough),
            *groups,
        ]
    found = [g for g in groups if share[g[2]] ** g[1] * columns < 1e-6]
    if not found:
        return None
    first = found[0]
    text = f"All {first[0].removeprefix('the ')} are {first[2]}"
    same = [g for g in found[1:] if g[2] == first[2] and "where it is" not in first[0]]
    if same:
        text += f", and so are {same[0][0]}"
    return text + "."


def _pure(pairs: pl.DataFrame, by: str) -> list[tuple]:
    """The values that only occur with one outcome: (value, rows, outcome), the most rows first."""
    each = pairs.group_by(by).agg(
        pl.len().alias("n"), pl.col("outcome").n_unique().alias("k"), pl.first("outcome")
    )
    return (
        each.filter(pl.col("k") == 1)
        .sort(["n", by], descending=[True, False])
        .select(by, "n", "outcome")
        .rows()
    )


def _scoring_differences(store, lf, schema, names, scoring_table) -> list[dict]:
    """Compare feature columns only with the rows to be scored; no target is read."""
    other, _ = tables.scoped_scan(store, scoring_table, "all")
    there, found = other.collect_schema(), []
    for name in names:
        if name not in there:
            found.append(
                {"column": name, "kind": "missing", "evidence": f"Not present in '{scoring_table}'."}
            )
            continue
        if schema[name] != pl.String or there[name] != pl.String:
            continue
        known = lf.select(pl.col(name).drop_nulls().unique()).collect().to_series()
        fresh = other.select(pl.col(name).drop_nulls()).collect().to_series()
        if known.len() > 0.5 * lf.select(pl.len()).collect().item():
            continue  # free text: new values are expected
        new = fresh.filter(~fresh.is_in(known.implode()))
        if new.len():
            sample = ", ".join(new.unique(maintain_order=True).head(3).to_list())
            text = f"{new.len():,} rows in '{scoring_table}' have values never seen here, such as {sample}."
            found.append({"column": name, "kind": "new values", "evidence": text})
    return found


def _shape_warnings(facts: list[dict], roles: dict, total: int) -> list[dict]:
    found = []
    for f in facts:
        role = roles.get(f["name"])
        if f["count"] == 0:
            found.append({"column": f["name"], "kind": "empty", "evidence": "Every value is missing."})
        elif f["unique"] == 1 and not f["missing"]:
            found.append(
                {"column": f["name"], "kind": "constant", "evidence": "Every row has the same value."}
            )
        elif role == "id" and f["unique"] < f["count"]:
            text = f"{f['count'] - f['unique']:,} rows repeat an id. Rows about the same thing should stay together."
            found.append({"column": f["name"], "kind": "repeated id", "evidence": text})
        elif (
            role == "feature"
            and f["unique"] > 0.9 * total
            and (f["kind"] == "category" or (f["type"] in core.WHOLE_TYPES and tables.names_rows(f["name"])))
        ):
            found.append(
                {"column": f["name"], "kind": "identifier", "evidence": "Almost every row has its own value."}
            )
    return found
