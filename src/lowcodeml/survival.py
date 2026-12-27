"""How long until something happens, when it has not happened yet for some rows: curves, tests and hazard ratios.

Rows that were only watched for a while count until the end of their time. Leaving them out, or taking that moment
for the real one, would make the time look shorter than it is. Calculations come from statsmodels. The models that
predict are in portable.py; this file answers questions about a table, in the form that stats.py describes.
"""

from __future__ import annotations

import datetime as dt
import math

import numpy as np
import polars as pl
import scipy

from . import codes
from . import data as tables
from . import portable as core
from . import store_files
from .explore import filtered
from .portable import PipelineError
from .project import Store
from .stats import (
    LEVEL,
    _check,
    _code_checks,
    _doubt,
    _finite,
    _load,
    _p_text,
    _repeated_check,
    _rows,
    factor_matrix,
    same_code,
    show,
    usual_reference,
    words,
)
from .testlog import logged, record

MOST_GROUPS = 10
CURVE_POINTS = 300  # steps of a curve that are sent to a chart
FEW = 10  # events in a group below which its curve and the test are rough


def latest_date(store: Store, table: str) -> dt.date | None:
    """The latest date in a table. One that is still to come, such as 9999-12-31, says nothing about when it was made."""
    lf = store_files.scan(tables.view_path(store, table))
    days = [pl.col(c).cast(pl.Date) for c, kind in lf.collect_schema().items() if kind.is_temporal()]
    if not days:
        return None
    here = [day.filter(day <= dt.date.today()).max().alias(f"{i}") for i, day in enumerate(days)]
    return max(filter(None, lf.select(here).collect(engine="streaming").row(0)), default=None)


def two_dates(until: dt.date | None) -> str:
    """How to work out the time from two dates, in words."""
    day = until or "2025-01-01"
    why = (
        f"{day} is the latest date in the table. If the data was taken later, put in that day."
        if until
        else f"Put in the day on which the data was taken in place of {day}."
    )
    return (
        f'days_between(start, if_missing(end, date("{day}"))), with your two columns as start and end. {why} So rows '
        "where it has not happened yet count until that day. For a model, then save the result as a new table."
    )


def _counted_until(store: Store, table: str, time: str, until: dt.date | None) -> list[dict]:
    """What a button needs to change the step that works out the time: its formula, before and after the date."""
    entry = store.table_entry(table)
    step = next((s for s in entry["steps"] if s["op"] == "derive" and s["name"] == time), None)
    if not step or not until or entry["roles"].get(time) == "target":
        return []
    parts = core.around_last_argument(step["formula"], "days_between")
    if not parts or parts[1].startswith("if_missing("):
        return []
    before, end, after = parts
    return [
        {
            "table": table,
            "column": time,
            "until": str(until),
            "before": f'{before}if_missing({end}, date("',
            "after": f'")){after}',
        }
    ]


def check_times(
    df: pl.DataFrame, time: str, column: str, happened: str | None, store: Store, table: str
) -> None:
    """Stop when the time is blank because it has not happened yet. Without these rows, nearly everybody left has had
    it happen, and it seems to come much sooner than it does. `df` still has its blanks."""
    seen = df.filter(pl.col(column).is_not_null())
    values = tables.event_values(seen[column])
    value = happened if happened is not None else tables.likely_event(values)
    if value is None or not seen[time].null_count():
        return
    done = core.happened(seen[column], {"value": _as_value(seen[column], value)}) == 1
    blank = seen[time].is_null().to_numpy()
    open_, closed = blank & ~done, blank & done
    if open_.sum() < 5 or open_.sum() < 0.2 * (~done).sum():
        return
    if (
        closed.sum() * (~done).sum() > 0.25 * open_.sum() * done.sum()
    ):  # blank about as often where it happened
        return
    rows = int(blank.sum())
    where = "all" if rows == open_.sum() else f"{int(open_.sum()):,}"
    until = latest_date(store, table)
    raise PipelineError(
        f"{rows:,} rows have no '{time}', and in {where} of them it has not happened yet. They must count until they "
        f"were last seen. If the time comes from two dates, use {two_dates(until)}",
        "open_times",
        _counted_until(store, table, time, until),
    )


