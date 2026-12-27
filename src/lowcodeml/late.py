"""Were the chances of a model of the time until something happens right?

Row by row this cannot be said: the rows where it happened first are known first, and they are not like the others. For
many rows together it can. Rows without news count as still going until the day up to which the outcomes are complete,
never until today, and the share for which it happened is worked out as in validation. A verdict therefore needs that day.
"""

from __future__ import annotations

import re
from datetime import UTC, date, datetime

import numpy as np
import polars as pl

from . import portable as core
from .portable import PipelineError

DAYS = {"hours": 1 / 24, "days": 1.0, "weeks": 7.0, "months": 30.4375, "years": 365.25}
MIN_EVENTS = 50  # known events before there is a verdict
MIN_STILL = 10  # rows still going at the moment that the chances are about
SURE, VERY_SURE = 0.05, 0.001  # how rarely chance alone would be as far off: a warning, an alert
SMALL, IN_GROUP, LARGE = (
    0.02,
    0.03,
    0.05,
)  # smaller gaps are never called wrong, for all rows and in a group, and an alert needs more
RISK_ONLY = (
    "This model says who comes first and gives no chances, so there is nothing to compare with what happened."
)


def unit_of(spec: dict, settings: dict) -> str | None:
    """What the time of the model is counted in: as somebody said it, as the dates were counted, or by its name."""
    if settings.get("unit"):
        return settings["unit"]
    for step in spec.get("steps") or []:
        if unit := (step.get("watched") or {}).get("unit"):
            return unit
    words = re.split(r"[^a-z]+", spec["target"].lower())
    return next((unit for unit in DAYS if unit in words or unit[:-1] in words), None)


def lines_of(
    spec: dict, lf: pl.LazyFrame, key: str, actual: str, time: str, strange: dict | None
) -> pl.DataFrame:
    """The ids, how long each row lasted or was watched, and what ended it: 1 is the event of the model, 2 and more
    something else, 0 nothing yet."""
    schema, event = lf.collect_schema(), spec["event"]
    kind = (spec.get("inputs") or {}).get(spec.get("id"), "text")
    yes_no = event["value"] in ("true", "false") and not event.get("ended_by")
    said = (
        core.cast_expr(actual, "boolean", schema[actual]).cast(pl.String)
        if yes_no
        else core.clean_text(actual)
    )
    frame = lf.select(
        core.cast_expr(key, kind, schema[key]).alias("key"),
        said.alias("said"),
        core.clean_text(actual).alias("text"),
        core.cast_expr(time, "number", schema[time]).cast(pl.Float64).alias("time"),
    ).collect()
    names = [event["value"], *(event.get("ended_by") or [])]
    plain = {name.strip().lower(): float(i) for i, name in enumerate(names, 1)}
    frame = frame.filter(pl.col("key").is_not_null() & pl.col("text").is_not_null()).with_columns(
        e=pl.col("said")
        .str.strip_chars()
        .str.to_lowercase()
        .replace_strict(plain, default=0.0, return_dtype=pl.Float64)
    )
    usable = pl.col("time").is_finite() & (pl.col("time") >= 0)
    lost = frame.filter(~usable.fill_null(False) & (pl.col("e") > 0))
    if lost.height and lost.height == int((frame["e"] > 0).sum()):
        raise PipelineError(
            f"In all {lost.height:,} rows where something happened, '{time}' says no time from 0. It must hold how long each "
            "row lasted, in the unit that the model learned.",
            "type_mismatch",
        )
    if lost.height and strange is not None:
        strange[f"no usable {time}"] = lost.height
    return frame.filter(usable.fill_null(False)).select("key", pl.col("time").alias("a"), "e")


def happened_by(time: np.ndarray, codes: np.ndarray, at: float) -> tuple[float, float, float, float]:
    """The share for which it happened by this moment, with a 95% range and its standard error. Rows that were only
    watched for a while count for as long as they were, and other outcomes as such (Aalen-Johansen)."""
    moments, place = np.unique(time, return_inverse=True)
    left = len(time) - np.append(0, np.cumsum(np.bincount(place))[:-1])
    ended = np.bincount(place, codes > 0, len(moments))
    mine = np.bincount(place, codes == 1, len(moments))
    use = (moments <= at) & (ended > 0)
    left, ended, mine = left[use], ended[use], mine[use]
    before = np.append(1.0, np.cumprod(1 - ended / left)[:-1]) if len(left) else left
    share = np.cumsum(before * mine / left)
    total = float(share[-1]) if len(share) else 0.0
    ahead = total - share
    spread = (ahead**2 * ended / (left * np.maximum(left - ended, 1))).sum()
    spread += (before**2 * mine * (left - mine) / left**3).sum()
    spread -= 2 * (ahead * before * mine / left**2).sum()
    error = float(np.sqrt(max(spread, 0.0)))
    if not 0 < total < 1:
        return total, total, total, error
    wide = 1.96 * error / abs((1 - total) * np.log1p(-total))
    return total, 1 - (1 - total) ** np.exp(-wide), 1 - (1 - total) ** np.exp(wide), error


