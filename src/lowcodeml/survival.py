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

from . import codes, counted, lifetimes
from . import data as tables
from . import portable as core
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
    _absent_check,
    _repeated_check,
    _rows,
    factor_matrix,
    ranged,
    same_code,
    show,
    usual_reference,
    words,
)
from .testlog import PART_OF_ANOTHER, logged, record
from .watched import (
    FEW_WATCHED,
    answers_of,
    dates_of,
    day_words,
    early_note,
    group_notes,
    late_rows,
    latest_date,
    left_early,
    made_of,
    older_note,
    same_pace,
    still_true,
    visits_question,
)

MOST_GROUPS = 10
CURVE_POINTS = 300  # steps of a curve that are sent to a chart
FEW = 10  # events in a group below which its curve and the test are rough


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
    if answers_of(store, table, time):
        return  # somebody said until when they count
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


def meaning_of(store: Store, table: str, column: str) -> dict:
    """What somebody said about the values of the event column: which one means that it happened, and which ones end it
    for good without that, such as death before a relapse."""
    kept = store.table_entry(table).get("endings", {})
    return {k: v for k, v in kept.items() if k != "column"} if kept.get("column") == column else {}


def remember_endings(store: Store, table: str, event: dict) -> None:
    """Keep the meaning of the values with the roles of the columns, so that nobody is asked again."""
    ends = event.get("ended_by", [])
    said = {"column": event["column"], "happened": event["value"], "ended_by": ends}
    said["open"] = [v for v in event["others"] if v not in ends]
    before = store.table_entry(table).get("endings")
    if before == said or (not before and not ends and len(said["open"]) < 2):
        return
    store.update(lambda m: m["tables"][table].update(endings=said))
    store.audit("meaning of outcomes", table=table, **said)


def event_said(
    store: Store,
    table: str,
    df: pl.DataFrame,
    time: str,
    column: str,
    happened: str | None,
    ended_by: str | list[str] | None,
    until: dt.date | None = None,
) -> tuple[dict, list[str]]:
    """`event_of` with what is known about this table. What is said now is remembered."""
    kept = meaning_of(store, table, column) if column in df.columns else {}
    there = set(tables.event_values(df[column])) if kept else set()
    if happened is None and kept.get("happened") in there:
        happened = kept["happened"]
    asked = ended_by is not None
    if not asked and kept and _as_value(df[column], happened or "") == kept["happened"]:
        ended_by = [v for v in kept["ended_by"] if v in there]
    found, notes = event_of(
        df, time, column, happened, until, None if ended_by is None else core.as_names(ended_by)
    )
    if asked:
        remember_endings(store, table, found)
    elif ended_by is not None and (new := sorted(there - {found["value"], *kept["ended_by"], *kept["open"]})):
        notes.append(
            f"'{column}' has values that nobody has explained yet: {', '.join(new[:10])}. They count as not happened yet "
            "at the end of their time. Say again which values end it for good (ended_by)."
        )
    return found, notes


