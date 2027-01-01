"""Dashboards: up to eight charts on one page that share filters. A dashboard holds choices only, never numbers, so it
always shows the tables as they are now."""

from __future__ import annotations

import datetime
import json
import keyword
import math
import re
import threading
import time
import uuid
from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path
from typing import Any

import polars as pl

from . import borders, chartmaker, chartnotes, charts, codes, counted, explore
from . import data as tables
from .chartkinds import DATE, LABEL, NUMBER
from .portable import ROW, PipelineError
from .project import Store, Threads, digest, file_lock, now, read_json, write_json
from .stats import words

VERSION = 1
NUMBER_TILE = "number"  # the kind of a tile that shows one number instead of a chart
MOST_CHARTS, MOST_FILTERS, MOST_TICKS = 8, 5, 50
VERY_FEW = 5  # rows; figures from fewer say little
SLOW = 5.0  # seconds: such a chart is not drawn again by itself when its table has changed
WIDTHS = ("half", "full")


def _file(store: Store, name: str) -> Path:
    name = name.strip()
    if not name or len(name) > 80:
        raise PipelineError("Give the dashboard a name of 1 to 80 characters.")
    plain = re.sub(r"\W+", "-", name.casefold()).strip("-_")
    # The end keeps "a b" apart from "a-b", and names such as "con", which Windows refuses, apart from the device.
    return store.path / "dashboards" / f"{plain[:40]}-{digest(name.casefold(), 6)}.json"


def _read(store: Store, name: str) -> dict:
    path = _file(store, name)
    if not path.is_file():
        known = ", ".join(d["name"] for d in dashboards(store)) or "none yet"
        raise PipelineError(f"No dashboard named '{name}'. There are: {known}.", "not_found")
    held = read_json(path)
    if held.get("version", 1) > VERSION:
        raise PipelineError(f"'{name}' was made with a newer version of Ithax-ML. Update it to open this.")
    return held


def dashboards(store: Store) -> list[dict]:
    """The dashboards of the project, by name."""
    held = [read_json(p) for p in (store.path / "dashboards").glob("*.json")]
    out = [
        {
            "name": d["name"],
            "charts": len(d["charts"]),
            "tables": sorted({c["table"] for c in d["charts"]}),
            "saved": d["saved"],
        }
        for d in held
    ]
    return sorted(out, key=lambda d: d["name"].casefold())


# ---- changing one


def _checked_filters(filters: list[dict]) -> list[dict]:
    if len(filters) > MOST_FILTERS:
        raise PipelineError(f"A dashboard has at most {MOST_FILTERS} filters.")
    out: list[dict] = []
    for f in filters:
        unknown = set(f) - {"column", "values", "from", "to"}
        if unknown or not f.get("column"):
            raise PipelineError("A filter needs a column, and values, or from and to.")
        if any(f["column"] == o["column"] for o in out):
            raise PipelineError(f"There are two filters on {f['column']}. Put both choices in one.")
        out.append({k: v for k, v in f.items() if v not in (None, "", [])})
    return out


def _checked_chart(store: Store, chart: dict, settle: bool) -> dict:
    settings = {k: v for k, v in chart["settings"].items() if v is not None}
    if unknown := set(settings) - {"rules", *chartmaker.SETTINGS}:
        raise PipelineError(
            f"Unknown settings: {', '.join(sorted(unknown))}. A dashboard holds no numbers. Settings: {', '.join(chartmaker.SETTINGS)}."
        )
    if chart.get("width", "half") not in WIDTHS:
        raise PipelineError("A chart is half or full width.")
    if settle:  # a new chart has to draw, and what the rules decided is saved with it
        settings = _drawing(store, chart["table"], settings)["settings"]
    out = {"id": chart.get("id") or uuid.uuid4().hex[:12], "table": chart["table"], "settings": settings}
    return out | {"width": chart.get("width", "half")}


