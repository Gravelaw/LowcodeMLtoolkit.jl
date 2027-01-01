"""Names for codes: "Phase III" where the table holds 3. Charts and tables say the name. Sums, SQL, models and answers
use the code, so no number changes when a name is given."""

from __future__ import annotations

import difflib
import itertools
import re
import shutil
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import polars as pl

from . import by_place
from . import data as tables
from .portable import ROW, PipelineError, check_expected
from .project import ACTOR, Store

KINDS = {
    "steps": "Steps in an order",
    "labels": "Labels without an order",
    "yes_no": "Yes or no",
    "amounts": "Amount",
    "counts": "Count of things",
}
# Why a value stands for a blank. The table then holds a blank, and the reasons are counted apart.
REASONS = {"not_known": "Not known", "refused": "Refused", "not_applicable": "Does not apply"}
KEPT = (
    "said",
    "reasons",
    "compared",
    "middle",
    "expected",
    "complete",
)  # one of these is worth keeping without names
NUMBERS = ("amounts", "counts")  # their values are calculated with, so they never become words
# What one training can do with a column that has a meaning, besides following it.
WAYS = ("labels", "steps", "place", "number")
# Scales that people use in words, from the lowest to the highest. Words with the same place mean the same.
SCALES = [
    [w.split("|") for w in scale.split(", ")]
    for scale in (
        "none|never|absent, very low|lowest|minimal, low|small|minor|mild, medium|middle|moderate|average|normal, "
        "high|large|big|major|severe, very high|highest|critical|extreme|very severe",
        "never, rarely|seldom, sometimes|occasionally, often|frequently|usually, always",
        "very poor|very bad|terrible, poor|bad, fair|average|ok|okay|acceptable, good, very good|great, excellent|perfect",
        "strongly disagree, disagree|somewhat disagree, neutral|neither|neither agree nor disagree|undecided, "
        "agree|somewhat agree, strongly agree",
        "very dissatisfied, dissatisfied, neutral, satisfied, very satisfied",
        "xxs, xs, s, m, l, xl, xxl, xxxl",
        "beginner, intermediate, advanced, expert",
        "junior, mid|middle, senior, lead|principal",
        "bronze, silver, gold, platinum, diamond",
        "monday|mon, tuesday|tue, wednesday|wed, thursday|thu, friday|fri, saturday|sat, sunday|sun",
        "january|jan, february|feb, march|mar, april|apr, may, june|jun, july|jul, august|aug, september|sep, "
        "october|oct, november|nov, december|dec",
    )
]
MANY_STEPS = 11  # codes in a row up to here look like a scale, such as 0 to 10
MOST_NAMES = 200
LONGEST = 200  # letters of a name or a title

# What the columns of a file with names are called, in small letters.
_COLUMN = ("column", "variable", "field", "variable / field name", "field_name")
_CODE = ("code", "value")
_NAME = ("name", "label", "meaning")
_REDCAP = (
    ("variable / field name", "field_name"),
    ("choices, calculations, or slider labels", "select_choices_or_calculations"),
)
_REDCAP_TYPE, _REDCAP_TITLE = ("field type", "field_type"), ("field label", "field_label")


def codes_of(store: Store, table: str) -> dict[str, dict]:
    """The columns of a table that have names for their codes: `title`, `kind` and `names`, from code to name."""
    return store.table_entry(table).get("codes", {})


def kept_for(store: Store, table: str, columns: Iterable[str]) -> dict:
    """The names that a run keeps, so that its answers can be read when the table is gone: `{"codes": …}` or nothing."""
    known = codes_of(store, table) if table in store.manifest()["tables"] else {}
    found = {c: known[c] for c in dict.fromkeys(columns) if c in known}
    return {"codes": found} if found else {}


def name_now(store: Store, table: str, column: str | None, value: object) -> str:
    """How a chart writes this value today. A choice that was saved under the code still holds after it got a name."""
    text = {True: "yes", False: "no"}[value] if isinstance(value, bool) else str(value)
    entry = codes_of(store, table).get(column or "")
    return entry["names"].get(text, text) if entry and entry["kind"] not in NUMBERS else text


def is_label(store: Store, table: str, column: str) -> bool:
    """Whether somebody said that the numbers of this column are codes and not amounts."""
    return codes_of(store, table).get(column, {"kind": "amounts"})["kind"] not in NUMBERS


def only_labels(store: Store, table: str, columns: Iterable[str]) -> list[str]:
    """Those of the columns of which somebody said that they are labels without an order: nothing rises with them."""
    known = codes_of(store, table)
    return [c for c in columns if known.get(c, {}).get("said") and known[c]["kind"] == "labels"]


def listed(entry: dict | None) -> list[str]:
    """Every category that somebody named, placed or added, whether rows have it or not. Values that stand for a blank
    are none."""
    entry = entry or {}
    found = dict.fromkeys([*entry.get("order", ()), *entry.get("names", ()), *entry.get("expected", ())])
    return [c for c in found if c not in entry.get("reasons", {})]


def without_rows(entry: dict | None, values: Iterable) -> list[str]:
    """The listed categories that none of these values is."""
    there = {_text(v).strip() for v in values}
    return [c for c in listed(entry) if c not in there]


def without_place(entry: dict | None) -> list[str]:
    """The listed categories of a column of steps that stand nowhere in its order."""
    if not entry or entry["kind"] != "steps" or not entry.get("order"):
        return []
    return [c for c in listed(entry) if c not in entry["order"] and c not in entry.get("reasons", ())]


def _ask_for_place(column: str, entry: dict | None) -> list[str]:
    if not (open_ := without_place(entry)):
        return []
    one = len(open_) == 1
    said = f"{len(open_):,} categor{'y' if one else 'ies'}" if ACTOR.get() else _few(open_)
    return [
        f"{said} {'has' if one else 'have'} no place in the order of {column} yet, so models give "
        f"{'it' if one else 'them'} the average effect. Say where {'it belongs' if one else 'they belong'}."
    ]


