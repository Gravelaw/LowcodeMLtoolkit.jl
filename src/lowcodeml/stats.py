"""Statistical tests that lead with the size of an effect, and never switch method behind your back.

Every result has: the question, the method, what is estimated, how many rows were used and why others were
not, the estimate with a 95% interval, an effect size, the exact p-value, checks, and code to repeat it.
Calculations come from SciPy and statsmodels. Every test run in a project is written to tests.jsonl.
"""

from __future__ import annotations

import json
import math

import numpy as np
import polars as pl
import scipy  # its parts load when they are first used

from . import data as tables
from . import portable as core
from .explore import filtered
from .portable import PipelineError
from .project import Store, file_lock, now

LEVEL = 0.95


# ---- shared helpers


def _rows(
    store: Store,
    table: str,
    columns: list[str],
    where: str | None,
    *,
    independent: bool = True,
    only: tuple[str, list[str]] | None = None,
):
    """The complete rows to test, how many were left out and why. `only` keeps some labels of one column."""
    lf, scope = filtered(store, table, where)
    schema = lf.collect_schema()
    unknown = [c for c in columns if c not in schema]
    if unknown:
        raise PipelineError(f"No column named {', '.join(unknown)}.", "column_missing")
    if only:
        column, labels = only
        lf = lf.filter(_label(column, schema[column]).is_in(labels))
        scope["groups"] = f"{column}: {', '.join(labels)}"
    roles = store.table_entry(table)["roles"]
    id_column = next((c for c, r in roles.items() if r == "id" and c in schema), None)
    checks = []
    for found, used_for in tables.found_columns(tables.table_meta(store, table)).items():
        if found in columns and (again := [c for c in columns if c in used_for]):
            text = (
                f"'{found}' was worked out from {', '.join(again)}, so they go together by construction. The "
                "p-value says nothing here."
            )
            checks.append(_check("made from the same values", False, text))
    if independent:
        if id_column:
            repeats = (
                lf.select(pl.col(id_column).count() - pl.col(id_column).drop_nulls().n_unique())
                .collect()
                .item()
            )
            if repeats:
                raise PipelineError(
                    f"{repeats:,} rows repeat a value of '{id_column}', so rows are not independent. "
                    "Use a paired test, or a linear model with clusters.",
                    "dependent_rows",
                )
        for column in [c for c, r in roles.items() if r == "group" and c in schema]:
            checks.append(
                _check("independence", False, f"Rows sharing a '{column}' may be alike. Consider clusters.")
            )
    df = lf.select(list(dict.fromkeys(columns))).collect()
    used = df.drop_nulls()
    missing = {c: int(df[c].null_count()) for c in df.columns if df[c].null_count()}
    n = {
        "not_chosen": scope["total"] - df.height,  # rows of groups the user did not ask for
        "supplied": df.height,
        "used": used.height,
        "excluded": df.height - used.height,
        "missing_by_column": missing,
    }
    if n["excluded"] > 0.05 * max(df.height, 1):
        text = f"{n['excluded']:,} of {df.height:,} rows have missing values and are left out. That is fair only if they are missing at random."
        checks.append(_check("missing data", False, text))
    if used.height < 3:
        raise PipelineError(f"Only {used.height} complete rows are left, too few to test.", "empty")
    return used, n, checks, scope


def _numeric(df: pl.DataFrame, column: str) -> np.ndarray:
    if not (df[column].dtype.is_numeric() or df[column].dtype == pl.Boolean):
        raise PipelineError(f"'{column}' must be a number.")
    return df[column].cast(pl.Float64).to_numpy()


def _check(name: str, ok: bool, detail: str) -> dict:
    return {"check": name, "ok": bool(ok), "detail": detail}


def _finite(value: float) -> float | None:
    value = float(value)
    return value if math.isfinite(value) else None


def _groups(df: pl.DataFrame, value: str, group: str, only: list[str] | None) -> dict[str, np.ndarray]:
    text, numbers = df[group].cast(pl.String), _numeric(df, value)
    names = [str(g) for g in only] if only else sorted(text.unique().to_list())
    if len(names) > 20:
        raise PipelineError(f"'{group}' has {len(names)} values. Choose at most 20 groups.")
    out = {g: numbers[(text == g).to_numpy()] for g in names}
    small = [g for g, v in out.items() if len(v) < 2]
    if small:
        raise PipelineError(f"Group(s) with fewer than 2 values: {', '.join(small)}.")
    if len(out) < 2:
        raise PipelineError(f"'{group}' has only one value, so there is nothing to compare.")
    return out


def _describe(values: np.ndarray) -> dict:
    return {
        "n": len(values),
        "mean": float(values.mean()),
        "sd": float(values.std(ddof=1)),
        "median": float(np.median(values)),
    }


def _shape_checks(groups: dict[str, np.ndarray], method: str = "mean") -> list[dict]:
    out = []
    small = [f"{g} ({len(v)})" for g, v in groups.items() if len(v) < 15]
    if small:
        out.append(
            _check(
                "group size",
                False,
                f"With few values the p-value and the interval are rough: {', '.join(small)}."
                if method == "rank"
                else f"With few values the method relies on them being roughly normal: {', '.join(small)}.",
            )
        )
    skewed = [
        g for g, v in groups.items() if v.std() > 0 and abs(scipy.stats.skew(v)) > 2 and method != "rank"
    ]
    advice = (
        "The rank test compares ranks instead of averages."
        if len(groups) <= 2
        else "A few large values can decide the averages. Compare two groups at a time with the rank test, or "
        "make a column with the logarithm."
    )
    if skewed:
        out.append(
            _check(
                "skew",
                False,
                f"The values are strongly skewed in {' and '.join(skewed)}. {advice}",
            )
        )
    flat = [g for g, v in groups.items() if v.std() == 0]
    if flat:
        out.append(_check("no variation", False, f"All values are identical in: {', '.join(flat)}."))
    return out or [_check("shape", True, "No small or strongly skewed groups.")]