def _change(store: Store, name: str, change: Callable[[dict], dict], revision: int | None = None) -> dict:
    (store.path / "dashboards").mkdir(exist_ok=True)
    path = _file(store, name)
    with file_lock(store.path / "dashboards" / ".lock"):
        held = read_json(path) if path.is_file() else None
        if revision is not None and (held is None or held["revision"] != revision):
            raise PipelineError("This dashboard changed since you loaded it. Reload and try again.", "stale")
        held = held or {"version": VERSION, "name": name.strip(), "revision": 0, "filters": [], "charts": []}
        held = change(held)
        if len(held["charts"]) > MOST_CHARTS:
            raise PipelineError(f"A dashboard has at most {MOST_CHARTS} charts. Start a second dashboard.")
        held |= {"revision": held["revision"] + 1, "saved": now()}
        write_json(path, held)
    return held


def save_dashboard(
    store: Store,
    name: str,
    charts: list[dict] | None = None,
    filters: list[dict] | None = None,
    *,
    revision: int | None = None,
) -> dict:
    """Make a dashboard, or change one. `charts` are {table, settings, width} in their order, with the settings that
    `chart()` returns. `filters` are {column, values} or {column, from, to}. What is left out stays as it is."""
    before = (
        {c["id"]: c for c in read_json(_file(store, name))["charts"]} if _file(store, name).is_file() else {}
    )

    def same(chart: dict) -> bool:
        old = before.get(chart.get("id"))
        return bool(old) and old["settings"] == chart["settings"] and old["table"] == chart["table"]

    if charts is not None and len(charts) > MOST_CHARTS:
        raise PipelineError(f"A dashboard has at most {MOST_CHARTS} charts. Start a second dashboard.")
    ready = None if charts is None else [_checked_chart(store, c, not same(c)) for c in charts]
    wanted = None if filters is None else _checked_filters(filters)

    def change(held: dict) -> dict:
        held = held if ready is None else held | {"charts": ready}
        return held if wanted is None else held | {"filters": wanted}

    return _change(store, name, change, revision)


def saved_dashboard(store: Store, name: str) -> dict:
    """The choices of a dashboard, without drawing it."""
    return _read(store, name)


def rename_dashboard(store: Store, name: str, new: str) -> dict:
    """Give a dashboard another name."""
    held, source, target = _read(store, name), _file(store, name), _file(store, new)
    if target.is_file() and target != source:
        raise PipelineError(f"There is a dashboard named '{new}' already.", "exists")
    out = _change(store, new, lambda _: held | {"name": new.strip()})
    if target != source:
        source.unlink()
    return out


def add_to_dashboard(store: Store, name: str, table: str, settings: dict, *, width: str = "half") -> dict:
    """Put a chart at the end of a dashboard. A name that is new makes a new dashboard."""
    one = _checked_chart(store, {"table": table, "settings": settings, "width": width}, True)
    return _change(store, name, lambda held: held | {"charts": [*held["charts"], one]})


def _shared(held: dict, table: str, names: dict[str, str], columns: Callable[[str], Any]) -> list[str]:
    """Columns with a filter that cannot follow a new name, because another table here has them as well, or because
    there is a filter with the new name already."""
    others = {c["table"] for c in held["charts"]} - {table}
    filters = [f["column"] for f in held["filters"]]
    return [
        c for c in filters if c in names and (names[c] in filters or any(c in columns(o) for o in others))
    ]


def with_names(store: Store, table: str, names: dict[str, str]) -> list[dict]:
    """The dashboards that use these columns of a table, each as it is with the new names: {name, held, shared}."""

    def columns(other: str) -> Any:
        return tables.scoped_scan(store, other)[0].collect_schema() if other in known else ()

    known, out = store.manifest()["tables"], []
    for path in sorted((store.path / "dashboards").glob("*.json")):
        held = read_json(path)
        if all(c["table"] != table for c in held["charts"]):
            continue
        shared = _shared(held, table, names, columns)
        new = held | {
            "charts": [
                c | {"settings": chartmaker.renamed(c["settings"], names)} if c["table"] == table else c
                for c in held["charts"]
            ],
            "filters": [
                f | {"column": f["column"] if f["column"] in shared else names.get(f["column"], f["column"])}
                for f in held["filters"]
            ],
        }
        if shared or new != held:
            out.append({"name": held["name"], "held": new, "shared": shared})
    return out


def follow_names(store: Store, table: str, names: dict[str, str]) -> None:
    """Let the dashboards use the new names of the columns of a table."""
    for found in with_names(store, table, names):
        kept = {k: found["held"][k] for k in ("charts", "filters")}
        _change(store, found["name"], lambda held, kept=kept: held | kept, found["held"]["revision"])