def not_there(entry: dict | None, named: pl.LazyFrame, column: str) -> dict | None:
    """The listed categories that these rows lack, by name, for a chart or a table that shows them with 0 rows. `named`
    holds names in the place of codes. `order` is the whole list, as somebody arranged it."""
    if not entry or entry["kind"] in NUMBERS or not (codes := listed(entry)):
        return None
    frame = named.select(pl.col(column).cast(pl.String).unique()).collect(engine="streaming")
    there = {*frame[column].drop_nulls()}
    if not entry.get("order"):
        whole = all(re.fullmatch(r"[+-]?\d+", c) for c in codes)
        codes = sorted(codes, key=int) if whole else codes
    order = [name_of(entry, c) for c in codes]
    away = [name for name in order if name not in there]
    return {"names": away, "steps": entry["kind"] == "steps", "order": order} if away else None


def outside(entry: dict | None, counts: dict[str, int]) -> list[dict]:
    """The values that the list of a column does not have, the most frequent first, each with its rows and the closest
    listed one. Whether they are mistakes only a person can say, with `complete`. Columns that nobody made a list for
    have none."""
    names, known = (entry or {}).get("names", {}), listed(entry)
    if not known or entry["kind"] in NUMBERS or not (names or entry.get("expected") or entry.get("complete")):
        return []
    away = {*known, *entry.get("reasons", {})}
    found = sorted(((v, n) for v, n in counts.items() if v not in away), key=lambda one: (-one[1], one[0]))
    said = {word.casefold(): code for code in reversed(known) for word in (names.get(code), code) if word}
    out = []
    for value, rows in found:
        close = []
        if not value.lstrip("+-").isdigit():  # 7 is not nearly 1
            close = difflib.get_close_matches(value.strip().casefold(), said, 1, 0.7)
        out.append({"value": value, "rows": rows, "closest": said[close[0]] if close else None})
    return out


def joined(entries: list[dict]) -> tuple[dict | None, dict[str, list[str]]]:
    """One list of categories from those of several tables, and the codes to which they give different names. With such
    a code there is no common list."""
    names: dict[str, list[str]] = {}
    for entry in entries:
        for code, said in entry["names"].items():
            if said not in names.setdefault(code, []):
                names[code].append(said)
    if twice := {code: said for code, said in names.items() if len(said) > 1}:
        return None, twice
    first, one = entries[0], {code: said for code, [said] in names.items()}
    if len(set(one.values())) < len(one):  # one name for two codes
        return None, {}
    out = {**first, "names": one}
    orders = _orders(entries)
    if orders and (order := _one_order(orders)):
        out["order"] = order
    elif orders:  # which one holds only a person can say, so models follow none of them until somebody does
        out = {k: v for k, v in out.items() if k not in ("order", "middle", "said", "expected")} | {
            "kind": "labels"
        }
    rules = {c: r for e in reversed(entries) for c, r in e.get("expected", {}).items()}
    if rules and (not orders or "order" in out):
        out["expected"] = rules
    if first.get("complete") and not all(e.get("complete") for e in entries):
        del out["complete"]
    return out, {}


def _orders(entries: list[dict]) -> list[list[str]]:
    return [e["order"] for e in entries if e.get("order") and e["kind"] == entries[0]["kind"]]


def _one_order(orders: list[list[str]]) -> list[str] | None:
    """The one order in which all of these fit. None: they contradict each other, or leave open which of two comes first."""
    after: dict[str, set[str]] = {}
    for order in orders:
        for low, high in itertools.pairwise(order):
            after.setdefault(low, set()).add(high)
        after.setdefault(order[-1], set())
    out: list[str] = []
    left = {code: sum(code in more for more in after.values()) for code in after}
    while left:
        if len(ready := [code for code, before in left.items() if not before]) != 1:
            return None
        out += ready
        del left[ready[0]]
        for high in after[ready[0]]:
            left[high] -= 1
    return out


def orders_differ(entries: list[dict]) -> bool:
    """Whether these tables list the steps of a column in orders that do not make one."""
    return bool(orders := _orders(entries)) and _one_order(orders) is None


def name_of(entry: dict, code: Any) -> str:
    """The name of one code, or the code itself when it has none."""
    return entry["names"].get(_text(code), _text(code))


def beside(entry: dict, code: Any) -> str:
    """A code for a table, where both count: `Phase III (3)`."""
    said = entry["names"].get(_text(code))
    return f"{said} ({_text(code)})" if said is not None else _text(code)


def as_labels(lf: pl.LazyFrame, known: dict[str, dict], columns: Iterable[str], most: int = 30) -> list[str]:
    """The columns with codes of which somebody said that they are no amounts, for a test that compares labels. Steps
    with more than `most` values stay numbers, labels never do."""
    schema = lf.collect_schema()
    said = [c for c in columns if known.get(c, {}).get("said") and known[c]["kind"] not in NUMBERS]
    said = [c for c in said if schema[c].is_integer()]
    many = lf.select(pl.col(said).n_unique()).collect().row(0) if said else ()
    return [c for c, k in zip(said, many, strict=True) if k <= most or known[c]["kind"] == "labels"]


def compared_with(entry: dict | None, labels: list[str]) -> str | None:
    """The label that somebody chose for the others to be compared with, else the no of yes or no."""
    entry = entry or {}
    usual = (
        entry["order"][0] if entry.get("said") and entry["kind"] == "yes_no" and entry.get("order") else None
    )
    found = entry.get("compared", usual)
    return found if found in labels else None


