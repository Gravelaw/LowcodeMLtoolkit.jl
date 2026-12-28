"""This month's file in the place of last month's, and everything that was made from it once more.

A table is the start of others: combinations, SQL tables, reshaped tables and copies, and of results in the report.
`look` says what is different in a new file and what hangs on the table. `again` renews it all. The new tables and
results are made ready beside the old ones (`draft.py`) and put in place with one change of `project.toml`, so a stop
before that leaves everything as it was. Runs are left alone unless they are asked for, because they take long.

A filter on a period, such as February, moves on only when it was the last one in the table. A line about each renewal
is in `renewals.jsonl`.
"""

from __future__ import annotations

import contextlib
import datetime
import json
import re
import shutil
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import polars as pl

from . import (
    chartmaker,
    combine,
    counted,
    dashboards,
    data,
    explore,
    renewal,
    report,
    reshape,
    several,
    sql,
    testlog,
    training,
    units,
)
from . import portable as core
from .draft import Draft
from .holds import facts
from .portable import ROW, PipelineError
from .project import ACTOR, Store, append_line, file_lock, held, now, read_json, read_lines
from .training import Progress, silent
from .words import listed, num, plural

FILE = "renewals.jsonl"
BUSY = "Tables of this project are being updated already. Wait until that is done, then try again."
# How an import can be told to read a file. What is not said again stays as it was the last time.
READING = ("sheet", "header_row", "separator", "encoding", "sql", "short_lines", "long_lines")
_PERIOD = re.compile(
    r"""^(?P<column>.+?) >= (?P<q>["'])(?P<start>[\d-]{10})(?P=q) and (?P=column) < (?P=q)(?P<end>[\d-]{10})(?P=q)$"""
)
_DAY = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
# A date or a part of one that a formula or a query names: '2026-02-01', '2026/02', month(day) = 2, 2 = month(day),
# monthname(day) = 'February', strftime(day, '%m') = '02', make_date(2026, 2, 1).
_PARTS = r"(?:year|isoyear|yearweek|quarter|month|monthname|week|weekofyear|dayofyear)"
_SIGN = r"(?:==?|!=|<>|<=?|>=?|\b(?:not\s+)?in\b|\bbetween\b|\bi?like\b)"
_OF = r"\((?:[^()]|\((?:[^()]|\([^()]*\))*\))*\)"
_PART = (
    rf"(?:\b{_PARTS}\s*{_OF}|\bextract\s*\(\s*'?{_PARTS}\b(?:[^()]|{_OF})*\)"
    rf"|\bdate_?part\s*\(\s*'{_PARTS}'(?:[^()]|{_OF})*\)"
    rf"|\bstrftime\s*\((?:[^()']|{_OF})*'[^']*%-?[YyGmbBjUWV][^']*'(?:[^()']|{_OF})*\))"
)
_ONE = r"(?:\d+|'(?!\d{4}-\d{2})[^']*')"  # a whole date in quotes is found by itself
_VALUE = rf"(?:\([^()]*\)|{_ONE}(?:\s+and\s+{_ONE})?)"
_FIXED = re.compile(
    rf"{_PART}\s*{_SIGN}\s*{_VALUE}|{_ONE}\s*{_SIGN}\s*{_PART}|\bmake_(?:date|timestamp)\s*\(\s*\d[\d\s,.]*\)"
    r"|\b\d{4}([-/])\d{2}(?:\1\d{2})?\b",
    re.IGNORECASE,
)
_MORE = 1.2  # a fifth more rows for each match are asked about. Months differ by less without a fault
NEW_COLUMNS = ("fold", "leave")


# ---- what hangs on a table


def _comes_from(store: Store, table: str) -> set[str]:
    source = data.table_meta(store, table)["source"]
    copied = {source["copied"]["table"]} if "copied" in source else set()
    return {*source.get("inputs", {}), *source.get("made_from", {}), *copied}


def kind_of(store: Store, table: str) -> str:
    meta = data.table_meta(store, table)
    if "combine" in meta["options"]:
        return "combination"
    if "reshape" in meta["options"]:
        return "reshaped table"
    if "copied" in meta["source"]:
        return "copy"
    if "inputs" in meta["source"]:
        return "SQL table"
    return "table of a run" if "made_from" in meta["source"] else "file"


def in_order(store: Store, table: str) -> list[str]:
    """The tables that were made from this one, also over others, each after those that it needs. A table that is not
    a file comes along itself, after the tables behind it that are out of date."""
    behind = {name: _comes_from(store, name) for name in store.manifest()["tables"]}
    wanted: set[str] = set()
    if behind[table]:
        wanted = {table, *_older(store, table, behind)}
    grown = True
    while grown:
        more = {n for n, made in behind.items() if made & {table, *wanted}} - wanted - {table}
        wanted, grown = wanted | more, bool(more)
    order: list[str] = []
    while rest := [n for n in behind if n in wanted and n not in order]:
        ready = [n for n in rest if not behind[n] & {*rest} - {n}]
        order += ready or rest  # tables that were made from each other in turn: any order is as good
    return order


def _older(store: Store, table: str, behind: dict[str, set[str]]) -> set[str]:
    """Tables behind this one that have changed sources themselves."""
    found: set[str] = set()
    for name in behind[table]:
        if name in behind and behind[name] and name not in found and data.outdated(store, name):
            found |= {name, *_older(store, name, behind)}
    return found


def _dates(text: Any) -> list[str]:
    """The dates and parts of dates that a formula or a query names, each once."""
    return list(dict.fromkeys(m[0] for m in _FIXED.finditer(text))) if isinstance(text, str) else []


def _said(store: Store, dates: list[str]) -> str:
    """The dates of a query, which an assistant does not get: somebody typed them."""
    return listed(dates) if counted.least(store) is None else "…"


