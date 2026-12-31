"""Saved things (library.py) in a project: what a table offers to save, whether something saved fits a table, and using
it. Columns of fixes can have other names in another table; those of a preparation are found by their exact name."""

from __future__ import annotations

from typing import Any

import polars as pl

from . import data as tables
from . import library, networks, portable_forecast, several
from . import portable as core
from .check import similar_names
from .formulas import KINDS as KIND_WORDS
from .formulas import kind_of
from .library import ANY, stamp
from .portable import ROW, PipelineError
from .project import Store, digest
from .report import step_told

LOOK_AT = 1000  # rows that show what saved fixes give
SHOWN = 5
# These work on a column of any kind.
_ANY_KIND = {"drop_missing", "dedupe"}

# ---------------------------------------------------------------- what can be saved


def _kinds_at(store: Store, table: str, at: int) -> dict[str, str]:
    lf = tables.rows_at(store, table, at)[0]
    return {c: kind_of(t) for c, t in lf.collect_schema().items() if c != ROW}


def fixes_of(store: Store, table: str, which: list[int] | None = None) -> dict:
    """The fixes of a table, or those with these numbers, counted from 1, as they can be saved."""
    steps = store.table_entry(table)["steps"]
    if not steps:
        raise PipelineError(f"{table} has no fixes and no new columns yet.")
    which = (
        sorted(set(which))
        if which
        else [n for n, s in enumerate(steps, 1) if s["op"] not in ("python", "cell") and not s.get("alone")]
    )
    if wrong := [n for n in which if not isinstance(n, int) or not 1 <= n <= len(steps)]:
        raise PipelineError(f"{table} has no fix {wrong[0]}. It has {len(steps)}.", "not_found")
    chosen = [library.plain_step(steps[n - 1]) for n in which]
    free = {c for s in chosen if s["op"] in _ANY_KIND for c in core.step_columns(s) or ()}
    free -= {c for s in chosen if s["op"] not in _ANY_KIND for c in core.step_columns(s) or ()}
    kinds: dict[str, str] = {}
    for column, first in library.needs(chosen).items():
        known = _kinds_at(store, table, which[first] - 1)
        kinds[column] = ANY if column in free else known.get(column, ANY)
    return {"steps": chosen, "columns": kinds}


def preparation_of(store: Store, table: str, prep: dict | str | None = None) -> dict:
    """The preparation of a table, or these settings for it."""
    entry = store.table_entry(table)
    settings = core.check_prep(
        core.AUTO_PREP if prep == "auto" else entry.get("prep", {}) if prep is None else prep
    )
    schema = tables.scoped_scan(store, table)[0].collect_schema()
    named = [*settings["columns"], *core.compared_with(settings, settings["columns"]).values()]
    kinds = {c: kind_of(schema[c]) if c in schema else ANY for c in dict.fromkeys(named)}
    return {"prep": settings, "columns": kinds}


def search_of(store: Store, model: str, search: dict | None = None, params: dict | None = None) -> dict:
    """Values to try for a model, as they can be saved."""
    out = {"model": model, "task": store.manifest()["task"], "params": dict(params or {})}
    out["search"] = {k: v for k, v in (search or {}).items() if k != "saved"}
    if model == "custom_network":
        network = out["params"].pop("network", None)
        if not network:
            raise PipelineError(
                "Say for which drawing these values are, with the setting network.", "network"
            )
        out["drawing"] = drawing(networks.get_network(store, network)["graph"])
    return out