def _quantile_plot(values: np.ndarray, points: int = 200) -> dict:
    (theory, actual), _ = scipy.stats.probplot((values - values.mean()) / (values.std() or 1.0))
    keep = np.unique(np.linspace(0, len(theory) - 1, min(points, len(theory))).astype(int))
    return {"expected": theory[keep].tolist(), "observed": actual[keep].tolist()}


def mean_difference(a: np.ndarray, b: np.ndarray) -> dict:
    """Welch's comparison of two means: a minus b."""
    difference = float(a.mean() - b.mean())
    if a.std() == 0 and b.std() == 0:
        return {
            "estimate": difference,
            "interval": [difference, difference],
            "statistic": None,
            "df": None,
            "p": None,
        }
    result = scipy.stats.ttest_ind(a, b, equal_var=False)
    interval = result.confidence_interval(LEVEL)
    return {
        "estimate": difference,
        "interval": [float(interval.low), float(interval.high)],
        "statistic": float(result.statistic),
        "df": float(result.df),
        "p": float(result.pvalue),
    }


def _hedges(a: np.ndarray, b: np.ndarray) -> dict:
    n1, n2 = len(a), len(b)
    pooled = math.sqrt(((n1 - 1) * a.var(ddof=1) + (n2 - 1) * b.var(ddof=1)) / (n1 + n2 - 2))
    if pooled == 0:
        return {"name": "Hedges' g", "value": None, "interval": None}
    g = (1 - 3 / (4 * (n1 + n2) - 9)) * (a.mean() - b.mean()) / pooled
    error = math.sqrt((n1 + n2) / (n1 * n2) + g * g / (2 * (n1 + n2)))
    return {
        "name": "Hedges' g",
        "value": float(g),
        "interval": [g - 1.96 * error, g + 1.96 * error],
        "approximate": True,
    }


def show(value: float) -> str:
    """A number for a sentence: four digits, but never 1.2e+04."""
    return f"{value:,.0f}" if abs(value) >= 1000 else f"{value:,.4g}"


def _same_sign(low: float, high: float, estimate: float) -> tuple[float, float]:
    """The range of 'how much less' when the sentence says less."""
    return (-high, -low) if estimate < 0 else (low, high)


def _label(name: str, dtype: pl.DataType) -> pl.Expr:
    column = pl.col(name)
    if dtype == pl.Boolean:
        return pl.when(column).then(pl.lit("yes")).when(~column).then(pl.lit("no")).alias(name)
    return column.cast(pl.String)


def words(column: pl.Series) -> pl.Series:
    """Labels as people read them: yes and no instead of true and false."""
    return column.to_frame().select(_label(column.name, column.dtype)).to_series()


def _verdict(interval: list[float] | None, smallest: float | None) -> str | None:
    """Compare the interval with the smallest effect that matters, chosen by the user beforehand."""
    if smallest is None or interval is None:
        return None
    low, high = interval
    if -smallest < low and high < smallest:
        return f"Any difference is smaller than {smallest:g}, the smallest one you said matters."
    if low >= smallest or high <= -smallest:
        return f"The difference is at least {smallest:g}, so it is large enough to matter to you."
    return f"Inconclusive: the range includes differences both smaller and larger than {smallest:g}."


def _pair_verdicts(pairs: list[dict], smallest: float | None) -> str | None:
    """The same comparison for every pair of three or more groups."""
    if smallest is None:
        return None
    for pair in pairs:
        pair["verdict"] = _verdict(pair["interval"], smallest)
    large = sum(pair["verdict"].startswith("The difference is at least") for pair in pairs)
    small = sum(pair["verdict"].startswith("Any difference is smaller") for pair in pairs)
    return (
        f"Of {len(pairs)} pairs of groups, {large} differ by at least {smallest:g}, {small} differ by less, "
        f"and {len(pairs) - large - small} are inconclusive."
    )


def _doubt(interval: list[float] | None, p: float | None, null: float = 0.0) -> str:
    """The closing sentence of a result that chance could explain."""
    if interval is not None and interval[0] <= null <= interval[1]:
        return " The range includes no difference, so this could be chance."
    return " The test does not rule out chance." if p is not None and p >= 1 - LEVEL else ""


def _p_text(p: float | None) -> str:
    return "p not defined" if p is None else "p < 0.0001" if p < 0.0001 else f"p = {p:.4f}"


_LOAD = "import polars as pl\nfrom scipy import stats\n\ndf = pl.read_csv('data.csv')  # export the table to this file first\n"


# ---- tests