def event_of(
    df: pl.DataFrame,
    time: str,
    column: str,
    happened: str | None,
    until: dt.date | None = None,
    ended_by: list[str] | None = None,
) -> tuple[dict, list[str]]:
    """Which value of the event column means that it happened, checked against the times. Also what to know.
    `ended_by` names the values after which it cannot happen any more."""
    if not df[time].dtype.is_numeric():
        raise PipelineError(
            f"'{time}' is not numeric. Choose the column with how long each row was watched, such as a number of days. "
            f"With dates instead, p.watched(table, start, end, until) or ithax-ml watched works it out. By hand it is "
            f"{two_dates(until)}"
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
    ends = [_as_value(df[column], v) for v in dict.fromkeys(ended_by or [])]
    if wrong := [v for v in ends if v not in event["others"]]:
        raise PipelineError(
            f"'{wrong[0]}' is the value that means it happened. Something else that ends it needs another value."
            if wrong[0] == value
            else f"'{wrong[0]}' is not a value of '{column}'. Values: {', '.join(values[:10])}.",
            "classes",
        )
    if ends:
        event["ended_by"] = ends
    open_ = [v for v in event["others"] if v not in ends]
    if len(open_) > 1 and ended_by is None:
        notes.append(
            f"Rows where '{column}' is {', '.join(open_[:10])} count as not happened yet at the end of their "
            "time. If one of these makes it impossible, the chances come out too high. Say which: 'something else "
            "ended it' on the page, ended_by in Python, --ended-by on the command line."
        )
    if len(times) < 50:
        notes.append(f"It happened in only {len(times)} rows, so results are rough.")
    return event, notes


def entry_of(store: Store, table: str, time: str, entry: str | None) -> str | None:
    """The column with the time at which each row came into view. When the time was made from dates, its answers know.
    An empty name asks for none."""
    if entry is None and answers_of(store, table, time):
        return made_of(store.table_entry(table)["steps"]).get("entry")
    return entry or None


def _came(
    store, table, lf: pl.LazyFrame, df: pl.DataFrame, time: str, entry: str | None
) -> np.ndarray | None:
    """The time at which each row came into view, or None when all were there from the start."""
    if not entry:
        return None
    if not df[entry].dtype.is_numeric():
        raise PipelineError(
            f"'{entry}' must be a number: the time at which each row came into view, counted like '{time}'. A date on "
            "which the records begin goes into p.watched(..., entry=...), or ithax-ml watched --entry."
        )
    came = np.maximum(df[entry].cast(pl.Float64).to_numpy(), 0.0)
    if not came.any():
        return None
    if (came >= df[time].cast(pl.Float64).to_numpy())[came > 0].any():
        wrong = lf.filter((pl.col(entry) > 0) & (pl.col(entry) >= pl.col(time)))
        raise late_rows(wrong.select(core.ROW).collect().to_series().to_list(), "they came into view")
    # A row that was there from the start also counts when it ends on its first day: statsmodels wants it there before.
    return np.where(came > 0, came, -1.0)


def _load_rows(
    store,
    table,
    time,
    event,
    happened,
    more,
    where,
    entry=None,
    ended_by=None,
    groups=(),
    only=None,
    factors=(),
):
    """The rows of a question, with the time, whether it happened, and when each came into view. For an assistant they
    also hold the columns that say who each row is about, and `only` chooses the labels of a column to look at, so that
    another small group makes no difference to them."""
    if time == event:
        raise PipelineError("Choose two different columns: one for the time and one for whether it happened.")
    still_true(store, table, time)
    named = codes.codes_of(store, table).get(event)
    if happened is not None:
        happened = codes.codes_for(named, [happened])[0]
    if ended_by is not None:
        ended_by = codes.codes_for(named, core.as_names(ended_by))
    lf, _ = filtered(store, table, where)
    entry = entry_of(store, table, time, entry)
    if entry in (time, event, *more):
        raise PipelineError("The time at which rows came into view needs a column of its own.")
    more = [*more, entry] if entry else more
    if time in (schema := lf.collect_schema()) and event in schema:
        said = happened if happened is not None else meaning_of(store, table, event).get("happened")
        check_times(lf.select(time, event).collect(), time, event, said, store, table)
    who = counted.people(store, table) if counted.least(store) else []
    cuts = [c for c in groups if not _is_amount(store, table, c)]
    df, n, checks, scope = _rows(
        store, table, [time, event, *more], where, groups=cuts, carry=who, only=only, factors=factors
    )
    checks += _repeated_check(store, table, [time, event], where)
    checks += _absent_check(store, table, [event, *more], where)
    found, notes = event_said(store, table, df, time, event, happened, ended_by, latest_date(store, table))
    checks += [_check("what the event means", False, note) for note in notes]
    length, status = df[time].cast(pl.Float64).to_numpy(), core.happened(df[event], found)
    n["events"] = int(status.sum())
    came = _came(store, table, lf, df, time, entry)
    if came is None and (older := older_note(store, table, time)):
        checks.append(_check("rows from before the records", False, older))
    if came is not None:
        scope["note"] += f"; rows count only from {entry}"
    return df, n, checks, scope, found, length, status, came, entry if came is not None else None


def _watched_checks(store, table, time, columns, where, x, came, keep=None, strata=None) -> list[dict]:
    """Whether rows were lost more often in some groups, or with some factors, before the records end."""
    dates = dates_of(store, table, time, columns, where)
    if dates is None:
        return []
    gone, lost, stay, about = left_early(dates, answers_of(store, table, time).get("visits"))
    if about["asks"]:
        return [_check("visits", False, visits_question(about["last"]))]
    stay = stay if keep is None else stay & keep
    rows = int(lost[stay].sum())
    if x is None or not rows:
        return []
    if came is not None:
        stay &= came < gone
    p = (
        same_pace(gone[stay], lost[stay], x[stay], None if came is None else came[stay])
        if strata is None
        else _log_rank(gone[stay], lost[stay].astype(int), x[stay].argmax(axis=1), strata[stay])[1]
    )
    who = "some groups lost more than others" if keep is not None else "it goes with the factors who was lost"
    if text := early_note(p, about["last"], rows, who):
        return [_check("left early", False, text)]
    said = f" ({_p_text(p)})" if p is not None else ""
    return [
        _check(
            "left early",
            True,
            f"{rows:,} rows were lost before {day_words(about['last'])}, spread evenly{said}.",
        )
    ]


def usual_watch(time: np.ndarray, status: np.ndarray, came: np.ndarray | None) -> float | None:
    """How long rows were watched in the middle case: the curve with the event turned round."""
    from statsmodels.duration.survfunc import SurvfuncRight

    if (status == 1).all():
        return None
    return _finite(SurvfuncRight(time, 1 - status, entry=came).quantile(0.5))


def _shown(df: pl.DataFrame, event: str, found: dict, known: dict[str, dict]) -> str:
    if event in known:
        return codes.name_of(known[event], found["value"])
    return {"true": "yes", "false": "no"}[found["value"]] if df[event].dtype == pl.Boolean else found["value"]


def _is_amount(store: Store, table: str, column: str) -> bool:
    """Whether `_by_group` cuts this number in the middle, so that its values make no groups."""
    lf, _ = tables.scoped_scan(store, table)
    if column not in lf.collect_schema() or not lf.collect_schema()[column].is_numeric():
        return False
    return lf.select(pl.col(column).n_unique()).collect(engine="streaming").item() > MOST_GROUPS


def _reach(who: pl.DataFrame, length: np.ndarray, rows: np.ndarray, fewest: int) -> float:
    """The last moment at which enough people are still watched, counted by each column of `who`, or enough rows."""

    def last(times: np.ndarray) -> float:
        return float(np.sort(times)[-fewest]) if len(times) >= fewest else -np.inf

    if not who.width:
        return last(length[rows])
    watched = who.with_columns(__length=length).filter(pl.Series(rows))
    return min(
        last(watched.group_by(c).agg(pl.col("__length").max())["__length"].to_numpy()) for c in who.columns
    )


def _read_at(ticks: np.ndarray, moments: np.ndarray, line: np.ndarray, start: float) -> np.ndarray:
    """What a line with steps shows at these moments. `start`: before the first step."""
    places = np.searchsorted(moments, ticks, side="right") - 1
    return np.where(places >= 0, line[places], start) if len(line) else np.full(len(ticks), start)


def _curve(
    name: str | None,
    time: np.ndarray,
    status: np.ndarray,
    ticks: np.ndarray,
    at: float,
    came: np.ndarray | None = None,
    reach: float | None = None,
) -> dict:
    """Kaplan-Meier with 95% ranges on the scale of log(-log), which stay between 0 and 1. With `reach` it is read at
    the round moments up to there only: every step is the time of one row."""
    from statsmodels.duration.survfunc import SurvfuncRight

    found = SurvfuncRight(time, status, entry=came)
    moments, share = np.asarray(found.surv_times), np.asarray(found.surv_prob)
    error = np.asarray(found.surv_prob_se)
    keep = np.asarray(found.n_events) > 0
    moments, share, error, there = moments[keep], share[keep], error[keep], np.asarray(found.n_risk)[keep]
    enough = np.flatnonzero(there >= FEW_WATCHED)
    thin = None
    if came is not None and len(enough) and enough[0]:
        thin = {"before": float(moments[enough[0]]), "rows": int(there[: enough[0]].max())}
    with np.errstate(divide="ignore", invalid="ignore"):
        spread = 1.96 * error / np.abs(share * np.log(share))
        low, high = share ** np.exp(spread), share ** np.exp(-spread)
    low, high = np.where(np.isfinite(low), low, share), np.where(np.isfinite(high), high, share)
    with np.errstate(divide="ignore", invalid="ignore"):  # at the start nothing has happened yet
        half = [found.quantile(0.5), *found.quantile_ci(0.5)] if status.any() else [np.inf] * 3
    place = int(np.searchsorted(moments, at, side="right")) - 1
    watched = at <= time.max()
    row = [share[place], low[place], high[place]] if place >= 0 else [1.0, 1.0, 1.0]
    until = float(time.max())
    if reach is not None:
        ticks, watched, thin = ticks[ticks <= reach], at <= reach, None
        share, low, high = (_read_at(ticks, moments, line, 1.0) for line in (share, low, high))
        moments, until = ticks, float(ticks[-1]) if len(ticks) else None
    elif len(moments) > CURVE_POINTS:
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
        "until": until,
        "times": moments.tolist(),
        "share": share.tolist(),
        "low": low.tolist(),
        "high": high.tolist(),
        "watched": [int(((time >= t) & (True if came is None else came <= t)).sum()) for t in ticks],
        "thin": thin,
        "still": int(((time >= at) & (True if came is None else came < at)).sum()),
    }


