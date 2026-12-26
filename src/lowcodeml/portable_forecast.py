"""Forecasting: from rows with a date to the next periods of one or many series.

RULE: the same as for portable.py, which is the only file this one may use. Both are stored with every
forecasting run and copied unchanged into its export.

A table becomes a panel: one line per series, one column per period, NaN where nothing is known. A forecast
is always made from a history, so the same function serves validation, the final test and new data. Nothing
a function here returns for a period can depend on values after the end of the history it was given.
"""

from __future__ import annotations

import hashlib
from datetime import date, timedelta
from typing import Any

import numpy as np
import polars as pl

try:
    from . import portable as core
except ImportError:  # in an export both files stand on their own
    import portable as core

PipelineError = core.PipelineError
SERIES, TIME, STEP = "series", "time", "step"
LEVEL = 0.8  # share of real values the range around a forecast should hold
MAX_CELLS = 50_000_000
MAX_TRAINING_ROWS = 300_000
FARTHEST = 10  # an answer further from the recent level than this many units is not learned
MAX_SEASON = 10_080  # periods, a week of minutes
MOST_LABELS = 20  # labels of a known column that count on their own; the others count as one
CHANGES = 6  # a learned model needs starts by which the series has changed this often

# name: (periods in a season, name of the season, seconds for periods shorter than a day)
EVERY: dict[str, tuple[int, str, int | None]] = {
    "15 minutes": (96, "day", 900),
    "30 minutes": (48, "day", 1800),
    "hour": (24, "day", 3600),
    "day": (7, "week", 86400),
    "weekday": (5, "week", None),
    "week": (52, "year", None),
    "month": (12, "year", None),
    "quarter": (4, "year", None),
    "year": (1, "", None),
    "number": (1, "", None),  # the time column is a whole number, such as a year or a cycle
}
MONTHS = {"month": 1, "quarter": 3, "year": 12}
COMBINE = {"sum": "added up", "mean": "averaged", "last": "the last one is used"}

# Past values are measured from a recent level, so they can be below 0: counts and percentages do not apply.
_TREES = {"objective": ["squared", "absolute", "quantile"]}


def _boosted(name: str) -> dict:
    """The settings of a boosted model. Here it always grows a fixed number of trees."""
    usual = core.model_settings(name, "regression")
    kept = {k: v for k, v in usual.items() if k not in ("max_trees", "patience")}
    return {"lags": 0, **kept, "n_estimators": core.USUAL_TREES}


FORECASTERS: dict[str, dict] = {
    "baseline": {"label": "Repeat the last season", "params": {}},
    "last_value": {"label": "Repeat the last value", "params": {}},
    "season_average": {"label": "Average of the last seasons", "params": {"seasons": 4, "periods": 0}},
    "ets": {"label": "Exponential smoothing", "params": {"trend": "auto", "season": "auto"}},
    "ridge": {"label": "Ridge regression on past values", "params": {"lags": 0, "alpha": 1.0}},
    "lightgbm": {
        "label": "Boosted trees on past values (LightGBM)",
        "params": _boosted("lightgbm"),
        "choices": _TREES,
    },
    "xgboost": {
        "label": "Boosted trees on past values (XGBoost, can use an NVIDIA GPU)",
        "params": _boosted("xgboost"),
        "choices": {**_TREES, "device": core.MODELS["xgboost"]["choices"]["device"]},
    },
}
LEARNERS = {"ridge", "lightgbm", "xgboost"}  # one model for all series; the others treat each on its own
# When the value of another column is known, and which models can use such a column.
KNOWN = {
    "ahead": "in advance, for the periods to forecast",
    "until_now": "only afterwards",
    "fixed": "it never changes for a series",
}
READS: dict[str, tuple[str, ...]] = dict.fromkeys(LEARNERS, tuple(KNOWN))


def check_forecaster(name: str, params: dict) -> dict:
    """Fill in defaults and reject unknown models and settings."""
    if name not in FORECASTERS:
        raise PipelineError(f"Model '{name}' cannot forecast. Use one of: {', '.join(FORECASTERS)}.")
    entry = FORECASTERS[name]
    unknown = set(params) - set(entry["params"])
    if unknown:
        allowed = ", ".join(entry["params"]) or "none"
        raise PipelineError(
            f"{entry['label']} has no setting {', '.join(sorted(unknown))}. Settings: {allowed}."
        )
    params = {**entry["params"], **params}
    for key in {"trend", "season"} & set(params):
        if params[key] not in ("auto", "yes", "no"):
            raise PipelineError(f"{key} must be auto, yes or no.")
    for key, allowed in entry.get("choices", {}).items():
        if params[key] not in allowed:
            raise PipelineError(f"{key} must be one of: {', '.join(allowed)}.")
    lags = params.get("lags", 0)
    if not isinstance(lags, int | float) or not float(lags).is_integer() or not 0 <= lags <= 400:
        raise PipelineError("lags must be a whole number from 0 (automatic) to 400.")
    for key, least, most, words in (
        ("seasons", 1, 12, "from 1 to 12"),
        ("periods", 0, MAX_SEASON, f"from 0 (the season of the split) to {MAX_SEASON:,}"),
    ):
        value = params.get(key, least)
        if not isinstance(value, int | float) or not float(value).is_integer() or not least <= value <= most:
            raise PipelineError(f"{key} must be a whole number {words}.")
    core.check_limits(name, entry["label"], params)
    return params


# ---------------------------------------------------------------- periods


def _days(column: pl.Series) -> np.ndarray:
    return column.cast(pl.Date).to_physical().to_numpy().astype(np.int64)


def period_numbers(column: pl.Series, settings: dict) -> np.ndarray:
    """The period of each moment as a whole number. Neighbouring periods differ by one."""
    every = settings["every"]
    if every == "number":
        values = column.cast(pl.Float64).to_numpy()
        if not (values == np.floor(values)).all():
            raise PipelineError(f"'{column.name}' must hold whole numbers or dates.")
        return values.astype(np.int64)
    if not column.dtype.is_temporal():
        raise PipelineError(f"'{column.name}' must be a date to use periods of one {every}.")
    if (seconds := EVERY[every][2]) and seconds < 86400:
        return np.floor_divide(column.cast(pl.Datetime("us")).dt.epoch("s").to_numpy(), seconds)
    days = _days(column)
    if every == "day":
        return days
    if every == "week":
        return np.floor_divide(days - settings["anchor"], 7)
    if every == "weekday":
        weekday = (days + 3) % 7
        if (weekday > 4).any():
            raise PipelineError(
                f"'{column.name}' has dates on a weekend. Use periods of one day, or leave those rows out."
            )
        return np.busday_count(np.datetime64("1970-01-01"), days.astype("datetime64[D]")).astype(np.int64)
    months = (column.dt.year().cast(pl.Int64) * 12 + column.dt.month().cast(pl.Int64) - 1).to_numpy()
    return np.floor_divide(months, MONTHS[every])


def period_dates(numbers: np.ndarray, settings: dict) -> pl.Series:
    """The date, moment or number that stands for each period, written as the source writes it."""
    every, numbers = settings["every"], np.asarray(numbers, dtype=np.int64)
    if every == "number":
        return pl.Series(TIME, numbers, dtype=pl.Int64)
    if (seconds := EVERY[every][2]) and seconds < 86400:
        return pl.Series(TIME, numbers * seconds * 1_000_000, dtype=pl.Int64).cast(pl.Datetime("us"))
    if every == "day":
        days = numbers
    elif every == "week":
        days = numbers * 7 + settings["anchor"]
    elif every == "weekday":
        days = np.busday_offset(np.datetime64("1970-01-01"), numbers).astype(np.int64)
    else:
        shift = MONTHS[every] if settings["period_end"] else 0
        months = numbers * MONTHS[every] + shift - 1970 * 12
        days = months.astype("datetime64[M]").astype("datetime64[D]").astype(np.int64) - bool(shift)
    out = pl.Series(TIME, days, dtype=pl.Int64).cast(pl.Int32).cast(pl.Date)
    return out.cast(pl.Datetime("us")) if settings["moment"] else out


