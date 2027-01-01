"""Forecasting: from rows with a date to the next periods of one or many series.

RULE: the same as for portable.py, which is the only file this one may use. Both are stored with every
forecasting run and copied unchanged into its export.

A table becomes a panel: one line per series, one column per period, NaN where nothing is known. A forecast
is always made from a history, so the same function serves validation, the final test and new data. Nothing
a function here returns for a period can depend on values after the end of the history it was given.
"""

from __future__ import annotations

import hashlib
import itertools
import re
from datetime import date, timedelta
from functools import partial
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
MOST_PARTS = 50_000  # series that can be added up to totals
ALL = "all"  # the name of the total of every series
MOST_LABELS = 20  # labels of a known column that count on their own; the others count as one
MOST_PAST = 512  # past values that a network over the whole past reads
LAST_DIGITS = 1e-9  # changes below this share of the level come from rounding
CHANGES = 6  # a learned model needs starts by which the series has changed this often

# name: (periods in a season, name of the season, seconds for periods shorter than a day)
EVERY: dict[str, tuple[int, str, int | None]] = {
    "second": (60, "minute", 1),
    "10 seconds": (6, "minute", 10),
    "minute": (60, "hour", 60),
    "5 minutes": (288, "day", 300),
    "10 minutes": (144, "day", 600),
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
WITHIN_A_DAY = tuple(name for name, (_, _, seconds) in EVERY.items() if seconds and seconds < 86400)
FINE = WITHIN_A_DAY[:5]  # periods that also get the minute they lie in as an input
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
    "ets": {
        "label": core.called(core.OWN, "Exponential smoothing"),
        "params": {"trend": "auto", "season": "auto"},
    },
    "arima": {
        "label": core.called(core.OWN, "ARIMA (past values and errors)"),
        "params": {"orders": "auto", "season": "auto"},
    },
    "related": {"label": core.called(core.OWN, "Related series (VAR)"), "params": {"lags": 0}},
    "ridge": {
        "label": core.called("scikit-learn", "Ridge regression on past values"),
        "params": {"lags": 0, "alpha": 1.0, "l1_share": 0.0},
    },
    "lightgbm": {
        "label": core.called("LightGBM", "Gradient-boosted trees on past values"),
        "params": _boosted("lightgbm"),
        "choices": _TREES,
    },
    "xgboost": {
        "label": core.called("XGBoost", "Gradient-boosted trees on past values (can use an NVIDIA GPU)"),
        "params": _boosted("xgboost"),
        "choices": {**_TREES, "device": core.MODELS["xgboost"]["choices"]["device"]},
    },
    "catboost": {
        "label": core.called("CatBoost", "Gradient-boosted trees on past values"),
        "params": _boosted("catboost"),
        "choices": _TREES,
        "extra": "catboost",
    },
    "neural_network": {
        "label": core.called(core.OWN, "Neural network on past values"),
        "params": {
            "lags": 0,
            "objective": "absolute",
            "quantile": 0.5,
            "layers": 2,
            "units": 64,
            "alpha": 0.01,
            "learning_rate": 0.001,
            "max_epochs": 100,
        },
        "choices": _TREES,
    },
    "past_network": {
        "label": core.called("PyTorch", "Neural network on the whole past"),
        "params": {
            "lags": 0,
            "objective": "absolute",
            "quantile": 0.5,
            "units": 128,
            "dropout": 0.1,
            "learning_rate": 0.001,
            "max_epochs": 200,
            "seeds": 1,
        },
        "choices": _TREES,
    },
    "custom_network": {
        "label": core.MODELS["custom_network"]["label"],
        "params": {"lags": 0, **core.model_settings("custom_network", "regression")},
        "choices": {
            **{k: v for k, v in core.MODELS["custom_network"]["choices"].items() if k != "class_weight"},
            "objective": ["drawn", "squared", "huber", "absolute", "quantile"],
        },
    },
    "pretrained": {
        "label": core.called("Chronos", "Pretrained model (Chronos-3 Synth, tiny)"),
        "params": {"lags": 0, "objective": "absolute", "quantile": 0.5},
        "choices": {"objective": ["absolute", "quantile"]},
    },
    # Settings of a member are written with its name in front, such as "arima.orders".
    "average": {"label": "Average of several models", "params": {"models": ["ets", "arima"]}},
}
NETWORKS = {
    "neural_network",
    "past_network",
    "custom_network",
}  # they need numbers of about the same size, and no blanks
ALONE = ("average", "custom_network")  # these cannot be part of an average
LEARNERS = {
    "ridge",
    "lightgbm",
    "xgboost",
    "catboost",
} | NETWORKS  # one model for all series; the others treat each on its own
# When the value of another column is known, and which models can use such a column.
KNOWN = {
    "ahead": "in advance, for the periods to forecast",
    "until_now": "only afterwards",
    "fixed": "it never changes for a series",
}
READS: dict[str, tuple[str, ...]] = dict.fromkeys(LEARNERS, tuple(KNOWN)) | {
    "arima": ("ahead",),
    "related": ("until_now",),
    "pretrained": ("ahead", "until_now"),
}
MOST_READ, USUALLY_READ = 8192, 2048  # past values that the pretrained model reads


def members_of(spec: dict) -> list[dict]:
    """The models behind a spec, each as a spec of its own: those of an average, or the one."""
    if spec["model"] != "average":
        return [spec]
    given = spec["params"]
    return [
        {**spec, "model": m, "params": {k: given[f"{m}.{k}"] for k in FORECASTERS[m]["params"]}}
        for m in given["models"]
    ]


def reads(spec: dict) -> set[str]:
    """Which columns a model can use, by when their values are known. An average uses what any member uses."""
    several = bool(spec["split"].get("group"))  # related series read each other, not further columns
    kinds = [one["model"] for one in members_of(spec) if not (several and one["model"] == "related")]
    return {use for kind in kinds for use in READS.get(kind, ())}


def named(spec: dict) -> str:
    """What to call a model, such as "Average of smoothing and ARIMA"."""
    if spec["model"] != "average":
        return FORECASTERS[spec["model"]]["label"]
    names = [
        SHORT.get(m) or FORECASTERS[m]["label"].partition(" (")[0].lower() for m in spec["params"]["models"]
    ]
    return f"Average of {', '.join(names[:-1])} and {names[-1]}"


SHORT = {
    "ets": "smoothing",
    "arima": "ARIMA",
    "related": "related series",
    "ridge": "ridge regression",
    "lightgbm": "LightGBM",
    "xgboost": "XGBoost",
    "catboost": "CatBoost",
    "neural_network": "neural network",
    "past_network": "network on the whole past",
    "pretrained": "pretrained model",
    "baseline": "the last season",
    "last_value": "the last value",
    "season_average": "the last seasons averaged",
}


def _check_average(params: dict) -> dict:
    """The members, and every setting of every member."""
    names = params.get("models") or FORECASTERS["average"]["params"]["models"]
    names = (
        [n for n in names.replace("+", ",").replace(" ", ",").split(",") if n]
        if isinstance(names, str)
        else list(names)
    )
    fitting = [m for m in FORECASTERS if m not in ALONE]
    if wrong := [str(n) for n in names if n not in fitting]:
        raise PipelineError(f"An average cannot use {', '.join(wrong)}. Choose from: {', '.join(fitting)}.")
    if not 2 <= len(names) <= 3 or len(set(names)) < len(names):
        raise PipelineError("An average needs two or three different models.")
    own: dict[str, dict] = {n: {} for n in names}
    for key, value in params.items():
        member, dot, setting = key.partition(".")
        if key == "models":
            continue
        if not dot or member not in own:
            raise PipelineError(
                f"An average has no setting '{key}'. Write the model in front, such as {names[0]}.setting, and use only "
                f"models in the average: {', '.join(names)}."
            )
        own[member][setting] = value
    return {"models": names} | {f"{n}.{k}": v for n in names for k, v in check_forecaster(n, own[n]).items()}


def check_forecaster(name: str, params: dict) -> dict:
    """Fill in defaults and reject unknown models and settings."""
    if name not in FORECASTERS:
        raise PipelineError(f"Model '{name}' cannot forecast. Use one of: {', '.join(FORECASTERS)}.")
    if name == "average":
        return _check_average(params)
    entry = FORECASTERS[name]
    unknown = set(params) - set(entry["params"])
    if name == "custom_network":  # settings of its blocks are checked against the drawing
        unknown = {k for k in unknown if "." not in k}
    if unknown:
        allowed = ", ".join(entry["params"]) or "none"
        raise PipelineError(
            f"{entry['label']} has no setting {', '.join(sorted(unknown))}. Settings: {allowed}."
        )
    if name == "custom_network":  # its usual step size follows the optimizer
        rest = {k: v for k, v in params.items() if k != "lags"}
        params = {"lags": params.get("lags", 0), **core.check_model(name, "regression", rest)}
    params = {**entry["params"], **params}
    for key in {"trend", "season"} & set(params):
        if params[key] not in ("auto", "yes", "no"):
            raise PipelineError(f"{key} must be auto, yes or no.")
    for key, allowed in entry.get("choices", {}).items():
        if name == "pretrained" and params[key] == "squared":
            raise PipelineError(
                "The pretrained model gives the middle or a level, not the average. Use the objective absolute or quantile."
            )
        if params[key] not in allowed:
            raise PipelineError(f"{key} must be one of: {', '.join(allowed)}.")
    if "orders" in params:
        orders = read_orders(params["orders"])
        params["orders"] = ",".join(map(str, orders)) if orders else "auto"
        if orders and any(orders[3:]) and params["season"] == "no":
            raise PipelineError("The last three orders are for the season, so season can't be no.")
    lags = params.get("lags", 0)
    most = {
        "related": MOST_RELATED_LAGS,
        "past_network": MOST_PAST,
        "custom_network": MOST_PAST,
        "pretrained": MOST_READ,
    }.get(name, 400)
    if not isinstance(lags, int | float) or not float(lags).is_integer() or not 0 <= lags <= most:
        raise PipelineError(f"lags must be a whole number from 0 (automatic) to {most}.")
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
    # The longest period that is not longer than the usual distance. Clocks are not exact, so a hair less is enough.
    fits = [name for name in WITHIN_A_DAY if usual * 86400 >= 0.98 * EVERY[name][2]]
    return fits[-1] if fits else "second"


