"""The numbers behind tests of shares: ranges that come from the same comparison as the p-value, so they do not
contradict it, and ranges for the strength of a link and for the share of variation.

`stats.py` puts them into words. Everything here takes plain counts and gives plain numbers.
"""

from __future__ import annotations

import math
from collections.abc import Callable

import numpy as np
import scipy  # its parts load when they are first used

SHUFFLED_TABLES = 9_999
FEW_CHANGED = 25  # below this many changed pairs the exact test of McNemar is used


def _range(estimate: float, away: Callable[[float], float], alpha: float) -> list[float]:
    """All differences from -1 to 1 that lie less than the usual number of errors `away` from what was seen."""
    limit = float(scipy.stats.norm.isf(alpha / 2))
    ends = []
    for edge in (-1.0, 1.0):
        if abs(estimate - edge) < 1e-12:
            ends.append(edge)
            continue
        inside = edge * (1 - 1e-10)
        beyond = abs(away(inside)) > limit
        ends.append(
            float(scipy.optimize.brentq(lambda d: abs(away(d)) - limit, estimate, inside)) if beyond else edge
        )
    return ends


def difference(x1: int, n1: int, x2: int, n2: int, alpha: float) -> list[float]:
    """The range of the first share minus the second, in different people (Mee's score range). It leaves out zero
    exactly when the chi-squared test without a correction gives p < alpha."""
    p1, p2, n = x1 / n1, x2 / n2, n1 + n2

    def away(d: float) -> float:
        # The two shares that fit the counts best when they differ by d: the root of a cubic equation.
        a = n
        b = -(n1 + n2 + x1 + x2 + d * (2 * n1 + n2))
        c = n1 * d * d + d * (2 * x1 + n1 + n2) + x1 + x2
        e = -x1 * d * (1 + d)
        v = b**3 / (27 * a**3) - b * c / (6 * a * a) + e / (2 * a)
        u = math.copysign(math.sqrt(max(b * b / (9 * a * a) - c / (3 * a), 0.0)), v or 1.0)
        turn = (math.pi + math.acos(max(-1.0, min(1.0, v / u**3)))) / 3 if u else 0.0
        q1 = min(max(2 * u * math.cos(turn) - b / (3 * a), 0.0, d), 1.0, 1.0 + d)
        q2 = q1 - d
        spread = q1 * (1 - q1) / n1 + q2 * (1 - q2) / n2
        return _errors(p1 - p2 - d, spread)

    return _range(p1 - p2, away, alpha)


def paired_difference(gained: int, lost: int, n: int, alpha: float) -> list[float]:
    """The range of the difference between two shares of the same `n` people (Tango's score range). `gained` people
    changed to yes and `lost` to no. It leaves out zero exactly when McNemar's test without a correction gives
    p < alpha."""

    def away(d: float) -> float:
        # The share of people who would change to no, where the difference is d and all else fits the counts best.
        b, c = (2 * n - gained + lost) * d - gained - lost, -lost * d * (1 - d)
        q = (math.sqrt(max(b * b - 8 * n * c, 0.0)) - b) / (4 * n)
        return _errors(gained - lost - n * d, n * (2 * q + d * (1 - d)))

    return _range((gained - lost) / n, away, alpha)


def one_share(x: int, n: int, expected: float | None, alpha: float) -> dict:
    """A share with Wilson's range, and the exact binomial test against the share that was expected."""
    found = scipy.stats.binomtest(int(x), int(n), 0.5 if expected is None else expected)
    interval = found.proportion_ci(1 - alpha, method="wilson")
    p = None if expected is None else float(found.pvalue)
    return {"estimate": x / n, "interval": agree([interval.low, interval.high], expected, p, alpha), "p": p}


