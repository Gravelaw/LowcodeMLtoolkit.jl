"""Pipelines: a name for all that leads to a finished table, run again as a whole, and switched only when all is well.

A project already keeps how each table was made. A pipeline copies its sources once more, checks them, makes the tables
behind the finished one again in their order, checks those, and then names all new tables in one change of
`project.toml`. That change is the switch: before it nobody sees anything new, and after a stop at any moment all tables
are the old ones or all are the new ones.

pipelines/<id>/versions/<n>.json   the tables of one version, written before the switch and never changed
pipelines/<id>/history.jsonl       one line per run: counts, rules, errors, never values from the data
pipelines/<id>/stopped.json        the tables of a run that broke a rule, for a look at them, or to use them anyway
pipelines/<id>/running.json        the run at work. If it is still there without its lock, the run was cut off
pipelines/<id>/made.json           the stored rows that its runs made, so that old ones can go
pipelines/<id>/reach.json          for each stored copy: how far it reaches, and when everything was copied. A fact about
                                   rows that never change, so a stop between two steps can't make it wrong
"""

from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import shutil
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import polars as pl

from . import (
    alerts,
    combine,
    connections,
    counted,
    locked,
    new_rows,
    passwords,
    registry,
    remote,
    reshape,
    rules,
    sql,
    training,
    versions,
)
from . import data as tables
from . import portable as core
from . import refresh as by_file
from . import store_files as files
from .draft import Draft
from .portable import PipelineError
from .project import (
    Progress,
    Store,
    append_line,
    check_name,
    digest,
    file_lock,
    held,
    no_room,
    now,
    read_json,
    read_lines,
    silent,
    write_json,
)
from .scoring import Scorer
from .typed import command

KEEP = 3  # versions
LEAST = 50  # percent of the rows of last time
RUNS = 400  # in the history
ASKED = {"remote", "watched"}  # tables that a run asks for new rows
LIVE = "live"  # tables made by a query that asks databases itself
WAITS = (60, 300, 900)  # seconds before a scheduled run asks a server again
BUSY = "This project is being updated by another run. Try again when it is done."
RECORDS = {"meta.json"}
CUT_OFF = {
    "result": "cut off",
    "error": "The run was cut off: the program or the computer stopped. Every table stayed as it was.",
}


# ---- what leads to a table


def _parents(meta: dict) -> list[str]:
    source = meta["source"]
    copied = [source["copied"]["table"]] if "copied" in source else []
    recipe = meta["options"].get("combine")
    in_order = [n for n in combine._names(recipe) if n in source["inputs"]] if recipe else []
    return list(dict.fromkeys([*in_order, *source.get("inputs", {}), *source.get("made_from", {}), *copied]))


def chain(store: Store, table: str) -> list[str]:
    """Every table behind this one, and itself, each after those that it was made from."""
    known, out = store.manifest()["tables"], []

    def follow(name: str, above: tuple[str, ...]) -> None:
        if name in out:
            return
        if name not in known:
            raise PipelineError(
                f"The table {name}, from which {above[-1] if above else table} was made, is not in this project any more.",
                "not_found",
            )
        if name in above:
            raise PipelineError(f"{name} was made from itself, over {' and '.join(above)}.", "circle")
        for parent in _parents(tables.table_meta(store, name)):
            follow(parent, (*above, name))
        out.append(name)

    follow(table, ())
    return out


def _way(store: Store, table: str) -> str:
    """How a table was made: remote, watched, file, combine, reshape, sql, live, copy or found. A watched table comes from files
    or a folder that can be read again, and nobody knows any more where the file of a "file" is."""
    meta = tables.table_meta(store, table)
    if "remote" in meta["options"]:
        return "remote"
    if "live" in meta["source"]:
        return LIVE
    if "copied" in meta["source"]:
        return "copy"
    if "made_from" in meta["source"]:
        return "found"
    return next(
        (k for k in ("combine", "reshape", "sql") if k in meta["options"] and _parents(meta)),
        _file(store, table),
    )


def _file(store: Store, table: str) -> str:
    return "watched" if store.table_entry(table).get("place") else "file"


def watched(store: Store, name: str) -> list[str]:
    """The tables whose files a run reads. Who may read only some folders has to ask for these first."""
    return [
        t
        for t in chain(store, _all(store.manifest())[find(store, name)]["table"])
        if _way(store, t) == "watched"
    ]


def _make_again(store: Store, table: str, progress: Progress) -> None:
    """Make a table once more from the tables behind it, as they are now. Its own fixes, types and uses stay."""
    way, meta = _way(store, table), tables.table_meta(store, table)
    if way == "combine":
        recipe = combine.saved(store, table)
        combine.save(store, table, progress, **{k: v for k, v in recipe.items() if k != "named"})
    elif way == "reshape":
        recipe = {k: v for k, v in reshape.saved(store, table).items() if k not in ("named", "way")}
        reshape.save(store, table, recipe.pop("table"), progress=progress, **recipe)
    elif way == "sql":
        sql.save_query(store, meta["options"]["sql"], table)
    elif way == "copy":
        tables.copy_again(store, table, progress)


def _rows(store: Store, table: str) -> int:
    """Rows after the fixes. This also builds what a page shows first."""
    return files.count(tables.view_path(store, table))


# ---- the settings


def _all(manifest: dict) -> dict[str, dict]:
    return manifest.get("pipelines", {})


def names(store: Store) -> list[str]:
    return list(_all(store.manifest()))


def of_table(store: Store, table: str) -> list[str]:
    """The pipelines that make this table again."""
    out = []
    for name, info in _all(store.manifest()).items():
        with contextlib.suppress(PipelineError):
            if table in chain(store, info["table"]):
                out.append(name)
    return out


def find(store: Store, name: str) -> str:
    """The pipeline with this name, or the one that ends in the table with this name."""
    known = _all(store.manifest())
    if name in known:
        return name
    ends = [n for n, info in known.items() if info["table"] == name]
    if len(ends) == 1:
        return ends[0]
    if ends:
        raise PipelineError(f"{name} has more than one pipeline: {', '.join(ends)}. Name one.", "not_found")
    raise PipelineError(
        f"No pipeline named '{name}'. Pipelines: {', '.join(known) or 'none yet'}.", "not_found"
    )


def connections_of(store: Store, name: str) -> list[str]:
    """The connections whose passwords a run needs."""
    info = _all(store.manifest())[find(store, name)]
    metas = [tables.table_meta(store, t) for t in chain(store, info["table"])]
    copies = [m["options"]["remote"]["connection"] for m in metas if "remote" in m["options"]]
    return list(
        dict.fromkeys([*copies, *(s["connection"] for m in metas for s in m["source"].get("live", []))])
    )


def _folder(store: Store, name: str) -> Path:
    return store.path / "pipelines" / digest(name.lower())


