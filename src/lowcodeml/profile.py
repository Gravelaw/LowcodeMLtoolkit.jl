"""Facts about every column, and columns that would make a model look better than it is."""

from __future__ import annotations

import numpy as np
import polars as pl

from . import data as tables
from . import portable as core
from .portable import ROW, PipelineError
from .project import Progress, Store, silent

SAMPLE = 200_000  # rows used for relationships between columns; column facts always use every row
QUANTILES = (0.05, 0.25, 0.5, 0.75, 0.95)


def profile(
    store: Store,
    table: str,
    *,
    columns: list[str] | None = None,
    scoring_table: str | None = None,
    progress: Progress = silent,
) -> dict:
    """Describe each column from all rows in scope, one column at a time to keep memory low."""
    progress("Reading the table")
    lf, scope = tables.scoped_scan(store, table)
    schema = lf.collect_schema()
    names = columns or [c for c in schema if c != ROW]
    unknown = [c for c in names if c not in schema]
    if unknown:
        raise PipelineError(f"No column named {', '.join(unknown)}.", "column_missing")
    types = tables.table_types(store, table)
    facts = []
    for done, name in enumerate(names):
        progress(f"Column {done + 1} of {len(names)}: {name}", done / len(names))
        column = lf.select(name).collect().to_series()
        facts.append({"name": name, "type": types.get(name, "derived"), **describe(column)})
    roles = store.table_entry(table)["roles"]
    target = next((c for c, r in roles.items() if r == "target"), None)
    out = {"table": table, **scope, "columns": facts, "target": target, "warnings": []}
    if target and target in schema:
        progress(f"Comparing the columns with {target}")
        out["warnings"] = leakage_warnings(store, lf, schema, target, roles, scope["total"], scoring_table)
        out["target_relation"] = _relations(lf, schema, target, scope["total"])
    out["warnings"] += _shape_warnings(facts, roles, scope["total"])
    return out


def describe(column: pl.Series) -> dict:
    total, missing = column.len(), column.null_count()
    out = {"count": total - missing, "missing": missing, "missing_pct": 100 * missing / max(total, 1)}
    present = column.drop_nulls()
    out["unique"] = present.n_unique()
    if present.len() == 0:
        return {**out, "kind": "empty"}
    dtype = column.dtype
    if dtype.is_numeric():
        values = present.cast(pl.Float64).to_numpy()
        mean, sd = float(values.mean()), float(values.std(ddof=1)) if len(values) > 1 else None
        low, high = float(values.min()), float(values.max())
        skew = float(np.mean(((values - mean) / sd) ** 3)) if sd else None
        bins = min(20, out["unique"]) if out["unique"] > 1 else 1
        counts, edges = np.histogram(values, bins=bins)
        cuts = np.quantile(values, QUANTILES)
        return {
            **out,
            "kind": "number",
            "min": low,
            "max": high,
            "mean": mean,
            "sd": sd,
            "skew": skew,
            "zeros": int((values == 0).sum()),
            "quantiles": {f"{int(q * 100)}%": float(v) for q, v in zip(QUANTILES, cuts, strict=True)},
            "histogram": {"edges": edges.tolist(), "counts": counts.tolist()},
        }
    if dtype.is_temporal():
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
    top = (
        present.cast(pl.String)
        .alias("value")
        .value_counts(sort=True)
        .sort(["count", "value"], descending=[True, False])
    )
    shown = top.head(10)
    return {
        **out,
        "kind": "category",
        "top": [{"value": v, "count": c} for v, c in shown.iter_rows()],
        "other": int(present.len() - shown["count"].sum()),
        "longest": int(present.cast(pl.String).str.len_chars().max()),
    }


def _sampled(lf: pl.LazyFrame, columns: list[str], total: int) -> pl.DataFrame:
    if total > SAMPLE:
        step = total // SAMPLE
        lf = lf.gather_every(step)
    return lf.select(columns).collect()


def _target_numbers(column: pl.Series) -> np.ndarray:
    """The target as columns of numbers. Labels give one 0/1 column for each of the ten most common, and
    only one when there are two labels, because the second would say the same."""
    if core._is_numeric(column.dtype):
        return core._as_float(column)[:, None]
    text = column.cast(pl.String)
    counts = text.drop_nulls().value_counts().sort(["count", column.name], descending=[True, False])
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