def twice(gained: int, lost: int, n: int, alpha: float, tests: int = 1) -> dict:
    """McNemar's test: did more people change to yes than to no? Exact below 25 changed pairs. With several `tests`,
    both the p-value and the range allow for all of them (Bonferroni)."""
    changed = gained + lost
    exact = changed < FEW_CHANGED
    if exact:
        statistic = None
        p = float(scipy.stats.binomtest(gained, changed).pvalue) if changed else 1.0
    else:
        statistic = (gained - lost) ** 2 / changed
        p = float(scipy.stats.chi2.sf(statistic, 1))
    p = min(1.0, p * tests)
    interval = paired_difference(gained, lost, n, alpha / tests)
    return {
        "estimate": (gained - lost) / n,
        "interval": agree(interval, 0.0, p, alpha),
        "p": p,
        "statistic": statistic,
        "exact": exact,
    }


def agree(interval: list[float], null: float | None, p: float | None, alpha: float) -> list[float]:
    """An exact p-value differs a little from that of the range, so in small samples one could call `null` unusual and
    the other not. The test decides: the range reaches up to `null`, or stops just short of it."""
    low, high = (float(v) for v in interval)
    if null is None or p is None:
        return [low, high]
    if p >= alpha:
        return [min(low, null), max(high, null)]
    if low <= null <= high:
        above = null - low < high - null  # the nearer end moves
        return [math.nextafter(null, 2), high] if above else [low, math.nextafter(null, -2)]
    return [low, high]


def _errors(gap: float, spread: float) -> float:
    if abs(gap) < 1e-15:
        return 0.0
    return gap / math.sqrt(spread) if spread > 1e-300 else math.copysign(math.inf, gap)


# ---- ranges for the size of an effect


def _unlikely_beyond(x: float, below: Callable[[float, float], float], alpha: float) -> tuple[float, float]:
    """All true sizes with which the statistic `x` would not be unusual (Kent and Hainsworth, 1995). `below(x, size)`
    is the chance of a smaller statistic. Unusual means far from the true size, measured on square roots, so zero is
    left out exactly when the usual test gives p < alpha."""
    seen = math.sqrt(max(x, 0.0))

    def more(root: float) -> float:
        reach = abs(seen - root)
        start = max(0.0, root - reach)
        nearer = below((root + reach) ** 2, root**2) - (below(start**2, root**2) if start else 0.0)
        return nearer - (1 - alpha)

    low = 0.0 if more(0.0) <= 0 else float(scipy.optimize.brentq(more, 0.0, seen))
    top = seen + 3
    while more(top) < 0:
        top *= 1.5
        if top > 1e4:  # with very few rows no size is too large
            return low**2, math.inf
    return low**2, float(scipy.optimize.brentq(more, seen, top)) ** 2


def strength_range(chi2: float, observed: np.ndarray, alpha: float) -> list[float]:
    """The range of Cramér's V of a table of counts. It begins at zero exactly when the chi-squared test gives
    p >= alpha."""
    rows, columns = observed.shape
    df = (rows - 1) * (columns - 1)

    def below(x: float, size: float) -> float:
        return float(scipy.stats.ncx2.cdf(x, df, size) if size else scipy.stats.chi2.cdf(x, df))

    most = observed.sum() * (min(rows, columns) - 1)
    return [min(1.0, math.sqrt(size / most)) for size in _unlikely_beyond(chi2, below, alpha)]


def _noncentral_f(f: float, df1: float, df2: float, size: float) -> float:
    """The chance of a smaller F with this noncentrality. SciPy gives no number for some small degrees of freedom."""
    if not size:
        return float(scipy.stats.f.cdf(f, df1, df2))
    middle = size / 2
    reach = 12 * math.sqrt(middle) + 40
    steps = np.arange(max(0, math.floor(middle - reach)), math.ceil(middle + reach) + 1)
    weights = np.exp(steps * math.log(middle) - middle - scipy.special.gammaln(steps + 1))
    share = df1 * f / (df1 * f + df2)
    return float(weights @ scipy.special.betainc(df1 / 2 + steps, df2 / 2, share))