def _dates_of(store: Store, table: str) -> list[str]:
    """What a table itself fixes to a date: in the filters and formulas of its steps, and in its SQL."""
    out = [
        f"{'keeps the rows where' if step['op'] == 'filter' else 'has a fixed date in'} {report.told(step['formula'], store)}"
        for step in store.table_entry(table)["steps"]
        if _dates(step.get("formula"))
    ]
    if kind_of(store, table) == "SQL table":
        found = _dates(data.table_meta(store, table)["options"]["sql"])
        out += [f"has a fixed date in its SQL: {_said(store, found)}"] if found else []
    return out


def _formulas(params: dict) -> dict[str, str]:
    return {
        k: params[k] for k in ("where", "before", "after") if isinstance(params.get(k), str) and params[k]
    }


def _results_of(store: Store, names: set[str]) -> list[dict]:
    """The results of the report about these tables, with their place."""
    return [
        {**f, "place": place}
        for place, f in enumerate(report.findings(store), 1)
        if names & {*(f.get("made") or {}), f.get("table")}
    ]


def _about_a_run(finding: dict) -> bool:
    action = (finding.get("request") or {}).get("action")
    return bool(finding.get("run")) or action in renewal._OF_RUNS


def _charts_on(store: Store, names: set[str]) -> list[dict]:
    """Saved charts and those of dashboards. They draw the table as it is, so there is nothing to renew but a filter."""
    out = [
        {"name": c["name"], "id": c["id"], "table": c["table"], "settings": c["settings"], "dashboard": None}
        for c in chartmaker.saved_charts(store)["charts"]
        if c["table"] in names
    ]
    for path in sorted((store.path / "dashboards").glob("*.json")):
        held_ = read_json(path)
        out += [
            {
                "name": held_["name"],
                "at": i,
                "table": c["table"],
                "settings": c["settings"],
                "dashboard": True,
            }
            for i, c in enumerate(held_["charts"])
            if c["table"] in names
        ]
    return out


def _runs_on(store: Store, names: set[str]) -> tuple[list[dict], int]:
    """The runs on the test rows that are set aside now, and how many others there are on these tables."""
    locked = {t: s for t, s in data.locks(store.manifest()).items() if t in names}
    every = [r for r in training.list_runs(store) if r["table"] in names]

    def present(run: dict) -> bool:
        if "spec" not in run or run["split"] != locked.get(run["table"]):
            return False
        # Groups and unusual rows need no test rows. Theirs are those that they were found in.
        return bool(run["split"]) or run["snapshot"] == store.table_entry(run["table"])["snapshot"]

    now_ = [r for r in every if present(r)]
    return now_, len(every) - len(now_)


def hanging(store: Store, table: str) -> dict:
    """Everything that was made from a table: tables, charts, results of the report and runs."""
    store.table_entry(table)  # says which tables there are
    tables = in_order(store, table)
    names = {table, *tables}
    runs, others = _runs_on(store, names)
    shown = []
    for f in _results_of(store, names):
        params = (f.get("request") or {}).get("params") or {}
        why = None if _about_a_run(f) else renewal.why_not(store, f)
        shown.append(
            {
                "place": f["place"],
                "id": f["id"],
                "title": f.get("title") or "Result",
                "run": _about_a_run(f),
                "stays": why,
                "fixed": [report.told(x, store) for x in _formulas(params).values() if _dates(x)]
                + ([_said(store, days)] if (days := _dates(params.get("sql"))) else []),
            }
        )
    charts = _charts_on(store, names)
    return {
        "tables": [
            {
                "table": t,
                "kind": kind_of(store, t),
                "from": sorted(_comes_from(store, t)),
                "fixed": _dates_of(store, t),
            }
            for t in tables
        ],
        "fixed": _dates_of(store, table),
        "charts": [c["name"] for c in charts if not c["dashboard"]],
        "dashboards": list(dict.fromkeys(c["name"] for c in charts if c["dashboard"])),
        "results": shown,
        "runs": [
            {"run": r["id"], "model": r["model"], "table": r["table"], "name": r.get("name")} for r in runs
        ],
        "other_runs": others,
        "test_rows": sorted(t for t in data.locks(store.manifest()) if t in names),
        "live": sorted(
            {v["model"] for v in _live(store) if v["run"] in {r["id"] for r in runs}},
        ),
    }


def _live(store: Store) -> list[dict]:
    from .registry import list_models

    return [
        {"model": m["name"], "run": v["run"]}
        for m in list_models(store)
        for v in m["versions"]
        if v["production"]
    ]


# ---- periods


def _period(formula: str) -> tuple[str, str, datetime.date] | None:
    """The column, the kind of period and its start, for a ready filter such as those of `explore.last_periods`."""
    if not (found := _PERIOD.match(formula.strip())):
        return None
    try:
        start, end = (datetime.date.fromisoformat(found[k]) for k in ("start", "end"))
    except ValueError:
        return None
    kinds = ("month", "quarter", "year")
    kind = next((k for k in kinds if start.day == 1 and explore._next(start, k) == end), None)
    kind = kind or ("week" if explore._next(start, "week") == end else None)
    return (_bare(found["column"]), kind, start) if kind else None


def _bare(column: str) -> str:
    """The name of a column that a formula writes in brackets or as col("…")."""
    return re.sub(r'^\[(.*)\]$|^col\("(.*)"\)$', lambda m: m[1] or m[2], column)


