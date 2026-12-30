"""Other answers to "do two groups differ?": whether the difference is small enough to ignore, how sure it is that one
average is larger, and averages compared by shuffled groups. The numbers come from `decide.py`."""

from __future__ import annotations

import math

import numpy as np
import scipy

from . import decide, stats
from .portable import PipelineError

ALPHA = round(1 - stats.LEVEL, 6)
MOST_SHUFFLED = 2_000  # rows of all pairs of groups together: a few seconds
WEAK = (
    "Before the rows were seen, no average and no size of the spread counted as more likely than another. "
    "The spread may differ between the groups."
)


def limits_of(given: float | list[float]) -> tuple[float, float]:
    """The largest difference to ignore: one number for both directions, or the lowest and the highest."""
    try:
        both = (
            [float(v) for v in given] if isinstance(given, (list, tuple)) else [-float(given), float(given)]
        )
    except (TypeError, ValueError):
        both = []
    if len(both) != 2 or not all(map(math.isfinite, both)) or not both[0] < 0 < both[1]:
        raise PipelineError(
            "Give the largest difference that you would ignore as a number above 0, or as two numbers around 0, such as "
            "-2 and 5."
        )
    return both[0], both[1]


def _shown(low: float, high: float) -> str:
    return f"±{stats.show(high)}" if -low == high else f"{stats.show(low)} to {stats.show(high)}"


def small_enough(
    a: np.ndarray, b: np.ndarray, names: list[str], limits: float | list[float], paired: bool
) -> dict:
    """Is the difference of two averages small enough to ignore? Two one-sided tests, with their 90% range."""
    low, high = limits_of(limits)
    first, second = names
    if paired:
        gaps = a - b
        estimate, error, df = float(gaps.mean()), gaps.std(ddof=1) / math.sqrt(len(gaps)), len(gaps) - 1
        call = "ttest_rel(a, b"
    else:
        parts = [v.var(ddof=1) / len(v) for v in (a, b)]
        estimate, error = float(a.mean() - b.mean()), math.sqrt(sum(parts))
        df = (
            sum(parts) ** 2 / sum(p**2 / (len(v) - 1) for p, v in zip(parts, (a, b), strict=True))
            if error
            else 1  # refused below
        )
        call = "ttest_ind(a, b, equal_var=False"
    if error == 0:
        what = "Every pair has the same difference" if paired else "All values within the groups are the same"
        raise PipelineError(f"{what}, so there is no spread to work with.")
    found = decide.close_enough(estimate, error, df, low, high, ALPHA)
    (start, end), p = found["interval"], found["p"]
    span = f"90% range {stats.show(start)} to {stats.show(end)}, {stats._p_text(p)}"
    what = f"the difference between '{first}' and '{second}'"
    if p < ALPHA:
        said = (
            f"{what} is small enough to ignore: it lies within your limits of {_shown(low, high)} ({span})."
        )
    elif end < low or start > high:
        said = f"{what} is too large to ignore: it lies beyond your limits of {_shown(low, high)} ({span})."
    else:
        said = (
            f"it is not shown that {what} is small enough to ignore: the {span.replace(', p', ', with p', 1)}, "
            f"reaches beyond your limits of {_shown(low, high)}. More rows make the range narrower."
        )
    return {
        "method": f"Two one-sided {'paired ' if paired else 'Welch '}t-tests for equivalence, with a 90% range",
        "estimand": f"Mean of '{first}' minus mean of '{second}', against limits set beforehand",
        "estimate": estimate,
        "interval": [start, end],
        "range_level": 90,
        "limits": [low, high],
        "small_enough": bool(p < ALPHA),
        "statistic": None,
        "df": float(df),
        "p": p,
        "null_value": 0.0,
        "effect": stats._paired(a, b, names, "mean")["effect"] if paired else stats._hedges(a, b),
        "sentence": said[0].upper() + said[1:],
        "code": ("" if paired else "a, b = groups\n")
        + f"above = stats.{call.replace('(a,', f'(a - ({low!r}),')}, alternative='greater')\n"
        f"below = stats.{call.replace('(a,', f'(a - {high!r},')}, alternative='less')\n"
        f"print(max(above.pvalue, below.pvalue), stats.{call}).confidence_interval(0.90))\n",
    }


