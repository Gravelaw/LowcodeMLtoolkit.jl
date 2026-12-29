"""Blanks filled several times, for a regression: chained equations with the outcome in them, and Rubin's rules, which add to
the range how much the fills differ. One fill for each blank would treat a guess as a measurement."""

from __future__ import annotations

import math

import numpy as np
import polars as pl
import scipy

from . import codes, counted, kinds, standalone, stats
from . import portable as core
from .portable import PipelineError
from .project import Store

SETS, ROUNDS, DONORS = 20, 10, 5
MOST_BLANK = 0.5
MOST_ROWS = 50_000
MOST_LABELS = 30


def filled(df: pl.DataFrame, factors: list[str], y: np.ndarray, sets: int = SETS, seed: int = 0):
    """`sets` copies of the table without blanks in `factors`. Each blank is drawn from what all other columns and the
    outcome say about it: numbers by predictive mean matching, so that a fill is always a value that occurs, and labels by
    logistic steps. The coefficients are drawn anew each time, so the copies differ as much as the data leave open."""
    rng = np.random.default_rng(seed)
    blank = {f: df[f].is_null().to_numpy() for f in factors}
    todo = sorted((f for f in factors if blank[f].any()), key=lambda f: int(blank[f].sum()))
    numbers = {f for f in factors if core._is_numeric(df[f].dtype)}
    levels, start = {}, {}
    for f in factors:
        if f in numbers:
            start[f] = core._as_float(df[f])
        else:
            text = df[f].cast(pl.String)
            common = (
                text.drop_nulls().value_counts(name="__rows").sort(["__rows", f], descending=[True, False])
            )
            levels[f] = common[f].to_list()
            if len(levels[f]) > MOST_LABELS:
                raise PipelineError(f"'{f}' has {len(levels[f])} labels; use at most {MOST_LABELS}.")
            start[f] = (
                text.replace_strict(
                    {v: i for i, v in enumerate(levels[f])}, default=None, return_dtype=pl.Int64
                )
                .fill_null(0)
                .to_numpy()
                .copy()
            )
    scaled = (y - y.mean()) / (y.std() or 1.0)

    def seen_by(f: str, now: dict) -> np.ndarray:
        parts = [np.ones(len(y)), scaled]
        for g in factors:
            if g == f:
                continue
            if g in numbers:
                parts.append((now[g] - now[g].mean()) / (now[g].std() or 1.0))
            else:
                parts += [(now[g] == i).astype(float) for i in range(1, len(levels[g]))]
        return np.column_stack(parts)

    for _ in range(sets):
        now = {f: v.copy() for f, v in start.items()}
        for f in todo:  # a first guess: any value that occurs
            now[f][blank[f]] = rng.choice(start[f][~blank[f]], int(blank[f].sum()))
        for _ in range(ROUNDS if len(todo) > 1 else 1):
            for f in todo:
                x, gone = seen_by(f, now), blank[f]
                draw = _number if f in numbers else _label
                now[f][gone] = draw(rng, x[~gone], now[f][~gone], x[gone])
        yield df.with_columns(
            pl.Series(f, now[f] if f in numbers else [levels[f][i] for i in now[f]]) for f in todo
        )


def _number(rng, x: np.ndarray, y: np.ndarray, wanted: np.ndarray) -> np.ndarray:
    """Values of rows that the regression expects to be alike (predictive mean matching, 5 donors)."""
    inner = np.linalg.inv(x.T @ x + 1e-8 * len(x) * np.eye(x.shape[1]))
    found = inner @ (x.T @ y)
    free = max(len(y) - x.shape[1], 1)
    spread = math.sqrt(float(((y - x @ found) ** 2).sum()) / rng.chisquare(free))
    drawn = found + spread * np.linalg.cholesky(inner) @ rng.standard_normal(len(found))
    near, at = x @ found, wanted @ drawn
    order = np.argsort(near, kind="stable")
    line = near[order]
    many = min(DONORS, len(line))
    middle = np.searchsorted(line, at)
    # The nearest few lie among as many on either side.
    beside = np.clip(middle[:, None] + np.arange(-many, many), 0, len(line) - 1)
    gap = np.abs(line[beside] - at[:, None])
    gap[:, 1:][beside[:, 1:] == beside[:, :-1]] = np.inf  # the ends came in more than once
    picked = np.argsort(gap, axis=1, kind="stable")[np.arange(len(at)), rng.integers(0, many, len(at))]
    return y[order[beside[np.arange(len(at)), picked]]]


