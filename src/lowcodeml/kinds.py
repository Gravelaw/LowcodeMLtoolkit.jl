"""What a regression says when somebody asked for another kind than the usual one: counts, ordered steps, one in which
rows far from the line count less, or groups whose rows resemble each other. The numbers come from `families.py`, and
`stats.regression` puts the answer together."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

import numpy as np
import polars as pl

from . import codes, counted, families, stats
from .portable import PipelineError
from .project import Store

MODELS = ("poisson", "negative_binomial", "ordered", "huber")
COUNTS = MODELS[:2]
WIDE = 1.5  # spread beside the average from which a negative binomial is proposed
FEWEST_STEPS, MOST_STEPS = 3, families.MOST_STEPS
LEAST = 10  # rows that are listed because they count least


@dataclass
class Other:
    """What `stats.regression` needs to know of another kind."""

    fit: families.Fit
    terms: list[str]
    method: str
    estimand: str
    ratio: str | None = None  # odds or rate, where the numbers are read as one
    extra: dict = field(default_factory=dict)
    checks: list[dict] = field(default_factory=list)
    beside: list[dict] | None = None  # the usual regression, a line for each term
    steps: list[str] | None = None
    sentence: str = ""


def allowed(model, exposure, order, alike: bool, cluster: list[str], averages, used: list[str]) -> None:
    """Refuses what does not go together, with what to do instead."""
    if model is not None and model not in MODELS:
        raise PipelineError(f"model must be one of {', '.join(MODELS)}, or left out.")
    if exposure and model not in COUNTS:
        raise PipelineError(
            "What a count is out of, such as days or people, belongs to a regression for counts."
        )
    if exposure and exposure in used:
        raise PipelineError(
            f"{exposure} is an outcome or a factor already, so it cannot also be what is counted out of."
        )
    if order and model != "ordered":
        raise PipelineError("An order of steps belongs to the regression for ordered steps.")
    if alike and not cluster:
        raise PipelineError("Say which rows are alike: choose the column that they share.")
    if alike and model not in (None, "poisson"):
        raise PipelineError(
            "Rows that resemble each other can be part of the calculation for amounts, for yes or no and for counts "
            "without a wider spread."
        )
    if cluster and model in ("negative_binomial", "huber"):
        raise PipelineError(
            "With rows that are alike, use "
            + (
                "the plain regression for counts: its ranges allow for a wide spread, too."
                if model != "huber"
                else "the usual regression."
            )
        )
    if averages and model == "ordered":
        raise PipelineError(
            "Steps have no average. Leave the averages out, or use the usual regression on a score."
        )


def id_column(store: Store, table: str) -> str | None:
    return next((c for c, role in store.table_entry(table)["roles"].items() if role == "id"), None)


# ---- the outcome


def outcome_of(
    store: Store, table: str, df: pl.DataFrame, outcome: str, model, order, known, where
) -> np.ndarray:
    """The outcome as numbers, for the model that was asked for."""
    if model == "ordered":
        names = steps_of(store, table, outcome, df[outcome], order)
        if not FEWEST_STEPS <= len(names) <= MOST_STEPS:
            raise PipelineError(
                f"This is for {FEWEST_STEPS} to {MOST_STEPS} steps, and {outcome} has {len(names)}. "
                + (
                    "With two answers, use the usual regression."
                    if len(names) < FEWEST_STEPS
                    else "Use the usual regression, or join steps."
                )
            )
        few_at_a_step(store, table, outcome, where)
        places = {name: i for i, name in enumerate(names)}
        return df[outcome].cast(pl.String).replace_strict(places, return_dtype=pl.Int64).to_numpy()
    y = stats._numeric(df, outcome)
    if model in COUNTS:
        if (y < 0).any() or (y != np.round(y)).any():
            raise PipelineError(f"{outcome} is not a count: a count is a whole number from 0 on.")
        if not y.any():
            raise PipelineError(f"Every {outcome} is 0, so there is nothing to explain.")
    return y


def steps_of(
    store: Store, table: str, column: str, values: pl.Series, order: Sequence[str] | None = None
) -> list[str]:
    """The values of a column as steps, the lowest first. Numbers have their own order. Words need one that somebody
    gave, here or on the Data page: from A to Z is no order of mild, moderate and severe."""
    entry = codes.codes_of(store, table).get(column)
    there = {str(v) for v in values.cast(pl.String).unique()}
    if order:
        given = [str(v) for v in codes.codes_for(entry, [str(o) for o in order])]
        if len(set(given)) < len(given):
            raise PipelineError("Name each step once.")
        if there - set(given):
            raise PipelineError(
                f"{len(there - set(given))} value(s) of {column} are not in the order that you gave. Name every step, the lowest first."
            )
        return [v for v in given if v in there]
    if values.dtype.is_numeric() and (entry or {}).get("kind") != "labels":
        return values.unique().sort().cast(pl.String).to_list()
    if values.dtype.is_temporal():
        return values.unique().sort().cast(pl.String).to_list()
    if isinstance(values.dtype, pl.Enum):
        return [v for v in values.dtype.categories.to_list() if v in there]
    chosen = (entry or {}).get("order") if (entry or {}).get("kind") == "steps" else None
    if chosen and there <= {str(v) for v in chosen}:
        return [str(v) for v in chosen if str(v) in there]
    raise PipelineError(
        f"Nobody said in which order the steps of {column} come. Name them, the lowest first, such as mild, moderate, "
        "severe.",
        "no_order",
    )


def few_at_a_step(store: Store, table: str, column: str, where: str | None) -> None:
    """An assistant gets no answer that tells of a step with a few people."""
    if not stats._enough_together(store, table, [column], where):
        raise PipelineError(
            f"A step of {column} holds fewer than {counted.least(store)} people, so the answer is not sent. A person can "
            "see it on Explore.",
            "not_sent",
        )


def enough_of_each(
    store: Store, table: str, columns: list[str], where, outcome: str, yes: str | None, factors, products=()
) -> None:
    """An assistant gets no ratio, average or chance that a few people make up: in each label, and in each combination
    of a product, enough people must have the outcome, and enough must not have it. `yes` is the answer that is meant, or
    None for a count of several values: then enough people must have anything but 0, and few zeros tell nothing."""
    fewest = counted.least(store)
    if fewest is None:
        return
    lf = stats.filtered(store, table, where)[0].drop_nulls(columns)
    coded = codes.as_labels(lf, codes.codes_of(store, table), factors)
    lf = lf.with_columns(pl.col(coded).cast(pl.String))
    schema = lf.collect_schema()
    both = stats.two_valued(lf, factors)  # 0 and 1 are labels here, too
    for c in factors:
        if not schema[c].is_numeric() or schema[c] == pl.Boolean:
            lf = counted.enough(store, table, lf, [c])
    who = [c for c in counted.people(store, table) if c in schema]
    said = pl.lit(True) if yes is None else stats._label(outcome, schema[outcome]) == yes
    labels = [f for f in factors if not schema[f].is_numeric() or f in both]
    if yes is None:
        lf = lf.filter(pl.col(outcome) != 0)
    for keys in [[], *([f] for f in labels), *(p for p in products or () if set(p) <= set(labels))]:
        found = lf.group_by(said.alias("__yes"), *keys).agg(n=counted.size(who)).collect()
        if found["n"].min() < fewest:
            raise stats.not_sent(fewest)


def looks_like_counts(y: np.ndarray, fitted: np.ndarray, outcome: str) -> list[dict]:
    """Whether a straight line gives less than nothing for something that is counted."""
    if y.min() < 0 or (y != np.round(y)).any() or len(np.unique(y)) < 3 or fitted.min() >= 0:
        return []
    text = (
        f"{outcome} looks like a count, and the line falls below 0 for some rows, which no count can. The model for "
        "counts, under Options, fits better."
    )
    return [stats._check("a count", False, text)]


# ---- the fit


def fitted(
    store, table, df, y, x, terms, sides, outcome, factors, model, exposure, alike, yes_no, products, known
) -> Other:
    if model == "ordered":
        return _steps(store, table, df, y, x, terms, sides, outcome, known)
    if model == "huber":
        return _outliers(store, table, df, y, x, terms, outcome)
    out_of = None
    if model in COUNTS:
        _every_group_counts(store, df, factors, y, outcome, products, known)
        if exposure:
            out_of = stats._numeric(df, exposure)
            if (out_of <= 0).any():
                raise PipelineError(
                    f"{exposure} is 0 or less in some rows. What a count is out of must be above 0. Leave these rows out "
                    "with a filter."
                )
    what = f"Change in the log of the average {outcome}" + (f" per {exposure}" if exposure else "")
    if alike:
        kind = "yes" if yes_no else "count" if model else "number"
        fit = families.together(y, x, sides, kind, out_of)
        more = fit.more
        said = (
            "Groups below 50, so the errors are corrected for few groups (Mancl and DeRouen)."
            if more["repaired"]
            else "The more alike the rows of a group are, the less each of them counts."
        )
        checks = [
            stats._check("groups", True, f"{more['groups']:,} groups of rows. {said}"),
            stats._check(
                "how alike",
                True,
                f"Two rows of the same group are alike by {more['alike']:.2f}, where 0 is not at all and 1 is the same.",
            ),
        ]
        name = {"yes": "Logistic regression", "count": "Poisson regression", "number": "Linear regression"}[
            kind
        ]
        words = {
            "yes": None,
            "count": what,
            "number": f"Change in the mean of {outcome} per unit of each factor",
        }[kind]
        if kind == "yes":
            answer = sorted(df[outcome].cast(pl.String).unique().to_list())
            answer = next(v for v in answer if (df[outcome].cast(pl.String) == v).to_numpy()[np.argmax(y)])
            words = f"Change in the log-odds of '{codes.say(known, outcome, [answer])[0]}'"
        extra = {"alike": more["alike"], "clusters": more["groups"], "df": float(fit.df_resid)}
        if kind == "yes":
            extra["positive"] = answer
        errors = "corrected for few groups" if more["repaired"] else "robust"
        return Other(
            fit, terms, f"{name} for groups of alike rows (GEE, exchangeable), {errors} standard errors", words,
            {"yes": "odds", "count": "rate", "number": None}[kind], extra, checks,
        )  # fmt: skip
    if model == "negative_binomial":
        fit = families.negative_binomial(y, x, out_of)
        spread, method = (
            fit.more["spread"],
            "Negative binomial regression, maximum likelihood standard errors",
        )
        text = f"After the fit the spread is {spread:.1f} times what the model expects; near 1 is right."
        checks = [stats._check("spread", spread <= WIDE, text)]
        extra = {"extra_spread": fit.more["extra"]}
    else:
        fit = families.poisson(y, x, out_of, sides)
        spread = fit.more["spread"]
        errors = "clustered" if sides is not None else "robust (HC3)"
        method, extra = f"Poisson regression, {errors} standard errors", {}
        text = f"After the fit the spread is {spread:.1f} times the average."
        if spread > WIDE:
            text += (
                " The ranges here allow for that. The negative binomial model, for counts with a wide spread, often gives "
                "narrower ones: choose it to compare."
                if sides is None
                else " The ranges here allow for that."
            )
        checks = [stats._check("spread", spread <= WIDE or sides is not None, text)]
    extra |= {"spread": spread, "df": float(fit.df_resid)}
    return Other(fit, terms, method, what, "rate", extra, checks)


def _every_group_counts(store, df: pl.DataFrame, factors, y, outcome: str, products, known) -> None:
    """A group in which nothing ever happened has a rate of 0, and the ratio to it is endless."""
    for f, labels, say in stats.labels_and_pairs(df, factors, products, known):
        sums = pl.DataFrame({"label": labels, "y": y}).group_by("label").agg(pl.col("y").sum(), n=pl.len())
        empty = sums.filter(pl.col("y") == 0).sort("n", "label", descending=[True, False])
        if empty.is_empty():
            continue
        if counted.least(store) is not None:
            raise PipelineError(
                f"In a group of {f} every {outcome} is 0, so there is no ratio for it. A person can see on Explore which one "
                "it is. Join it with another label, or leave its rows out.",
                "separation",
            )
        raise PipelineError(
            f"In the {empty['n'][0]:,} row(s) with {say(empty['label'][0])} every {outcome} is 0, so there is no ratio for this group. "
            "Join it with another label, or leave its rows out.",
            "separation",
        )


def _steps(store, table, df, y, x, terms, sides, outcome: str, known) -> Other:
    names = _names_by_place(df[outcome].cast(pl.String), y)
    said = codes.say(known, outcome, names)
    x, terms = x[:, 1:], terms[1:]
    fit = families.ordered(y, x, sides)
    checks = [stats._check("order of the steps", True, f"From the lowest to the highest: {', '.join(said)}.")]
    same = families.one_slope(y, x)
    extra = {"steps": said, "df": None if np.isinf(fit.df_resid) else float(fit.df_resid)}
    if same is None:
        text = "Some steps hold too few rows, or too few different factors, to see whether one effect fits all steps."
        checks.append(stats._check("one effect for all steps", False, text))
    elif same["p"] < 1 - stats.LEVEL:
        worst = terms[int(np.argmin(same["each"]))]
        text = (
            f"One effect does not fit all steps ({stats._p_text(same['p'])}), most of all for {worst}. The table below the "
            "answer shows the effect at each step."
        )
        checks.append(stats._check("one effect for all steps", False, text))
    else:
        text = f"One effect for all steps fits these rows ({stats._p_text(same['p'])})."
        checks.append(stats._check("one effect for all steps", True, text))
    if same is not None:
        extra["one_effect_p"] = same["p"]
        extra["by_step"] = [
            {"step": f"{said[i + 1]} or higher", "odds_ratios": [float(np.exp(v)) for v in row]}
            for i, row in enumerate(same["slopes"])
        ]
        extra["by_step_terms"] = terms
    errors = "clustered" if sides is not None else "maximum likelihood"
    return Other(
        fit, terms, f"Ordered logistic regression (proportional odds), {errors} standard errors",
        f"Change in the log-odds of a higher step of {outcome}", "odds", extra, checks, steps=names,
        sentence=f"An odds ratio above 1 goes with a higher step of {outcome}. ",
    )  # fmt: skip


def _names_by_place(values: pl.Series, y: np.ndarray) -> list[str]:
    pairs = pl.DataFrame({"name": values, "at": y}).unique().sort("at")
    return pairs["name"].to_list()


def _outliers(store, table, df, y, x, terms, outcome: str) -> Other:
    import statsmodels.api as sm

    fit = families.resistant(y, x)
    usual = sm.OLS(y, x).fit(cov_type="HC3", use_t=True)
    spans, errors = usual.conf_int(), fit.bse
    beside = [
        {
            "estimate": float(usual.params[i]),
            "interval": [float(v) for v in spans[i]],
            "p": stats._finite(usual.pvalues[i]),
        }
        for i in range(len(terms))
    ]
    apart = [t for i, t in enumerate(terms) if i and abs(usual.params[i] - fit.params[i]) > 2 * errors[i]]
    text = (
        f"Without the pull of far rows the effect of {', '.join(apart)} is clearly another. Look at the rows that count least."
        if apart
        else "Rows far from the line hardly change the effects: both ways agree."
    )
    checks = [stats._check("far rows", not apart, text)]
    # Its errors take one spread for all rows, as in R. Does the size of what is left go with the factors?
    left = np.abs(y - fit.more["fitted"])
    left = np.minimum(left, 3 * np.median(left)) if np.median(left) > 0 else left
    if np.ptp(left) > 0 and x.shape[1] > 1:
        p = float(sm.OLS(left, x).fit().f_pvalue)
        if p < 1 - stats.LEVEL:
            text = (
                f"The rows spread more for some values of the factors than for others ({stats._p_text(p)}). The ranges here take one "
                "spread for all, so a small p-value can be chance. The usual regression allows for that."
            )
            checks.append(stats._check("same spread", False, text))
    weights, extra = fit.more["weights"], {"df": float(fit.df_resid)}
    keep = np.unique(np.linspace(0, len(y) - 1, min(1000, len(y))).astype(int))
    extra["residuals"] = {
        "predicted": fit.more["fitted"][keep].tolist(),
        "residual": (y - fit.more["fitted"])[keep].tolist(),
    }
    if counted.least(store) is None:  # for a person on the page only: these are single rows
        name = id_column(store, table)
        at = [int(i) for i in np.argsort(weights, kind="stable")[:LEAST] if weights[i] < 0.999]
        extra["least_rows"] = [
            {
                "id": str(df[name][i]) if name and name in df.columns else None,
                "value": float(y[i]),
                "expected": float(fit.more["fitted"][i]),
                "weight": float(weights[i]),
            }
            for i in at
        ]
        extra["least_of"] = int((weights < 0.999).sum())
    return Other(
        fit, terms, "Linear regression that resists outliers (Huber)", f"Change in the usual {outcome} per unit of each factor",
        None, extra, checks, beside=beside,
    )  # fmt: skip


# ---- the same in Python


def code(
    formula: str, model: str | None, exposure: str | None, cluster: bool, alike: bool, yes_no: bool
) -> str:
    """The lines that fit it again, after `data` and, with a cluster, `clusters`."""
    out = f"y, x = patsy.dmatrices({formula!r}, data, return_type='dataframe')\ny, terms = y.to_numpy()[:, 0], list(x.columns)\n"
    given = [f"data[{exposure!r}].to_numpy(float)"] if exposure else []
    if alike:
        kind = "yes" if yes_no else "count" if model else "number"
        call = f"together({', '.join(['y', 'x.to_numpy()', 'clusters - 1', repr(kind), *given])})"
    elif model == "ordered":
        call = f"ordered(y.astype(int), x.to_numpy()[:, 1:]{', clusters - 1' if cluster else ''})"
        out += "terms = terms[1:]  # each step has a threshold of its own in place of the intercept\n"
    elif model == "huber":
        call = "resistant(y, x.to_numpy())"
    else:
        if cluster:
            given.append("groups=clusters - 1")
        call = f"{model}({', '.join(['y', 'x.to_numpy()', *given])})"
    return (
        out
        + f"fit = families.{call}\n"
        + "print(pd.DataFrame({'estimate': fit.params, 'se': fit.bse, 'p': fit.pvalues}, index=terms))\nprint(fit.conf_int())\n"
    )


__all__ = ["MODELS", "allowed", "fitted", "outcome_of", "steps_of"]