def _shares(
    name: str | None,
    time: np.ndarray,
    codes: np.ndarray,
    names: list[str],
    ticks: np.ndarray,
    at: float,
    reach: float | None = None,
) -> dict:
    """The curve of rows that end in one of several ways (Aalen-Johansen): how many had each by every moment. Together
    with those where nothing had happened yet, that is everybody. `share` is the share for which the first one had not
    happened, with those that ended otherwise, so it never gets near 0 when many do."""
    from statsmodels.duration.survfunc import CumIncidenceRight

    with np.errstate(divide="ignore", invalid="ignore"):  # its errors have a gap where the last row ends
        found = CumIncidenceRight(time, codes) if codes.any() else None
    moments = np.unique(time) if found is None else np.asarray(found.times)
    keep = np.isin(moments, time[codes > 0])
    parts, last = [], codes.max(initial=0)
    for i, outcome in enumerate(names, 1):
        some = i <= last
        share = np.asarray(found.cinc[i - 1])[keep] if some else np.zeros(keep.sum())
        error = np.asarray(found.cinc_se[i - 1])[keep] if some else np.zeros(keep.sum())
        if len(error) > 1 and not np.isfinite(error[-1]):
            error = np.append(error[:-1], error[-2])
        with np.errstate(divide="ignore", invalid="ignore"):
            spread = 1.96 * error / np.abs((1 - share) * np.log1p(-share))
            low, high = 1 - (1 - share) ** np.exp(-spread), 1 - (1 - share) ** np.exp(spread)
        low, high = np.where(np.isfinite(low), low, share), np.where(np.isfinite(high), high, share)
        parts.append(
            {"outcome": outcome, "events": int((codes == i).sum()), "share": share, "low": low, "high": high}
        )
    moments, watched = moments[keep], at <= (time.max() if reach is None else reach)
    place = int(np.searchsorted(moments, at, side="right")) - 1
    for one in parts:
        row = [float(one[k][place]) if place >= 0 else 0.0 for k in ("share", "low", "high")]
        one["at"] = dict(zip(("share", "low", "high"), row, strict=True)) if watched else None
    left = 1 - sum(one["share"] for one in parts)
    first = parts[0]

    def reached(line: np.ndarray) -> float | None:
        hit = np.flatnonzero(line >= 0.5)
        return float(moments[hit[0]]) if len(hit) else None

    halves = [reached(first[k]) for k in ("share", "high", "low")]
    by, until = first["at"], float(time.max())
    if reach is not None:  # as in `_curve`
        ticks = ticks[ticks <= reach]
        left = _read_at(ticks, moments, left, 1.0)
        for one in parts:
            one |= {k: _read_at(ticks, moments, one[k], 0.0) for k in ("share", "low", "high")}
        moments, until = ticks, float(ticks[-1]) if len(ticks) else None
    elif len(moments) > CURVE_POINTS:
        some = np.unique(np.linspace(0, len(moments) - 1, CURVE_POINTS).astype(int))
        moments, left = moments[some], left[some]
        for one in parts:
            one |= {k: one[k][some] for k in ("share", "low", "high")}
    for one in parts:
        one |= {k: one[k].tolist() for k in ("share", "low", "high")}
    return {
        "group": name,
        "rows": len(time),
        "events": first["events"],
        "median": halves[0],
        "median_interval": halves[1:],
        "at": {"time": at, "share": 1 - by["share"], "low": 1 - by["high"], "high": 1 - by["low"]}
        if by
        else None,
        "until": until,
        "times": moments.tolist(),
        "share": [1 - s for s in first["share"]],
        "low": [1 - s for s in first["high"]],
        "high": [1 - s for s in first["low"]],
        "watched": [int((time >= t).sum()) for t in ticks],
        "thin": None,
        "still": int((time >= at).sum()),
        "outcomes": parts,
        "nothing_yet": np.clip(left, 0.0, 1.0).tolist(),
    }


def _refuse_late(entry: str | None, after: float | None) -> None:
    if entry or after:
        what = f"rows that came into view later ('{entry}')" if entry else "a later beginning (after)"
        raise PipelineError(
            f"Several ways in which it can end and {what} do not go together yet. Leave one of the two out: "
            + ("pass an empty entry" if entry else "leave the beginning out")
            + ", or say that nothing else ended it.",
            "late_outcomes",
        )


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


MUCH_ENDED = 0.05  # of the rows; above it the chances of a model that knows one outcome are too high