def copy_dashboard(store: Store, name: str, new: str) -> dict:
    """The same charts and filters under another name."""
    held = _read(store, name)
    if _file(store, new).is_file():
        raise PipelineError(f"There is a dashboard named '{new}' already.", "exists")
    return _change(store, new, lambda _: held | {"name": new.strip(), "revision": 0})


def delete_dashboard(store: Store, name: str) -> dict:
    """Delete a dashboard. The answer holds it, so that it can be saved again. Tables and saved charts stay."""
    held = _read(store, name)
    _file(store, name).unlink()
    return {"deleted": held["name"], "was": held}


# ---- one number


def one_number(
    store: Store,
    table: str,
    up: str | None = None,
    summary: str | None = None,
    across: str | None = None,
    where: str | None = None,
) -> dict:
    """One figure, and with a date such as `ordered:month` the last complete period beside the one before it.

    `up` is a number, and without it rows are counted. Whether a period is complete is judged from the whole table: a
    filter that leaves few rows does not make a month unfinished."""
    how = (summary or "mean") if up else "rows"
    if how not in explore.AGGREGATES:
        raise PipelineError(f"Unknown summary '{how}'. Use one of: {', '.join(explore.AGGREGATES)}.")
    whole, _ = tables.scoped_scan(store, table)
    lf, scope = explore.filtered(store, table, where)
    schema = lf.collect_schema()
    if up and up not in schema:
        raise PipelineError(f"No column named '{up}'.", "column_missing")
    if up and not (schema[up].is_numeric() or schema[up] == pl.Boolean or how == "unique"):
        raise PipelineError(f"'{up}' is not a number.")
    yes_no = bool(up) and schema.get(up) == pl.Boolean and how == "mean"
    figure = explore.AGGREGATES[how](pl.col(up or ROW))

    def said(value: Any) -> str:
        if value is None:
            return "no value"
        if yes_no:
            return f"{100 * value:.1f}%"
        if float(value).is_integer():
            return f"{value:,.0f}"
        return f"{value:,.{1 if abs(value) >= 100 else 2}f}" if abs(value) >= 1 else f"{value:.3g}"

    name = "Rows" if how == "rows" else f"{'Share' if yes_no else chartmaker.SAID[how].capitalize()} of {up}"
    notes: list[str] = []
    out = {"name": name, "scope": scope, "before": None, "change": None, "period": None}
    if not across:
        lf, scope = explore.groups_of(store, table, lf, scope, [], up)
        value = lf.select(figure).collect().item()
        out |= {"value": value, "sentence": f"{name}: {said(value)}."}
    else:
        column, _, period = across.rpartition(":")
        if column not in schema or period not in explore.PERIODS or not schema[column].is_temporal():
            raise PipelineError("Compare over a date with a period, such as signup:month.")
        lf, scope = explore.groups_of(store, table, lf, scope, [across], up)
        whole = counted.enough(store, table, whole, [explore._key(across, schema)[1]])
        spans = explore._spans(whole, column, period)
        if not spans:
            raise PipelineError(f"{column} has no dates.", "empty")
        start, _, end = spans[-1]
        if len(spans) > 1 and "last" in explore.unfinished_ends(spans, period):
            notes.append(f"{explore.period_name(start, period)} is left out: its rows end on {end}.")
            start = _before(start, period)
        old = _before(start, period)
        key = explore._key(across, schema)[1]
        found = dict(
            lf.group_by(key).agg(v=figure).filter(pl.col(across).is_in([start, old])).collect().rows()
        )
        none = 0 if how in ("rows", "sum", "unique") else None  # nobody ordered, or nothing to average
        value, before = found.get(start, none), found.get(old, none) if old >= spans[0][0] else None
        now_, then = explore.period_name(start, period), explore.period_name(old, period)
        out |= {"value": value, "before": before, "period": now_, "period_before": then}
        text = f"{name} in {now_}: {said(value)}"
        if value is not None and before is not None:
            in_rows = how in ("rows", "unique")
            if said(value) == said(before):
                text += f", the same as in {then}"
            elif yes_no:
                out["change"] = value - before
                way = "more" if value > before else "less"
                text += f", {100 * abs(value - before):.1f} percentage points {way} than in {then}"
            elif before > 0 and value >= 0:
                out["change"] = value / before - 1
                way = (
                    ("more" if in_rows else "higher") if value > before else ("fewer" if in_rows else "lower")
                )
                share = abs(100 * out["change"])
                text += (
                    f", {share:,.0f}% {way} than in {then}"
                    if share >= 1
                    else f", less than 1% {way} than in {then}"
                )
            else:
                text += f", {said(before)} in {then}"
        out["sentence"] = f"{text}."
    if up and tables.names_rows(up) and how in ("sum", "mean", "median"):
        notes.append(f"{up} seems to name the rows, so its {chartmaker.SAID[how]} says nothing.")
    if up and (doubt := explore.doubts(lf, [up])):
        out["doubt"] = doubt
    out |= {"text": said(out["value"]), "text_before": said(out["before"]), "notes": notes}
    settings = {
        "kind": NUMBER_TILE,
        "across": across,
        "up": up,
        "summary": how if up else None,
        "where": where,
    }
    return {
        "table": table,
        "kind": NUMBER_TILE,
        "title": "One number",
        "settings": {"rules": chartmaker.RULES} | {k: v for k, v in settings.items() if v is not None},
        "made_from": tables.fingerprint(store, table),
        "result": out,
    }