def compare_groups(
    store: Store,
    table: str,
    value: str,
    group: str,
    *,
    groups: list[str] | None = None,
    pair: str | None = None,
    method: str = "mean",
    smallest_effect: float | None = None,
    where: str | None = None,
    family: str = "",
) -> dict:
    """Is a number different between groups? `method="rank"` compares ranks instead of means."""
    if method not in ("mean", "rank"):
        raise PipelineError("method must be mean or rank.")
    columns = [value, group, *([pair] if pair else [])]
    chosen = [str(g) for g in groups] if groups else None
    only = (group, chosen) if chosen else None
    df, n, checks, scope = _rows(store, table, columns, where, independent=pair is None, only=only)
    df = df.with_columns(words(df[group]))
    data = _groups(df, value, group, chosen)
    names = list(data)
    if pair:
        if len(names) != 2:
            raise PipelineError("A paired test compares exactly two groups.")
        a, b, lost = _matched(df, value, group, pair, names)
        data = dict(zip(names, (a, b), strict=True))
        n |= {"pairs": len(a), "used": 2 * len(a), "without_partner": n["used"] - 2 * len(a)}
        detail = f"{len(a):,} complete pairs; {lost:,} without a partner are left out."
        checks.append(_check("pairs", lost == 0, detail))
        result = _paired(a, b, names, method)
        # The method works on the differences, so their shape is what matters.
        shape = _shape_checks({"differences within pairs": a - b})
    else:
        shape = _shape_checks(data, method)
        if len(names) == 2:
            result = _two_groups(data, method)
            if method == "rank" and result["p"] is None:
                shape.append(
                    _check(
                        "separation",
                        False,
                        "The groups do not overlap, so this test cannot give a p-value or an interval. Ranks "
                        "cannot differ more clearly than this.",
                    )
                )
        elif method == "rank":
            raise PipelineError("The rank method compares two groups. Choose two with `groups`.")
        else:
            result = _many_groups(data)
    if smallest_effect is not None and method == "rank":
        verdict = "The smallest difference that matters is about averages, so it does not apply to ranks."
    elif "pairs" in result:
        verdict = _pair_verdicts(result["pairs"], smallest_effect)
    else:
        verdict = _verdict(result["interval"], smallest_effect)
    result |= {
        "question": f"Is {value} different between values of {group}?",
        "n": n,
        "groups": [{"group": g, **_describe(v)} for g, v in data.items()],
        "checks": checks + shape,
        "verdict": verdict,
        "scope": scope,
    }
    if all(name in ("yes", "no") or not any(c.isalpha() for c in name) for name in names):
        # 'yes' or '1' says nothing on its own: "Survived = 1" does.
        for name in names:
            result["sentence"] = result["sentence"].replace(f"'{name}'", f"{group} = {name}")
    variables = {"value": value, "group": group, "groups": chosen, "pair": pair, "where": where}
    return _record(store, table, result, variables, family)


def _two_groups(data: dict[str, np.ndarray], method: str) -> dict:
    (first, a), (second, b) = data.items()
    values = np.concatenate([a - a.mean(), b - b.mean()])
    if method == "rank":
        result = scipy.stats.brunnermunzel(b, a)
        chance = float((scipy.stats.mannwhitneyu(a, b).statistic) / (len(a) * len(b)))
        apart = chance in (0.0, 1.0)  # no spread in the ranks, so no error can be worked out
        rank_a, rank_b = _placements(a, b)
        error = math.sqrt(rank_a.var(ddof=1) / len(a) + rank_b.var(ddof=1) / len(b))
        return {
            "method": "Brunner-Munzel test",
            "estimand": f"Chance that a random value from '{first}' is larger than one from '{second}' (ties count half)",
            "estimate": chance,
            "interval": None if apart else [max(0.0, chance - 1.96 * error), min(1.0, chance + 1.96 * error)],
            "null_value": 0.5,
            "statistic": _finite(result.statistic),
            "df": None,
            "p": None if apart else _finite(result.pvalue),
            "effect": {"name": "Probability of superiority", "value": chance, "interval": None},
            "sentence": f"A value from '{first}' is larger than one from '{second}' {chance:.0%} of the time ({_p_text(_finite(result.pvalue))})."
            + _doubt(None, _finite(result.pvalue)),
            "code": _LOAD
            + f"a, b = ...  # the values of {first!r} and {second!r}\nprint(stats.brunnermunzel(b, a))\n",
        }
    result = mean_difference(a, b)
    low, high = _same_sign(*result["interval"], result["estimate"])
    return {
        "method": "Welch's t-test (does not assume equal spread)",
        "estimand": f"Mean of '{first}' minus mean of '{second}'",
        **result,
        "null_value": 0.0,
        "effect": _hedges(a, b),
        "quantile_plot": _quantile_plot(values),
        "sentence": f"'{first}' averages {show(abs(result['estimate']))} {'more' if result['estimate'] >= 0 else 'less'} than '{second}' (95% range {show(low)} to {show(high)}, {_p_text(result['p'])})."
        + _doubt(result["interval"], result["p"]),
        "code": _LOAD
        + "a, b = ...  # the two groups\nresult = stats.ttest_ind(a, b, equal_var=False)\nprint(result, result.confidence_interval())\n",
    }