def without_chances(df: pl.DataFrame, event: dict) -> tuple[dict, list[str]]:
    """The event for a model, and what to know when something else can end it."""
    if not event.get("ended_by"):
        return event, []
    share = float((core.outcome_numbers(df[event["column"]], event) > 1).mean())
    what = f"{' or '.join(event['ended_by'][:5])} ended {share:.0%} of the rows"
    if share <= MUCH_ENDED:
        return event, [f"{what}. That is little, so the chances of a model are a little too high at most."]
    return event | {"risk_only": True}, [
        f"{what}, so it can no longer happen there. Most models then say who comes first (the risk), but no "
        "chances. Trees that let effects change (step_trees) learn every outcome and give chances too. For the share by a "
        "moment in groups of rows, look at the curves per outcome on Explore."
    ]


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
    entry: str | None = None,
    after: float | None = None,
    ended_by: str | list[str] | None = None,
    upto: float | None = None,
    smooth: str | None = None,
    where: str | None = None,
    family: str = "",
) -> dict:
    """The share of rows for which it has not happened yet, over time (Kaplan-Meier), with 95% ranges.

    `time` says how long each row was watched and `event` whether it had happened by then; `happened` names the value
    that means yes. With `group`, the groups are compared: the log-rank test, and for two groups the hazard ratio.
    `within` compares only rows of the same kind, such as the same study, or the same in each of several columns. `at` is a moment to read off.
    `entry` is a column with the time at which each row came into view, for rows that were there before the records
    begin; they count only from then on. `after` begins the curves at a later moment, for the rows that got that far.
    `ended_by` names the values of the event column after which it cannot happen any more, such as death before a
    relapse. Then there is a curve per outcome, and this is remembered for the table. `upto` is the moment up to which
    the average time is counted; usually the last one that all groups reach. `smooth` adds a smooth curve: "weibull",
    "lognormal", or "best" for the one of the two that fits better. With it, `at` may lie beyond the time watched.
    """
    apart = core.as_names(within)
    more = [*([group] if group else []), *apart]
    if len({time, event, *more}) < 2 + len(more):
        raise PipelineError("Choose a different column for the time, the event and the groups.")
    if apart and not group:
        raise PipelineError("Comparing within another column needs groups to compare.")
    known, only = codes.codes_of(store, table), None
    if groups and counted.least(store) and not _is_amount(store, table, group):
        only = (group, [str(g) for g in codes.codes_for(known.get(group), groups)])
    df, n, checks, scope, found, length, status, came, entry = _load_rows(
        store, table, time, event, happened, more, where, entry, ended_by, more, only
    )
    fewest = counted.least(store)
    which = core.outcome_numbers(df[event], found)
    several = [found["value"], *found["ended_by"]] if (which > 1).any() else []
    outcomes = codes.say(known, event, several)  # as they are called in the answer
    if several:
        _refuse_late(entry, after)
        if smooth:
            raise PipelineError(
                "A smooth curve is for one outcome. Here something else ends some rows first, so read the shares.",
                "usage",
            )
        n["ended_otherwise"] = int((which > 1).sum())
    far = np.ones(len(length), bool)
    if after:
        far = length > after
        if after < 0 or not status[far].any():
            raise PipelineError(f"Begin the curves above 0 and before {show(float(length.max()))}.")
        came = np.full(len(length), float(after)) if came is None else np.maximum(came, after)
        scope["note"] += f"; only rows that got to {show(after)}"
    everyone = came
    if not far.all():
        df, length, status, came = df.filter(pl.Series(far)), length[far], status[far], came[far]
        which = which[far]
        n["used"], n["events"] = int(far.sum()), int(status.sum())
    behind = df.select(c for c in counted.people(store, table) if c in df.columns) if fewest else df
    ticks, shown = _ticks(float(length.max())), _shown(df, event, found, known)
    if at is None:
        at = float(f"{np.median(length[status == 1]):.2g}")
    elif not (after or 0) < at <= length.max() * (lifetimes.MOST_AHEAD if smooth else 1):
        far = float(length.max()) * (lifetimes.MOST_AHEAD if smooth else 1)
        raise PipelineError(
            f"Choose a moment above {show(after or 0)} and up to {show(far)}."
            + ("" if smooth or at <= (after or 0) else " A smooth curve can say more, as a guess (smooth).")
        )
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
        "entry": entry,
        "after": after,
        "smooth": smooth,
        "where": where,
    }
    base["usual_watch"] = usual_watch(length, status, came)
    base["entry"] = entry
    used = [time, event, *more, *([entry] if entry else [])]
    code = {"entry": entry, "after": after, "several": several}
    if several:
        base["method"] = (
            "Share per outcome (Aalen-Johansen), 95% ranges by log(-log). Rows that ended otherwise stay in the count"
        )
        base["outcomes"] = outcomes
        variables["ended_by"] = ", ".join(outcomes[1:])
        if upto is not None:
            raise PipelineError(
                "The average time up to a moment (upto) is for one outcome. Here something else ends some rows first: "
                "compare the shares by a moment (at).",
                "usage",
            )

    def reach_of(rows: np.ndarray) -> float | None:
        return None if fewest is None else _reach(behind, length, rows, fewest)

    def curve_of(name: str | None, rows: np.ndarray) -> dict:
        since = None if came is None else came[rows]
        watch = {"usual_watch": usual_watch(length[rows], (which[rows] > 0).astype(int), since)}
        if several:
            return _shares(name, length[rows], which[rows], outcomes, ticks, at, reach_of(rows)) | watch
        return _curve(name, length[rows], status[rows], ticks, at, since, reach_of(rows)) | watch

    def averages(curves: list[dict], parts: list[np.ndarray]) -> None:
        """The average time up to one moment, for each curve."""
        if several:
            return
        reach = min(float(length[rows].max()) for rows in parts)
        moment = _all_reach(length, came, parts) if upto is None else float(upto)
        if fewest is not None:
            moment = min(moment, _down(max(min(map(reach_of, parts)), 0.0)))
        if not (after or 0) < moment <= reach:
            if upto is None:
                return
            raise PipelineError(
                f"Not every group was watched up to {show(moment)}. Choose a moment above {show(after or 0)} and up to "
                f"{show(reach)}.",
                "usage",
            )
        base["upto"] = variables["upto"] = code["upto"] = moment
        for one, rows in zip(curves, parts, strict=True):
            mine = None if came is None else came[rows]
            value, error = _average(length[rows], status[rows], moment, mine, float(after or 0))
            one["average"] = {"value": value, "se": error, "asked": upto is not None}
            one["average"]["interval"] = [value - 1.96 * error, value + 1.96 * error]

    def smoothed(curves: list[dict], parts: list[np.ndarray]) -> str:
        """A smooth curve for each group. Gives what it says in words."""
        if not smooth:
            return ""
        rows = [(length[some], status[some], None if came is None else came[some]) for some in parts]
        base["smooth"], notes = lifetimes.smooth(smooth, curves, rows, at, float(after or 0))
        base["method"] += f". Smooth curve: {base['smooth']['label']}, by maximum likelihood"
        code["smooth"] = base["smooth"]["kind"]
        checks.extend(notes)
        return f" {lifetimes.in_words(base['smooth'])}"

    if not group:
        checks += _watched_checks(store, table, time, used, where, None, everyone)
        one = curve_of(None, np.ones(len(length), bool))
        averages([one], [np.ones(len(length), bool)])
        checks += _curve_checks([one], time, at)
        lasts = smoothed([one], [np.ones(len(length), bool)])
        result = base | {
            "question": f"How long until {event} is {shown}?",
            "estimand": f"The time by which it has happened for half of the rows, in the unit of {time}",
            "estimate": one["median"],
            "interval": one["median_interval"] if None not in one["median_interval"] else None,
            "p": None,
            "curves": [one],
            "sentence": _shares_words(one, at)
            if several
            else f"{_median_words(one, time)} {_at_words(one, at)}"
            + (
                f" Up to {show(base['upto'])}, it takes {one['average']['value']:.3g} on average."
                if one.get("average", {}).get("asked")
                else ""
            )
            + lasts,
            "code": _curve_code(store, table, time, event, found["value"], None, None, [], where, **code),
        }
        return record(store, table, result, variables, family)

    side, cut = _by_group(df[group])
    names = (
        [str(g) for g in codes.codes_for(known.get(group), groups)]
        if groups
        else sorted(side.unique().to_list())
    )
    counts = dict(side.value_counts(name="__rows").iter_rows())
    if absent := [g for g in names if g not in counts]:
        raise PipelineError(f"'{group}' has no value {', '.join(absent)} in these rows.")
    if len(names) > MOST_GROUPS:
        raise PipelineError(f"'{group}' has {len(names)} values. Choose at most {MOST_GROUPS} groups.")
    if len(names) < 2:
        raise PipelineError(
            f"'{group}' has only one value, so there is nothing to compare.{counted.left_out()}"
        )
    keep = side.is_in(names).to_numpy()
    n["not_chosen"], n["used"] = n["not_chosen"] + int((~keep).sum()), int(keep.sum())
    side, length, status, which = side.to_numpy()[keep], length[keep], status[keep], which[keep]
    came, behind = (
        None if came is None else came[keep],
        behind.filter(pl.Series(keep)) if behind.width else behind,
    )
    n["events"] = int(status.sum())
    strata = core.alike(df, apart).to_numpy()[keep] if apart else None
    if len(names) == 2:  # the second one is compared with the first
        usual = codes.compared_with(known.get(group), names) or usual_reference(
            sorted(names, key=lambda g: -counts[g])
        )
        first = usual if cut is None else names[-1]
        names = [first, *(g for g in names if g != first)]
    else:
        order = known.get(group, {}).get("order", [])
        names.sort(key=lambda g: (order.index(g) if g in order else len(order), _in_order(g)))
    said = names if cut else codes.say(known, group, names)
    curves = [curve_of(s, side == g) for g, s in zip(names, said, strict=True)]
    averages(curves, [side == g for g in names])
    lasts = smoothed(curves, [side == g for g in names])
    checks += _curve_checks(curves, time, at)
    checks += [_check("known at the start", False, note) for note in group_notes([group, *said])]
    if not after:
        chosen = np.zeros((df.height, len(names)))
        chosen[keep] = side[:, None] == np.array(names)
        all_strata = core.alike(df, apart).to_numpy() if apart else None
        checks += _watched_checks(store, table, time, used, where, chosen, everyone, keep, all_strata)
    if few := [f"{c['group']} ({c['events']})" for c in curves if c["events"] < FEW]:
        text = f"It happened to few rows in {', '.join(few)}, so this is rough."
        checks.append(_check("events per group", False, text))
    chi2, p = _log_rank(length, status, side, strata, came)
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
        "upto": base.get("upto"),
        "code": _curve_code(
            store, table, time, event, found["value"], group, names, apart, where, cut, **code
        ),
    }
    called = [g if cut or not _bare(g) else f"{group} {g}" for g in said]
    if len(names) == 2:
        fit = _cox(length, status, (side == names[1]).astype(float)[:, None], strata, [said[1]], came)
        term = fit["terms"][0]
        ratio, (low, high) = term["hazard_ratio"], term["hazard_interval"]
        result |= {"estimate": ratio, "interval": [low, high]}
        checks += fit["checks"]
        said = (
            f"At any moment it happens {ratio:.3g} times as often for {called[1]} as for {called[0]} (95% range "
            f"{low:.3g} to {high:.3g}; {_p_text(p)}). {_halves(curves[::-1], called[::-1])}"
        )
        result["hazard_ratio"] = {"value": ratio, "interval": [low, high]}
        gap = _difference(*curves) if curves[0].get("average") else None
        if gap:
            result["difference"] = gap
            longer = _longer_words(gap, called, base["upto"], time)
        if gap and not all(c["ok"] for c in fit["checks"]):  # one ratio does not describe it, so it goes last
            result |= {
                "estimate": gap["value"],
                "interval": gap["interval"],
                "p": gap["p"],
                "statistic": gap["value"] / gap["se"] if gap["se"] else None,
                "df": None,
                "estimand": f"How much longer it takes on average for {called[1]} than for {called[0]}, up to "
                f"{show(base['upto'])}, in the unit of {time}",
                "method": result["method"]
                + ". Area under each curve with Greenwood's errors, because the effect changes",
            }
            result["sentence"] = longer + _doubt(gap["interval"], gap["p"], 0.0) + f" {said}"
        else:
            result["sentence"] = said + _doubt([low, high], p, 1.0) + (f" {longer}" if gap else "")
    else:
        apart = (
            "The groups differ"
            if p is not None and p < 1 - LEVEL
            else "No clear difference between the groups"
        )
        result["pairs"] = _pairs(curves, names, called, length, status, side, strata, came)
        result["method"] += ". Pairs by log-rank tests, adjusted by Holm"
        result["sentence"] = f"{apart} ({_p_text(p)}). {_halves(curves[:6], called[:6])}"
        differ = [
            f"{q['first']} and {q['second']}" for q in result["pairs"] if (q["adjusted"] or 1) < 1 - LEVEL
        ]
        if differ:
            result["sentence"] += f" These pairs differ: {', '.join(differ[:6])}" + (
                f" and {len(differ) - 6} more." if len(differ) > 6 else "."
            )
    if several:
        result["sentence"] = _groups_by(curves, called, outcomes, at) + (
            f" While nothing has happened yet, it happens {result['estimate']:.3g} times as often at any moment for "
            f"{called[1]} as for {called[0]} (95% range {result['interval'][0]:.3g} to {result['interval'][1]:.3g}; "
            f"{_p_text(p)})."
            if len(names) == 2
            else f" The pace at which it happens {'differs' if p is not None and p < 1 - LEVEL else 'does not clearly differ'}"
            f" ({_p_text(p)})."
        )
        checks.append(_check("how fast, not how many", False, HOW_FAST))
    result["sentence"] += lasts + (f" {cut}" if cut else "")
    return record(store, table, result, variables, family)


