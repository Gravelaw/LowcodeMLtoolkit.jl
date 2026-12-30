"""Comparisons of groups beyond one number in separate groups: with one control, of the same people at three or more
moments, and with a value from before held equal. `stats.compare_groups` calls them."""

from __future__ import annotations

import numpy as np
import polars as pl

from . import adjusted, ranks, stats
from .portable import PipelineError
from .standalone import rows_alone

ALPHA = round(1 - stats.LEVEL, 6)


def with_control(data: dict[str, np.ndarray], control: str) -> dict:
    """Every group beside the control, and not the others beside each other (Dunnett)."""
    others = {g: v for g, v in data.items() if g != control}
    if control not in data:
        raise PipelineError(f"No group is called '{control}'. The groups are: {', '.join(data)}.")
    if len(others) < 2:
        raise PipelineError(
            "With one other group there is only one comparison, so leave the control empty. A control is for three or "
            "more groups."
        )
    if any(stats.flat(v) for v in data.values()):
        raise PipelineError("A group has identical values only, so its spread is not known. Leave it out.")
    found = adjusted.against(list(others.values()), data[control], ALPHA)
    pairs = [
        {
            "first": g,
            "second": control,
            "difference": one["estimate"],
            "interval": one["interval"],
            "p": one["p"],
        }
        for g, one in zip(others, found, strict=True)
    ]
    top = min(pairs, key=lambda one: one["p"])
    differ = [one["first"] for one in pairs if one["p"] < ALPHA]
    size = top["difference"]
    opening = (
        f"{len(differ)} of {len(pairs)} groups differ from '{control}': {', '.join(differ)}"
        if differ
        else f"No group differs clearly from '{control}'"
    )
    span = stats.ranged(*top["interval"], size, "less", "more")
    return {
        "method": "Dunnett's comparison with one control, with an own spread for each group (Hasler and Hothorn)",
        "estimand": f"Mean of each group minus the mean of '{control}'",
        "estimate": None,
        "interval": None,
        "statistic": None,
        "df": None,
        "p": top["p"],
        "control": control,
        "effect": None,
        "pairs": pairs,
        "quantile_plot": stats._quantile_plot(np.concatenate([v - v.mean() for v in data.values()])),
        "sentence": f"{opening}. The clearest difference: '{top['first']}' averages {stats.show(abs(size))} "
        f"{'more' if size >= 0 else 'less'} than '{control}' ({span}, adjusted {stats._p_text(top['p'])}).",
        "code": "from lowcodeml import adjusted\n\n"
        f"control = groups.pop({list(data).index(control)})\n"
        f"for one in adjusted.against(groups, control, {ALPHA:.2f}):\n    print(one)\n"
        "# The same with one common spread, as Dunnett had it: print(stats.dunnett(*groups, control=control))\n",
    }


def side_by_side(
    df: pl.DataFrame, value: str, group: str, pair: list[str], names: list[str]
) -> tuple[np.ndarray, int]:
    """One row for each case with a value in every group, and how many cases lack one."""
    where = {name: i for i, name in enumerate(names)}
    long = df.select(
        *pair,
        __at=pl.col(group).cast(pl.String).replace_strict(where, default=None, return_dtype=pl.Int64),
        __value=pl.col(value).cast(pl.Float64),
    ).drop_nulls("__at")
    if long.select(*pair, "__at").is_duplicated().any():
        raise PipelineError(
            f"Some values of '{', '.join(pair)}' appear more than once in a group, so it is not clear which belong "
            "together."
        )
    wide = long.group_by(pair, maintain_order=True).agg(
        pl.col("__value").filter(pl.col("__at") == i).first().alias(f"g{i}") for i in range(len(names))
    )
    whole = wide.drop_nulls([f"g{i}" for i in range(len(names))])
    if whole.height < 3:
        raise PipelineError(f"Fewer than 3 have a value in every group, using '{', '.join(pair)}'.")
    return whole.select(f"g{i}" for i in range(len(names))).to_numpy(), wide.height - whole.height