def search_of_run(store: Store, run_id: str) -> dict:
    """What `search_of` is asked for to keep the values that a run tried."""
    from . import tuning
    from .training import get_run

    run = get_run(store, run_id)
    if not (hunt := run.get("tuning")):
        raise PipelineError(f"{run_id} did not search for settings. Train with --search first.", "usage")
    search = {k: v for k, v in hunt["asked"].items() if v}
    if hunt["auto"]:
        spaces = list(hunt["space"].values())
        ways = {k: v for k, v in spaces[0].items() if k.startswith("prep.")}
        search |= {"models": list(hunt["space"])}
        params, task, table = {}, run["task"], tuning.Table(**hunt.get("table", {}))
        for kind, stays in hunt.get("fixed", {}).items():  # what all kinds aim for is said once
            params |= {k if k in tuning.AIMS else f"{kind}.{k}": v for k, v in stays.items()}
        for kind, space in hunt["space"].items():
            own, stays = {k: v for k, v in space.items() if k not in ways}, hunt.get("fixed", {}).get(kind)
            usual = {k: tuning.shown(v) for k, v in tuning.usual_space(kind, task, stays, table).items()}
            if own != {k: v for k, v in usual.items() if f"{kind}.{k}" not in params}:
                ways |= {f"{kind}.{k}": v for k, v in own.items()}
        search |= {"space": ways} if ways else {}
        return {"model": "auto", "search": search, "params": params}
    [(model, space)] = hunt["space"].items()
    stays = hunt.get("stays")
    if stays is None:  # a run from before this was written down
        stays = {k: v for k, v in run["spec"]["params"].items() if k not in space and k != "network"}
    if model == "custom_network":
        stays = {**stays, "network": run["spec"]["params"]["network"]}
    return {"model": model, "search": {**search, "space": space}, "params": stays}


def report_of(store: Store, texts: str | list[str] | None = None) -> dict:
    """The open report as a pattern."""
    found = several.template(store, texts)
    if not found["entries"]:
        left = (
            " Its results belong to a run or a picture, which no other project has."
            if "left_out" in found
            else ""
        )
        raise PipelineError(f"There is nothing in this report to use elsewhere.{left}", "empty")
    return found


def summary_of(store: Store, sql: str, table: str | None = None, tables_: list[str] | None = None) -> dict:
    """A summary in SQL of the rows of a table, as it can be saved."""
    kinds: dict[str, str] = {}
    for name in tables_ or [table or ""]:
        found = tables.scoped_scan(store, name)[0].collect_schema()
        kinds |= {c: kind_of(t) for c, t in found.items() if c != ROW}
    return {"sql": sql, "columns": kinds}


def drawing(graph: dict) -> str:
    """The same for two drawings with the same blocks and arrows, wherever the blocks stand."""

    def bare(nodes: list[dict]) -> list[dict]:
        return [{k: v for k, v in n.items() if k not in ("x", "y", "label")} for n in nodes]

    blocks = {k: {**b, "nodes": bare(b["nodes"])} for k, b in (graph.get("blocks") or {}).items()}
    return digest([bare(graph["nodes"]), graph["edges"], blocks], 16)


def content_of(store: Store, kind: str, **given: Any) -> dict:
    ways = {"fixes": fixes_of, "preparation": preparation_of, "search": search_of, "report": report_of}
    ways["summary"] = summary_of
    if kind not in ways:
        raise PipelineError("Blocks are saved from the drawing they are in. Choose them there.", "usage")
    return ways[kind](store, **given)


def look(store: Store, kind: str, **given: Any) -> dict:
    """What would be saved, in words, and the values that would leave the project. Nothing is saved."""
    content = content_of(store, kind, **given)
    found = library.look(kind, content)
    out = {**told(kind, found["content"]), "values": found["values"], "names": library.names(kind)}
    return out | {k: content[k] for k in ("left_out", "written") if content.get(k)}


def save(store: Store, kind: str, name: str, note: str = "", **given: Any) -> dict:
    """Keep something of this project for all projects."""
    made = library.save(kind, name, content_of(store, kind, **given), note)
    if not made.get("unchanged"):
        store.audit("saved for all projects", kind=kind, name=made["name"], version=made["version"])
    return made


# ---------------------------------------------------------------- what is saved


def _said(value: Any) -> str:
    if isinstance(value, dict) and set(value) == {"from", "to"}:
        return f"{value['from']:g} to {value['to']:g}"
    return ", ".join(map(str, value)) if isinstance(value, list) else str(value)


