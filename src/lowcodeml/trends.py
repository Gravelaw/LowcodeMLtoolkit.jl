"""Does something rise or fall from step to step, such as with the dose? For an answer such as yes the share is looked at
(Cochran and Armitage), for a number its ranks (Jonckheere and Terpstra). The steps need an order."""

from __future__ import annotations

import math

import numpy as np
import polars as pl
import scipy

from . import codes, shares, stats
from .kinds import steps_of
from .portable import PipelineError
from .project import Store
from .share_tests import _enough_of_each, _label, _points
from .testlog import logged, record

ALPHA = round(1 - stats.LEVEL, 6)
FEWEST, MOST = 3, 20  # steps


@logged
def compare_steps(
    store: Store,
    table: str,
    outcome: str,
    steps: str,
    *,
    label: str | None = None,
    order: list[str] | None = None,
    where: str | None = None,
    family: str = "",
) -> dict:
    """Does the outcome rise or fall with the steps of a column? The outcome is a number, or an answer such as yes, whose
    share is meant (`label`). The steps are numbers such as doses, or words whose order is known. `order` gives it, the
    lowest first."""
    if outcome == steps:
        raise PipelineError("Choose a different column for the outcome and for the steps.")
    known = codes.codes_of(store, table)
    from .versions import _is_share, _shown

    schema = stats.filtered(store, table, where)[0].collect_schema()
    if label is not None and outcome in schema:
        label = _shown(known, outcome, [label], schema)[0]
    share = outcome in schema and _is_share(store, table, outcome, schema, where, label)
    df, n, checks, scope = stats._rows(
        store, table, [outcome, steps], where, groups=[steps], counts=[outcome] if share else []
    )
    names = steps_of(store, table, steps, df[steps], order)
    if not FEWEST <= len(names) <= MOST:
        raise PipelineError(
            f"{steps} has {len(names)} values here, and this is for {FEWEST} to {MOST} steps. "
            + (
                "Compare two groups under 'Is a difference real?'."
                if len(names) < FEWEST
                else "For a number with many values ask 'Do two things go together?'."
            )
        )
    said = codes.say(known, steps, names)
    places = {name: i for i, name in enumerate(names)}
    at = df[steps].cast(pl.String).replace_strict(places, return_dtype=pl.Int64).to_numpy()
    numbers = df[steps].dtype.is_numeric() and not order
    marks = np.array([float(v) for v in names]) if numbers else np.arange(1.0, len(names) + 1)
    if share:
        answers = stats.words(df[outcome])
        wanted, others = _label(store, table, outcome, answers, label, where)
        _enough_of_each(store, table, [outcome, steps], where, outcome, wanted, steps, names)
        word = codes.say(known, outcome, [wanted])[0]
        if others > 1:
            checks.append(stats._check("answers", True, f"All other answers count together as not '{word}'."))
        result, more = _of_share((answers == wanted).to_numpy(), at, marks, said, steps, word, numbers)
        result["label"] = word
        given = f"answer = df[{outcome!r}].cast(pl.String) == {stats._as_stored([wanted], df[outcome].dtype)[0]!r}\n"
    else:
        result, more = _of_number(stats._numeric(df, outcome), at, said, steps, outcome)
        given = f"value = df[{outcome!r}].cast(pl.Float64).to_numpy()\n"
    checks.append(
        stats._check("order of the steps", True, f"From the lowest to the highest: {', '.join(said)}.")
    )
    checks += more + stats._repeated_check(store, table, [outcome, steps], where)
    result |= {
        "question": f"Does {outcome} rise or fall with {steps}?",
        "steps": said,
        "n": n,
        "checks": checks,
        "scope": scope,
        "code": stats._load(store, table, [outcome, steps], where)
        + "\nfrom lowcodeml import trends\n\n"
        + f"places = {places!r}\n"
        + f"step = df[{steps!r}].cast(pl.String).replace_strict(places, return_dtype=pl.Int64).to_numpy()\n"
        + given
        + (
            f"print(trends.of_shares(answer.to_numpy(), step, {marks.tolist()!r}))\n"
            if share
            else "print(trends.of_ranks(value, step), stats.kendalltau(step, value, method='asymptotic'))\n"
        ),
    }
    variables = {
        "outcome": outcome,
        "steps": steps,
        "label": result.get("label"),
        "order": order,
        "where": where,
    }
    return record(store, table, result, variables, family)


# ---- the numbers