def judge(answers: pl.DataFrame, settings: dict, spec: dict) -> dict:
    """What the model said beside what happened, for all rows together and in three groups by risk, with a verdict where
    one is fair. `answers` are the lines of the record with `real` (the time) and `ended` where an outcome is known."""
    arrive, unit = settings["arrive"], unit_of(spec, settings)
    lines = answers.with_columns(pl.col("h").fill_null(spec["times"][0]), pl.col("s").fill_null(0.0))
    at = lines["h"].mode().sort()[0]  # rows already under way can be asked about another time ahead
    out = {
        "by": float(at),
        "ahead": bool(answers["h"].is_not_null().any()),
        "unit": unit,
        "event": f"{spec['event']['column']} is {spec['event']['value']}",
        "complete": settings.get("complete"),
        "known": int(lines["real"].is_not_null().sum()),
        "asked": lines.height,
        "counted": 0,
        "events": 0,
        "still": 0,
        "groups": [],
        "all": None,
        "verdict": None,
        "why": None,
    }
    lines = lines.filter(pl.col("h") == at)
    news = lines["real"].is_not_null().to_numpy()
    if not news.any():
        return out | {"why": "few"}
    said = lines["a"].cast(pl.Float64).to_numpy()
    time = lines["real"].cast(pl.Float64).to_numpy() - lines["s"].to_numpy()
    codes = lines["ended"].fill_null(0.0).to_numpy().astype(int)
    use = news & (time >= 0)
    if arrive == "all":
        if not settings.get("complete"):
            return out | {"why": "day"}
        if unit is None:
            return out | {"why": "unit"}
        end = datetime.combine(date.fromisoformat(settings["complete"]), datetime.max.time(), UTC).timestamp()
        watched = (end - lines["t"].to_numpy()) / 86_400 / DAYS[unit]
        use = (watched > 0) & ~(news & (time < 0))
        time = np.where(news, time, np.inf)
        codes = np.where(time <= watched, codes, 0)  # what came after that day waits
        time = np.minimum(time, watched)
    said, time, codes = said[use], time[use], codes[use]
    by = (codes == 1) & (time <= at)
    out |= {"counted": len(said), "events": int(by.sum()), "still": int((time > at).sum())}
    if not len(said) or time.max() < at:
        return out | {"why": "still"}
    order = np.argsort(said, kind="stable")
    parts = np.array_split(order, 3) if len(np.unique(said)) >= 3 and len(said) >= 3 * MIN_STILL else []

    def beside(rows: np.ndarray) -> dict:
        share, low, high, error = happened_by(time[rows], codes[rows], at)
        mean = float(said[rows].mean())
        return {"rows": len(rows), "said": mean, "happened": share, "low": low, "high": high, "error": error}

    whole = beside(order)
    groups = [beside(rows) for rows in parts] if all((time[rows] > at).any() for rows in parts) else []
    out |= {"all": whole, "groups": groups}
    if arrive == "some":
        return out | {"why": "some"}
    if out["events"] < MIN_EVENTS:
        return out | {"why": "few"}
    if out["still"] < MIN_STILL:
        return out | {"why": "still"}
    from scipy.stats import chi2

    # One test for all groups together. Where nothing happened yet, the range that was seen is 0, so the one that the
    # answers themselves allow counts at least.
    judged = groups or [whole]
    least = [max(g["error"] ** 2, g["said"] * (1 - g["said"]) / g["rows"], 1e-12) for g in judged]
    off = sum((g["said"] - g["happened"]) ** 2 / v for g, v in zip(judged, least, strict=True))
    gaps = [abs(g["said"] - g["happened"]) for g in (whole, *groups)]
    p, gap = float(chi2.sf(off, len(judged))), max(gaps)
    alert = p < VERY_SURE and gap >= LARGE
    out["verdict"] = (
        "alert" if alert else "warning" if p < SURE and (gaps[0] >= SMALL or gap >= IN_GROUP) else "ok"
    )
    return out | {"p": p}


def words(found: dict) -> str | None:
    """What was said and what happened, in one sentence."""
    if not (whole := found["all"]):
        return None
    when = f"within {found['by']:g}" if found["ahead"] else f"by {found['by']:g}"
    return (
        f"Said {whole['said']:.0%}, happened {whole['happened']:.0%} ({whole['low']:.0%} to {whole['high']:.0%}) "
        f"{when}{' ' + found['unit'] if found['unit'] else ''}."
    )


def waiting(found: dict, spec: dict) -> str | None:
    """Why there is no verdict on the chances yet."""
    when = f"{found['by']:g}{' ' + found['unit'] if found['unit'] else ''}"
    known = f"So far {found['events']:,} {'is' if found['events'] == 1 else 'are'} known"
    return {
        "few": f"No verdict on the chances yet: that takes {MIN_EVENTS} rows where it happened by {when}. {known}.",
        "day": "Until which day are the outcomes complete? Rows without news count as still going until that day, so "
        "without it there is no verdict.",
        "unit": f"Is '{spec['target']}' counted in hours, days, weeks, months or years? Without that, nobody knows how "
        "long the rows without news have been watched.",
        "still": f"No verdict on the chances yet: that takes {MIN_STILL} rows that were watched for longer than {when} "
        f"after the answer. So far there {'is' if found['still'] == 1 else 'are'} {found['still']:,}.",
        "some": "Outcomes come only for some rows, which are not like the others. So there is no verdict.",
    }.get(found["why"])
