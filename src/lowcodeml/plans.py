"""How many rows does a test need, and what can the rows that are there show? For two groups of the same size."""

from __future__ import annotations

import math
from collections.abc import Callable

from . import decide
from .portable import PipelineError
from .project import Store
from .stats import show

KINDS = ("average", "share", "time")
ALPHA, POWER = 0.05, 0.8


def plan_rows(
    store: Store | None = None,
    kind: str = "average",
    *,
    smallest: float | None = None,
    rows: int | None = None,
    spread: float | None = None,
    base: float | None = None,
    power: float = POWER,
    alpha: float = ALPHA,
) -> dict:
    """How many rows per group a comparison of two groups needs, or what a number of rows can show.

    `kind` is what is compared: `average`, which needs the `spread` (standard deviation) of the number; `share`, which
    needs `base`, the share in the first group from 0 to 1; or `time` until something happens, where `base` is the share
    to whom it happens in the first group while they are watched. `smallest` is the smallest difference that matters, in
    the unit of the number, or as a share (0.05 for 5 points). Give `smallest` to get the rows, or `rows` to get the
    smallest difference that so many rows per group show.
    """
    if kind not in KINDS:
        raise PipelineError("kind must be average, share or time.")
    if (smallest is None) == (rows is None):
        raise PipelineError(
            "Give the smallest difference that matters to you, or the number of rows per group that you have. The "
            "difference that was found in the data does not belong here: it only repeats the p-value."
        )
    if not 0.5 <= power < 1 or not 0 < alpha <= 0.2:
        raise PipelineError("power must lie between 0.5 and 1, and alpha between 0 and 0.2.")
    if kind == "average":
        if not spread or not math.isfinite(spread) or spread <= 0:
            raise PipelineError("Say how much the number varies: give its standard deviation, above 0.")
    elif base is None or not 0 < base < 1:
        raise PipelineError("Give the share in the first group, between 0 and 1, such as 0.1 for 10%.")
    if rows is not None and not 2 <= rows <= decide.MOST_ROWS:
        raise PipelineError("The number of rows per group must lie between 2 and ten million.")

    def found(count: float, size: float) -> float:
        if kind == "average":
            return decide.average_power(count, size / spread, alpha)
        law = decide.share_power if kind == "share" else decide.event_power
        return law(count, base, base + size, alpha)

    if smallest is not None:
        out = _needed(found, kind, smallest, base, power)
    else:
        out = _shown(found, kind, rows, base, spread, power)
    size, count = out["smallest"], out["rows"]
    if kind == "time" and size is not None:
        out["events"] = math.ceil(count * (2 * base + size))
    sentence = _sentence(out, kind, base, spread, power, smallest is not None)
    top = max(4, count * 2)
    steps = sorted({max(2, round(top * i / 40)) for i in range(1, 41)} | {count})
    return {
        "question": "How many rows do I need?" if smallest is not None else "What can these rows show?",
        "kind": kind,
        **out,
        "total": 2 * count,
        "power": power,
        "alpha": alpha,
        "spread": spread if kind == "average" else None,
        "base": base if kind != "average" else None,
        "sentence": sentence,
        "curve": [{"rows": k, "chance": found(k, size)} for k in steps] if size is not None else [],
        "others": _others(found, kind, size, base, power) if size is not None else [],
        "method": {
            "average": "t-test of two averages (noncentral t)",
            "share": "Chi-squared test of two shares (normal curve)",
            "time": "Log-rank test (Schoenfeld)",
        }[kind],
        "notes": _notes(kind, count, out),
    }


def _fits(kind: str, base: float | None, size: float) -> bool:
    return kind == "average" or 0 < base + size < 1


def _needed(found: Callable, kind: str, smallest: float, base: float | None, power: float) -> dict:
    if not math.isfinite(smallest) or smallest == 0:
        raise PipelineError(
            "The smallest difference that matters cannot be 0. Any test needs endless rows for that."
        )
    if not _fits(kind, base, smallest):
        raise PipelineError(
            f"{base:.1%} and a difference of {100 * smallest:g} points give {base + smallest:.1%}, which is no share. "
            "Give the difference as a share: 0.05 for 5 points."
        )
    rows = decide.rows_for(lambda count: found(count, smallest), power)
    if rows is None:
        raise PipelineError(
            "More than ten million rows per group would be needed. Choose a larger difference."
        )
    return {"rows": rows, "smallest": smallest, "lower": None}


def _shown(
    found: Callable, kind: str, rows: int, base: float | None, spread: float | None, power: float
) -> dict:
    if kind == "average":
        size = decide.size_for(lambda s: found(rows, s), power, 1_000 * spread)
        return {"rows": rows, "smallest": size, "lower": None}
    up = decide.size_for(lambda s: found(rows, s), power, (1 - base) * (1 - 1e-9))
    down = decide.size_for(lambda s: found(rows, -s), power, base * (1 - 1e-9))
    size = up if up is not None else None if down is None else -down
    return {"rows": rows, "smallest": size, "lower": None if down is None else -down}


def _others(found: Callable, kind: str, size: float, base: float | None, power: float) -> list[dict]:
    """The rows for smaller and larger differences: half the difference needs about four times the rows."""
    out = []
    for part in (0.5, 0.75, 1, 1.5, 2):  # the last digits of a difference must not cost a row
        if _fits(kind, base, size * part):
            rows = decide.rows_for(lambda count, part=part: found(count, size * part), power - 1e-9)
            out.append({"smallest": size * part, "rows": rows})
    return out


def _words(kind: str, size: float) -> str:
    if kind == "average":
        return show(abs(size))
    said = f"{100 * abs(size):.3g}"
    return f"{said} point{'' if said == '1' else 's'}"


def _sentence(out: dict, kind: str, base, spread, power: float, asked_rows: bool) -> str:
    size, rows = out["smallest"], out["rows"]
    if size is None:
        return f"{rows:,} rows per group are too few to show any difference in {power:.0%} of such studies."
    if kind == "average":
        what = f"a difference of {_words(kind, size)}, if the number varies by {show(spread)} (standard deviation)"
    elif kind == "share":
        what = f"a change from {base:.1%} to {base + size:.1%}"
    else:
        what = f"a change from {base:.1%} to {base + size:.1%} of those to whom it happens while they are watched"
    if asked_rows:
        extra = f" It must happen to about {out['events']:,} of them." if kind == "time" else ""
        return f"You need {rows:,} rows per group, {2 * rows:,} in all, to find {what}, in {power:.0%} of such studies.{extra}"
    down = ""
    if kind != "average" and out["lower"] is not None and size > 0:
        down = f", or down to {base + out['lower']:.1%}"
    return f"{rows:,} rows per group show {what}{down}, in {power:.0%} of such studies. A smaller one can stay unseen."


def _notes(kind: str, rows: int, out: dict) -> list[str]:
    notes = [
        "For two groups of the same size and a two-sided test. Decide the number before you look at the outcome, and "
        "test once it is reached.",
        "Add the rows that you expect to lose, such as people who leave.",
    ]
    if kind != "average" and rows < 50:
        notes.append("With so few rows the number is rough. Plan some more.")
    if kind == "time":
        notes.append("It counts how many times it happens, so watching for longer needs fewer rows.")
    return notes