def _before(start: datetime.date, period: str) -> datetime.date:
    """The start of the period before the one that starts here."""
    day = start - datetime.timedelta(days=1)
    return pl.select(pl.lit(day).dt.truncate(explore.PERIODS[period])).item()


def _drawing(store: Store, table: str, settings: dict) -> dict:
    if settings.get("kind") != NUMBER_TILE:
        return chartmaker.draw_from(store, table, settings)
    given = {k: v for k, v in settings.items() if k in ("across", "up", "summary", "where")}
    return one_number(store, table, **given)


# ---- filters


def _kind(dtype: pl.DataType) -> str:
    return DATE if dtype.is_temporal() else NUMBER if dtype.is_numeric() else LABEL


def _day(text: Any, column: str) -> datetime.date:
    try:
        return datetime.date.fromisoformat(str(text)[:10])
    except ValueError as error:
        raise PipelineError(f"Write the date for {column} as 2024-03-31, not '{text}'.") from error


def _number(value: Any, column: str) -> int | float:
    try:
        number = float(value)
    except (TypeError, ValueError) as error:
        raise PipelineError(f"'{value}' is not a number, so it cannot limit {column}.") from error
    if not math.isfinite(number):
        raise PipelineError(f"'{value}' cannot limit {column}.")
    return int(number) if number.is_integer() else number


def condition(lf: pl.LazyFrame, wanted: dict, known: dict[str, dict] | None = None) -> str | None:
    """A filter of a dashboard as a formula for this table, or None when nothing was chosen.

    `values` are names as the charts write them, so `yes`, `3` and `(blank)` work whatever the type is.
    `known` are the names for codes of this table: a name chosen in a chart filters by its code."""
    name = wanted["column"]
    dtype, plain = lf.collect_schema()[name], name.isidentifier() and not keyword.iskeyword(name)
    column = name if plain else f"col({json.dumps(name, ensure_ascii=False)})"
    if values := codes.codes_for((known or {}).get(name), wanted.get("values") or []):
        there = lf.select(pl.col(name).unique()).collect()[name]
        said = words(there).fill_null(charts.BLANK)
        found = there.filter(said.is_in([str(v) for v in values]))
        exact = [repr(v.isoformat() if hasattr(v, "isoformat") else v) for v in found.drop_nulls().sort()]
        one = len(exact) == 1
        parts = [f"{column} == {exact[0]}" if one else f"{column} in [{', '.join(exact)}]"] if exact else []
        parts += [f"is_missing({column})"] if found.null_count() else []
        return " or ".join(parts) or "False"
    low, high, parts = wanted.get("from"), wanted.get("to"), []
    if low is None and high is None:
        return None
    kind = _kind(dtype)
    if kind == LABEL:
        raise PipelineError(f"{name} holds labels, so a filter on it needs values, not from and to.")
    if kind == DATE:  # the whole of the last day belongs to the range
        parts += [f'{column} >= "{_day(low, name)}"'] if low is not None else []
        parts += [f'{column} < "{_day(high, name) + datetime.timedelta(days=1)}"'] if high is not None else []
    else:
        parts += [f"{column} >= {_number(low, name)}"] if low is not None else []
        parts += [f"{column} <= {_number(high, name)}"] if high is not None else []
    return " and ".join(parts)