def _as_value(column: pl.Series, happened: str) -> str:
    if column.dtype == pl.Boolean:
        return {"yes": "true", "no": "false"}.get(str(happened).lower(), str(happened))
    return str(happened)


def event_of(
    df: pl.DataFrame, time: str, column: str, happened: str | None, until: dt.date | None = None
) -> tuple[dict, list[str]]:
    """Which value of the event column means that it happened, checked against the times. Also what to know."""
    if not df[time].dtype.is_numeric():
        raise PipelineError(
            f"'{time}' is not numeric. Choose the column with how long each row was watched, such as a number of days. "
            f"With two dates, first make a column: {two_dates(until)}"
        )
    if df.height and df[time].min() < 0:
        rows = int((df[time] < 0).sum())
        raise PipelineError(
            f"'{time}' is below 0 in {rows:,} rows. A time that was watched cannot be negative. Leave these rows out "
            "with a filter step."
        )
    values = tables.event_values(df[column])
    if happened is not None:
        happened = _as_value(df[column], happened)
    if happened is not None and str(happened) not in values:
        raise PipelineError(
            f"'{happened}' is not a value of '{column}'. Values: {', '.join(values[:10])}.", "classes"
        )
    likely = tables.likely_event(values)
    if happened is None and len(values) == 2 and likely is None:
        raise PipelineError(
            f"'{column}' is {values[0]} or {values[1]}. Say which one means that it happened. The other then counts as "
            "not happened yet.",
            "classes",
        )
    if happened is None and len(values) > 2:
        shown = ", ".join(values[:10])
        raise PipelineError(
            f"'{column}' has {len(values)} different values ({shown}). Say which one means that it happened. The others "
            "then count as not happened yet.",
            "classes",
        )
    value = str(happened) if happened is not None else likely or values[-1]
    event, notes = {"column": column, "value": value, "others": [v for v in values if v != value]}, []
    times = df.filter(core.happened(df[column], event) == 1)[time]
    if times.n_unique() < 2:
        raise PipelineError(
            f"'{column}' is {value} in {len(times):,} rows, at {times.n_unique()} different times. That is too little to "
            "learn from. Is another value the one that means it happened?",
            "classes",
        )
    if len(event["others"]) > 1:
        notes.append(
            f"Rows where '{column}' is {', '.join(event['others'][:10])} count as not happened yet at the end of their "
            "time. If one of these makes it impossible, the chances come out too high."
        )
    if len(times) < 50:
        notes.append(f"It happened in only {len(times)} rows, so results are rough.")
    return event, notes


def _load_rows(store, table, time, event, happened, more, where):
    if time == event:
        raise PipelineError("Choose two different columns: one for the time and one for whether it happened.")
    if happened is not None:
        happened = codes.codes_for(codes.codes_of(store, table).get(event), [happened])[0]
    lf, _ = filtered(store, table, where)
    if time in (schema := lf.collect_schema()) and event in schema:
        check_times(lf.select(time, event).collect(), time, event, happened, store, table)
    df, n, checks, scope = _rows(store, table, [time, event, *more], where)
    checks += _repeated_check(store, table, [time, event], where)
    found, notes = event_of(df, time, event, happened, latest_date(store, table))
    checks += [_check("what the event means", False, note) for note in notes]
    length, status = df[time].cast(pl.Float64).to_numpy(), core.happened(df[event], found)
    n["events"] = int(status.sum())
    return df, n, checks, scope, found, length, status


def _shown(df: pl.DataFrame, event: str, found: dict, known: dict[str, dict]) -> str:
    if event in known:
        return codes.name_of(known[event], found["value"])
    return {"true": "yes", "false": "no"}[found["value"]] if df[event].dtype == pl.Boolean else found["value"]