def _shifted(formula: str, was: datetime.date, now_: datetime.date) -> str:
    """The same formula for a period that begins as much later as `now_` is after `was`."""
    _, kind, start = _period(formula)  # type: ignore[misc]
    if kind == "week":
        first = start + (now_ - was)
    else:
        at = start.year * 12 + start.month - 1 + (now_.year - was.year) * 12 + now_.month - was.month
        first = datetime.date(at // 12, at % 12 + 1, 1)
    days = {str(start): str(first), str(explore._next(start, kind)): str(explore._next(first, kind))}
    return _DAY.sub(lambda m: days.get(m[0], m[0]), formula)


def _name(formula: str) -> str:
    _, kind, start = _period(formula)  # type: ignore[misc]
    return f"the week from {start}" if kind == "week" else explore.period_name(start, kind)


def _last(store: Store, table: str, formula: str) -> dict[str, datetime.date]:
    """The last period of this kind in the table, and the last one that is complete."""
    column, kind, asked = _period(formula)  # type: ignore[misc]
    if kind == "week":
        return _last_week(store, table, column, asked)
    with contextlib.suppress(PipelineError):
        every = explore.last_periods(store, table, column)[f"{kind}s"]
        starts = {p["formula"]: _period(p["formula"])[2] for p in every}  # type: ignore[index]
        whole = [starts[p["formula"]] for p in every if p["full"]]
        if every:
            last = starts[every[-1]["formula"]]
            return {"last": last, "last_full": whole[-1] if whole else last}
    return {}


def _last_week(store: Store, table: str, column: str, start: datetime.date) -> dict[str, datetime.date]:
    """The same for weeks that begin on the weekday of `start`. A week without its last two days is a whole one."""
    with contextlib.suppress(PipelineError):
        lf, _ = explore.filtered(store, table)
        if not (kind := lf.collect_schema().get(column)) or not kind.is_temporal():
            return {}
        until = lf.select(pl.col(column).cast(pl.Date).max()).collect().item()
        if until:
            last = until - datetime.timedelta(days=(until - start).days % 7)
            whole = last if (until - last).days >= 4 else last - datetime.timedelta(days=7)
            return {"last": last, "last_full": whole}
    return {}


def _is_last(store: Store, table: str | None, formula: str) -> bool:
    """Whether a filter asks for the last period of the table, so that nothing is left to say about it."""
    asked = _period(formula)
    return bool(table and asked and asked[2] in _last(store, table, formula).values())


def _moved(olds: list[Store], new: Store, table: str, formulas: dict[str, str]) -> dict[str, str]:
    """`moved_on` from the first of the old states in which a filter kept the last period."""
    return next((found for old in olds if (found := moved_on(old, new, table, formulas))), {})


def moved_on(old: Store, new: Store, table: str, formulas: dict[str, str]) -> dict[str, str]:
    """The filters that move with the new rows: those of the last period of the old table, and a period before it that
    it is compared with. A filter on any other period stays."""
    leading = formulas.get("after") or formulas.get("where")
    if not leading or not (asked := _period(leading)):
        return {}
    before, after = _last(old, table, leading), _last(new, table, leading)
    which = next((k for k in ("last_full", "last") if before.get(k) == asked[2]), None)
    if not which or which not in after or after[which] == asked[2]:
        return {}
    start = after[which]
    return {
        k: _shifted(f, asked[2], start)
        for k, f in formulas.items()
        if (own := _period(f)) and own[:2] == asked[:2]
    }


# ---- what came before


def _behind(store: Store, names: set[str]) -> set[str]:
    """Tables that got new rows while the results and filters made from them were left behind: by "Add data", or by a
    stop right after the new tables were put in place."""
    entries = store.manifest()["tables"]
    done = {t: s["after"]["snapshot"] for line in renewals(store)[::-1] for t, s in line["tables"].items()}
    return {
        t
        for t in names
        if entries[t].get("earlier")
        and done.get(t) != entries[t]["snapshot"]
        and (store.path / "data" / entries[t]["earlier"] / "meta.json").is_file()
        and not data.outdated(store, t)
    }


def _as_before(store: Store, behind: set[str]) -> Draft:
    """The project with the rows that these tables had before."""
    old = Draft(store)
    for table in behind:
        entry = old.now["tables"][table]
        entry["snapshot"] = entry["earlier"]
        data.unlock(old.now, table)  # only dates and columns are read
    return old


# ---- making the tables ready


def _plain(warning: str) -> str:
    """A warning without its numbers, which differ every month."""
    return re.sub(r"\d[\d,.]*", "0", warning)


def _times(found: dict) -> list[float]:
    """How often each table that was added repeats a row that it matches, on average."""
    return [link["times"] if link.get("repeated") else 1.0 for link in found.get("links") or []]


def _repeats(warnings: list[str]) -> list[str]:
    return [w for w in warnings if w.startswith("Rows of ") and " are repeated: " in w]


def _grown(before: dict, now_: dict) -> tuple[list[str], bool]:
    """Where rows are repeated more often than before, in words, and whether that is clearly more for any table."""
    was, is_ = _times(before), _times(now_)
    if len(was) != len(is_):
        return [], False
    more = [(a, b) for a, b in zip(was, is_, strict=True) if b > a * (1 + 1e-9)]
    said = []
    for a, b in more:
        digits = next((d for d in (3, 4, 6) if num(a, d) != num(b, d)), 9)
        said.append(
            f"{num(b, digits)} rows per match now, {num(a, digits)} before: totals of the first table count these "
            "rows more than once."
        )
    return said, any(b > _MORE * a for a, b in more)


def _news(found: dict, before: Callable[[], dict]) -> list[str]:
    """The warnings about a table that it did not have with the rows from before."""
    if not found["warnings"]:
        return []
    known: set[str] = set()
    with contextlib.suppress(PipelineError):
        known = {_plain(w) for w in before()["warnings"]}
    return [w for w in found["warnings"] if _plain(w) not in known]


def _renew(draft: Draft, old: Store, table: str, fits: dict, answers: dict, progress: Progress) -> list[str]:
    """Make a table again under its own name, from the tables as they are in the draft. Returns the warnings that are
    new. Stops with a question where the new rows change what one row of the table is."""
    meta, seen = data.table_meta(draft, table), []
    kind = kind_of(draft, table)
    if kind == "combination":
        recipe = {k: v for k, v in (combine.saved(draft, table) or {}).items() if k != "named"}
        combine.save(draft, table, progress, **fits, tell=seen.append, **recipe)
        was = {k: v for k, v in (combine.saved(old, table) or {}).items() if k != "named"}
        before: dict = {}
        with contextlib.suppress(PipelineError):
            before = combine.check(old, **was)
        news = _news(seen[0], lambda: before)
        begun = _repeats(news)
        grown, clearly = _grown(before, seen[0])
        if (begun or clearly) and not answers["accept_repeats"]:
            words = _repeats(seen[0]["warnings"]) + grown
            if begun:
                words.append("With the rows from before, none was repeated.")
            raise PipelineError(
                f"{' '.join(words)} If this is right, say so with accept_repeats. Otherwise take the repeated rows "
                "out of the file.",
                "repeats",
            )
        news += grown
        return news
    elif kind == "reshaped table":
        recipe = reshape.saved(draft, table) or {}
        if isinstance(recipe.get("families"), dict):
            before = {*data.table_types(old, recipe["table"])}
            now_ = list(data.table_types(draft, recipe["table"]))
            if new := reshape.new_in_families(recipe["families"], before, now_):
                recipe["families"] = _with_new(recipe["families"], new, answers["new_columns"])
        reshape.save(draft, table, progress=progress, **fits, tell=seen.append, **recipe)
        return _news(seen[0], lambda: reshape.check(old, **(reshape.saved(old, table) or {})))
    elif kind == "SQL table":
        sql.save_query(draft, meta["options"]["sql"], table, **fits)
    else:
        data.copy_again(draft, table, progress, **fits)
    return []


def _with_new(families: dict, new: dict[str, list[str]], answer: str | None) -> dict:
    names = listed([c for columns in new.values() for c in columns])
    if answer is None:
        raise PipelineError(
            f"The file has {names}, which was not there before and has a name like the columns that became rows: "
            f"{listed(new)}. Should it become rows too, or stay a column? Say it with new_columns: fold or leave.",
            "new_columns",
        )
    return families if answer == "leave" else {n: [*c, *new.get(n, [])] for n, c in families.items()}


def _move_filters(draft: Draft, olds: list[Store], table: str) -> tuple[list[dict], list[str]]:
    """Let a filter among the fixes of a table move on, when it kept the last period."""
    steps, moved, fixed = draft.table_entry(table)["steps"], [], []
    new = list(steps)
    for i, step in enumerate(steps):
        if not _dates(step.get("formula")):
            continue
        if step["op"] != "filter":
            fixed.append(
                f"The fix of {table} has a fixed date in its formula: {report.told(step['formula'], draft)}"
            )
            continue
        *then, today = [Draft(one) for one in (*olds, draft)]
        for one in (*then, today):
            one.now["tables"][table]["steps"] = new[:i] if one is today else steps[:i]
            data.unlock(one.now, table)  # only the dates are read, to find the last one
        formula = _moved(then, today, table, {"where": step["formula"]}).get("where")
        if formula:
            new[i] = {**step, "formula": formula}
            moved.append(
                {"what": f"The fix of {table}", "was": _name(step["formula"]), "now": _name(formula)}
            )
        elif not _is_last(today, table, step["formula"]):
            fixed.append(f"The fix of {table} keeps the rows where {report.told(step['formula'], draft)}")
    if moved:
        data.set_steps(draft, table, new)
    return moved, fixed


def _set_aside_again(draft: Draft, table: str, split_id: str) -> str | None:
    """New test rows with the settings of the old ones, so that the results of the new table do not show them either.
    Gives what is different now."""
    old = read_json(draft.path / "splits" / split_id / "split.json")
    try:
        return training.repeat_split(draft, table, old)[1]
    except PipelineError as error:
        raise PipelineError(
            f"Test rows of {table} were set aside, and that does not work with the new rows. {error} Nothing was changed.",
            error.code,
            error.details,
        ) from error


def _why_it_failed(table: str, error: PipelineError) -> PipelineError:
    return PipelineError(
        f"{table} could not be made again. {error} Nothing was changed.", error.code, error.details
    )


@contextlib.contextmanager
def _beside(store: Store) -> Iterator[Draft]:
    """A draft whose files go away again when it is not put in place."""
    there = {f: {p.name for p in (store.path / f).glob("*")} for f in ("data", "splits")}
    draft, splits = Draft(store), set()
    draft.splits = splits  # test rows that were set aside on the way
    try:
        yield draft
    finally:
        with file_lock(store.path / ".lock"):
            manifest = store.manifest()
            used = {
                "data": {e["snapshot"] for e in manifest["tables"].values()},
                "splits": {*data.locks(manifest).values()},
            }
            mine = {"data": draft.made, "splits": {*data.locks(draft.now).values(), *splits}}
            for folder, names in mine.items():
                for name in names - there[folder] - used[folder]:
                    shutil.rmtree(store.path / folder / name, ignore_errors=True)


def _reading(store: Store, table: str, options: dict) -> dict:
    if unknown := {*options} - {*READING}:
        raise PipelineError(f"Unknown setting for reading a file: {', '.join(sorted(unknown))}.", "usage")
    before = {k: v for k, v in data.table_meta(store, table)["options"].items() if k in READING}
    return before | {k: v for k, v in options.items() if v is not None}


def _read(draft: Draft, table: str, file: str | Path, options: dict, fits: dict, progress: Progress) -> dict:
    kind = kind_of(draft, table)
    if kind != "file":
        origins = sorted(_comes_from(draft, table) & draft.now["tables"].keys())
        raise PipelineError(
            f"{table} was not read from a file, it is a {kind}. Give the new file to the table it was made from: "
            f"{listed(origins) or 'it is no longer in the project'}.",
            "not_a_file",
        )
    return data.import_table(draft, file, table, **_reading(draft, table, options), **fits, progress=progress)


def look(
    store: Store,
    table: str,
    file: str | Path | None = None,
    options: dict | None = None,
    accept_blanks: bool | list[str] = False,
    own_types: bool | list[str] = False,
    progress: Progress = silent,
) -> dict:
    """What is different in a new file for a table, and what hangs on the table. Without a file, only what hangs on
    it. Nothing is changed."""
    store.table_entry(table)
    if file is None:
        if options:
            raise PipelineError("Settings for reading a file need a file.", "usage")
        return {"table": table, "file": None, "hangs": hanging(store, table)}
    fits = {"accept_blanks": accept_blanks, "own_types": own_types}
    was = data.table_meta(store, table)
    with _beside(store) as draft:
        new = _read(draft, table, file, options or {}, fits, progress)
        units, says = _other_units(store, draft, table), new["compared"]["says"]
        if counted.least(store) is not None:
            units, says = _of_enough_people(store, draft, table, units, says)
    return {
        "table": table,
        "file": Path(file).name,
        "same_file": new["source"]["sha256"] == was["source"]["sha256"],
        "before": {"file": was["source"]["name"], "rows": was["rows"]},
        "rows": new["rows"],
        "says": says,
        "units": units,
        "missing": new["compared"]["missing"],
        "new": new["compared"]["new"],
        "fits": {k: v for k, v in fits.items() if v},
        "hangs": hanging(store, table),
    }


def _of_enough_people(
    old: Store, new: Store, table: str, units: list[str], says: list[str]
) -> tuple[list[str], list[str]]:
    """What may be said to an assistant about a file that is not in the project yet: nothing if a few people are in it,
    or nobody can tell, and no label that only a few of them share."""
    lf, _ = data.scoped_scan(new, table)
    lost = counted.who(old, table) - {*lf.collect_schema()}
    if lost or not counted.is_enough(new, table, lf):
        return [], []
    texts = [c for c, kind in lf.collect_schema().items() if kind in (pl.String, pl.Categorical, pl.Boolean)]
    few = {str(v) for found in counted.rare(new, table, lf, texts).values() for v in found}
    few |= {
        str(v) for c in counted.who(new, table) & {*texts} for v in lf.select(pl.col(c).unique()).collect()[c]
    }
    return units, [
        s for s in says if not any(re.search(rf"(?<!\w){re.escape(v)}(?!\w)", s) for v in few if v)
    ]


def _other_units(old: Store, new: Store, table: str) -> list[str]:
    """Columns whose usual number is ten times as large or small as before, such as cents in place of euros."""
    middles = []
    for store in (old, new):
        lf = data.scoped_scan(store, table)[0]
        numbers_ = [c for c, kind in lf.collect_schema().items() if kind.is_numeric() and c != ROW]
        found = lf.select(pl.col(numbers_).cast(pl.Float64).abs().median()).collect(engine="streaming")
        middles.append(found.row(0, named=True) if numbers_ else {})
    roles, said = old.table_entry(table)["roles"], []
    for column, was in middles[0].items():
        now_ = middles[1].get(column)
        if not was or not now_ or roles.get(column) == "id" or 0.1 < now_ / was < 10:
            continue
        often = now_ / was if now_ > was else was / now_
        said.append(
            f"The usual {column} is {num(now_)}, before {num(was)}: about {num(float(f'{often:.2g}'))} times as "
            f"{'large' if now_ > was else 'small'}. Is it in the same unit?"
        )
    return said


# ---- results


def _renew_result(
    draft: Draft, olds: list[Store], finding: dict, progress: Progress
) -> tuple[dict, list[dict], list[str]]:
    """The result for its question on the new rows, with the filters that moved and those that stayed."""
    asked = finding["request"]
    params, title = dict(asked["params"]), finding.get("title") or "Result"
    formulas = _formulas(params)
    new = _moved(olds, draft, params["table"], formulas) if params.get("table") else {}
    moved = [
        {"what": title, "was": _name(formulas[k]), "now": _name(f)}
        for k, f in new.items()
        if formulas[k] != f
    ]
    fixed = [
        f"{title} keeps the rows where {report.told(f, draft)}"
        for k, f in formulas.items()
        if k not in new and _dates(f) and not _is_last(draft, params.get("table"), f)
    ]
    if finding.get("query") and (days := _dates(asked["params"].get("sql"))):
        fixed.append(f"{title} has a fixed date in its SQL: {_said(draft, days)}")
    now_title = title
    for k, f in new.items():
        now_title = now_title.replace(formulas[k], f).replace(_name(formulas[k]), f"\0{k}\0")
    for k, f in new.items():
        now_title = now_title.replace(f"\0{k}\0", _name(f))
    pattern = {**finding, "title": now_title, "request": {**asked, "params": {**params, **new}}}
    made = renewal.ask(draft, pattern, progress)
    if found := facts(draft, made):
        made["facts"] = found
    made = units.mark(draft, made)
    made |= {"created": now(), "made": report.made_from(draft, made)}
    if now_title != title:
        made["own"] = ["title"]
    return made, moved, fixed


def _results(
    draft: Draft, store: Store, olds: list[Store], names: set[str], runs: bool, progress: Progress
) -> dict:
    """Every result of the report about these tables that can be asked again, worked out on the draft."""
    fresh, lines, left, moved, fixed, of_runs = {}, [], [], [], [], []
    known = _results_of(store, names)
    for i, finding in enumerate(known):
        place, title = finding.pop("place"), finding.get("title") or "Result"
        if _about_a_run(finding):
            of_runs.append(finding["id"])
            if not runs:
                left.append(
                    {"title": title, "place": place, "why": "It is about a run, and runs were not renewed."}
                )
            continue
        if not report.changed(draft, finding):
            continue
        if why := renewal.why_not(draft, finding):
            left.append({"title": title, "place": place, "why": why})
            continue
        progress(f"Result {i + 1} of {len(known)}: {title}", i / len(known))
        try:
            new, went, stayed = _renew_result(draft, olds, finding, progress)
        except PipelineError as error:
            left.append({"title": title, "place": place, "why": str(error)})
            continue
        placed, found = renewal.in_place({**finding, "next": new})
        fresh[finding["id"]] = placed
        lines.append(
            {k: found[k] for k in ("title", "text", "was", "notes", "changed")}
            | {"title": placed.get("title") or title, "place": place, "id": finding["id"]}
            | {"lines": found["shown"] + found["folded"]}
        )
        moved += went
        fixed += stayed
    return {
        "fresh": fresh,
        "results": lines,
        "left": left,
        "moved": moved,
        "fixed": fixed,
        "of_runs": of_runs,
    }


def _chart_filters(
    draft: Draft, store: Store, olds: list[Store], names: set[str]
) -> tuple[list[dict], list[dict], list[str]]:
    """Saved charts whose filter was the last period."""
    changes, moved, fixed = [], [], []
    for chart in _charts_on(store, names):
        formulas = _formulas(chart["settings"])
        new = _moved(olds, draft, chart["table"], formulas)
        what = f"The dashboard {chart['name']}" if chart["dashboard"] else f"The chart {chart['name']}"
        if new:
            changes.append({**chart, "new": new})
            moved.append({"what": what, "was": _name(formulas["where"]), "now": _name(new["where"])})
        fixed += [
            f"{what} keeps the rows where {report.told(f, draft)}"
            for k, f in formulas.items()
            if k not in new and _dates(f) and not _is_last(draft, chart["table"], f)
        ]
    return changes, moved, fixed


def _change_charts(store: Store, changes: list[dict]) -> None:
    saved = {c["id"]: c["new"] for c in changes if not c["dashboard"]}
    if saved:

        def change(items: list[dict]) -> list[dict]:
            return [
                c | {"settings": c["settings"] | saved[c["id"]]} if c["id"] in saved else c for c in items
            ]

        chartmaker._change(store, None, change)
    for name in dict.fromkeys(c["name"] for c in changes if c["dashboard"]):
        mine = {c["at"]: c for c in changes if c["dashboard"] and c["name"] == name}

        def follow(held_: dict, mine: dict = mine) -> dict:
            charts = [
                c | {"settings": c["settings"] | mine[i]["new"]}
                if i in mine and c["settings"] == mine[i]["settings"]
                else c
                for i, c in enumerate(held_["charts"])
            ]
            return held_ | {"charts": charts}

        dashboards._change(store, name, follow)


def _write_results(
    store: Store, found: dict, same_report: bool, title: str | None, file: str, runs: bool
) -> dict | None:
    """Put the new results in the report, or in a new one beside it."""
    fresh = found["fresh"]
    if not fresh and not (runs and found["of_runs"]):
        return None
    if same_report:
        for key, new in fresh.items():

            def swap(finding: dict, new: dict = new) -> None:
                finding.clear()
                finding.update(new)

            with contextlib.suppress(PipelineError):  # it was removed from the report meanwhile
                report.change_one(store, key, swap)
        return None
    if title is None:
        title = several.free_title(store, f"{several._title(store, report.words(store))}, {file}")
    old = {f["id"]: f for f in report.findings(store)}
    made = several.copy(store, title)
    # A result of a run gets its own entry here, so that the report from before keeps the old run.
    later = {k: old[k] for k in found["of_runs"] if runs and k in old}
    ids = several.with_new(store, made["id"], {**{k: v for k, v in fresh.items() if k in old}, **later})
    for line in found["results"]:
        line["id"] = ids.get(line["id"], line["id"])
    found["of_runs"] = [ids.get(k, k) for k in found["of_runs"]]
    return {"id": made["id"], "title": made["title"]}


# ---- runs


def _train(store: Store, wanted: list[dict], progress: Progress) -> tuple[list[dict], list[dict]]:
    made, failed = [], []
    for i, run in enumerate(wanted):

        def say(stage: str, share: float | None = None, i: int = i) -> None:
            progress(
                f"Run {i + 1} of {len(wanted)}: {stage}", None if share is None else (i + share) / len(wanted)
            )

        try:
            lock = data.locks(store.manifest()).get(run["table"])
            split = None if run["task"] in core.PATTERN_TASKS else training.get_split(store, lock)
            new = renewal.training_again(store, run, say, split)
            made.append(
                {"run": new, "like": run["id"], "model": run["model"], "table": run["table"]}
                | {"note": _other_time(run, training.get_run(store, new))}
            )
        except PipelineError as error:
            failed.append({"run": run["id"], "why": str(error)})
    return made, failed


def _other_time(old: dict, new: dict) -> str | None:
    """Nobody chose the time that the chances of a survival model are about, and with other rows it is another one."""
    if not core.is_survival(old["spec"]):
        return None
    was, now_ = (r["spec"]["times"][0] for r in (old, new))
    if was == now_:
        return None
    return (
        f"Run {new['id']} says how likely it is within {num(now_)}, and run {old['id']} within {num(was)}. The time "
        "was found from the rows, because nobody chose one."
    )


def _renew_of_runs(store: Store, found: dict, where: dict | None, progress: Progress) -> None:
    """The results about runs, on the runs that were trained just now."""
    key = where["id"] if where else (report.open_one(report.book(store)) or "first")
    with report.using(store, key):
        places = {f["id"]: i for i, f in enumerate(report.findings(store), 1)}
        for one in found["of_runs"]:
            if one not in places:
                continue
            finding = renewal._find(store, one)
            title = finding.get("title") or "Result"
            try:
                if reason := renewal.why_not(store, finding):
                    raise PipelineError(reason, "no_update")
                renewal.prepare(store, one, progress)
                done = renewal.take(store, one)
            except PipelineError as error:
                found["left"].append({"title": title, "place": places[one], "why": str(error)})
                continue
            found["results"].append(
                {k: done[k] for k in ("title", "text", "was", "notes", "changed")}
                | {"place": places[one], "id": one, "lines": done["shown"] + done["folded"]}
            )


# ---- all of it


def _state(store: Store, table: str) -> dict:
    meta = data.table_meta(store, table)
    log = data.step_log(store, table)
    rows = log[-1]["after"] if log else meta["rows"]
    return {
        "print": data.fingerprint(store, table),
        "snapshot": meta["id"],
        "rows": rows,
        "columns": len(data.table_types(store, table)),
    }


def _holding_back(old: Store, new: Store, names: set[str]) -> dict[str, dict]:
    """The other tables of the project that hold back other rows now than before, with the rows that they showed."""
    out = {}
    for name in old.manifest()["tables"].keys() - names:
        if _held(old, name) != _held(new, name):
            out[name] = {
                "rows_before": data.scoped_file(old, name)[2]["total"],
                "asks": sorted({*data.unsure(new, name)} - {*data.unsure(old, name)}),
            }
    return out


def _held(store: Store, table: str) -> tuple:
    lock = data.lock_of(store, table)
    return lock and data.locked_name(store, table, lock), data.unsure(store, table)


def _said_of(store: Store, name: str, was: dict, of: list[str]) -> dict:
    """What a table that was not made again shows now, and which results of the report are older than that."""
    rows, whose = data.scoped_file(store, name)[2]["total"], listed(of)
    says = []
    if rows != was["rows_before"]:
        says.append(
            f"It shows {num(rows)} rows now, before {num(was['rows_before'])}, because rows of it are test rows of "
            f"{whose} {'now' if rows < was['rows_before'] else 'no longer'}."
        )
    else:
        says.append(f"Other rows of it are held back now, because {whose} has new test rows.")
    if was["asks"]:
        says.append(
            f"It can show test rows of {listed(was['asks'])}. Its overview asks whether that is fine."
        )
    older = [
        f.get("title") or "Result"
        for f in report.findings(store)
        if name in (f.get("made") or {}) and not f.get("run") and report.changed(store, f)
    ]
    if older:
        says.append(f"The report still has the numbers from before in {listed(older)}.")
    return {
        "table": name,
        "rows": rows,
        "rows_before": was["rows_before"],
        "results": older,
        "says": " ".join(says),
    }


def again(
    store: Store,
    table: str,
    file: str | Path | None = None,
    options: dict | None = None,
    accept_blanks: bool | list[str] = False,
    own_types: bool | list[str] = False,
    runs: bool | list[str] = False,
    results_too: bool = True,
    same_report: bool = False,
    title: str | None = None,
    accept_repeats: bool = False,
    new_columns: str | None = None,
    progress: Progress = silent,
) -> dict:
    """Put a new file in the place of the one of a table, and make everything again that was made from it. Without a
    file, only what hangs on the table is made again, from the rows as they are.

    `options` are those of an import, and what is not said stays as it was the last time. `runs` also trains the models
    again, all on the present test rows or those named. Results go into a new report with this `title`, or replace the
    old ones with `same_report`.

    Two things are asked, by a refusal that changes nothing: whether a combination may repeat rows that it did not
    repeat before (`accept_repeats`), and whether a new numbered column, such as visit_4, becomes rows like the others
    (`new_columns`: "fold" or "leave")."""
    if new_columns not in (None, *NEW_COLUMNS):
        raise PipelineError(f"new_columns must be one of: {', '.join(NEW_COLUMNS)}.", "usage")
    store.table_entry(table)
    if file is None and options:
        raise PipelineError("Settings for reading a file need a file.", "usage")
    with held(store.path / ".pipeline.lock", BUSY):
        return _again(
            store,
            table,
            file,
            options or {},
            {"accept_blanks": accept_blanks, "own_types": own_types},
            {"accept_repeats": accept_repeats, "new_columns": new_columns},
            runs,
            results_too,
            same_report,
            title,
            progress,
        )


def _again(
    store: Store,
    table: str,
    file: str | Path | None,
    options: dict,
    fits: dict,
    answers: dict,
    runs: bool | list[str],
    results_too: bool,
    same_report: bool,
    title: str | None,
    progress: Progress,
) -> dict:
    order = in_order(store, table)
    names = {table, *order}
    wanted = _wanted_runs(store, names, runs)
    before = {t: _state(store, t) for t in names}
    behind = _behind(store, names)
    past = _as_before(store, behind) if behind else store
    olds = [store, past] if behind else [store]
    said: dict[str, list[str]] = {}
    kept, moved, fixed = [], [], []
    if title is not None and not same_report:
        _free(store, title)
    with _beside(store) as draft, testlog.tests_waiting() as tests:
        locked = data.locks(draft.start)
        active = draft.start.get("active_split", {}).get("table")

        def finish(name: str, news: list[str] | None = None) -> None:
            went, stayed = _move_filters(draft, olds, name)
            moved.extend(went)
            fixed.extend(stayed)
            if kind_of(draft, name) == "SQL table" and (
                dates := _dates(data.table_meta(draft, name)["options"]["sql"])
            ):
                fixed.append(f"{name} has a fixed date in its SQL: {listed(dates)}")
            said[name] = [*data.table_meta(draft, name).get("compared", {}).get("says", []), *(news or [])]
            apart = data.table_meta(draft, name)["source"].get("without")
            if apart and not data.table_meta(store, name)["source"].get("without"):
                said[name].append(
                    f"It is made without the {listed(apart)} now, so its totals leave them out. Before, it held all rows."
                )
            if name in locked and data.locks(draft.now).get(name) != locked[name]:
                progress(f"Setting test rows of {name} aside", None)
                if other := _set_aside_again(draft, name, locked[name]):
                    said[name].append(other)
                draft.splits.add(data.locks(draft.now)[name])

        if file is not None:
            notes = _read(draft, table, file, options, fits, progress)["notes"]
            hidden = [n for n in notes if n.startswith((data.CHANGED, data.locked.NOT_FOUND))]
            finish(table, [*hidden, *_other_units(store, draft, table)])
        elif table in behind and table not in order:
            finish(table)
        # Which columns the person accepts was said for the file. A table made from it has names of its own.
        wide = {k: bool(v) for k, v in fits.items()}
        for i, name in enumerate(order):
            if kind_of(draft, name) in ("table of a run", "file"):
                kept.append({"table": name, "why": "It was made from a run. Make it again from the new run."})
                continue
            progress(f"Table {i + 1} of {len(order)}: {name}", i / len(order))
            if gone := sorted(_comes_from(draft, name) - draft.now["tables"].keys()):
                kept.append(
                    {"table": name, "why": f"It was made from {listed(gone)}, which is no longer there."}
                )
                continue
            if kind_of(draft, name) == "SQL table" and not data.outdated(draft, name):
                continue  # the same query may give its rows in another order, which would look like a change
            try:
                news = _renew(draft, past, name, wide, answers, progress)
            except PipelineError as error:
                raise _why_it_failed(name, error) from error
            finish(name, news)
        if active and data.locks(draft.now).get(active):
            draft.now["active_split"] = {"id": data.locks(draft.now)[active], "table": active}
        changed = [t for t in (table, *order) if draft.now["tables"][t] != draft.start["tables"][t]]
        found = {"fresh": {}, "results": [], "left": [], "moved": [], "fixed": [], "of_runs": []}
        charts: list[dict] = []
        if results_too:
            found = _results(draft, store, olds, names, bool(wanted) and bool(changed), progress)
        if changed or behind:
            charts, went, stayed = _chart_filters(draft, store, olds, names)
            moved += went
            fixed += stayed
        after = {t: _state(draft, t) for t in names}

        def locks(manifest: dict) -> None:
            for name in changed:
                data.unlock(manifest, name)
                if split := data.locks(draft.now).get(name):
                    manifest.setdefault("locks", {})[name] = split
            for name, new in draft.now["tables"].items():  # the new test rows can be in other tables too
                old, here = draft.start["tables"].get(name), manifest["tables"].get(name)
                if name not in changed and here and here == old and new.get("locked") != old.get("locked"):
                    here.pop("locked", None)
                    here |= {"locked": new["locked"]} if new.get("locked") else {}
            if active in changed and draft.now.get("active_split", {}).get("table") == active:
                manifest["active_split"] = draft.now["active_split"]

        beside = _holding_back(store, draft, names) if changed else {}
        progress("Putting the new tables in place", None)
        if changed:
            draft.place(store, changed, locks, again=table)
    # From here on the new tables are in place. What follows says so in the report, and trains.
    testlog.log_waiting(store, tests)
    _change_charts(store, charts)
    name = Path(file).stem if file is not None else datetime.date.today().isoformat()
    where = _write_results(store, found, same_report, title, name, bool(wanted) and bool(changed))
    trained, failed = _train(store, wanted, progress) if wanted and changed else ([], [])
    if trained:
        _renew_of_runs(store, found, where, progress)
    line = {
        "time": now(),
        "table": table,
        "file": Path(file).name if file is not None else None,
        "sha256": data.table_meta(store, table)["source"]["sha256"],
        "tables": {t: {"before": before[t], "after": after[t]} for t in (table, *order)},
        "results": [{k: r[k] for k in ("title", "lines")} for r in found["results"]],
        "report": where,
        "runs": trained,
    }
    if actor := ACTOR.get():
        line["by"] = actor
    with file_lock(store.path / ".renewals.lock"):
        append_line(store.path / FILE, line)
    out = {
        "table": table,
        "file": line["file"],
        "same": not changed,
        "tables": [
            {
                "table": t,
                "kind": kind_of(store, t),
                "rows": after[t]["rows"],
                "rows_before": before[t]["rows"],
                "changed": t in changed,
                "says": said.get(t, []),
            }
            for t in (table, *order)
            if t not in {k["table"] for k in kept}
        ],
        "kept": kept,
        "results": sorted(found["results"], key=lambda r: r["place"]),
        "left": sorted(found["left"], key=lambda r: r["place"]),
        "moved": moved + found["moved"],
        "fixed": list(dict.fromkeys(fixed + found["fixed"])),
        "report": where,
        "same_report": same_report,
        "test_rows": sorted(t for t in locked if t in changed),
        "beside": [
            _said_of(store, t, was, sorted(k for k in locked if k in changed))
            for t, was in sorted(beside.items())
        ],
        "runs": trained,
        "runs_failed": failed,
    }
    out["words"] = in_words(out)
    store.audit(
        "made again from a new file" if file is not None else "made again",
        table=table,
        file=line["file"],
        tables=len(changed),
        results=len(found["results"]),
        runs=len(trained),
    )
    return out


def _free(store: Store, title: str) -> None:
    if title.strip().lower() in {one["title"].lower() for one in several.reports(store)}:
        raise PipelineError(f"There is a report “{title}” already. Choose another title.", "exists")


def _wanted_runs(store: Store, names: set[str], runs: bool | list[str]) -> list[dict]:
    if not runs:
        return []
    known, _ = _runs_on(store, names)
    if runs is True:
        return known
    by_id = {r["id"]: r for r in known}
    runs = [str(r).zfill(4) for r in runs]
    if missing := [r for r in runs if r not in by_id]:
        raise PipelineError(
            f"Run {missing[0]} does not rest on the present test rows of these tables. There are: "
            f"{listed(by_id) or 'none'}.",
            "not_found",
        )
    return [by_id[r] for r in dict.fromkeys(runs)]


def in_words(out: dict) -> str:
    """What was done, in two or three sentences."""
    first = out["tables"][0]
    if out["same"] and not out["results"] and not out["moved"]:
        what = (
            "This is the file from before, so no number changed."
            if out["file"]
            else "Everything was up to date."
        )
        return what
    said = []
    if out["same"]:
        said.append("The tables had these rows already.")
    elif out["file"]:
        said.append(f"{out['table']} has {num(first['rows'])} rows now, before {num(first['rows_before'])}.")
    more = [
        t["table"] for t in out["tables"] if t["changed"] and (t["table"] != out["table"] or not out["file"])
    ]
    if more:
        said.append(f"Made again: {listed(more)}.")
    if out["results"]:
        news = sum(bool(r["changed"]) for r in out["results"])
        where = f"the report “{out['report']['title']}”" if out["report"] else "the report"
        said.append(
            f"{plural(len(out['results']), 'result')} worked out again in {where}, {news} with other numbers."
        )
    if out["beside"]:
        said.append(
            f"{listed([t['table'] for t in out['beside']])} {'was' if len(out['beside']) == 1 else 'were'} not made "
            "again, but other rows are held back there now."
        )
    if out["left"]:
        said.append(
            f"{plural(len(out['left']), 'result')} of the report could not be renewed and stay as they were."
        )
    if out["runs"]:
        said.append(
            f"{plural(len(out['runs']), 'model')} trained again. Their scores and those of the old runs come from "
            "different test rows, so they are not ranked together."
        )
    return " ".join(said)


def renewals(store: Store, table: str | None = None) -> list[dict]:
    """The renewals so far, the latest first."""
    out = []
    for text in read_lines(store.path / FILE):
        with contextlib.suppress(ValueError):
            line = json.loads(text)
            if table is None or line["table"] == table or table in line["tables"]:
                out.append(line)
    return out[::-1]