def filter_values(store: Store, name: str, column: str, search: str) -> list[dict]:
    """Values of a label with this text in them, for a filter with more values than are listed: the most common 50."""
    for table in dict.fromkeys(c["table"] for c in _read(store, name)["charts"]):
        if table not in store.manifest()["tables"] or tables.unsure(store, table):
            continue
        lf = codes.named(tables.scoped_scan(store, table)[0], codes.codes_of(store, table), [column])
        if column in lf.collect_schema():
            lf = counted.enough(store, table, lf, [column])
            sizes = (
                lf.group_by(column).agg(n=pl.len()).sort(["n", column], descending=[True, False]).collect()
            )
            named = pl.DataFrame({"name": words(sizes[column]).fill_null(charts.BLANK), "rows": sizes["n"]})
            has = pl.col("name").str.to_lowercase().str.contains(search.strip().lower(), literal=True)
            return named.filter(has).head(MOST_TICKS).to_dicts()
    raise PipelineError(f"No chart here has the column {column}.", "column_missing")


def filter_said(wanted: dict) -> str:
    """A filter in words, for the line below a chart."""
    name, values, low, high = (wanted.get(k) for k in ("column", "values", "from", "to"))
    if values:
        return f"{name} is {' or '.join(values) if len(values) < 4 else f'one of {len(values)} values'}"
    if low is not None and high is not None:
        return f"{name} is {low} to {high}"
    return f"{name} is {low} or more" if high is None else f"{name} is {high} or less"


def _offer(store: Store, table: str, lf: pl.LazyFrame, column: str, known: dict[str, dict]) -> dict:
    """What can be chosen for a filter: the most common labels, or the lowest and the highest value."""
    dtype = lf.collect_schema()[column]
    kind, value = _kind(dtype), pl.col(column)
    if kind == NUMBER and dtype.is_integer():
        few = lf.select(value.unique().head(chartmaker.FEW_NUMBERS + 1).len()).collect().item()
        kind = LABEL if few <= chartmaker.FEW_NUMBERS else NUMBER
    if kind == LABEL:
        lf = counted.enough(store, table, lf, [column])
        sizes = (
            lf.group_by(column).agg(n=pl.len()).sort(["n", column], descending=[True, False], nulls_last=True)
        )
        found = sizes.collect()
        top = found.head(MOST_TICKS)
        if dtype.is_numeric() or dtype == pl.Boolean:
            top = top.sort(column, nulls_last=True)
        names = words(codes.named(top.lazy(), known, [column]).collect()[column]).fill_null(charts.BLANK)
        choices = [{"name": n, "rows": r} for n, r in zip(names, top["n"], strict=True)]
        return {"column": column, "kind": kind, "choices": choices, "more": max(0, found.height - MOST_TICKS)}
    if counted.least(store) is not None:  # the ends are the values of single rows
        return {"column": column, "kind": kind, "lowest": None, "highest": None}
    ends = lf.select(value.min().alias("a"), value.max().alias("b")).collect().row(0)
    low, high = (str(v)[:10] if kind == DATE and v is not None else v for v in ends)
    return {"column": column, "kind": kind, "lowest": low, "highest": high}


# ---- drawing one

_drawn: OrderedDict[str, dict] = OrderedDict()  # what was drawn last, by place, with the key of what it shows
_answers: OrderedDict[str, tuple[dict, float]] = OrderedDict()
_LOCK = threading.Lock()


def _remember(kept: OrderedDict, key: str, value: Any, most: int = 128) -> None:
    with _LOCK:
        kept[key] = value
        kept.move_to_end(key)
        while len(kept) > most:
            kept.popitem(last=False)


def _columns_of(settings: dict, schema: pl.Schema) -> tuple[list[str], list[str]]:
    """The columns that a chart needs, and those of them that the table does not have any more."""
    needs = [settings.get(k) for k in ("across", "up", "also", "colour", "panels")] + (
        settings.get("columns") or []
    )
    out = []
    for item in filter(None, needs):
        name, _, part = item.rpartition(":")
        out.append(name if item not in schema and part in {*explore.PERIODS, *explore.PARTS, "fit"} else item)
    return out, [c for c in dict.fromkeys(out) if c not in schema]


