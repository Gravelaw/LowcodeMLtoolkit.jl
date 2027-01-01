"""The numbers of a kept result, each under a name, so that a text can take one in and an update can compare them.

A number is named by the line and the column that it stands in, or by what a test calls it: "west, mean of income" or
"p". It is read from the stored result each time, and written as the result writes it.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from typing import Any

from .words import num, p_text, precision

MOST = 400  # numbers of one result that are offered
# What a test found, beside its tables. The browser sends these along with a result, and Python takes them from its own.
MAIN = (
    "estimate",
    "interval",
    "p",
    "statistic",
    "df",
    "effect",
    "n",
    "r_squared",
    "estimand",
    "average",
    "chance",
    "references",
)
_SHARES = re.compile(r"(?:The )?share of .* minus (?:the share|that) ", re.I | re.S)
_LOW = ("low", "95% low", "from")
_HIGH = ("high", "95% high", "to")


def main_of(answer: dict) -> dict:
    """The few numbers of an answer that no table of the result holds."""
    out = {k: answer[k] for k in MAIN if answer.get(k) is not None}
    if isinstance(out.get("n"), dict):
        out["n"] = {k: v for k, v in out["n"].items() if k in ("used", "excluded", "events", "pairs")}
    if isinstance(out.get("average"), dict):  # of a change between two periods, which may be about a total
        out["average"] = {k: out["average"][k] for k in ("estimate", "interval", "p") if k in out["average"]}
    else:
        out.pop("average", None)
    return out


def _is_number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)


def _entry(name: str, value: Any, said: str, span: Any = None) -> dict:
    out = {"name": name, "value": value, "said": said}
    if span and all(_is_number(v) for v in span):
        out |= {"low": span[0], "high": span[1]}
    return out


def _of_test(found: dict, say_p: Callable[[float | None], str]) -> list[dict]:
    out = []
    interval = found.get("interval")
    if _is_number(found.get("estimate")):
        out.append(_entry("estimate", found["estimate"], num(found["estimate"]), interval))
        if interval and all(_is_number(v) for v in interval):
            out += [
                _entry(f"{side} end of the 95% range", v, num(v))
                for side, v in zip(("lower", "upper"), interval, strict=True)
            ]
    if _SHARES.match(str(found.get("estimand"))) and _is_number(found.get("estimate")):
        # A difference between two shares, as the sentence says it: 16.4 points, and not 0.1645.
        ends = zip(("lower", "upper"), interval or (), strict=False)
        out.append(_entry("difference in points", 100 * found["estimate"], f"{100 * found['estimate']:.1f}"))
        out += [
            _entry(f"{side} end of the 95% range in points", 100 * v, f"{100 * v:.1f}")
            for side, v in ends
            if _is_number(v)
        ]
    if _is_number(found.get("p")):
        out.append(_entry("p", found["p"], say_p(found["p"])))
    effect = found.get("effect") or {}
    if _is_number(effect.get("value")):
        out.append(
            _entry(
                effect.get("name") or "effect",
                effect["value"],
                num(effect["value"], 3),
                effect.get("interval"),
            )
        )
    if _is_number(found.get("r_squared")):
        out.append(_entry("R²", found["r_squared"], num(found["r_squared"], 3)))
    counts = {"used": "rows used", "excluded": "rows left out", "events": "events", "pairs": "pairs"}
    n = found.get("n") or {}
    return out + [_entry(words, n[k], num(n[k])) for k, words in counts.items() if _is_number(n.get(k))]


def _of_table(part: dict, title: str, say_p: Callable[[float | None], str]) -> list[dict]:
    columns, rows = part.get("columns") or [], part.get("rows") or []
    labels = [c for c in columns if not c.get("num")]
    numbers = [c for c in columns if c.get("num")]
    names = {c["key"]: str(c.get("label") or c["key"]) for c in columns}
    for key in names:  # the head of a group ends with its rows, and those change
        if re.fullmatch(r"g\d+", key):
            names[key] = re.sub(r" \([\d,]+\)$", "", names[key])
    low, high = (
        next((c["key"] for c in numbers if c["key"] == side or names[c["key"]] in words), None)
        for side, words in (("low", _LOW), ("high", _HIGH))
    )
    main = next(
        (c["key"] for c in numbers if c["key"] in ("estimate", "mean", "share", "score", "ratio")), None
    )
    say: dict[str, Any] = {}
    for c in columns:
        values = [r.get(c["key"]) for r in rows]
        if c["key"] in ("p", "p_holm", "p_adjusted"):
            say[c["key"]] = say_p
        else:
            say[c["key"]] = num if c.get("each") else precision(values, names[c["key"]])
    out: list[dict] = []
    for i, row in enumerate(rows, 1):
        # The first label names the line. A second one only helps where the first repeats itself.
        line = next((str(row[c["key"]]) for c in labels[:1] if row.get(c["key"]) not in (None, "")), "")
        if labels and sum(str(r.get(labels[0]["key"])) == line for r in rows) > 1:
            line = ", ".join(str(row[c["key"]]) for c in labels[:3] if row.get(c["key"]) not in (None, ""))
        if not labels:
            line = f"row {i}" if len(rows) > 1 else ""
        for c in columns:
            value, key = row.get(c["key"]), c["key"]
            in_words = isinstance(value, str) and key not in {x["key"] for x in labels[:1]}
            if not (
                _is_number(value) or value == "hidden" or (in_words and re.match(r"^[<>]?\s?[-−]?\d", value))
            ):
                continue
            if isinstance(value, str) and len(value) > 40:
                continue
            name = ", ".join(filter(None, [title, line, names[key]]))
            span = (row.get(low), row.get(high)) if key == main and low and high else None
            out.append(_entry(name, value, value if isinstance(value, str) else say[key](value), span))
            if len(out) >= MOST:
                return out
    return out


def of_result(finding: dict, say_p: Callable[[float | None], str] = p_text) -> list[dict]:
    """The numbers of a result: `name`, `value`, how it is written (`said`), and its range where it has one."""
    out = _of_test(finding.get("answer") or {}, say_p)
    for part in [finding, *(finding.get("more") or [])]:
        title = str(part.get("title") or "") if part is not finding else ""
        out += _of_table(part, title, say_p)
    seen: dict[str, int] = {}
    for one in out:  # a name that stands twice would lead to the wrong number
        seen[one["name"]] = seen.get(one["name"], 0) + 1
    return [one for one in out if seen[one["name"]] == 1][:MOST]


def differences(old: list[dict], new: list[dict]) -> list[dict]:
    """What changed from one result to a later one: each number that is written differently, and those that are gone or
    new. `within`: whether chance alone could explain it, told by the 95% ranges, where both have one."""
    before, after = {o["name"]: o for o in old}, {n["name"]: n for n in new}
    out = []
    for name in [*before, *(n for n in after if n not in before)]:
        was, now = before.get(name), after.get(name)
        if was and now and was["said"] == now["said"]:
            continue
        one: dict = {"name": name, "was": was and was["said"], "now": now and now["said"]}
        if was and now and "low" in was and "low" in now:
            spread = [(o["high"] - o["low"]) / 2 for o in (was, now)]
            one["within"] = abs(now["value"] - was["value"]) <= math.hypot(*spread)
        out.append(one)
    return out


def in_words(change: dict) -> str:
    """Such as: Average income west: 41,200, was 38,900. Same within chance."""
    name = change["name"][:1].upper() + change["name"][1:]
    if change["now"] is None:
        return f"{name}: no longer there, was {change['was']}."
    if change["was"] is None:
        return f"{name}: {change['now']}, was not there."
    said = f"{name}: {change['now']}, was {change['was']}."
    if "within" in change:
        said += " Same within chance." if change["within"] else " More than chance alone would explain."
    return said