def named(
    lf: pl.LazyFrame, codes: dict[str, dict], columns: list[str | None], *, in_order: bool = False
) -> pl.LazyFrame:
    """The rows with names in place of the codes in these columns. This is the one place that does it.

    Steps on a scale keep the order of their codes. Labels do not, unless `in_order` asks for it. A code without a
    name stands as it is. Amounts stay numbers."""
    schema, new = lf.collect_schema(), []
    for column in dict.fromkeys(columns):
        entry = codes.get(column or "")
        if not entry or column not in schema or entry["kind"] in NUMBERS:
            continue
        found = lf.select(pl.col(column).unique()).collect(engine="streaming")[column].drop_nulls()
        old = arranged(entry, found)
        said = [name_of(entry, v) for v in old]
        given = set(entry["names"].values())
        said = [
            f"{s} ({s})" if s in given and _text(v) not in entry["names"] else s
            for v, s in zip(old, said, strict=True)
        ]
        if not old:
            continue
        kind = pl.Enum(said) if in_order or entry["kind"] in ("steps", "yes_no") else pl.String
        new.append(pl.col(column).replace_strict(old, said, return_dtype=kind))
    return lf.with_columns(new) if new else lf


def arranged(entry: dict, values: pl.Series) -> list:
    """Different values in the order that somebody gave them. Without one numbers have their own, and words that in
    which they were named. What nobody placed comes last."""
    order = entry.get("order") or ([] if values.dtype.is_numeric() else list(entry["names"]))
    places = {code: i for i, code in enumerate(order)}
    return sorted(values.sort().to_list(), key=lambda v: places.get(_text(v), len(places)))


def for_models(
    store: Store,
    table: str,
    frame: pl.LazyFrame,
    chosen: list[str],
    asked: dict[str, str] | str | None = None,
    *,
    distances: bool = False,
) -> tuple[dict[str, dict], list[str]]:
    """How a training reads the columns with a meaning, as settings of the preparation by column, and notes about it.

    Only what a person said counts, see `said` in `_entry`. `asked` changes it for one training: "off" for all columns,
    or one of `WAYS` by column. `frame` holds the rows that may be looked at. With `distances` steps are one number, so
    that low is closer to middle than to high."""
    if asked == "off":
        return {}, []
    asked = asked or {}
    if not isinstance(asked, dict) or any(way not in WAYS for way in asked.values()):
        raise PipelineError(
            f'meanings must be "off", or give each column one of: {", ".join(WAYS)}.', "usage"
        )
    if away := [c for c in asked if c not in chosen]:
        raise PipelineError(f"{away[0]} is not an input, so it needs no meaning here.", "usage")
    known, out, open_ = codes_of(store, table), {}, []
    schema = frame.collect_schema()
    for column in chosen:
        entry, way = known.get(column), asked.get(column)
        if way is None and entry:
            if entry["kind"] in ("labels", "steps") and not entry.get("said") and schema[column].is_integer():
                open_.append(column)
            way = {"yes_no": "labels"}.get(entry["kind"], entry["kind"]) if entry.get("said") else None
            way = "place" if way == "steps" and distances else way
        if way not in ("labels", "steps", "place"):
            continue
        dtype = schema[column]
        if not (dtype.is_integer() or dtype == pl.String):
            if column in asked:
                raise PipelineError(f"{column} holds neither words nor whole numbers, so it has no {way}.")
            continue
        order, more = [], listed(entry)
        if way != "labels":
            values = frame.select(pl.col(column).drop_nulls().unique()).collect(engine="streaming")[column]
            if len(values) > MOST_NAMES:
                raise PipelineError(
                    f"{column} has more than {MOST_NAMES} different values, too many for steps."
                )
            if dtype == pl.String and not (entry and (entry.get("order") or entry["names"])):
                raise PipelineError(
                    f"Nobody gave the steps of {column} an order yet. Do that on its page first."
                )
            kinds = {_text(v) for v in values}
            new = [c for c in more if c not in kinds]
            values = pl.concat([values, pl.Series(column, new, dtype=pl.String).cast(dtype)])
            placed = {*((entry or {}).get("order") or (entry or {"names": ()})["names"])}
            order = [_text(v) for v in arranged(entry or {"names": {}}, values)]
            if (entry or {}).get("order") or dtype == pl.String:
                order = [v for v in order if v in placed]
        if len(order) > 1:
            out[column] = {"meaning": "steps", "order": order} | (
                {"steps": "place"} if way == "place" else {}
            )
        else:
            out[column] = {"meaning": "labels"}
        rules = (entry or {}).get("expected", {})
        if "order" in out[column]:  # the order is the list, so only what somebody chose stands beside it
            out[column]["expected"] = {c: rules.get(c, {}) for c in more if rules.get(c) or c not in order}
        elif more:
            there = frame.select(pl.col(column).drop_nulls().unique()).collect(engine="streaming")[column]
            if new := {c: rules.get(c, {}) for c in without_rows(entry, there)}:
                out[column]["expected"] = new
    notes = []
    if out:
        ways = [
            f"{c} ({len(s['order'])} steps{', as one number' if 'steps' in s else ''})"
            if "order" in s
            else f"{c} (labels)"
            for c, s in out.items()
        ]
        notes.append(f"Read by what they mean: {', '.join(ways)}.")
    notes += few_rows(known, frame, out)
    if open_:
        many = len(open_) > 1
        notes.append(
            f"{', '.join(open_)}: the model reads {'these codes' if many else 'its codes'} as numbers. Say on the page of "
            f"the column{'s' if many else ''} what they mean, and new models follow it."
        )
    return out, notes


FEW_ROWS = 10  # a category with fewer training rows than this is hardly learned