MOST_MOMENTS = 3


@logged
def survival_table(
    store: Store,
    table: str,
    time: str,
    event: str,
    group: str,
    *,
    moments: list[float] | None = None,
    adjust: list[str] | None = None,
    happened: str | None = None,
    groups: list[str] | None = None,
    within: str | list[str] | None = None,
    entry: str | None = None,
    ended_by: str | list[str] | None = None,
    where: str | None = None,
    family: str = "",
) -> dict:
    """The table that papers show: a row per group with its rows, events, how long it was watched, the time by which it
    has happened for half, the share by up to three `moments`, and the hazard ratio against the first group, alone and
    with the columns of `adjust` held equal. Every figure is the one that `survival_curves` and `survival_factors` give."""
    moments = sorted(dict.fromkeys(float(m) for m in moments or []))
    if len(moments) > MOST_MOMENTS:
        raise PipelineError(f"Choose at most {MOST_MOMENTS} moments.", "usage")
    adjust, apart = list(dict.fromkeys(adjust or [])), core.as_names(within)
    if clash := [c for c in adjust if c in (time, event, group, entry, *apart)]:
        raise PipelineError(f"'{clash[0]}' has another part in this table, so it cannot be held equal too.")
    shared = {"happened": happened, "within": within, "entry": entry, "ended_by": ended_by, "where": where}
    part = PART_OF_ANOTHER.set(True)
    try:
        answers = [
            survival_curves(store, table, time, event, group=group, groups=groups, at=m, **shared)
            for m in moments or [None]
        ]
    finally:
        PART_OF_ANOTHER.reset(part)
    first = answers[0]
    said, known = [c["group"] for c in first["curves"]], codes.codes_of(store, table)
    names = codes.codes_for(known.get(group), said)
    moments = moments or [first["curves"][0]["at"]["time"]] if first["curves"][0]["at"] else moments
    checks, seen = [], set()
    for check in (c for a in answers for c in a["checks"]):
        if check["detail"] not in seen:
            seen.add(check["detail"])
            checks.append(check)

    def ratios(more: list[str]) -> tuple[dict[str, dict], int, dict[str, str]]:
        """Hazard ratios of the groups against the first one, with `more` held equal."""
        df, _, _, _, _, length, status, came, _ = _load_rows(
            store,
            table,
            time,
            event,
            happened,
            [group, *apart, *more],
            where,
            entry,
            ended_by,
            [group, *apart],
        )
        side = _by_group(df[group])[0]
        keep = side.is_in(names).to_numpy()
        x = np.column_stack([(side == g).to_numpy().astype(float) for g in names[1:]])
        compared: dict[str, str] = {}
        if more:
            _, others, compared = factor_matrix(df, more, None)
            x = np.column_stack([x, others])
        strata = core.alike(df, apart).to_numpy()[keep] if apart else None
        x, there = x[keep], None if came is None else came[keep]
        if np.linalg.matrix_rank(np.column_stack([np.ones(len(x)), x])) <= x.shape[1]:
            raise PipelineError(
                "Some of these columns repeat each other or the groups exactly, so their effects cannot be separated. "
                "Hold fewer of them equal.",
                "collinear",
            )
        terms = [*names[1:], *(f"{i}" for i in range(x.shape[1] - len(names) + 1))]
        found = _cox(length[keep], status[keep], x, strata, terms, there)["terms"]
        return dict(zip(names[1:], found, strict=False)), int(keep.sum()), compared

    alone, _, _ = ratios([])
    held, complete, compared = ratios(adjust) if adjust else ({}, None, {})
    if adjust and complete < first["n"]["used"]:
        text = (
            f"The adjusted ratios use the {complete:,} rows without blanks in {', '.join(adjust)}, the others all "
            f"{first['n']['used']:,}."
        )
        checks.append(_check("blanks", False, text))
    slim = lambda t: t and {"value": t["hazard_ratio"], "interval": t["hazard_interval"], "p": t["p"]}  # noqa: E731
    rows = []
    for i, (name, one) in enumerate(zip(names, first["curves"], strict=True)):
        by = []
        for m, answer in zip(moments, answers, strict=False):
            at = answer["curves"][i]["at"]
            by.append(
                {"time": m, "share": 1 - at["share"], "low": 1 - at["high"], "high": 1 - at["low"]}
                if at
                else {"time": m, "share": None}
            )
        rows.append(
            {
                "group": one["group"],
                **{k: one[k] for k in ("rows", "events", "usual_watch", "median", "median_interval")},
                "by": by,
                "ratio": slim(alone.get(name)),
                "adjusted": slim(held.get(name)),
            }
        )
    code = first["code"]
    if adjust:
        asked = {k: v for k, v in {**shared, "moments": moments, "adjust": adjust}.items() if v}
        more = "".join(f", {k}={v!r}" for k, v in asked.items())
        code += (
            f"\nproject = lowcodeml.open({store.path.name!r})\n"
            f"for row in project.survival_table({table!r}, {time!r}, {event!r}, {group!r}{more})['rows']:\n"
            "    print(row['group'], row['ratio'], row['adjusted'])\n"
        )
    many = len(rows) > 2
    result = {
        **{k: first[k] for k in ("happened", "usual_watch", "n", "scope", "statistic", "df", "p")},
        "question": f"How long until {event} is {first['happened']}, by {group}: a table for a paper",
        "method": f"{first['method'].partition('. Log-rank')[0]}. Hazard ratios from Cox models, ties by Efron"
        + (f", stratified by {', '.join(apart)}" if apart else "")
        + (f"; adjusted for {', '.join(adjust)}" if adjust else "")
        + (". Log-rank test for all groups" if many else ". Log-rank test")
        + ". Rows where it had not happened count until they were last seen",
        "estimand": f"Hazard ratio against {said[0]}: how many times as often it happens at any moment",
        "estimate": None if many else rows[1]["ratio"]["value"],
        "interval": None if many else rows[1]["ratio"]["interval"],
        "reference": said[0],
        "moments": moments,
        "adjust": adjust,
        "references": compared,
        "complete": complete,
        "rows": rows,
        "checks": checks,
        "sentence": first["sentence"],
        "code": code,
    }
    variables = {
        "time": time,
        "event": f"{event} = {first['happened']}",
        "group": group,
        "adjust": adjust,
        "within": ", ".join(apart),
        "entry": entry,
        "where": where,
    }
    return record(store, table, result, variables, family)