def proposal(store: Store, table: str) -> dict:
    """What a new pipeline for this table would do, and what stands in its way."""
    steps, stops = chain(store, table), []
    ways = {t: _way(store, t) for t in steps}
    if not {*ASKED, LIVE} & set(ways.values()):
        stops.append(
            "None of the tables behind it comes from a database, or from a file or folder that can be read again, so "
            "there is nothing to ask for new rows."
        )
    stops += [
        f"{t} was made by a search for groups or unusual rows, which a pipeline can't repeat yet."
        for t, way in ways.items()
        if way == "found"
    ]
    locks = tables.locks(store.manifest())
    stops += [
        f"{t} has test rows set aside. New rows would undo that. Keep a copy of the table for the model first, and remove "
        "the split here."
        for t in steps
        if t in locks
    ]
    once = {}
    for t in dict.fromkeys([*(t for t in steps if ways[t] in ASKED), table]):
        if columns := _id_of(store, t):
            once[t] = columns
    return {
        "table": table,
        "name": table,
        "stops": stops,
        "boxes": _boxes(store, table),
        "steps": in_words(store, table, KEEP),
        "once": once,
        "keep": KEEP,
        "least": LEAST,
    }


def _id_of(store: Store, table: str) -> list[str] | None:
    """The columns that name a row, when no value of them is there twice today and no rule says so already."""
    entry, meta = store.table_entry(table), tables.table_meta(store, table)
    ids = [c for c, r in entry["roles"].items() if r == "id"]
    if not ids and "remote" in meta["source"]:
        now_called = tables.names_now(store, table)
        key = meta["source"]["remote"]["key"]
        ids = [now_called[c] for c in key] if key and all(c in now_called for c in key) else []
    if not ids or any(set(r.get("unique") or []) == set(ids) for r in entry.get("rules", [])):
        return None
    found = core.check_rules(tables.scoped_scan(store, table, exact=True)[0], [{"unique": ids}], 0)[0]
    return ids if not found.get("rows") and "not_checked" not in found else None


def save(
    store: Store,
    name: str,
    table: str | None = None,
    *,
    keep: int | None = None,
    least: int | None = None,
    expected: str | None = None,
    once: dict[str, list[str]] | None = None,
    changed_only: dict[str, dict | None] | None = None,
    answers: str | None = None,
    settle: int | None = None,
) -> dict:
    """Keep a pipeline, or change its settings. `once` adds the rule "not repeated" to tables, `expected` is the age at
    which its rows count as late, such as "1 day", and "" takes it away.

    `changed_only` says for copied tables how to ask for no more than what changed: {"orders": {"changed": "updated_at",
    "id": ["id"], "back": 1, "full": 7}}. `id` names each row, `back` is how many days to look back, `full` after how many days everything is
    copied again. None copies everything each time.

    `settle` is how many seconds a file has to rest before a run reads it. A program that writes with longer pauses needs
    more than the usual 10.

    `answers` is a registered model that scores the finished table after each run, or forecasts from it. Its version in
    production is used, or a fixed one such as "churn@3". "" takes that away."""
    known = _all(store.manifest())
    name = check_name(name, "name for a pipeline")
    if name not in known and (same := next((n for n in known if n.lower() == name.lower()), None)):
        raise PipelineError(f"There is already a pipeline named '{same}'.", "exists")
    old = known.get(name)
    table = table or (old["table"] if old else name)
    if old and old["table"] != table:
        raise PipelineError(f"The pipeline {name} ends in {old['table']}. Choose another name.", "exists")
    if not old and (stops := proposal(store, table)["stops"]):
        raise PipelineError(" ".join(stops), "no_pipeline")
    info = dict(old or {"table": table, "keep": KEEP, "least": LEAST, "versions": []})
    if keep is not None:
        info["keep"] = _number(keep, 1, 1000, "The number of versions to keep")
    if least is not None:
        info["least"] = _number(least, 0, 100, "The share of rows that has to come")
    if settle is not None:
        info["settle"] = _number(settle, 0, 3600, "The seconds that a file has to rest")
    if expected is not None:
        info.pop("expected", None)
        if expected.strip():
            _age(expected)
            info["expected"] = expected.strip()
    if answers is not None:
        info.pop("answers", None)
        if answers.strip():
            _scorer(store, answers.strip())
            info["answers"] = answers.strip()
    for t, how in (changed_only or {}).items():
        ways = {k: v for k, v in info.get("changed_only", {}).items() if k != t}
        if how:
            ways[t] = _changed_only(store, table, t, how)
        info["changed_only"] = ways
    for t, columns in (once or {}).items():
        rule = {"unique": columns, "level": "stop"}
        rules.set_rules(store, t, [*rules.of(store, t), rule])

    if not old:  # what there is now is the first version, so that one can go back to it
        mine = {t: store.table_entry(t) for t in chain(store, table)}
        (_folder(store, name) / "versions").mkdir(parents=True, exist_ok=True)
        first = {"time": now(), "tables": mine, "rows": {table: _rows(store, table)}}
        write_json(_folder(store, name) / "versions" / "1.json", first)
        info["versions"] = [1]

    def change(manifest: dict) -> None:
        manifest.setdefault("pipelines", {})[name] = info

    store.update(change)
    settings = {
        k: v
        for k, v in info.items()
        if k in ("keep", "least", "expected", "changed_only", "answers", "settle")
    }
    store.audit("pipeline changed" if old else "pipeline made", pipeline=name, table=table, **settings)
    return status(store, name)


def _scorer(store: Store, model: str) -> tuple[Any, dict]:
    """The version of a model that gives the answers, ready to use, and what tells it from others."""
    folder = registry.resolve(store, model)
    versions.refuse_withdrawn(folder)
    registry.verify(folder)
    found = Scorer(folder, model)
    if missing := [p for p in core.packages(found.spec) if importlib.util.find_spec(p) is None]:
        raise PipelineError(
            f"{model} needs the package {_and(missing)}, which is not installed here.", "missing_package"
        )
    return found, {"model": folder.parent.name, "version": int(folder.name)}


def answers_file(name: str) -> str:
    """The file in the project's folder `exports` that the answers of a pipeline go to."""
    return f"{name} answers.csv"


def _times(store: Store, table: str) -> list[str]:
    """Columns of a copied table that can say when a row last changed."""
    schema = files.schema(tables.source_file(store, store.table_entry(table)["snapshot"]))
    return [c for c, t in schema.items() if t == pl.Date or t == pl.Datetime]


