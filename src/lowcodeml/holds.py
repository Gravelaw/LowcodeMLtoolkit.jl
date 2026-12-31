"""What a report gives away: single rows, small groups, and how they are left out before a file leaves the project.

A kept result is looked at part by part. A table or picture counts as single rows unless it is known that every line of
it stands for several: what nobody thought of here is asked about, never passed over. Small groups are found by the
number of rows behind each figure, or by the number of people where a column says who. Hiding a small group hides so
many others that its number cannot be worked out from the rest and the totals.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable
from typing import Any

import polars as pl

from . import data
from .portable import PipelineError
from .project import Store, file_lock
from .words import listed, num, plural, precision

SMALLEST, LEAST, MOST = 5, 3, 20  # rows of the smallest group that is shown, and what can be chosen
HIDDEN = "hidden"
CHOICES = ("hide", "keep")
ROWS_LEFT = (
    "The values of single rows are left out of this file. Where the picture shows them as marks, their place can still "
    "be read roughly."
)
GROUPS_LEFT = "“hidden” stands for groups with fewer than {} {}, and for others from which their numbers could be worked out."

# Where the number of rows behind a line stands, for each kind of answer.
_COUNTS = {
    **dict.fromkeys(("summarize", "line", "bars", "beside", "stacked", "share", "heatmap"), ("n", "rows")),
    **dict.fromkeys(("histogram", "box", "steps", "boxes", "averages", "density", "hexagons"), ("rows",)),
    "map": ("rows",),
    **{
        "groups": ("size",),
        "compare_groups": ("n",),
        "compare_shares": ("n", "count"),
        "compare_ab": ("n", "count"),
        "compare_steps": ("n", "count"),
        "survey_estimates": ("n",),
        "survival_curves": ("rows",),
        "survival_table": ("rows",),
    },
    "explain_change": ("rows_before", "rows_after"),
    "gaps": ("n0", "n1"),
    "lollipop": ("n0",),
}
_SEVERAL = {"explain_change", "gaps", "compare_shares", "compare_ab"}  # a line stands for two groups
# Answers whose lines are about columns, terms or runs. There is no group of rows behind a single line.
_NO_GROUPS = {
    *("relate_numbers", "relate_columns", "regression", "survival_factors", "together", "clustermap"),
    *("compare", "compare_runs", "importance", "summary", "drift", "partial_dependence", "model_curves"),
}
# The tables of a run, told by their columns. The first are about rows, the others about scores, columns and settings.
_OF_ROWS = ({"predicted", "residual"}, {"value", "push"}, {"expected", "observed"})
_OF_SCORES = (
    {"feature", "importance", "sd"},
    {"false_alarms", "found"},
    {"round", "value"},
    {"round", "training", "validation"},
    {"label", "share", "low", "high"},
    {"label", "score", "sd"},
    {"feature", "average_push", "direction"},
    {"feature", "shuffled", "push_share", "gain_share"},
    {"column", "contribution"},
    {"term", "ratio", "coefficient"},
    {"time", "auc", "brier", "simple"},
    {"time", "predicted", "low", "high"},
    {"column", "here", "all", "difference"},
    {"run", "mean", "sd", "simple"},
    {"lag", "value"},
    {"label", "estimate", "low", "high", "p"},
    {"estimate", "low", "high"},
    {"label", "value", "p"},
)
_BINS = {"from", "to"}  # a class of numbers has no name; its bar stays, without the number
_DOTS = {"box", "steps", "boxes", "strip", "swarm"}  # they draw single rows beside their figures
_ENDS = re.compile(r"^(min|max)( of .*)?$")  # the lowest and highest value are those of one row
_ALONE = {"min", "max", "first", "last", "any_value", "arg_min", "arg_max", "mode", "list", "string_agg"}
_CELL = re.compile(r"^([\d,]+) \(([\d.]+)%\)$")
_ROWS = re.compile(r" \([\d,]+\)$")  # behind the name of a group
_HEAD = re.compile(r"^(.*) \(([\d,]+)\)$")


# ---- which figures must go


def settled(
    cells: dict[tuple, int],
    gone: set[tuple],
    sides: tuple[bool, bool] = (True, True),
    unknown: Iterable[tuple] = (),
) -> set[tuple]:
    """The hidden cells of a table of counts that still have only one possible value.

    `cells`: the count at (row, column). `sides`: whether the totals of the rows and of the columns are known. A cell
    can be another number if a ring of hidden cells can take one row from here and give it there, and nobody has less
    than none. That ring is a way back through the hidden cells, so no equations are needed. `unknown`: single totals
    that nobody hears, each as ("row" or "column", label).
    """
    ways: dict[tuple, set[tuple]] = {}
    for cell in gone:
        row, column = ("row", cell[0]), ("column", cell[1])
        ways.setdefault(row, set()).add(column)  # one more in this cell
        if cells[cell]:
            ways.setdefault(column, set()).add(row)  # one less
    # A total that nobody knows gives and takes as many as needed.
    for known, side in zip(sides, ("row", "column"), strict=True):
        if not known:
            for node in {(side, cell[side == "column"]) for cell in gone}:
                ways.setdefault(node, set()).add(("free", ""))
                ways.setdefault(("free", ""), set()).add(node)
    for node in unknown:
        ways.setdefault(node, set()).add(("free", ""))
        ways.setdefault(("free", ""), set()).add(node)

    def reaches(start: tuple, end: tuple, without: tuple[tuple, tuple]) -> bool:
        seen, waiting = {start}, [start]
        while waiting:
            here = waiting.pop()
            for there in ways.get(here, ()):
                if (here, there) == without or there in seen:
                    continue
                if there == end:
                    return True
                seen.add(there)
                waiting.append(there)
        return False

    out = set()
    for cell in gone:
        row, column = ("row", cell[0]), ("column", cell[1])
        more = reaches(column, row, (column, row))
        if not more and not (cells[cell] and reaches(row, column, (row, column))):
            out.add(cell)
    return out


def to_hide(
    cells: dict[tuple, int],
    small: Iterable[tuple],
    sides: tuple[bool, bool] = (True, True),
    unknown: Iterable[tuple] = (),
) -> set:
    """The small cells and as many others as it takes that none of them can be worked out."""
    gone = set(small)
    while told := settled(cells, gone, sides, unknown):
        cell = min(told, key=lambda c: (cells[c], c))
        if all(sides) and (ring := _ring(cells, gone, cell)):
            gone |= ring
            continue
        beside = [c for c in cells if c not in gone and (c[0] == cell[0] or c[1] == cell[1])] or [
            c for c in cells if c not in gone
        ]
        if not beside:
            break  # nothing is left to hide behind; the totals go as well
        gone.add(min(beside, key=lambda c: (cells[c] == 0, cells[c], c)))
    return gone


def _ring(cells: dict[tuple, int], gone: set[tuple], cell: tuple) -> set[tuple]:
    """The three cells that make a rectangle with this one and cost the fewest rows, so that rows can go round it."""
    best, least = set(), None
    for other in (c for c in cells if c[0] == cell[0] and c != cell):
        for below in (c for c in cells if c[1] == cell[1] and c != cell):
            far = (below[0], other[1])
            if far not in cells or not ((cells[other] and cells[below]) or (cells[cell] and cells[far])):
                continue
            new = {other, below, far} - gone
            cost = (sum(cells[c] for c in new), len(new), sorted(new))
            if least is None or cost < least:
                best, least = new, cost
    return best


def _alike(
    keys: list[tuple], counts: list[int], small: set[int], unknown: tuple[set[str], ...] = ()
) -> set[int]:
    """`to_hide` for lines with one, two or three labels each. The total of any label may be known, unless it is in
    `unknown`, which has a set of labels for each place."""
    if not small:
        return set()
    gone, wide = set(small), len(keys[0]) if keys else 1
    while True:
        before = len(gone)
        for at in range(wide):
            places = {
                i: (k[at] if wide > 1 else "", k[:at] + k[at + 1 :] if wide > 1 else k)
                for i, k in enumerate(keys)
            }
            back = {place: i for i, place in places.items()}
            cells = {place: counts[i] for i, place in places.items()}
            sides = (True, wide > 1)  # with one label, only the total of all lines is there to subtract from
            never = {("row", label) for label in unknown[at]} if unknown and wide > 1 else set()
            if unknown and wide == 2:
                never |= {("column", (label,)) for label in unknown[1 - at]}
            gone |= {back[c] for c in to_hide(cells, {places[i] for i in gone}, sides, never)}
        if len(gone) == before:
            return gone


# ---- what a part of a result shows


def _asked(finding: dict) -> tuple[str, dict]:
    request = finding.get("request") or {}
    params = request.get("params") or {}
    action = request.get("action", "")
    if action == "chart" or finding.get("chart"):
        action = (finding.get("chart") or {}).get("kind") or params.get("kind") or ""
    return action, params


def _parts(finding: dict) -> list[dict]:
    return [finding, *(finding.get("more") or [])]


def _marks(part: dict) -> int:
    """How many marks of a picture carry their values."""
    return (part.get("image") or "").count("<title>")


def _words(value: Any) -> str:
    return "yes" if value is True else "no" if value is False else "blank" if value is None else str(value)


def _grouped_query(code: str | None) -> dict | None:
    """The columns of an SQL result, if each line stands for a group: which one counts the rows, and which show the
    value of a single row. None if the lines may be single rows."""
    from .sql import syntax

    try:
        node = syntax(code or "")["statements"][0]["node"]
    except (PipelineError, KeyError, IndexError):
        return None
    if node.get("type") != "SELECT_NODE":
        return None
    keys = [json.dumps(_bare(e), sort_keys=True) for e in node.get("group_expressions") or []]
    out: dict = {"count": None, "single": [], "keys": []}
    for place, item in enumerate(node["select_list"]):
        inside = [n for n in _nodes(item) if n.get("class") == "FUNCTION"]
        names = {n["function_name"].lower() for n in inside}
        if item.get("class") == "FUNCTION" and names == {"count_star"}:
            out["count"] = place
        elif json.dumps(_bare(item), sort_keys=True) in keys:
            out["keys"].append(place)
        elif item.get("class") == "CONSTANT":
            continue
        elif not names or any(n.get("class") in ("WINDOW", "SUBQUERY", "STAR") for n in _nodes(item)):
            return None
        elif names & _ALONE or not names & {
            "count",
            "count_star",
            "sum",
            "avg",
            "mean",
            "median",
            "stddev",
            "quantile",
        }:
            out["single"].append(place)
    return out if keys or out["count"] is not None else None


def _nodes(tree: Any) -> Iterable[dict]:
    if isinstance(tree, dict):
        yield tree
        tree = list(tree.values())
    if isinstance(tree, list):
        for one in tree:
            yield from _nodes(one)


def _bare(tree: Any) -> Any:
    """An expression without its name and its place in the text, to compare two of them."""
    if isinstance(tree, dict):
        return {k: _bare(v) for k, v in tree.items() if k not in ("alias", "query_location")}
    return [_bare(v) for v in tree] if isinstance(tree, list) else tree


def _look(finding: dict, part: dict) -> dict:
    """What one table and picture show. `single`: marks or lines that are one row each. `ends`: columns with the value
    of one row. `counts`: the columns with the number of rows behind a line."""
    action, params = _asked(finding)
    columns, rows = part.get("columns") or [], part.get("rows") or []
    keys = {c["key"] for c in columns}
    out: dict = {"single": 0, "ends": [], "counts": [], "shape": "plain"}
    if not rows and not part.get("image"):
        return out
    lines = max(part.get("rows_total") or 0, len(rows), _marks(part)) or 1

    def alone() -> dict:
        return {**out, "single": lines, "shape": "rows"}

    if not rows or any(keys == own for own in _OF_ROWS) or action in ("scatter", "tried_row", "try_row"):
        return alone()
    if finding.get("query"):
        found = _grouped_query(finding.get("code"))
        if found is None or found["count"] is None or len(columns) <= found["count"]:
            return alone()
        ends = [columns[i]["key"] for i in found["single"] if i < len(columns)]
        return {**out, "shape": "lines", "counts": [columns[found["count"]]["key"]], "ends": ends}
    if action == "describe_groups":
        return {**out, "shape": "overview"}
    if action == "relate_categories" and "row" in keys and "c0" in keys:
        return {**out, "shape": "cross"}
    if action in (
        "relate_numbers",
        "relate_columns",
    ):  # one line of figures, and a picture with a point for each row
        return {**out, "single": max(_marks(part) - 1, 0)}
    if action in _NO_GROUPS or any(keys <= own and len(keys) > 1 for own in _OF_SCORES):
        return out
    counts = [k for k in _COUNTS.get(action, ()) if k in keys]
    if counts and action not in _SEVERAL:
        counts = counts[:1]
    if not counts:  # the tables of runs and of the Data page name their count "rows"
        named = ("rows", "number of rows")
        counts = [c["key"] for c in columns if c["key"] == "rows" or str(c.get("label")).lower() in named]
        counts = counts if action in _SEVERAL else counts[:1]
    if not counts:
        return alone() if (keys and not finding.get("run")) or not _of_run(keys) else out
    out |= {
        "shape": "bins" if keys >= _BINS or action in ("density", "hexagons") else "lines",
        "counts": counts,
    }
    out["ends"] = [k for k in keys if _ENDS.match(k)]
    if action in _DOTS or (
        action == "compare_groups" and (params.get("method") != "mean" or params.get("pair"))
    ):
        out["single"] = max(_marks(part) - len(rows), 0) or int(bool(out["ends"]))
    return out


def _of_run(keys: set[str]) -> bool:
    """Settings that were tried and scores of a run have columns of many names, but always these."""
    return bool(keys) and (
        {"trial", "mean"} <= keys or {"groups", "chosen"} <= keys or {"step", "mae"} <= keys
    )


def _labels(part: dict, look: dict) -> list[str]:
    """The columns that name a line."""
    counts = {*look["counts"], *look["ends"]}
    names = [c["key"] for c in part["columns"] if not c.get("num") and c["key"] not in counts]
    # A label can be a number, such as a year. Then the columns in front of the first figure name the line.
    front = []
    for c in part["columns"]:
        if (
            c["key"] in counts
            or " of " in c["key"]
            or c["key"] in ("mean", "average", "value", "contribution")
        ):
            break
        front.append(c["key"])
    return front or names or [part["columns"][0]["key"]]


def _count(value: Any) -> int | None:
    return int(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def _people(finding: dict) -> dict[tuple, int]:
    return {tuple(line[:-1]): line[-1] for line in (finding.get("facts") or {}).get("groups", [])}


def _known(finding: dict) -> list[list]:
    """The cells of an overview in which few people have a value: the column, the group, and how many."""
    return (finding.get("facts") or {}).get("cells", [])


def _of_few(finding: dict, smallest: int) -> int:
    """How many people are behind the whole result, if they are few and it is no table of groups. Else 0."""
    behind = (finding.get("facts") or {}).get("people", smallest)
    return behind if behind < smallest else 0


_FILTERED = re.compile(r"^([\d,]+) of ([\d,]+) rows")


def _few_of(finding: dict, smallest: int) -> int:
    """How many rows the filter of a result left, if they are few. Its line about the filter would tell. Else 0."""
    found = _FILTERED.match(finding.get("scope") or "")
    left = int(found[1].replace(",", "")) if found else 0
    return left if left < smallest else 0


def _small_lines(finding: dict, part: dict, look: dict, smallest: int) -> list[tuple[int, tuple, int]]:
    """The lines with too few rows behind them: their place, their label and how many."""
    names, people, out = _labels(part, look), _people(finding), []
    for i, row in enumerate(part["rows"]):
        label = tuple(_words(row.get(n)) for n in names)
        counts = [c for k in look["counts"] if (c := _count(row.get(k))) is not None]
        if label in people:
            counts.append(people[label])
        if low := [c for c in counts if 0 < c < smallest]:
            out.append((i, label, min(low)))
    return out


# ---- hiding


def _forms(value: Any, column: dict, words: Callable[[Any], str] | None) -> set[str]:
    """How a value may be written in a sentence or a picture."""
    if value is None or isinstance(value, bool):
        return set()
    out = {str(value)}
    if isinstance(value, int | float):
        out |= {num(value), num(value, 3), num(value, 6), f"{value:.2f}", f"{value:.1f}"}
        out |= {words(value)} if words else set()
        return {t for t in out if len(re.sub(r"\D", "", t).strip("0")) > 2}  # "12" is in every other sentence
    return out if column.get("num") is not True or len(str(value)) > 2 else set()


def _values(part: dict, places: Iterable[int], but: Iterable[str] = ()) -> set[str]:
    out: set[str] = set()
    for c in part.get("columns") or []:
        if c["key"] in but:
            continue
        numbers = [r.get(c["key"]) for r in part["rows"]]
        words = precision(numbers, str(c.get("label") or c["key"])) if c.get("num") else None
        for i in places:
            out |= _forms(part["rows"][i].get(c["key"]), c, words)
    return out


class _Gone:
    """The words that must not stay in any sentence or picture of a result."""

    def __init__(self) -> None:
        self.words: set[str] = set()

    def found(self) -> re.Pattern | None:
        words = sorted((w for w in self.words if w.strip()), key=len, reverse=True)
        return re.compile(rf"(?<![\w.])(?:{'|'.join(map(re.escape, words))})(?!\w)") if words else None


def _said(text: str | None, gone: re.Pattern | None, smallest: int = 0) -> str | None:
    """A text without the sentences that name something hidden. With `smallest`, a value that so many rows share,
    as in "score is 999 in 8 rows", is no secret of one of them."""
    if not text or gone is None or not gone.search(text):
        return text

    def shared(match: re.Match) -> str:
        return "" if int(match[1].replace(",", "")) >= smallest else match[0]

    def names(sentence: str) -> bool:
        rest = re.sub(r" is \S+ in ([\d,]+) rows\b", shared, sentence) if smallest else sentence
        return bool(gone.search(rest))

    return " ".join(s for s in re.split(r"(?<=[.!?;\n]) +|\n", text) if not names(s))


def _no_picture(note: str | None) -> str | None:
    """The note under a picture without what it says about marks that are gone."""
    return re.sub(r"\bThe bars show [^.]*\. ?", "", note).strip() or None if note else note


def _picture(markup: str, gone: re.Pattern | None) -> str:
    """A drawing without the values of its marks, and without the words that name something hidden."""
    markup = re.sub(r"<title\b[^>]*>.*?</title>", "", markup, flags=re.S)
    if gone is None:
        return markup

    def word(match: re.Match) -> str:
        plain = re.sub(r"<[^>]+>", "", match[0])
        return "" if gone.search(plain) else match[0]

    return re.sub(r"<text\b[^>]*>.*?</text>", word, markup, flags=re.S)


def _without_lines(finding: dict, part: dict, look: dict, smallest: int, gone: _Gone) -> bool:
    small = _small_lines(finding, part, look, smallest)
    if not small:
        return False
    names, key = _labels(part, look), look["counts"][0]
    keys = [tuple(_words(r.get(n)) for n in names) for r in part["rows"]]
    counts = [_count(r.get(key)) or 0 for r in part["rows"]]
    places = {i for i, *_ in small} if look["shape"] == "bins" else set()
    if not places:
        unique = len(set(keys)) == len(keys)
        places = _alike(
            keys if unique else [(str(i),) for i in range(len(keys))], counts, {i for i, *_ in small}
        )
    gone.words |= _values(part, places, names)
    if look["shape"] != "bins":
        gone.words |= {keys[i][-1] if len(names) == 1 else ", ".join(keys[i]) for i in places}
        part.pop("image", None)
        part["note"] = _no_picture(part.get("note"))
    figures = [c["key"] for c in part["columns"] if c["key"] not in names]
    part["rows"] = [
        {**r, **dict.fromkeys(figures, HIDDEN)} if i in places else r for i, r in enumerate(part["rows"])
    ]
    part.pop("draw", None)
    return True


def _overview(
    part: dict, smallest: int, known: Iterable[list] = ()
) -> tuple[list[tuple[str, int]], dict[tuple, int], list[dict]]:
    """The groups of an overview with their rows, and its cells with a number of rows, by line and group."""
    heads = []
    for c in part["columns"]:
        found = _HEAD.match(str(c.get("label"))) if re.fullmatch(r"g\d+", c["key"]) else None
        if found:
            heads.append({"key": c["key"], "label": found[1], "n": int(found[2].replace(",", ""))})
    small = [(h["label"], h["n"]) for h in heads if 0 < h["n"] < smallest]
    cells = {}
    few = {(column, group): n for column, group, n in known if 0 < n < smallest}
    for i, row in enumerate(part["rows"]):
        for h in heads:
            column = str(row["name"]).rpartition(", ")[0]  # such as "age, median (quartiles)"
            if n := few.get((column, h["label"].rpartition(" = ")[2])):
                cells[i, h["key"]] = n
                small.append((f"{column} in {h['label']}", n))
            if found := _CELL.match(str(row.get(h["key"]))):
                share, n = float(found[2]) / 100, int(found[1].replace(",", ""))
                rest = round(n / share) - n if share else h["n"]
                low = [k for k in (n, rest) if 0 < k < smallest]
                if low:
                    cells[i, h["key"]] = min(low)
                    small.append((f"{row['name']} in {h['label']}", min(low)))
    return small, cells, heads


def _without_groups(part: dict, smallest: int, gone: _Gone, known: Iterable[list] = ()) -> bool:
    small, cells, heads = _overview(part, smallest, known)
    if not small:
        return False
    rows = [dict(r) for r in part["rows"]]
    keys = [(h["key"],) for h in heads]
    lost = _alike(keys, [h["n"] for h in heads], {i for i, h in enumerate(heads) if 0 < h["n"] < smallest})
    for i in lost:
        gone.words.add(heads[i]["label"].rpartition(" = ")[2])
        for row in rows:
            row[heads[i]["key"]] = HIDDEN
    for i, key in cells:  # a number that few people have
        if rows[i][key] != HIDDEN and not _CELL.match(str(rows[i][key])):
            gone.words |= set(re.findall(r"\d[\d.,]*\d|\d", str(rows[i][key])))
            rows[i][key] = HIDDEN
    # The labels of one column add up to its rows, so one hidden label needs a second one.
    for h in (h for i, h in enumerate(heads) if i not in lost):
        lines: dict[str, list[int]] = {}
        for i, row in enumerate(rows):
            if _CELL.match(str(row[h["key"]])):
                lines.setdefault(row["name"].partition(" = ")[0], []).append(i)
        for same in lines.values():
            hide = {i for i in same if (i, h["key"]) in cells}
            if len(hide) == 1 and len(same) > 1:
                left = [i for i in same if i not in hide]
                hide.add(min(left, key=lambda i: int(_CELL.match(rows[i][h["key"]])[1].replace(",", ""))))
            for i in hide:
                gone.words.add(rows[i][h["key"]])
                gone.words.add(rows[i]["name"])
                rows[i][h["key"]] = HIDDEN
    for row in rows:
        if HIDDEN in row.values() and row.get("difference"):
            row["difference"] = HIDDEN
    names = {heads[i]["key"]: heads[i]["label"] for i in lost}
    part["columns"] = [{**c, "label": names.get(c["key"], c.get("label"))} for c in part["columns"]]
    part["rows"] = rows
    return True


def _cross(part: dict) -> tuple[list[str], dict[tuple, int]]:
    keys = [c["key"] for c in part["columns"] if re.fullmatch(r"c\d+", c["key"])]
    return keys, {
        (i, k): int(r[k]) for i, r in enumerate(part["rows"]) for k in keys if isinstance(r[k], int)
    }


def _small_cross(part: dict, smallest: int) -> list[tuple[str, int]]:
    _, cells = _cross(part)
    heads = {c["key"]: c.get("label") for c in part["columns"]}
    out = [
        (f"{r['row']}", r["total"])
        for r in part["rows"]
        if isinstance(r.get("total"), int) and 0 < r["total"] < smallest
    ]
    return out + [
        (f"{part['rows'][i]['row']}, {heads[k]}", n) for (i, k), n in cells.items() if 0 < n < smallest
    ]


def _without_cells(finding: dict, part: dict, smallest: int, gone: _Gone) -> bool:
    keys, cells = _cross(part)
    small = {c for c, n in cells.items() if 0 < n < smallest}
    if not small:
        return False
    totals = [sum(cells[i, k] for k in keys) for i in range(len(part["rows"]))]
    lost = _alike(
        [(str(i),) for i in range(len(totals))], totals, {i for i, n in enumerate(totals) if 0 < n < smallest}
    )
    hide = to_hide(cells, small | {(i, k) for i in lost for k in keys if cells[i, k]})
    for other in [part, *(finding.get("more") or [])]:  # the shares are the same cells once more
        if other.get("columns") and {c["key"] for c in other["columns"]} >= {"row", *keys}:
            other["rows"] = [
                {
                    **r,
                    **{k: HIDDEN for k in keys if (i, k) in hide},
                    **({"total": HIDDEN} if i in lost else {}),
                }
                for i, r in enumerate(other["rows"])
            ]
    gone.words |= {_words(part["rows"][i]["row"]) for i in lost}
    part.pop("image", None)
    part["note"] = _no_picture(part.get("note"))
    return True


def without(finding: dict, choice: dict, smallest: int) -> dict:
    """The result as it goes into the file, after what was chosen: `{"rows": "hide" or "keep", "groups": …}`."""
    out = {**finding, "more": [dict(p) for p in finding.get("more") or []]}
    if not out["more"]:
        out.pop("more")
    gone, told = _Gone(), []
    looks = [_look(finding, p) for p in _parts(finding)]
    few = 0
    if choice.get("groups") != "keep":
        done = False
        for part, look in zip(_parts(out), looks, strict=True):
            if look["shape"] == "overview":
                done |= _without_groups(part, smallest, gone, _known(finding))
            elif look["shape"] == "cross":
                done |= _without_cells(out, part, smallest, gone)
            elif look["counts"]:
                before = part.get("image")
                if _without_lines(finding, part, look, smallest, gone):
                    done = True
                    if before and part.get("image"):
                        look["strip"] = True
        for label, n in _people(finding).items():  # named in a sentence, with or without a table
            if 0 < n < smallest:
                gone.words |= {w for w in label if w != "blank"}
                done = True
        if _of_few(finding, smallest):  # all of it is about a few people
            for part in _parts(out):
                if part.get("columns") and part.get("rows"):
                    gone.words |= _values(part, range(len(part["rows"])), _about_columns(part))
                for key in ("columns", "rows", "rows_total", "draw", "image", "text"):
                    part.pop(key, None)
            out.pop("answer", None)
            done = True
        if few := _few_of(finding, smallest):  # the filter left only a few rows
            done = True
        if done:
            unit = (finding.get("facts") or {}).get("unit")
            told.append(GROUPS_LEFT.format(smallest, f"different {unit}" if unit else "rows"))
    if choice.get("rows") != "keep" and any(k["single"] or k["ends"] for k in looks):
        for part, look in zip(_parts(out), looks, strict=True):
            if look["shape"] == "rows":
                if part.get("rows"):
                    gone.words |= _values(part, range(len(part["rows"])), _about_columns(part))
                if part.get("image"):  # its description still names what it shows
                    part["heads"] = [str(c.get("label") or c["key"]) for c in part.get("columns") or []]
                for key in ("columns", "rows", "rows_total", "draw"):
                    part.pop(key, None)
            elif look["ends"]:
                gone.words |= {
                    w
                    for w in _values(
                        part, range(len(part["rows"])), {c["key"] for c in part["columns"]} - {*look["ends"]}
                    )
                }
                part["columns"] = [c for c in part["columns"] if c["key"] not in look["ends"]]
                part["rows"] = [{k: v for k, v in r.items() if k not in look["ends"]} for r in part["rows"]]
            if look["single"] or look["ends"]:
                look["strip"] = True
        told.append(ROWS_LEFT)
    if not told:
        return finding
    pattern = gone.found()
    for part, look in zip(_parts(out), looks, strict=True):
        if part.get("image") and (look.get("strip") or pattern):
            part["image"] = _picture(part["image"], pattern)
        for key in ("text", "note", "scope", "method"):
            if part.get(key):
                part[key] = _said(part[key], pattern)
        if few and part.get("scope"):
            part["scope"] = _FILTERED.sub(rf"fewer than {smallest} of \2 rows", part["scope"])
    if few:  # the sentence and the numbers of the test say once more how many rows are left
        _without_size(out, few, smallest)
    if pattern and out.get("answer"):  # a text of the report could take such a number in
        out["answer"] = _numbers_left(out["answer"], pattern)
    for name in ("next", "drawing", "former"):  # they still have every line
        out.pop(name, None)
    if out.get("notes"):
        out["notes"] = [n for n in (_said(n, pattern, smallest) for n in out["notes"]) if n]
    if said := out.get("said"):
        out["said"] = {
            k: [n for n in (_said(n, pattern, smallest) for n in lines) if n] for k, lines in said.items()
        }
    if pattern and pattern.search(out.get("title") or ""):
        out["title"] = "A result with hidden values"
    out["left_out"] = " ".join(told)
    return out


def _without_size(finding: dict, count: int, smallest: int) -> None:
    """Take out how many rows the filter left, wherever the result says so: "3 rows, described by 1 column"."""
    size, few = (
        re.compile(rf"(?<![\w.,]){count}(?= (?:\w+ )?(?:rows?|values?|people)\b)"),
        f"fewer than {smallest}",
    )

    def said(text: str) -> str:
        text = size.sub(few, text)
        return text[0].upper() + text[1:] if text else text

    for part in _parts(finding):
        for key in ("text", "note", "method"):
            if part.get(key):
                part[key] = said(part[key])
    if finding.get("notes"):
        finding["notes"] = [said(n) for n in finding["notes"]]
    if answer := finding.get("answer"):
        finding["answer"] = {k: v for k, v in answer.items() if k != "n"}


def _numbers_left(answer: dict, gone: re.Pattern) -> dict:
    """What a test found, without the numbers that the result may not show."""

    def told(value: Any) -> bool:
        if isinstance(value, dict | list):
            return any(told(v) for v in (value.values() if isinstance(value, dict) else value))
        said = {num(value), num(value, 3), str(value)} if isinstance(value, int | float) else {str(value)}
        return any(gone.search(one) for one in said)

    return {k: v for k, v in answer.items() if not told(v)}


def _about_columns(part: dict) -> set[str]:
    """In a table with a line for each column, the names of the columns are no values."""
    return {c["key"] for c in part["columns"] if c["key"] in ("column", "feature", "changed")}


# ---- facts that need the table, noted when a result is kept


def facts(store: Store, finding: dict) -> dict | None:
    """The size of each small group behind a result, in people where a column says who. `count` is how many are behind
    all of it and `smallest` how many behind its smallest group. Without a `count`, nobody knows."""
    from . import counted
    from .explore import _key, filtered, with_parts

    action, params = _asked(finding)
    if finding.get("run") or action in _OF_RUNS:
        return _of_trained(store, action, finding)
    settings = finding.get("chart") or params
    keys = _grouped_by(action, params, settings)
    table = params.get("table") or finding.get("table")
    if finding.get("query") or table not in store.manifest()["tables"]:
        return None
    try:
        lf, _ = filtered(store, table, params.get("where") or (finding.get("chart") or {}).get("where"))
        cells = keys or _cells(action, params, lf.collect_schema())
        lf = with_parts(lf, cells)
        schema = lf.collect_schema()
        items = [_key(k, schema)[1].alias(f"key {i}") for i, k in enumerate(cells)]
        if action == "compare_groups":
            lf = lf.filter(pl.col(params["value"]).is_not_null())
            if only := params.get("groups"):
                lf = lf.filter(pl.col(params["group"]).cast(pl.String).is_in([str(g) for g in only]))
        people = [p for p in counted.people(store, table, unknown=False) if p in schema]
        could_be = [p for p in counted.people(store, table, unknown=True) if p in schema]
        found = lf.group_by(items).agg(n=counted.different(people)).collect() if keys else None
        behind = {}
        if keys or action in _COUNTED:
            behind = _behind(lf, action, params, settings, items, could_be)
        if people and action == "describe_groups":
            behind |= _few_cells(lf, params, items, people)
        elif people and action in _COUNTED - {"explain_change"}:
            known = _all_known(params, settings, schema)
            behind |= {"people": lf.select(counted.different(people, known)).collect().item()}
            behind = {k: v for k, v in behind.items() if k != "people" or 0 < v < MOST}
    except (PipelineError, pl.exceptions.PolarsError):
        return None
    out = {**behind, **({"unit": " and ".join(people)} if people else {})}
    if found is not None and (people or action in ("compare_groups", "survival_curves", "survival_table")):
        lines = zip(*_columns(found.filter(pl.col("n") < MOST)), strict=True)
        if groups := [[*(_words(v) for v in line[:-1]), line[-1]] for line in lines]:
            out["groups"] = groups
    return out or None


# Results about whole tables or two sets of rows, of which `facts` can say how many people are behind them.
_COUNTED = {
    *("relate_columns", "relate_numbers", "relate_categories", "regression", "survival_factors"),
    *("survival_curves", "survival_table", "describe_groups", "compare_visits", "explain_change"),
    "compare_shares",
    "compare_ab",
    "compare_steps",
    *("check_agreement", "survey_estimates", "time_trend"),
}
_OF_RUNS = {"compare_runs", "compare", "importance", "summary"}


def _cells(action: str, params: dict, schema: pl.Schema) -> list[str]:
    """What a result is split by, where its own lines are no groups that `_grouped_by` knows."""
    if action in ("relate_columns", "relate_categories"):
        inside = [params["within"]] if params.get("within") else []
        return [
            c for c in (params["first"], params["second"]) if inside or not schema[c].is_numeric()
        ] + inside
    if action == "check_agreement":
        labels = params.get("kind") == "labels" or params.get("weights")
        return [c for c in params["columns"] if labels or not schema[c].is_numeric()]
    if action == "survey_estimates":
        whose = [] if schema[params["outcome"]].is_numeric() else [params["outcome"]]
        return [*([params["by"]] if params.get("by") else []), *whose]
    if action == "compare_visits":
        return [params["arm"], params["visit"]]
    if action == "compare_ab":
        return [params["version"], *([] if schema[params["outcome"]].is_numeric() else [params["outcome"]])]
    if action == "compare_steps":
        return [params["steps"], *([] if schema[params["outcome"]].is_numeric() else [params["outcome"]])]
    if action == "compare_shares":
        return [params["outcome"], *([params["moment"]] if params.get("moment") else [])]
    return list(params["segments"]) if action == "explain_change" else []


def _behind(
    lf: pl.LazyFrame, action: str, params: dict, settings: dict, items: list[pl.Expr], people: list[str]
) -> dict:
    """How many people have a value in what a result is about: in all of it, and in its smallest group."""
    from . import counted

    sets = [lf]
    if action == "explain_change":
        from .portable import filter_rows

        sets = [filter_rows(lf, params[k]) for k in ("before", "after")]
    schema = lf.collect_schema()
    whole = _all_known(params, settings, schema)
    each = [whole & pl.col(c).is_not_null() for c in params.get("columns") or [] if c in schema] or [whole]
    sizes = [counted.size(people, known).alias(f"n{i}") for i, known in enumerate(each)]
    out = {"count": min(min(s.select(sizes).collect().row(0)) for s in sets)}
    labels = [pl.col(c) for c in params.get("factors") or [] if not schema[c].is_numeric()]  # each on its own
    splits = [[c] for c in labels]
    splits += [two for two in params.get("products") or [] if not any(schema[c].is_numeric() for c in two)]
    if splits := splits or ([items] if items else []):
        found = [
            s.group_by(by).agg(sizes).select(f"n{i}" for i in range(len(sizes)))
            for s in sets
            for by in splits
        ]
        counts = [n for one in pl.collect_all(found) for row in one.iter_rows() for n in row if n]
        out["smallest"] = min(counts, default=0)
    return out


def _all_known(params: dict, settings: dict, schema: pl.Schema) -> pl.Expr:
    """The rows with a value in every column that a result is about."""
    one = [
        *(
            params.get(k)
            for k in (
                "value",
                "first",
                "second",
                "outcome",
                "time",
                "event",
                "patient",
                "moment",
                "baseline",
                "version",
            )
        ),
        *(settings.get(k) for k in ("up", "size")),
        *(params.get("factors") or []),
    ]
    return pl.all_horizontal(pl.lit(True), *(pl.col(c).is_not_null() for c in one if c in schema))


def _few_cells(lf: pl.LazyFrame, params: dict, items: list[pl.Expr], people: list[str]) -> dict:
    """The numbers of an overview that few people have, in each of its groups."""
    from . import counted

    schema = lf.collect_schema()
    columns = [c for c in params.get("columns") or schema if c in schema and schema[c].is_numeric()]
    columns = [c for c in columns if c != data.ROW]
    if not columns:
        return {}
    sizes = [counted.different(people, pl.col(c).is_not_null()).alias(f"n{i}") for i, c in enumerate(columns)]
    found = lf.group_by(items or [pl.lit("all rows").alias("key 0")]).agg(sizes)
    lines = data.json_rows(found.collect(engine="streaming").head(MOST))
    cells = [
        [c, _words(line["key 0"]), line[f"n{i}"]]
        for line in lines
        for i, c in enumerate(columns)
        if 0 < line[f"n{i}"] < MOST
    ]
    return {"cells": cells} if cells else {}


def _of_trained(store: Store, action: str, finding: dict) -> dict | None:
    """The people behind the runs that a result is about. What it says of single rows or clusters has no count."""
    from . import counted, training

    if action not in _OF_RUNS:
        return None
    params = (finding.get("request") or {}).get("params") or {}
    runs = params.get("run_ids") or params.get("runs") or [params.get("run") or finding.get("run")]
    counts = []
    try:
        for table in {training.get_run(store, r)["table"] for r in runs}:
            lf, _ = data.scoped_scan(store, table)
            counts.append(
                lf.select(counted.size(counted.people(store, table, unknown=True))).collect().item()
            )
    except (PipelineError, pl.exceptions.PolarsError):
        return None
    return {"count": min(counts)} if counts else None


def why_not_sent(finding: dict, least: int) -> str | None:
    """Why an assistant gets no sentence and no number of a result, where only results are sent."""
    known = finding.get("facts") or {}
    if "count" not in known:
        return "Not sent: nobody counted the people behind it."
    if known["count"] < least:
        return f"Not sent: fewer than {least} people are behind it."
    if known.get("smallest", least) < least:
        return f"Not sent: one of its groups has fewer than {least} people."
    return None


def _columns(df: pl.DataFrame) -> list[list]:
    lines = data.json_rows(df)
    return [[r[c] for r in lines] for c in df.columns]


# Kinds of charts whose lines are the groups of what goes across, of the colours and of the panels.
_OF_A_NUMBER = {"box", "steps", "violin", "ridges", "strip", "swarm"}
_BY_COLOUR = {
    *("line", "bars", "beside", "stacked", "share", "heatmap", "averages", "groups"),
    *("area", "slope", "gaps", "lollipop", "lean", "calendar", "treemap", "pie", "donut", "map"),
    *_OF_A_NUMBER,
}


def _grouped_by(action: str, params: dict, settings: dict) -> list[str]:
    if action in _BY_COLOUR:
        numbers = action in _OF_A_NUMBER and not settings.get("up")  # then the number is what goes across
        by = ("panels", "colour") if numbers else ("panels", "across", "colour")
        return [settings[k] for k in by if settings.get(k)]
    if action == "summarize":
        return list(params.get("by") or [])
    one = {
        "boxes": "by",
        "averages": "by",
        "compare_groups": "group",
        "survival_curves": "group",
        "survival_table": "group",
        "describe_groups": "group",
    }
    return [params[one[action]]] if action in one and params.get(one[action]) else []


# ---- the list before saving


def settings_of(words: dict) -> dict:
    """The saved choices of a report, with what holds when nobody chose."""
    stored = words.get("holds") or {}
    return {"smallest": SMALLEST, "steps": "keep", "sql": "keep", "results": {}, **stored}


def _holds_words(looks: list[tuple[dict, dict]]) -> dict | None:
    rows = max((k["single"] or len(p.get("rows") or []) * bool(k["ends"]) for p, k in looks), default=0)
    if not rows:
        return None
    part, look = max(looks, key=lambda one: one[1]["single"])
    values = len(part.get("columns") or []) if look["shape"] == "rows" else 1
    said = (
        f"{plural(rows, 'single row')} with {plural(values, 'value')} each"
        if values
        else f"{plural(rows, 'mark')} for single rows"
    )
    return {"count": rows, "said": said}


def of_result(finding: dict, smallest: int = SMALLEST) -> dict:
    """What one result gives away: `rows` and `groups`, each with a count and in words, or None."""
    looks = [(p, _look(finding, p)) for p in _parts(finding)]
    small: dict[str, int] = {}
    for part, look in looks:
        if look["shape"] == "overview":
            small |= dict(_overview(part, smallest, _known(finding))[0])
        elif look["shape"] == "cross":
            small |= dict(_small_cross(part, smallest))
        elif look["counts"]:
            lines = _small_lines(finding, part, look, smallest)
            names = _labels(part, look)
            for i, label, n in lines:
                row = part["rows"][i]
                said = (
                    f"{num(row['from'])} to {num(row['to'])}"
                    if look["shape"] == "bins" and "from" in row
                    else ", ".join(label)
                )
                small[said if names else str(i + 1)] = n
    small |= {
        ", ".join(k): n for k, n in _people(finding).items() if 0 < n < smallest and ", ".join(k) not in small
    }
    if n := _of_few(finding, smallest):
        small["all of it"] = n
    groups = None
    if small:
        unit = (finding.get("facts") or {}).get("unit")
        named = listed([f"{name}: {n}" for name, n in small.items()], 3)
        few = f"fewer than {smallest} {f'different {unit}' if unit else 'rows'}"
        groups = {"count": len(small), "said": f"{plural(len(small), 'group')} with {few} ({named})"}
    return {"rows": _holds_words(looks), "groups": groups}


def group_names(finding: dict) -> list[str]:
    """The groups whose numbers a result shows, such as "west", or "yes in west" for a cell of a table."""
    out: list[str] = []
    for part in _parts(finding):
        look, rows = _look(finding, part), part.get("rows") or []
        if look["shape"] in ("overview", "cross"):
            first = "name" if look["shape"] == "overview" else "row"
            heads = {c["key"]: c for c in part["columns"] if re.fullmatch(r"[cg]\d+", c["key"])}
            for row in rows:
                out += [
                    f"{row.get(first)} in {re.sub(_ROWS, '', str(c.get('label')))}"
                    for key, c in heads.items()
                    if row.get(key) not in (None, "", HIDDEN)
                ]
        elif look["counts"] and look["shape"] == "lines":
            names = _labels(part, look)
            out += [
                ", ".join(_words(row.get(n)) for n in names) for row in rows if HIDDEN not in row.values()
            ]
    return list(dict.fromkeys(out))


def holds(store: Store, findings: list[dict] | None = None) -> dict:
    """What the file of the report would hold beside totals and larger groups, and what was chosen about it."""
    from . import report, testlog

    words = report.words(store)
    chosen = settings_of(words)
    entries = []
    for place, finding in enumerate(report.findings(store) if findings is None else findings, 1):
        found = of_result(finding, chosen["smallest"])
        if not any(found.values()):
            continue
        own = chosen["results"].get(finding.get("id")) or {}
        choice = {k: own.get(k) for k, v in found.items() if v}
        entries.append(
            {
                "id": finding.get("id"),
                "place": place,
                "title": finding.get("title") or "Result",
                **found,
                "choice": choice,
            }
        )
    used = [f for f in (report.findings(store) if findings is None else findings)]
    steps = sum(len(e["steps"]) for e in store.manifest()["tables"].values())
    return {
        "smallest": chosen["smallest"],
        "steps": chosen["steps"],
        "sql": chosen["sql"],
        "entries": entries,
        "tests": sum(t["repeat_of"] is None for t in testlog.test_log(store)),
        "with_steps": steps,
        "with_sql": sum(bool(f.get("query") and f.get("code")) for f in used),
        "undecided": [e["id"] for e in entries if None in e["choice"].values()],
        "said": in_words(entries, chosen["smallest"]),
    }


def in_words(entries: list[dict], smallest: int) -> list[str]:
    """One line for each result that gives something away. It never says that a file is safe."""
    if not entries:
        return [f"Only totals and groups of {smallest} or more."]
    out = []
    for e in entries:
        what = [
            e[k]["said"]
            + (f": {'left out' if e['choice'][k] == 'hide' else 'kept'}" if e["choice"][k] else "")
            for k in ("rows", "groups")
            if e[k]
        ]
        out.append(f"{e['place']}. {e['title']}: {'; '.join(what)}.")
    return out


NOT_JUDGED = "Your own title, summary and comments are not checked."


def choose(
    store: Store,
    *,
    smallest: int | None = None,
    steps: str | None = None,
    sql: str | None = None,
    results: dict[str, dict] | None = None,
    rows: str | None = None,
    groups: str | None = None,
) -> dict:
    """Save choices about what the file holds. `rows` and `groups` are for every result that has no choice yet."""
    from . import report

    for name, value in (("steps", steps), ("sql", sql), ("rows", rows), ("groups", groups)):
        if value is not None and value not in CHOICES:
            raise PipelineError(f"{name} must be hide or keep.", "usage")
    if smallest is not None and (
        isinstance(smallest, bool) or not isinstance(smallest, int) or not LEAST <= smallest <= MOST
    ):
        raise PipelineError(f"The smallest group must be from {LEAST} to {MOST}.", "usage")
    for one in (results or {}).values():
        if not set(one) <= {"rows", "groups"} or not set(one.values()) <= {*CHOICES, None}:
            raise PipelineError("A result takes rows and groups, each hide or keep.", "usage")
    with file_lock(store.path / ".findings.lock"):
        stored = report.words(store)
        mine = {**(stored.get("holds") or {})}
        mine |= {k: v for k, v in (("smallest", smallest), ("steps", steps), ("sql", sql)) if v is not None}
        known = {f["id"]: f for f in report.findings(store)}
        own = {k: v for k, v in (mine.get("results") or {}).items() if k in known}
        for key, one in (results or {}).items():
            if key in known:
                own[key] = {**own.get(key, {}), **{k: v for k, v in one.items() if v}}
        for key, finding in known.items():
            found = of_result(finding, mine.get("smallest", SMALLEST))
            for what, choice in (("rows", rows), ("groups", groups)):
                if choice and found[what] and not own.get(key, {}).get(what):
                    own[key] = {**own.get(key, {}), what: choice}
        mine["results"] = own
        report.write_words(store, {**stored, "holds": mine})
    return holds(store)