def how_sure(a: np.ndarray, b: np.ndarray, names: list[str], paired: bool) -> dict:
    """How sure is it that one average is larger, and by how much? Bayes' rule with weak assumptions."""
    first, second = names
    if paired:
        gaps = a - b
        if stats.flat(gaps, max(float(np.abs(a).max()), float(np.abs(b).max()))):
            raise PipelineError("Every pair has the same difference, so there is no spread to work with.")
        law = scipy.stats.t(len(gaps) - 1, loc=gaps.mean(), scale=gaps.std(ddof=1) / math.sqrt(len(gaps)))
        found = {
            "chance": float(law.sf(0)),
            "estimate": float(gaps.mean()),
            "interval": [float(v) for v in law.interval(stats.LEVEL)],
        }
        code = (
            "import numpy as np\n\nlaw = stats.t(len(a) - 1, loc=(a - b).mean(), "
            "scale=(a - b).std(ddof=1) / np.sqrt(len(a)))\n"
            "print(law.sf(0), law.interval(0.95))  # the chance that a is larger, and the range\n"
        )
    else:
        if stats.flat(a) or stats.flat(b):
            raise PipelineError("All values of a group are the same, so there is no spread to work with.")
        found = decide.larger(decide.average_after(a), decide.average_after(b), stats.LEVEL)
        code = (
            "from lowcodeml import decide\n\na, b = groups\n"
            "print(decide.larger(decide.average_after(a), decide.average_after(b), 0.95))\n"
        )
    chance, (low, high) = found["chance"], found["interval"]
    if chance < 0.5:
        first, second, chance, low, high = second, first, 1 - chance, -high, -low
    middle = abs(found["estimate"])
    return {
        "method": f"Bayes' rule with weak assumptions, {'within pairs' if paired else 'own spread per group'}",
        "estimand": f"Mean of '{names[0]}' minus mean of '{names[1]}'",
        **found,
        "assumptions": WEAK,
        "statistic": None,
        "df": None,
        "p": None,
        "null_value": 0.0,
        "effect": None,
        "sentence": f"The chance that '{first}' has the larger average is {sure(chance)}. It is larger by about "
        f"{stats.show(middle)} (with 95% chance between {stats.show(low)} and {stats.show(high)}).",
        "code": code,
    }


def sure(chance: float) -> str:
    """A chance in words that never says 100%."""
    return "above 99.9%" if chance > 0.999 else f"{chance:.1%}"