def _curve(name: str | None, time: np.ndarray, status: np.ndarray, ticks: np.ndarray, at: float) -> dict:
    """Kaplan-Meier with 95% ranges on the scale of log(-log), which stay between 0 and 1."""
    from statsmodels.duration.survfunc import SurvfuncRight

    found = SurvfuncRight(time, status)
    moments, share = np.asarray(found.surv_times), np.asarray(found.surv_prob)
    error = np.asarray(found.surv_prob_se)
    keep = np.asarray(found.n_events) > 0
    moments, share, error = moments[keep], share[keep], error[keep]
    with np.errstate(divide="ignore", invalid="ignore"):
        spread = 1.96 * error / np.abs(share * np.log(share))
        low, high = share ** np.exp(spread), share ** np.exp(-spread)
    low, high = np.where(np.isfinite(low), low, share), np.where(np.isfinite(high), high, share)
    with np.errstate(divide="ignore", invalid="ignore"):  # at the start nothing has happened yet
        half = [found.quantile(0.5), *found.quantile_ci(0.5)] if status.any() else [np.inf] * 3
    place = int(np.searchsorted(moments, at, side="right")) - 1
    watched = at <= time.max()
    row = [share[place], low[place], high[place]] if place >= 0 else [1.0, 1.0, 1.0]
    if len(moments) > CURVE_POINTS:
        some = np.unique(np.linspace(0, len(moments) - 1, CURVE_POINTS).astype(int))
        moments, share, low, high = moments[some], share[some], low[some], high[some]
    return {
        "group": name,
        "rows": len(time),
        "events": int(status.sum()),
        "median": _finite(half[0]),
        "median_interval": [_finite(half[1]), _finite(half[2])],
        "at": {"time": at, **dict(zip(("share", "low", "high"), map(float, row), strict=True))}
        if watched
        else None,
        "until": float(time.max()),
        "times": moments.tolist(),
        "share": share.tolist(),
        "low": low.tolist(),
        "high": high.tolist(),
        "watched": [int((time >= t).sum()) for t in ticks],
    }


def _ticks(longest: float) -> np.ndarray:
    """Five or six round moments for the counts of rows that are still being watched."""
    step = longest / 5
    size = 10.0 ** math.floor(math.log10(step)) if step > 0 else 1.0
    step = next(m * size for m in (1, 2, 2.5, 5, 10) if m * size >= step * 0.8)
    return np.arange(0, longest + step / 1000, step)


def _by_group(column: pl.Series) -> tuple[pl.Series, str | None]:
    """The group of each row. A number with many values is cut in the middle."""
    if column.dtype.is_numeric() and column.n_unique() > MOST_GROUPS:
        middle = float(column.median())
        low, high = f"up to {show(middle)}", f"over {show(middle)}"
        if (column > middle).any():
            cut = pl.Series(column.name, np.where((column <= middle).to_numpy(), low, high))
            return cut, f"{column.name} was cut in the middle, at {show(middle)}."
    return words(column), None