def few_rows(known: dict[str, dict], frame: pl.LazyFrame, columns: Iterable[str]) -> list[str]:
    """Which columns have listed categories with no training rows, or with very few. Only their number is said, because
    a name was typed by a person and a rare value can be that of one."""
    notes = []
    for column in columns:
        there = rows_of(frame, column)
        away = without_rows(known.get(column), there)
        rare = [c for c in listed(known.get(column)) if 0 < there.get(c, 0) < FEW_ROWS]
        whole = len({*there, *away})
        rules = (known.get(column) or {}).get("expected", {})
        if learned := [c for c, r in rules.items() if r.get("do") == "same" and there.get(c)]:
            notes.append(
                f"{column}: {len(learned)} of the categories that somebody said to answer like another has training "
                "rows, so the model learned it from those."
                if len(learned) == 1
                else f"{column}: {len(learned)} of the categories that somebody said to answer like another have "
                "training rows, so the model learned them from those."
            )
        if away:
            have = "has" if len(away) == 1 else "have"
            notes.append(
                f"{column}: {len(away)} of {whole} categories {have} no training rows. They follow a rule."
            )
        if rare:
            notes.append(
                f"{column}: {len(rare)} of {whole} categories have fewer than {FEW_ROWS} training rows."
            )
    return notes


def rows_of(frame: pl.LazyFrame, column: str) -> dict[str, int]:
    """Every value of a column with its rows."""
    counts = frame.group_by(column).agg(rows=pl.len()).drop_nulls(column).collect(engine="streaming")
    return {_text(v): n for v, n in counts.iter_rows()}


def add_to(prep: dict, meanings: dict[str, dict]) -> dict:
    """A preparation with the meaning of the columns. What it says itself about the meaning of a column stays."""
    own = dict(prep.get("columns") or {})
    for column, settings in meanings.items():
        if "meaning" not in own.get(column, {}):
            own[column] = {**settings, **own.get(column, {})}
    return {**prep, "columns": own} if meanings else prep


def codes_for(entry: dict | None, values: list) -> list:
    """The codes behind what a person chose in a chart. A value that is no name is a code already."""
    back = {name: code for code, name in (entry or {}).get("names", {}).items()}
    return [back.get(str(v), v) for v in values]


def say(known: dict[str, dict], column: str, values: list[str]) -> list[str]:
    """Labels of a column as they are said in an answer. The work before it is done with the codes."""
    entry = known.get(column)
    return [name_of(entry, v) for v in values] if entry else list(values)


def say_labels(known: dict[str, dict], labels: dict[str, str]) -> dict[str, str]:
    """`{column: label}` with names for the codes."""
    return {c: say(known, c, [v])[0] for c, v in labels.items()}


def ask_labels(known: dict[str, dict], labels: dict[str, str] | None) -> dict[str, str] | None:
    """`{column: label}` as a person gives it, by name or by code, with the codes."""
    return {c: codes_for(known.get(c), [v])[0] for c, v in labels.items()} if labels else labels


def suggest(values: list) -> dict:
    """What a column may mean, from its different values: `kind`, and `order` for words of a known scale. A person
    confirms it before anything follows it."""
    if not values:
        return {"kind": "labels"}
    if not isinstance(values[0], str):
        whole = sorted(int(v) for v in values)
        if whole == [0, 1]:
            return {"kind": "yes_no"}
        in_a_row = whole == list(range(whole[0], whole[0] + len(whole))) and whole[0] in (0, 1)
        return {"kind": "steps" if in_a_row and 2 < len(whole) <= MANY_STEPS else "labels"}
    words = {v: " ".join(v.lower().replace("_", " ").replace("-", " ").split()) for v in values}
    if {*words.values()} in ({"yes", "no"}, {"y", "n"}, {"true", "false"}):
        return {"kind": "yes_no", "order": sorted(values, key=lambda v: words[v][0] in "yt")}
    for scale in SCALES:
        places = {w: i for i, step in enumerate(scale) for w in step}
        found = {places.get(w) for w in words.values()}
        if len(values) > 1 and None not in found and len(found) == len(values):
            return {"kind": "steps", "order": sorted(values, key=lambda v: places[words[v]])}
    return {"kind": "labels"}


def to_name(store: Store, table: str, column: str, search: str = "") -> dict:
    """What the dialog shows: every code with its rows and its name, and the other columns with the same codes. `locked`
    says that test rows were set aside, so a category without rows is only known to be absent from the others."""
    lf, _ = tables.scoped_scan(store, table)
    schema, known = lf.collect_schema(), codes_of(store, table)
    _check_column(store, table, lf, column)
    sizes = lf.group_by(column).agg(rows=pl.len()).drop_nulls(column).sort(column).collect(engine="streaming")
    entry = known.get(column) or {"title": "", "names": {}, **suggest(sizes[column].to_list())}
    away = blanks(store, table, column)
    mine = {_text(v) for v in sizes[column]}
    extra = [c for c in listed(entry) if c not in mine and c not in away]  # in the list, and in no row now
    codes = [
        {"code": _text(v), "rows": n, "name": entry["names"].get(_text(v), "")} for v, n in sizes.iter_rows()
    ]
    codes += [{"code": c, "rows": 0, "name": entry["names"].get(c, "")} for c in extra]
    if column in known or entry.get("order"):
        every = pl.concat([sizes[column], pl.Series(column, extra, dtype=pl.String).cast(schema[column])])
        places = {_text(v): i for i, v in enumerate(arranged(entry, every))}
        ordered = {c: i for i, c in enumerate(entry.get("order", ()))}
        codes.sort(key=lambda c: (ordered.get(c["code"], len(ordered)), places.get(c["code"], len(places))))
    codes += [{"code": c, "name": entry["names"].get(c, ""), **about} for c, about in away.items()]
    alike = []
    roles = store.table_entry(table)["roles"]
    others = [
        c
        for c, dtype in schema.items()
        if c not in (column, ROW)
        and dtype == schema[column]
        and roles.get(c) != "id"
        and not tables.names_rows(c)
    ]
    if others and 1 < len(mine) <= MOST_NAMES:
        few = lf.select(pl.col(others).drop_nulls().unique().head(len(mine) + 1).implode()).collect(
            engine="streaming"
        )
        for other in others:
            theirs = {_text(v) for v in few[other][0]}
            if len(theirs) > 1 and theirs <= mine:
                alike.append(other)
    return {
        "column": column,
        "title": entry.get("title", ""),
        "kind": entry["kind"],
        "codes": codes,
        "alike": alike,
        "kinds": KINDS,
        "reasons": REASONS,
        "named": column in known,
        "said": bool(entry.get("said")),
        "ordered": bool(entry.get("order")),
        "middle": entry.get("middle", ""),
        "compared": entry.get("compared", ""),
        "expected": entry.get("expected", {}),
        "complete": bool(entry.get("complete")),
        "outside": outside(known.get(column), {c["code"]: c["rows"] for c in codes if c["code"] in mine}),
        "locked": tables.lock_of(store, table) is not None,
    }