def over_moments(values: np.ndarray, names: list[str], group: str, who: str) -> dict:
    """The same people at three or more moments, by rank (Friedman). `who` names them in the sentence."""
    found = ranks.in_rows(values, ALPHA)
    pairs = []
    for one in found["pairs"]:
        i, j = one["places"]
        pairs.append({"first": names[i], "second": names[j], "difference": one["estimate"], "interval": one["interval"], "p": one["p"]})  # fmt: skip
    top = min(pairs, key=lambda one: (one["p"], -abs(one["difference"])))
    size, clear = top["difference"], found["p"] < ALPHA
    span = stats.ranged(*top["interval"], size, "lower", "higher") + ", " if top["interval"] else ""
    return {
        "method": "Friedman test, with Wilcoxon signed-rank comparisons between pairs (Bonferroni)",
        "estimand": f"Whether the values within a subject have the same order at every {group}",
        "estimate": None,
        "interval": None,
        "statistic": found["statistic"],
        "df": found["df"],
        "p": found["p"],
        "effect": {
            "name": "Kendall's W (how much they agree on the order, 0 to 1)",
            "value": found["agreement"],
            "interval": None,
        },
        "pairs": pairs,
        "sentence": f"{'The values change' if clear else 'No clear change'} with {group} in the same {who} "
        f"({stats._p_text(found['p'])}). The clearest {'difference' if clear else 'one'}: '{top['first']}' is typically "
        f"{stats.show(abs(size))} {'higher' if size >= 0 else 'lower'} than '{top['second']}' ({span}adjusted "
        f"{stats._p_text(top['p'])}).",
        "code": "from lowcodeml import ranks\n\nprint(stats.friedmanchisquare(*wide.T))\n"
        f"print(ranks.in_rows(wide, {ALPHA:.2f}))  # the pairs, with p-values and ranges for all of them\n",
    }


def _same_slopes(
    after: np.ndarray, before: np.ndarray, x: np.ndarray, k: int, value: str, baseline: str
) -> dict:
    """Whether the value from before says as much in every group."""
    import statsmodels.api as sm

    crossed = np.column_stack([x, x[:, 1:k] * (before - before.mean())[:, None]])
    exact = 1.0
    if np.linalg.matrix_rank(crossed) == crossed.shape[1]:
        exact = float(
            (np.linalg.qr(crossed)[0] ** 2).sum(axis=1).max()
        )  # 1 where a line meets its row by itself
    if exact > 1 - 1e-9:
        text = (
            f"A group has too few rows, or too few different values of {baseline}, to see whether its link with "
            f"{value} is the same in every group."
        )
        return stats._check("same slope in every group", False, text)
    own = sm.OLS(after, crossed).fit(cov_type="HC3", use_t=True)
    p = float(own.f_test(np.eye(crossed.shape[1])[k + 1 :]).pvalue)
    text = f"The link between {baseline} and {value} is about the same in every group."
    if p < ALPHA:
        text = (
            f"The link between {baseline} and {value} differs between the groups ({stats._p_text(p)}), so the "
            f"difference depends on {baseline}. The answer holds for an average {baseline} of "
            f"{stats.show(float(before.mean()))} only."
        )
    return stats._check("same slope in every group", p >= ALPHA, text)