def of_shares(yes: np.ndarray, step: np.ndarray, marks) -> dict:
    """Cochran and Armitage: a straight line through the shares. `estimate` is how far that line goes from the lowest to the
    highest step, and `rest_p` says whether the shares also differ in another way than along the line."""
    marks = np.asarray(marks, dtype=float)
    n = np.bincount(step, minlength=len(marks)).astype(float)
    count = np.bincount(step, weights=yes, minlength=len(marks))
    total, whole = n.sum(), count.sum() / n.sum()
    away = marks - (n @ marks) / total
    spread = float(n @ away**2)
    slope = float(away @ count) / spread
    reach = float(np.ptp(marks))
    statistic = slope / math.sqrt(whole * (1 - whole) / spread)
    p = float(2 * scipy.stats.norm.sf(abs(statistic)))
    # The range has the spread of the line that was found, and the test that of no difference at all.
    middle = whole + slope * away
    noise = float((away**2 * (count * (1 - middle) ** 2 + (n - count) * middle**2)).sum()) / spread**2
    half = scipy.stats.norm.isf(ALPHA / 2) * math.sqrt(noise) * reach
    span = shares.agree([slope * reach - half, slope * reach + half], 0.0, p, ALPHA)
    share = count / n
    chi2 = float((n * (share - whole) ** 2).sum() / (whole * (1 - whole)))
    return {
        "estimate": slope * reach,
        "interval": [max(span[0], -1.0), min(span[1], 1.0)],
        "statistic": statistic,
        "p": p,
        "rest_p": float(scipy.stats.chi2.sf(max(chi2 - statistic**2, 0.0), len(marks) - 2)),
        "fewest": float(min((n * whole).min(), (n * (1 - whole)).min())),
    }


def of_ranks(values: np.ndarray, step: np.ndarray) -> dict:
    """Jonckheere and Terpstra: in how many pairs of rows from two steps the row of the higher step has the larger value.
    Pairs of equal values count as half. `estimate` is that share, which is one half without a trend."""
    k, total = int(step.max()) + 1, len(values)
    parts = [np.sort(values[step == i]) for i in range(k)]
    sizes = np.array([len(v) for v in parts], dtype=float)
    pairs = (total**2 - (sizes**2).sum()) / 2
    won, own = 0.0, []
    for i, part in enumerate(parts):
        mine = np.zeros(len(part))  # how often each row is on the side of a rising trend
        for j, other in enumerate(parts):
            if i == j:
                continue
            below = (np.searchsorted(other, part, "left") + np.searchsorted(other, part, "right")) / 2
            mine += below if j < i else len(other) - below
        won += mine.sum() / 2
        own.append(mine)
    chance = won / pairs
    # Without a trend: the variance of Kendall's S with ties, which is four times that of the pairs won.
    alike = np.unique(values, return_counts=True)[1].astype(float)

    def ties(t: np.ndarray) -> tuple[float, float, float]:
        return (
            float((t * (t - 1) * (2 * t + 5)).sum()),
            float((t * (t - 1) * (t - 2)).sum()),
            float((t * (t - 1)).sum()),
        )

    (a5, a3, a2), (b5, b3, b2), m = ties(sizes), ties(alike), float(total)
    null = (
        (m * (m - 1) * (2 * m + 5) - a5 - b5) / 18
        + a3 * b3 / (9 * m * (m - 1) * (m - 2))
        + a2 * b2 / (2 * m * (m - 1))
    )
    statistic = (2 * won - pairs) / math.sqrt(null)
    p = float(2 * scipy.stats.norm.sf(abs(statistic)))
    # The range has the spread that the rows show, on a scale on which it stays between 0 and 1.
    noise = sum(len(v) * float(v.var(ddof=1)) for v in own if len(v) > 1) / pairs**2
    inside = min(max(chance, 0.5 / pairs), 1 - 0.5 / pairs)
    half = scipy.stats.norm.isf(ALPHA / 2) * math.sqrt(noise) / (inside * (1 - inside))
    middle = scipy.special.logit(inside)
    span = [float(scipy.special.expit(middle - half)), float(scipy.special.expit(middle + half))]
    tied = m * (m - 1)
    tau = (2 * won - pairs) / math.sqrt((tied - a2) / 2 * (tied - b2) / 2)
    return {
        "estimate": float(chance),
        "interval": shares.agree(span, 0.5, p, ALPHA),
        "statistic": statistic,
        "p": p,
        "tau": tau,
    }