def _average(
    time: np.ndarray, status: np.ndarray, upto: float, came: np.ndarray | None = None, begin: float = 0.0
) -> tuple[float, float]:
    """The average time until it happened when nobody is watched beyond `upto`: the area under the curve (the
    restricted mean survival time), and its standard error by Greenwood."""
    from statsmodels.duration.survfunc import SurvfuncRight

    if not status.any():
        return upto - begin, 0.0
    found = SurvfuncRight(time, status, entry=came)
    moments, share = np.asarray(found.surv_times, float), np.asarray(found.surv_prob, float)
    keep = (np.asarray(found.n_events) > 0) & (moments < upto)
    moments, share = moments[keep], share[keep]
    events, there = np.asarray(found.n_events, float)[keep], np.asarray(found.n_risk, float)[keep]
    widths = np.diff(np.append(moments, upto))
    after = np.cumsum((share * widths)[::-1])[::-1]  # what is left of the area right of each moment
    area = float(moments[0] if len(moments) else upto) - begin + float((share * widths).sum())
    left = there > events
    return area, float(np.sqrt((after[left] ** 2 * events[left] / (there * (there - events))[left]).sum()))


def _all_reach(length: np.ndarray, came: np.ndarray | None, parts: list[np.ndarray]) -> float:
    """The last moment at which every group still has enough rows to say something, in two digits."""
    ends = []
    for rows in parts:
        last = np.sort(length[rows])
        ends.append(float(last[-FEW_WATCHED] if len(last) >= 2 * FEW_WATCHED else last[-1]))
    return _down(min(ends))


def _down(far: float) -> float:
    """At most this, in two digits."""
    size = 10.0 ** (math.floor(math.log10(far)) - 1) if far > 0 else 1.0
    near = float(f"{math.floor(far / size + 1e-9) * size:.12g}")
    return near if near > 0 else far


def _difference(one: dict, two: dict) -> dict:
    """How much longer it takes on average in the second group than in the first, with its 95% range."""
    size = two["average"]["value"] - one["average"]["value"]
    error = math.hypot(one["average"]["se"], two["average"]["se"])
    p = float(2 * scipy.stats.norm.sf(abs(size) / error)) if error else None
    return {"value": size, "se": error, "interval": [size - 1.96 * error, size + 1.96 * error], "p": p}


def _longer_words(gap: dict, called: list[str], upto: float, time: str) -> str:
    """Such as: Up to 24 (months), it takes 2.1 longer on average for new than for old (95% range 0.4 to 3.8)."""
    size, (low, high) = gap["value"], gap["interval"]
    word = "longer" if size >= 0 else "shorter"
    span = ranged(low, high, size, "shorter", "longer", lambda v: f"{v:.3g}")
    return (
        f"Up to {show(upto)} ({time}), it takes {abs(size):.3g} {word} on average for {called[1]} than for "
        f"{called[0]} ({span})."
    )