def shuffled(data: dict[str, np.ndarray], paired: bool) -> dict:
    """The averages compared by shuffling the names of the groups, or by turning pairs round."""
    names, values = list(data), list(data.values())
    places = [(i, j) for i in range(len(names)) for j in range(i + 1, len(names))]
    if sum(len(values[i]) + len(values[j]) for i, j in places) > MOST_SHUFFLED:
        raise PipelineError(
            "Shuffling is for small groups, and these have too many rows in all. Use the t distribution. If one group has "
            "fewer than 10 rows, no way here gives it a safe p-value."
        )
    if paired or len(names) == 2:
        (first, second), (a, b) = names, values
        found = decide.turned_pairs(a - b, ALPHA) if paired else decide.shuffled_pair(a, b, ALPHA)
        span = (
            stats.ranged(*found["interval"], found["estimate"], "less", "more") + ", "
            if found["interval"]
            else ""
        )
        how = _orders(found)
        return {
            "method": f"{'Pairs turned round at random' if paired else 'Welch t statistic with shuffled groups'} ({how})",
            "estimand": f"Mean of '{first}' minus mean of '{second}'",
            **{k: found[k] for k in ("estimate", "interval", "statistic", "p")},
            "df": None,
            "null_value": 0.0,
            "effect": stats._paired(a, b, names, "mean")["effect"] if paired else stats._hedges(a, b),
            "sentence": f"'{first}' averages {stats.show(abs(found['estimate']))} "
            f"{'more' if found['estimate'] >= 0 else 'less'} than '{second}' ({span}{stats._p_text(found['p'])})."
            + stats._doubt(found["interval"], found["p"]),
            "code": "from lowcodeml import decide\n\n"
            + (
                f"print(decide.turned_pairs(a - b, {ALPHA:.2f}))\n"
                if paired
                else f"a, b = groups\nprint(decide.shuffled_pair(a, b, {ALPHA:.2f}))\n"
            ),
            "orders": {"count": found["orders"], "every": found["every"]},
        }
    whole = decide.shuffled_several(values)
    pairs = []
    for i, j in places:
        one = decide.shuffled_pair(values[i], values[j], ALPHA, tests=len(places))
        pairs.append(
            {
                "first": names[i],
                "second": names[j],
                "difference": one["estimate"],
                "interval": one["interval"],
                "p": one["p"],
            }
        )
    top = min(pairs, key=lambda one: (one["p"], -abs(one["difference"])))
    size, clear = top["difference"], whole["p"] < ALPHA
    span = stats.ranged(*top["interval"], size, "less", "more") + ", " if top["interval"] else ""
    return {
        "method": f"Welch's F with shuffled groups ({_orders(whole)}), pairs with Bonferroni",
        "estimand": "Whether all group means are equal",
        "estimate": None,
        "interval": None,
        "statistic": whole["statistic"],
        "df": None,
        "p": whole["p"],
        "effect": None,
        "pairs": pairs,
        "sentence": f"{'The groups differ' if clear else 'No clear difference between the groups'} "
        f"({stats._p_text(whole['p'])}). The clearest {'difference' if clear else 'one'}: '{top['first']}' averages "
        f"{stats.show(abs(size))} {'more' if size >= 0 else 'less'} than '{top['second']}' "
        f"({span}adjusted {stats._p_text(top['p'])}).",
        "code": "from itertools import combinations\n\nfrom lowcodeml import decide\n\n"
        "print(decide.shuffled_several(groups))\n"
        "for a, b in combinations(groups, 2):  # p-values and ranges allow for all pairs\n"
        f"    print(decide.shuffled_pair(a, b, {ALPHA:.2f}, tests={len(places)}))\n",
        "orders": {"count": whole["orders"], "every": whole["every"]},
    }


def _orders(found: dict) -> str:
    return f"all {found['orders']:,} orders" if found["every"] else f"{found['orders']:,} random orders"


def order_checks(result: dict) -> list[dict]:
    """What few orders cannot show."""
    count, every = result["orders"]["count"], result["orders"]["every"]
    if (
        every
        and count <= 40
        and result["interval"] is None
        and result["statistic"] is not None
        and "pairs" not in result
    ):
        text = f"There are only {count:,} orders, so the p-value cannot fall below 5% and there is no range."
        return [stats._check("few orders", False, text)]
    return []


def spread_checks(data: dict[str, np.ndarray]) -> list[dict]:
    """Shuffling takes the groups for alike in all but their name. In small groups of different spread the smaller group
    with the larger spread then gives false alarms: 17 of 100 with 8 and 5 skewed values, one three times as wide."""
    spreads = {g: float(v.std(ddof=1)) for g, v in data.items()}
    low, high = min(spreads.values()), max(spreads.values())
    if min(len(v) for v in data.values()) >= 15 or high < 2 * low or high == 0:
        return []
    text = (
        "The groups are few and spread very differently (standard deviation "
        f"{' and '.join(f'{stats.show(v)} in {g}' for g, v in spreads.items() if v in (low, high))}). Shuffling takes them for "
        "alike, so a small p-value can come from the spread and not from the average. Take more rows, or look at the values."
    )
    return [stats._check("different spread", False, text)]