def held_before(
    after: np.ndarray, before: np.ndarray, side: np.ndarray, names: list[str], value: str, baseline: str
) -> tuple[dict, list[dict]]:
    """The groups with the value from before held equal (analysis of covariance), and what to check."""
    import statsmodels.api as sm

    if stats.flat(before):
        raise PipelineError(f"{baseline} is the same in all rows, so there is nothing to hold equal.")
    if np.ptp(after) <= 1e-12 * np.abs(after).max():
        raise PipelineError(f"{value} is the same in all rows, so there is nothing to compare.")
    # The largest group, or the first of equal ones, is only a place to start from: the averages do not depend on it.
    x = np.column_stack([np.ones(len(after)), *(side == g for g in names[1:]), before]).astype(float)
    design = adjusted.Design({"group": names[1:], "before": None}, {"group": names[0]}, x)
    if len(design.kept) < x.shape[1]:
        raise PipelineError(
            f"{baseline} says the same as the groups, so the two cannot be told apart.", "collinear"
        )
    k = len(names)
    if len(after) <= x.shape[1] + 2:
        raise PipelineError(f"{len(after)} rows are too few for this.")
    if (single := rows_alone(x)).any():
        named = sorted(
            {
                names[int(np.flatnonzero(x[i, 1:k])[0]) + 1] if x[i, 1:k].any() else names[0]
                for i in np.flatnonzero(single)
            }
        )
        raise PipelineError(
            f"In {', '.join(map(repr, named))} a single row decides the number by itself, so nobody can say how sure it is. Leave out "
            f"groups with one row, and rows with a {baseline} that no other row comes near.",
            "alone",
        )
    fit = sm.OLS(after, x).fit(cov_type="HC3", use_t=True)
    middles, pairs = adjusted.averages(design, "group", fit.params, fit.cov_params(), fit.df_resid, ALPHA)
    if not pairs:
        raise PipelineError(
            f"What {baseline} leaves of {value} is the same in every row, so there is no spread to judge by."
        )
    checks = [
        _same_slopes(after, before, x, k, value, baseline),
        stats._check(
            "measured before",
            True,
            f"{baseline} must be measured before the groups were treated differently. If the groups were not made by "
            "chance, what differed from the start can still be behind the difference.",
        ),
    ]
    out = {
        "method": "Analysis of covariance, robust (HC3) standard errors",
        "averages": middles,
        "average_before": float(before.mean()),
        "effect": None,
        "null_value": 0.0,
        "quantile_plot": stats._quantile_plot(np.asarray(fit.resid)),
        "code": "import statsmodels.api as sm\n\n"
        "after, before = np.concatenate(groups), np.concatenate(earlier)\n"
        "side = np.repeat(np.arange(len(groups)), [len(g) for g in groups])\n"
        "x = np.column_stack([np.ones(len(after)), *(side == i for i in range(1, len(groups))), before]).astype(float)\n"
        "print(sm.OLS(after, x).fit(cov_type='HC3', use_t=True).summary())\n"
        "# x1 and what follows: each group minus the first\n",
    }
    held = f"With {baseline} held equal"
    if k == 2:
        one = pairs[0]
        gap, span, p = one["difference"], one["interval"], float(fit.pvalues[1])
        t = -float(fit.tvalues[1])
        words = stats.ranged(*span, gap, "less", "more")
        return out | {
            "estimand": f"Mean {value} of '{names[0]}' minus '{names[1]}' at the same {baseline}",
            "estimate": gap,
            "interval": span,
            "statistic": t,
            "df": float(fit.df_resid),
            "p": p,
            "sentence": f"{held}, '{names[0]}' averages {stats.show(abs(gap))} {'more' if gap >= 0 else 'less'} than "
            f"'{names[1]}' ({words}, {stats._p_text(p)})." + stats._doubt(span, p),
        }, checks
    whole = fit.f_test(np.eye(x.shape[1])[1:k])
    p, top = float(whole.pvalue), min(pairs, key=lambda one: one["p"])
    gap, clear = top["difference"], p < ALPHA
    words = stats.ranged(*top["interval"], gap, "less", "more")
    return out | {
        "method": out["method"] + ", with Tukey comparisons between pairs",
        "estimand": f"Whether the means of {value} are equal at the same {baseline}",
        "estimate": None,
        "interval": None,
        "statistic": float(whole.fvalue),
        "df": [k - 1.0, float(fit.df_resid)],
        "p": p,
        "pairs": pairs,
        "sentence": f"{held}, {'the groups differ' if clear else 'there is no clear difference between the groups'} "
        f"({stats._p_text(p)}). The clearest {'difference' if clear else 'one'}: '{top['first']}' averages "
        f"{stats.show(abs(gap))} {'more' if gap >= 0 else 'less'} than '{top['second']}' ({words}, adjusted "
        f"{stats._p_text(top['p'])}).",
    }, checks