def longer_season(every: str, season: int) -> tuple[str, int] | None:
    """The natural season after this one, by name and in periods: hours follow the day and also the week, minutes the
    hour and also the day."""
    seconds = EVERY[every][2]
    if not seconds or seconds >= 86400:
        return None
    names = (("hour", 3600), ("day", 86400), ("week", 7 * 86400))
    for name, length in names if every in FINE else names[2:]:
        if season < length // seconds <= MAX_SEASON and length // seconds % season == 0:
            return name, length // seconds
    return None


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


def _hour_twice(rows: pl.DataFrame, zone: str) -> tuple[pl.DataFrame, int]:
    """When the clocks go back, the same hour comes twice and shows the same times. The two values of a series are
    averaged, and only there: other rows of the same moment are a question for the user."""
    moment = pl.col(TIME).cast(pl.Datetime("us"))
    unsure = moment.dt.replace_time_zone(zone, ambiguous="null", non_existent="null").is_null()
    unsure &= core.there(moment, zone).is_not_null()  # so it is not a time that was left out in spring
    late = rows.with_columns(__late=unsure & pl.struct(SERIES, "at").is_duplicated())
    some = late.filter("__late").drop("__late")
    if not some.height or (some.group_by(SERIES, TIME).len()["len"] > 2).any():
        return rows, 0
    one = some.group_by(SERIES, "at", maintain_order=True).agg(pl.col(TIME).first(), pl.col("value").mean())
    return pl.concat([late.filter(~pl.col("__late")).drop("__late"), one.select(rows.columns)]), some.height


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
    again = 0
    if settings.get("zone") and not settings["combine"]:
        rows, again = _hour_twice(rows, settings["zone"])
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
    panel = {"names": names, "first": first, "y": y, "blank": unknown, "twice": again}
    if settings.get("known"):
        panel["known"] = _known_values(others, panel, settings)
    if settings.get("levels"):
        panel["levels"] = _level_values(df, names, settings)
    return fill_gaps(panel, settings)


def _level_values(df: pl.DataFrame, names: list[str], settings: dict) -> dict[str, list[str]]:
    """For each column to add up by, where each series belongs. Every series counts once, so it has one place."""
    group, out = settings["group"], {}
    for column in settings["levels"]:
        rows = df.select(
            pl.col(group).cast(pl.String).alias(SERIES), pl.col(column).cast(pl.String).alias("v")
        )
        found = rows.drop_nulls().unique().sort(SERIES, "v").group_by(SERIES, maintain_order=True).agg("v")
        twice = found.filter(pl.col("v").list.len() > 1)
        if twice.height:
            raise PipelineError(
                f"'{twice[SERIES][0]}' lies in more than one {column}: {', '.join(twice['v'][0][:3])}. It would count "
                f"twice, so there are no totals by '{column}'. Give each place a series of its own, such as "
                f"{column} and {group} joined in one column.",
                "two_places",
            )
        place = dict(found.with_columns(pl.col("v").list.first()).iter_rows())
        out[column] = [place.get(name, "") for name in names]
    return out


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
    if "levels" in panel:
        out["levels"] = {c: [values[i] for i in series] for c, values in panel["levels"].items()}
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


def _noise(y: np.ndarray) -> np.ndarray:
    """Up to where a change is no change: sums such as 0.1 + 0.2 + 0.3 differ in their last digits from time to time.
    From the values up to and including each period, so later ones do not count."""
    return LAST_DIGITS * np.maximum.accumulate(np.where(np.isnan(y), 0.0, np.abs(y)), axis=1)


def usual_change(y: np.ndarray, season: int) -> np.ndarray:
    """How far each series usually is from its value one season earlier: the yardstick for its errors."""
    out = np.full(len(y), np.nan)
    for lag in dict.fromkeys((season, 1)):
        if y.shape[1] > lag:
            gap = np.abs(y[:, lag:] - y[:, :-lag])
            gap[gap <= _noise(y)[:, lag:]] = 0.0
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
        if every in FINE:
            out["minute"] = moment.dt.minute().to_numpy().astype(float)
        if every in WITHIN_A_DAY:
            out["hour"] = moment.dt.hour().to_numpy().astype(float)
        if every in (*WITHIN_A_DAY, "day", "weekday"):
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
    for line, values, noise in zip(out, y, _noise(y), strict=True):
        at = np.flatnonzero(~np.isnan(values))
        line[at[1:]] = np.abs(np.diff(values[at])) > noise[at[1:]]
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


def learning_rows(panel: dict, spec: dict) -> dict:
    """The table that a model learns from: `x` with its `names`, the `answer` in units of the recent spread, and the start
    that each row belongs to."""
    settings = spec["split"]
    y, horizon = panel["y"], int(settings["horizon"])
    lags = lag_count(settings, spec["params"], y.shape[1])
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
    notes = []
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
        if jumps := int((np.isfinite(answer) & ~use).sum()):
            notes.append(
                f"{jumps:,} of {int(np.isfinite(answer).sum()):,} changes in the history were over {FARTHEST} times the "
                "usual spread, and the model did not learn from them. So it does not expect jumps that large."
            )
        x, answer = x[use], answer[use]
        starts = np.repeat(origins, horizon)[use]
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
    out = {"x": x, "names": names, "answer": answer, "starts": starts, "lags": lags}
    return out | {"known": known, "notes": notes}


def _learn(panel: dict, spec: dict) -> dict:
    if on_whole_past(spec):
        return _learn_whole(panel, spec)
    settings, params = spec["split"], {k: v for k, v in spec["params"].items() if k != "lags"}
    made = learning_rows(panel, spec)
    x, names, answer, known = (made[k] for k in ("x", "names", "answer", "known"))
    if spec["model"] in NETWORKS:
        wash = _learn_wash(x)
        parts = latest_starts(made["starts"], reach_of(settings))
        if spec["model"] == "custom_network":
            state = [{"kind": "number", "name": name} for name in washed_names(names, wash)]
            one = {**spec, "task": "regression", "params": params}
            model = core.network_engine().fit(one, _washed(x, wash), answer, state, inner=lambda k: [parts])
        else:
            model = _fit_network(params, _washed(x, wash), answer, parts, spec["seed"])
        model["wash"] = wash
    else:
        x = np.nan_to_num(x) if spec["model"] == "ridge" else x
        model = core.fit_model(
            spec["model"], "regression", params, x, answer, [], spec["seed"], spec["threads"]
        )
    model["notes"] = [*model["notes"], *made["notes"]]
    model |= {"lags": made["lags"], "columns": names, "rows": len(answer), "calm": True}
    return {**model, **({"known": known} if known else {})}


def _answer(fitted: dict, x: np.ndarray) -> np.ndarray:
    if "past" in fitted["model"]:
        nets = [fitted["model"], *fitted["model"].get("others", [])]
        return sum(core.network_engine().predict(net, x) for net in nets) / len(nets)
    if "wash" in fitted["model"]:
        x = _washed(x, fitted["model"]["wash"])
    return core.predict_model(fitted["model"], np.nan_to_num(x) if fitted["spec"]["model"] == "ridge" else x)


# ---------------------------------------------------------------- networks on the whole past

FEWEST_STRETCHES = 200
MOST_STRETCHES = 100_000
MOST_NUMBERS = 60_000_000  # in all stretches together


def whole_past(
    units: int = 128, dropout: float = 0.1, objective: str = "absolute", level: float = 0.5
) -> dict:
    """The ready-made network over the whole past, as a drawing. It is TiDE (Das and others, 2023): dense layers read
    everything and give each period ahead a line of numbers, what is known in advance about a period stands beside its
    line, and a straight path leads from the past to the answer."""
    nodes = [
        ("everything", "input", {}),
        ("dense_1", "dense", {"units": units}),
        ("dropout_1", "dropout", {"rate": dropout}),
        ("dense_2", "dense", {"units": units}),
        ("periods", "per_step", {"size": 8}),
        ("known", "readings", {"part": "ahead"}),
        ("beside", "join", {"how": "beside"}),
        ("dense_3", "dense", {"units": 32}),
        ("past", "readings", {"part": "past"}),
        ("row", "pool", {"how": "all"}),
        ("straight", "per_step", {"size": 1}),
        ("both", "join", {"how": "beside"}),
        ("output", "output", {"loss": objective, "level": level}),
    ]
    edges = [
        "everything",
        "dense_1",
        "dropout_1",
        "dense_2",
        "periods",
        "beside",
        "dense_3",
        "both",
        "output",
    ]
    lines = [list(pair) for pair in itertools.pairwise(edges)]
    lines += [["known", "beside"], ["past", "row"], ["row", "straight"], ["straight", "both"]]
    return {
        "format": 1,
        "nodes": [{"id": key, "kind": kind, "settings": s} for key, kind, s in nodes],
        "edges": lines,
    }


def drawn_for_whole(graph: dict) -> bool:
    """Whether a drawing reads the past in order. Any other one works on the table of the trees."""
    parts = [graph, *(graph.get("blocks") or {}).values()]
    return any(n.get("kind") in ("readings", "per_step") for part in parts for n in part.get("nodes") or [])


def on_whole_past(spec: dict) -> bool:
    if spec["model"] != "custom_network":
        return spec["model"] == "past_network"
    return bool(spec.get("networks")) and drawn_for_whole(spec["networks"][spec["params"]["network"]])


def past_count(settings: dict, given: int, periods: int) -> int:
    """How many past values a stretch has: a week of hours, three years of months, else three seasons."""
    usual = {"hour": 168, "month": 36}.get(settings["every"]) or 3 * max(settings["season"], 1)
    return max(2, min(int(given) or min(max(usual, 24), MOST_PAST), periods))