def told(kind: str, content: dict) -> dict:
    """The content in words, and the columns it needs."""
    if kind == "fixes":
        words = [step_told(s) for s in content["steps"]]
    elif kind == "preparation":
        usual, prep = {**core.DEFAULT_PREP, **core.MORE_PREP}, content["prep"]
        words = [f"{k}: {v}" for k, v in prep.items() if k != "columns" and v != usual[k]]
        words += [
            f"{c}: {', '.join(f'{k} {v}' for k, v in own.items())}" for c, own in prep["columns"].items()
        ]
        words = words or ["the standard settings"]
    elif kind == "search":
        search = content["search"]
        words = [f"{k}: {_said(v)}" for k, v in (search.get("space") or {}).items()]
        words += [f"{k}: {_said(v)}" for k, v in search.items() if k != "space"]
        words += [f"{k} stays {_said(v)}" for k, v in content["params"].items()]
    elif kind == "summary":
        words = [content["sql"]]
    elif kind == "report":
        asked = {t: ANY for t in several.tables_of(content)}
        return {"words": several.in_words(content), "needs": asked}
    else:
        words = [f"{len(content['nodes']) - 2} parts"]
    return {"words": words, "needs": content.get("columns", {})}


def entry(kind: str, ref: str) -> dict:
    """One saved thing with its content in words."""
    found = library.get(kind, ref)
    return {**found, **told(kind, found), "values": library.KINDS[kind].values(found)}


def listed(kind: str | None = None, store: Store | None = None, table: str | None = None) -> list[dict]:
    """Everything saved, newest version of each, without its content. With a table, also whether it fits."""
    keep = (
        "kind",
        "name",
        "version",
        "versions",
        "created",
        "note",
        "checksum",
        "damaged",
        "why",
        "model",
        "task",
    )
    out = []
    for one in library.saved(kind):
        line = {k: one[k] for k in keep if k in one}
        if not one.get("damaged"):
            line |= told(one["kind"], one)
            if store and table and one["kind"] in ("fixes", "preparation", "summary"):
                line["missing"] = missing(store, table, one)
        out.append(line)
    return out


def missing(store: Store, table: str, found: dict) -> list[str]:
    """Columns that a saved thing names and a table does not have under that name."""
    schema = tables.scoped_scan(store, table)[0].collect_schema()
    return [c for c in found["columns"] if c not in schema]


# ---------------------------------------------------------------- saved fixes in a table


def _without(steps: list[dict], name: str) -> list[dict]:
    return [s for s in steps if s.get("saved", {}).get("name") != name]


def matches(store: Store, table: str, ref: str, instead: bool = False) -> dict:
    """Which columns of a table saved fixes would use: {column: {kind, found, choices}}. `found` is the column of that
    name or, when there is none, the most similar one of the right kind: a suggestion that somebody has to accept."""
    found, have = entry("fixes", ref), _schema(store, table, found_name(ref) if instead else None)
    out = {}
    for column, kind in found["columns"].items():
        choices = [c for c, k in have.items() if _fits(kind, k)]
        near = [column] if column in choices else similar_names(column, choices)[:1]
        out[column] = {
            "kind": kind,
            "same": column in choices,
            "found": (near or [None])[0],
            "choices": choices,
        }
    made = [c for c in _made(found["steps"]) if c in have]
    return {**found, "columns": out, "taken": made}


def found_name(ref: str) -> str:
    return library.split_name(ref)[0]


def _schema(store: Store, table: str, without: str | None) -> dict[str, str]:
    if without is None:
        schema = tables.scoped_scan(store, table)[0].collect_schema()
        return {c: kind_of(t) for c, t in schema.items() if c != ROW}
    return {c: kind_of(t) for c, t in _rows(store, table, without).schema.items() if c != ROW}


def _rows(store: Store, table: str, without: str | None) -> pl.DataFrame:
    """The first rows of a table as saved fixes would get them: with all fixes, or those before the ones that came from
    the same saved thing."""
    steps = store.table_entry(table)["steps"]
    if without is None or _without(steps, without) == steps:
        return tables.scoped_scan(store, table)[0].head(LOOK_AT).collect()
    first = next(i for i, s in enumerate(steps) if s.get("saved", {}).get("name") == without)
    return tables.rows_at(store, table, first)[0].head(LOOK_AT).collect()


def _fits(wanted: str, kind: str) -> bool:
    return wanted in (ANY, kind) or {wanted, kind} == {"date", "time"}