def find_every(column: pl.Series) -> str:
    """The usual distance between neighbouring moments, as the name of a period."""
    moments = column.unique().sort()
    if not column.dtype.is_temporal():
        return "number"
    if moments.len() < 3:
        raise PipelineError(f"'{column.name}' has only {moments.len()} different moments.", "too_few")
    seconds = moments.cast(pl.Datetime("us")).dt.epoch("s").to_numpy()
    usual = float(np.median(np.diff(seconds))) / 86400
    for limit, name in ((360, "year"), (88, "quarter"), (27, "month"), (6, "week")):
        if usual >= limit:
            return name
    if usual >= 0.9:
        weekend = ((_days(moments) + 3) % 7 > 4).any()
        return "day" if weekend or moments.len() < 10 else "weekday"
    return "hour" if usual * 86400 >= 3600 else "30 minutes" if usual * 86400 >= 1800 else "15 minutes"


def period_settings(column: pl.Series, every: str | None) -> dict:
    """How the moments in this column become periods. Stored, so that later files are read the same way."""
    if not (column.dtype.is_temporal() or column.dtype.is_numeric()):
        raise PipelineError(f"The time column '{column.name}' must be a date or a whole number.")
    every = every or find_every(column)
    if every not in EVERY:
        raise PipelineError(f"Unknown period '{every}'. Use one of: {', '.join(EVERY)}.")
    if (every == "number") == column.dtype.is_temporal():
        raise PipelineError(
            f"'{column.name}' holds {'dates' if every == 'number' else 'numbers'}, so periods of one {every} do not fit."
        )
    found = {
        "every": every,
        "anchor": 0,
        "period_end": False,
        "moment": isinstance(column.dtype, pl.Datetime),
    }
    if every == "week":  # weeks start on Monday, unless every date is on one other weekday
        places = np.unique(_days(column) % 7)
        found["anchor"] = int(places[0]) if len(places) == 1 else 4
    if every in MONTHS:
        found["period_end"] = bool((column.dt.month_end().cast(pl.Date) == column.cast(pl.Date)).all())
    return found


# ---------------------------------------------------------------- from rows to a panel


def build_panel(df: pl.DataFrame, settings: dict, target: str) -> dict:
    """Rows as a matrix of series by periods. `first` is the number of the first period."""
    time, group = settings["time"], settings.get("group")
    wanted = [pl.col(time).alias(TIME), pl.col(target).cast(pl.Float64).alias("value")]
    wanted.append(pl.col(group).cast(pl.String).alias(SERIES) if group else pl.lit(target).alias(SERIES))
    rows = df.select(wanted)
    others = df.select(*wanted[::2], *(pl.col(c) for c in settings.get("known", {})))
    blank = rows.filter(pl.col("value").is_null()).drop_nulls([TIME, SERIES])
    rows = rows.filter(pl.col("value").is_not_null())
    for name, column in ((TIME, time), (SERIES, group)):
        if rows[name].null_count():
            raise PipelineError(f"'{column}' has missing values.", "missing_time")
    if not rows.height:
        raise PipelineError("There are no rows with a value to learn from.", "empty")
    rows = rows.with_columns(pl.Series("at", period_numbers(rows[TIME], settings)))
    if settings["combine"]:
        value = pl.col("value")
        how = {"sum": value.sum(), "mean": value.mean(), "last": value.sort_by(TIME).last()}
        rows = rows.group_by(SERIES, "at").agg(how[settings["combine"]])
    else:
        twice = rows.filter(pl.struct(SERIES, "at").is_duplicated()).sort(SERIES, "at")
        if twice.height:
            example = period_dates(twice["at"].to_numpy()[:1], settings)[0]
            raise PipelineError(
                f"{twice.height:,} rows share a period with another row, for example {example}"
                + (f" in '{twice[SERIES][0]}'" if group else "")
                + ". Say how to combine them (add up, average or last)"
                + ("." if group else ", or give the column that names the series the use 'group'."),
                "repeated_periods",
            )
    unknown = pl.DataFrame(schema={SERIES: pl.String, "at": pl.Int64})
    if blank.height and (settings["combine"] == "sum" or settings["gaps"] == "zero"):
        blank = blank.with_columns(pl.Series("at", period_numbers(blank[TIME], settings)))
        unknown = blank.select(SERIES, "at").unique()
        if settings["combine"] == "sum":  # a sum with an unknown part is not known
            rows = rows.join(unknown, on=[SERIES, "at"], how="anti")
        else:
            unknown = unknown.join(rows, on=[SERIES, "at"], how="anti")
        if not rows.height:
            raise PipelineError("Every period has a blank value, so there is nothing to learn from.", "empty")
    names = sorted(rows[SERIES].unique().to_list())
    first, last = int(rows["at"].min()), int(rows["at"].max())
    if len(names) * (last - first + 1) * (1 + len(settings.get("known", {}))) > MAX_CELLS:
        raise PipelineError(
            f"{len(names):,} series over {last - first + 1:,} periods are too many. Use longer periods."
        )
    y = np.full((len(names), last - first + 1), np.nan)
    codes = rows[SERIES].replace_strict(names, list(range(len(names))), return_dtype=pl.Int64)
    y[codes.to_numpy(), rows["at"].to_numpy() - first] = rows["value"].to_numpy()
    panel = {"names": names, "first": first, "y": y, "blank": unknown}
    if settings.get("known"):
        panel["known"] = _known_values(others, panel, settings)
    return fill_gaps(panel, settings)


def _known_values(rows: pl.DataFrame, panel: dict, settings: dict) -> dict[str, dict]:
    """The other columns as matrices like that of the target, by name.

    `x` starts at the same period. Columns known ahead can go on after the last known target: that is the plan.
    Numbers of one period are averaged, and of labels the latest counts. A label is stored as its place in `labels`,
    where a blank is a label too, because it often means "nothing". -1 or NaN: there is no such row."""
    rows = rows.drop_nulls([TIME, SERIES]).filter(pl.col(SERIES).is_in(panel["names"]))
    rows = rows.with_columns(
        pl.Series("at", period_numbers(rows[TIME], settings) - panel["first"], dtype=pl.Int64)
    )
    rows = rows.filter(pl.col("at") >= 0).sort(TIME, maintain_order=True)
    periods, count = panel["y"].shape[1], len(panel["names"])
    codes = pl.col(SERIES).replace_strict(panel["names"], list(range(count)), return_dtype=pl.Int64)
    out = {}
    for name, use in settings["known"].items():
        column = rows[name]
        if column.dtype.is_temporal() or column.dtype.is_nested():
            raise PipelineError(f"'{name}' must hold numbers, yes and no, or labels to help a forecast.")
        number = column.dtype.is_numeric() or column.dtype == pl.Boolean
        found = rows.select(codes.alias("i"), "at", pl.col(name).alias("v"))
        if number:
            found = found.with_columns(pl.col("v").cast(pl.Float64).fill_nan(None)).drop_nulls("v")
            value, labels = pl.col("v").mean(), None
        else:
            found = found.with_columns(pl.col("v").cast(pl.String).fill_null(""))
            labels = found["v"].unique().sort().to_list()
            found = found.with_columns(
                pl.col("v").replace_strict(labels, list(range(len(labels))), return_dtype=pl.Int64)
            )
            value = pl.col("v").last()
        width = periods if use != "ahead" else max(periods, int(rows["at"].max() or 0) + 1)
        if count * width > MAX_CELLS:
            raise PipelineError(f"The rows go on for {width - periods:,} periods after the last known value.")
        x = np.full((count, width), np.nan if number else -1.0)
        found = found.filter(pl.col("at") < width).group_by("i", "at", maintain_order=True).agg(value)
        x[found["i"].to_numpy(), found["at"].to_numpy()] = found["v"].to_numpy()
        out[name] = {"use": use, "labels": labels, "x": x}
    return out


def changing(panel: dict) -> list[tuple[str, str]]:
    """Columns that should never change within a series but do, each with the first such series."""
    out = []
    for name, entry in panel.get("known", {}).items():
        x = entry["x"] if entry["labels"] is None else np.where(entry["x"] < 0, np.nan, entry["x"])
        seen = ~np.isnan(x)
        low = np.where(seen, x, np.inf).min(axis=1, initial=np.inf)
        high = np.where(seen, x, -np.inf).max(axis=1, initial=-np.inf)
        if entry["use"] == "fixed" and (high > low).any():
            out.append((name, panel["names"][int((high > low).argmax())]))
    return out