def choices(store: Store, name: str) -> dict:
    """What the settings of a pipeline can be: for each copied table the columns with times and the likely id, and the
    models that could answer."""
    out = []
    for t in chain(store, _all(store.manifest())[find(store, name)]["table"]):
        if _way(store, t) == "remote":
            entry = store.table_entry(t)
            key = tables.table_meta(store, t)["source"]["remote"].get("key")
            key = key or [c for c, r in entry["roles"].items() if r == "id"]
            key = key or next((r["unique"] for r in entry.get("rules", []) if r.get("unique")), [])
            columns = files.schema(tables.source_file(store, store.table_entry(t)["snapshot"]))
            out.append({"table": t, "times": _times(store, t), "id": [c for c in key if c in columns]})
    return {"sources": out, "models": [m["name"] for m in registry.list_models(store) if m["production"]]}


def _changed_only(store: Store, end: str, table: str, how: dict) -> dict:
    """The settings for copying what changed, held against the rows that are here."""
    if table not in chain(store, end) or _way(store, table) != "remote":
        raise PipelineError(f"{table} is not copied from a database by this pipeline.", "usage")
    if unknown := how.keys() - {"changed", "id", "back", "full"}:
        raise PipelineError(f"Unknown setting: {', '.join(sorted(unknown))}.", "usage")
    if how.get("changed") not in (times := _times(store, table)):
        known = (
            f"Choose one of: {', '.join(times)}." if times else f"{table} has no column with dates or times."
        )
        raise PipelineError(f"Which column says when a row of {table} last changed? {known}", "usage")
    ids = [how["id"]] if isinstance(how.get("id"), str) else list(how.get("id") or [])
    rows = files.scan(tables.source_file(store, store.table_entry(table)["snapshot"]), exact=True)
    schema = rows.collect_schema()
    if gone := [c for c in ids if c not in schema]:
        raise PipelineError(f"{table} has no column '{gone[0]}'.", "usage")
    if not ids:
        raise PipelineError(
            f"Which column names each row of {table}? Without it, a row that changed would be there twice. If there is "
            "none, copy everything each time.",
            "usage",
        )
    for c in ids:
        if not (schema[c].is_integer() or schema[c].is_temporal() or schema[c] == pl.String):
            raise PipelineError(f"'{c}' can't be an id here. Use whole numbers, texts or dates.", "usage")
    found = rows.select(
        pl.len(),
        pl.struct(ids).n_unique().alias("n"),
        blank=pl.any_horizontal(pl.col(ids).is_null()).sum(),
    )
    count, different, blank = found.collect(engine="streaming").row(0)
    if count != different or blank:
        raise PipelineError(
            f"{_and(ids)} {'does' if len(ids) == 1 else 'do'} not name one row each in {table}. Choose the column that "
            "does, or copy everything each time.",
            "usage",
        )
    back, full = how.get("back"), how.get("full")
    return {
        "changed": how["changed"],
        "id": ids,
        "back": new_rows.BACK if back is None else _number(back, 0, 3650, "The days to look back"),
        "full": new_rows.FULL
        if full is None
        else _number(full, 1, 3650, "The days until everything is copied"),
    }


