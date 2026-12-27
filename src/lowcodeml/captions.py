"""The number, caption and description of every figure and table in a report, and how a paper writes its numbers.

A description says what kind of picture it is, what it shows, how many rows are behind it and what is said about it. It
is made from what was asked and from the numbers that are kept, never from a guess: a picture without a sentence gets
none.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from .chartkinds import KINDS
from .words import listed, num, plural

STYLES = ("plain", "paper")
FEW = 20  # rows; a percentage of fewer needs its count beside it

_KINDS = {k: v.title for k, v in KINDS.items()} | {"histogram": "Histogram", "scatter": "Cloud of points"}
_OF_ACTION = {
    **{"boxes": "Box plot", "tried_row": "Bars", "try_row": "Bars", "scatter": "Cloud of points"},
    **{"regression": "Estimates with their range", "survival_curves": "Curves over time"},
    **{
        "survival_factors": "Estimates with their range",
        "explain_change": "Bars",
        "time_pattern": "Line over time",
    },
    **{
        "forecast_view": "Line over time",
        "backtest_view": "Line over time",
        "blank_map": "Map of the blanks",
    },
}
# What a picture is, told by the columns of its numbers.
_OF_KEYS = (
    ({"from", "to"}, "Histogram"),
    ({"false_alarms", "found"}, "Curve"),
    ({"predicted", "observed"}, "Line with points"),
    ({"predicted", "residual"}, "Cloud of points"),
    ({"expected", "observed"}, "Cloud of points"),
    ({"certainty", "right"}, "Line with points"),
    ({"round"}, "Curve over the rounds"),
    ({"time"}, "Line over time"),
    ({"estimate", "low", "high"}, "Estimates with their range"),
    ({"mean", "low", "high"}, "Averages with their range"),
    ({"group", "n", "mean"}, "Averages with their range"),
)


def _name(column: dict) -> str:
    name = str(column.get("label") or column["key"])
    return "number of rows" if name.lower() == "rows" else name


def _what(finding: dict, part: dict) -> tuple[str, str]:
    """The kind of picture and what it shows, in the names of the columns."""
    chart, columns = (finding.get("chart") or {}) if part is finding else {}, part.get("columns") or []
    if not columns:  # left out of a file; what the picture shows can still be said
        columns = [{"key": name, "label": name} for name in part.get("heads") or []]
    if chart.get("kind"):
        kind = _KINDS.get(chart["kind"], "Chart")
        across, up, colour = chart.get("across"), chart.get("up"), chart.get("colour")
        if chart["kind"] in ("histogram", "box", "steps") and not up:
            up, across = across, colour
            colour = None
        ways = {
            "mean": "average",
            "median": "middle value",
            "sum": "total",
            "min": "lowest",
            "max": "highest",
        }
        how = ways.get(chart.get("summary") or "", "")
        if not up and chart.get("columns"):
            return kind, listed(chart["columns"])
        what = f"{how} {up}".strip() if up else "number of rows"
        by = [b for b in (across, colour) if b and b != up]
        return kind, what + (f" by {listed(by)}" if by else "")
    asked = finding.get("request") or {}
    action, params = asked.get("action", ""), asked.get("params") or {}
    keys = {c["key"] for c in columns}
    kind = next((k for own, k in _OF_KEYS if own <= keys), None)
    if action == "compare_groups" and part is finding:
        kind = "Box plot" if params.get("method") == "rank" else kind or "Averages with their range"
        return part.get("kind") or kind, f"{params.get('value')} by {params.get('group')}"
    kind = part.get("kind") or kind or _OF_ACTION.get(action) or ("Bars" if columns else "Chart")
    labels, numbers = [c for c in columns if not c.get("num")], [c for c in columns if c.get("num")]
    if part.get("draw") or (labels and numbers):
        drawn = (part.get("draw") or {}).get("value")
        shown = (
            next((c for c in numbers if c["key"] == drawn), numbers[-1 if drawn else 0]) if numbers else None
        )
        if shown and labels:
            return kind, f"{_name(shown)} by {_name(labels[0])}"
    return kind, listed([_name(c) for c in columns], 4)


def _named(kind: str, what: str) -> str:
    head, ranged, _ = kind.partition(" with their range")
    return f"{head} of {what}{', with their range' if ranged else ''}" if what else kind


def _size(part: dict) -> str:
    rows = part.get("rows") or []
    if not rows:
        return ""
    total, first = part.get("rows_total") or len(rows), (part.get("columns") or [{}])[0]
    return f"{plural(total, 'row' if first.get('num') else 'line')} of numbers"


def _behind(finding: dict) -> str:
    """How many rows of the table are behind it, from the words that the program wrote about that."""
    found = re.match(r"(?:.*?: )?(?:all )?([\d,]+)(?: of [\d,]+)? rows\b", finding.get("scope") or "", re.I)
    return f"{found[1]} rows" if found else ""


def first_sentence(text: str | None) -> str:
    text = (text or "").strip()
    found = re.match(r".+?[.!?](?=\s+[A-Z“‘\"'(]|\s*$)", text, re.S)
    return found[0] if found else text


def describe(finding: dict, part: dict | None = None) -> str:
    """What a picture shows, for somebody who cannot see it: kind, columns, size and the sentence about it."""
    part = part or finding
    kind, what = _what(finding, part)
    facts = [_named(kind, what), _size(part), _behind(finding)]
    message = part.get("caption") or first_sentence(part.get("text"))
    return " ".join(filter(None, [f"{', '.join(filter(None, facts))}.", message]))


def _about(finding: dict, part: dict) -> str:
    kind, what = _what(finding, part)
    return ", ".join(filter(None, [_named(kind, what), _behind(finding)])) + "."


def _of_table(finding: dict, part: dict, figure: int | None) -> str:
    if figure:
        return f"The numbers behind Figure {figure}."
    columns = part.get("columns") or []
    labels, numbers = [
        [str(c.get("label") or c["key"]) for c in columns if bool(c.get("num")) == num]
        for num in (False, True)
    ]
    title = part.get("title") if part is not finding else None
    said = f"{title}: " if title else ""
    if any(re.fullmatch(r"g\d+", c["key"]) for c in columns):
        return f"{said}{'the' if said else 'The'} groups beside each other, one line for each column."
    if labels and numbers:
        text = f"{said}{listed(numbers, 4)} for each {listed(labels, 3)}"
    else:
        text = f"{said}{listed(labels or numbers, 4)}"
    return f"{text[0].upper()}{text[1:]}."


def numbered(findings: Iterable[dict]) -> list[list[dict]]:
    """For each result, and each of its parts, the number and caption of its figure and of its table.

    `caption` is the sentence that a person wrote in place of the program's own. It stands under the picture, or above
    the table if there is no picture."""
    figures = tables = 0
    out = []
    for finding in findings:
        parts = []
        if "block" in finding:  # a heading or a text has neither
            out.append(parts)
            continue
        for part in [finding, *(finding.get("more") or [])]:
            one: dict[str, Any] = {}
            own = (part.get("caption") or "").strip()
            if part.get("image"):
                figures += 1
                one["figure"] = f"Figure {figures}"
                one["about"] = own or _about(finding, part)
                one["alt"] = describe(finding, part)
            if part.get("rows") and part.get("columns"):
                tables += 1
                one["table"] = f"Table {tables}"
                behind = figures if "figure" in one else None
                one["caption"] = (own if not behind else "") or _of_table(finding, part, behind)
            parts.append(one)
        out.append(parts)
    return out


# ---- numbers as a paper writes them


def p_paper(p: float | None) -> str:
    """Two digits, and at least P < 0.001. Close to 0.05 a third digit, so that it does not seem to cross the line."""
    if p is None:
        return "–"
    if p < 0.001:
        return "< 0.001"
    if p > 0.99:
        return "> 0.99"
    if p < 0.01 or 0.045 <= p < 0.055:
        return f"{p:.3f}"
    return f"{p:.2f}"


_P = re.compile(r"\bp (=|<) ([\d.]+\d)")
_SHARE = re.compile(r"^([\d,]+) \(([\d.]+%)\)$")
_ROWS_OF = re.compile(r"^(.*) \(([\d,]+)\)$")


def paper_text(text: str | None) -> str | None:
    if not text:
        return text

    def said(match: re.Match) -> str:
        p = float(match[2])
        words = p_paper(p if match[1] == "=" else min(p, 0.0005))
        return f"P {words}" if words[0] in "<>" else f"P = {words}"

    return _P.sub(said, text)


def _span(low: Any, high: Any) -> str:
    return "" if low is None or high is None else f"{num(low, 3)} to {num(high, 3)}"


def paper_table(columns: list[dict], rows: list[dict]) -> tuple[list[dict], list[dict]]:
    """The same table with "12 of 48 (25%)", "mean (SD)", ranges in one column and p to two digits."""
    keys = [c["key"] for c in columns]
    names = {c["key"]: _name(c) for c in columns}
    rows = [dict(r) for r in rows]
    heads = [dict(c) for c in columns]

    def merge(first: str, second: str, label: str, write: Any) -> None:
        for r in rows:
            if not isinstance(r.get(first), str) and not isinstance(r.get(second), str):
                r[first] = write(r.get(first), r.get(second))
        for c in heads:
            if c["key"] == first:
                c.update(label=label)
        heads[:] = [c for c in heads if c["key"] != second]

    if {"mean", "sd"} <= set(keys):
        merge(
            "mean",
            "sd",
            f"{names['mean']} (SD)",
            lambda m, s: "" if m is None else num(m) + ("" if s is None else f" ({num(s, 3)})"),
        )
    if {"low", "high"} <= set(keys):
        ranged = names["low"].startswith("95%") or names["low"] in ("from", "low", "From")
        merge("low", "high", "95% range" if ranged else f"{names['low']} to {names['high']}", _span)
    for c in heads:
        if c["key"] in ("p", "p_holm", "p_adjusted"):
            for r in rows:
                if isinstance(r.get(c["key"]), int | float):
                    r[c["key"]] = p_paper(r[c["key"]])
                elif isinstance(r.get(c["key"]), str):
                    r[c["key"]] = _p_cell(r[c["key"]])
        # An overview says "12 (25.0%)" under a head with the rows of the group.
        whole = _ROWS_OF.match(_name(c)) if re.fullmatch(r"g\d+", c["key"]) else None
        for r in rows if whole else ():
            if found := _SHARE.match(str(r.get(c["key"]))):
                count, share = int(found[1].replace(",", "")), float(found[2][:-1])
                known = round(count * 100 / share) if share else None
                total = int(whole[2].replace(",", ""))
                # Blanks make the whole smaller; the share tells how many rows were known.
                near = total if known is None or abs(count / total * 100 - share) < 0.06 else known
                r[c["key"]] = f"{count:,} of {near:,} ({_whole(share)}%)"
    return heads, rows


def _whole(share: float) -> str:
    return f"{share:.0f}" if share >= 10 or share == 0 else f"{share:.1f}".removesuffix(".0")


def _p_cell(text: str) -> str:
    if text.startswith("<"):
        return "< 0.001"
    try:
        return p_paper(float(text))
    except ValueError:
        return text


def with_counts(columns: list[dict], rows: list[dict], counts: list[dict], paper: bool) -> list[dict]:
    """Shares within each line of a cross table, with their counts where the line has few rows, or always in a paper."""
    keys = [c["key"] for c in columns if re.fullmatch(r"c\d+", c["key"])]
    out = []
    for row, count in zip(rows, counts, strict=True):
        total, new = count.get("total"), dict(row)
        if isinstance(total, int) and (paper or total < FEW):
            for k in keys:
                if isinstance(row.get(k), str) and row[k].endswith("%") and isinstance(count.get(k), int):
                    share = _whole(float(row[k][:-1])) + "%" if paper else row[k]
                    new[k] = f"{count[k]:,} of {total:,} ({share})"
        out.append(new)
    return out