def some(panel: dict, series: np.ndarray) -> dict:
    """The panel with only these series, by place."""
    out = {**panel, "names": [panel["names"][i] for i in series], "y": panel["y"][series]}
    if "known" in panel:
        out["known"] = {c: {**e, "x": e["x"][series]} for c, e in panel["known"].items()}
    return out


def fill_gaps(panel: dict, settings: dict) -> dict:
    """With `gaps` set to zero, a period without rows after the start of a series counts as 0. A period that has a row
    without a value (`blank`) stays unknown."""
    if settings["gaps"] != "zero":
        return panel
    y = panel["y"]
    started = np.logical_or.accumulate(~np.isnan(y), axis=1)
    y = np.where(np.isnan(y) & started, 0.0, y)
    place = {name: i for i, name in enumerate(panel["names"])}
    for name, at in panel["blank"].iter_rows():
        if name in place and 0 <= at - panel["first"] < y.shape[1]:
            y[place[name], at - panel["first"]] = np.nan
    return {**panel, "y": y}


def cut(panel: dict, last: int) -> dict:
    """The panel as it was known at the end of period `last`. What is known ahead stays."""
    until = max(last - panel["first"] + 1, 0)
    out = {**panel, "y": panel["y"][:, :until]}
    if "known" in panel:
        out["known"] = {
            c: e if e["use"] == "ahead" else {**e, "x": e["x"][:, :until]} for c, e in panel["known"].items()
        }
    return out


def last_period(panel: dict) -> int:
    return panel["first"] + panel["y"].shape[1] - 1


# ---------------------------------------------------------------- windows


def delay_of(settings: dict) -> int:
    """Periods between the last known value and the first one to forecast. Older splits have none."""
    return int(settings.get("delay", 0))


def reach_of(settings: dict) -> int:
    """How far after the last known value the last forecast lies."""
    return int(settings["horizon"]) + delay_of(settings)


def assign_windows(df: pl.DataFrame, settings: dict) -> np.ndarray:
    """For each row TEST for the last periods, the number of the latest window it is in, or 0 for none.

    Windows can overlap or leave gaps, so this only describes the split. The windows are cut by `window_origins`."""
    at = period_numbers(df[settings["time"]], settings)
    first, horizon = delay_of(settings) + 1, int(settings["horizon"])
    folds = np.zeros(len(at), dtype=np.int16)
    for number, origin in enumerate(window_origins(settings), 1):
        folds[(at >= origin + first) & (at < origin + first + horizon)] = number
    test = settings["last"] - (horizon if settings["test_size"] else 0)
    return np.where(at > test, core.TEST, folds).astype(np.int16)


def window_origins(settings: dict) -> list[int]:
    """The last known period before each validation window, earliest window first."""
    h, k = int(settings["horizon"]), int(settings["folds"])
    step = int(settings.get("step", h))
    end = settings["last"] - (h if settings["test_size"] else 0) - reach_of(settings)
    return [end - step * (k - 1 - f) for f in range(k)]