def _explained(labels: pl.Series, goal: np.ndarray) -> float:
    """Share of the variation of `goal` that the averages per label explain."""
    means = pl.DataFrame({"k": labels, "y": goal}).with_columns(pl.col("y").mean().over("k").alias("m"))
    whole = float(np.var(goal))
    return float(np.var(means["m"].to_numpy())) / whole if whole else 0.0


def _relations(lf: pl.LazyFrame, schema: pl.Schema, target: str, total: int) -> list[dict]:
    """How strongly each column goes with the target, on a 0 to 1 scale."""
    names = [c for c in schema if c not in (ROW, target)]
    df = _sampled(lf, [target, *names], total).drop_nulls(target)
    if df.height < 10:
        return []
    goal, out = _target_numbers(df[target]), []
    for name in names:
        column = df[name]
        present = column.is_not_null().to_numpy()
        if core._is_numeric(column.dtype):
            value, method = (
                _strength(core._as_float(column.filter(present)), goal[present]),
                "rank correlation",
            )
        else:
            if column.n_unique() > 0.5 * df.height:
                continue
            labels = column.cast(pl.String).fill_null("(missing)")
            levels = labels.n_unique()
            explained = max(_explained(labels, g) for g in goal.T)
            # Remove the share that random labels would explain, so columns with many labels gain nothing.
            adjusted = max(0.0, 1 - (1 - explained) * (df.height - 1) / max(df.height - levels, 1))
            value, method = float(np.sqrt(adjusted)), "correlation ratio"
        out.append({"column": name, "strength": value, "method": method})
    return sorted(out, key=lambda r: -r["strength"])


def leakage_warnings(store, lf, schema, target, roles, total, scoring_table=None) -> list[dict]:
    """Columns that may contain the answer, with the evidence. Nothing is removed automatically."""
    names = [c for c in schema if c not in (ROW, target) and roles.get(c) != "ignore"]
    df = _sampled(lf, [ROW, target, *names], total).drop_nulls(target)
    if df.height < 30:
        return []
    goal, found = _target_numbers(df[target]), []
    if np.ptp(goal, axis=0).max() == 0:
        return []
    several = df[target].n_unique() > 2

    def warn(column: str, kind: str, evidence: str) -> None:
        found.append({"column": column, "kind": kind, "evidence": evidence})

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
            continue
        if core._is_numeric(column.dtype):
            link = _strength(core._as_float(column.filter(present)), goal[present])
            whole = column.dtype.is_integer() and column.drop_nulls().n_unique() == present.sum()
            if link > 0.95:
                warn(name, "answer", f"Almost the same as the target (rank correlation {link:.2f}).")
            elif (roles.get(name) == "id" or whole) and link > max(0.1, 4 / np.sqrt(present.sum())):
                warn(
                    name,
                    "id",
                    f"This identifier goes with the target (rank correlation {link:.2f}). Row order may leak.",
                )
        # A number can stand for each of several classes without going up and down with any of them.
        if not core._is_numeric(column.dtype) or (several and not (found and found[-1]["column"] == name)):
            pairs = pl.DataFrame({"k": column.cast(pl.String), "y": df[target].cast(pl.String)}).drop_nulls()
            levels = pairs["k"].n_unique()
            if levels <= pairs.height / 5:
                best = (
                    pairs.group_by("k", "y").len().group_by("k").agg(pl.col("len").max())["len"].sum()
                    / pairs.height
                )
                usual = pairs["y"].value_counts()["count"].max() / pairs.height
                numeric_goal = core._is_numeric(df[target].dtype) and df[target].n_unique() > 20
                if not numeric_goal and best > 0.98 and best - usual > 0.02:
                    warn(name, "answer", f"Its value alone predicts the target for {best:.1%} of rows.")
    if scoring_table:
        found += _scoring_differences(store, lf, schema, names, scoring_table)
    return found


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
        elif role == "feature" and f["kind"] == "category" and f["unique"] > 0.9 * total:
            found.append(
                {"column": f["name"], "kind": "identifier", "evidence": "Almost every row has its own value."}
            )
    return found