def _draw(
    store: Store, place: str, chart: dict, filters: list[dict], kinds: dict[str, str], again: bool
) -> dict:
    table, settings = chart["table"], chart["settings"]
    out = {k: chart[k] for k in ("id", "table", "settings", "width")}
    if table not in store.manifest()["tables"]:
        return out | {"gone": f"The table {table} is no longer in the project."}
    try:
        tables.wait_for_yes(store, table)
    except PipelineError as error:
        return out | {"empty": False, "problem": str(error)}
    lf, scope = tables.scoped_scan(store, table)
    schema = lf.collect_schema()
    _, missing = _columns_of(settings, schema)
    if missing:
        some = f"The column {missing[0]} is" if len(missing) == 1 else f"The columns {', '.join(missing)} are"
        return out | {"gone": f"{some} no longer in this table.", "missing": missing}
    if older := tables.outdated(store, table):
        out["behind"] = older
    parts, out["not_filtered"] = [settings["where"]] if settings.get("where") else [], []
    told = list(parts)
    for wanted in filters:
        if wanted["column"] in schema and _kind(schema[wanted["column"]]) == kinds[wanted["column"]]:
            parts.append(condition(lf, wanted, codes.codes_of(store, table)))
            told += [filter_said(wanted)] if parts[-1] else []
        elif len(wanted) > 1:
            out["not_filtered"].append(wanted["column"])
    parts = [p for p in parts if p]
    where = parts[0] if len(parts) == 1 else " and ".join(f"({p})" for p in parts) or None
    print_, steps = tables.fingerprint(store, table), len(store.table_entry(table)["steps"])
    split = store.manifest().get("active_split")
    whose = [counted.least(store), counted.people(store, table)] if counted.least(store) else None
    shown = [str(store.path), table, print_, split, settings, where, codes.codes_of(store, table), whose]
    if settings.get("kind") == "map":
        shown.append([b["added"] for b in borders.borders(store)])
    key = digest(shown, 24)
    out["rows_of"] = scope["total"]
    if whose:  # a kept answer was counted when it was made: the same rows for the same kind of reader
        counted.note(table, ["kept"])
    if key in _answers:
        answer, seconds = _answers[key]
    else:
        last = _drawn.get(place)
        if last and not again and last["seconds"] > SLOW and last["print"] != print_:
            changes = abs(steps - last["steps"])
            since = (
                f"{changes} change{'s' if changes > 1 else ''} to {table}" if changes else f"{table} changed"
            )
            return out | last["answer"] | {"before": f"Drawn before {since}."}
        start = time.perf_counter()
        try:
            answer = {"drawn": _drawing(store, table, settings | {"where": where})}
            noted = answer["drawn"]["result"]["scope"]
            noted["note"] = noted["note"].replace(f"where {where}", f"where {' and '.join(told)}")
        except PipelineError as error:
            words_ = "No rows match." if error.code == "empty" else str(error)
            answer = {"empty": error.code == "empty", "problem": words_}
        seconds = time.perf_counter() - start
        _remember(_answers, key, (answer, seconds))
    _remember(_drawn, place, {"answer": answer, "seconds": seconds, "print": print_, "steps": steps})
    if "drawn" in answer:
        rows = answer["drawn"]["result"]["scope"]["total"]
        out |= {"rows": rows, "very_few": rows < VERY_FEW}
    else:
        out["rows"] = 0
    return out | answer


def told(r: dict, rows: int = 20) -> dict:
    """The result of a chart to read: its sentence, its notes and its first numbers."""
    one: dict = {"sentence": r["sentence"]} if "sentence" in r else {}
    one["notes"] = [r["scope"]["note"], *([r["doubt"]] if r.get("doubt") else []), *r["notes"]]
    if "outlines" in r:
        one["numbers"] = [{k: p[k] for k in ("name", "value", "rows")} for p in r["places"][:rows]]
    elif isinstance(r.get("rows"), list) and r["rows"] and isinstance(r["rows"][0], dict):
        one["numbers"] = r["rows"][:rows]
    elif isinstance(r.get("groups"), list):
        keys = ("name", "rows", "low", "q1", "median", "q3", "mean", "high")
        one["numbers"] = [{k: g[k] for k in keys if k in g} for g in r["groups"][:rows]]
    if r.get("panels"):
        one["panels"] = [
            {"name": p["name"], "rows": p["rows"]}
            | ({"sentence": p["sentence"]} if p.get("sentence") else {})
            for p in r["panels"]
        ]
    return one