def _pairs(curves, names, called, length, status, side, strata, came) -> list[dict]:
    """Every group beside every other: the log-rank test, adjusted for how many pairs there are (Holm), and how much
    longer it takes on average. `names` are the groups in `side`, `called` what the answer says."""
    out = []
    for i, one in enumerate(curves):
        for j in range(i + 1, len(curves)):
            two, rows = curves[j], np.isin(side, [names[i], names[j]])
            _, p = _log_rank(
                length[rows],
                status[rows],
                side[rows],
                None if strata is None else strata[rows],
                None if came is None else came[rows],
            )
            gap = _difference(one, two) if one.get("average") else {}
            out.append(
                {
                    "first": called[i],
                    "second": called[j],
                    "p": p,
                    **{k: gap.get(k) for k in ("value", "interval")},
                }
            )
    for one, p in zip(out, _for_all([o["p"] for o in out]), strict=True):
        one["adjusted"] = p
    return out


HOW_FAST = (
    "The hazard ratio and the test say how fast it happens among rows that are still going. They do not say how many "
    "get it in the end, because something else ends some rows first. For that, read the shares."
)


def _shares_words(one: dict, at: float) -> str:
    """Such as: By 24, relapse for 40% (38% to 42%), died for 25% (...). For 35% nothing had happened yet."""
    if one["at"] is None:
        return ""
    told = [
        f"{o['outcome']} for {o['at']['share']:.0%} ({o['at']['low']:.0%} to {o['at']['high']:.0%})"
        for o in one["outcomes"]
    ]
    rest = 1 - sum(o["at"]["share"] for o in one["outcomes"])
    return f"By {show(at)}: {', '.join(told)}. For {max(rest, 0.0):.0%} nothing had happened yet."


def _groups_by(curves: list[dict], called: list[str], several: list[str], at: float) -> str:
    """The shares by one moment beside each other, and for two groups their difference with its range."""
    known = [(c, g) for c, g in zip(curves, called, strict=True) if c["at"]]
    told = ", ".join(f"{1 - c['at']['share']:.0%} for {g}" for c, g in known[:6])
    said = f"By {show(at)}, {several[0]} had happened for {told}." if told else ""
    if len(curves) == 2 and len(known) == 2:
        # each range is about as wide as 2 x 1.96 errors on either side together
        one, two = (c["at"] for c in curves)
        apart = one["share"] - two["share"]
        error = math.hypot(one["high"] - one["low"], two["high"] - two["low"]) / 2
        said += f" For {called[1]} that is {100 * apart:+.0f} points ({100 * (apart - error):+.0f} to {100 * (apart + error):+.0f})."
    return said


def _curve_checks(curves: list[dict], time: str, at: float) -> list[dict]:
    """Where a curve rests on too few rows: at its beginning when rows came later, and at the moment that is read."""
    out = []
    for one in curves:
        whose = f" of {one['group']}" if one["group"] else ""
        if thin := one["thin"]:
            before = show(thin["before"])
            text = (
                f"The curve{whose} before {time} {before} rests on {thin['rows']} rows, and one early event there pulls "
                f"down all that follows. Begin the curve at {before} (after={before}, or --after {before})."
            )
            out.append(_check("few rows at the start", False, text))
        if one["at"] and one["still"] < FEW_WATCHED:
            text = f"Only {one['still']} rows{whose} were still watched at {show(at)}, so the share by then is rough."
            out.append(_check("few rows at the moment", False, text))
    return out


def _bare(group: str) -> bool:
    """Whether a group is only a number or yes or no, which says nothing without the name of its column."""
    return group in ("yes", "no") or _in_order(group)[0] == 0


def _in_order(group: str) -> tuple:
    """Numbers by size, then words by the alphabet."""
    try:
        return 0, float(group), group
    except ValueError:
        return 1, 0.0, group


def _halves(curves: list[dict], called: list[str]) -> str:
    """When half of the rows of each group had it, and which groups never came that far."""
    there = [(show(c["median"]), g) for c, g in zip(curves, called, strict=True) if c["median"] is not None]
    never = _listed([g for c, g in zip(curves, called, strict=True) if c["median"] is None])
    if not there:
        return f"By the end it had not happened for half of the rows for {never}."
    said = f"It has happened for half of the rows {_listed([f'by {at} for {g}' for at, g in there])}."
    return said + (f" For {never} it had not by the end." if never else "")


def _listed(some: list[str]) -> str:
    return some[0] if len(some) == 1 else f"{', '.join(some[:-1])} and {some[-1]}" if some else ""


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


def _log_rank(time, status, side, strata, came=None) -> tuple[float | None, float | None]:
    from statsmodels.duration.survfunc import survdiff

    try:
        chi2, _ = survdiff(time, status, side, strata=strata, entry=came)
    except np.linalg.LinAlgError:
        return None, None
    return _finite(chi2), _finite(
        scipy.stats.chi2.sf(chi2, len(np.unique(side)) - 1)
    )  # survdiff rounds a tiny p to 0