def _number(value: Any, low: int, high: int, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise PipelineError(f"{what} is a whole number from {low} to {high}.", "usage")
    return value


_UNITS = {"minute": 60, "hour": 3600, "day": 86400, "week": 7 * 86400}


def _age(text: str) -> float:
    """ "26 hours" in seconds."""
    number, _, unit = text.strip().partition(" ")
    seconds = _UNITS.get(unit.strip().removesuffix("s"))
    if not number.isdigit() or not int(number) or not seconds:
        raise PipelineError('Write the age as a number and a unit, such as "1 day" or "26 hours".', "usage")
    return int(number) * seconds


def remove(store: Store, name: str) -> dict:
    """Forget a pipeline and its earlier versions. Its tables stay as they are."""
    name = find(store, name)
    with _alone(store):
        store.update(lambda m: m["pipelines"].pop(name))
        with contextlib.suppress(PipelineError):
            _sweep(store, _folder(store, name))
        shutil.rmtree(_folder(store, name), ignore_errors=True)
    store.audit("pipeline removed", pipeline=name)
    return {"removed": name}


# ---- a run


@contextlib.contextmanager
def _alone(store: Store) -> Iterator[None]:
    """One run at a time. A page that only asks whether one is at work holds the lock for a moment, too."""
    for left in range(20, -1, -1):
        lock = held(store.path / ".pipeline.lock", BUSY)
        try:
            lock.__enter__()
            break
        except PipelineError:
            if not left:
                raise
            time.sleep(0.05)
    try:
        yield
    finally:
        lock.__exit__(None, None, None)


class Stopped(PipelineError):
    """A run that was not switched on, because rules were not met."""


def refresh(
    store: Store,
    name: str,
    *,
    who: str = "user",
    anyway: str | None = None,
    large: bool = False,
    everything: bool = False,
    progress: Progress = silent,
) -> dict:
    """Run a pipeline. Returns what changed. When a rule is not met, a source changed or something fails, an error
    says so, and every table stays as it was.

    `who` is user, schedule or assistant. `anyway` is the reason for which the user takes the rows of the last run
    although they broke rules. `large` lets sources be copied that are larger than what the app copies unasked, also in
    later runs. `everything` copies all rows, also where the settings say that only what changed is copied.
    """
    name = find(store, name)
    from .space import tidy  # it knows this module

    if anyway is not None and who != "user":
        raise PipelineError("Only a person can use rows that broke a rule.", "forbidden")
    if anyway is not None and not anyway.strip():
        raise PipelineError("Write why these rows can be used. It is kept in the history.", "usage")
    with _alone(store):
        folder = _folder(store, name)
        (folder / "versions").mkdir(parents=True, exist_ok=True)
        _after_a_crash(store, name)
        with contextlib.suppress(OSError):  # the app does it when it starts, but a schedule never starts it
            tidy(store.path)
        info = _all(store.manifest())[name]
        if info.get("waits") and who == "schedule":
            says = "An earlier version is in use, so nothing was updated. Press Update to go on."
            return {"pipeline": name, "result": "waits", "says": says}
        started = time.time()
        write_json(folder / "running.json", {"started": now(), "who": who, "pid": os.getpid()})
        line: dict[str, Any] = {"started": now(), "who": who}
        try:
            try:
                result = _run(store, name, info, who, anyway, large, everything, progress, line)
            except Exception as error:
                if not isinstance(error, Stopped) and (full := no_room(store.path, error)):
                    raise full from error
                raise
        except PipelineError as error:
            said = {"code": error.code, "error": str(error)}
            line |= {"result": "stopped" if isinstance(error, Stopped) else "failed", **said}
            raise
        except BaseException as error:
            line |= {"result": "failed", "error": f"Ended by {type(error).__name__}."}
            raise
        else:
            line |= {"result": result["result"], "says": result["says"]}
            return result
        finally:
            line["seconds"] = round(time.time() - started, 1)
            _write_history(folder, line)
            (folder / "running.json").unlink(missing_ok=True)
            with contextlib.suppress(OSError, PipelineError):  # what is open now goes after the next run
                _sweep(store, folder)


def _run(
    store: Store,
    name: str,
    info: dict,
    who: str,
    anyway: str | None,
    large: bool,
    everything: bool,
    progress: Progress,
    line: dict,
) -> dict:
    folder, table = _folder(store, name), info["table"]
    draft = Draft(store, note=lambda made: _remember(folder, made))
    base = draft.start
    steps = chain(draft, table)
    if split := [t for t in steps if t in tables.locks(base)]:
        raise PipelineError(
            f"{split[0]} has test rows set aside, and new rows would undo that. Keep a copy of it for the model, then "
            "remove the split of this table.",
            "locked_rows",
        )
    ways = {t: _way(draft, t) for t in steps}
    sources = [t for t in steps if ways[t] in ASKED]
    if missing := [t for t in steps if ways[t] == "found"]:
        raise PipelineError(f"{missing[0]} can't be made again by a pipeline yet.", "no_pipeline")
    if info.get("answers"):  # nothing is copied for a model that can't answer
        _scorer(store, info["answers"])
    before = {t: _rows(store, t) for t in dict.fromkeys([*sources, table])}
    line["rows"] = {}
    accepted: list[list[str]] = []
    copier = _Copier(draft, folder, info, large, everything, progress, line)
    if anyway is None:
        queried = [
            (s["connection"], s["table"])
            for t in steps
            if ways[t] == LIVE
            for s in tables.table_meta(draft, t)["source"]["live"]
        ]
        _copy_sources(copier, [t for t in sources if ways[t] == "remote"], queried, who)
        _read_files(copier, [t for t in sources if ways[t] == "watched"], who, alone=len(sources))
    else:
        accepted = _take_stopped(store, draft, name, steps)
        line["reason"] = anyway.strip()[:500]
    done = {t: _rows(draft, t) for t in sources}
    line["rows"] = {t: [before[t], done[t]] for t in sources}
    with tables.every_row():
        progress("Checking the copied rows")
        _check(draft, name, sources, before, done, info["least"], accepted, base, line)
        for t in steps:
            if ways[t] == LIVE:
                progress(f"Making {t} again")
                live = tables.table_meta(draft, t)["source"]["live"]
                line["copied"] = line.get("copied", {}) | {t: copier.query(t, live, who)}
            elif ways[t] == "copy" or (ways[t] not in ASKED and tables.outdated(draft, t)):
                progress(f"Making {t} again")
                _make_again(draft, t, progress)
        rest = [t for t in steps if t not in sources]
        if table in rest:
            done[table] = _rows(draft, table)
            line["rows"][table] = [before[table], done[table]]
        progress("Checking the finished table")
        _check(draft, name, rest, before, done, info["least"], accepted, base, line)
    asked = _questions(draft, steps)
    if asked:
        line["question"] = [q["says"] for q in asked]
    if all(_same(draft.now["tables"][t], base["tables"][t]) for t in steps):
        _marks(store, draft, steps)
        (folder / "stopped.json").unlink(missing_ok=True)
        if info.get("waits"):  # an earlier version turns out to be what the source has
            store.update(lambda m: m["pipelines"][name].pop("waits", None))
        made = _answer(store, name, info, folder, progress, line)
        says = f"Nothing new.{made}"
        return {"pipeline": name, "table": table, "result": "nothing new", "says": says, "rows": {}}
    progress("Switching to the new tables")
    version = _switch(draft, store, name, steps, done, large)
    (folder / "stopped.json").unlink(missing_ok=True)
    more = {"reason": line["reason"]} if anyway else {}
    store.audit("pipeline run", pipeline=name, version=version, who=who, rows=line["rows"], **more)
    line["version"] = version
    says = f"{table} has {done.get(table, before[table]):,} rows now, {before[table]:,} before."
    says += _answer(store, name, info, folder, progress, line)
    if asked:
        says += f" There is a question about the test rows in {_and([q['table'] for q in asked])}."
    return {
        "pipeline": name,
        "table": table,
        "result": "done",
        "says": says,
        "version": version,
        "rows": line["rows"],
        "warnings": line.get("warnings", []),
        "news": line.get("news", []),
        "question": line.get("question", []),
        "now_outdated": [t for t in tables.now_outdated(store, table) if t not in steps],
    }


def _questions(draft: Draft, steps: list[str]) -> list[dict]:
    """Mark each new table that may show test rows, because some that were in the old one are not found any more."""

    def change(manifest: dict) -> None:
        for t in steps:
            entry = manifest["tables"][t]
            entry.pop("unsure", None)
            if found := locked.doubts(draft.start, t, entry):
                entry["unsure"] = found
            held, was = entry.get("locked", {}), draft.start["tables"][t].get("locked", {})
            if was.get("fine") and {*held.get("ask", [])} <= {*was["ask"]}:
                held["fine"] = (
                    True  # a person said that it may be explored, and nothing else can hide in it now
                )

    draft.update(change)
    return [q for t in steps if (q := locked.question(draft, t))]


def _same(one: dict | None, other: dict | None) -> bool:
    """Whether two entries stand for the same rows and settings. When a file was last looked at does not count, nor
    whether a question about the test rows was answered."""

    def rows(entry: dict) -> dict:
        locked_ = {k: v for k, v in (entry.get("locked") or {}).items() if k != "fine"}
        return entry | {"place": None, "unsure": None, "locked": locked_}

    return one is not None and other is not None and rows(one) == rows(other)


def _marks(store: Store, draft: Draft, steps: list[str]) -> None:
    """Files with a new time and the old content: remember the time, so that nobody has to read them again."""
    new = {t: draft.now["tables"][t] for t in steps if draft.now["tables"][t] != draft.start["tables"][t]}

    def change(manifest: dict) -> None:
        for t, entry in new.items():
            if manifest["tables"].get(t) == draft.start["tables"][t]:
                manifest["tables"][t] = entry

    if new:
        store.update(change)


def _answer(store: Store, name: str, info: dict, folder: Path, progress: Progress, line: dict) -> str:
    """Score the finished table, or forecast from it. When that fails, the new tables stay, and the run has failed."""
    if not (model := info.get("answers")):
        return ""
    from . import actions  # it knows this module

    table, path = info["table"], folder / "answers.json"
    line["tables"] = "good"  # whatever happens to the answers
    file = answers_file(name)
    try:
        _, version = _scorer(store, model)
        known = version | {"table": store.table_entry(table), "file": file}
        if path.is_file() and read_json(path) == known and (store.path / "exports" / file).is_file():
            return ""
        progress(f"{version['model']} answers for {table}")
        done = actions.score(store, table, model, name=file)
        write_json(path, known)
    except PipelineError as error:
        raise PipelineError(
            f"{table} is up to date, but {model} gave no answers: {error}", error.code, error.details
        ) from error
    line["answers"] = version | {"rows": done["rows"], "file": file}
    return f" {version['model']} version {version['version']} answered {done['rows']:,} rows."


class _Copier:
    """What copying the sources of one run needs."""

    def __init__(
        self,
        draft: Draft,
        folder: Path,
        info: dict,
        large: bool,
        everything: bool,
        progress: Progress,
        line: dict,
    ):
        self.draft, self.progress, self.line, self.everything = draft, progress, line, everything
        self.large, self.ways = large or info.get("large", False), info.get("changed_only", {})
        self.reach, self.settle = folder / "reach.json", info.get("settle")

    def known(self) -> dict[str, dict]:
        return read_json(self.reach) if self.reach.is_file() else {}

    def way(self, table: str) -> dict | None:
        """How to ask for what changed in a table. Without "until", everything is copied this time."""
        if not (how := self.ways.get(table)):
            return None
        fact = self.known().get(self.draft.table_entry(table)["snapshot"], {})
        # Half a day early: a run each night at the same hour is due on the seventh, even if it starts a minute sooner.
        due = datetime.now(UTC) - timedelta(days=how["full"] - 0.5)
        fits = fact.get("by") == how["changed"] and datetime.fromisoformat(fact["full"]) > due
        return how | {"until": fact["until"] if fits and not self.everything else None}

    def note(self, table: str, copied: dict) -> None:
        """Write down how far the new copy reaches, before anything can use it."""
        self.line.setdefault("copied", {})[table] = {k: v for k, v in copied.items() if v is not None}
        if how := self.ways.get(table):
            known, was = self.known(), self.draft.start["tables"][table]["snapshot"]
            full = known[was]["full"] if copied["way"] == "changed" else now()
            fact = {"until": copied["until"], "full": full, "by": how["changed"]}
            write_json(self.reach, known | {self.draft.table_entry(table)["snapshot"]: fact})
            if copied.get("why"):
                self.line.setdefault("news", []).append(
                    f"All rows of {table} were copied, not only what changed: {copied['why']}."
                )

    def copy(self, table: str, recipe: dict) -> None:
        meta = tables.table_meta(self.draft, table)
        known = meta["source"]["remote"]
        there = [c["name"] for c in remote.list_columns(recipe["connection"], recipe["table"])["columns"]]
        called = known.get("named", {})
        columns = recipe.get("columns") or [called.get(c, c) for c in meta["columns"]]
        if gone := [c for c in columns if c not in there]:
            raise PipelineError(
                f"{recipe['connection']} no longer has the {'column' if len(gone) == 1 else 'columns'} {', '.join(gone)} "
                f"in {known['table']}. Look at the table there. If this is meant, copy it again without them.",
                "column_missing",
            )
        seen = known.get("offered")
        if new := [c for c in there if seen is not None and c not in seen]:
            self.line.setdefault("news", []).append(
                f"{known['table']} has new columns: {', '.join(new[:20])}. They are not copied."
            )
        made = remote.copy_table(
            self.draft,
            **{k: v for k, v in recipe.items() if k != "columns"},
            name=table,
            columns=recipe.get("columns") or "all",
            only=columns,
            large=self.large,
            consent=False,
            changed_only=self.way(table),
            progress=self.progress,
        )
        self.note(table, made["remote"])

    def query(self, table: str, live: list[dict], who: str) -> dict:
        """Run the query of a table again that reads databases itself. Returns how much they sent."""
        text = tables.table_meta(self.draft, table)["options"]["sql"]

        def work() -> None:
            sql.save_query(
                self.draft, text, table, large=self.large, fresh=True, again=True, progress=self.progress
            )

        _patiently(self, " and ".join(dict.fromkeys(s["connection"] for s in live)), who, work)
        sent = tables.table_meta(self.draft, table)["source"]["live"]
        read, took = sum(s["rows"] for s in sent), sum(s["seconds"] for s in sent)
        return {"way": "query", "read": read, "seconds": round(took, 1)}


def _copy_sources(copier: _Copier, sources: list[str], queried: list[tuple[str, str]], who: str) -> None:
    """Copy tables of databases once more. `queried` are the tables that queries of this pipeline will ask for."""
    draft = copier.draft
    wanted = {t: tables.table_meta(draft, t)["options"]["remote"] for t in sources}
    missing = []
    asked = [(r["connection"], f"{r['table']['schema']}.{r['table']['name']}") for r in wanted.values()]
    for connection, table in [*asked, *queried]:  # one question for all of them
        try:
            connections.require(draft, connection, [table])
        except PipelineError as error:
            if error.code != "connection_consent":
                raise
            missing += error.details
    if missing:
        what = ", ".join(f"{m['table']} from {m['connection']}" for m in missing)
        raise PipelineError(
            f"This project wants to read {what}. Is that all right?", "connection_consent", missing
        )
    for t, recipe in wanted.items():
        _patiently(copier, recipe["connection"], who, lambda t=t, recipe=recipe: copier.copy(t, recipe))


def _patiently(copier: _Copier, named: str, who: str, work: Callable[[], None]) -> None:
    """Ask a server, and at night once more after a while when it is not there."""
    for wait in (*(WAITS if who == "schedule" else ()), None):
        try:
            return work()
        except PipelineError as error:
            if error.code == "password_needed" and who == "schedule":
                if error.details[0].get("moved"):
                    raise PipelineError(
                        f"{error} Type it once in a terminal, with: {command(None, 'connect', 'password', named)}",
                        error.code,
                        error.details,
                    ) from None
                raise PipelineError(
                    f"Nobody is here to type the password of {named}. Keep it in the password store of this computer, "
                    "or write it into a file that only you can read, and name that file in the variable "
                    f"{passwords.FILE}{passwords.variable(named)}.",
                    error.code,
                    error.details,
                ) from None
            # A wrong password is never tried twice, because accounts get locked.
            if error.code != "source" or wait is None:
                raise
            copier.line.setdefault("tries", []).append(str(error))
            copier.progress(f"{error} Trying again in {wait // 60} minutes")
            time.sleep(wait)


def _read_files(copier: _Copier, which: list[str], who: str, alone: int) -> None:
    """Read files and folders again where something in them is new. `alone` is how many sources the pipeline has."""
    away = []
    for t in which:
        place = copier.draft.table_entry(t)["place"]
        for wait in (*(WAITS if who == "schedule" else ()), None):
            try:
                done = by_file.refresh(
                    copier.draft, t, keep_test_rows=False, settle=copier.settle, progress=copier.progress
                )
            except PipelineError as error:
                if place["kind"] != "folder" and error.code == by_file.AWAY:
                    away.append(str(error))  # often a list that somebody added once
                    break
                # Somebody still writes the file, or the drive is away for a moment.
                if error.code not in ("being_written", by_file.AWAY) or wait is None:
                    raise
                copier.line.setdefault("tries", []).append(str(error))
                copier.progress(f"{error} Trying again in {wait // 60} minutes")
                time.sleep(wait)
                continue
            rows = tables.table_meta(copier.draft, t)["rows"]
            copier.line.setdefault("copied", {})[t] = {"way": "files", "read": rows, "said": done["said"]}
            if done[
                "fresh"
            ]:  # a column that is gone, new or called something else. The other notes come every night
                notes = tables.other_columns(done.get("compared") or {})
                copier.line.setdefault("news", []).extend(f"{t}: {n}" for n in notes)
            break
    if away and len(away) == alone:
        raise PipelineError(" ".join(away), by_file.AWAY)
    copier.line.setdefault("news", []).extend(f"{said} Its rows stay as they were." for said in away)


def _check(
    draft: Draft,
    name: str,
    which: list[str],
    before: dict[str, int],
    done: dict[str, int],
    least: int,
    accepted: list[list[str]],
    base: dict,
    line: dict,
) -> None:
    """Hold the rules against new tables. What is not met is kept for a look, and stops the run."""
    unmet, warned, looked = [], [], 0
    for t in which:
        if t in done and least:
            looked += 1
            if 100 * done[t] < least * before[t]:
                rule = (
                    "At least half of the last rows" if least == 50 else f"At least {least}% of the last rows"
                )
                says = f"{done[t]:,} rows came, {before[t]:,} last time"
                unmet.append({"table": t, "rule": rule, "says": says})
        for number, one in enumerate(rules.check_table(draft, t)["rules"]):
            looked += 1
            if "not_checked" in one:
                said = one["not_checked"]
            elif one["broken"]:
                said = f"{one['rows']:,} of {one['of']:,} rows"
            else:
                continue
            told = {
                "table": t,
                "rule": one["rule"],
                "says": said,
                "number": number,
                "rows": one.get("rows", 0),
            }
            (unmet if one["level"] == "stop" else warned).append(told)
    unmet = [u for u in unmet if [u["table"], u["rule"]] not in accepted]
    if warned:
        line.setdefault("warnings", []).extend(warned)
    if not unmet:
        return
    kept = {
        "time": now(),
        "unmet": unmet,
        "looked": looked,
        "accepted": accepted,
        "base": {t: base["tables"][t] for t in chain(draft, _all(base)[name]["table"])},
        "tables": {t: draft.now["tables"][t] for t in chain(draft, _all(base)[name]["table"])},
        "before": before,
    }
    write_json(_folder(draft, name) / "stopped.json", kept)
    line["unmet"] = unmet
    many = f"{len(unmet)} of {looked} rules {'is' if len(unmet) == 1 else 'are'} not met"
    listed = "; ".join(f"{u['table']}: {u['rule']} ({u['says']})" for u in unmet)
    raise Stopped(f"{many}, so nothing was replaced. {listed}.", "rules", unmet)


def _take_stopped(store: Store, draft: Draft, name: str, steps: list[str]) -> list[list[str]]:
    """Go on with the tables of the run that was stopped. Returns the rules that may be broken now."""
    kept = _stopped(store, name)
    if not kept:
        raise PipelineError("There are no rows that wait for a decision. Press Update.", "stale")
    now_ = store.manifest()["tables"]
    if kept["base"].keys() != set(steps) or any(not _same(now_.get(t), e) for t, e in kept["base"].items()):
        raise PipelineError("A table was changed since that run. Press Update to try again.", "stale")
    draft.update(lambda m: m["tables"].update(kept["tables"]))
    return [*kept["accepted"], *([u["table"], u["rule"]] for u in kept["unmet"])]


def _stopped(store: Store, name: str) -> dict | None:
    path = _folder(store, name) / "stopped.json"
    return read_json(path) if path.is_file() else None


def _switch(
    draft: Draft, store: Store, name: str, steps: list[str], rows: dict[str, int], large: bool
) -> int:
    """Name the new tables, all in one change, and keep them as a version."""
    folder, info = _folder(store, name), _all(draft.start)[name]
    number = max([0, *info["versions"], *(int(p.stem) for p in (folder / "versions").glob("*.json"))]) + 1
    mine = {t: draft.now["tables"][t] for t in steps}
    write_json(folder / "versions" / f"{number}.json", {"time": now(), "tables": mine, "rows": rows})

    def also(manifest: dict) -> None:
        if _all(manifest).get(name) != info:
            raise PipelineError("The pipeline was changed meanwhile. Update again.", "changed")
        entry = manifest["pipelines"][name]
        entry["versions"] = [*info["versions"], number][-entry["keep"] :]
        entry.pop("waits", None)
        if large:
            entry["large"] = True

    try:
        draft.place(store, steps, also, pipeline=name)
    except PipelineError:
        (folder / "versions" / f"{number}.json").unlink(missing_ok=True)
        raise
    return number


def back(store: Store, name: str, version: int | None = None) -> dict:
    """Use the tables of an earlier version. A schedule then waits until someone updates by hand."""
    name = find(store, name)
    with _alone(store):
        base = store.manifest()
        info = _all(base)[name]
        wanted = version if version is not None else (info["versions"][-2:-1] or [None])[0]
        if wanted not in info["versions"]:
            raise PipelineError("There is no such earlier version.", "not_found")
        kept = read_json(_folder(store, name) / "versions" / f"{wanted}.json")

        def change(manifest: dict) -> None:
            if held_ := [t for t in kept["tables"] if t in tables.locks(manifest)]:
                raise PipelineError(
                    f"{held_[0]} has test rows set aside. Remove that split first.", "locked_rows"
                )
            manifest["tables"] |= kept["tables"]
            manifest["pipelines"][name]["waits"] = True

        store.update(change)
        (_folder(store, name) / "stopped.json").unlink(missing_ok=True)
        line = {"started": now(), "who": "user", "result": "back", "version": wanted, "seconds": 0}
        _write_history(_folder(store, name), line)
    store.audit("pipeline back to an earlier version", pipeline=name, version=wanted)
    return status(store, name)


# ---- files that no version needs any more


def _remember(folder: Path, made: set[str]) -> None:
    path = folder / "made.json"
    write_json(path, sorted({*(read_json(path) if path.is_file() else []), *made}))


def kept_rows(store: Store, manifest: dict | None = None) -> set[str]:
    """The stored rows that versions of pipelines, and runs that wait for a decision, still need."""
    out: set[str] = set()
    for name, info in _all(manifest or store.manifest()).items():
        folder = _folder(store, name)
        for path in [*(folder / "versions" / f"{n}.json" for n in info["versions"]), folder / "stopped.json"]:
            with contextlib.suppress(OSError, ValueError):
                out |= {e["snapshot"] for e in read_json(path)["tables"].values()}
    return out


def _sweep(store: Store, folder: Path) -> None:
    """Delete rows that a run of this pipeline made and nothing uses: no table, version, model run or split."""
    path = folder / "made.json"
    made = set(read_json(path)) if path.is_file() else set()
    with file_lock(store.path / ".lock"):
        manifest = store.manifest()
        used = {e["snapshot"] for e in manifest["tables"].values()} | kept_rows(store, manifest)
        used |= {r["snapshot"] for r in training.list_runs(store)}
        used |= {read_json(p)["snapshot"] for p in (store.path / "splits").glob("*/split.json")}
        for snapshot in made - used:
            place = store.path / "data" / snapshot
            if not place.is_dir():
                made.discard(snapshot)
                continue
            left = False
            for file in place.iterdir():
                if file.name not in RECORDS:
                    try:
                        file.unlink()
                    except (
                        OSError
                    ):  # Windows does not let go of a file that is being read; after the next run then
                        left = True
            if not left:
                made.discard(snapshot)
        versions = next((i["versions"] for n, i in _all(manifest).items() if _folder(store, n) == folder), [])
        for old in (folder / "versions").glob("*.json"):
            if int(old.stem) not in versions:
                old.unlink(missing_ok=True)
    write_json(path, sorted(made))
    reach = folder / "reach.json"
    if reach.is_file():
        write_json(reach, {k: v for k, v in read_json(reach).items() if k in used})


# ---- history and state


def _write_history(folder: Path, line: dict) -> None:
    path = folder / "history.jsonl"
    append_line(path, line)
    lines = read_lines(path)
    if len(lines) > RUNS + 100:
        from .project import write_atomic

        write_atomic(path, "".join(f"{one}\n" for one in lines[-RUNS:]))


def _after_a_crash(store: Store, name: str) -> None:
    """The lock is ours, so a run that is still written down as running was cut off."""
    folder = _folder(store, name)
    path = folder / "running.json"
    if path.is_file():
        was = read_json(path)
        _write_history(folder, was | CUT_OFF)
        path.unlink(missing_ok=True)


def history(store: Store, name: str, limit: int = 50) -> list[dict]:
    """The runs, the last one first."""
    folder = _folder(store, find(store, name))
    lines = read_lines(folder / "history.jsonl") if (folder / "history.jsonl").is_file() else []
    return [json.loads(one) for one in reversed(lines[-min(limit, RUNS) :])]


def _is_running(store: Store, name: str) -> dict | None:
    path = _folder(store, name) / "running.json"
    if not path.is_file():
        return None
    try:
        with held(store.path / ".pipeline.lock", BUSY):
            return None  # nobody holds it, so that run was cut off
    except PipelineError:
        with contextlib.suppress(OSError, ValueError):
            return read_json(path)
    return None


def status(store: Store, name: str) -> dict:
    """How a pipeline stands: its last run, its versions, what waits for a decision, and whether it is late."""
    name = find(store, name)
    info, folder = _all(store.manifest())[name], _folder(store, name)
    past, running = history(store, name, RUNS), _is_running(store, name)
    if not running and (folder / "running.json").is_file():
        with contextlib.suppress(OSError, ValueError):
            past.insert(0, read_json(folder / "running.json") | CUT_OFF)
    good = next(
        (r for r in past if r["result"] in ("done", "nothing new") or r.get("tables") == "good"), None
    )
    out = {
        "name": name,
        "table": info["table"],
        "keep": info["keep"],
        "least": info["least"],
        "expected": info.get("expected"),
        "settle": info.get("settle", by_file.SETTLE),
        "changed_only": info.get("changed_only", {}),
        "answers": _answers_of(store, name, info),
        "waits": info.get("waits", False),
        "running": running,
        "last": past[0] if past else None,
        "last_good": good["started"] if good else None,
        "versions": [],
        "stopped": None,
        "question": [],
        "late": False,
    }
    with contextlib.suppress(PipelineError):  # a table behind it is gone, which is said below
        out["question"] = [q for t in chain(store, info["table"]) if (q := locked.question(store, t))]
    for number in reversed(info["versions"]):
        with contextlib.suppress(OSError, ValueError):
            kept = read_json(folder / "versions" / f"{number}.json")
            rows = kept["rows"].get(info["table"])
            now_ = all(_same(store.manifest()["tables"].get(t), e) for t, e in kept["tables"].items())
            out["versions"].append({"version": number, "time": kept["time"], "rows": rows, "in_use": now_})
    if kept := _stopped(store, name):
        out["stopped"] = {k: kept[k] for k in ("time", "unmet", "looked")}
    if info.get("expected"):
        age = _age(info["expected"])
        out["late"] = not good or datetime.now(UTC) - datetime.fromisoformat(good["started"]) > timedelta(
            seconds=age
        )
    try:
        out |= {
            "boxes": _boxes(store, info["table"]),
            "steps": in_words(
                store,
                info["table"],
                info["keep"],
                info["least"],
                info.get("changed_only", {}),
                info.get("answers"),
            ),
        }
    except PipelineError as error:
        out |= {"boxes": [], "steps": [], "broken": str(error)}
    return out


def _answers_of(store: Store, name: str, info: dict) -> dict | None:
    if not info.get("answers"):
        return None
    file = answers_file(name)
    return {"model": info["answers"], "file": file if (store.path / "exports" / file).is_file() else None}


TROUBLE = ("stopped", "failed", "cut off")


def tell(store: Store, name: str, command: str) -> dict:
    """Start a command of the user's own when a pipeline has trouble: at the first failure, and once more when all is well
    again. It gets what happened as JSON on its standard input, and never values from the data. Only a command that ended
    well has told it, so one that fails is started again after the next run."""
    found, path = status(store, name), _folder(store, find(store, name)) / "told.json"
    last, before = found["last"] or {}, read_json(path) if path.is_file() else {}
    bad = last.get("result") in TROUBLE
    trouble = (
        last["result"] if bad else "late" if found["late"] else "question" if found["question"] else None
    )
    if bool(trouble) == bool(before.get("trouble")):
        return {"told": None, "problem": None}
    message = {
        "project": store.manifest()["name"],
        "pipeline": found["name"],
        "table": found["table"],
        "state": trouble or "well again",
        "says": last.get("error")
        if bad
        else {
            "late": "No good run for too long.",
            "question": " ".join(q["says"] for q in found["question"]),
        }.get(trouble or "", last.get("says")),
        "last_good": found["last_good"],
        "since": before.get("time") or last.get("started"),
    }
    problem = alerts.run_command(command, message)
    if problem is None:
        write_json(path, {"trouble": trouble, "time": now()})
    return {"told": message["state"] if problem is None else None, "problem": problem}


def overview(store: Store) -> dict:
    """All pipelines of the project."""
    return {"pipelines": [status(store, n) for n in names(store)]}


def brief(store: Store) -> list[dict]:
    """What the menu and the pages of tables say about pipelines."""
    out = []
    for name in names(store):
        found = status(store, name)
        failed = (found["last"] or {}).get("result") in ("stopped", "failed", "cut off")
        word = (
            "stopped"
            if failed and not found["running"]
            else "late"
            if found["late"]
            else "question"
            if found["question"]
            else None
        )
        tables_ = [b["table"] for b in found["boxes"]]
        out.append(
            {k: found[k] for k in ("name", "table", "last_good")} | {"tables": tables_, "trouble": word}
        )
    return out


def late_words(store: Store, table: str) -> str | None:
    """One line for a result about a table that a pipeline should have updated by now."""
    for name in of_table(store, table):
        found = status(store, name)
        if found["late"]:
            last = f"was on {found['last_good'][:10]}" if found["last_good"] else "has yet to come"
            return (
                f"The rows of {table} are older than expected: they should be no older than {found['expected']}, and the "
                f"last good run of {name} {last}."
            )
    return None


def refreshable(store: Store, table: str) -> bool:
    """Whether something behind a table can be asked for new rows."""
    with contextlib.suppress(PipelineError):
        return any(_way(store, t) in ASKED for t in chain(store, table))
    return False


def broken_rows(store: Store, name: str, table: str, number: int) -> dict:
    """The first rows that broke a rule in the run that waits for a decision."""
    kept = _stopped(store, find(store, name))
    if not kept or table not in kept["tables"]:
        raise PipelineError("That run is not there any more.", "stale")
    draft = Draft(store)
    draft.now["tables"].update(kept["tables"])
    asked = rules.of(draft, table)
    if not 0 <= number < len(asked):
        raise PipelineError("There is no such rule.", "not_found")
    found = rules.check_table(draft, table, [asked[number]])["rules"][0]
    return {
        "rule": found["rule"],
        "rows": found["rows"],
        "columns": found["columns"],
        "examples": found["examples"],
    }


# ---- in pictures and words


def _boxes(store: Store, table: str) -> list[dict]:
    """The tables of the picture, each after those it is made from."""
    out = []
    for t in chain(store, table):
        entry, meta, way = store.table_entry(t), tables.table_meta(store, t), _way(store, t)
        log, made = tables.step_log(store, t), meta["options"].get("combine") or {}
        out.append(
            {
                "table": t,
                "way": "groups" if way == "combine" and made["how"] == "groups" else way,
                "from": _parents(meta),
                "source": meta["source"]["name"],
                "connection": meta["source"].get("remote", {}).get("connection")
                or _and(list(dict.fromkeys(s["connection"] for s in meta["source"].get("live", []))))
                or None,
                "rows": log[-1]["after"] if log else meta["rows"] if log is not None else None,
                "fixes": len(entry["steps"]),
                "rules": len(entry.get("rules", [])),
            }
        )
    return out


def in_words(
    store: Store,
    table: str,
    keep: int = KEEP,
    least: int = LEAST,
    changed_only: dict | None = None,
    answers: str | None = None,
) -> list[str]:
    """What a run does, one line per step. The same for the page, screen readers, the command line and assistants."""
    out, later, careful = (
        [],
        [],
        counted.least(store) is not None,
    )  # then no value that a person typed is said
    for t in chain(store, table):
        entry, meta, way = store.table_entry(t), tables.table_meta(store, t), _way(store, t)
        if way == "remote":
            source = meta["source"]["remote"]
            count = len(meta["columns"])
            columns = f"{count} {'column' if count == 1 else 'columns'}"
            rows = "some of the rows" if careful and source["where"] else source["where"] or "all rows"
            out.append(f"Copy {source['table']} from {source['connection']} as {t}: {columns}, {rows}")
            if how := (changed_only or {}).get(t):
                out[-1] += (
                    f". Only what changed by {how['changed']}: look back {_days(how['back'])}, compare the list of "
                    f"{_and(how['id'])}, and copy everything every {_days(how['full'])}"
                )
            later.append(t)
        elif way == "watched":
            kind, called = entry["place"]["kind"], meta["source"]["name"]
            again = f"the folder {called}, with its new and changed files," if kind == "folder" else called
            out.append(f"Read {again} as {t}, when something changed")
            later.append(t)
        elif way == "file":
            out.append(f"Take {t} as it is, from {meta['source']['name']}")
        elif way == "copy":
            out.append(f"Copy {meta['source']['copied']['table']} as {t}")
        elif way == "sql":
            out.append(f"Make {t} with its query on {_and(_parents(meta))}")
        elif way == LIVE:
            read = [f"{s['table']} of {s['connection']}" for s in meta["source"]["live"]]
            out.append(f"Make {t} with its query on {_and([*read, *_parents(meta)])}, with the rows of then")
            later.append(t)
        elif way == "reshape":
            out.append(f"Turn the rows and columns of {_and(_parents(meta))} into {t}")
        elif way == "combine" and meta["options"]["combine"]["how"] == "groups":
            out.append(f"Summarize {_and(_parents(meta))} as {t}")
        elif way == "combine":
            out.append(f"Combine {_and(_parents(meta))} as {t}")
        if entry["steps"]:
            out.append(f"Fix {t}: {'; '.join(tables.step_kind(s) for s in entry['steps'])}")
        said = [
            ("one of its rules" if careful else core.rule_words(r))
            + ("" if r.get("level") == "stop" else " (only a warning)")
            for r in entry.get("rules", [])
        ]
        if least and (t in later or t == table):
            said.insert(
                0, "at least half of the last rows" if least == 50 else f"at least {least}% of the last rows"
            )
        if said:
            out.append(f"Check {t}: {'; '.join(said)}")
    out.append(
        f"Replace {'all these tables' if len(later) > 1 or table not in later else table} at once. Keep the last "
        f"{keep} {'version' if keep == 1 else 'versions'}"
    )
    if answers:
        out.append(f"Ask the model {answers} about {table}, and write its answers to a file")
    return out


def _days(count: int) -> str:
    return "1 day" if count == 1 else f"{count} days"


def _and(words: list[str]) -> str:
    return " and ".join([", ".join(words[:-1]), words[-1]] if len(words) > 1 else words)


# ---- a table to train on


def fixed_copy(store: Store, table: str, progress: Progress = silent) -> str:
    """A copy that no pipeline changes, named after the day, for a split."""
    day = datetime.now().astimezone()
    base = f"{table[:50]} {day.day} {day:%b}"
    known, name, number = {t.lower() for t in store.manifest()["tables"]}, base, 2
    while name.lower() in known:
        name, number = f"{base} {number}", number + 1
    tables.save_copy(store, table, name, progress=progress)
    return name
