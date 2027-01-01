"""Does a number rise or fall over time? Mann and Kendall's test with Sen's slope, repaired for periods that are like the
ones before them. A season is taken out first, from two full rounds on."""

from __future__ import annotations

import math

import numpy as np
import scipy

from . import counted, stats
from .portable import PipelineError
from .project import Store
from .testlog import logged, record

ALPHA = round(1 - stats.LEVEL, 6)
MOST = 3_000  # periods: every pair of them is looked at
FEWEST = 8


@logged
def time_trend(
    store: Store,
    table: str,
    value: str,
    time: str,
    *,
    every: str | None = None,
    combine: str | None = "mean",
    gaps: str = "missing",
    group: str | None = None,
    series: str | None = None,
    where: str | None = None,
    family: str = "",
) -> dict:
    """Does a number rise or fall over time, more than chance gives? The rows are put together for each period, as in
    `time_pattern`, which describes the same periods."""
    from .forecasting import pattern_of

    if group and series is None:
        raise PipelineError(f"Choose one series of {group}. Together they would hide each other's trend.")
    found = pattern_of(
        store,
        table,
        value,
        time,
        group=group,
        series=series,
        every=every,
        combine=combine,
        gaps=gaps,
        where=where,
        most=MOST,
    )
    from .forecasting import _periods_of

    if gaps == "zero" and counted.least(store) and any("are left out." in note for note in found["notes"]):
        raise PipelineError(
            f"Some periods hold fewer than {counted.least(store)} people and are not shown, so they can't count as zero. Leave gaps "
            "out, or choose a longer period.",
            "not_sent",
        )
    y = np.array([np.nan if p["value"] is None else p["value"] for p in found["points"]], dtype=float)
    known = np.isfinite(y)
    if known.sum() < FEWEST:
        raise PipelineError(f"{known.sum()} periods with a value are too few to see a trend.", "too_few")
    if np.ptp(y[known]) == 0:
        raise PipelineError(f"{found['measure']} is the same in every period, so there is no trend to test.")
    season = found["season"] if len(y) >= 2 * found["season"] else 1
    try:
        got = of_periods(y, season)
    except ValueError:
        season, got = 1, of_periods(y, 1)
    p, slope, (low, high) = got["p"], got["slope"], got["interval"]
    # Most pairs of periods can be equal, such as months without a case. The middle slope is then 0, whatever the others do.
    # With a season the middle of the slopes inside it says so: taking it out leaves small steps between other periods.
    level = got["first"] == 0 or (slope == 0 and p < ALPHA)
    one, many = found["every"], _periods_of(found["every"])
    what, span = found["measure"], len(y) - 1
    checks = [
        stats._check("periods", "too low" not in note and "early" not in note, note)
        for note in found["notes"]
        if "full seasons" not in note
    ]
    if found["longer"]:
        text = "Most periods have no value. Choose a longer one, or the trend rests on a few of them."
        checks.append(stats._check("periods without a value", False, text))
    carry = got["carry"]
    if carry > 0.6:
        text = (
            f"Each period is much like the one before it ({carry:.2f} on a scale from 0 to 1). So the {len(y):,} periods say about as "
            f"much as {max(got['free'] + 2, 3):.0f} separate ones, and a slow swing can look like a trend."
            + (
                " With so few periods, about one series in ten without a trend seems to have one."
                if known.sum() < 30
                else ""
            )
        )
        checks.append(stats._check("neighbours that are alike", False, text))
    else:
        text = f"How much each period is like the one before it is allowed for ({carry:.2f} on a scale from 0 to 1)."
        checks.append(stats._check("neighbours that are alike", True, text))
    if got["further"] > 0.25:
        text = (
            "Periods are also like the one two before them, more than their neighbours explain. The p-value doesn't allow for that, "
            "so it can be much too small."
        )
        checks.append(stats._check("alike over two periods", False, text))
    if season > 1:
        text = f"The season of {season} {many} was taken out first, so a high or low season at either end doesn't count as a trend."
        checks.append(stats._check("season", True, text))
    elif found["season"] > 1:
        text = f"Less than two full seasons of {found['season']} {many}, so a season could pass for a trend."
        if len(y) >= 2 * found["season"]:
            text = (
                f"Some parts of the season of {found['season']} {many} have no value, so the season could not be taken out and "
                "could pass for a trend."
            )
        checks.append(stats._check("season", False, text))
    if known.sum() < 20:
        text = f"{known.sum()} periods are few, so only a strong trend can be seen."
        checks.append(stats._check("number of periods", False, text))
    n = {
        "supplied": len(y),
        "used": int(known.sum()),
        "excluded": int((~known).sum()),
        "missing_by_column": {value: int((~known).sum())} if not known.all() else {},
        "not_chosen": 0,
    }
    scope = found["scope"]
    rows = scope["note"]
    scope["note"] = f"{rows}, put together to {len(y):,} {many}"
    if n["excluded"]:
        scope["note"] += f", {n['used']:,} of them with a value"
    say, clear = stats.show, p < ALPHA
    way = "rises" if got["s"] > 0 else "falls"
    per = one if one not in ("number", "weekday") else "step" if one == "number" else "weekday"
    if per[:1].isdigit():
        per = f"period of {per}"
    sentence = (
        (f"{what} {way} over time" if clear else f"No clear trend of {what} over time")
        + f": about {say(abs(slope))} {'more' if slope >= 0 else 'less'} per {per} "
        f"({stats.ranged(low, high, slope, 'less', 'more')}, {stats._p_text(p)}). Over all {len(y):,} {many} that adds up to "
        f"{'+' if slope >= 0 else '-'}{say(abs(slope * span))}."
    )
    if level:
        ways = "up more often than down" if got["s"] > 0 else "down more often than up"
        none = "No usual step can be given, because most pairs of periods have the same value."
        sentence = f"No clear trend of {what} over time ({stats._p_text(p)}). {none}"
    if level and clear:
        sentence = (
            f"{what} {way} over time ({stats._p_text(p)}): from one of the {len(y):,} periods to a later one it goes {ways}. "
            f"{none}"
        )
    if not clear:
        sentence += " This could be chance."
    result = {
        "question": f"Does {what} rise or fall over time?",
        "method": "Mann-Kendall test with Sen's slope, repaired for neighbours that are alike"
        + (", after the season was taken out" if season > 1 else ""),
        "estimand": f"Change of {what} per {per}: the middle of the slopes between all pairs of periods",
        "estimate": None if level else slope,
        "interval": None if level else [low, high],
        "null_value": 0.0,
        "statistic": got["statistic"],
        "df": got["free"],
        "p": p,
        "effect": {"name": "Kendall's tau (-1 to 1)", "value": got["tau"], "interval": None},
        "every": found["every"],
        "season": season,
        "carry": carry,
        "total_change": None if level else slope * span,
        "n": n,
        "scope": scope,
        "checks": checks,
        "points": [
            {**{k: p_[k] for k in ("time", "value")}, "line": float(got["start"] + slope * i)}
            for i, p_ in enumerate(found["points"])
        ],
        "sentence": sentence,
        "code": _code(store, table, value, time, found, group, series, gaps, where, season),
    }
    if counted.least(store) is not None:
        result.pop("points")
    # Rows of the table and not periods are what the rest of the app calls rows.
    variables = {
        "value": value,
        "time": time,
        "group": group,
        "series": series,
        "every": found["every"],
        "combine": combine,
        "where": where,
    }
    result = record(store, table, result, variables, family)
    # What this test uses are periods, not rows of the table.
    scope["note"] = scope["note"].replace(f"; {n['used']:,} rows used", "")
    return result