def _cox(time, status, x, strata, terms: list[str], came=None) -> dict:
    """Hazard ratios, and for each term whether its effect stays the same over time."""
    from statsmodels.duration.hazard_regression import PHReg

    if (
        came is not None
    ):  # statsmodels also counts a row at the moment it comes into view; R and the curves do not
        came = np.where(came > 0, np.nextafter(came, np.inf), 0.0)
    scale = np.where(x.std(axis=0) > 0, x.std(axis=0), 1.0)
    codes = None if strata is None else np.unique(strata, return_inverse=True)[1]
    message = "A factor tells almost alone when it happens, so its effect cannot be estimated. Remove or regroup it."
    try:
        fit = PHReg(time, x / scale, status=status, strata=codes, entry=came, ties="efron").fit(disp=0)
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
        "average over the whole time. Look at the curves too. To predict, compare the model Trees that let effects "
        "change (step_trees)."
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
    entry: str | None = None,
    ended_by: str | list[str] | None = None,
    where: str | None = None,
    family: str = "",
) -> dict:
    """How much sooner or later it happens with each factor, the others held equal: hazard ratios from a Cox model.

    A ratio of 2 means twice as often at any moment, 0.5 half as often. `within` lets each group of a column have its
    own curve and compares rows only inside it. `references` names the label that others are compared with. `entry` is a column with the time at
    which each row came into view. `ended_by` names the values of the event column after which it cannot happen any more.
    """
    apart = core.as_names(within)
    chosen = [time, event, *factors, *apart]
    if not factors or len(set(chosen)) < len(chosen):
        raise PipelineError(
            "Choose at least one factor, and a different column for each part of the question."
        )
    known = codes.codes_of(store, table)
    df, n, checks, scope, found, length, status, came, entry = _load_rows(
        store, table, time, event, happened, [*factors, *apart], where, entry, ended_by, factors=factors
    )
    if ended := int((core.outcome_numbers(df[event], found) > 1).sum()):
        n["ended_otherwise"] = ended
        checks.append(_check("how fast, not how many", False, HOW_FAST))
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
    fit = _cox(length, status, x, core.alike(df, apart).to_numpy() if apart else None, terms, came)
    checks += [_check("known at the start", False, note) for note in group_notes(factors)]
    used = [time, event, *factors, *apart, *([entry] if entry else [])]
    checks += _watched_checks(store, table, time, used, where, x, came)
    result = {
        "question": f"What goes with {event} = {shown} happening sooner, holding the others equal?",
        "method": "Cox proportional hazards model, ties by Efron"
        + (f", stratified by {', '.join(apart)}" if apart else ""),
        "estimand": "Hazard ratio: how many times as often it happens at any moment, per unit of each factor",
        "happened": shown,
        "estimate": None,
        "interval": None,
        "p": None,
        "usual_watch": usual_watch(length, status, came),
        "terms": fit["terms"],
        "references": codes.say_labels(known, compared),
        "n": n,
        "scope": scope,
        "checks": [*checks, *fit["checks"]],
        "sentence": _factor_words(fit["terms"], codes.say_labels(known, compared)),
        "code": _factor_code(
            store, table, df.schema, time, event, found["value"], factors, apart, where, compared, entry
        ),
    }
    variables = {
        "time": time,
        "event": f"{event} = {shown}",
        "factors": factors,
        "within": ", ".join(apart),
        "entry": entry,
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


def _start_code(store, table, time, event, happened, more, where, entry=None, after=None) -> str:
    more = [*more, entry] if entry else more
    later = f"df = df.filter(pl.col({time!r}) > {after!r})\n" if after else ""
    begin = f"df[{entry!r}].cast(pl.Float64).clip(lower_bound={after or 0.0!r})" if entry else ""
    begin += ".replace(0.0, -1.0)" if entry and not after else ""  # there from the start
    begin = begin or f"pl.repeat({after!r}, df.height, dtype=pl.Float64, eager=True)"
    came = f"came = {begin}.to_numpy()  # rows count only from here on\n" if entry or after else ""
    return _load(store, table, [time, event, *more], where) + (
        f"{later}time = df[{time!r}].cast(pl.Float64).to_numpy()\n"
        f"happened = (df[{event!r}].cast(pl.String) == {happened!r}).cast(pl.Int64).to_numpy()\n{came}"
    )


def _curve_code(
    store,
    table,
    time,
    event,
    happened,
    group,
    names,
    apart,
    where,
    cut=None,
    entry=None,
    after=None,
    several=None,
    upto=None,
    smooth=None,
) -> str:
    more = [*([group] if group else []), *apart]
    head = _start_code(store, table, time, event, happened, more, where, entry, after)
    came = "came" if entry or after else None
    head = head.replace(
        "from scipy import stats\n", "from statsmodels.duration.survfunc import SurvfuncRight, survdiff\n"
    )
    if several:
        named = {v: i for i, v in enumerate(several, 1)}
        head = head.replace("import SurvfuncRight, survdiff", "import CumIncidenceRight, survdiff") + (
            f"ends = df[{event!r}].cast(pl.String).replace_strict({named!r}, default=0, return_dtype=pl.Int64).to_numpy()\n"
        )
        shares = (
            f"{{0}}shares = CumIncidenceRight(time{{1}}, ends{{1}})\n"
            f"{{0}}for outcome, share in zip({several!r}, shares.cinc):\n"
            "{0}    print({2}outcome, 'in the end', share[-1])\n"
        )
    if several and not group:
        return head + shares.format("", "", "")
    if upto is not None:
        head += (
            "def average(curve, upto, begin):  # the area under the curve, with Greenwood's error\n"
            "    keep = (curve.n_events > 0) & (curve.surv_times < upto)\n"
            "    times, share = curve.surv_times[keep], curve.surv_prob[keep]\n"
            "    events, there = curve.n_events[keep], curve.n_risk[keep]\n"
            "    parts = share * np.diff(np.append(times, upto))\n"
            "    right, left = np.cumsum(parts[::-1])[::-1], there > events\n"
            "    error = np.sqrt((right[left] ** 2 * events[left] / (there * (there - events))[left]).sum())\n"
            "    return (times[0] if len(times) else upto) - begin + parts.sum(), error\n"
        )
        head = head.replace("from statsmodels", "import numpy as np\nfrom statsmodels", 1)
    if smooth:
        for line in ("import numpy as np", "from scipy import optimize, stats"):
            head = (
                head
                if line in head
                else head.replace("import polars as pl\n", f"import polars as pl\n{line}\n", 1)
            )
        head += lifetimes.code(smooth, bool(came))
    if not group:
        return head + (
            f"curve = SurvfuncRight(time, happened{', entry=came' if came else ''})\n"
            "print(curve.summary())\n"
            "print('half by', curve.quantile(0.5), curve.quantile_ci(0.5))\n"
            + (f"print('average', average(curve, {upto!r}, {after or 0!r}))\n" if upto is not None else "")
            + (f"print('smooth curve', smooth(time, happened{', came' if came else ''}))\n" if smooth else "")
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
    some = ", entry=came[group == name]" if came else ""
    strata += ", entry=came[keep]" if came else ""
    return (
        head
        + made
        + chosen
        + f"for name in {names!r}:\n"
        + (
            shares.format("    ", "[group == name]", "name, ")
            if several
            else f"    curve = SurvfuncRight(time[group == name], happened[group == name]{some})\n"
            "    print(name, 'half by', curve.quantile(0.5), curve.quantile_ci(0.5))\n"
            + (
                f"    print(name, 'average', average(curve, {upto!r}, {after or 0!r}))\n"
                if upto is not None
                else ""
            )
            + (
                "    print(name, 'smooth curve', smooth(time[group == name], happened[group == name]"
                f"{', came[group == name]' if came else ''}))\n"
                if smooth
                else ""
            )
        )
        + (f"print('log-rank test', survdiff(time[keep], happened[keep], group[keep]{strata}))\n")
    )


def _factor_code(
    store, table, schema, time, event, happened, factors, apart, where, references, entry=None
) -> str:
    more = [*factors, *apart]
    head = _start_code(store, table, time, event, happened, more, where, entry).replace(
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
    strata += ", entry=np.where(came > 0, np.nextafter(came, np.inf), 0)" if entry else ""
    lines += [
        "x = np.column_stack(list(columns.values())).astype(float)",
        f"model = PHReg(time, x, status=happened, ties='efron'{strata}).fit()",
        "print(model.summary(xname=list(columns)))",
    ]
    return head + "\n".join(lines) + "\n"