def _blanking(steps: list[dict], column: str, values: Iterable[str]) -> int | None:
    """Where the table steps make exactly these values of a column blank."""
    wanted = {*values}
    for at, step in enumerate(steps):
        if (
            step["op"] == "blank"
            and step["columns"] == [column]
            and {*map(_text, step.get("values", []))} == wanted
        ):
            return at
    return None


def blanks(store: Store, table: str, column: str) -> dict[str, dict]:
    """The values of a column that stand for a blank, each with its reason and its rows."""
    reasons = codes_of(store, table).get(column, {}).get("reasons", {})
    at = _blanking(store.table_entry(table)["steps"], column, reasons) if reasons else None
    if at is None:
        return {}
    lf, _ = tables.rows_at(store, table, at)
    counts = lf.group_by(pl.col(column).cast(pl.String)).agg(rows=pl.len()).collect(engine="streaming")
    rows = dict(counts.iter_rows())
    return {code: {"rows": rows.get(code, 0), "reason": why} for code, why in reasons.items()}


def _make_blank(
    store: Store, table: str, column: str, reasons: dict[str, str], whole: bool, revision: int | None
) -> bool:
    """Let the table steps make the values with a reason blank, and give back those that no longer have one. Says
    whether the steps changed."""
    old, steps = codes_of(store, table).get(column, {}).get("reasons", {}), store.table_entry(table)["steps"]
    at = _blanking(steps, column, old) if old else None
    if {*old} == {*reasons} or (at is None and not reasons):
        return False
    values = [int(c) if whole else c for c in reasons]
    new = [{"op": "blank", "columns": [column], "values": values}] if reasons else []
    tables.set_steps(
        store, table, [*steps, *new] if at is None else [*steps[:at], *new, *steps[at + 1 :]], revision
    )
    return True


def set_names(
    store: Store,
    table: str,
    names: dict[str, dict | None],
    *,
    revision: int | None = None,
    by: str | None = None,
) -> dict:
    """Names for the codes of columns. For each column either `{code: name}`, or `{"names": {code: name}, "title": …,
    "kind": one of `KINDS`, "order": [code, …]}` (for yes or no: the no, then the yes), "reasons": {code: one of `REASONS`}}` for values
    that stand for a blank, "middle": the step that a chart of answers puts in the middle, "compared": the label that a
    test compares the others with, "expected": {code: {}} for categories that no row has yet, each with what a model does
    with it (`portable.EXPECTED`), "complete": True when every other value is a mistake, or None to take its names and its meaning away."""
    lf, _ = tables.scoped_scan(store, table)
    ready, whole, notes, before = {}, {}, [], codes_of(store, table)
    for column, given in names.items():
        whole[column] = lf.collect_schema().get(column, pl.String()).is_integer()
        if given is None:
            _known(lf, column)
            ready[column] = None
            continue
        _check_column(store, table, lf, column)
        ready[column] = _entry(column, given, before.get(column), lf.collect_schema()[column])
        if ready[column].get("order") and ready[column]["order"] != before.get(column, {}).get("order"):
            notes += _odd_steps(lf, column, ready[column])
        notes += _ask_for_place(column, ready[column])
        _check_like(lf, column, ready[column], before.get(column))
    for column, entry in ready.items():
        if _make_blank(store, table, column, (entry or {}).get("reasons", {}), whole[column], revision):
            revision = None  # the steps were saved, so the project has another one now
    return _keep(store, table, ready, revision, by) | ({"notes": notes} if notes else {})


def _check_like(lf: pl.LazyFrame, column: str, entry: dict, old: dict | None) -> None:
    """A category can only be answered like one that models learn. Without rows the usual rule would take its place, and
    nobody would hear of it."""
    was = (old or {}).get("expected", {})
    asked = {c: r["like"] for c, r in entry.get("expected", {}).items() if "like" in r and was.get(c) != r}
    if not asked:
        return
    there = {_text(v).strip() for v in rows_of(lf, column)}
    for code, like in asked.items():
        if like not in there:
            raise PipelineError(
                f"{code} of {column} cannot be answered like {like}, because no row that models can learn from has {like}. "
                "Choose a category with rows, or another rule.",
                "usage",
            )


def _odd_steps(lf: pl.LazyFrame, column: str, entry: dict) -> list[str]:
    """Refuse an order with a step that no row has when a value of the rows is missing from it: it is misspelled. A step
    alone that no row has yet is only worth a note."""
    values = lf.select(pl.col(column).drop_nulls().unique()).collect(engine="streaming")[column]
    there = {_text(v).strip() for v in values} - {*entry.get("reasons", ())}
    order = entry.get("order", [])
    extra, missing = [v for v in order if v not in there], sorted(there - {*order})
    if extra and missing:
        # Which values the rows hold is not for an assistant that may see results only.
        left = (
            f"{len(missing):,} other{'s are' if len(missing) > 1 else ' is'}"
            if ACTOR.get()
            else _few(missing)
        )
        raise PipelineError(
            f"No row has {_few(extra)} in {column}, and the order leaves out {left}. Write each step as the rows have it.",
            "usage",
        )
    notes = [f"No row has {_few(extra)} in {column} yet."] if extra else []
    if missing:
        left = f"{len(missing):,} value{'s' if len(missing) > 1 else ''}" if ACTOR.get() else _few(missing)
        notes.append(f"The order of {column} leaves out {left}, which models treat like a new label.")
    return notes