@logged
def survival_curves(
    store: Store,
    table: str,
    time: str,
    event: str,
    *,
    happened: str | None = None,
    group: str | None = None,
    groups: list[str] | None = None,
    within: str | list[str] | None = None,
    at: float | None = None,
    where: str | None = None,
    family: str = "",
) -> dict:
    """The share of rows for which it has not happened yet, over time (Kaplan-Meier), with 95% ranges.

    `time` says how long each row was watched and `event` whether it had happened by then; `happened` names the value
    that means yes. With `group`, the groups are compared: the log-rank test, and for two groups the hazard ratio.
    `within` compares only rows of the same kind, such as the same study, or the same in each of several columns. `at` is a moment to read off.
    """
    apart = core.as_names(within)
    more = [*([group] if group else []), *apart]
    if len({time, event, *more}) < 2 + len(more):
        raise PipelineError("Choose a different column for the time, the event and the groups.")
    if apart and not group:
        raise PipelineError("Comparing within another column needs groups to compare.")
    known = codes.codes_of(store, table)
    df, n, checks, scope, found, length, status = _load_rows(store, table, time, event, happened, more, where)
    ticks, shown = _ticks(float(length.max())), _shown(df, event, found, known)
    if at is None:
        at = float(f"{np.median(length[status == 1]):.2g}")
    elif not 0 < at <= length.max():
        raise PipelineError(f"Choose a moment above 0 and up to {show(float(length.max()))}.")
    base = {
        "method": "Kaplan-Meier curve with Greenwood's errors, 95% ranges by log(-log)",
        "happened": shown,
        "moments": ticks.tolist(),
        "scope": scope,
        "n": n,
        "checks": checks,
        "statistic": None,
        "df": None,
    }
    variables = {
        "time": time,
        "event": f"{event} = {shown}",
        "group": group,
        "within": ", ".join(apart),
        "where": where,
    }
    if not group:
        one = _curve(None, length, status, ticks, at)
        result = base | {
            "question": f"How long until {event} is {shown}?",
            "estimand": f"The time by which it has happened for half of the rows, in the unit of {time}",
            "estimate": one["median"],
            "interval": one["median_interval"] if None not in one["median_interval"] else None,
            "p": None,
            "curves": [one],
            "sentence": f"{_median_words(one, time)} {_at_words(one, at)}",
            "code": _curve_code(store, table, time, event, found["value"], None, None, [], where),
        }
        return record(store, table, result, variables, family)

    side, cut = _by_group(df[group])
    names = (
        [str(g) for g in codes.codes_for(known.get(group), groups)]
        if groups
        else sorted(side.unique().to_list())
    )
    counts = dict(side.value_counts().iter_rows())
    if absent := [g for g in names if g not in counts]:
        raise PipelineError(f"'{group}' has no value {', '.join(absent)} in these rows.")
    if len(names) > MOST_GROUPS:
        raise PipelineError(f"'{group}' has {len(names)} values. Choose at most {MOST_GROUPS} groups.")
    if len(names) < 2:
        raise PipelineError(f"'{group}' has only one value, so there is nothing to compare.")
    keep = side.is_in(names).to_numpy()
    n["not_chosen"], n["used"] = n["not_chosen"] + int((~keep).sum()), int(keep.sum())
    side, length, status = side.to_numpy()[keep], length[keep], status[keep]
    n["events"] = int(status.sum())
    strata = core.alike(df, apart).to_numpy()[keep] if apart else None
    if len(names) == 2:  # the second one is compared with the first
        first = usual_reference(sorted(names, key=lambda g: -counts[g])) if cut is None else names[-1]
        names = [first, *(g for g in names if g != first)]
    else:
        names.sort(key=_in_order)
    said = names if cut else codes.say(known, group, names)
    curves = [
        _curve(s, length[side == g], status[side == g], ticks, at) for g, s in zip(names, said, strict=True)
    ]
    if few := [f"{c['group']} ({c['events']})" for c in curves if c["events"] < FEW]:
        text = f"It happened to few rows in {', '.join(few)}, so this is rough."
        checks.append(_check("events per group", False, text))
    chi2, p = _log_rank(length, status, side, strata)
    result = base | {
        "question": f"Is there a difference in how long it takes until {event} is {shown}, by {group}?",
        "method": base["method"]
        + ". Log-rank test"
        + (f" within {', '.join(apart)}" if apart else "")
        + (", hazard ratio from a Cox model" if len(names) == 2 else ""),
        "estimand": "Hazard ratio: how many times as often it happens at any moment"
        if len(names) == 2
        else "Whether the curves of the groups are the same",
        "estimate": None,
        "interval": None,
        "statistic": chi2,
        "df": len(names) - 1,
        "p": p,
        "curves": curves,
        "code": _curve_code(store, table, time, event, found["value"], group, names, apart, where, cut),
    }
    called = [g if cut or not _bare(g) else f"{group} {g}" for g in said]
    halves = [_half(c) for c in curves]
    if len(names) == 2:
        fit = _cox(length, status, (side == names[1]).astype(float)[:, None], strata, [said[1]])
        term = fit["terms"][0]
        ratio, (low, high) = term["hazard_ratio"], term["hazard_interval"]
        result |= {"estimate": ratio, "interval": [low, high]}
        checks += fit["checks"]
        said = (
            f"At any moment it happens {ratio:.3g} times as often for {called[1]} as for {called[0]} (95% range "
            f"{low:.3g} to {high:.3g}; {_p_text(p)}). It has happened for half of the rows {halves[1]} for {called[1]} "
            f"and {halves[0]} for {called[0]}."
        )
        result["sentence"] = said + _doubt([low, high], p, 1.0)
    else:
        apart = (
            "The groups differ"
            if p is not None and p < 1 - LEVEL
            else "No clear difference between the groups"
        )
        told = ", ".join(f"{h} for {g}" for h, g in list(zip(halves, called, strict=True))[:6])
        result["sentence"] = f"{apart} ({_p_text(p)}). It has happened for half of the rows {told}."
    if cut:
        result["sentence"] += f" {cut}"
    return record(store, table, result, variables, family)