def _made(steps: list[dict]) -> list[str]:
    """New columns of these fixes, by the names they have when they are made."""
    needed, out = library.needs(steps), []
    for step in steps:
        fresh = [step["name"]] if step["op"] == "derive" else list(step.get("names", {}).values())
        out += [c for c in fresh if c not in out and c not in needed]
    return out


def renamed(steps: list[dict], names: dict[str, str]) -> list[dict]:
    """The same fixes for a table that calls its columns otherwise. `names` holds the columns they need and those they
    make: {name in the saved fixes: name in the table}."""
    now, out = dict(names), []
    for step in steps:
        new = core.rename_step(step, now)
        if step["op"] == "rename":
            new["names"] = {now.get(a, a): names.get(b, b) for a, b in step["names"].items()}
            new["names"] = {a: b for a, b in new["names"].items() if a != b}
            for a, b in step["names"].items():  # from here on, the old name means nothing any more
                now.pop(a, None)
                now[b] = names.get(b, b)
            if not new["names"]:
                continue
        out.append(new)
    return out


def use_fixes(
    store: Store,
    table: str,
    ref: str,
    names: dict[str, str] | None = None,
    instead: bool = False,
    save: bool = True,
    revision: int | None = None,
) -> dict:
    """Put a copy of saved fixes behind the fixes of a table. `names` says which column stands for one they need, or
    what a new column is to be called: {name in the saved fixes: name in the table}. `instead` replaces the ones that
    came from the same saved fixes before, in their place. Without `save`, only shows what they give in some rows."""
    found, names = library.get("fixes", ref), dict(names or {})
    steps, old = found["steps"], store.table_entry(table)["steps"]
    gone = found["name"] if instead else None
    have = _schema(store, table, gone)
    needed, made = found["columns"], _made(steps)
    if unknown := [c for c in names if c not in needed and c not in made]:
        raise PipelineError(f"These fixes neither need nor make a column {unknown[0]}.", "column_missing")
    for column, kind in needed.items():
        chosen = names.setdefault(column, column)
        if chosen not in have:
            near = similar_names(chosen, [c for c, k in have.items() if _fits(kind, k)])
            hint = f" Perhaps {near[0]}?" if near else ""
            raise PipelineError(
                f"{found['name']} needs a column {column}, and {table} has none called {chosen}.{hint} Say which one "
                "is meant.",
                "column_missing",
                [{"column": column, "kind": kind, "similar": near}],
            )
        if not _fits(kind, have[chosen]):
            raise PipelineError(
                f"{found['name']} needs {KIND_WORDS[kind]} for {column}, and {chosen} holds {KIND_WORDS[have[chosen]]}. "
                "Choose another column, or change its type first.",
                "type_mismatch",
            )
    if twice := sorted({c for c in needed if list(names[n] for n in needed).count(names[c]) > 1}):
        raise PipelineError(f"{' and '.join(twice)} cannot both be the column {names[twice[0]]}.", "usage")
    given = {n for c, n in names.items() if c in needed}
    at = next((i for i, s in enumerate(old) if gone and s.get("saved", {}).get("name") == gone), len(old))
    left = _without(old, gone) if gone else old
    later = set(_made(left[at:]))
    for column in made:
        called = names.setdefault(column, column)
        if called in later or (called in have and not (called in given and _only_renames(steps, column))):
            raise PipelineError(
                f"{table} already has a column {called}. Give the new one of {found['name']} another name.",
                "exists",
                [{"column": column, "made": True}],
            )
    if len({names[c] for c in made}) < len(made):
        raise PipelineError("Two new columns cannot have the same name.", "usage")
    there = {*have, *names.values()}  # an order can name columns that this table does not have
    new = [_order_of(s, there) for s in renamed(steps, names)]
    new = [{**s, "saved": stamp(found)} for s in new if s]
    after = [*left[:at], *new, *left[at:]]
    tables.check_steps(after, store.table_entry(table)["roles"], store.manifest()["task"], kept=old)
    if save:
        log = tables.set_steps(store, table, after, revision)
        return {"steps": log, "added": len(new), "saved": stamp(found), "names": names}
    rows = _rows(store, table, gone)
    done, log = core.apply_steps(rows, new)
    touched = [*dict.fromkeys([*(names[c] for c in needed), *(names[c] for c in made)])]
    shown = done.select([c for c in touched if c in done.columns]).unique(maintain_order=True).head(SHOWN)
    return {
        "words": [step_told({**s, "saved": None}, store) for s in new],
        "rows": tables.json_rows(shown),
        "removed": sum(e["before"] - e["after"] for e in log),
        "looked_at": rows.height,
        "names": names,
    }