# ---- the words


def _of_share(
    yes, at, marks, said: list[str], steps: str, word: str, numbers: bool
) -> tuple[dict, list[dict]]:
    if yes.all() or not yes.any():
        raise PipelineError("Every row has the same answer, so there is nothing to compare.")
    found = of_shares(yes, at, marks)
    gap, p = found["estimate"], found["p"]
    groups = []
    for i, name in enumerate(said):
        count, rows = int(yes[at == i].sum()), int((at == i).sum())
        low, high = shares.one_share(count, rows, None, ALPHA)["interval"]
        groups.append(
            {"group": name, "n": rows, "count": count, "share": count / rows, "low": low, "high": high}
        )
    way = "rises" if gap > 0 else "falls"
    span = stats.ranged(*found["interval"], gap, "less", "more", _points)
    along = f"{_points(abs(gap))} points {'more' if gap >= 0 else 'less'} at {steps} = {said[-1]} than at {said[0]}"
    opening = (
        f"The share of '{word}' {way} with {steps}"
        if p < ALPHA
        else f"No clear trend of the share of '{word}' with {steps}"
    )
    checks = [
        stats._check(
            "a straight line",
            found["rest_p"] >= ALPHA,
            f"The shares follow a straight line well enough ({stats._p_text(found['rest_p'])})."
            if found["rest_p"] >= ALPHA
            else f"The shares also differ in another way than along a straight line ({stats._p_text(found['rest_p'])}). "
            "Look at the picture before you speak of a trend.",
        )
    ]
    if found["fewest"] < 5:
        text = "Fewer than 5 rows with one of the answers are expected at a step, so the p-value is rough."
        checks.append(stats._check("expected counts", False, text))
    return {
        "method": "Cochran-Armitage test for a trend in shares, "
        + (
            "with the steps as far apart as their numbers"
            if numbers
            else "with equal distances between the steps"
        ),
        "estimand": f"Change of the share of '{word}' from the lowest to the highest step, along a straight line",
        **{k: found[k] for k in ("estimate", "interval", "statistic", "p")},
        "df": None,
        "null_value": 0.0,
        "effect": None,
        "groups": groups,
        "sentence": f"{opening}: along a straight line about {along} ({span}, {stats._p_text(p)})."
        + stats._doubt(found["interval"], p),
    }, checks


def _of_number(values, at, said: list[str], steps: str, outcome: str) -> tuple[dict, list[dict]]:
    if np.ptp(values) == 0:
        raise PipelineError(f"Every {outcome} is the same, so there is nothing to compare.")
    found = of_ranks(values, at)
    chance, p, (low, high) = found["estimate"], found["p"], found["interval"]
    parts = {name: values[at == i] for i, name in enumerate(said)}
    clear = p < ALPHA
    opening = (
        f"{outcome} {'rises' if chance > 0.5 else 'falls'} with {steps}"
        if clear
        else f"No clear trend of {outcome} with {steps}"
    )
    text = (
        f"{opening}: of two rows from different steps, the one from the higher step has the larger value in {chance:.0%} of "
        f"cases (95% range {low:.0%} to {high:.0%}, {stats._p_text(p)}). Without a trend it would be 50%."
    )
    checks = []
    differ = float(scipy.stats.kruskal(*parts.values()).pvalue)
    if not clear and differ < ALPHA:
        text_ = f"The steps differ ({stats._p_text(differ)}), but not in one direction. Compare them under 'Is a difference real?'."
        checks.append(stats._check("one direction", False, text_))
    if min(len(v) for v in parts.values()) < 5:
        checks.append(
            stats._check("rows per step", False, "A step has fewer than 5 rows, so its place is uncertain.")
        )
    from .charts import boxes_of

    return {
        "method": "Jonckheere-Terpstra test for a trend, by ranks",
        "estimand": f"Chance that a row of a higher step has the larger {outcome}, for two rows of different steps",
        **{k: found[k] for k in ("estimate", "interval", "statistic", "p")},
        "df": None,
        "null_value": 0.5,
        "effect": {"name": "Kendall's tau-b (-1 to 1)", "value": found["tau"], "interval": None},
        "groups": [{"group": g, **stats._describe(v)} for g, v in parts.items()],
        "boxes": sorted(boxes_of(parts), key=lambda one: said.index(one["name"])),
        "sentence": text,
    }, checks


__all__ = ["compare_steps", "of_ranks", "of_shares"]