def _bare(group: str) -> bool:
    """Whether a group is only a number or yes or no, which says nothing without the name of its column."""
    return group in ("yes", "no") or _in_order(group)[0] == 0


def _in_order(group: str) -> tuple:
    """Numbers by size, then words by the alphabet."""
    try:
        return 0, float(group), group
    except ValueError:
        return 1, 0.0, group


def _half(one: dict) -> str:
    return "not by the end" if one["median"] is None else f"by {show(one['median'])}"


def _median_words(one: dict, time: str) -> str:
    low, high = one["median_interval"]
    if one["median"] is None:
        return (
            f"It has not happened for half of the rows by the end, at {time} {show(one['until'])}: for "
            f"{one['share'][-1]:.0%} it had not."
        )
    ends = f"{show(low)} to {show(high)}" if None not in (low, high) else f"from {show(low)}" if low else None
    return f"It has happened for half of the rows by {time} {show(one['median'])}" + (
        f" (95% range {ends})." if ends else "."
    )


def _at_words(one: dict, at: float) -> str:
    if one["at"] is None:
        return ""
    share, low, high = (1 - one["at"][k] for k in ("share", "high", "low"))
    return f"By {show(at)} it had happened for {share:.0%} ({low:.0%} to {high:.0%})."


def _log_rank(time, status, side, strata) -> tuple[float | None, float | None]:
    from statsmodels.duration.survfunc import survdiff

    try:
        chi2, _ = survdiff(time, status, side, strata=strata)
    except np.linalg.LinAlgError:
        return None, None
    return _finite(chi2), _finite(
        scipy.stats.chi2.sf(chi2, len(np.unique(side)) - 1)
    )  # survdiff rounds a tiny p to 0


def _cox(time, status, x, strata, terms: list[str]) -> dict:
    """Hazard ratios, and for each term whether its effect stays the same over time."""
    from statsmodels.duration.hazard_regression import PHReg

    scale = np.where(x.std(axis=0) > 0, x.std(axis=0), 1.0)
    codes = None if strata is None else np.unique(strata, return_inverse=True)[1]
    message = "A factor tells almost alone when it happens, so its effect cannot be estimated. Remove or regroup it."
    try:
        fit = PHReg(time, x / scale, status=status, strata=codes, ties="efron").fit(disp=0)
        size = np.asarray(fit.params)
        error = np.asarray(fit.bse)
    except np.linalg.LinAlgError as problem:
        raise PipelineError(message, "separation") from problem
    if not np.isfinite(error).all() or np.abs(size).max(initial=0) > 15 or error.max(initial=0) > 50:
        raise PipelineError(message, "separation")
    bounds, rows = np.asarray(fit.conf_int()), []
    for i, term in enumerate(terms):
        low, high = (bounds[i] / scale[i]).tolist()
        estimate = float(size[i] / scale[i])
        rows.append(
            {
                "term": term,
                "estimate": estimate,
                "se": float(error[i] / scale[i]),
                "interval": [low, high],
                "p": _finite(fit.pvalues[i]),
                "hazard_ratio": math.exp(estimate),
                "hazard_interval": [math.exp(min(low, 700)), math.exp(min(high, 700))],
            }
        )
    steady = _steady(time, status, np.asarray(fit.schoenfeld_residuals), np.asarray(fit.cov_params()))
    steady = _for_all(steady)
    changing = [t for t, p in zip(terms, steady, strict=True) if p is not None and p < 1 - LEVEL]
    lowest = min((p for p in steady if p is not None), default=None)
    text = (
        f"The effect of {', '.join(changing)} changes over time (smallest {_p_text(lowest)}), so its hazard ratio is an "
        "average over the whole time. Look at the curves too."
        if changing
        else "No sign that an effect changes over time"
        + (f" ({_p_text(lowest)})." if lowest is not None else ".")
    )
    return {
        "fit": fit,
        "terms": rows,
        "steady": steady,
        "checks": [_check("same effect all the time", not changing, text)],
    }