def _label(rng, x: np.ndarray, y: np.ndarray, wanted: np.ndarray) -> np.ndarray:
    """Labels, the most common one first: is it this one, and if not, is it the next? One logistic regression each."""
    out = np.full(len(wanted), int(y.max()))
    open_ = np.ones(len(wanted), dtype=bool)
    left = np.ones(len(y), dtype=bool)
    for k in range(int(y.max())):
        is_it = (y[left] == k).astype(float)
        found, spread = _logistic(x[left], is_it)
        drawn = found + np.linalg.cholesky(spread) @ rng.standard_normal(len(found))
        yes = rng.random(len(wanted)) < scipy.special.expit(wanted @ drawn)
        out[open_ & yes] = k
        open_ &= ~yes
        left &= y != k
    return out


def _logistic(x: np.ndarray, y: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """A weak pull towards 0 keeps the coefficients in bounds where a label is rare."""
    pull = np.full(x.shape[1], 1 / 2.5**2)
    pull[0] = 1 / 10**2
    found = np.zeros(x.shape[1])
    for _ in range(50):
        p = scipy.special.expit(x @ found)
        inner = (x * (p * (1 - p))[:, None]).T @ x + np.diag(pull)
        step = np.linalg.solve(inner, x.T @ (y - p) - pull * found)
        found += step * min(1.0, 4 / max(np.abs(step).max(), 1e-300))
        if np.abs(step).max() < 1e-6:
            break
    return found, np.linalg.inv(inner)


def joined(found: np.ndarray, errors: np.ndarray, free: float, alpha: float) -> list[dict]:
    """Rubin's rules, with the degrees of freedom of Barnard and Rubin. One line for each coefficient: `found` and `errors`
    hold a row for each filled table."""
    sets = len(found)
    middle, inside, between = found.mean(axis=0), (errors**2).mean(axis=0), found.var(axis=0, ddof=1)
    out = []
    for value, w, b in zip(middle, inside, between, strict=True):
        whole = w + (1 + 1 / sets) * b
        lost = (1 + 1 / sets) * b / whole  # the part of the uncertainty that comes from the blanks
        seen = (free + 1) / (free + 3) * free * (1 - lost)
        df = 1 / (lost**2 / (sets - 1) + 1 / seen)
        error = math.sqrt(whole)
        half = scipy.stats.t.isf(alpha / 2, df) * error
        out.append(
            {
                "estimate": float(value),
                "se": error,
                "interval": [float(value - half), float(value + half)],
                "p": float(2 * scipy.stats.t.sf(abs(value) / error, df)),
                "df": float(df),
                "wider": float(math.sqrt(whole / w) - 1),
            }
        )
    return out


def regression(
    store: Store, table: str, outcome: str, factors: list[str], references, where
) -> tuple[dict, dict]:
    """The regression on 20 filled tables. Rows without the outcome are left out: they say nothing about the factors."""
    import statsmodels.api as sm

    df, n, checks, scope = stats._rows(store, table, [outcome], where, carry=factors, factors=factors)
    if unknown := [f for f in factors if f not in df.schema]:
        raise PipelineError(f"No column named {', '.join(unknown)}.", "column_missing")
    schema, texts = df.schema, [f for f in factors if df.schema[f] == pl.String]
    known_rows = (
        stats.filtered(store, table, where)[0]
        .drop_nulls([outcome])
        .with_columns(pl.col(texts).cast(pl.String))
    )
    rare = pl.lit(False)
    for f, few in counted.rare(
        store, table, known_rows, factors
    ).items():  # labels of a few people, for an assistant
        df = df.filter(pl.col(f).is_null() | ~pl.col(f).is_in(few.implode()))
        n |= {"supplied": df.height + n["excluded"], "used": df.height}
        rare = rare | pl.col(f).is_in(few.implode()).fill_null(False)
    if counted.least(store) is not None:
        whole = stats.filtered(store, table, where)[0].with_row_index(stats._PLACE)
        whole = whole.with_columns(pl.col(texts).cast(pl.String))
        places = whole.select(stats._PLACE, rare=rare, known=pl.col(outcome).is_not_null()).collect()
        kept = places.filter(~pl.col("rare") & pl.col("known"))[stats._PLACE]
        lost = places.filter("rare", "known")[stats._PLACE]
        n["__few"] = stats.few_gone(store, table, whole, kept, [outcome], [lost])
    if df.height > MOST_ROWS:
        raise PipelineError(
            f"Filling the blanks 20 times is for up to {MOST_ROWS:,} rows, and these are {df.height:,}. Choose some rows, or leave "
            "out those with blanks.",
            "too_many",
        )
    blanks = [(f, int(df[f].null_count())) for f in factors]
    if not any(k for _, k in blanks):
        raise PipelineError(
            "No factor has a blank in these rows, so there is nothing to fill. Leave this choice out."
        )
    for f, k in blanks:
        if k > MOST_BLANK * df.height:
            raise PipelineError(
                f"More than half of {f} is blank. Fills would then say more than the values do. Leave {f} out.",
                "too_blank",
            )
    known = codes.codes_of(store, table)
    checks += stats._code_checks(df, factors) + stats._repeated_check(
        store, table, [outcome, *factors], where
    )
    if df[outcome].dtype == pl.Boolean:
        df = df.with_columns(stats.words(df[outcome]))
    df = df.with_columns(stats.words(df[f]) for f in factors if df[f].dtype == pl.Boolean)
    apart = standalone.without_single_labels(store, df, factors, known)
    df, checks = apart.df, checks + apart.checks
    n |= {"used": df.height, "excluded": n["excluded"] + apart.rows}
    if apart.rows and counted.least(store) is not None:
        n["__few"] = {"totals": [n["supplied"]], "rows": n["excluded"]}
    blanks = [(f, int(df[f].null_count())) for f in factors]
    values = stats.one_or_more(df, outcome)
    yes_no = len(values) == 2
    if yes_no and values[0] == stats._said_yes(store, table, outcome):
        values.reverse()
    y = (
        (df[outcome].cast(pl.String) == values[1]).cast(pl.Float64).to_numpy()
        if yes_no
        else stats._numeric(df, outcome)
    )
    if yes_no:
        kinds.enough_of_each(
            store,
            table,
            [outcome],
            where,
            outcome,
            values[1],
            [f for f in factors if not core._is_numeric(schema[f])],
        )
    complete = df.drop_nulls(factors)
    found, errors, terms, compared = [], [], None, None
    # The label that the others are compared with is the same in every filled table.
    base = dict(codes.ask_labels(known, references) or {})
    for f in factors:
        if not core._is_numeric(df[f].dtype) and f not in base:
            levels = stats._levels(df[f].drop_nulls())
            if len(levels) > 1:
                base[f] = stats.usual_reference(levels)
    for one in filled(df, factors, y):
        terms, x, compared = stats.factor_matrix(one, factors, codes.say_labels(known, base), known)
        x = np.column_stack([np.ones(len(y)), x])
        if np.linalg.matrix_rank(x) < x.shape[1]:
            raise PipelineError(
                "Some factors repeat each other exactly, so their effects cannot be separated. Remove one.",
                "collinear",
            )
        if len(y) <= x.shape[1] + 1:
            raise PipelineError(f"{len(y)} rows are too few for {x.shape[1]} terms.")
        standalone.refuse(store, one, x, None, factors, known, None)
        if yes_no:
            notes: list[dict] = []
            fit, _ = stats._logistic(sm, y, x, ["(intercept)", *terms], {}, values, notes)
        else:
            notes = []
            fit = sm.OLS(y, x).fit(cov_type="HC3", use_t=True)
        found.append(np.asarray(fit.params))
        errors.append(np.asarray(fit.bse))
    checks += notes
    terms = ["(intercept)", *terms]
    rows = [
        {"term": t, **one}
        for t, one in zip(
            terms,
            joined(np.array(found), np.array(errors), len(y) - len(terms), 1 - stats.LEVEL),
            strict=True,
        )
    ]
    if yes_no:
        for row in rows:
            with np.errstate(over="ignore"):
                row |= {
                    "odds_ratio": float(np.exp(row["estimate"])),
                    "odds_interval": np.exp(row["interval"]).tolist(),
                }
    some = df.height - complete.height
    # An assistant is not told how many rows of a few people have a blank.
    hidden = {
        f
        for f, k in blanks
        if k and not counted.is_enough(store, table, known_rows.filter(pl.col(f).is_null()))
    }
    few = bool(hidden or n.get("__few")) or stats.few_left_out(store, some)
    told = [f"{f} {k / df.height:.1%}" for f, k in blanks if k]
    text = (
        "A few values were blank and were filled."
        if few
        else f"Blank and filled: {', '.join(told)}. {some:,} of {df.height:,} rows had at least one blank."
    )
    checks.append(stats._check("blanks", True, text))
    most = max(rows[1:], key=lambda r: r["wider"])
    checks.append(
        stats._check(
            "what the blanks cost",
            most["wider"] < 0.5,
            f"Because of the blanks the range of {most['term']} is {most['wider']:.0%} wider than with every value known"
            + (", the most of all factors." if len(rows) > 2 else "."),
        )
    )
    text = (
        "This is fair if the other columns here can explain which values are blank. If a value is blank because of what it "
        "would have been, such as a high income, no fill repairs that."
    )
    checks.append(stats._check("why values are blank", True, text))
    n = {
        **n,
        "missing_by_column": {**n["missing_by_column"], **{f: k for f, k in blanks if k and f not in hidden}},
    }
    said = codes.say_labels(known, compared)
    result = {
        "question": f"How does each factor go with {outcome}, holding the others equal?",
        "method": f"{'Logistic' if yes_no else 'Linear'} regression, "
        f"{'maximum likelihood' if yes_no else 'robust (HC3)'} standard errors, blanks filled {SETS} times (chained equations, "
        "joined by Rubin's rules)",
        "estimand": f"Change in the log-odds of '{codes.say(known, outcome, values)[1]}'"
        if yes_no
        else f"Change in the mean of {outcome} per unit of each factor",
        "estimate": None,
        "interval": None,
        "p": None,
        "terms": rows,
        "references": said,
        "n": n,
        "scope": scope,
        "checks": checks,
        "blanks": [
            {"column": f, "count": k, "share": k / df.height}
            for f, k in blanks
            if f not in hidden and not n.get("__few")
        ],
        "sets": SETS,
        "sentence": f"Blanks were filled {SETS} times from what the other columns say, and the ranges allow for how much the fills "
        "differ. Each row shows one factor with the others held equal."
        + (f" Compared with: {', '.join(f'{f} = {v}' for f, v in said.items())}." if said else "")
        + " These are associations, not proof of cause.",
        "code": _code(store, table, outcome, factors, base, where),
        **({"positive": values[1]} if yes_no else {}),
    }
    return result, base


def _code(store: Store, table: str, outcome: str, factors: list[str], base: dict, where) -> str:
    asked = f", references={base!r}" if base else ""
    asked += f", where={where!r}" if where else ""
    return (
        "import lowcodeml\n\n# Run this in the folder that holds the project. The same idea in R: the package mice, with\n"
        f"# pool(with(mice(rows, m = {SETS}), lm(...))). Its fills are drawn differently, so the last digits differ.\n"
        f"project = lowcodeml.open({store.path.name!r})\n"
        f"answer = project.regression({table!r}, {outcome!r}, {factors!r}, fill_blanks=True{asked})\n"
        "print(answer['terms'])\n"
    )


__all__ = ["filled", "joined", "regression"]