def _few(values: list[str]) -> str:
    more = len(values) - 5
    return ", ".join(f"'{v}'" for v in values[:5]) + (f" and {more:,} more" if more > 0 else "")


def _keep(
    store: Store, table: str, ready: dict[str, dict | None], revision: int | None, by: str | None
) -> dict:
    before = codes_of(store, table)
    after = {
        c: e for c, e in {**before, **ready}.items() if e and (e["names"] or any(e.get(k) for k in KEPT))
    }

    def change(manifest: dict) -> None:
        entry = manifest["tables"][table]
        entry.pop("codes", None)
        if after:
            entry["codes"] = after

    if after != before:
        store.update(change, revision)
        columns = [c for c in {*before, *after} if before.get(c) != after.get(c)]
        store.audit("names for codes", table=table, columns=sorted(columns), **({"by": by} if by else {}))
    return {"codes": after}


def _entry(column: str, given: dict, old: dict | None, dtype: pl.DataType) -> dict:
    settings = {"names", "title", "kind", "order", "reasons", "middle", "compared", "expected", "complete"}
    full = isinstance(given.get("names"), dict) or (
        given.keys() <= settings
        and (
            given.get("kind") in KINDS
            or isinstance(given.get("order"), list | tuple)
            or given.keys() & {"reasons", "middle", "compared", "expected", "complete"}
        )
    )
    if full and (unknown := given.keys() - settings):
        raise PipelineError(f"Unknown setting of names: {', '.join(sorted(unknown))}.")
    old = old or {}
    spoken = bool(given.get("names")) or not old.get("order")
    if full and "names" not in given:
        given = {"names": old.get("names", {}), **given}
    kind = (given.get("kind") if full else None) or old.get("kind", "steps")
    if kind not in KINDS:
        raise PipelineError(f"kind must be one of: {', '.join(KINDS)}.")
    if kind in NUMBERS and not dtype.is_numeric():
        raise PipelineError(f"{column} holds words, so its values are no {kind}.")
    title = str(
        (given.get("title") if full else None) or ("" if full and "title" in given else old.get("title", ""))
    ).strip()
    names = {}
    for code, name in (given["names"] if full else given).items():
        said = " ".join(str(name if name is not None else "").split())
        if not said:
            continue
        key = _code(column, code, dtype)
        if len(said) > LONGEST:
            raise PipelineError(f"The name of {key} has more than {LONGEST} letters. Shorten it.")
        names[key] = said
    if dtype.is_integer():
        names = dict(sorted(names.items(), key=lambda item: int(item[0])))
    if len(names) > MOST_NAMES:
        raise PipelineError(f"{column} has {len(names):,} names. A column can have at most {MOST_NAMES}.")
    if len(title) > LONGEST:
        raise PipelineError(f"The title of {column} has more than {LONGEST} letters. Shorten it.")
    seen: dict[str, str] = {}
    for code, said in names.items():
        if said in seen:
            raise PipelineError(
                f"{seen[said]} and {code} of {column} are both called '{said}', so charts could not tell them apart. "
                "Give them different names, or replace one code by the other in a cleaning step."
            )
        if said in names and said != code:
            raise PipelineError(
                f"{code} of {column} is called '{said}', which is another code. Choose another name."
            )
        seen[said] = code
    out = {"title": title, "kind": kind, "names": names}
    order = given["order"] if full and "order" in given else old.get("order")
    chosen = full and bool(given.get("kind"))
    if (
        kind == "steps"
        and dtype == pl.String
        and chosen
        and "order" not in given
        and spoken
        and len(names) > 1
    ):
        # Words have no order of their own, so it is that of the names, once and for all: naming them again later, in
        # any order, turns nothing round.
        order = list(names)
    order = order if kind in ("steps", "yes_no") else None
    reasons = given["reasons"] if full and "reasons" in given else old.get("reasons")
    reasons = {_text(code).strip(): why for code, why in (reasons or {}).items()}
    if odd := [why for why in reasons.values() if why not in REASONS]:
        raise PipelineError(f"{odd[0]} is no reason for a blank. Use one of: {', '.join(REASONS)}.")
    if reasons:
        if dtype.is_integer() and any(not re.fullmatch(r"[+-]?\d+", code) for code in reasons):
            raise PipelineError(f"{column} holds whole numbers, so its blanks are whole numbers too.")
        out["reasons"] = reasons
    if order:
        order = [v for v in (_text(v).strip() for v in order) if v not in reasons]
        if len(order) < 2 or len(set(order)) < len(order):
            raise PipelineError(f"The steps of {column} need an order of at least two different values.")
        if kind == "yes_no" and len(order) != 2:
            raise PipelineError(
                f"{column} can only be yes or no with two values: first the no, then the yes."
            )
        if len(order) > MOST_NAMES:
            raise PipelineError(f"{column} can have at most {MOST_NAMES} steps.")
        out["order"] = order
    for key, fits in (("middle", kind == "steps"), ("compared", kind not in NUMBERS)):
        value = given[key] if full and key in given else old.get(key)
        if value is None or not _text(value).strip() or not fits:
            continue
        value = codes_for({"names": names}, [_text(value).strip()])[0]
        if order and value not in order:
            raise PipelineError(f"{column} has no value '{value}'. It has: {', '.join(order)}.")
        if key == "middle" and order and value in (order[0], order[-1]):
            raise PipelineError("The middle needs a step on each side of it.")
        out[key] = value
    if expected := _rules(
        column, given["expected"] if full and "expected" in given else old.get("expected"), out, dtype
    ):
        out["expected"] = expected
    if kind not in NUMBERS and (given["complete"] if full and "complete" in given else old.get("complete")):
        if not listed(out):
            raise PipelineError(f"{column} has no list of categories yet, so it cannot be complete.")
        out["complete"] = True
    # Models follow a meaning only once somebody chose it. Names alone do not say one.
    if chosen or (old.get("said") and kind == old.get("kind")):
        if kind == "steps" and dtype == pl.String and not (order or len(names) > 1):
            raise PipelineError(f"The steps of {column} need an order, from the lowest to the highest.")
        out["said"] = True
    return out


