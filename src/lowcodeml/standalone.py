"""Labels, combinations and rows that a regression has nothing to compare with.

A label with one row gets a number that fits this row exactly, so the row shows no error, and any p-value would be made of
rounding. The same goes for a label whose rows all lie in one cluster. One rule for every regression: such rows are left
out, the label is named, and the answer says what to do. The numbers of all others stay as they were."""

from __future__ import annotations

from dataclasses import dataclass, field
from itertools import combinations

import numpy as np
import polars as pl

from . import codes, counted, stats
from . import portable as core
from .portable import PipelineError
from .project import Store

WHOLE = 1 - 1e-7  # a row that decides this much of its own expected value stands alone
FEW = 5  # below this many rows a label has rough numbers
TOLD = 5  # labels named in one sentence


def rows_alone(x: np.ndarray, sides: np.ndarray | None = None) -> np.ndarray:
    """Which rows a mix of the columns has to itself, or which rows of a cluster (`sides`)."""
    away = x - x.mean(axis=0)
    spread = away.std(axis=0)
    moves = spread > 1e-12 * np.maximum(np.abs(x).max(axis=0), 1e-300)
    z = np.column_stack([np.ones(len(x)), away[:, moves] / spread[moves]])
    size, turn = np.linalg.eigh(z.T @ z)
    kept = size > 1e-10 * size.max()
    q = z @ (turn[:, kept] / np.sqrt(size[kept]))
    pull = np.einsum("ij,ij->i", q, q)
    if sides is None:
        return pull > WHOLE
    out = np.zeros(len(x), dtype=bool)
    for side in np.flatnonzero(np.bincount(sides, weights=pull) > WHOLE):
        at = np.flatnonzero(sides == side)
        share, ways = np.linalg.eigh(q[at].T @ q[at])
        weight = np.abs(q[at] @ ways[:, share > WHOLE])
        if weight.size:
            out[at[(weight > 1e-4 * weight.max(axis=0)).any(axis=1)]] = True
    return out


@dataclass
class LeftOut:
    """What a regression goes on with, and what it says about the rows that are gone."""

    df: pl.DataFrame
    checks: list[dict] = field(default_factory=list)
    code: list[str] = field(default_factory=list)  # the same for the printed program
    rows: int = 0


def leave_out(
    store: Store,
    df: pl.DataFrame,
    factors: list[str],
    references: dict[str, str] | None,
    known: dict,
    cluster: list[str] | None = None,
    products: list[list[str]] | None = None,
) -> LeftOut:
    out, names, places = LeftOut(df), [], pl.Series(np.arange(df.height))
    asked = codes.ask_labels(known, references) or {}
    for _ in range(df.width + 50):
        if names:
            _still_there(store, out.df, factors, asked, names, cluster, known)
        _, x, _ = stats.factor_matrix(out.df, factors, references, known)
        if names and _rank(x) < x.shape[1]:
            raise _nothing_left(
                store,
                names,
                cluster,
                "Without it some factors repeat each other exactly. Remove one of them.",
            )
        x = _with_products(out.df, factors, products, x)
        if len(x) <= x.shape[1] + 2:
            break  # too few for so many terms, which the regression says itself
        sides = _sides(out.df, cluster)
        gone = rows_alone(x, sides)
        if not gone.any():
            break
        names += _named(out.df, gone, sides, factors, products, known, x)
        out.rows += int(gone.sum())
        out.df, places = out.df.filter(pl.Series(~gone)), places.filter(pl.Series(~gone))
        if out.df.height < 3:
            raise _nothing_left(store, names, cluster, "Without it nothing is left to compare.")
    if names:
        out.checks.append(
            stats._check("rows that stand alone", False, _sentence(store, names, cluster, out.rows))
        )
        lost = np.setdiff1d(np.arange(df.height), places.to_numpy())
        out.code += [
            "# rows that stand alone in the model have no error to judge them by",
            f"df = df.filter(~pl.int_range(pl.len()).is_in({lost.tolist()!r}))",
        ]
    out.checks += _few(store, out.df, factors, cluster, known)
    return out