def _yearly(settings: dict, periods: int) -> bool:
    """Whether the history is long enough to tell summer from winter, where the season does not say it already."""
    a_year = {"day": 365, "weekday": 261, "week": 52}
    a_year |= {name: 365 * 86400 // EVERY[name][2] for name in WITHIN_A_DAY}
    return settings["every"] in a_year and periods >= 2 * a_year[settings["every"]]


def stretches(panel: dict, settings: dict, about: dict, series: np.ndarray, origins: np.ndarray):
    """One row per (series, origin): its past in order, and what is known about the periods to forecast.

    Each past is moved to average 0 and spread 1, with the smallest unit of `past_features`; a blank counts as the
    average. `about` holds how many past values there are, whether the year counts, and what `read_known` gave. Returns
    the matrix, the names of its columns, and the level and unit that turn answers back."""
    y, horizon, past = panel["y"], int(settings["horizon"]), about["past"]
    rows, back = np.arange(len(series))[:, None], np.arange(past)
    padded = np.pad(y, ((0, 0), (past, 0)), constant_values=np.nan)
    x = padded[series[:, None], origins[:, None] + past - back]
    held = ~np.isnan(x)
    count = np.maximum(held.sum(axis=1, keepdims=True), 1)
    at = np.where(held, x, 0.0).sum(axis=1, keepdims=True) / count
    spread = np.sqrt((np.where(held, x - at, 0.0) ** 2).sum(axis=1, keepdims=True) / count)
    unit = np.fmax(spread, 0.5 * _spread_so_far(y)[series, origins][:, None])
    unit = np.where(unit > 1e-6 * (np.abs(at) + 1e-6), unit, np.maximum(np.abs(at), 1.0))
    blocks, names = [(x - at) / unit], [f"value_back_{i + 1}" for i in back]

    steps = delay_of(settings) + np.arange(1, horizon + 1)
    numbers = panel["first"] + origins[:, None] + steps
    ahead: dict[str, np.ndarray] = {
        "how far": np.broadcast_to(np.arange(1, horizon + 1) / horizon, numbers.shape)
    }
    seasons = {"season": settings["season"], "longer season": settings.get("second_season", 0)}
    turns = {name: (numbers % length) / length for name, length in seasons.items() if length > 1}
    if about["yearly"]:
        days = period_dates(numbers.ravel(), {**settings, "period_end": False}).dt.ordinal_day().to_numpy()
        turns["year"] = days.reshape(numbers.shape) / 365.25
    for name, turn in turns.items():
        for wave in range(1, min(3, max(seasons.get(name, 6) // 2, 1)) + 1):
            ahead[f"{name} wave {wave} a"] = np.sin(2 * np.pi * wave * turn)
            ahead[f"{name} wave {wave} b"] = np.cos(2 * np.pi * wave * turn)
    for name, listed in event_periods(settings).items():
        ahead[name] = np.isin(numbers, listed).astype(float)
    alone: dict[str, np.ndarray] = {}
    for name, known in about["known"].items():
        entry = panel["known"][name]
        x, labels = entry["x"], entry["labels"]
        if (labels is None) != ("middle" in known):
            raise PipelineError(
                f"'{name}' holds {'numbers' if labels is None else 'labels'}, unlike in training."
            )
        x = x if labels is None else np.where(x < 0, np.nan, x)

        def coded(values: np.ndarray, name=name, known=known, labels=labels) -> dict[str, np.ndarray]:
            if labels is None:
                return {name: (values - known["middle"]) / known["spread"]}
            place = {label: i for i, label in enumerate(labels)}
            return {
                f"{name} = {_words(one)}": np.where(np.isnan(values), np.nan, values == place.get(one, -1))
                for one in known["labels"]
            }

        if known["use"] == "ahead":
            places = origins[:, None] + steps
            inside = places < x.shape[1]
            ahead |= coded(np.where(inside, x[series[:, None], np.minimum(places, x.shape[1] - 1)], np.nan))
            continue
        latest = np.maximum.accumulate(np.where(np.isnan(x), -1, np.arange(x.shape[1])), axis=1)
        if known["use"] == "fixed":
            alone |= coded(_at(x, series, latest[series, -1]))
            continue
        now = latest[series, np.minimum(origins, x.shape[1] - 1)]
        if labels is None:  # the last known value stands in for a blank, as it would on the day
            wide = np.pad(latest, ((0, 0), (past, 0)), constant_values=-1)
            seen = _at(x, series[:, None], wide[series[:, None], origins[:, None] + past - back])
            blocks.append(coded(seen)[name])
            names += [f"{name}_back_{i + 1}" for i in back]
        else:
            alone |= {f"{key}, last known": v for key, v in coded(_at(x, series, now)).items()}
        alone[f"{name}, periods since then"] = np.where(now < 0, 1.0, np.minimum((origins - now) / past, 1.0))
    for name, values in ahead.items():
        blocks.append(values)
        names += [f"{name}_ahead_{h + 1}" for h in range(horizon)]
    for name, values in alone.items():
        blocks.append(values[rows[:, 0], None])
        names.append(name)
    out = np.concatenate([np.asarray(b, dtype=np.float32) for b in blocks], axis=1)
    return np.clip(np.nan_to_num(out, copy=False), -FAR, FAR), names, at[:, 0], unit[:, 0]


def stretch_source(name: str, known: dict, settings: dict) -> str:
    """What a column of `stretches` tells about: past values, a column of the table, a listed day or the calendar."""
    stem = re.sub(r"_(back|ahead)_\d+$", "", name)
    if stem == "value" and "_back_" in name:
        return "recent values"
    if stem in event_periods(settings):
        return "holidays and events"
    ends = ("", " = ", ", periods since then")
    return next(
        (c for c in known if any(stem == c or (e and stem.startswith(c + e)) for e in ends)), "the calendar"
    )


def _at(x: np.ndarray, series: np.ndarray, places: np.ndarray) -> np.ndarray:
    """Values by series and place. A place of -1 is none."""
    return np.where(places >= 0, x[series, np.maximum(places, 0)], np.nan) if x.shape[1] else places * np.nan


def learning_stretches(panel: dict, spec: dict, most: int = MOST_STRETCHES) -> dict:
    """What a network over the whole past learns from: `x` with its `names`, the `answer` with a column for each period
    ahead, and the start of each row."""
    settings, y = spec["split"], panel["y"]
    horizon, reach = int(settings["horizon"]), reach_of(settings)
    past = past_count(settings, spec["params"]["lags"], y.shape[1])
    about = {"past": past, "yearly": _yearly(settings, y.shape[1]), "known": read_known(panel)}
    ready = np.cumsum(~np.isnan(y), axis=1) >= min(past, 2 * horizon)
    ready &= _changes(y) >= CHANGES  # before that, nobody can say how much a change of 1 is
    wide = np.pad(y, ((0, 0), (0, reach)), constant_values=np.nan)
    later = np.flip(np.cumsum(np.flip(~np.isnan(wide), axis=1), axis=1), axis=1)  # known values from here on
    ready &= later[:, delay_of(settings) + 1 :][:, : y.shape[1]] > 0
    series, origins = np.nonzero(ready[:, :-1])
    if len(series) < FEWEST_STRETCHES:
        raise PipelineError(
            f"There are {len(series):,} stretches of the past to learn from, and a network over the whole past needs "
            f"{FEWEST_STRETCHES}. Use exponential smoothing, or give it a longer history or more series.",
            "too_few",
        )
    _, names, _, _ = stretches(panel, settings, about, series[:1], origins[:1])
    count, limit = len(series), min(most, MOST_NUMBERS // len(names))
    if len(series) > limit:
        chosen = np.sort(np.random.default_rng(spec["seed"]).choice(len(series), limit, replace=False))
        series, origins = series[chosen], origins[chosen]
    x, names, at, unit = stretches(panel, settings, about, series, origins)
    steps = delay_of(settings) + np.arange(1, horizon + 1)
    answer = (wide[series[:, None], origins[:, None] + steps] - at[:, None]) / unit[:, None]
    # As with the trees: a machine that starts after quiet days would look like a jump of a hundred units.
    far = np.abs(answer) > FARTHEST * (3 if about["known"] or settings.get("events") else 1)
    notes = []
    if jumps := int(far.sum()):
        notes.append(
            f"{jumps:,} of {int(np.isfinite(answer).sum()):,} changes in the history were over {FARTHEST} times the "
            "usual spread, and the model did not learn from them. So it does not expect jumps that large."
        )
    answer[far] = np.nan
    some = np.isfinite(answer).any(axis=1)
    out = {"x": x[some], "names": names, "answer": answer[some], "starts": origins[some]}
    return out | {"count": count, "about": about, "notes": notes}


def _learn_whole(panel: dict, spec: dict) -> dict:
    made, params = learning_stretches(panel, spec), {k: v for k, v in spec["params"].items() if k != "lags"}
    seeds, drawn = 1, spec.get("networks")
    if spec["model"] == "past_network":
        seeds = int(params["seeds"])
        drawn = {
            "whole past": whole_past(*(params[k] for k in ("units", "dropout", "objective", "quantile")))
        }
        params = {k: params[k] for k in ("learning_rate", "max_epochs")} | {"network": "whole past"}
        params = core.check_model("custom_network", "regression", params)
    parts = latest_starts(made["starts"], reach_of(spec["split"]))
    state = [{"kind": "number", "name": name} for name in made["names"]]
    nets = []
    for more in range(seeds):
        one = {**spec, "task": "steps", "params": params, "networks": drawn, "seed": spec["seed"] + more}
        nets.append(core.network_engine().fit(one, made["x"], made["answer"], state, inner=lambda k: [parts]))
    model = nets[0] | ({"others": nets[1:]} if seeds > 1 else {})
    model["notes"] = [*model["notes"], *made["notes"]]
    return model | made["about"] | {"columns": made["names"], "rows": len(made["x"]), "calm": True}


# ---------------------------------------------------------------- networks on that table

FAR = 10.0  # a scaled number further from the middle than this counts as this far
MOST_STEPS, AT_ONCE = 200, 1024  # steps of learning in one round, and rows in each step
CALM_ROUNDS = 6  # rounds without a lower error before a network stops


def _learn_wash(x: np.ndarray) -> dict:
    """Which columns have blanks, and the middle and spread of each."""
    blank = np.isnan(x)
    filled = np.where(blank.all(axis=0), 0.0, x)
    middle, spread = np.nanmean(filled, axis=0), np.nanstd(filled, axis=0)
    spread = np.where(spread > 1e-9 * (1 + np.abs(middle)), spread, 1.0)
    return {
        "blanks": np.flatnonzero(blank.any(axis=0)).tolist(),
        "middle": middle.tolist(),
        "spread": spread.tolist(),
    }


def _washed(x: np.ndarray, wash: dict) -> np.ndarray:
    """The table as a network needs it: scaled, held within bounds, and 0 for a blank with a column that says so."""
    blank = np.isnan(x)
    scaled = np.clip((x - np.array(wash["middle"])) / np.array(wash["spread"]), -FAR, FAR)
    return np.column_stack([np.where(blank, 0.0, scaled), blank[:, wash["blanks"]]])


def washed_names(names: list[str], wash: dict) -> list[str]:
    return [*names, *(f"{names[j]} is blank" for j in wash["blanks"])]


def latest_starts(starts: np.ndarray, reach: int) -> tuple[np.ndarray, np.ndarray]:
    """The rows a network learns from, and those that say when to stop: the latest eighth of the starts. What the first
    ones ask for has happened before the others begin, if the history is long enough for that."""
    border = np.quantile(starts, 0.875)
    late = starts > border if (starts > border).any() else starts >= border
    for gap in (reach, 0):
        learn = np.flatnonzero((starts <= border - gap) & ~late)
        if len(learn) >= 20:
            break
    else:
        learn = np.arange(len(starts))
    return learn, np.flatnonzero(late)


def _fit_network(params: dict, x: np.ndarray, y: np.ndarray, parts: tuple, seed: int) -> dict:
    """A dense network, learned with NumPy alone. The round with the lowest error on the latest starts counts."""
    from threadpoolctl import threadpool_limits

    learn, check = parts
    goal, level = params["objective"], float(params["quantile"])
    level = 0.5 if goal == "absolute" else level
    x, y = x.astype(np.float32), y.astype(np.float32)
    rng = np.random.default_rng(seed)
    sizes = [x.shape[1], *[int(params["units"])] * int(params["layers"]), 1]
    weights = [
        (rng.standard_normal((a, b)) * np.sqrt((2 if b > 1 else 1) / a)).astype(np.float32)
        for a, b in itertools.pairwise(sizes)
    ]
    weights += [np.zeros(b, np.float32) for b in sizes[1:]]
    deep, speed, decay = len(sizes) - 1, float(params["learning_rate"]), float(params["alpha"])
    moved, bent = [np.zeros_like(w) for w in weights], [np.zeros_like(w) for w in weights]

    def layers(rows: np.ndarray) -> list[np.ndarray]:
        out = [x[rows]]
        for i in range(deep):
            z = out[-1] @ weights[i] + weights[deep + i]
            out.append(np.maximum(z, 0, out=z) if i < deep - 1 else z)
        return out

    def error(rows: np.ndarray) -> float:
        total = 0.0
        for at in np.array_split(rows, len(rows) // 20_000 + 1):
            gap = (y[at] - layers(at)[-1][:, 0]).astype(np.float64)
            total += float(
                (gap**2 if goal == "squared" else np.maximum(level * gap, (level - 1) * gap)).sum()
            )
        return total / len(rows)

    batch = min(AT_ONCE, len(learn))
    a_round, step = min(-(-len(learn) // batch), MOST_STEPS), 0
    some = learn if len(learn) <= 20_000 else np.sort(rng.choice(learn, 20_000, replace=False))
    curve: dict[str, Any] = {"training": [], "validation": []}
    best, kept = 0, weights
    with threadpool_limits(1):  # their number would change the last digits
        for done in range(1, int(params["max_epochs"]) + 1):
            order = rng.permutation(learn)
            for k in range(a_round):
                rows = order[k * batch : (k + 1) * batch]
                seen = layers(rows)
                gap = seen[-1][:, 0] - y[rows]
                slope = 2 * gap if goal == "squared" else np.where(gap > 0, 1 - level, -level)
                back, slopes = (slope / len(rows)).astype(np.float32)[:, None], [None] * (2 * deep)
                for i in reversed(range(deep)):
                    slopes[i], slopes[deep + i] = seen[i].T @ back, back.sum(axis=0)
                    if i:
                        back = (back @ weights[i].T) * (seen[i] > 0)
                step += 1
                for i, now in enumerate(slopes):  # Adam, with the weights pulled towards 0 by themselves
                    moved[i] = 0.9 * moved[i] + 0.1 * now
                    bent[i] = 0.999 * bent[i] + 0.001 * now * now
                    pull = speed * decay * weights[i] if i < deep else 0
                    size = np.sqrt(bent[i] / (1 - 0.999**step)) + 1e-8
                    weights[i] = weights[i] - pull - speed * (moved[i] / (1 - 0.9**step)) / size
            curve["training"].append(error(some))
            curve["validation"].append(error(check))
            if not np.isfinite(curve["validation"][-1]):
                break
            if not best or curve["validation"][-1] < curve["validation"][best - 1] * (1 - 1e-4):
                best, kept = done, list(weights)
            elif done - best >= CALM_ROUNDS:
                break
    if not best:
        raise PipelineError("The neural network did not settle. Lower learning_rate.")
    curve |= {"best": best, "error": f"{goal}_error"}
    late = best == int(params["max_epochs"])
    return {
        "kind": "network",
        "link": "identity",
        "layers": [
            {"weights": kept[i].astype(float).tolist(), "start": kept[deep + i].astype(float).tolist()}
            for i in range(deep)
        ],
        "learning": curve,
        "notes": ["The error was still falling at the last round. Raise max_epochs."] if late else [],
    }


# ---------------------------------------------------------------- ARIMA with outside columns

LONGEST_SEASON = 24  # a longer season is drawn with waves, because as weights it would need too many numbers
WAVES = (8, 6)  # most waves for the season, and for the longer one
MOST_WEIGHTS = 7  # for past values and past errors together
TRIES = 40  # orders tried per series
MOST_HISTORY, MOST_GAPS = 5_000, 60  # periods learned from per series, and unknown ones among them
MOST_UNKNOWN = 0.1


def read_orders(given: Any) -> list[int] | None:
    """Six whole numbers p, d, q, P, D, Q, from a list or a text such as "1,1,1,0,1,1". None: find them out."""
    if given in ("auto", "", None):
        return None
    try:
        parts = re.split(r"[,;\s]+", given.strip("()[] ")) if isinstance(given, str) else given
        orders = [int(str(v)) for v in parts]
    except (TypeError, ValueError):
        orders = []
    if len(orders) not in (3, 6) or min(orders) < 0:
        raise PipelineError(
            "orders must be auto, or six whole numbers such as 1,1,1,0,1,1: past values, differences and past errors, "
            "then the same for the season."
        )
    orders += [0] * (6 - len(orders))
    p, d, q, P, D, Q = orders
    if p > 5 or q > 5 or P > 2 or Q > 2 or d > 2 or D > 1 or p + q + P + Q > MOST_WEIGHTS:
        raise PipelineError(
            "orders are too large. Allowed are up to 5 past values and errors, 2 for the season, 2 differences, 1 for the "
            f"season, and at most {MOST_WEIGHTS} weights together."
        )
    return orders


def _stable(raw: np.ndarray) -> np.ndarray:
    """Any numbers as weights that never explode, by way of partial autocorrelations."""
    out = np.zeros(0)
    for r in raw / np.sqrt(1 + raw**2) * 0.999:
        out = np.append(out - r * out[::-1], r)
    return out


def _filters(raw: np.ndarray, orders: list[int], season: int) -> tuple[np.ndarray, np.ndarray]:
    """The weights of past values and of past errors, each as one row that starts with 1.

    Both have the same sign, 1 - w1 - w2 ...: only so do the numbers from `_stable` keep both sides from exploding."""
    p, _, q, P, _, _ = orders
    short_past, short_errors, long_past, long_errors = np.split(raw, np.cumsum([p, q, P]))

    def both(short: np.ndarray, long: np.ndarray) -> np.ndarray:
        far = np.zeros(season * len(long) + 1)
        far[0], far[season::season] = 1.0, -_stable(long)
        return np.convolve(np.r_[1.0, -_stable(short)], far)

    return both(short_past, long_past), both(short_errors, long_errors)


def _changed(z: np.ndarray, d: int, D: int, season: int) -> np.ndarray:
    for _ in range(D):
        z = z[season:] - z[:-season]
    for _ in range(d):
        z = z[1:] - z[:-1]
    return z


def _regressors(y: np.ndarray, outside: np.ndarray, changes: int, length: int):
    """The history without gaps, and the columns: level or slope, the outside ones, and one per unknown period."""
    periods, gaps = len(y), np.flatnonzero(np.isnan(y))
    known = np.flatnonzero(~np.isnan(y))
    filled = np.interp(np.arange(periods), known, y[known])
    base = _base(np.arange(periods), changes, length)
    unknown = np.zeros((periods, len(gaps)))
    unknown[gaps, np.arange(len(gaps))] = 1.0
    return filled, np.hstack([base, outside, unknown]), len(gaps)


def _base(at: np.ndarray, changes: int, length: int) -> np.ndarray:
    """A level without differences, a slope with one, and nothing with more."""
    return (
        np.ones((len(at), 1))
        if changes == 0
        else at[:, None] / length
        if changes == 1
        else np.zeros((len(at), 0))
    )


def _solve(raw, orders, season, w, z, before_too: bool):
    """The errors for given weights, with the column weights by least squares.

    `before_too` estimates the errors before the first period along; otherwise they count as 0. Returns the errors, the
    column weights, the part of the likelihood for these early errors, and the filtered columns."""
    from scipy.signal import lfilter

    past, errors = _filters(raw, orders, season)
    e, k = lfilter(past, errors, w), z.shape[1]
    table = lfilter(past, errors, z, axis=0) if k else np.zeros((len(w), 0))
    before = len(errors) - 1 if before_too else 0
    spread = 0.0
    if before:
        first = np.zeros((len(w), before))
        for i in range(before):
            first[: before - i, i] = errors[i + 1 :][: len(w)]
        first = lfilter([1.0], errors, first, axis=0)
        spread = float(np.linalg.slogdet(np.eye(before) + first.T @ first)[1])
        table = np.vstack([np.hstack([table, first]), np.hstack([np.zeros((before, k)), np.eye(before)])])
        e = np.r_[e, np.zeros(before)]
    if not table.shape[1]:
        return e, np.zeros(0), spread, table
    found = np.linalg.lstsq(table, e, rcond=1e-9)[0]
    return e - table @ found, found[:k], spread, table


def _fit_orders(
    y: np.ndarray, outside: np.ndarray, orders: list[int], season: int, before_too: bool, start=None
) -> dict | None:
    """The numbers for given orders. None: the history is too short for them."""
    from scipy.optimize import least_squares

    p, d, q, P, D, Q = orders
    if len(y) <= d + D * season + 2:
        return None
    filled, z, gaps = _regressors(y, outside, d + D, len(y))
    w, z = _changed(filled, d, D, season), _changed(z, d, D, season)
    known, count = len(w) - gaps, p + q + P + Q
    size = count + z.shape[1] - gaps + 1
    if known - size - 1 <= 0:
        return None
    scale = w.std() if w.std() > 1e-9 * (np.abs(filled).max() + 1e-300) else 1.0
    raw = np.full(count, 0.1) if start is None else np.clip(start[:count], -19.0, 19.0)

    # The likelihood as a sum of squares. It is exact for the errors before the first period, but values before it count
    # as 0. So it differs from the exact likelihood where a series hardly fades.
    def weighted(r: np.ndarray) -> np.ndarray:
        e, _, spread, _ = _solve(r, orders, season, w / scale, z / scale, before_too)
        return e * np.exp(min(spread / (2 * known), 50.0))

    if count:
        raw = least_squares(weighted, raw, max_nfev=30, bounds=(-20, 20), ftol=1e-6, xtol=1e-6).x
    e, found, spread, table = _solve(raw, orders, season, w, z, before_too)
    squares = float(e @ e)
    score = known * np.log(max(squares / known, 1e-12 * scale**2)) + spread
    score += 2 * size + 2 * size * (size + 1) / (known - size - 1)
    cost = float(score)
    if count and max(_edge(raw[: p + q], p), _edge(raw[p + q :], P)) > 0.995:
        score = np.inf  # at the edge: the same as another number of differences
    kept = z.shape[1] - gaps
    variance = squares / max(known - size + 1, 1)
    sure = np.zeros(kept)
    if before_too and kept:
        sure = np.sqrt(
            np.maximum(np.diag(np.linalg.pinv(table.T @ table, hermitian=True))[:kept] * variance, 0.0)
        )
    return {
        "orders": [int(v) for v in orders],
        "season": season,
        "raw": raw.tolist(),
        "columns": found[:kept].tolist(),
        "sure": sure.tolist(),
        "length": len(y),
        "score": float(score),
        "cost": cost,  # the same without the rule about the edge, to compare two fits of the same orders
    }


def _edge(raw: np.ndarray, split: int) -> float:
    """How close the past values, or the errors, are to never fading: 1 is never."""
    largest = 0.0
    for part in (raw[:split], raw[split:]):
        if len(part):
            largest = max(largest, float(np.abs(np.roots(np.r_[1.0, -_stable(part)])).max()))
    return largest


WANDERS = 0.463  # the KPSS test at 5%


def _wanders(x: np.ndarray) -> bool:
    """Whether the level moves too much to come back to one value."""
    return _kpss(x) > WANDERS


def _kpss(x: np.ndarray) -> float:
    if len(x) <= 10 or x.std() <= 1e-9 * (np.abs(x).max() + 1e-300):
        return 0.0
    e, n = x - x.mean(), len(x)
    lags = int(3 * np.sqrt(n) / 13)
    long = e @ e / n + 2 / n * sum((1 - j / (lags + 1)) * (e[j:] @ e[:-j]) for j in range(1, lags + 1))
    return float((np.cumsum(e) ** 2).sum() / (n * n * long)) if long > 0 else 0.0


def _season_share(x: np.ndarray, season: int) -> float:
    """How much of the spread around the moving average the season explains."""
    half = np.r_[0.5, np.ones(season - 1), 0.5] / season if season % 2 == 0 else np.ones(season) / season
    pad = len(half) // 2
    rest = x[pad:-pad] - np.convolve(x, half, "valid")
    place = np.arange(len(rest)) % season
    cycle = np.array([rest[place == j].mean() for j in range(season)])[place]
    whole = rest.var()
    return max(0.0, 1 - (rest - cycle).var() / whole) if whole > 0 else 0.0


def _find_orders(y: np.ndarray, outside: np.ndarray, season: int, force: bool) -> dict | None:
    """Step by step to the orders with the best corrected AIC (Hyndman and Khandakar, 2008)."""
    filled, z, gaps = _regressors(y, outside, 0, len(y))
    z = z[:, : z.shape[1] - gaps]
    x = filled - z @ np.linalg.lstsq(z, filled, rcond=None)[0]
    D = int(season > 1 and (force or _season_share(x, season) > 0.64))
    x, d = _changed(x, 0, D, season), 0
    while d < 2 and _wanders(x):
        x, d = np.diff(x), d + 1
    seen: dict[tuple, dict | None] = {}

    def score(o: tuple) -> float:
        if o not in seen:
            p, q, P, Q = o
            seen[o] = _fit_orders(y, outside, [p, d, q, P, D, Q], season, before_too=False)
        return seen[o]["score"] if seen[o] else np.inf

    starts = [(0, 0, 0, 0), (2, 2, 1, 1), (1, 0, 1, 0), (0, 1, 0, 1)]
    best = min([(p, q, 0, 0) for p, q, _, _ in starts] if season < 2 else starts, key=score)
    moves = [(0, 0, -1, 0), (0, 0, 1, 0), (0, 0, 0, -1), (0, 0, 0, 1), (0, 0, 1, 1), (0, 0, -1, -1)]
    moves = moves if season > 1 else []
    moves += [(-1, 0, 0, 0), (1, 0, 0, 0), (0, -1, 0, 0), (0, 1, 0, 0), (1, 1, 0, 0), (-1, -1, 0, 0)]
    moved = True
    while moved and len(seen) < TRIES:
        moved = False
        for move in moves:
            new = tuple(a + b for a, b in zip(best, move, strict=True))
            if min(new) < 0 or max(new[:2]) > 5 or max(new[2:]) > 2 or sum(new) > MOST_WEIGHTS:
                continue
            if score(new) < score(best) - 1e-6:
                best, moved = new, True
                break
    if (quick := seen[best]) is None:
        return None
    # Orders by the quick form, numbers by the full one. The full one in the search too was clearly worse in trials.
    return _best_fit(y, outside, quick["orders"], season) or quick


def _best_fit(y: np.ndarray, outside: np.ndarray, orders: list[int], season: int) -> dict | None:
    """The better of two fits from different first numbers, because one can stop at numbers that are not the best."""
    found = [_fit_orders(y, outside, orders, season, True, first) for first in (None, np.full(20, -1.0))]
    return min(filter(None, found), key=lambda fit: fit["cost"], default=None)


def arima_ahead(model: dict, y: np.ndarray, outside: np.ndarray, future: np.ndarray) -> np.ndarray:
    """The next values from saved numbers and any history. Nothing is learned here."""
    orders, season, horizon = model["orders"], model["season"], len(future)
    _, d, _, _, D, _ = orders
    weights = np.array(model["columns"])
    filled, z, gaps = _regressors(y, outside, d + D, model["length"])
    kept = z.shape[1] - gaps
    rest, w = filled - z[:, :kept] @ weights, _changed(z[:, kept:], d, D, season)
    # The best values for unknown periods, given the saved numbers.
    raw = np.array(model["raw"])
    e, found, _, _ = _solve(raw, orders, season, _changed(rest, d, D, season), w, True)
    e, rest = e[: len(w)], rest - z[:, kept:] @ found
    past, errors = _filters(raw, orders, season)
    for lag in [1] * d + [season] * D:
        past = np.convolve(past, np.r_[1.0, np.zeros(lag - 1), -1.0])
    pad = max(len(past), len(errors))
    rest = np.r_[np.zeros(pad), rest, np.zeros(horizon)]
    e = np.r_[np.zeros(pad + len(y) - len(e)), e, np.zeros(horizon)]
    for t in range(pad + len(y), len(rest)):
        rest[t] = -past[1:] @ rest[t - 1 : t - len(past) : -1] + errors[1:] @ e[t - 1 : t - len(errors) : -1]
    ahead = np.hstack([_base(np.arange(len(y), len(y) + horizon), d + D, model["length"]), future])
    return rest[-horizon:] + ahead @ weights


def _waves(numbers: np.ndarray, waves: list) -> np.ndarray:
    """One column per half of each wave, by the number of the period, so that a later history starts in step."""
    turns = [2 * np.pi * ((numbers * j) % season) / season for season, j in waves]
    return (
        np.column_stack([f(t) for t in turns for f in (np.sin, np.cos)])
        if turns
        else np.zeros((len(numbers), 0))
    )


def _choose_waves(y: np.ndarray, numbers: np.ndarray, seasons: list[int]) -> list[list[int]]:
    """The waves that explain most of the spread around a straight line. A wave that a shorter season has is not taken twice."""
    known = np.flatnonzero(~np.isnan(y))
    at = np.arange(len(y))
    w = np.interp(at, known, y[known])
    w = w - np.polyval(np.polyfit(at, w, 1), at)
    out: list[list[int]] = []
    for season, most in zip(seasons, WAVES, strict=False):
        had = {j * season / s for s, j in out}
        found = []
        for j in (j for j in range(1, season // 2 + 1) if j not in had):
            z = _waves(numbers, [[season, j]])
            fit = z @ np.linalg.lstsq(z, w, rcond=None)[0]
            found.append((float(fit @ fit), j))
        out += [[season, j] for _, j in sorted(found, reverse=True)[:most]]
    return out


def _outside(panel: dict, learned: dict, settings: dict, line: int, at: np.ndarray, pooled: bool) -> dict:
    """The columns known in advance and the special days, for the periods `at` of one series. A label counts against
    the most common one, so that one has no column of its own."""
    out = {}
    for name, known in learned.items():
        if known["use"] != "ahead":
            continue
        entry = panel["known"][name]
        if (entry["labels"] is None) != ("middle" in known):
            raise PipelineError(
                f"'{name}' holds {'numbers' if entry['labels'] is None else 'labels'}, unlike in training."
            )
        x = np.full(len(at), np.nan)
        inside = at < entry["x"].shape[1]
        x[inside] = entry["x"][line, at[inside]]
        if entry["labels"] is None:
            out[name] = np.nan_to_num((x - known["middle"]) / known["spread"])
        else:
            place = {label: i for i, label in enumerate(entry["labels"])}
            for label in known["labels"][1:]:
                out[f"{name} = {_words(label)}"] = (x == place.get(label, -2)).astype(float)
    events = event_periods(settings)
    if pooled and events:
        events = {"any listed day": np.unique(np.concatenate(list(events.values())))}
    numbers = panel["first"] + at
    return out | {name: np.isin(numbers, days).astype(float) for name, days in events.items()}


def _learn_series(panel: dict, learned: dict, spec: dict, line: int, before: dict | None = None) -> dict:
    """The ARIMA model of one series, or `why` it has none. With `before`, its orders stay and only numbers change."""
    settings, params, y = spec["split"], spec["params"], panel["y"][line]
    known = np.flatnonzero(~np.isnan(y))
    if len(known) < 10:
        return {"why": "it has fewer than 10 known values"}
    start, stop = known[0], known[-1] + 1
    start = max(start, stop - MOST_HISTORY)
    if len(gaps := start + np.flatnonzero(np.isnan(y[start:stop]))) > MOST_GAPS:
        start = gaps[-MOST_GAPS - 1] + 1
        while np.isnan(y[start]):
            start += 1
    y, at = y[start:stop], np.arange(start, stop)
    count = int((~np.isnan(y)).sum())
    if count < (1 - MOST_UNKNOWN) * len(y):
        return {"why": f"more than {MOST_UNKNOWN:.0%} of its periods are unknown"}
    pooled = False
    for pooled in (False, True):
        columns = _outside(panel, learned, settings, line, at, pooled)
        columns = {k: v for k, v in columns.items() if np.ptp(v) > 0}
        if len(columns) <= count / 10:
            break
    else:
        return {
            "why": f"it has {count:,} known periods, too few for {len(columns)} columns (10 periods for each)"
        }
    seasons = [s for s in (settings["season"], settings.get("second_season", 0)) if s > 1 and count >= 3 * s]
    seasons = [] if params["season"] == "no" else seasons
    drawn = len(seasons) > 1 or max(seasons, default=1) > LONGEST_SEASON
    season = seasons[0] if seasons and not drawn else 1
    numbers, orders = panel["first"] + at, read_orders(params["orders"])
    if before:
        waves, orders, season = before["waves"], before["orders"], before["season"]
    else:
        waves = _choose_waves(y, numbers, seasons) if drawn else []
    outside = np.column_stack([*columns.values(), _waves(numbers, waves)])
    if orders is None:
        found = _find_orders(y, outside, season, params["season"] == "yes")
    elif any(orders[3:]) and season < 2:
        return {"why": "orders for the season need three whole seasons, of at most 24 periods"}
    elif before:
        found = _fit_orders(y, outside, orders, season, True, np.array(before["raw"]))
    else:
        found = _best_fit(y, outside, orders, season)
    if found is None:
        return {"why": "it is too short"}
    del found["score"], found["cost"]
    first = int(sum(found["orders"][k] for k in (1, 4)) < 2)  # the level or the slope comes first
    weights = [
        {"name": name, "weight": found["columns"][first + j], "sure": found["sure"][first + j]}
        for j, name in enumerate(columns)
    ]
    found.pop("sure")
    return found | {
        "waves": waves,
        "pooled": pooled,
        "weights": weights,
        "known": count,
        "from": int(numbers[0]),
        "until": int(numbers[-1]),
    }


def _learn_arima(panel: dict, spec: dict, on_series=None) -> dict:
    """A model for each series. Those that cannot have one repeat their last season."""
    learned = {k: v for k, v in read_known(panel).items() if v["use"] == "ahead"}
    out, lines = {}, np.flatnonzero((~np.isnan(panel["y"])).any(axis=1))
    for done, line in enumerate(lines, 1):
        out[panel["names"][line]] = _learn_series(panel, learned, spec, line)
        if on_series:
            on_series(done, len(lines))
    without = {k: v["why"] for k, v in out.items() if "why" in v}
    if len(without) == len(out):
        name, why = next(iter(without.items()), ("", "nothing is known"))
        raise PipelineError(
            f"ARIMA cannot learn from the history before the first window: {why}"
            + (f" ({name})" if spec["split"].get("group") else "")
            + ". Use exponential smoothing, fewer windows or fewer columns.",
            "too_few",
        )
    notes = []
    if without:
        name, why = next(iter(without.items()))
        notes.append(
            f"{len(without):,} of {len(out):,} series have no ARIMA model and repeat their last season. For {name}, {why}."
        )
    begins = {panel["names"][i]: panel["first"] + np.flatnonzero(~np.isnan(panel["y"][i]))[0] for i in lines}
    if short := sum("from" in m and m["from"] > begins[name] for name, m in out.items()):
        who = "It learned" if len(out) == 1 else f"{short:,} of {len(out):,} series learned"
        notes.append(
            f"{who} from the latest part of the history only: at most {MOST_HISTORY:,} periods, with at most "
            f"{MOST_GAPS} unknown ones among them."
        )
    if any(m.get("pooled") for m in out.values()):
        notes.append(
            "Some series are too short for a weight per holiday, so there all listed days share one."
        )
    return {"kind": "arima", "notes": notes, "series": out} | ({"known": learned} if learned else {})


def _arima(fitted: dict, panel: dict, lines: np.ndarray, simple: np.ndarray, steps: int):
    """The next `steps` periods of these series, and which model each of them used. They begin as many periods after the
    end as the data arrives late.

    On a longer or newer history the orders stay and the numbers are learned again. A shorter one is not enough to
    learn from, so the saved numbers are used. A series that training did not know gets orders of its own."""
    spec, model = fitted["spec"], fitted["model"]
    settings, learned = spec["split"], model.get("known", {})
    out, forms = simple.copy(), []
    for place, line in enumerate(lines):
        name, y = panel["names"][line], panel["y"][line]
        known = np.flatnonzero(~np.isnan(y))
        until, saved = panel["first"] + int(known[-1]), model["series"].get(name)
        how, mine = "saved", saved
        if saved is None or "why" in saved:
            how, mine = "new", _learn_series(panel, learned, spec, line)
        elif len(known) < saved["known"]:
            how = "shorter"
        elif until != saved["until"]:
            again = _learn_series(panel, learned, spec, line, before=saved)
            how, mine = ("again", again) if "why" not in again else ("shorter", saved)
        forms.append({"series": name, "how": "none" if "why" in mine else how, **mine})
        if "why" in mine:
            continue
        begin = max(int(known[0]), mine["from"] - panel["first"], known[-1] + 1 - MOST_HISTORY)
        at = np.arange(begin, known[-1] + 1)
        ahead = np.arange(known[-1] + 1, len(y) + delay_of(settings) + steps)
        _, d, _, _, D, _ = mine["orders"]
        if len(at) <= d + D * mine["season"]:
            continue
        columns = _outside(panel, learned, settings, line, np.r_[at, ahead], mine["pooled"])
        table = np.column_stack(
            [
                *(columns[w["name"]] for w in mine["weights"]),
                _waves(panel["first"] + np.r_[at, ahead], mine["waves"]),
            ]
        )
        found = arima_ahead(mine, y[at], table[: len(at)], table[len(at) :])[-steps:]
        if np.isfinite(found).all():
            out[place] = found
    return out, forms


# ---------------------------------------------------------------- several series, each from the past of all (VAR)

MOST_RELATED, MOST_RELATED_LAGS = 10, 6
EACH_WEIGHT = 5  # known periods for every weight


def _related(panel: dict, spec: dict) -> tuple[list[str], np.ndarray]:
    """The series that are forecast together, as one table with a column for each: those of the target, or one of them
    with the columns that are only known afterwards. It begins where all are known."""
    alive = np.flatnonzero((~np.isnan(panel["y"])).any(axis=1))
    names, lines = [str(panel["names"][i]) for i in alive], list(panel["y"][alive])
    if len(names) == 1:
        names = [spec["target"]]
        for name, entry in panel.get("known", {}).items():
            if entry["use"] == "until_now" and entry["labels"] is None:
                names.append(name)
                lines.append(entry["x"][alive[0], : panel["y"].shape[1]])
    if not 2 <= len(names) <= MOST_RELATED:
        raise PipelineError(
            f"Related series need 2 to {MOST_RELATED} series, or one series with up to {MOST_RELATED - 1} columns of numbers "
            f"that are known only afterwards. Here "
            + (f"are {len(names)}." if len(names) > 1 else "is one series without such a column."),
            "usage",
        )
    table = np.column_stack(lines)
    seen = ~np.isnan(table)
    for name, known in zip(names, seen.T, strict=True):
        if not known.any():
            raise PipelineError(f"Nothing is known about {name}. Leave it out, or use another model.")
        if not known[-1]:
            raise PipelineError(
                f"{name} has no value for the last period, and related series need all of them up to the same period. "
                "Use ridge or boosted trees, which take the last known value.",
                "gaps",
            )
    table = table[int(seen.argmax(axis=0).max()) :]
    if holes := int(np.isnan(table).any(axis=1).sum()):
        name = names[int(np.isnan(table).any(axis=0).argmax())]
        raise PipelineError(
            f"{holes:,} of {len(table):,} periods have a value missing, such as in {name}. Related series need every value. "
            "Fill the gaps first, or use ridge or boosted trees.",
            "gaps",
        )
    return names, table


def _together(table: np.ndarray, lags: int, skip: int = 0) -> tuple[np.ndarray, float]:
    """The weights by least squares, a constant first and then all series one period back, two back and so on. Also
    Akaike's score. `skip` leaves out the first periods, so that several numbers of lags are compared on the same ones."""
    middle, spread = table.mean(axis=0), table.std(axis=0)
    spread = np.where(spread > 1e-12 * (1 + np.abs(middle)), spread, 1.0)
    scaled, begin = (table - middle) / spread, max(lags, skip)
    past = np.column_stack(
        [np.ones(len(table) - begin)]
        + [scaled[begin - back : len(table) - back] for back in range(1, lags + 1)]
    )
    now = scaled[begin:]
    weights = np.linalg.lstsq(past, now, rcond=None)[0]
    left = now - past @ weights
    _, size = np.linalg.slogdet(left.T @ left / len(now) + 1e-12 * np.eye(table.shape[1]))
    score = float(size) + 2 * weights.size / len(now)
    weights[1:] *= spread / np.tile(spread, lags)[:, None]
    weights[0] = middle + weights[0] * spread - np.tile(middle, lags) @ weights[1:]
    return weights, score


def _learn_related(panel: dict, spec: dict, before: dict | None = None) -> dict:
    """One model for all series together. With `before`, its form stays and only the weights change."""
    names, table = _related(panel, spec)
    kind = {"kind": "related", "names": names, "periods": len(table)}
    changes = before["changes"] if before else float(np.median([_kpss(x) for x in table.T])) > WANDERS
    work = np.diff(table, axis=0) if changes else table
    enough = [
        k
        for k in range(1, MOST_RELATED_LAGS + 1)
        if len(work) - k >= EACH_WEIGHT * (1 + k * len(names)) and len(work) - k > 10
    ]
    wanted = before["lags"] if before else int(spec["params"]["lags"])
    if not enough or wanted > enough[-1]:
        need = (max(wanted, 1) * len(names) + 1) * EACH_WEIGHT + max(wanted, 1) + changes
        raise PipelineError(
            f"The history of {len(table):,} periods is too short for {len(names)} related series"
            + (f" with {wanted} past values" if wanted else "")
            + f": they need {need:,}. Use fewer series"
            + (", fewer past values" if wanted > 1 else "")
            + ", or smoothing.",
            "too_few",
        )
    lags = wanted or min(enough, key=lambda k: _together(work, k, enough[-1])[1])
    notes = []
    season = spec["split"]["season"]
    if not before and season > 1 and len(work) >= 3 * season and _season_share(work[:, 0], season) > 0.64:
        notes.append(
            f"The values repeat every {season} periods, and related series do not know that. ARIMA, ridge and the trees do."
        )
    weights = _together(work, lags)[0]
    until = last_period(panel)
    return kind | {
        "lags": lags,
        "changes": changes,
        "weights": weights.tolist(),
        "until": until,
        "notes": notes,
    }


def _ask_related(fitted: dict, panel: dict, steps: int) -> np.ndarray:
    """The next periods of the target series. A longer or newer history teaches the weights again."""
    model = fitted["model"]
    names, table = _related(panel, fitted["spec"])
    if sorted(names) != sorted(model["names"]):
        new, gone = set(names) - set(model["names"]), set(model["names"]) - set(names)
        words = [f"{', '.join(sorted(s))} {w}" for s, w in ((new, "new"), (gone, "missing")) if s]
        raise PipelineError(
            f"Related series forecast the ones they learned from together. Here: {'; '.join(words)}. Train again.",
            "usage",
        )
    if names != model["names"] or (last_period(panel) != model["until"] and len(table) >= model["periods"]):
        model = _learn_related(panel, fitted["spec"], before=model)
    lags, weights = model["lags"], np.array(model["weights"])
    if len(table) < lags + model["changes"]:
        raise PipelineError(f"The history needs at least {lags + model['changes']} periods.", "too_few")
    work = np.diff(table, axis=0) if model["changes"] else table
    rows = list(work[-lags:])
    for _ in range(steps):
        rows.append(weights[0] + np.concatenate(rows[: -lags - 1 : -1]) @ weights[1:])
    said = np.array(rows[lags:])
    return (table[-1] + np.cumsum(said, axis=0) if model["changes"] else said).T


# ---------------------------------------------------------------- the whole pipeline


def _never_negative(y: np.ndarray) -> np.ndarray:
    return ~(y < 0).any(axis=1)


def _to_log(panel: dict, spec: dict) -> dict:
    if not spec["log_target"]:
        return panel
    if np.nanmin(panel["y"], initial=0.0) <= -1:
        raise PipelineError("A log target needs values above -1.")
    return {**panel, "y": np.log1p(panel["y"])}


def chronos_engine():
    """The file that knows the pretrained model. Only runs that need it have it."""
    if __package__:
        from . import portable_chronos
    else:
        import portable_chronos
    return portable_chronos


def _set_pretrained(panel: dict, spec: dict) -> dict:
    """Nothing is learned here. The model remembers which weights it uses, and the labels of the other columns."""
    most = chronos_engine().MOST_AHEAD
    if reach_of(spec["split"]) > most:
        raise PipelineError(f"The pretrained model forecasts at most {most:,} periods.", "usage")
    known = {name: k for name, k in read_known(panel).items() if k["use"] != "fixed"}
    past = int(spec["params"]["lags"]) or USUALLY_READ
    return {"kind": "pretrained", **spec["pretrained"], "lags": past, "known": known, "notes": []}


def _ask_pretrained(fitted: dict, panel: dict, reach: int) -> np.ndarray:
    """The next periods from the pretrained model. Other columns go in as series of their own, beside each target."""
    spec, y, engine = fitted["spec"], panel["y"], chronos_engine()
    until, params = y.shape[1], spec["params"]
    numbers = panel["first"] + np.arange(until + reach)
    days = [np.isin(numbers, listed).astype(float) for listed in event_periods(spec["split"]).values()]

    def beside(i: int) -> np.ndarray:
        lines = list(days)
        for name, known in fitted["model"]["known"].items():
            entry = panel["known"][name]
            line, given = np.full(until + reach, np.nan), entry["x"][i]
            last = min(len(given), until + reach if known["use"] == "ahead" else until)
            line[:last] = given[:last]
            if (entry["labels"] is None) != ("middle" in known):
                kind = "numbers" if entry["labels"] is None else "labels"
                raise PipelineError(f"'{name}' holds {kind}, unlike in training.")
            if entry["labels"] is None:
                lines.append(line)
                continue
            place, blank = (
                {label: at for at, label in enumerate(entry["labels"])},
                np.isnan(line) | (line < 0),
            )
            lines += [np.where(blank, np.nan, line == place.get(one, -1)) for one in known["labels"]]
        return np.array(lines)

    level = float(params["quantile"]) if params["objective"] == "quantile" else 0.5
    try:
        return engine.forecast(
            fitted["model"], y, reach, level, beside if days or fitted["model"]["known"] else None
        )
    except engine.NoWeights as error:
        raise PipelineError(str(error), "not_downloaded") from error


def fit_forecaster(panel: dict, spec: dict, on_series=None) -> dict:
    """Learn from the panel. Smoothing and the simple guesses learn from the history they are given when they forecast,
    so for them only the settings are stored. `on_series` hears how many series are done, where that takes time."""
    if spec["model"] in LEARNERS:
        model = _learn(_to_log(panel, spec), spec)
    elif spec["model"] == "arima":
        model = _learn_arima(_to_log(panel, spec), spec, on_series)
    elif spec["model"] == "related":
        model = _learn_related(_to_log(panel, spec), spec)
    elif spec["model"] == "pretrained":
        model = _set_pretrained(panel, spec)
    elif spec["model"] == "average":
        parts = members_of(spec)
        return average_of([fit_forecaster(panel, one, on_series) for one in parts], spec)
    else:
        model = {"kind": "history", "notes": []}
    return core.with_format({"spec": spec, "prep": [], "model": model})


def average_of(fitted: list[dict], spec: dict) -> dict:
    """Several fitted models as one. Each has the same share, because learned shares were not better in trials."""
    members = [{"name": f["spec"]["model"], "share": 1 / len(fitted), "model": f["model"]} for f in fitted]
    notes = list(dict.fromkeys(note for f in fitted for note in f["model"]["notes"]))
    device = next(({"device": f["model"]["device"]} for f in fitted if "device" in f["model"]), {})
    model = {"kind": "average", "members": members, "notes": notes, **device}
    return core.with_format({"spec": spec, "prep": [], "model": model})


def fitted_members(fitted: dict) -> list[dict]:
    """The fitted models inside an average, or the one model itself."""
    if fitted["model"]["kind"] != "average":
        return [fitted]
    parts = zip(members_of(fitted["spec"]), fitted["model"]["members"], strict=True)
    return [{**fitted, "spec": spec, "model": member["model"]} for spec, member in parts]


def forecast(fitted: dict, panel: dict) -> tuple[np.ndarray, list[dict] | None]:
    """The next `horizon` periods, one line per series. NaN: nothing is known. They begin right after the end of the
    panel, or as many periods later as the data arrives late (`delay`)."""
    spec = fitted["spec"]
    if spec["model"] == "average":
        found = [forecast(one, panel) for one in fitted_members(fitted)]
        shares = [member["share"] for member in fitted["model"]["members"]]
        total = sum(share * values for share, (values, _) in zip(shares, found, strict=True))
        return total, [form for _, forms in found for form in forms or []]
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
        elif spec["model"] == "arima":
            found, forms = _arima(fitted, {**panel, "y": y}, alive, simple, horizon)
        elif spec["model"] == "related":
            found = _ask_related(fitted, {**panel, "y": y}, reach)[: len(part), delay:]
        elif spec["model"] == "pretrained":
            found = _ask_pretrained(fitted, some({**panel, "y": y}, alive), reach)[:, delay:]
            found = np.where(np.isfinite(found), found, simple)
        else:  # one of LEARNERS
            here = some({**panel, "y": y}, alive)
            where = np.arange(len(part)), np.full(len(part), part.shape[1] - 1)
            if "past" in fitted["model"]:
                x, _, at, unit = stretches(here, settings, fitted["model"], *where)
            else:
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


# ---------------------------------------------------------------- totals of series that add up


def totals_of(panel: dict) -> list[tuple[str, str, np.ndarray]]:
    """Every total: the column it is by, its value, and the places of its series. The first is that of all series."""
    if "levels" not in panel:
        return []
    out = [(ALL, ALL, np.arange(len(panel["names"])))]
    for column, values in panel["levels"].items():
        places: dict[str, list[int]] = {}
        for i, value in enumerate(values):
            places.setdefault(value, []).append(i)
        out += [(column, _words(value), np.array(places[value])) for value in sorted(places)]
    return out


def total_name(level: str, value: str) -> str:
    return "All together" if level == ALL else f"{level}: {value}"


def add_up(values: np.ndarray, groups: list) -> np.ndarray:
    """One line per total. Parts without a value do not count, and where no part has one, neither has the total."""
    out = np.full((len(groups), values.shape[1]), np.nan)
    for i, (_, _, lines) in enumerate(groups):
        part = values[lines]
        known = ~np.isnan(part)
        out[i] = np.where(known.any(axis=0), np.where(known, part, 0.0).sum(axis=0), np.nan)
    return out


def total_history(panel: dict, settings: dict, groups: list) -> np.ndarray:
    """The past of the totals. A gap within a part counts with the last known value, or a missing report would look
    like a fall. A part that ended long ago no longer counts."""
    y = panel["y"]
    known, at = ~np.isnan(y), np.arange(y.shape[1])
    if not y.shape[1]:
        return np.full((len(groups), 0), np.nan)
    latest = np.maximum.accumulate(np.where(known, at, -1), axis=1)
    filled = np.where(latest >= 0, np.take_along_axis(y, np.maximum(latest, 0), axis=1), np.nan)
    end = latest[:, -1:]
    if y.shape[1] - 1 - end.max(initial=-1) < y.shape[1]:
        gone = y.shape[1] - 1 - end >= max(int(settings["horizon"]), settings["season"])
        filled = np.where(gone & (at > end), np.nan, filled)
    return add_up(filled, groups)


def total_tests(panel: dict, settings: dict, tested: dict) -> dict:
    """The backtest of the totals, from that of the parts: arrays of (window, total, step).

    The errors come from the parts of which both the forecast and the real value are known, and at least half of them
    must be. In `actual` the other parts count as forecast, so that it can stand beside the whole forecast."""
    groups, out = totals_of(panel), {k: [] for k in ("actual", "predicted", "errors", "unit")}
    for actual, predicted, origin in zip(
        tested["actual"], tested["predicted"], tested["origins"], strict=True
    ):
        made = add_up(predicted, groups)
        gap = add_up(predicted - actual, groups)
        both = add_up((np.isfinite(predicted) & np.isfinite(actual)).astype(float), groups)
        parts = add_up(np.isfinite(predicted).astype(float), groups)
        gap = np.where(both >= 0.5 * parts, gap, np.nan)
        unit = usual_change(total_history(cut(panel, origin), settings, groups), settings["season"])
        unit = np.repeat(unit[:, None], made.shape[1], 1)
        for name, values in zip(out, (made - gap, made, gap / unit, unit), strict=True):
            out[name].append(values)
    return {name: np.stack(values) for name, values in out.items()}


def total_widths(panel: dict, settings: dict, tested: dict) -> dict[str, list[float] | None]:
    """The width of the range for each level, from the errors of its own totals. The ends of the ranges of the parts
    cannot be added up: some parts are too high while others are too low."""
    errors, groups = total_tests(panel, settings, tested)["errors"], totals_of(panel)
    horizon, out = errors.shape[-1], {}
    for level in dict.fromkeys(g[0] for g in groups):
        mine = [i for i, g in enumerate(groups) if g[0] == level]
        out[level] = range_widths(errors[:, mine].reshape(-1, horizon), settings.get("level", LEVEL))
    return out


def total_forecast(fitted: dict, panel: dict, values: np.ndarray) -> dict:
    """The totals of a forecast, with their ranges. `values` holds that of the parts."""
    settings, groups = fitted["spec"]["split"], totals_of(panel)
    history, made = total_history(panel, settings, groups), add_up(values, groups)
    half = np.full(made.shape, np.nan)
    for i, (level, _, _) in enumerate(groups):
        if (widths := fitted["totals"].get(level)) is not None:
            half[i] = widths
    half *= usual_change(history, settings["season"])[:, None]
    low, high, never = made - half, made + half, _never_negative(history)
    low[never] = np.maximum(low[never], 0.0)
    return {"groups": groups, "history": history, "predicted": made, "low": low, "high": high}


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


def average_tests(tests: list[dict], spec: dict, own: dict | None = None) -> dict:
    """The backtest of an average from those of its members, without learning anything again."""
    own = core.own_scores(spec) if own is None else own
    first = tests[0]
    predicted = sum(t["predicted"] / len(tests) for t in tests)
    scores = [
        forecast_metrics(a, p, u[:, 0], own)
        for a, p, u in zip(first["actual"], predicted, first["unit"], strict=True)
    ]
    out = {**first, "scores": scores, "predicted": predicted}
    out["errors"] = (predicted - first["actual"]) / first["unit"]
    return out | {"last": average_of([t["last"] for t in tests], spec)}


def backtest(panel: dict, spec: dict, on_fold=None, own: dict | None = None, on_series=None) -> dict:
    """Forecast every validation window from the periods before it, as it would have been done then.

    Returns the scores per window, and arrays of (window, series, step): actual, predicted and unit errors.
    """
    settings, own = spec["split"], core.own_scores(spec) if own is None else own
    horizon, delay = int(settings["horizon"]), delay_of(settings)
    scores, parts, fitted = [], [], None
    origins = window_origins(settings)
    for number, origin in enumerate(origins, 1):
        history = cut(panel, origin)
        fitted = fit_forecaster(history, spec, on_series and partial(on_series, number - 1, len(origins)))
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


def fit_final(panel: dict, spec: dict, tested: dict, on_series=None) -> dict:
    """Fit on all development periods, with ranges from the validation windows. When data arrives late, the periods
    right before the test were not known yet at its start, so they are left out."""
    settings = spec["split"]
    known = cut(panel, last_period(panel) - delay_of(settings)) if settings["test_size"] else panel
    fitted = fit_forecaster(known, spec, on_series)
    errors = tested["errors"]
    fitted["range"] = range_widths(errors.reshape(-1, errors.shape[-1]), settings.get("level", LEVEL))
    if settings.get("levels"):
        fitted["totals"] = total_widths(panel, settings, tested)
    return fitted


def prepare_history(lf: pl.LazyFrame, spec: dict, code: Any = None) -> pl.DataFrame:
    """Read rows as the training rows were read. Unlike in other tasks, filters apply here too: the rows are
    history to learn from, not questions that each need an answer."""
    plain = core.prepare_for_scoring(lf, {**spec, "steps": []}, code)
    return core.apply_steps(plain.drop(core.SIGNS_SAID, strict=False), spec["steps"], code=code)[0]


def used_ahead(spec: dict) -> list[str]:
    """The columns whose values this model needs for the periods to forecast."""
    can = "ahead" in reads(spec)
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
        first, last = (int(s) + delay_of(settings) + 1 for s in steps[[0, -1]])
        every = settings["every"] if str(settings["every"]).isalpha() else "period"
        later = f"the {last} {every}s" if first == 1 and last > 1 else f"{every} {first}"
        later += f" to {last}" if 1 < first < last else ""
        said = [str(d).removesuffix(" 00:00:00") for d in period_dates(ends, settings)]
        when = said[0] if said[0] == said[1] else f"{said[0]} to {said[1]}"
        who = f" for {panel['names'][line]}" if settings.get("group") else ""
        others = int(absent.any(axis=1).sum()) - 1
        raise PipelineError(
            f"Plan missing{who}, {when} ({later} after the last row): '{name}' has no value there"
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
    learned = {k: v for one in fitted_members(fitted) for k, v in (one["model"].get("known") or {}).items()}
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
    if events and reads(spec) and spec["split"]["every"] != "number":
        ends = last_period(panel) + reach_of(spec["split"])
        end = period_dates(np.array([ends]), spec["split"]).cast(pl.Date)[0]
        latest = max(day for day, _ in events["days"])
        if (end - date.fromisoformat(latest)).days > 200:
            notes.append(
                f"The list of holidays and events ends on {latest}. Later ones are not known to the model. Train "
                "again with a longer list."
            )
    return notes


def _used_notes(forms: list[dict], several: bool) -> list[str]:
    """When ARIMA did not simply learn again from a longer history."""
    notes = []
    for how, words in (
        ("shorter", "has a shorter history than in training, so ARIMA uses the numbers learned then"),
        ("new", "was not in training, so ARIMA looked for its orders now, untested"),
        ("none", "has no ARIMA model and repeats its last season"),
    ):
        if names := [str(f["series"]) for f in forms if f.get("how") == how]:
            who = "This series" if not several else names[0]
            if len(names) > 1:
                who, words = (
                    f"{len(names):,} series",
                    words.replace("has", "have", 1).replace("was", "were", 1),
                )
                words = words.replace("its", "their").replace("repeats", "repeat")
            listed = f": {', '.join(names[:5])}" if len(names) > 1 else ""
            notes.append(f"{who} {words}{listed}.")
    return notes


def forecast_rows(
    fitted: dict, df: pl.DataFrame, plan: dict | None = None, whole: bool = True
) -> tuple[pl.DataFrame, dict, list[str]]:
    """The forecast for prepared rows: one row per series and period, then the totals. Also the panel, and notes.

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
    values, forms = forecast(fitted, panel)
    notes += _used_notes(forms or [], bool(settings.get("group"))) + far_values(panel, values)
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
    out = pl.DataFrame(columns)
    if count and settings.get("levels"):
        found = total_forecast(fitted, panel, values)
        kinds = [group] * count + [level for level, _, _ in found["groups"]]
        more = {
            settings["time"]: period_dates(np.tile(ahead, len(found["groups"])), settings),
            group: np.repeat(np.array([value for _, value, _ in found["groups"]], dtype=object), horizon),
            target: found["predicted"].ravel(),
            f"{target}_low": found["low"].ravel(),
            f"{target}_high": found["high"].ravel(),
        }
        out = pl.concat([out, pl.DataFrame({c: more[c] for c in out.columns}, schema=out.schema)])
        out.insert_column(
            1, pl.Series(f"{target}_level", np.repeat(np.array(kinds, dtype=object), horizon), pl.String)
        )
    return out, panel, notes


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
    if settings["combine"] != "sum" or settings["every"] in ("number", *WITHIN_A_DAY):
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
            return _partial_series(df, settings, day)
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


def _partial_series(df: pl.DataFrame, settings: dict, day: Any) -> list[str]:
    """A note about single series whose last day ends early. Many series end at a different hour each day, so one is
    named only when it ends earlier than ever before, by more than its days differ."""
    if not (group := settings.get("group")):
        return []
    time, hour = pl.col(settings["time"]), pl.col("end").dt.time().cast(pl.Duration("us"))
    rows = df.select(pl.col(group).cast(pl.String).alias(SERIES), time.alias("end")).drop_nulls()
    ends = rows.group_by(SERIES, pl.col("end").dt.date().alias("day")).agg(pl.col("end").max())
    ends = ends.with_columns(hour.alias("hour"), (pl.col("day") == day).alias("last"))
    usual, last = pl.col("hour").filter(~pl.col("last")), pl.col("hour").filter("last").first()
    early = (
        ends.group_by(SERIES)
        .agg(
            pl.col("end").filter("last").first(),
            (usual.len() >= 10).alias("enough"),
            (usual.min() - last > pl.max_horizontal(usual.max() - usual.min(), pl.duration(hours=1))).alias(
                "early"
            ),
        )
        .filter(pl.col("enough") & pl.col("early"))
        .sort(SERIES)
    )
    if not early.height:
        return []
    named = ", ".join(
        f"{name} at {end:%H:%M}" for name, end in early.head(5).select(SERIES, "end").iter_rows()
    )
    more = f" and {early.height - 5:,} others" if early.height > 5 else ""
    return [
        f"On the last day, {day}, some series end earlier than on any day before: {named}{more}. Their totals may be too "
        f'low. To leave out the last day, add a filter step: {settings["time"]} < date("{day}").'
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