def variation_range(groups: list[np.ndarray], p: float, alpha: float) -> list[float]:
    """The range of the share of variation that lies between groups. The groups may differ in spread (the F statistic
    of Brown and Forsythe, with both degrees of freedom of Mehrotra). `p` is that of Welch's test, which weighs the groups in another
    way, so the lower end follows it where the two do not agree."""
    n = np.array([len(g) for g in groups], dtype=float)
    means, spread = np.array([g.mean() for g in groups]), np.array([g.var(ddof=1) for g in groups])
    total = n.sum()
    parts = (1 - n / total) * spread
    noise = float(parts.sum())
    between = float((n * (means - (n * means).sum() / total) ** 2).sum())
    df1 = noise**2 / float(
        (spread**2).sum() + ((n * spread).sum() / total) ** 2 - 2 * (n * spread**2).sum() / total
    )
    df2 = noise**2 / float((parts**2 / (n - 1)).sum())
    inside = float(((n - 1) * spread).sum()) * total / (total - len(groups))

    def below(x: float, size: float) -> float:
        return _noncentral_f(x / df1, df1, df2, size)

    ends = (size / df1 * noise for size in _unlikely_beyond(between / noise * df1, below, alpha))
    return agree([end / (end + inside) if end < math.inf else 1.0 for end in ends], 0.0, p, alpha)


def paired_size_range(t: float, n: int, alpha: float) -> list[float]:
    """The range of an average difference in units of its spread (Cohen's dz), from the noncentral t distribution. It
    leaves out zero exactly when the paired t-test gives p < alpha."""

    def shift(share: float) -> float:
        def more(size: float) -> float:
            return float(scipy.stats.nct.cdf(t, n - 1, size) if size else scipy.stats.t.cdf(t, n - 1)) - share

        reach = 5.0
        while more(t - reach) < 0 or more(t + reach) > 0:
            reach *= 1.5
        return float(scipy.optimize.brentq(more, t - reach, t + reach))

    return [shift(1 - alpha / 2) / math.sqrt(n), shift(alpha / 2) / math.sqrt(n)]


# ---- exact tests of two sets of labels


def shuffled_tables(observed: np.ndarray, count: int = SHUFFLED_TABLES) -> float:
    """The p-value of Fisher's exact test (Freeman and Halton) for a table of any size: how often a table with the same
    totals, drawn by chance, is as unlikely as this one or more."""
    observed = np.asarray(observed, dtype=np.int64)
    law, rng = scipy.stats.random_table(observed.sum(1), observed.sum(0)), np.random.default_rng(0)

    def likely(tables: np.ndarray) -> np.ndarray:
        return -scipy.special.gammaln(tables + 1.0).sum(axis=(-2, -1))

    seen, unusual, left = float(likely(observed)), 0, count
    while left:
        now = min(left, 1_000)
        drawn = law.rvs(now, method="patefield", random_state=rng).reshape(now, *observed.shape)
        unusual += int((likely(drawn) <= seen + 1e-7).sum())
        left -= now
    return (unusual + 1) / (count + 1)


def exact_odds(observed: np.ndarray, alpha: float) -> tuple[float, list[float]]:
    """The odds ratio of a table of two by two with its exact range, given the totals (as R's fisher.test)."""
    (a, b), (c, d) = ((int(v) for v in row) for row in observed)
    low, high = max(0, a - d), min(a + b, a + c)
    at = np.arange(low, high + 1)
    base = -sum(scipy.special.gammaln(v + 1.0) for v in (at, a + b - at, a + c - at, d - a + at))

    def law(log_odds: float) -> np.ndarray:
        size = base + at * log_odds
        weights = np.exp(size - size.max())
        return weights / weights.sum()

    def solve(goal: Callable[[float], float]) -> float:
        reach = 5.0
        while goal(-reach) * goal(reach) > 0:
            reach *= 1.5
        return math.exp(scipy.optimize.brentq(goal, -reach, reach, xtol=1e-12))

    value = 0.0 if a == low else math.inf if a == high else solve(lambda t: float(law(t) @ at) - a)
    bottom = 0.0 if a == low else solve(lambda t: float(law(t)[a - low :].sum()) - alpha / 2)
    top = math.inf if a == high else solve(lambda t: float(law(t)[: a - low + 1].sum()) - alpha / 2)
    return value, [bottom, top]