def without_single_labels(store: Store, df: pl.DataFrame, factors: list[str], known: dict) -> LeftOut:
    """The same for rows whose factors may have blanks: a label that one row has goes, and its row with it."""
    out, names = LeftOut(df), []
    for f in [f for f in factors if not core._is_numeric(df[f].dtype)]:
        single = out.df.drop_nulls(f).group_by(f).len().filter(pl.col("len") == 1)[f].sort()
        if single.is_empty():
            continue
        names += [(f"{f} = {codes.say(known, f, [str(v)])[0]}", 1) for v in single]
        out.df = out.df.filter(pl.col(f).is_null() | ~pl.col(f).is_in(single.implode()))
        if out.df[f].drop_nulls().n_unique() < 2:
            raise _nothing_left(store, names, None, _one_label(f))
    out.rows = df.height - out.df.height
    if names:
        out.checks.append(
            stats._check("rows that stand alone", False, _sentence(store, names, None, out.rows))
        )
    out.checks += _few(store, out.df.drop_nulls(factors), factors, None, known)
    return out


def refuse(store: Store, df, x: np.ndarray, sides, factors: list[str], known, unit: str | None) -> None:
    """For a regression that cannot go on without some rows, such as one of a survey."""
    if (gone := rows_alone(x, sides)).any():
        names = _named(df, gone, sides, factors, None, known, x)
        raise PipelineError(
            f"There is no answer for {_listed(store, names)}: {_why([unit] if unit else None)}. Join it with another label, or "
            "leave its rows out with a filter.",
            "alone",
        )


def _with_products(df, factors, products, x: np.ndarray) -> np.ndarray:
    if not products:
        return x
    parts, at = {}, 0
    for f in factors:
        wide = _wide(df, f)
        parts[f] = x[:, at : at + wide]
        at += wide
    both = [(parts[a][:, :, None] * parts[b][:, None, :]).reshape(len(x), -1) for a, b in products]
    return np.column_stack([x, *both])


def _sides(df: pl.DataFrame, cluster: list[str] | None) -> np.ndarray | None:
    if not cluster:
        return None
    return np.unique(core.alike(df, cluster).to_numpy(), return_inverse=True)[1]


def _still_there(store: Store, df, factors, asked: dict, names, cluster, known) -> None:
    """Whether each factor can still be compared once rows are gone, also with the label that was asked for."""
    for f in factors:
        left = df[f].cast(pl.String).unique()
        if len(left) < 2:
            raise _nothing_left(store, names, cluster, _one_label(f))
        if f in asked and asked[f] not in left:
            label = codes.say(known, f, [asked[f]])[0]
            raise PipelineError(
                f"Nothing can be compared with {f} = {label}: {_why(cluster)}. Choose another label of {f} to compare with.",
                "alone",
            )


def _one_label(factor: str) -> str:
    return f"Without it {factor} has the same value in all rows."


def _rank(x: np.ndarray) -> int:
    away = x - x.mean(axis=0)
    size = away.std(axis=0)
    return int(np.linalg.matrix_rank(away / np.where(size > 0, size, 1.0)))


def _named(
    df: pl.DataFrame, gone: np.ndarray, sides, factors, products, known, x: np.ndarray
) -> list[tuple[str, int]]:
    """The labels, combinations and values that lose all of their rows, with how many those are."""
    side = pl.Series("__side", np.zeros(len(gone)) if sides is None else sides)
    seen, out = df.with_columns(pl.Series("__gone", gone), side), []
    told = np.zeros(len(gone), dtype=bool)
    labels = [f for f in factors if not core._is_numeric(df[f].dtype) or df[f].drop_nulls().n_unique() == 2]
    asked = [list(p) for p in products or [] if set(p) <= set(labels)]
    numbers = [f for f in factors if f not in labels]

    def lost_whole(keys: list[str]) -> None:
        lost = (
            seen.group_by(keys, maintain_order=True)
            .agg(pl.col("__gone").all() & (pl.col("__side").n_unique() == 1), pl.len().alias("__rows"))
            .filter("__gone")
        )
        for row in lost.iter_rows(named=True):
            mine = np.logical_and.reduce([(df[k] == row[k]).to_numpy() for k in keys])
            if (mine & ~told).any():
                told[mine] = True
                said = (
                    f"{k} = {codes.say(known, k, stats.words(pl.Series([row[k]])).to_list())[0]}"
                    for k in keys
                )
                out.append((" with ".join(said), row["__rows"]))

    for keys in [*([f] for f in labels), *asked]:
        lost_whole(keys)
    fault = _at_fault(df, gone & ~told, sides, numbers, factors, x) if (gone & ~told).any() else []
    if not fault:  # no number is it, so two labels that only these rows bring together
        for pair in combinations(labels, 2):
            lost_whole(list(pair))
    if rest := int((gone & ~told).sum()):
        out.append(
            (f"values of {' or '.join(fault or numbers or factors)} that no other row comes near", rest)
        )
    return out