def _for_all(found: list[float | None]) -> list[float | None]:
    """The p-values adjusted for how many there are (Holm). Among ten factors one is below 5% by chance alone."""
    from statsmodels.stats.multitest import multipletests

    at = [i for i, p in enumerate(found) if p is not None]
    out = list(found)
    if at:
        for i, p in zip(at, multipletests([found[i] for i in at], method="holm")[1], strict=True):
            out[i] = float(p)
    return out


def _steady(time, status, residuals: np.ndarray, covariance: np.ndarray) -> list[float | None]:
    """Whether an effect stays the same over time: the test of Grambsch and Therneau, on the order of the events."""
    rows = np.flatnonzero((status == 1) & np.isfinite(residuals).all(axis=1))
    if len(rows) < 3:
        return [None] * residuals.shape[1]
    scaled = len(rows) * residuals[rows] @ covariance
    order = scipy.stats.rankdata(time[rows])
    order = order - order.mean()
    spread = len(rows) * np.diag(covariance) * (order**2).sum()
    if (spread <= 0).any():
        return [None] * residuals.shape[1]
    return [_finite(p) for p in scipy.stats.chi2.sf((order @ scaled) ** 2 / spread, 1)]


@logged
def survival_factors(
    store: Store,
    table: str,
    time: str,
    event: str,
    factors: list[str],
    *,
    happened: str | None = None,
    within: str | list[str] | None = None,
    references: dict[str, str] | None = None,
    where: str | None = None,
    family: str = "",
) -> dict:
    """How much sooner or later it happens with each factor, the others held equal: hazard ratios from a Cox model.

    A ratio of 2 means twice as often at any moment, 0.5 half as often. `within` lets each group of a column have its
    own curve and compares rows only inside it. `references` names the label that others are compared with.
    """
    apart = core.as_names(within)
    chosen = [time, event, *factors, *apart]
    if not factors or len(set(chosen)) < len(chosen):
        raise PipelineError(
            "Choose at least one factor, and a different column for each part of the question."
        )
    known = codes.codes_of(store, table)
    df, n, checks, scope, found, length, status = _load_rows(
        store, table, time, event, happened, [*factors, *apart], where
    )
    shown = _shown(df, event, found, known)
    checks += _code_checks(df, factors)
    terms, x, compared = factor_matrix(df, factors, references, known)
    if np.linalg.matrix_rank(np.column_stack([np.ones(len(x)), x])) <= x.shape[1]:
        raise PipelineError(
            "Some factors repeat each other exactly or have one value, so their effects cannot be separated. Remove one.",
            "collinear",
        )
    each = n["events"] / x.shape[1]
    checks.append(
        _check("events per factor", each >= 10, f"{each:.0f} events per term; 10 or more is usual.")
    )
    fit = _cox(length, status, x, core.alike(df, apart).to_numpy() if apart else None, terms)
    result = {
        "question": f"What goes with {event} = {shown} happening sooner, holding the others equal?",
        "method": "Cox proportional hazards model, ties by Efron"
        + (f", stratified by {', '.join(apart)}" if apart else ""),
        "estimand": "Hazard ratio: how many times as often it happens at any moment, per unit of each factor",
        "happened": shown,
        "estimate": None,
        "interval": None,
        "p": None,
        "terms": fit["terms"],
        "references": codes.say_labels(known, compared),
        "n": n,
        "scope": scope,
        "checks": [*checks, *fit["checks"]],
        "sentence": _factor_words(fit["terms"], codes.say_labels(known, compared)),
        "code": _factor_code(
            store, table, df.schema, time, event, found["value"], factors, apart, where, compared
        ),
    }
    variables = {
        "time": time,
        "event": f"{event} = {shown}",
        "factors": factors,
        "within": ", ".join(apart),
        "where": where,
    }
    return record(store, table, result, variables, family)