def _code(column: str, code: Any, dtype: pl.DataType) -> str:
    """A code as the column writes it."""
    key = _text(code).strip()
    if dtype.is_integer():
        if not re.fullmatch(r"[+-]?\d+(\.0*)?", key):
            raise PipelineError(f"'{key}' is not a code of {column}, which holds whole numbers.")
        key = str(int(key.partition(".")[0]))
    return key


def _rules(column: str, given: dict | None, entry: dict, dtype: pl.DataType) -> dict:
    """The categories that somebody added, each with what a model does while no training row has it."""
    if not given or entry["kind"] in NUMBERS:
        return {}
    if not isinstance(given, dict) or not all(isinstance(r, dict | None) for r in given.values()):
        raise PipelineError(f"The expected categories of {column} must be given as {{code: settings}}.")
    rules = {_code(column, c, dtype): dict(r or {}) for c, r in given.items()}
    for code, rule in rules.items():
        if any(len(str(v)) > LONGEST for v in rule.values()):
            raise PipelineError(f"What is said about {code} of {column} is longer than {LONGEST} letters.")
        if rule.get("like") not in (None, ""):
            rule["like"] = _code(column, codes_for(entry, [_text(rule["like"]).strip()])[0], dtype)
        if rule.get("do") == "between" and entry["kind"] != "steps":
            raise PipelineError(f"{column} has no order, so {code} lies between no others.")
    rules = check_expected(rules, f" for '{column}'")
    if len(rules) > MOST_NAMES:
        raise PipelineError(f"{column} can have at most {MOST_NAMES} categories.")
    # A category with a name or a place is in the list already, so an empty rule says nothing about it.
    known = {*entry["names"], *entry.get("order", ())}
    return {c: r for c, r in rules.items() if (r or c not in known) and c not in entry.get("reasons", {})}


def _known(lf: pl.LazyFrame, column: str) -> None:
    if column == ROW or column not in lf.collect_schema():
        raise PipelineError(f"No column named '{column}'.", "column_missing")


def _check_column(store: Store, table: str, lf: pl.LazyFrame, column: str) -> None:
    if why := _refused(store, table, lf, column):
        raise PipelineError(why)


def _refused(store: Store, table: str, lf: pl.LazyFrame, column: str) -> str | None:
    """Why this column cannot have names, or None when it can."""
    _known(lf, column)
    dtype = lf.collect_schema()[column]
    if store.table_entry(table)["roles"].get(column) == "id" or tables.names_rows(column):
        return f"{column} tells rows apart, so its values need no names."
    if dtype.is_temporal():
        return f"{column} is a date, so its values need no names."
    if dtype.is_float():
        return f"{column} holds decimals, so it is an amount and not a code."
    if dtype == pl.Boolean:
        return f"{column} holds yes and no, which say what they mean."
    many = (
        lf.select(pl.col(column).drop_nulls().unique().head(MOST_NAMES + 1).len())
        .collect(engine="streaming")
        .item()
    )
    if many > MOST_NAMES:
        return f"{column} has more than {MOST_NAMES} different values. That is too many for a list of names."
    return None


# ---- names from a file


def from_file(
    store: Store,
    table: str,
    path: str | Path,
    *,
    save: bool = True,
    column: str | None = None,
    keep: dict[str, list[str] | bool] | bool | None = None,
    revision: int | None = None,
    by: str | None = None,
) -> dict:
    """Names from a table with a column, a code and a name in each row, or from a data dictionary of REDCap.

    What does not fit comes first in the answer, under `left_out`. Without `save` nothing is kept. `column` takes only the
    names of that one, and `keep` says which names that somebody gave before stay, see `take`."""
    found = read_names(path)
    if column is not None:
        mine = {c: n for c, n in found.items() if c.lower() == column.lower()}
        if not mine and len(found) > 0:
            raise PipelineError(
                f"{Path(path).name} has no names for {column}. It has: {', '.join([*found][:8])}."
            )
        found = {column: mine.get(column) or next(iter(mine.values()))} if mine else {}
    return take(store, table, found, save=save, keep=keep, revision=revision, by=by)


def take(
    store: Store,
    table: str,
    found: dict[str, dict],
    *,
    save: bool = True,
    only_new: bool = False,
    keep: dict[str, list[str] | bool] | bool | None = None,
    revision: int | None = None,
    by: str | None = None,
) -> dict:
    """Keep the names that fit, `{column: {"names": …, "title": …}}`, and say of the others why they do not. With
    `only_new`, columns that have names already keep them.

    `differs` has each name that somebody gave before and that is another one here. `keep` says which of them stay:
    `{column: [code, …]}`, or True for all. A name for a code that is not in the file stays in any case."""
    lf, _ = tables.scoped_scan(store, table)
    schema, known = lf.collect_schema(), codes_of(store, table)
    ready: dict[str, dict | None] = {}
    left_out, differs, plain = [], {}, {}  # `plain`: what the file itself says, in its order
    lower = {c.lower(): c for c in schema if c != ROW}
    for column, given in found.items():
        mine = column if column in schema else lower.get(column.lower())
        if only_new and mine in known:
            continue
        if mine is None:
            left_out.append({"column": column, "why": f"{table} has no column {column}."})
        elif why := _refused(store, table, lf, mine):
            left_out.append({"column": column, "why": why})
        else:
            try:
                plain[mine] = _plain(mine, given, schema[mine])
                given = _with_kept(mine, given, known.get(mine), schema[mine], keep or {}, differs)
                ready[mine] = _entry(mine, given, known.get(mine), schema[mine])
            except PipelineError as error:
                left_out.append({"column": column, "why": str(error)})
    if save and ready:
        _keep(store, table, ready, revision, by)
    return {
        "left_out": left_out,
        "named": {c: len(e["names"]) for c, e in ready.items() if e},
        "codes": ready,
        "saved": save,
        "given": {c: {"title": t, "names": [*n.items()]} for c, (t, n) in plain.items()},
        "differs": differs,
        "without_rows": none_have(lf, ready),
        "notes": [note for column, entry in ready.items() for note in _ask_for_place(column, entry)],
    }