def in_words(shown: dict, rows: int = 20, how: bool = False) -> dict:
    """A dashboard to read without pictures: the sentence of each chart and its first numbers. `how` adds the settings,
    filters and the whole result behind each, for a check of what may be shown."""
    charts_ = []
    for c in shown["charts"]:
        one = {"table": c["table"], "sentence": c.get("problem") or c.get("gone"), "notes": []}
        if "drawn" in c:
            r = {
                k: v for k, v in c["drawn"]["result"].items() if k != "choices"
            }  # only for lists on the page
            one |= {"kind": c["drawn"]["title"]} | told(r, rows)
            if how:
                used = [f for f in shown["filters"] if f["column"] not in c.get("not_filtered", [])]
                one |= {
                    "draws": c["drawn"]["kind"],
                    "settings": c["drawn"].get("settings") or c["settings"],
                    "filtered": used,
                    "result": r,
                }
            one["notes"] += chartnotes.lost(c["settings"].get("notes") or [], r)
        one["notes"] += [c["before"]] if c.get("before") else []
        one["notes"] += [f"Not filtered by {', '.join(c['not_filtered'])}."] if c.get("not_filtered") else []
        one["notes"] += ["Very few rows, so these figures say little."] if c.get("very_few") else []
        if c.get("behind"):
            one["notes"].append(
                f"{c['table']} is out of date: {', '.join(c['behind'])} changed after it was made."
            )
        charts_.append(one)
    filters = [{k: f[k] for k in ("column", "values", "from", "to") if k in f} for f in shown["filters"]]
    return {"name": shown["name"], "filters": filters, "rows": shown["rows"], "charts": charts_}


def dashboard(
    store: Store, name: str, filters: list[dict] | None = None, *, again: list[str] | None = None
) -> dict:
    """Every chart of a dashboard, drawn from its table as it is now. `filters` replace the saved ones for this once.

    A filter acts on each chart whose table has its column; `not_filtered` of a chart names the others. Each chart
    gives the numbers it gives by itself with the same filter. `again` are ids of slow charts to draw after all.
    """
    held = _read(store, name)
    wanted = held["filters"] if filters is None else _checked_filters(filters)
    base = f"{store.path}|{_file(store, name).name}|{counted.least(store)}"
    known, offers = store.manifest()["tables"], []
    used = [t for t in dict.fromkeys(c["table"] for c in held["charts"]) if t in known]
    frames = {t: tables.scoped_scan(store, t)[0] for t in used}
    holder = {c: t for t, lf in reversed(frames.items()) for c in lf.collect_schema()}
    first = {c: lf for lf in reversed(frames.values()) for c in lf.collect_schema()}
    names = {
        c: e for t in reversed(used) for c, e in codes.codes_of(store, t).items() if first.get(c) is frames[t]
    }
    kinds = {
        c: _kind(lf.collect_schema()[c]) for c, lf in first.items()
    }  # a column of another type is not filtered
    with Threads(4) as pool:
        done = list(
            pool.map(
                lambda c: _draw(store, f"{base}|{c['id']}", c, wanted, kinds, c["id"] in (again or [])),
                held["charts"],
            )
        )
    for one in wanted:
        lf = first.get(one["column"])
        offer = (
            _offer(store, holder[one["column"]], lf, one["column"], names)
            if lf is not None
            else {"column": one["column"], "kind": None}
        )
        offers.append(offer | one)
    columns = dict.fromkeys(c for lf in frames.values() for c in lf.collect_schema() if c != ROW)
    drawn = [c for c in done if "rows" in c]
    rows = {
        c["table"]: f"{c['rows']:,} of {c['rows_of']:,} rows" for c in drawn if not c["settings"].get("where")
    }
    return {
        "name": held["name"],
        "revision": held["revision"],
        "filters": offers,
        "columns": list(columns),
        "rows": [f"{table}: {text}" if len(rows) > 1 else text for table, text in rows.items()],
        "charts": done,
    }