def _factor_words(terms: list[dict], compared: dict[str, str]) -> str:
    def named(which) -> str:
        found = [t["term"] for t in terms if which(*t["hazard_interval"])]
        return ", ".join(found[:8]) + (f" and {len(found) - 8} more" if len(found) > 8 else "")

    sooner, later = named(lambda low, high: low > 1), named(lambda low, high: high < 1)
    said = [f"It happens sooner with more of, or with: {sooner}."] if sooner else []
    said += [f"It happens later with more of, or with: {later}."] if later else []
    said = said or ["No factor clearly makes it happen sooner or later."]
    if compared:
        said.append(f"Labels are compared with {', '.join(f'{f} = {v}' for f, v in compared.items())}.")
    return " ".join([*said, "The others are held equal. These are associations, not proof of cause."])


# ---- code that repeats an answer


def _start_code(store, table, time, event, happened, more, where) -> str:
    return _load(store, table, [time, event, *more], where) + (
        f"time = df[{time!r}].cast(pl.Float64).to_numpy()\n"
        f"happened = (df[{event!r}].cast(pl.String) == {happened!r}).cast(pl.Int8).to_numpy()\n"
    )


def _curve_code(store, table, time, event, happened, group, names, apart, where, cut=None) -> str:
    more = [*([group] if group else []), *apart]
    head = _start_code(store, table, time, event, happened, more, where)
    head = head.replace(
        "from scipy import stats\n", "from statsmodels.duration.survfunc import SurvfuncRight, survdiff\n"
    )
    if not group:
        return head + (
            "curve = SurvfuncRight(time, happened)\nprint(curve.summary())\n"
            "print('half by', curve.quantile(0.5), curve.quantile_ci(0.5))\n"
        )
    column = f"df[{group!r}]"
    if cut:
        made = f"group = ({column} > {column}.median()).cast(pl.String).to_numpy()\n"
        names = ["false", "true"]
    else:
        made = f"group = {column}.cast(pl.String).to_numpy()\n"
        names = [{"yes": "true", "no": "false"}.get(g, g) for g in names]
    chosen = f"keep = pl.Series(group).is_in({names!r}).to_numpy()\n"
    strata = f", strata={same_code(apart)}.to_numpy()[keep]" if apart else ""
    return (
        head
        + made
        + chosen
        + (
            f"for name in {names!r}:\n"
            "    curve = SurvfuncRight(time[group == name], happened[group == name])\n"
            "    print(name, 'half by', curve.quantile(0.5), curve.quantile_ci(0.5))\n"
            f"print('log-rank test', survdiff(time[keep], happened[keep], group[keep]{strata}))\n"
        )
    )


def _factor_code(store, table, schema, time, event, happened, factors, apart, where, references) -> str:
    more = [*factors, *apart]
    head = _start_code(store, table, time, event, happened, more, where).replace(
        "from scipy import stats\n",
        "import numpy as np\nfrom statsmodels.duration.hazard_regression import PHReg\n",
    )
    lines = ["columns = {}"]
    for f in factors:
        column = f"df[{f!r}]"
        if f in references:
            lines += [
                f"labels = {column}.cast(pl.String)",
                f"for label in sorted(set(labels) - {{{references[f]!r}}}):",
                f"    columns[{f!r} + ' = ' + label] = (labels == label).to_numpy()",
            ]
        elif schema[f].is_temporal():  # the app counts in days
            lines.append(
                f"columns[{f!r}] = ({column}.cast(pl.Datetime('us')).dt.epoch('s') / 86400).to_numpy()"
            )
        else:
            lines.append(f"columns[{f!r}] = {column}.cast(pl.Float64).to_numpy()")
    strata = f", strata={same_code(apart)}.rank('dense').to_numpy()" if apart else ""
    lines += [
        "x = np.column_stack(list(columns.values())).astype(float)",
        f"model = PHReg(time, x, status=happened, ties='efron'{strata}).fit()",
        "print(model.summary(xname=list(columns)))",
    ]
    return head + "\n".join(lines) + "\n"