def _plain(column: str, given: dict, dtype: pl.DataType) -> tuple[str, dict[str, str]]:
    names = given["names"] if isinstance(given.get("names"), dict) else given
    title = given.get("title", "") if names is not given else ""
    return title, {_code(column, c, dtype): " ".join(str(n).split()) for c, n in names.items() if n}


def none_have(lf: pl.LazyFrame, ready: dict[str, dict | None]) -> dict[str, list[str]]:
    """By column, the categories of a list that no row has."""
    there = lf.collect_schema()
    columns = [c for c, e in ready.items() if e and c in there]
    if not columns:
        return {}
    values = lf.select(pl.col(columns).drop_nulls().unique().implode()).collect(engine="streaming")
    return {c: away for c in columns if (away := without_rows(ready[c], values[c][0]))}


def _with_kept(
    column: str, given: dict, old: dict | None, dtype: pl.DataType, keep: dict | bool, differs: dict
) -> dict:
    """New names over the old ones. `differs` gets the codes whose name changes."""
    names = (old or {}).get("names", {})
    if not names:
        return given
    full = isinstance(given.get("names"), dict)
    new = {
        _code(column, c, dtype): " ".join(str(n).split())
        for c, n in (given["names"] if full else given).items()
    }
    other = [c for c, n in new.items() if n and names.get(c, n) != n]
    if other:
        differs[column] = [{"code": c, "before": names[c], "now": new[c]} for c in other]
    stay = keep if isinstance(keep, bool) else keep.get(column, [])
    stay = {*other} if stay is True else {_text(c) for c in stay or ()}
    merged = {**names, **{c: n for c, n in new.items() if n and c not in stay}}
    return {**given, "names": merged} if full else merged


def from_upload(
    store: Store,
    table: str,
    upload: str,
    save: bool = False,
    column: str | None = None,
    keep: dict[str, list[str] | bool] | bool | None = None,
) -> dict:
    """`from_file` for a file that the browser sent. Without `save` it only shows what fits."""
    if not re.fullmatch(r"[0-9a-f]{32}", upload):
        raise PipelineError("The uploaded file is gone. Add it again.", "not_found")
    files = list((store.path / ".tmp" / f"upload-{upload}").glob("*"))
    if not files:
        raise PipelineError("The uploaded file is gone. Add it again.", "not_found")
    done = from_file(store, table, files[0], save=save, column=column, keep=keep)
    if save:
        shutil.rmtree(files[0].parent, ignore_errors=True)
    return done


def read_names(path: str | Path) -> dict[str, dict]:
    """The names that a file gives, by column. They are not compared with a table yet."""
    import fastexcel

    path = Path(path)
    if not path.is_file():
        raise PipelineError(f"There is no file {path}.", "file_missing")
    try:
        if path.suffix.lower() in tables.EXCEL_FILES:
            raw = path.read_bytes()
            tables.check_book(raw)
            tables._check_size(raw, fastexcel.read_excel(raw).sheet_names[0])
            df = pl.read_excel(raw, infer_schema_length=0)
        else:
            tab = path.suffix.lower() in (".tsv", ".txt")
            df = pl.read_csv(path, infer_schema=False, separator="\t" if tab else ",", encoding="utf8-lossy")
    except (pl.exceptions.PolarsError, fastexcel.FastExcelError) as error:
        raise PipelineError(f"{path.name} cannot be read as a table with names.") from error
    by_place.note(df.columns)
    heads = {c.strip().strip("\ufeff").lower(): c for c in df.columns}

    def head(wanted: tuple[str, ...]) -> str | None:
        return next((heads[w] for w in wanted if w in heads), None)

    out: dict[str, dict] = {}
    if (field := head(_REDCAP[0])) and (choices := head(_REDCAP[1])):
        kind, title = head(_REDCAP_TYPE), head(_REDCAP_TITLE)
        for row in df.iter_rows(named=True):
            names = _choices(
                row[field], (row[kind] or "").strip().lower() if kind else "", row[choices] or ""
            )
            if names:
                said = re.sub(r"<[^>]*>", "", (row[title] or "") if title else "").strip()[:LONGEST]
                out[row[field].strip()] = {"names": names, "title": said}
        return out
    column, code, name = head(_COLUMN), head(_CODE), head(_NAME)
    if not (column and code and name):
        raise PipelineError(
            f"{path.name} needs the columns column, code and name, or it must be a data dictionary of REDCap. "
            f"It has {', '.join(df.columns[:8])}."
        )
    for c, k, n in df.select(column, code, name).iter_rows():
        if c and k is not None and n:
            names = out.setdefault(c.strip(), {"names": {}})["names"]
            if names.setdefault(k.strip(), n.strip()) != n.strip():
                raise PipelineError(f"{path.name} gives two names for {k.strip()} of {c.strip()}.")
    return out


def _choices(field: str | None, kind: str, text: str) -> dict[str, str]:
    """`0, No | 1, Yes` as REDCap writes it. Other kinds of field keep a formula or the ends of a slider there."""
    if not field or kind not in ("", "radio", "dropdown", "yesno", "truefalse"):
        return {}
    if kind in ("yesno", "truefalse"):
        return {"0": "No", "1": "Yes"} if kind == "yesno" else {"0": "False", "1": "True"}
    parts = [p.partition(",") for p in text.split("|")]
    return {
        code.strip(): name.strip() for code, comma, name in parts if comma and code.strip() and name.strip()
    }


def _text(code: Any) -> str:
    return str(int(code)) if isinstance(code, float) and code.is_integer() else str(code)