def _order_of(step: dict, there: set[str]) -> dict | None:
    """A step that orders columns, with those that are there. None when none of them is."""
    if step["op"] != "columns":
        return step
    named = {k: [c for c in step.get(k, []) if c in there] for k in ("order", "leave_out")}
    named = {k: v for k, v in named.items() if v}
    return {"op": step["op"], **named} if named else None


def _only_renames(steps: list[dict], column: str) -> bool:
    """Whether a new name comes from a rename alone, so that a table may have it already."""
    return not any(s["op"] == "derive" and s["name"] == column for s in steps)


# ---------------------------------------------------------------- saved preparations


def _original(kind: str, ref: str | dict) -> dict | None:
    """What a name or a stamp means. None for a stamp whose saved thing is gone or another one by now: then what came
    with the stamp is the copy that counts."""
    if isinstance(ref, str):
        return library.get(kind, ref)
    if not isinstance(ref, dict) or not {"name", "version", "checksum"} <= ref.keys():
        raise PipelineError(
            "saved must be a name such as customers@3, or name, version and checksum.", "usage"
        )
    try:
        found = library.get(kind, f"{ref['name']}@{ref['version']}")
    except PipelineError:
        return None
    return found if found["checksum"] == ref["checksum"] else None


def _mark(ref: str | dict, found: dict | None, changed: bool) -> dict:
    kept = stamp(found or ref)
    return {**kept, "changed": True} if changed or (found is None and ref.get("changed")) else kept


def split_prep(prep: dict | str | None) -> tuple[dict | str | None, dict | None]:
    """Settings, and the stamp of the saved preparation they came from. A preparation is "auto", settings by name, the
    name of a saved one, or settings with `saved`, whose own values win. The stamp then says that they differ."""
    ref = prep.get("saved") if isinstance(prep, dict) else prep
    if ref in (None, "auto"):
        return prep, None
    own = {k: v for k, v in prep.items() if k != "saved"} if isinstance(prep, dict) else {}
    found = _original("preparation", ref)
    if found and isinstance(ref, str) and own.get("columns"):  # said by hand: on top of those that are saved
        columns = dict(found["prep"]["columns"])
        own["columns"] = columns | {c: {**columns.get(c, {}), **s} for c, s in own["columns"].items()}
    settings = core.check_prep({**(found["prep"] if found else {}), **own})
    return settings, _mark(ref, found, found is not None and settings != found["prep"])


def fitting(settings: dict, columns: list[str]) -> tuple[dict, list[str]]:
    """Settings of a saved preparation without those for columns that are not there, and these columns."""
    absent = [c for c in settings.get("columns", {}) if c not in columns]
    own = {c: s for c, s in settings.get("columns", {}).items() if c in columns}
    return {**settings, "columns": own}, absent


def comparable(settings: dict, there: list[str]) -> tuple[dict, dict[str, str]]:
    """Settings of a saved preparation without comparisons within a group that is no column here, and these: the
    number with the column that is missing."""
    lost = {
        c: s["against"]
        for c, s in settings.get("columns", {}).items()
        if s.get("against") and s["against"] not in there
    }
    own = {
        c: {k: v for k, v in s.items() if c not in lost or k not in ("against", "against_rows")}
        for c, s in settings.get("columns", {}).items()
    }
    return {**settings, "columns": {c: s for c, s in own.items() if s or c not in lost}}, lost