def _at_fault(df: pl.DataFrame, gone: np.ndarray, sides, numbers: list[str], factors, x) -> list[str]:
    """The columns of numbers without which these rows are not alone."""
    parts, at = (
        {},
        x.shape[1] - sum(_wide(df, f) for f in factors) if x.shape[1] and np.ptp(x[:, 0]) == 0 else 0,
    )
    for f in factors:
        parts[f] = np.arange(at, at + _wide(df, f))
        at += _wide(df, f)
    found = []
    for f in numbers:
        others = np.delete(x, parts[f], axis=1)
        if not others.shape[1] or not rows_alone(others, sides)[gone].any():
            found.append(f)
    return found


def _wide(df: pl.DataFrame, factor: str) -> int:
    return 1 if core._is_numeric(df[factor].dtype) else df[factor].n_unique() - 1


def _listed(store: Store, names: list[tuple[str, int]]) -> str:
    if counted.least(store) is not None:
        return "a label, a combination or a value"
    more = f" and {len(names) - TOLD} more" if len(names) > TOLD else ""
    return ", ".join(f"{what} ({rows:,} row{'' if rows == 1 else 's'})" for what, rows in names[:TOLD]) + more


def _why(cluster: list[str] | None) -> str:
    where = (
        f"all rows of it lie in one {' and '.join(cluster)}" if cluster else "one row alone shows no error"
    )
    return f"{where}, so nobody can say how sure a number for it would be"


def _sentence(store: Store, names: list[tuple[str, int]], cluster, rows: int) -> str:
    many = "" if counted.least(store) is not None or len(names) == 1 else f"{rows:,} rows: "
    return (
        f"Left out: {many}{_listed(store, names)}. The reason: {_why(cluster)}. All numbers here come from the other rows. "
        "Join it with another label, or collect more rows."
    )


def _nothing_left(store: Store, names: list[tuple[str, int]], cluster, why: str) -> PipelineError:
    return PipelineError(
        f"There is no answer for {_listed(store, names)}: {_why(cluster)}. {why} "
        + (
            "Leave this factor out, or compare one value for each group, such as its average."
            if cluster
            else "Join it with another label, or leave this factor out."
        ),
        "alone",
    )


def _few(store: Store, df: pl.DataFrame, factors: list[str], cluster, known) -> list[dict]:
    """Labels with 2 to 4 rows, or in 2 to 4 clusters, have numbers, but rough ones."""
    if counted.least(store) is not None:
        return []
    what = pl.struct(cluster).n_unique() if cluster else pl.len()
    names = []
    for f in factors:
        if core._is_numeric(df[f].dtype):
            continue
        few = df.group_by(f).agg(what.alias("__many")).filter(pl.col("__many") < FEW).sort("__many", f)
        names += [f"{f} = {codes.say(known, f, [str(v)])[0]} ({many})" for v, many in few.iter_rows()]
    if not names:
        return []
    unit = " and ".join(cluster) if cluster else "rows"
    more = f" and {len(names) - TOLD} more" if len(names) > TOLD else ""
    text = (
        f"Fewer than {FEW} {'different values of ' if cluster else ''}{unit}: {', '.join(names[:TOLD])}{more}. The numbers of "
        "such a label are rough, and a small p-value for it is often chance."
    )
    return [stats._check("rows per label", False, text)]


__all__ = ["LeftOut", "leave_out", "refuse", "rows_alone", "without_single_labels"]
