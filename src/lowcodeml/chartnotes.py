"""Notes on a chart: a text at a point, at a line, over a stretch or at a mark. Their places are in the units of the
axes, so a note stays where it belongs when somebody zooms, and when the chart is drawn from new rows."""

from __future__ import annotations

import datetime
import math
import re
from typing import Any

from .portable import PipelineError

MOST, LETTERS = 20, 200
KEYS = ("x", "y", "x_to", "y_to", "mark")
HELP = "x=2024-03 is a line, x=3..5 a stretch, x=3,y=4 a point and mark=Norway a mark"


def _place(value: Any, key: str) -> float | str:
    """A number of an axis, or the name of a place on it."""
    if isinstance(value, datetime.date):
        return value.isoformat().replace("T", " ")
    if (
        isinstance(value, int | float)
        and not isinstance(value, bool)
        and math.isfinite(value)
        and key != "mark"
    ):
        return value
    if isinstance(value, str) and 0 < len(value.strip()) <= LETTERS:
        return value.strip()
    raise PipelineError(
        f"{key} of a note must be a number, a date or the name of a place on the chart.", "usage"
    )


def checked(notes: Any) -> list[dict]:
    """The notes as they are kept, or words on what is wrong with one."""
    if not isinstance(notes, list) or any(not isinstance(n, dict) for n in notes):
        raise PipelineError(
            f"notes is a list such as [{{'text': 'Strike', 'x': '2024-03'}}]. {HELP}.", "usage"
        )
    if len(notes) > MOST:
        raise PipelineError(f"A chart can have up to {MOST} notes.")
    out = []
    for note in notes:
        if unknown := set(note) - {"text", *KEYS}:
            raise PipelineError(
                f"A note has no '{sorted(unknown)[0]}'. Use text, {', '.join(KEYS)}.", "usage"
            )
        text = " ".join(str(note.get("text") or "").split())
        if not 1 <= len(text) <= LETTERS:
            raise PipelineError(f"A note needs a text of 1 to {LETTERS} characters.")
        at = {k: _place(note[k], k) for k in KEYS if note.get(k) not in (None, "")}
        shape = set(at)
        if shape not in ({"mark"}, {"x"}, {"y"}, {"x", "y"}, {"x", "x_to"}, {"y", "y_to"}):
            raise PipelineError(f"The note '{text}' needs a place: {HELP}.", "usage")
        for low, high in (("x", "x_to"), ("y", "y_to")):
            if high in at:
                if isinstance(at[low], str) != isinstance(at[high], str):
                    raise PipelineError(
                        f"The two ends of the note '{text}' must be of the same kind.", "usage"
                    )
                both = [at[low], at[high]]
                dates = all(isinstance(v, str) and _DAY.fullmatch(v) for v in both)
                if (dates and both[0].replace("T", " ") > both[1].replace("T", " ")) or (
                    isinstance(both[0], float | int) and both[0] >= both[1]
                ):
                    raise PipelineError(
                        f"The stretch of the note '{text}' must end after it starts.", "usage"
                    )
        out.append({"text": text, **at})
    return out


def parsed(given: str) -> dict:
    """A note from the command line, such as `x=2024-03: Strike`."""
    place, colon, text = given.partition(": ")
    note: dict[str, Any] = {"text": text}
    for part in place.split(",") if not place.startswith("mark=") else [place]:
        key, equals, value = part.strip().partition("=")
        if not (colon and equals and key in ("x", "y", "mark")):
            raise PipelineError(f"Write a note as 'x=2024-03: Strike', not '{given}'. {HELP}.", "usage")
        low, dots, high = value.partition("..") if key != "mark" else (value, "", "")
        note[key] = _number(low)
        if dots:
            note[f"{key}_to"] = _number(high)
    return note


def _number(text: str) -> float | str:
    return float(text) if re.fullmatch(r"-?\d+(\.\d+)?([eE][-+]?\d+)?", text.strip()) else text.strip()


def where(note: dict) -> str:
    """The place of a note in words."""
    if "mark" in note:
        return f"at {note['mark']}"
    if "x" in note and "y" in note:
        return f"at {note['x']} and {note['y']}"
    key = "x" if "x" in note else "y"
    if f"{key}_to" in note:
        return f"from {note[key]} to {note[f'{key}_to']}"
    return f"at {note[key]}"


def _names(node: Any, into: set[str], depth: int = 0) -> set[str]:
    """Every name and date of a result. Outlines and points have none that a note could stand at."""
    if isinstance(node, str):
        into.add(node)
    elif isinstance(node, dict) and depth < 6:
        for key, value in node.items():
            if key not in ("outlines", "scope", "notes", "sentence"):
                _names(value, into, depth + 1)
    elif isinstance(node, list) and depth < 6:
        for value in node:
            _names(value, into, depth + 1)
    return into


def lost(notes: list[dict], result: dict) -> list[str]:
    """What to say about notes at a named place that is not in the chart any more. A page sees more: it knows where its
    axes end."""
    named = [n for n in notes if any(isinstance(n.get(k), str) for k in KEYS)]
    if not named:
        return []
    there = _names(result, set())
    starts = tuple(there)
    out = []
    for note in named:
        gone = [
            v
            for k in KEYS
            if isinstance(v := note.get(k), str)
            and v not in there
            and not any(s.startswith(v) for s in starts)
        ]
        # A day inside a month or a week has its place at the start of that period.
        gone = [v for v in gone if not _between(v, there)]
        if gone:
            out.append(f"The note “{note['text']}” stands at {gone[0]}, which is not in this chart.")
    return out


_DAY = re.compile(r"\d{4}-\d\d(-\d\d)?([ T]\d\d:\d\d(:\d\d(\.\d+)?)?)?")


def _between(value: str, there: set[str]) -> bool:
    days = [t for t in there if _DAY.fullmatch(t)]
    return bool(_DAY.fullmatch(value) and days and min(days) <= value <= max(days))