def for_columns(
    settings: dict, mark: dict, columns: list[str], table: str, there: list[str]
) -> tuple[dict, list[str]]:
    """The settings of a saved preparation for a model with these inputs, and what its notes say about them. `there`:
    all columns of the table."""
    settings, absent = fitting(settings, columns)
    settings, lost = comparable(settings, there)
    notes = [f"Used the saved preparation {mark_words(mark)}."]
    if absent:
        notes.append(
            f"The saved preparation {mark['name']} has settings for {', '.join(absent)}, which "
            f"{'is not an input' if len(absent) == 1 else 'are no inputs'} from {table} here. They were left out."
        )
    notes += [
        f"The saved preparation {mark['name']} compares {number} with others of the same {group}. {table} has no "
        f"column {group}, so {number} is not compared."
        for number, group in lost.items()
    ]
    return settings, notes


def mark_words(mark: dict) -> str:
    return f"{mark['name']}, version {mark['version']}" + (", with changes" if mark.get("changed") else "")


# ---------------------------------------------------------------- saved values to try


def split_search(model: str, task: str, params: dict | None, search: Any) -> tuple[dict, Any, dict | None]:
    """The settings that stay, the search, and the saved values it came from. A search is true, settings by name, the
    name of saved values, or settings with `saved`, whose own values win."""
    ref = search.get("saved") if isinstance(search, dict) else search
    if ref is None or isinstance(ref, bool) or (ref is search and not isinstance(ref, str)):
        return dict(params or {}), search, None
    own = {k: v for k, v in search.items() if k != "saved"} if isinstance(search, dict) else {}
    found = _original("search", ref)
    if found is None:
        return dict(params or {}), own, {"mark": _mark(ref, None, False)}
    if found["model"] != model:
        label = core.MODELS.get(found["model"], {}).get("label", found["model"])
        raise PipelineError(f"These values are for {label}, not for {model}: {found['name']}.", "usage")
    if found["task"] != task:
        raise PipelineError(f"These values are for {found['task']}, and this project is {task}.", "usage")
    given = dict(params or {})
    now = {**found["search"], **own}
    if "space" not in own:  # with a space of its own, a request says everything itself
        given = {**found["params"], **given}
        if "space" in now:
            now["space"] = {k: v for k, v in now["space"].items() if k not in (params or {})}
    kept = {k: v for k, v in given.items() if k != "network"}
    if model == "auto":
        same = _each(task, kept, now) == _each(task, found["params"], found["search"])
    else:
        same = now == found["search"] and _full(model, task, kept) == _full(model, task, found["params"])
    return given, now, {**found, "mark": _mark(ref, found, not same)}


def _each(task: str, params: dict, search: dict) -> tuple:
    """What a search over several kinds of models does. A page names every setting of a kind, a command only some."""
    from . import tuning

    plan = tuning.plan("auto", task, params, search, 0)
    stays = {kind: _full(kind, task, plan.own.get(kind, {})) for kind in plan.models}
    limits = plan.trials, plan.minutes, plan.trial_seconds, plan.no_better
    return *limits, plan.prefer, plan.stack, sorted(plan.models), plan.space, stays


def _full(model: str, task: str, params: dict) -> dict:
    """The settings with the usual ones filled in, because a page sends all of them and a command only some."""
    if model == "custom_network":
        return params
    if task == "forecasting":
        return portable_forecast.check_forecaster(model, params)
    return core.check_model(model, task, params)


def check_drawing(found: dict | None, graphs: dict[str, dict]) -> None:
    if found and "drawing" in found and [drawing(g) for g in graphs.values()] != [found["drawing"]]:
        raise PipelineError(
            f"The values {found['name']} are for another drawing. Values to try belong to the blocks of one network.",
            "network",
        )


# ---------------------------------------------------------------- newer versions


def newer(store: Store, table: str) -> dict:
    """Saved things that this table uses and that have a newer version: {kind: {name: number}}."""
    info, out = store.table_entry(table), {}
    marks = {s["saved"]["name"]: s["saved"] for s in info["steps"] if "saved" in s}
    fixes = {n: v for n, m in marks.items() if (v := library.newer("fixes", m))}
    if fixes:
        out["fixes"] = fixes
    if v := library.newer("preparation", mark := info.get("prep_from")):
        out["preparation"] = {mark["name"]: v}
    return out