def window_blocks(settings: dict) -> list[int]:
    """Starts that lie within one forecast length share a block: they saw nearly the same values, so together they
    count as one piece of evidence. One number per window."""
    origins = window_origins(settings)
    return [(origins[-1] - origin) // int(settings["horizon"]) for origin in origins]


# ---------------------------------------------------------------- simple forecasts


def _last_values(y: np.ndarray) -> np.ndarray:
    known = ~np.isnan(y)
    at = np.where(known.any(axis=1), y.shape[1] - 1 - np.argmax(known[:, ::-1], axis=1), 0)
    return y[np.arange(len(y)), at] if y.shape[1] else np.full(len(y), np.nan)


def repeat_season(y: np.ndarray, season: int, horizon: int, seasons: int = 1) -> np.ndarray:
    """Each period gets the latest known value from the same place in the season.

    With more `seasons` it gets the average of that many places before it. Blanks are skipped, and where fewer than
    two of them are known, the last value is used."""
    out = np.full((len(y), horizon), np.nan)
    n = y.shape[1]
    if seasons > 1:
        for step in range(1, horizon + 1):
            latest = n - 1 + step - season * int(np.ceil(step / season))
            places = [at for at in range(latest, latest - season * seasons, -season) if at >= 0]
            if len(places) < 2:
                continue
            known = y[:, places]
            count = (~np.isnan(known)).sum(axis=1)
            out[:, step - 1] = np.where(count > 1, np.nansum(known, axis=1) / np.maximum(count, 1), np.nan)
    elif season > 1:
        for step in range(1, horizon + 1):
            for at in range(n - 1 + step - season * int(np.ceil(step / season)), -1, -season):
                missing = np.isnan(out[:, step - 1])
                if not missing.any():
                    break
                out[missing, step - 1] = y[missing, at]
    return np.where(np.isnan(out), _last_values(y)[:, None], out)


def usual_change(y: np.ndarray, season: int) -> np.ndarray:
    """How far each series usually is from its value one season earlier: the yardstick for its errors."""
    out = np.full(len(y), np.nan)
    for lag in dict.fromkeys((season, 1)):
        if y.shape[1] > lag:
            gap = np.abs(y[:, lag:] - y[:, :-lag])
            found = (~np.isnan(gap)).sum(axis=1)
            mean = np.nansum(gap, axis=1) / np.maximum(found, 1)
            out = np.where(np.isnan(out) & (found > 0) & (mean > 0), mean, out)
    size = np.nansum(np.abs(y), axis=1) / np.maximum((~np.isnan(y)).sum(axis=1), 1)
    return np.where(np.isnan(out), np.where(size > 0, size, 1.0), out)


# ---------------------------------------------------------------- exponential smoothing

_ALPHA = (0.02, 0.1, 0.2, 0.35, 0.5, 0.7, 0.9)
_BETA, _PHI, _GAMMA = (0.01, 0.1, 0.4), (1.0, 0.95, 0.85), (0.01, 0.15, 0.4, 0.8)


def _candidates(params: dict, season: int) -> np.ndarray:
    """Rows of alpha, beta, phi, gamma, has a trend, has a season."""
    trends = [] if params["trend"] == "yes" else [(0.0, 0.0, 0)]
    trends += [] if params["trend"] == "no" else [(b, p, 1) for b in _BETA for p in _PHI]
    seasons = [] if params["season"] == "yes" and season > 1 else [(0.0, 0)]
    seasons += [(g, 1) for g in _GAMMA] if params["season"] != "no" and season > 1 else []
    return np.array(
        [(a, a * b, p, g * (1 - a), t, s) for a in _ALPHA for b, p, t in trends for g, s in seasons]
    )


def _start(y: np.ndarray, trend: bool, season: int) -> tuple[float, float, np.ndarray]:
    """Level, slope and season just before the first value, by least squares over the first values."""
    known = np.flatnonzero(~np.isnan(y))
    first = known[0]
    known = known[known < first + max(4 * season, 10)]
    columns = [np.ones(len(known)), *([known - first + 1.0] if trend else [])]
    columns += [(known % season == j).astype(float) for j in range(season)] if season > 1 else []
    found = np.linalg.lstsq(np.column_stack(columns), y[known], rcond=None)[0]
    level, slope = found[0], found[1] if trend else 0.0
    cycle = found[2 if trend else 1 :] if season > 1 else np.zeros(1)
    return level + cycle.mean(), slope, cycle - cycle.mean()


def smooth(y: np.ndarray, grid: np.ndarray, season: int, horizon: int):
    """Run additive (damped) trend and season smoothing for every series and every row of `grid` at once.

    Returns squared errors (series, grid) and forecasts (series, grid, horizon)."""
    count, periods = y.shape
    alpha, beta, phi, gamma, has_trend, has_season = grid.T
    level, slope = np.zeros((count, len(grid))), np.zeros((count, len(grid)))
    cycle = np.zeros((season, count, len(grid)))
    for trend in np.unique(has_trend):
        for seasonal in np.unique(has_season):
            here = (has_trend == trend) & (has_season == seasonal)
            for i in range(count):
                a, b, c = _start(y[i], bool(trend), season if seasonal else 1)
                level[i, here], slope[i, here] = a, b
                if seasonal:
                    cycle[:, i, here] = c[:, None]
    started = np.logical_or.accumulate(~np.isnan(y), axis=1)
    total = np.zeros_like(level)
    for t in range(periods):
        place, on = t % season, started[:, t, None]
        drift = phi * slope
        error = y[:, t, None] - level - drift - cycle[place]
        error = np.where(np.isnan(error), 0.0, error)  # nothing is learned from a gap
        total += error * error
        level = np.where(on, level + drift + alpha * error, level)
        slope = np.where(on, drift + beta * error, slope)
        cycle[place] += gamma * error
    out = np.empty((count, len(grid), horizon))
    reach, power = np.zeros(len(grid)), np.ones(len(grid))
    for step in range(horizon):
        power = power * phi
        reach = reach + power
        out[:, :, step] = level + reach * slope + cycle[(periods + step) % season]
    return total, out


def _smoothing(y: np.ndarray, params: dict, season: int, horizon: int) -> tuple[np.ndarray, list[dict]]:
    """For each series, the form and strength of smoothing with the best corrected AIC on its history."""
    grid = _candidates(params, season)
    _, _, phi, _, trend, seasonal = grid.T
    size = 3 + 2 * trend + (trend * (phi < 1)) + seasonal * season  # numbers estimated from the history
    out, forms = np.empty((len(y), horizon)), []
    known = (~np.isnan(y)).sum(axis=1)
    chunk = max(1, 60_000 // len(grid))
    for start in range(0, len(y), chunk):
        part = y[start : start + chunk]
        n = known[start : start + chunk, None].astype(float)
        errors, ahead = smooth(part, grid, season, horizon)
        spread = np.nanvar(part, axis=1)[:, None] + 1e-12
        with np.errstate(divide="ignore", invalid="ignore"):
            fit = n * np.log(np.maximum(errors / n, 1e-10 * spread))
            score = fit + 2 * size + 2 * size * (size + 1) / (n - size - 1)
        allowed = (n - size - 1 > 0) & ((seasonal == 0) | (n >= 2 * season))
        score = np.where(allowed, score, np.inf)
        best = score.argmin(axis=1)
        for i, choice in enumerate(best):
            if not np.isfinite(score[i, choice]):  # too short to estimate anything
                out[start + i] = _last_values(part[i : i + 1])[0]
                forms.append({"trend": "too short", "season": False, "level": None})
                continue
            out[start + i] = ahead[i, choice]
            words = "no" if not trend[choice] else "steady" if phi[choice] == 1 else "fading"
            forms.append({"trend": words, "season": bool(seasonal[choice]), "level": float(grid[choice, 0])})
    return out, forms


# ---------------------------------------------------------------- learning from past values


def _calendar(numbers: np.ndarray, settings: dict) -> dict[str, np.ndarray]:
    """What the calendar says about each period. This is known in advance for any future period."""
    every, season = settings["every"], settings["season"]
    out: dict[str, np.ndarray] = {}
    if every != "number":
        moment = period_dates(numbers, {**settings, "period_end": False})
        if every in ("15 minutes", "30 minutes", "hour"):
            out["hour"] = moment.dt.hour().to_numpy().astype(float)
        if every in ("15 minutes", "30 minutes", "hour", "day", "weekday"):
            out["weekday"] = moment.dt.weekday().to_numpy().astype(float)
            out["day of the month"] = moment.dt.day().to_numpy().astype(float)
        if every != "year":
            out["month"] = moment.dt.month().to_numpy().astype(float)
        if every == "week":
            out["week of the year"] = moment.dt.week().to_numpy().astype(float)
    if season > 1:
        for wave in range(1, min(3, season // 2) + 1):
            angle = 2 * np.pi * wave * (numbers % season) / season
            out[f"season wave {wave} a"], out[f"season wave {wave} b"] = np.sin(angle), np.cos(angle)
    return out


def lag_count(settings: dict, params: dict, periods: int) -> int:
    chosen = int(params["lags"]) or min(max(settings["season"] + 1, 6), 28)
    return max(1, min(chosen, periods))


def _rolling(y: np.ndarray, width: int):
    """Mean, spread and number of known values over the last `width` periods, up to and including each."""
    known = ~np.isnan(y)
    filled = np.where(known, y, 0.0)
    middle = filled.sum(axis=1, keepdims=True) / np.maximum(known.sum(axis=1, keepdims=True), 1)
    filled = np.where(known, y - middle, 0.0)  # keeps the running sums exact for large values

    def window(values: np.ndarray) -> np.ndarray:
        total = np.cumsum(np.pad(values, ((0, 0), (width, 0))), axis=1)
        return total[:, width:] - total[:, :-width]

    count = window(known.astype(float))
    with np.errstate(invalid="ignore", divide="ignore"):
        mean = np.where(count > 0, window(filled) / count, np.nan)
        spread = np.sqrt(np.maximum(window(filled**2) / count - mean**2, 0.0))
    return mean + middle, spread, count


def _spread_so_far(y: np.ndarray) -> np.ndarray:
    """The spread of all known values up to and including each period. Later values must not count."""
    known = ~np.isnan(y)
    first = np.take_along_axis(y, known.argmax(axis=1)[:, None], axis=1)
    apart = np.where(known, y - first, 0.0)  # exactly 0 for as long as nothing has changed
    count = np.maximum(np.cumsum(known, axis=1), 1)
    mean = np.cumsum(apart, axis=1) / count
    return np.sqrt(np.maximum(np.cumsum(apart**2, axis=1) / count - mean**2, 0.0))


def _changes(y: np.ndarray) -> np.ndarray:
    """How often each series has got another value than the one known before, up to and including each period."""
    out = np.zeros(y.shape, int)
    for line, values in zip(out, y, strict=True):
        at = np.flatnonzero(~np.isnan(values))
        line[at[1:]] = np.diff(values[at]) != 0
    return np.cumsum(out, axis=1)


def read_known(panel: dict) -> dict[str, dict]:
    """What a model has to remember about the other columns: the middle and spread of numbers, the usual labels.
    Learned from the periods up to the end of the panel, never from the plan after it."""
    out, until = {}, panel["y"].shape[1]
    for name, entry in panel.get("known", {}).items():
        x = entry["x"][:, :until]
        if entry["labels"] is None:
            seen = x[~np.isnan(x)]
            middle, spread = (float(seen.mean()), float(seen.std())) if len(seen) else (0.0, 0.0)
            learned = {"middle": middle, "spread": spread if spread > 1e-12 * abs(middle) else 1.0}
        else:
            places, counts = np.unique(x[x >= 0].astype(int), return_counts=True)
            usual = places[np.argsort(-counts, kind="stable")]
            learned = {
                "labels": [entry["labels"][i] for i in usual[:MOST_LABELS]],
                "more": len(usual) > MOST_LABELS,
            }
        out[name] = {"use": entry["use"], **learned}
    return out


def _words(label: str) -> str:
    return label or "blank"


def _known_columns(
    panel: dict, learned: dict, season: int, series: np.ndarray, origins: np.ndarray, step: int
) -> dict[str, dict[str, np.ndarray]]:
    """What the other columns say about the period `step` after each origin, by column."""
    out: dict[str, dict[str, np.ndarray]] = {}

    def look(x: np.ndarray, at: np.ndarray) -> np.ndarray:
        inside = (at >= 0) & (at < x.shape[1])
        found = np.full(len(at), np.nan)
        found[inside] = x[series[inside], at[inside]]
        return found

    for name, known in learned.items():
        entry, mine = panel["known"][name], {}
        x, labels = entry["x"], entry["labels"]
        if (labels is None) != ("middle" in known):
            raise PipelineError(
                f"'{name}' holds {'numbers' if labels is None else 'labels'}, unlike in training."
            )
        if labels is not None:
            x = np.where(x < 0, np.nan, x)

        def add(values: np.ndarray, where: str, name=name, known=known, labels=labels, mine=mine) -> None:
            if labels is None:
                mine[f"{name}{where}"] = (values - known["middle"]) / known["spread"]
                return
            place = {label: i for i, label in enumerate(labels)}
            blank = np.isnan(values)
            for label in known["labels"]:
                mine[f"{name} = {_words(label)}{where}"] = np.where(
                    blank, np.nan, values == place.get(label, -1)
                )

        if known["use"] == "ahead":
            add(look(x, origins + step), " in the forecast period")
            add(look(x, origins), " at the start")
            if season > 1:
                back = season * int(np.ceil(step / season)) - step
                add(look(x, origins - back), " one season before")
        else:
            seen = ~np.isnan(x)
            latest = np.where(seen, np.arange(x.shape[1]), -1)
            if known["use"] == "fixed":
                add(look(x, latest.max(axis=1, initial=-1)[series]), "")
            else:
                latest = np.maximum.accumulate(latest, axis=1) if x.shape[1] else latest
                at = look(latest.astype(float), origins)
                at = np.where(np.isnan(at), -1, at).astype(int)
                add(look(x, at), ", last known")
                mine[f"{name}, periods since then"] = np.where(at < 0, np.nan, (origins - at).astype(float))
                if labels is None:
                    average = _rolling(x, max(season, 4))[0]
                    add(look(average, origins), ", average of the last season")
        out[name] = mine
    return out


# ---------------------------------------------------------------- holidays and other days with a name


def event_periods(settings: dict) -> dict[str, np.ndarray]:
    """For each name of a special day the periods it falls in, as whole numbers. Days before and after it are apart,
    because the days before Christmas are not like Christmas."""
    if not (events := settings.get("events")):
        return {}
    days: dict[str, list[np.ndarray]] = {}
    for day, name in events["days"]:
        at = np.datetime64(day, "D").astype(np.int64)
        days.setdefault(name, []).append(np.array([at]))
        for side, count, way in (("before", events["before"], -1), ("after", events["after"], 1)):
            if count:
                days.setdefault(f"days {side} {name}", []).append(at + way * np.arange(1, count + 1))
    return {
        name: _periods_of_days(np.unique(np.concatenate(found)), settings) for name, found in days.items()
    }


def _periods_of_days(days: np.ndarray, settings: dict) -> np.ndarray:
    every = settings["every"]
    if every == "weekday":
        days = days[(days + 3) % 7 < 5]
    if (seconds := EVERY[every][2]) and seconds < 86400:
        a_day = 86400 // seconds
        return (days[:, None] * a_day + np.arange(a_day)).ravel()
    dates = pl.Series(TIME, days, dtype=pl.Int64).cast(pl.Int32).cast(pl.Date)
    return np.unique(period_numbers(dates, settings))


def _event_columns(
    events: dict[str, np.ndarray], season: int, numbers: np.ndarray, step: int
) -> dict[str, np.ndarray]:
    """Whether the period `step` after each origin is a special day, and whether the periods it is compared with are."""
    if not events:
        return {}
    every = np.unique(np.concatenate(list(events.values())))
    out = {
        f"{name} in the forecast period": np.isin(numbers + step, at).astype(float)
        for name, at in events.items()
    }
    if len(events) > 1:
        out["any listed day in the forecast period"] = np.isin(numbers + step, every).astype(float)
    out["any listed day at the start"] = np.isin(numbers, every).astype(float)
    if season > 1:
        back = season * int(np.ceil(step / season)) - step
        out["any listed day one season before"] = np.isin(numbers - back, every).astype(float)
    return out


# ---------------------------------------------------------------- the table a model learns from


def past_features(
    panel: dict,
    settings: dict,
    lags: int,
    series: np.ndarray,
    origins: np.ndarray,
    calm: bool = True,
    known: dict | None = None,
):
    """One row per (series, origin, step): what was known at the end of the origin, plus the calendar.

    Values are measured from the recent level of their series, in units of its recent spread. So one model
    serves series of any size, and a rising series does not leave the range the model has seen. Returns the
    matrix, its column names, and the level and spread that turn answers back into real units.

    With `calm` the unit is at least half of the spread of all values up to and including the origin. After some
    quiet periods the recent spread is almost 0, and one sale would then count as a million units. Models from
    before this rule have no `calm` and must be asked without it. `known` is what `read_known` gave in training.
    """
    y, season, delay, reach = panel["y"], settings["season"], delay_of(settings), reach_of(settings)
    longer = settings.get("second_season", 0)
    width = max(season, 4)
    level, _, _ = _rolling(y, width)
    _, spread, _ = _rolling(y, 2 * width)
    short, _, _ = _rolling(y, min(3, width))
    at = level[series, origins]
    unit = spread[series, origins]
    if calm:
        unit = np.fmax(unit, 0.5 * _spread_so_far(y)[series, origins])
    unit = np.where(unit > 1e-6 * (np.abs(at) + 1e-6), unit, np.maximum(np.abs(at), 1.0))
    pad = max(lags, 2 * width, 2 * max(season, longer) + reach)
    padded = np.pad(y, ((0, 0), (pad, 0)), constant_values=np.nan)

    def value(back: np.ndarray | int) -> np.ndarray:
        return (padded[series, origins + pad - back] - at) / unit

    fixed = {f"value {j + 1} back": value(j) for j in range(lags)}
    fixed["average of the last 3"] = (short[series, origins] - at) / unit
    earlier = np.pad(level, ((0, 0), (width, 0)), constant_values=np.nan)[series, origins]
    fixed["change of the average"] = (at - earlier) / unit
    blocks, names, events = [], [], event_periods(settings)
    for step in range(delay + 1, reach + 1):
        columns = {**fixed, "steps ahead": np.full(len(series), float(step))}
        if season > 1:
            back = season * int(np.ceil(step / season)) - step
            columns["same season, last time"] = value(back)
            columns["same season, time before"] = value(back + season)
        if longer:
            back = longer * int(np.ceil(step / longer)) - step
            columns["same longer season, last time"] = value(back)
            columns["same longer season, time before"] = value(back + longer)
        columns |= _calendar(panel["first"] + origins + step, settings)
        columns |= _event_columns(events, season, panel["first"] + origins, step)
        for mine in _known_columns(panel, known or {}, season, series, origins, step).values():
            columns |= mine
        names = list(columns)
        blocks.append(np.column_stack(list(columns.values())))
    # rows are ordered by step within each (series, origin)
    x = np.stack(blocks, axis=1).reshape(len(series) * (reach - delay), len(names))
    return x, names, at, unit


def sources(known: dict, events: dict | None) -> dict[str, str]:
    """Which column of the table each name made by `past_features` comes from, for the names that are not from the
    past of the target or the calendar."""
    out = {}
    empty = {
        name: {"use": k["use"], "labels": None if "middle" in k else [], "x": np.zeros((1, 1))}
        for name, k in known.items()
    }
    nobody = np.zeros(0, int)
    for name, mine in _known_columns({"known": empty}, known, 2, nobody, nobody, 1).items():
        out |= dict.fromkeys(mine, name)
    for name in events or {}:
        out[f"{name} in the forecast period"] = "holidays and events"
    return out | {
        f"any listed day {w}": "holidays and events"
        for w in ("in the forecast period", "at the start", "one season before")
        if events
    }


def _planned(x: np.ndarray, names: list[str], known: dict, events: dict) -> np.ndarray:
    """Which rows are about a listed day, or about a period with another plan than at the start."""
    out, place = np.zeros(len(x), bool), {name: j for j, name in enumerate(names)}
    then = " in the forecast period"
    for name in events:
        out |= x[:, place[name + then]] == 1
    for name, column in sources(known, None).items():
        if known[column]["use"] == "ahead" and name.endswith(then):
            now, later = x[:, place[name.removesuffix(then) + " at the start"]], x[:, place[name]]
            out |= np.isfinite(now) & np.isfinite(later) & (now != later)
    return out


def _learn(panel: dict, spec: dict) -> dict:
    settings, params = spec["split"], dict(spec["params"])
    y, horizon = panel["y"], int(settings["horizon"])
    lags = lag_count(settings, params, y.shape[1])
    params.pop("lags")
    width = max(settings["season"], 4)
    _, _, count = _rolling(y, width)
    changes = _changes(y)
    # Usually an origin needs a full window of history. A short table gets by with less.
    for enough in (width, max(width // 2, 2)):
        ready = (count >= min(enough, width)) & ~np.isnan(y)
        ready &= np.cumsum(~np.isnan(y), axis=1) >= enough
        # Before the first sale the spread is 0, and nobody can say how much a change of 1 is.
        ready &= changes >= CHANGES
        series, origins = np.nonzero(ready[:, :-1])
        if len(series) * horizon >= 30:
            break
    known = read_known(panel)
    limit = max(MAX_TRAINING_ROWS // horizon, 1)
    if len(series) > limit:
        chosen = np.sort(np.random.default_rng(spec["seed"]).choice(len(series), limit, replace=False))
        series, origins = series[chosen], origins[chosen]
    if len(series):
        x, names, at, unit = past_features(panel, settings, lags, series, origins, known=known)
        ahead = np.pad(y, ((0, 0), (0, reach_of(settings))), constant_values=np.nan)
        steps = delay_of(settings) + np.arange(1, horizon + 1)
        answer = ((ahead[series[:, None], origins[:, None] + steps] - at[:, None]) / unit[:, None]).ravel()
        # A quiet first day, then a machine starts: seen from that day the jump is 80 units, and learned as such it
        # would later make forecasts of ten times the largest value ever.
        # A jump on a listed day, or when a plan changes, has a reason that the model can see, so more of it is kept.
        most = np.where(_planned(x, names, known, event_periods(settings)), 3 * FARTHEST, FARTHEST)
        use = np.abs(answer) <= most
        far, answers = int((np.abs(answer) > most).sum()), int(np.isfinite(answer).sum())
        x, answer = x[use], answer[use]
    if changes[:, :-1].max(initial=0) < CHANGES:
        raise PipelineError(
            f"The values changed less than {CHANGES} times before the first window, so this model has nothing to learn "
            "from. Use the last value or exponential smoothing.",
            "too_few",
        )
    if not len(series) or len(answer) < 20:
        raise PipelineError(
            "The history before the first window is too short for this model. Use exponential smoothing, fewer "
            "windows or a shorter horizon.",
            "too_few",
        )
    if spec["model"] == "ridge":
        x = np.nan_to_num(x)
    model = core.fit_model(spec["model"], "regression", params, x, answer, [], spec["seed"], spec["threads"])
    if far:
        model["notes"] = [
            *model["notes"],
            f"{far:,} of {answers:,} values to learn from lay more than {FARTHEST} times the usual spread away from the "
            "level before them, and were not learned. If such jumps are real, this model does not know them.",
        ]
    model |= {"lags": lags, "columns": names, "rows": len(answer), "calm": True}
    return {**model, **({"known": known} if known else {})}


def _answer(fitted: dict, x: np.ndarray) -> np.ndarray:
    return core.predict_model(fitted["model"], np.nan_to_num(x) if fitted["spec"]["model"] == "ridge" else x)


# ---------------------------------------------------------------- the whole pipeline


def _never_negative(y: np.ndarray) -> np.ndarray:
    return ~(y < 0).any(axis=1)


def _to_log(panel: dict, spec: dict) -> dict:
    if not spec["log_target"]:
        return panel
    if np.nanmin(panel["y"], initial=0.0) <= -1:
        raise PipelineError("A log target needs values above -1.")
    return {**panel, "y": np.log1p(panel["y"])}


def fit_forecaster(panel: dict, spec: dict) -> dict:
    """Learn from the panel. Models that treat each series on its own learn from the history they are given
    when they forecast, so for them only the settings are stored."""
    if spec["model"] in LEARNERS:
        model = _learn(_to_log(panel, spec), spec)
    else:
        model = {"kind": "history", "notes": []}
    return {"format": core.FORMAT, "spec": spec, "prep": [], "model": model}


def forecast(fitted: dict, panel: dict) -> tuple[np.ndarray, list[dict] | None]:
    """The next `horizon` periods, one line per series. NaN: nothing is known. They begin right after the end of the
    panel, or as many periods later as the data arrives late (`delay`)."""
    spec = fitted["spec"]
    settings, horizon = spec["split"], int(spec["split"]["horizon"])
    delay, reach, season = delay_of(settings), reach_of(settings), settings["season"]
    y = _to_log(panel, spec)["y"]
    out, forms = np.full((len(y), horizon), np.nan), None
    alive = np.flatnonzero((~np.isnan(y)).any(axis=1))
    if len(alive):
        part, params = y[alive], spec["params"]
        simple = repeat_season(part, season, reach)[:, delay:]
        if spec["model"] == "baseline":
            found = simple
        elif spec["model"] == "last_value":
            found = np.repeat(_last_values(part)[:, None], horizon, axis=1)
        elif spec["model"] == "season_average":
            length = int(params["periods"]) or season
            found = repeat_season(part, length, reach, int(params["seasons"]))[:, delay:]
        elif spec["model"] == "ets":
            found, forms = _smoothing(part, params, season, reach)
            found = found[:, delay:]
            forms = [{"series": panel["names"][i], **f} for i, f in zip(alive, forms, strict=True)]
        else:
            here = some({**panel, "y": y}, alive)
            where = np.arange(len(part)), np.full(len(part), part.shape[1] - 1)
            x, _, at, unit = past_features(
                here,
                settings,
                fitted["model"]["lags"],
                *where,
                fitted["model"].get("calm", False),
                fitted["model"].get("known"),
            )
            found = _answer(fitted, x).reshape(len(part), horizon) * unit[:, None] + at[:, None]
            found = np.where(np.isfinite(found), found, simple)
            if fitted["model"].get("calm"):  # nothing says how far a series moves that never did
                still = _changes(part)[:, -1] == 0
                found[still] = _last_values(part)[still, None]
        out[alive] = found
    if spec["log_target"]:
        out = np.expm1(np.minimum(out, 700))
    # A series that never was negative, such as sales, is not forecast below zero.
    never = _never_negative(panel["y"])
    out[never] = np.maximum(out[never], 0.0)
    return out, forms


def range_widths(errors: np.ndarray, level: float = LEVEL) -> list[float] | None:
    """Half the width of the range per step, in units of `usual_change`, from validation errors.

    `errors` has one line per series and window. The share `level` of the errors was smaller. Steps with few
    errors borrow from the others, and a range never gets narrower further ahead.
    """
    found = np.abs(errors[np.isfinite(errors).any(axis=1)])
    every = np.sort(found[np.isfinite(found)])
    if len(every) < 5:
        return None

    def quantile(values: np.ndarray) -> float:
        place = int(np.ceil((len(values) + 1) * level)) - 1
        return float(values[min(place, len(values) - 1)])

    # Few windows: the shape over the steps comes from a line through all errors, not from each step alone.
    steps = found.shape[1]
    if len(found) >= 20:
        width = np.array(
            [quantile(np.sort(c[np.isfinite(c)])) if np.isfinite(c).sum() >= 20 else np.nan for c in found.T]
        )
        width = np.where(np.isnan(width), quantile(every), width)
    else:
        means = np.array([c[np.isfinite(c)].mean() if np.isfinite(c).any() else np.nan for c in found.T])
        at, ok = np.arange(steps), np.isfinite(means)
        slope, start = np.polyfit(at[ok], means[ok], 1) if ok.sum() > 2 else (0.0, float(means[ok].mean()))
        shape = np.maximum(start + max(slope, 0.0) * at, 0.2 * every.mean())
        if not (shape > 0).all():
            return [0.0] * steps
        relative = found / shape
        width = shape * quantile(np.sort(relative[np.isfinite(relative)]))
    return np.maximum.accumulate(width).tolist()


def with_range(fitted: dict, panel: dict, values: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Lower and upper end of the range around each forecast."""
    widths = fitted.get("range")
    if widths is None:
        return np.full_like(values, np.nan), np.full_like(values, np.nan)
    half = np.array(widths) * usual_change(panel["y"], fitted["spec"]["split"]["season"])[:, None]
    low, high = values - half, values + half
    never = _never_negative(panel["y"])
    low[never] = np.maximum(low[never], 0.0)
    return low, high


def forecast_metrics(
    actual: np.ndarray, predicted: np.ndarray, unit: np.ndarray, own: dict | None = None
) -> dict[str, float]:
    """`unit` is the usual change of each series, known before the window. `own`: see `portable.own_scores`."""
    gap = predicted - actual
    use = np.isfinite(gap)
    if not use.any():
        raise PipelineError("A window has no known values to compare with. Use fewer windows.", "too_few")
    size = float(np.abs(actual[use]).sum())
    out = {
        "mae": float(np.abs(gap[use]).mean()),
        "rmse": float(np.sqrt((gap[use] ** 2).mean())),
        "mase": float((np.abs(gap) / unit[:, None])[use].mean()),
    }
    if size > 0:
        out["wape"] = float(np.abs(gap[use]).sum() / size)
    real, said = actual[use], predicted[use]
    both = np.abs(real) + np.abs(said)
    # Where both are 0 the forecast is right, so the error is 0.
    out["smape"] = float(np.mean(np.divide(2 * np.abs(said - real), both, out=0 * both, where=both > 0)))
    out["bias"] = float(gap[use].mean())
    out |= {f"quantile_{q}": core.quantile_error(real, said, q / 100) for q in (10, 90)}
    found = {name: score(real, said, None) for name, score in (own or {}).items()}
    return out | {name: value for name, value in found.items() if value is not None}


def backtest(panel: dict, spec: dict, on_fold=None, own: dict | None = None) -> dict:
    """Forecast every validation window from the periods before it, as it would have been done then.

    Returns the scores per window, and arrays of (window, series, step): actual, predicted and unit errors.
    """
    settings, own = spec["split"], core.own_scores(spec) if own is None else own
    horizon, delay = int(settings["horizon"]), delay_of(settings)
    scores, parts, fitted = [], [], None
    origins = window_origins(settings)
    for number, origin in enumerate(origins, 1):
        history = cut(panel, origin)
        fitted = fit_forecaster(history, spec)
        predicted, _ = forecast(fitted, history)
        start = origin - panel["first"] + 1 + delay
        actual = np.full_like(predicted, np.nan)
        seen = panel["y"][:, start : start + horizon]
        actual[:, : seen.shape[1]] = seen
        unit = usual_change(history["y"], settings["season"])
        scores.append(forecast_metrics(actual, predicted, unit, own))
        parts.append(
            (actual, predicted, (predicted - actual) / unit[:, None], np.repeat(unit[:, None], horizon, 1))
        )
        if on_fold:
            on_fold(number, len(origins))
    names = ("actual", "predicted", "errors", "unit")
    arrays = {k: np.stack(v) for k, v in zip(names, zip(*parts, strict=True), strict=True)}
    return {"scores": scores, "origins": origins, "last": fitted, **arrays}


def fit_final(panel: dict, spec: dict, tested: dict) -> dict:
    """Fit on all development periods, with ranges from the validation windows. When data arrives late, the periods
    right before the test were not known yet at its start, so they are left out."""
    settings = spec["split"]
    known = cut(panel, last_period(panel) - delay_of(settings)) if settings["test_size"] else panel
    fitted = fit_forecaster(known, spec)
    errors = tested["errors"]
    fitted["range"] = range_widths(errors.reshape(-1, errors.shape[-1]), settings.get("level", LEVEL))
    return fitted


def prepare_history(lf: pl.LazyFrame, spec: dict, code: Any = None) -> pl.DataFrame:
    """Read rows as the training rows were read. Unlike in other tasks, filters apply here too: the rows are
    history to learn from, not questions that each need an answer."""
    plain = core.prepare_for_scoring(lf, {**spec, "steps": []}, code)
    return core.apply_steps(plain, spec["steps"], code=code)[0]


def used_ahead(spec: dict) -> list[str]:
    """The columns whose values this model needs for the periods to forecast."""
    can = "ahead" in READS.get(spec["model"], ())
    return [c for c, use in spec["split"].get("known", {}).items() if use == "ahead" and can]


def _plan(panel: dict, spec: dict) -> dict[str, np.ndarray]:
    """The values of the columns known ahead in the periods to forecast: one line per series."""
    settings, start = spec["split"], panel["y"].shape[1] + delay_of(spec["split"])
    out = {}
    for name in used_ahead(spec):
        entry = panel["known"][name]
        x = entry["x"] if entry["labels"] is None else np.where(entry["x"] < 0, np.nan, entry["x"])
        part = x[:, start : start + int(settings["horizon"])]
        out[name] = np.pad(part, ((0, 0), (0, settings["horizon"] - part.shape[1])), constant_values=np.nan)
    return out


def check_plan(panel: dict, spec: dict) -> None:
    """Refuse a forecast when a column known ahead has no value in a period to forecast. A guess for it would hide
    that the plan is missing."""
    settings = spec["split"]
    for name, values in _plan(panel, spec).items():
        absent = np.isnan(values)
        if not absent.any():
            continue
        line = int(absent.any(axis=1).argmax())
        steps = np.flatnonzero(absent[line])
        ends = last_period(panel) + delay_of(settings) + 1 + steps[[0, -1]]
        said = [str(d).removesuffix(" 00:00:00") for d in period_dates(ends, settings)]
        when = said[0] if said[0] == said[1] else f"{said[0]} to {said[1]}"
        who = f" for {panel['names'][line]}" if settings.get("group") else ""
        others = int(absent.any(axis=1).sum()) - 1
        raise PipelineError(
            f"Plan missing{who}, {when}: '{name}' has no value there"
            + (f", and neither for {others:,} other series" if others else "")
            + f". Add rows for the periods to forecast, with '{name}' filled in and '{spec['target']}' left blank.",
            "plan_missing",
        )


def change_plan(panel: dict, spec: dict, plan: dict) -> dict:
    """The panel with other values for the periods to forecast: one value per column, for all of them."""
    settings, known = spec["split"], dict(panel.get("known", {}))
    start, horizon = panel["y"].shape[1] + delay_of(settings), int(settings["horizon"])
    for name, value in plan.items():
        if name not in used_ahead(spec):
            can = ", ".join(used_ahead(spec)) or "none"
            raise PipelineError(
                f"'{name}' is not a column that this model knows in advance. Those are: {can}."
            )
        entry = known[name]
        if entry["labels"] is None:
            try:
                number = float({"yes": 1, "true": 1, "no": 0, "false": 0}.get(str(value).lower(), value))
            except (TypeError, ValueError):
                number = np.nan
            if not np.isfinite(number):
                raise PipelineError(f"'{name}' holds numbers, so '{value}' does not fit.")
            labels = None
        else:
            text = "" if value is None else str(value)
            labels = entry["labels"] if text in entry["labels"] else [*entry["labels"], text]
            number = labels.index(text)
        more = max(start + horizon - entry["x"].shape[1], 0)
        x = np.pad(entry["x"], ((0, 0), (0, more)), constant_values=np.nan if labels is None else -1.0)
        x[:, start : start + horizon] = number
        known[name] = {**entry, "labels": labels, "x": x}
    return {**panel, "known": known}


def plan_checksum(panel: dict, spec: dict) -> str | None:
    """A checksum of the plan behind a forecast, so that later nobody has to guess which one it was."""
    plan = _plan(panel, spec)
    if not plan:
        return None
    lines = [f"{last_period(panel)}|{delay_of(spec['split'])}|{spec['split']['horizon']}", *panel["names"]]
    for name in sorted(plan):
        labels = panel["known"][name]["labels"]
        values = plan[name].ravel().tolist()
        lines += [name, *(labels[int(v)] if labels else repr(v) for v in values)]
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()


def _known_notes(panel: dict, fitted: dict) -> list[str]:
    """What the model can't know about the plan: labels it never met, and a list of holidays that has ended."""
    spec, notes = fitted["spec"], []
    learned = fitted["model"].get("known") or {}
    for name, values in _plan(panel, spec).items():
        if (labels := panel["known"][name]["labels"]) is None or learned.get(name, {}).get("more", True):
            continue
        met = set(learned[name]["labels"])
        new = sorted({labels[int(v)] for v in np.unique(values[~np.isnan(values)])} - met)
        if new:
            listed = ", ".join(f"'{_words(n)}'" for n in new[:5])
            notes.append(
                f"The plan has values of '{name}' that the model never met: {listed}. It treats them as nothing."
            )
    events = spec["split"].get("events")
    if events and spec["model"] in READS and spec["split"]["every"] != "number":
        ends = last_period(panel) + reach_of(spec["split"])
        end = period_dates(np.array([ends]), spec["split"]).cast(pl.Date)[0]
        latest = max(day for day, _ in events["days"])
        if (end - date.fromisoformat(latest)).days > 200:
            notes.append(
                f"The list of holidays and events ends on {latest}. Later ones are not known to the model. Train "
                "again with a longer list."
            )
    return notes


def forecast_rows(
    fitted: dict, df: pl.DataFrame, plan: dict | None = None, whole: bool = True
) -> tuple[pl.DataFrame, dict, list[str]]:
    """The forecast for prepared rows: one row per series and period. Also the panel, and notes.

    Columns known ahead need rows for the periods to forecast, with a blank target. `plan` gives them another value,
    the same for all periods and series. Without `whole` a plan with holes is no reason to refuse."""
    spec = fitted["spec"]
    settings, target = spec["split"], spec["target"]
    panel, horizon = build_panel(df, settings, target), int(settings["horizon"])
    y, notes = panel["y"], partial_period(df, settings, target)
    recent = y[:, -max(horizon, settings["season"]) :]
    ended = np.isnan(recent).all(axis=1)
    if ended.any():
        names = [n for n, e in zip(panel["names"], ended, strict=True) if e]
        notes.append(
            f"{len(names):,} series have no recent values and get no forecast: {', '.join(names[:5])}"
            + (" and others." if len(names) > 5 else ".")
        )
        panel = some(panel, np.flatnonzero(~ended))
    if plan:
        panel = change_plan(panel, spec, plan)
    if whole:
        check_plan(panel, spec)
    notes += _known_notes(panel, fitted)
    notes += _history_notes(panel, settings)
    values, _ = forecast(fitted, panel)
    notes += far_values(panel, values)
    low, high = with_range(fitted, panel, values)
    count = len(panel["names"])
    ahead = np.arange(1, horizon + 1) + last_period(panel) + delay_of(settings)
    when = period_dates(np.tile(ahead, count), settings)
    columns = [when.alias(settings["time"])]
    if group := settings.get("group"):
        columns.insert(
            0, pl.Series(group, np.repeat(np.array(panel["names"], dtype=object), horizon), dtype=pl.String)
        )
    columns.append(pl.Series(target, values.ravel()))
    if fitted.get("range") is not None:
        columns += [pl.Series(f"{target}_low", low.ravel()), pl.Series(f"{target}_high", high.ravel())]
    return pl.DataFrame(columns), panel, notes


def blank_values(panel: dict, settings: dict) -> list[str]:
    """What happened to periods that have a row without a value."""
    inside = panel["blank"].filter(
        pl.col(SERIES).is_in(panel["names"]) & pl.col("at").is_between(panel["first"], last_period(panel))
    )
    if not (count := inside.height):
        return []
    why = "a sum with an unknown part is not known" if settings["combine"] == "sum" else "blank is not zero"
    some = (
        "1 period has a row without a value. It counts"
        if count == 1
        else f"{count:,} periods have rows without a value. They count"
    )
    return [f"{some} as unknown, because {why}."]


def far_values(panel: dict, values: np.ndarray) -> list[str]:
    """A note about forecasts far above everything that was ever seen."""
    known = np.nan_to_num(np.abs(panel["y"])).max(axis=1, initial=0.0)
    far = (np.nan_to_num(np.abs(values)).max(axis=1, initial=0.0) > 10 * known) & (known > 0)
    if not far.any():
        return []
    names = [n for n, f in zip(panel["names"], far, strict=True) if f]
    return [
        f"The forecast is more than 10 times the largest known value: {', '.join(names[:5])}"
        + (f" and {len(names) - 5:,} others" if len(names) > 5 else "")
        + ". Do not rely on it. Compare with another model."
    ]


def _history_notes(panel: dict, settings: dict) -> list[str]:
    """What makes a forecast less certain than its range says: a short history, or one that stopped early."""

    def some(chosen: np.ndarray) -> str:
        names = [n for n, c in zip(panel["names"], chosen, strict=True) if c]
        return ", ".join(names[:5]) + (f" and {len(names) - 5:,} others" if len(names) > 5 else "")

    known, notes, season = np.isfinite(panel["y"]), [], settings["season"]
    if not known.size:
        return []
    ends = known.shape[1] - 1 - known[:, ::-1].argmax(axis=1)
    length, late = ends - known.argmax(axis=1) + 1, known.shape[1] - 1 - ends
    need = 2 * season if season > 1 else 8
    if (short := length < need).any():
        why = f"two full seasons ({need} periods)" if season > 1 else f"{need} periods"
        notes.append(
            f"The history is shorter than {why}, so the forecast and its range are less reliable: "
            f"{some(short)}. Send the whole history, not only recent rows."
        )
    if (stopped := late > 0).any():
        notes.append(
            f"The history stops up to {int(late.max())} periods before that of other series: {some(stopped)}. "
            "The range does not allow for that gap."
        )
    return notes


def partial_period(df: pl.DataFrame, settings: dict, target: str | None = None) -> list[str]:
    """Notes about sums: periods with a blank value, and a last period that looks unfinished and so too low. Rows of a
    plan come after the last known `target` and do not count."""
    if settings["combine"] != "sum" or settings["every"] in ("number", "15 minutes", "30 minutes", "hour"):
        return []
    moments = df[settings["time"]].drop_nulls()
    if target:
        moments = moments.filter(moments <= df.filter(pl.col(target).is_not_null())[settings["time"]].max())
    days = moments.cast(pl.Date).unique().sort()
    if days.len() < 3:
        return []
    if settings["every"] in ("day", "weekday"):
        if not isinstance(moments.dtype, pl.Datetime):
            return []
        ends = (
            moments.to_frame(TIME)
            .group_by(pl.col(TIME).dt.date().alias("day"))
            .agg(pl.col(TIME).max().dt.time())
        )
        ends = ends.sort("day")
        last, day = ends[TIME][-1], ends["day"][-1]
        if (ends[TIME][:-1] > last).mean() < 0.9:
            return []
        return [
            f"The last day, {day}, ends at {last:%H:%M}, earlier than nearly all days before it, so its total may be too "
            f'low. To leave out the last day, add a filter step: {settings["time"]} < date("{day}").'
        ]
    usual, last = int(np.median(np.diff(_days(days)))), days[-1]
    if usual == 1 and last.weekday() == 4 and not (days.dt.weekday() > 5).any():
        usual = 3  # after a Friday comes a Monday
    ahead = pl.Series(TIME, [last, last + timedelta(days=usual)], dtype=pl.Date)
    now, later = period_numbers(ahead, settings)
    if now != later:
        return []
    return [
        f"The last {settings['every']} ends early, on {last}, so its total may be too low. Leave it out with a "
        "filter step if it is not complete."
    ]


def cross_validate_rows(df: pl.DataFrame, spec: dict) -> tuple[dict, dict]:
    """From prepared rows to validation results and the final fit. Used by exports."""
    panel = build_panel(df, spec["split"], spec["target"])
    # Rows with no value at all at the end of the development periods still count as time that passed.
    end = window_origins(spec["split"])[-1] + reach_of(spec["split"])
    panel = reach(panel, end, spec["split"])
    tested = backtest(panel, spec)
    return tested, fit_final(panel, spec, tested)


def reach(panel: dict, last: int, settings: dict) -> dict:
    """Extend the panel with unknown periods up to `last`."""
    more = last - last_period(panel)
    if more <= 0:
        return panel
    return fill_gaps(
        {**panel, "y": np.pad(panel["y"], ((0, 0), (0, more)), constant_values=np.nan)}, settings
    )