def of_periods(y: np.ndarray, season: int = 1) -> dict:
    """The test on one value for each period, in which gaps are NaN.

    Kendall's S has the variance that it has when neighbours are alike by an autoregression of the first order (Hamed and
    Rao, 1998, for that one lag). How much they are alike comes from the ranks of what the line leaves, with the usual
    correction for short series. A t distribution with as many degrees of freedom as separate periods would give replaces
    the normal one: made-up series without a trend then give a false alarm in 2 to 9% of cases, from 12 periods on, and
    without these two steps in up to 22%."""
    n = len(y)
    t = np.flatnonzero(np.isfinite(y))
    v = y[t].astype(float)
    i, j = np.triu_indices(len(t), 1)
    apart = t[j] - t[i]
    used, first = 0, None
    if season > 1:
        same = apart % season == 0
        if not same.any() or len(np.unique(t % season)) < season:
            raise ValueError("a place in the season has no value")
        first = float(np.median(((v[j] - v[i]) / apart)[same]))
        left = v - first * t
        effect = np.array([left[t % season == k].mean() for k in range(season)])
        v = v - (effect - effect.mean())[t % season]
        used = season - 1
    m = len(t)
    gaps = v[j] - v[i]
    scale = max(float(np.abs(v).max()), 1e-300)
    gaps[np.abs(gaps) < 1e-12 * scale] = 0.0
    slopes = np.sort(gaps / apart)
    slope = float(np.median(slopes))
    s = float(np.sign(gaps).sum())
    ranks = scipy.stats.rankdata(np.round(v - slope * t, 12))
    ranks -= ranks.mean()
    whole = float(ranks @ ranks)
    beside = np.flatnonzero(np.diff(t) == 1)
    carry = 0.0
    if whole > 0 and len(beside):
        carry = max(0.0, float(ranks[beside + 1] @ ranks[beside]) / whole * (m - 1) / len(beside))
    # How much is left between a period and the one two before, beyond what goes through the one between.
    two = np.flatnonzero((t[2:] - t[:-2]) == 2)
    further = 0.0
    if whole > 0 and len(two) and carry < 0.99:
        second = float(ranks[two + 2] @ ranks[two]) / whole * (m - 1) / len(two)
        beyond = (second - carry**2) / (1 - carry**2)
        further = beyond if beyond > 2 / math.sqrt(m) else 0.0
    carry = min(0.98, carry + (1 + 4 * carry) / m)
    where = scipy.stats.rankdata(t) * 2 - m - 1.0
    # w' R w with R = carry ** |lag|, in one pass over the periods
    total, run, last = float(where @ where), 0.0, t[0]
    for w, at in zip(where, t, strict=True):
        run *= carry ** float(at - last)
        total += 2 * w * run
        run += w
        last = at
    ties = np.unique(v, return_counts=True)[1].astype(float)
    plain = (m * (m - 1) * (2 * m + 5) - (ties * (ties - 1) * (2 * ties + 5)).sum()) / 18
    free = max(2.0, (m - 2 - used) * (1 - carry) / (1 + carry))
    error = math.sqrt(plain * total / float(where @ where) * m / max(m - used, 1))
    p = float(2 * scipy.stats.t.sf(abs(s) / error, free)) if s else 1.0
    reach = scipy.stats.t.isf(ALPHA / 2, free) * error
    pairs = len(slopes)
    low = slopes[int(np.clip(math.floor((pairs - reach) / 2), 0, pairs - 1))]
    high = slopes[int(np.clip(math.ceil((pairs + reach) / 2), 0, pairs - 1))]
    from .shares import agree

    tied = pairs - (ties * (ties - 1) / 2).sum()
    return {
        "slope": slope,
        "first": first,
        "interval": agree([low, high], 0.0, p, ALPHA),
        "start": float(np.median(v - slope * t)),
        "statistic": s / error if error else 0.0,  # none when the season alone makes the series
        "free": free,
        "p": p,
        "tau": s / math.sqrt(pairs * tied) if tied else 0.0,
        "carry": carry,
        "further": further,
        "s": s,
        "plain_error": math.sqrt(plain),
        "periods": n,
    }


def _code(store, table, value, time, found, group, series, gaps, where, season: int) -> str:
    given = {
        "group": group,
        "series": series,
        "every": found["every"],
        "combine": found["combine"],
        "gaps": gaps,
        "where": where,
    }
    said = "".join(f", {k}={v!r}" for k, v in given.items() if v is not None)
    return (
        "import lowcodeml\nimport numpy as np\nfrom lowcodeml import over_time\n\n"
        "# Run this in the folder that holds the project.\n"
        f"project = lowcodeml.open({store.path.name!r})\n"
        f"periods = project.time_pattern({table!r}, {value!r}, {time!r}{said})\n"
        "y = np.array([np.nan if p['value'] is None else p['value'] for p in periods['points']])\n"
        f"print(over_time.of_periods(y, season={season}))\n"
    )


__all__ = ["of_periods", "time_trend"]