def _placements(a: np.ndarray, b: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    ranks = scipy.stats.rankdata(np.concatenate([a, b]))
    inside_a, inside_b = scipy.stats.rankdata(a), scipy.stats.rankdata(b)
    return (ranks[: len(a)] - inside_a) / len(b), (ranks[len(a) :] - inside_b) / len(a)


def _matched(df: pl.DataFrame, value: str, group: str, pair: str, names: list[str]):
    """The two values of every complete pair, and how many pair keys have only one side."""
    wide = df.with_columns(pl.col(group).cast(pl.String)).group_by(pair, maintain_order=True)
    sides = [
        wide.agg(pl.col(value).filter(pl.col(group) == g).cast(pl.Float64).alias(g)).with_columns(
            pl.col(g).list.len().alias(f"n{i}")
        )
        for i, g in enumerate(names)
    ]
    both = sides[0].join(sides[1], on=pair)
    if both.filter((pl.col("n0") > 1) | (pl.col("n1") > 1)).height:
        raise PipelineError(
            f"Some values of '{pair}' appear more than once in a group, so pairs are ambiguous."
        )
    matched = both.filter((pl.col("n0") == 1) & (pl.col("n1") == 1))
    lost = both.height - matched.height
    if matched.height < 3:
        raise PipelineError(f"Only {matched.height} complete pairs were found using '{pair}'.")
    a, b = (matched[g].list.first().to_numpy() for g in names)
    return a, b, lost


def _paired(a: np.ndarray, b: np.ndarray, names: list[str], method: str) -> dict:
    differences = a - b
    base = {
        "effect": {"name": "Cohen's dz", "value": None, "interval": None},
        "null_value": 0.0,
        "differences": _describe(differences),  # draw this against zero, not the two group averages
    }
    if differences.std() > 0:
        base["effect"]["value"] = float(differences.mean() / differences.std(ddof=1))
    if method == "rank":
        result = scipy.stats.wilcoxon(a, b)
        middle, p = float(np.median(differences)), float(result.pvalue)
        return {
            **base,
            "method": "Wilcoxon signed-rank test",
            "estimand": f"Typical '{names[0]}' minus '{names[1]}' within a pair",
            "estimate": middle,
            "interval": None,
            "statistic": float(result.statistic),
            "df": None,
            "p": p,
            "sentence": (
                f"Within pairs, '{names[0]}' is {show(abs(middle))} {'higher' if middle >= 0 else 'lower'} than "
                f"'{names[1]}' for the middle pair ({_p_text(p)})." + _doubt(None, p)
            ),
            "code": _LOAD
            + "a, b = ...  # values of the two groups in the same pair order\nprint(stats.wilcoxon(a, b))\n",
        }
    result = scipy.stats.ttest_rel(a, b)
    interval = result.confidence_interval(LEVEL)
    mean = float(differences.mean())
    low, high = _same_sign(interval.low, interval.high, mean)
    return {
        **base,
        "method": "Paired t-test",
        "estimand": f"Mean of '{names[0]}' minus '{names[1]}' within pairs",
        "estimate": mean,
        "interval": [float(interval.low), float(interval.high)],
        "statistic": _finite(result.statistic),
        "df": float(result.df),
        "p": _finite(result.pvalue),
        "quantile_plot": _quantile_plot(differences),
        "sentence": f"Within pairs, '{names[0]}' is {show(abs(mean))} {'higher' if mean >= 0 else 'lower'} than '{names[1]}' on average (95% range {show(low)} to {show(high)}, {_p_text(_finite(result.pvalue))})."
        + _doubt([float(interval.low), float(interval.high)], _finite(result.pvalue)),
        "code": _LOAD
        + "a, b = ...  # values of the two groups in the same pair order\nprint(stats.ttest_rel(a, b))\n",
    }


def _many_groups(data: dict[str, np.ndarray]) -> dict:
    from statsmodels.stats.oneway import anova_oneway

    values = list(data.values())
    if any(v.std() == 0 for v in values):
        raise PipelineError(
            "A group has identical values only, so Welch's ANOVA is not defined. Leave that group out."
        )
    result = anova_oneway(values, use_var="unequal")
    f, (df1, df2), p = float(result.statistic), result.df, float(result.pvalue)
    total = sum(len(v) for v in values)
    # Welch's F weighs the groups by their spread, so the share of variation needs the plain sums of squares.
    middle = float(np.concatenate(values).mean())
    between = sum(len(v) * (float(v.mean()) - middle) ** 2 for v in values)
    within = sum(float(((v - v.mean()) ** 2).sum()) for v in values)
    noise = within / (total - len(values))
    omega = max(0.0, (between - (len(values) - 1) * noise) / (between + within + noise))
    names, table = list(data), []
    for i, j, difference, reach, p_pair in _games_howell(values):
        table.append(
            {
                "first": names[i],
                "second": names[j],
                "difference": difference,
                "interval": [difference - reach, difference + reach],
                "p": p_pair,
            }
        )
    return {
        "method": "Welch's ANOVA, with Games-Howell comparisons between pairs",
        "estimand": "Whether all group means are equal",
        "estimate": None,
        "interval": None,
        "statistic": f,
        "df": [float(df1), float(df2)],
        "p": p,
        "effect": {
            "name": "Omega squared (share of variation between groups)",
            "value": omega,
            "interval": None,
        },
        "pairs": table,
        "quantile_plot": _quantile_plot(np.concatenate([v - v.mean() for v in values])),
        "sentence": f"The groups explain about {omega:.1%} of the variation ({_p_text(p)}). The pairwise table shows which groups differ; its p-values are already adjusted."
        + _doubt(None, p),
        "code": _LOAD
        + "groups = [...]  # one array per group\nprint(stats.f_oneway(*groups, equal_var=False))\nprint(stats.tukey_hsd(*groups, equal_var=False))\n",
    }


def _games_howell(values: list[np.ndarray]) -> list[tuple[int, int, float, float, float]]:
    """For each pair of groups: their places, the difference, how far its interval reaches, and the p-value.

    The numbers are those of `scipy.stats.tukey_hsd(equal_var=False)`. That works each pair out twice, and each
    group against itself, and one interval takes it a fifth of a second."""
    first, second = np.triu_indices(len(values), 1)
    means = np.array([np.mean(v) for v in values])
    counts = np.array([len(v) for v in values])
    noise = np.array([np.var(v, ddof=1) for v in values]) / counts
    a, b = noise[first], noise[second]
    error = np.sqrt(a + b) / 2**0.5
    df = (a + b) ** 2 / (a**2 / (counts[first] - 1) + b**2 / (counts[second] - 1))
    differences, spread = means[first] - means[second], scipy.stats.studentized_range
    p = spread.sf(np.abs(differences) / error, len(values), df)
    reach = spread.ppf(LEVEL, len(values), df) * error
    columns = (first, second, differences, reach, p)
    return list(zip(*(c.tolist() for c in columns), strict=True))


def cramers_v(chi2: float, observed: np.ndarray) -> float | None:
    """Bias-corrected Cramér's V of a table of counts, from its chi-squared statistic."""
    total, (r, k) = observed.sum(), observed.shape
    phi = max(0.0, chi2 / total - (k - 1) * (r - 1) / (total - 1))
    size = min(k - (k - 1) ** 2 / (total - 1), r - (r - 1) ** 2 / (total - 1)) - 1
    return math.sqrt(phi / size) if size > 0 else None


def relate_categories(
    store: Store, table: str, first: str, second: str, *, where: str | None = None, family: str = ""
) -> dict:
    """Do two sets of labels go together?"""
    df, n, checks, scope = _rows(store, table, [first, second], where)
    text = pl.DataFrame({"r": words(df[first]), "c": words(df[second])})
    rows, columns = sorted(text["r"].unique().to_list()), sorted(text["c"].unique().to_list())
    if min(len(rows), len(columns)) < 2:
        raise PipelineError("Each column needs at least two different values.")
    if len(rows) * len(columns) > 400:
        raise PipelineError(
            f"{len(rows)} by {len(columns)} values make too large a table. Group the labels first."
        )
    counts = dict(((r, c), k) for r, c, k in text.group_by("r", "c").len().iter_rows())
    observed = np.array([[counts.get((r, c), 0) for c in columns] for r in rows])
    chi2, p, df_, expected = scipy.stats.chi2_contingency(observed, correction=False)
    total = observed.sum()
    effect = {
        "name": "Cramér's V (bias-corrected, 0 to 1)",
        "value": cramers_v(chi2, observed),
        "interval": None,
    }
    sparse = float((expected < 5).mean())
    result = {
        "question": f"Do {first} and {second} go together?",
        "method": "Pearson chi-squared test",
        "estimand": "Whether the share of each label is the same in every row group",
        "estimate": None,
        "interval": None,
        "statistic": float(chi2),
        "df": int(df_),
        "p": float(p),
        "effect": effect,
    }
    if observed.shape == (2, 2):
        from statsmodels.stats.contingency_tables import Table2x2
        from statsmodels.stats.proportion import confint_proportions_2indep

        (a, b), (c, d) = observed
        difference = float(b / (a + b) - d / (c + d))
        low, high = confint_proportions_2indep(b, a + b, d, c + d, method="newcomb", compare="diff")
        result |= {
            "estimand": f"Share of '{columns[1]}' in '{rows[0]}' minus the share in '{rows[1]}'",
            "estimate": difference,
            "interval": [float(low), float(high)],
            "null_value": 0.0,
        }
        if (observed > 0).all():
            odds = Table2x2(observed[:, ::-1])
            low, high = odds.oddsratio_confint()
            result["effect"] = {
                "name": "Odds ratio",
                "value": float(odds.oddsratio),
                "interval": [float(low), float(high)],
            }
        if sparse:
            p = float(scipy.stats.fisher_exact(observed).pvalue)
            result |= {"method": "Fisher's exact test", "p": p, "statistic": None, "df": None}
    fisher = result["method"].startswith("Fisher")
    advice = "so Fisher's exact test was used" if fisher else "up to 20% is usual"
    detail = f"{sparse:.0%} of cells expect fewer than 5 rows{',' if fisher else ';'} {advice}."
    checks.append(_check("expected counts", fisher or sparse <= 0.2, detail))
    call = "fisher_exact({})" if fisher else "chi2_contingency({}, correction=False)"
    call = call.format(f"table.drop({first!r}).to_numpy()")
    residual = (observed - expected) / np.sqrt(
        expected * (1 - expected.sum(1, keepdims=True) / total) * (1 - expected.sum(0, keepdims=True) / total)
    )
    result |= {
        "n": n,
        "checks": checks,
        "scope": scope,
        "table": {
            "rows": rows,
            "columns": columns,
            "counts": observed.tolist(),
            "standardized_residuals": np.round(residual, 2).tolist(),
        },
        "sentence": _category_sentence(result, rows, columns),
        "code": _LOAD
        + f"table = df.pivot({second!r}, index={first!r}, aggregate_function='len', values={second!r}).fill_null(0)\nprint(stats.{call})\n",
    }
    return _record(store, table, result, {"first": first, "second": second, "where": where}, family)


def _category_sentence(result: dict, rows: list[str], columns: list[str]) -> str:
    if result["estimate"] is not None:
        low, high = (100 * v for v in _same_sign(*result["interval"], result["estimate"]))
        text = f"'{columns[1]}' is {abs(100 * result['estimate']):.1f} points {'more' if result['estimate'] >= 0 else 'less'} common in '{rows[0]}' than in '{rows[1]}' (95% range {low:.1f} to {high:.1f}, {_p_text(result['p'])})."
        return text + _doubt(result["interval"], result["p"])
    value = result["effect"]["value"]
    if value is None:
        return f"The strength cannot be measured on so few rows ({_p_text(result['p'])})."
    text = f"The association is {value:.2f} on a scale from 0 to 1 ({_p_text(result['p'])})."
    return text + _doubt(None, result["p"])


def relate_numbers(
    store: Store,
    table: str,
    first: str,
    second: str,
    *,
    method: str = "pearson",
    where: str | None = None,
    family: str = "",
) -> dict:
    """Do two numbers move together? pearson: straight line; spearman and kendall: any steady rise or fall."""
    df, n, checks, scope = _rows(store, table, [first, second], where)
    a, b = _numeric(df, first), _numeric(df, second)
    if a.std() == 0 or b.std() == 0:
        raise PipelineError("One of the columns never changes, so a correlation is not defined.")
    if method not in ("pearson", "spearman", "kendall"):
        raise PipelineError("method must be pearson, spearman or kendall.")
    result = {
        "pearson": scipy.stats.pearsonr,
        "spearman": scipy.stats.spearmanr,
        "kendall": scipy.stats.kendalltau,
    }[method](a, b)
    r, p, count = float(result.statistic), float(result.pvalue), len(a)
    interval = None
    if count > 4 and abs(r) < 1:
        spread = {
            "pearson": 1 / (count - 3),
            "spearman": (1 + r * r / 2) / (count - 3),
            "kendall": 0.437 / (count - 4),
        }[method]
        middle, margin = math.atanh(r), 1.959964 * math.sqrt(spread)
        interval = [math.tanh(middle - margin), math.tanh(middle + margin)]
    if method == "pearson":
        gap = abs(float(scipy.stats.spearmanr(a, b).statistic)) - abs(r)
        checks.append(
            _check(
                "straight line",
                gap < 0.1,
                "Ranks and values agree."
                if gap < 0.1
                else "Ranks agree much better than values: the relation is curved or has outliers. Look at the plot.",
            )
        )
    shown = f"95% range {interval[0]:.2f} to {interval[1]:.2f}, " if interval else ""
    if interval[0] <= 0 <= interval[1] if interval else p >= 1 - LEVEL:
        doubt = "the range includes zero" if interval else "the test does not rule out chance"
        sentence = f"No clear link: the correlation is {r:.2f} ({shown}{_p_text(p)}), and {doubt}."
    else:
        direction = "rise together" if r > 0 else "move in opposite directions"
        sentence = (
            f"They {direction}: {r:.2f} ({shown}{_p_text(p)}). This does not show that one causes the other."
        )
    out = {
        "question": f"Do {first} and {second} move together?",
        "method": {
            "pearson": "Pearson correlation",
            "spearman": "Spearman rank correlation",
            "kendall": "Kendall's tau-b",
        }[method],
        "estimand": "Correlation, from -1 to 1",
        "estimate": r,
        "interval": interval,
        "null_value": 0.0,
        "statistic": None,
        "df": count - 2 if method == "pearson" else None,
        "p": p,
        "effect": {"name": "Shared variation (r squared)", "value": r * r, "interval": None}
        if method == "pearson"
        else None,
        "n": n,
        "checks": checks,
        "scope": scope,
        "sentence": sentence,
        "code": _LOAD
        + f"both = df.select({first!r}, {second!r}).drop_nulls()\nprint(stats.{ {'pearson': 'pearsonr', 'spearman': 'spearmanr', 'kendall': 'kendalltau'}[method] }(both[{first!r}], both[{second!r}]))\n",
    }
    return _record(store, table, out, {"first": first, "second": second, "where": where}, family)


def regression(
    store: Store,
    table: str,
    outcome: str,
    factors: list[str],
    *,
    cluster: str | None = None,
    where: str | None = None,
    family: str = "",
) -> dict:
    """Effect of each factor with the others held equal. Yes/no outcomes use logistic regression."""
    import statsmodels.api as sm

    if not factors or outcome in factors:
        raise PipelineError("Choose at least one factor, different from the outcome.")
    names = [outcome, *factors, *([cluster] if cluster else [])]
    df, n, checks, scope = _rows(store, table, names, where, independent=cluster is None)
    if df[outcome].dtype == pl.Boolean:
        df = df.with_columns(words(df[outcome]))
    values = sorted(df[outcome].cast(pl.String).unique().to_list())
    yes_no = len(values) == 2
    y = (
        (df[outcome].cast(pl.String) == values[1]).cast(pl.Float64).to_numpy()
        if yes_no
        else _numeric(df, outcome)
    )
    terms, matrix, references = ["(intercept)"], [np.ones(df.height)], {}
    for f in factors:
        column = df[f]
        if core._is_numeric(column.dtype):
            terms.append(f)
            matrix.append(core._as_float(column))
            continue
        levels = (
            column.cast(pl.String)
            .value_counts(sort=True)
            .sort(["count", f], descending=[True, False])[f]
            .to_list()
        )
        if len(levels) > 30:
            raise PipelineError(f"'{f}' has {len(levels)} labels; use at most 30.")
        references[f] = levels[0]
        for level in levels[1:]:
            terms.append(f"{f} = {level}")
            matrix.append((column.cast(pl.String) == level).cast(pl.Float64).to_numpy())
    x = np.column_stack(matrix)
    rank = np.linalg.matrix_rank(x)
    if rank < x.shape[1]:
        raise PipelineError(
            "Some factors repeat each other exactly, so their effects cannot be separated. Remove one.",
            "collinear",
        )
    if len(y) <= x.shape[1] + 1:
        raise PipelineError(f"{len(y)} rows are too few for {x.shape[1]} terms.")
    covariance = (
        {
            "cov_type": "cluster",
            "cov_kwds": {"groups": np.unique(df[cluster].cast(pl.String).to_numpy(), return_inverse=True)[1]},
        }
        if cluster
        else {}
    )
    if cluster:
        count = df[cluster].n_unique()
        checks.append(
            _check("clusters", count >= 30, f"{count} clusters; below about 30 the intervals are too narrow.")
        )
    if yes_no:
        fit, extra = _logistic(sm, y, x, terms, covariance, values, checks)
    else:
        fit = sm.OLS(y, x).fit(**(covariance or {"cov_type": "HC3"}), use_t=True)
        extra = _linear_extras(fit, x, terms, checks)
    bounds, table_rows = fit.conf_int(), []
    for i, term in enumerate(terms):
        row = {
            "term": term,
            "estimate": float(fit.params[i]),
            "se": float(fit.bse[i]),
            "interval": bounds[i].tolist(),
            "p": _finite(fit.pvalues[i]),
        }
        if yes_no:
            row |= {"odds_ratio": float(np.exp(fit.params[i])), "odds_interval": np.exp(bounds[i]).tolist()}
        table_rows.append(row)
    spread = "clustered" if cluster else "maximum likelihood" if yes_no else "robust (HC3)"
    result = {
        "question": f"How does each factor go with {outcome}, holding the others equal?",
        "method": f"{'Logistic' if yes_no else 'Linear'} regression, {spread} standard errors",
        "estimand": f"Change in the log-odds of '{values[1]}'"
        if yes_no
        else f"Change in the mean of {outcome} per unit of each factor",
        "estimate": None,
        "interval": None,
        "p": None,
        "terms": table_rows,
        "references": references,
        "n": n,
        "scope": scope,
        "checks": checks,
        "sentence": "Each row shows one factor with the others held equal. These are associations, not proof of cause.",
        "code": _regression_code(outcome, factors, cluster, yes_no, values),
        **extra,
    }
    return _record(
        store,
        table,
        result,
        {"outcome": outcome, "factors": factors, "cluster": cluster, "where": where},
        family,
    )


def _linear_extras(fit, x: np.ndarray, terms: list[str], checks: list[dict]) -> dict:
    from statsmodels.stats.outliers_influence import variance_inflation_factor

    if x.shape[1] > 2:
        inflation = {t: float(variance_inflation_factor(x, i)) for i, t in enumerate(terms) if i}
        worst = max(inflation, key=inflation.get)
        checks.append(
            _check(
                "overlap between factors",
                inflation[worst] < 10,
                f"Largest variance inflation: {inflation[worst]:.1f} ({worst}).",
            )
        )
    influence = fit.get_influence().cooks_distance[0]
    top = int(np.nanargmax(influence))
    checks.append(
        _check("influential rows", influence[top] < 1, f"Largest Cook's distance: {influence[top]:.2g}.")
    )
    keep = np.unique(np.linspace(0, len(fit.resid) - 1, min(1000, len(fit.resid))).astype(int))
    return {
        "r_squared": float(fit.rsquared),
        "adjusted_r_squared": float(fit.rsquared_adj),
        "df": float(fit.df_resid),
        "residuals": {"predicted": fit.fittedvalues[keep].tolist(), "residual": fit.resid[keep].tolist()},
        "quantile_plot": _quantile_plot(np.asarray(fit.resid)),
    }


def _logistic(sm, y, x, terms, covariance, values, checks):
    import warnings

    from statsmodels.tools.sm_exceptions import PerfectSeparationError, PerfectSeparationWarning

    message = "A factor separates the two outcomes perfectly, so its effect cannot be estimated. Remove or regroup it."
    # Newton's method overflows on badly scaled columns, so fit on scaled ones and scale back.
    scale = np.where(x.std(axis=0) > 0, x.std(axis=0), 1.0)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", PerfectSeparationWarning)
            start = sm.Logit(y, x / scale).fit(disp=0, maxiter=200).params / scale
            fit = sm.Logit(y, x).fit(start_params=start, disp=0, maxiter=200, **covariance)
    except (PerfectSeparationError, PerfectSeparationWarning, np.linalg.LinAlgError) as error:
        raise PipelineError(message, "separation") from error
    if not np.isfinite(fit.bse).all() or np.abs(fit.params[1:] * scale[1:]).max(initial=0) > 15:
        raise PipelineError(message, "separation")
    events = int(min(y.sum(), len(y) - y.sum()))
    per_term = events / max(x.shape[1] - 1, 1)
    checks.append(
        _check(
            "events per factor",
            per_term >= 10,
            f"{per_term:.0f} of the rarer outcome per term; 10 or more is usual.",
        )
    )
    margins = fit.get_margeff().margeff
    effects = [
        {"term": t, "average_change_in_probability": float(m)}
        for t, m in zip(terms[1:], margins, strict=True)
    ]
    return fit, {"positive": values[1], "pseudo_r_squared": float(fit.prsquared), "marginal_effects": effects}


def _regression_code(
    outcome: str, factors: list[str], cluster: str | None, yes_no: bool, values: list[str]
) -> str:
    right = " + ".join(f'Q("{f}")' for f in factors)
    left = f'Q("{outcome}")'
    if yes_no and values == ["no", "yes"]:  # the file may spell it yes, Y, true or 1
        left = f'I({left}.astype(str).str.lower().isin(["yes", "y", "true", "t", "1"]).astype(int))'
    elif yes_no:
        left = f'I(({left}.astype(str) == "{values[1]}").astype(int))'
    if cluster:
        fit = f'fit(cov_type="cluster", cov_kwds={{"groups": df["{cluster}"]}}, use_t={not yes_no})'
    else:
        fit = "fit()" if yes_no else 'fit(cov_type="HC3", use_t=True)'
    return (
        "import pandas as pd\nimport statsmodels.formula.api as smf\n\n"
        f"df = pd.read_csv('data.csv')[{[outcome, *factors, *([cluster] if cluster else [])]!r}].dropna()\n"
        f"model = smf.{'logit' if yes_no else 'ols'}('{left} ~ {right}', df).{fit}\nprint(model.summary())\n"
    )


# ---- the record of every test


def _entries(store: Store) -> list[dict]:
    """The log, with exact repeats of an earlier test marked. A line cut off by a crash is skipped."""
    path, entries, seen = store.path / "tests.jsonl", [], {}
    for line in path.read_text(encoding="utf-8").split("\n") if path.exists() else []:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        same = [entry[k] for k in ("table", "method", "variables", "family", "p", "estimate", "rows")]
        first = seen.setdefault(json.dumps(same, sort_keys=True), entry["number"])
        entry["repeat_of"] = first if first != entry["number"] else None
        entries.append(entry)
    return entries


def _record(store: Store, table: str, result: dict, variables: dict, family: str) -> dict:
    """Add the test to tests.jsonl, so a report can say how many tests were run."""
    n, scope = result["n"], result["scope"]
    if "groups" in scope:
        scope["note"] += f"; only {scope['groups']}"
    scope |= {"table": table, "used": n["used"]}
    if n["used"] != scope["total"]:
        scope["note"] += f"; {n['used']:,} rows used"
    path = store.path / "tests.jsonl"
    with file_lock(store.path / ".tests.lock"):
        earlier = _entries(store)
        entry = {
            "number": earlier[-1]["number"] + 1 if earlier else 1,
            "time": now(),
            "table": table,
            "method": result["method"],
            "variables": {k: v for k, v in variables.items() if v},
            "family": family,
            "p": result["p"],
            "estimate": result["estimate"],
            "interval": result["interval"],
            "rows": n["used"],
        }
        if "terms" in result:
            entry["factor_p_values"] = len(result["terms"]) - 1
        torn = path.exists() and not path.read_bytes().endswith(b"\n")
        with open(path, "a", encoding="utf-8", newline="\n") as handle:
            handle.write(("\n" if torn else "") + json.dumps(entry, ensure_ascii=False) + "\n")
        log = _entries(store)
    result["number"], result["repeat_of"] = entry["number"], log[-1]["repeat_of"]
    different = sum(e["repeat_of"] is None and e["p"] is not None for e in log)
    if different >= 5 and result["p"] is not None:
        text = f"{different} different tests were run in this project. Expect about 1 in 20 to look unusual by chance; see the test log for adjusted p-values."
        result["checks"].append(_check("many tests", False, text))
    return result


def test_log(store: Store, family: str | None = None) -> list[dict]:
    """Every test run so far, with Holm-adjusted p-values within the chosen family (or all tests).

    An exact repeat counts once. Regressions hold one p-value per factor and are not adjusted; their
    `note` says so.
    """
    from statsmodels.stats.multitest import multipletests

    entries = [e for e in _entries(store) if family is None or e["family"] == family]
    tested = [e for e in entries if e["p"] is not None and e["repeat_of"] is None]
    adjusted = multipletests([e["p"] for e in tested], method="holm")[1] if tested else []
    holm = {e["number"]: float(p) for e, p in zip(tested, adjusted, strict=True)}
    for entry in entries:
        entry["p_holm"] = holm.get(entry["repeat_of"] or entry["number"])
        entry["note"] = None
        if entry["repeat_of"]:
            entry["note"] = f"The same test as number {entry['repeat_of']}, so it counts once."
        elif "factor_p_values" in entry:
            count = entry["factor_p_values"]
            entry["note"] = f"{count} factor p-value(s), which are not part of the adjustment."
        elif entry["p"] is None:
            entry["note"] = "No p-value, because the values do not vary."
    return entries


test_log.__test__ = False  # not a pytest test


__all__ = [
    "compare_groups",
    "mean_difference",
    "regression",
    "relate_categories",
    "relate_numbers",
    "test_log",
]
