"""New names for columns. The name is a step of the table, so the file may keep its own, and what is saved about a
column follows it. Models keep the names they learned: a table or a file that calls a column otherwise is read with
those."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING

import polars as pl

from . import portable as core
from .portable import PipelineError
from .project import file_lock, read_json, write_json

if TYPE_CHECKING:
    from .project import Store


def check(number: int, step: dict) -> None:
    given = step["names"]
    if not isinstance(given, dict) or not all(isinstance(n, str) for pair in given.items() for n in pair):
        raise PipelineError(f'Step {number}: names must say old and new, such as {{"Income": "income"}}.')
    for old, new in given.items():
        if not new.strip():
            raise PipelineError(f"Step {number}: give '{old}' a name that is not empty.")
        if new.startswith("__") or old.startswith("__"):
            raise PipelineError(f"Step {number}: names starting with __ are reserved.")
        if new != new.strip() or len(new) > 200 or any(unicodedata.category(c) == "Cc" for c in new):
            raise PipelineError(
                f"Step {number}: '{new}' cannot be a name. Use at most 200 letters, without spaces around them or line "
                "breaks."
            )
    if twice := sorted({n for n in given.values() if list(given.values()).count(n) > 1}):
        raise PipelineError(f"Step {number}: several columns would be called {', '.join(twice)}.", "exists")


# ---- what follows when the steps of a table change


def _all_names(steps: list[dict], columns: Iterable[str]) -> dict[tuple, str]:
    """What every column is called after the steps. The key stays the same: the name in the file, or the name that a
    formula gave it first."""
    now: dict[tuple, str] = {("file", c): c for c in columns}
    for step in steps:
        if step.get("op") == "rename" and isinstance(step.get("names"), dict):
            now = {key: step["names"].get(n, n) for key, n in now.items()}
        elif step.get("op") == "derive" and step.get("name") and step["name"] not in now.values():
            number = sum(key[:2] == ("made", step["name"]) for key in now)
            now["made", step["name"], number] = step["name"]
    return now


def derived(steps: list[dict]) -> list[str]:
    """The columns that formulas make, by the names of today."""
    made: list[str] = []
    for step in steps:
        if step["op"] == "rename":
            made = [step["names"].get(c, c) for c in made]
        elif step["op"] == "derive" and step["name"] not in made:
            made.append(step["name"])
        elif step["op"] == "columns":
            made = core.in_order(made, step)
    return made


def _changes(before: dict[tuple, str], after: dict[tuple, str]) -> dict[str, str]:
    return {n: after[key] for key, n in before.items() if after.get(key, n) != n}


def changed(old: list[dict], new: list[dict], columns: Iterable[str]) -> dict[str, str]:
    """The columns that the new steps call otherwise than the old ones: {old name: new name}."""
    return _changes(_all_names(old, columns), _all_names(new, columns))


def settled(old: list[dict], new: list[dict], columns: list[str]) -> list[dict]:
    """The new steps of a table. One that was there before means the same columns as before, also when a new name that
    came before it is gone, or came."""
    if not any(s.get("op") == "rename" for s in [*old, *new]):
        return new
    out, left = [], list(enumerate(old))
    for step in new:
        place = next((i for i, (_, was) in enumerate(left) if was == step), None)
        if place is not None:
            at, _ = left.pop(place)
            was, now = _all_names(old[:at], columns), _all_names(out, columns)
            if other := _changes(was, now):
                step = core.rename_step(step, other)
                if step["op"] == "rename" and not step["names"]:
                    continue
            if step["op"] == "derive" and step["name"] in now.values() and step["name"] not in was.values():
                raise PipelineError(
                    f"A formula makes a new column {step['name']}, and another column would get this name again. Undo "
                    "the formula first, or rename its column.",
                    "exists",
                )
        out.append(step)
    return out


def follow(entry: dict, steps: list[dict], columns: list[str]) -> dict:
    """What is saved about the columns of a table, for those that these steps call otherwise than its steps do now."""
    new = changed(entry["steps"], steps, columns)
    if not new:
        return {}

    def name(column: str) -> str:
        return new.get(column, column)

    def renamed(settings: dict) -> dict:
        return {**settings, "against": name(settings["against"])} if settings.get("against") else settings

    out: dict = {"roles": {name(c): r for c, r in entry["roles"].items()}}
    if "columns" in entry.get("prep", {}):
        out["prep"] = {
            **entry["prep"],
            "columns": {name(c): renamed(s) for c, s in entry["prep"]["columns"].items()},
        }
    if known := entry.get("known_before"):
        out["known_before"] = {
            "target": name(known["target"]),
            "columns": [name(c) for c in known["columns"]],
        }
    if entry.get("independent"):
        out["independent"] = [name(c) for c in entry["independent"]]
    if entry.get("stands_for"):
        out["stands_for"] = {name(c): a for c, a in entry["stands_for"].items()}
    if kept := entry.get("endings"):
        out["endings"] = kept | {"column": name(kept["column"])}
    if entry.get("codes"):
        out["codes"] = {name(c): e for c, e in entry["codes"].items()}
    if entry.get("titles"):
        out["titles"] = {name(c): t for c, t in entry["titles"].items()}
    if entry.get("measures"):
        out["measures"] = {name(c): name(by) if by else by for c, by in entry["measures"].items()}
    if kept := entry.get("near"):
        out["near"] = kept | {k: name(kept[k]) for k in ("id", "name")}
    if entry.get("rules"):
        out["rules"] = [core.rename_rule(r, new) for r in entry["rules"]]
    if entry.get("answer_rules"):
        out["answer_rules"] = [
            r | {"when": core.rename_in_formula(r["when"], new)} if r.get("when") else r
            for r in entry["answer_rules"]
        ]
    if kept := entry.get("outcomes"):
        out["outcomes"] = kept | {"target": name(kept["target"])}
    if entry.get("aside"):
        from .overview import aside_after

        out["aside"] = aside_after(entry["aside"], new)
    return out


def charts_follow(store: Store, table: str, old: list[dict], new: list[dict], columns: list[str]) -> None:
    """Saved charts and dashboards use the names that its columns have after the new steps."""
    from . import chartmaker, dashboards

    if names := changed(old, new, columns):
        chartmaker.follow_names(store, table, names)
        dashboards.follow_names(store, table, names)


def there(steps: list[dict], columns: Iterable[str]) -> set[str]:
    """What the columns are called after the steps, with those that formulas make."""
    return set(_all_names(steps, columns).values())


def older_names(store: Store, table: str) -> dict[str, str]:
    """Names that columns of a table had before, and have no longer: {older name: name now}."""
    from .data import table_meta

    steps = store.table_entry(table)["steps"]
    if not any(s["op"] == "rename" for s in steps):
        return {}
    columns = table_meta(store, table)["columns"]
    now = _all_names(steps, columns)
    older = {
        was: now[key]
        for at in range(len(steps))
        for key, was in _all_names(steps[:at], columns).items()
        if now[key] != was
    }
    return {was: new for was, new in older.items() if was not in now.values()}


# ---- a table that is made again from others, whose columns may have new names since


def names_kept(store: Store, table: str) -> dict[str, list]:
    """Which column each name of today stands for, where that is not the one of the same name in the file. Kept with
    what is made from the table, because another column can get the name later."""
    from .data import table_meta

    now = _all_names(store.table_entry(table)["steps"], table_meta(store, table)["columns"])
    return {n: list(key) for key, n in now.items() if n != key[1] or key[2:] not in ((), (0,))}


def since(store: Store, table: str, kept: dict[str, list] | None) -> dict[str, str]:
    """What the names of an earlier day are called now, if that is something else: {name then: name now}. `kept` is what
    `names_kept` said on that day. Without it only a name that no column has any more is followed."""
    from .data import table_meta

    out = older_names(store, table)
    if kept is None:
        return out
    now = _all_names(store.table_entry(table)["steps"], table_meta(store, table)["columns"])
    then = {n: tuple(key) for n, key in kept.items()}
    for key in now:  # a name that needed no word that day stood for the first column with it
        then.setdefault(key[1], key)
    out |= {n: now[key] for n, key in then.items() if key in now}
    return {a: b for a, b in out.items() if a != b}


def kept_by(recipe: dict) -> dict[str, dict] | None:
    """What `names_kept` said about the tables of a saved recipe: {table: names}. None for one that was saved before
    this was kept: then nobody knows if a name was given before or after it."""
    named = recipe.get("named")
    # For a short time a reshaped table kept the names of its only table alone.
    flat = named is not None and "table" in recipe and not all(isinstance(v, dict) for v in named.values())
    return {recipe["table"]: named} if flat or (named == {} and "table" in recipe) else named


def unsure(store: Store, recipe: dict, made: dict[str, dict]) -> list[str]:
    """Names that an older recipe uses, and that another column had before. They are taken as they are today."""
    if kept_by(recipe) is not None:
        return []
    used = {(t, c) for entry in made.values() for t, c in entry["from"] if c is not None}
    out = []
    for table in sorted({t for t, _ in used} & store.manifest()["tables"].keys()):
        followed = since(store, table, None)
        other = {a for a, b in since(store, table, {}).items() if followed.get(a, a) != b}
        out += [f"{c} of {table}" for c in sorted(other) if (table, c) in used]
    return out


def pass_on(
    store: Store, name: str, kind: str, made: dict[str, dict], options: dict
) -> tuple[dict[str, str], dict[str, str]]:
    """For a table that is made again. A column whose source got a new name keeps its own name in the stored rows, so
    everything made from this table still finds it, and the new name comes as a step of this table.

    Returns {name the new rows would have: name to store} and the names of that step."""
    from .data import table_meta

    if name not in store.manifest()["tables"]:
        return {}, {}
    meta = table_meta(store, name)
    before, was = meta["source"].get("made"), meta["options"].get(kind)
    if not before or not was:
        return {}, {}
    kept = kept_by(was) or {}
    new = {t: since(store, t, kept.get(t)) for t in store.manifest()["tables"]}
    old_name, new_name = was.get("names"), options[kind].get("names")  # "where visit is 1"

    def about(entry: dict, then: bool) -> str:
        source, how = entry["from"], entry["how"]
        if then:
            source = [[t, new.get(t, {}).get(c, c)] for t, c in source]
            if old_name and new.get(was.get("table"), {}).get(old_name, old_name) == new_name:
                how = [
                    f"where {new_name} is {h.removeprefix(f'where {old_name} is ')}"
                    if h.startswith(f"where {old_name} is ")
                    else h
                    for h in how
                ]
        return json.dumps([source, how])

    places: dict[str, list[str]] = {}
    for column, entry in before.items():
        places.setdefault(about(entry, True), []).append(column)
    stored, given = {}, {}  # and what the column was called on its own when it was stored
    for column, entry in made.items():
        if not (there := places.get(about(entry, False))):
            continue
        old = there.pop(0)
        given[column] = before[old].get("called", old)
        if old != given[column] or about(before[old], True) != about(before[old], False):
            stored[column] = old
    if all(a == b for a, b in stored.items()) and not any(given[c] != c for c in stored):
        return {}, {}
    taken = {n.lower() for n in stored.values()}
    for column in made:
        if column not in stored:
            wanted, number = column, 2
            while wanted.lower() in taken:
                wanted, number = f"{column}_{number}", number + 1
            stored[column] = wanted
            taken.add(wanted.lower())
    steps, columns = store.table_entry(name)["steps"], list(stored.values())
    today = _all_names(steps, columns)
    step = {}
    for column, raw in stored.items():
        called = today["file", raw]
        if called != column and called == (given.get(column, raw)):  # not a name that somebody gave it here
            step[called] = column
    while clash := {b for b in step.values()} & (set(today.values()) - set(step)):
        step = {a: b for a, b in step.items() if b not in clash}
    return stored, step


def copied(store: Store, table: str) -> list[dict]:
    """What "Combine tables" wrote from one row of another table to many rows of this one, by the names of today."""
    from . import data

    meta = data.table_meta(store, table)
    now = core.names_after(store.table_entry(table)["steps"], meta["columns"])
    return [
        link | {k: [now.get(c, c) for c in link[k]] for k in ("by", "columns")}
        for link in meta["options"].get("copied", [])
    ]


# ---- giving a new name


def rename(
    store: Store, table: str, names: dict[str, str] | None = None, tidy: bool = False, revision=None
) -> dict:
    """Give columns new names, as a last step of the table. `tidy` proposes one for all others that need it. Says what
    followed and what has to be changed by hand."""
    from . import data

    found = plan(store, table, names, tidy)
    if found["names"]:
        steps = [*store.table_entry(table)["steps"], {"op": "rename", "names": found["names"]}]
        data.set_steps(store, table, steps, revision)
    return found


def plan(store: Store, table: str, names: dict[str, str] | None = None, tidy: bool = False) -> dict:
    """What new names would touch, before anything is saved."""
    from . import data

    entry = store.table_entry(table)
    columns = [*data.table_types(store, table), *renames_of_python(store, table)]
    columns = list(dict.fromkeys([*columns, *derived(entry["steps"])]))
    names = {a: b.strip() if isinstance(b, str) else b for a, b in (names or {}).items()}
    if absent := [c for c in names if c not in columns]:
        raise PipelineError(f"No column named {', '.join(map(repr, absent))}.", "column_missing")
    if tidy:
        left = tidy_names([names.get(c, c) for c in columns])
        names |= {c: left[n] for c in columns if (n := names.get(c, c)) in left}
    names = {a: b for a, b in names.items() if a != b}
    if names:
        check(len(entry["steps"]) + 1, {"names": names})
    stay = {c for c in columns if c not in names}
    if taken := sorted(stay & set(names.values())):
        raise PipelineError(
            f"There is already a column {' and '.join(taken)}. Choose another name.", "exists"
        )
    return {"table": table, "names": names, **_uses(store, table, set(names))}


def renames_of_python(store: Store, table: str) -> list[str]:
    """Columns that own Python code adds. Only the finished rows know them."""
    from . import data

    if not any(s["op"] == "python" for s in store.table_entry(table)["steps"]):
        return []
    return [c for c in data.scoped_scan(store, table)[0].collect_schema() if c != core.ROW]


def _uses(store: Store, table: str, columns: set[str]) -> dict:
    """What uses these columns: what follows a new name by itself, what does not, and what is made again."""
    from . import chartmaker, dashboards, data, queries, registry, sql, training

    entry, follows, by_hand = store.table_entry(table), [], []
    if not columns:
        return {"follows": [], "by_hand": [], "behind": [], "models": []}
    for name in sorted(columns & entry["roles"].keys()):
        follows.append(f"{name} keeps its use, {entry['roles'][name]}")
    if count := sum(bool(core.rule_columns(r) & columns) for r in entry.get("rules", [])):
        follows.append(f"{count} {'rule uses' if count == 1 else 'rules use'} it")
    own = entry.get("prep", {}).get("columns", {})
    about = [core.formula_columns(r["when"]) for r in entry.get("answer_rules", []) if r.get("when")]
    if count := sum(bool(names & columns) for names in about):
        follows.append(f"{count} {'rule' if count == 1 else 'rules'} for answers")
    if {*own, *(s["against"] for s in own.values() if s.get("against"))} & columns:
        follows.append("its settings in the preparation")
    if set(entry.get("codes", {})) & columns:
        follows.append("the names of its codes")
    if {n for pair in entry.get("measures", {}).items() for n in pair if n} & columns:
        follows.append("what was said about its measures")
    marked = {c: f"{c} " for c in columns}
    charts = [
        c["name"]
        for c in chartmaker.saved_charts(store)["charts"]
        if c["table"] == table and chartmaker.renamed(c["settings"], marked) != c["settings"]
    ]
    if charts:
        follows.append(f"{'the saved chart' if len(charts) == 1 else 'the saved charts'} {_and(charts)}")

    boards = dashboards.with_names(store, table, marked)
    if boards:
        named = _and([b["name"] for b in boards])
        follows.append(f"{'the dashboard' if len(boards) == 1 else 'the dashboards'} {named}")
    for board in boards:
        if shared := board["shared"]:
            text = f"The dashboard {board['name']} filters several tables by {_and(shared)}. Choose this filter again."
            by_hand.append({"what": "dashboard", "name": board["name"], "columns": shared, "text": text})

    def reads(text: str) -> list[str]:
        """The columns that a typed query on this table seems to name."""
        try:
            asked = {n.lower() for n in sql._check(text)}
        except PipelineError:
            return []
        if table.lower() not in asked:
            return []
        plain = re.sub(r"'(?:[^']|'')*'", "''", text)  # what stands in single quotes is a value
        return sorted(c for c in columns if re.search(rf"(?<!\w){re.escape(c)}(?!\w)", plain, re.IGNORECASE))

    for name, kept in queries.queries(store)["saved"].items():
        if found := reads(kept["sql"]):
            by_hand.append(
                {
                    "what": "query",
                    "name": name,
                    "columns": found,
                    "text": f"The saved query {name} uses {_and(found)}.",
                }
            )
    behind: list[str] = []
    known = {t: data.table_meta(store, t)["source"] for t in store.manifest()["tables"]}
    for other in _made_from(known, table):
        behind.append(other)
        if table not in _sources(known[other]):  # made from one of those, so it gets the new names after them
            continue
        options = data.table_meta(store, other)["options"]
        typed = options.get("sql") if not {"combine", "reshape"} & options.keys() else None
        if typed and (found := reads(typed)):
            text = f"The query behind the table {other} uses {_and(found)}."
            by_hand.append({"what": "table", "name": other, "columns": found, "text": text})
    code = store.path / "steps.py"
    for name, info in store.manifest()["tables"].items():
        source = data.table_meta(store, name)["source"]
        ours = name == table or table in source.get("inputs", {})
        functions = [s["function"] for s in info["steps"] if s["op"] == "python"] if ours else []
        written = code.read_text(encoding="utf-8", errors="replace") if functions and code.is_file() else ""
        found = sorted(c for c in columns if re.search(rf"(['\"]){re.escape(c)}\1", written))
        if found and name != table:  # a function that runs before the new name still sees the old one
            text = f"steps.py names {_and(found)}, and {_and(functions)} runs on the table {name}."
            by_hand.append({"what": "code", "name": name, "columns": found, "text": text})
    models, runs = [], {r["id"] for r in training.list_runs(store) if r["table"] == table}
    for model in registry.list_models(store):
        for version in model["versions"]:
            if version["run"] in runs:
                models.append(f"{model['name']}, version {version['version']}")
    return {"follows": follows, "by_hand": by_hand, "behind": behind, "models": models}


def _sources(source: dict) -> set[str]:
    return {*source.get("inputs", {}), *source.get("made_from", {})}


def _made_from(known: dict[str, dict], table: str) -> list[str]:
    """The tables that were made from this one, also through others, in the order in which to make them again."""
    found: set[str] = {table}
    while more := {t for t, s in known.items() if t not in found and _sources(s) & found}:
        found |= more
    out: list[str] = []
    left = [t for t in known if t in found and t != table]
    while left:
        ready = [t for t in left if not _sources(known[t]) & (set(left) - {t})] or left[:1]
        out += ready
        left = [t for t in left if t not in ready]
    return out


def _and(words: list[str]) -> str:
    return " and ".join(filter(None, [", ".join(words[:-1]), words[-1]]))


# ---- names to propose


def tidy_names(columns: list[str]) -> dict[str, str]:
    """All names in small letters, with _ in place of spaces and signs: {name now: new name}, without those that stay."""
    out: dict[str, str] = {}
    taken: set[str] = set()
    plain = {c: _plain(c) for c in columns}
    for column in sorted(columns, key=lambda c: plain[c] != c):  # one that is tidy already keeps its name
        name, number = plain[column], 2
        while name in taken:
            name, number = f"{plain[column]}_{number}", number + 1
        taken.add(name)
        out[column] = name
    return {c: out[c] for c in columns if out[c] != c}


def _plain(name: str) -> str:
    name = re.sub(r"(?<=[a-z\d])(?=[A-Z][a-z])", "_", name)
    for sign, word in (("%", " pct "), ("#", " number "), ("&", " and ")):
        name = name.replace(sign, word)
    name = re.sub(r"\W+", "_", name.lower()).strip("_")
    if not name:
        return "column"
    return f"c_{name}" if name[0].isdigit() else name


# ---- rows for a model, which keeps the names it learned

ANSWERS = "renamed.json"  # {"churn@3": {columns of the file: {name in the file: name of the model}}}
LOOK_AT = 100_000  # rows, to see whether a column can be the one of the model


def for_model(
    store: Store, table: str, wanted: Iterable[str], given: dict[str, str] | None = None
) -> dict[str, str]:
    """Which columns of a table a model finds under another name: {name in its file: name of the model}. That is what
    was `given`, and what a new name of the table itself says. Nothing is guessed."""
    from . import data

    columns = data.table_meta(store, table)["columns"]
    in_file = core.names_before(store.table_entry(table)["steps"], columns)
    out = {a if a in columns else in_file.get(a, a): b for a, b in (given or {}).items()}
    held = dict(in_file)  # today's names come before older ones
    steps = store.table_entry(table)["steps"]
    for at in range(len(steps), -1, -1):
        for key, name in _all_names(steps[:at], columns).items():
            if key[0] == "file":
                held.setdefault(name, key[1])
    for name in wanted:
        if name not in columns and name in held and name not in out.values() and held[name] not in out:
            out[held[name]] = name
    return out


def as_learned(lf: pl.LazyFrame, names: dict[str, str] | None, inputs: dict[str, str]) -> pl.LazyFrame:
    """Rows with the names that a model learned. Refuses a column that cannot be the one of the model."""
    if not names:
        return lf
    schema = lf.collect_schema()
    if absent := [c for c in names if c not in schema]:
        raise PipelineError(f"No column named {', '.join(map(repr, absent))}.", "column_missing")
    if unknown := [c for c in names.values() if c not in inputs]:
        raise PipelineError(
            f"The model has no input named {', '.join(map(repr, unknown))}. Its inputs: {', '.join(inputs)}.",
            "usage",
        )
    if len(set(names.values())) < len(names):
        raise PipelineError("Two columns cannot stand for the same input of the model.", "usage")
    if taken := [b for b in names.values() if b in schema and b not in names]:
        raise PipelineError(f"These rows have a column {_and(taken)} already.", "exists")
    for column, wanted in names.items():
        if why := _unlike(lf, schema, column, inputs[wanted]):
            raise PipelineError(f"{column} cannot be used as {wanted}: {why}.", "type_mismatch")
    # The other way round, for two columns that swap their names, is what `rename` does too.
    return lf.rename(names)


def _unlike(lf: pl.LazyFrame, schema: pl.Schema, column: str, kind: str) -> str | None:
    """Why a column cannot hold what a model learned as this type."""
    some = lf.select(core.ROW, column).head(LOOK_AT)
    if kind not in core.WORD_TYPES:
        lost = core.cast_failures(some, {column: kind}).get(column)
        if not lost:
            return None
        example = lost["examples"][0]["value"] if lost["examples"] else None
        shown = f", such as {example!r}" if example is not None else ""
        return f"{lost['count']:,} of its values are not {core.TYPES[kind]}{shown}"
    if kind in core.TEXT_TYPES:
        return None
    for other, words in (("number", "numbers with decimals"), ("date", "dates")):
        if schema[column].is_temporal() and other == "date":
            return f"the model learned labels, and it holds {words}"
        if schema[column].is_temporal() or core.cast_failures(some, {column: other}):
            continue
        values = some.select(core.cast_expr(column, other, schema[column])).collect().to_series().drop_nulls()
        if len(values) and (other == "date" or (values != values.round(0)).any()):
            return f"the model learned labels, and it holds {words}"
    return None


def key_of(folder: Path) -> str:
    """A version of a model, by its folder in the project."""
    return f"{folder.parent.name}@{folder.name}"


def proposals(
    store: Store, table: str, inputs: dict[str, str], shapes: dict, given: dict[str, str] | None = None
) -> dict:
    """The inputs of a model that a table lacks, each with a column that may be the same one. `shapes` are how the values
    looked in training, if the model was registered. Nothing is matched by itself."""
    from . import data, registry
    from .check import similar_names

    now, lf = data.names_now(store, table), data.source_scan(store, table)
    names, schema = for_model(store, table, inputs, given), lf.collect_schema()
    there = {names.get(c, c) for c in now} | set(derived(store.table_entry(table)["steps"]))
    missing = [c for c in inputs if c not in there]
    spare = {n: c for c, n in now.items() if c not in inputs and c not in names}
    similar, found = [], []
    for name in missing:
        best = None
        for candidate in similar_names(name, list(spare)):
            similar.append(candidate)
            column = spare[candidate]
            if _unlike(lf, schema, column, inputs[name]):
                continue
            alike = None
            if name in shapes:
                values = lf.select(core.cast_expr(column, inputs[name], schema[column])).head(LOOK_AT)
                judged = registry._compare_shape(name, shapes[name], values.collect().to_series(), 0.1, 0.25)
                alike = None if judged.get("psi") is None else judged["status"] != "alert"
            rank = (alike is True, candidate.lower() == name.lower(), alike is None)
            if best is None or rank > best[0]:
                best = rank, {"column": name, "candidate": candidate, "similar_values": alike}
        if best and best[1]["candidate"] not in [f["candidate"] for f in found]:
            found.append(best[1])
    return {"missing": missing, "similar": list(dict.fromkeys(similar)), "same": found, "names": names}


def _layout(columns: Iterable[str]) -> str:
    return hashlib.sha256("\n".join(sorted(c for c in columns if c != core.ROW)).encode()).hexdigest()[:16]


def remembered(store: Store, model: str, columns: Iterable[str]) -> dict[str, str]:
    """What was said before about files with exactly these columns, for this version of a model."""
    path = store.path / ANSWERS
    return read_json(path).get(model, {}).get(_layout(columns), {}) if path.is_file() else {}


def remember(store: Store, model: str, columns: Iterable[str], names: dict[str, str]) -> None:
    """Keep an answer for files with these columns. No names take it back."""
    path, layout = store.path / ANSWERS, _layout(columns)
    with file_lock(store.path / ".renamed.lock"):
        known = read_json(path) if path.is_file() else {}
        if not names:
            if known.get(model, {}).pop(layout, None):
                write_json(path, known)
        elif known.get(model, {}).get(layout) != names:
            known.setdefault(model, {})[layout] = names
            write_json(path, known)


def for_version(
    store: Store,
    model: str,
    lf: pl.LazyFrame,
    inputs: dict[str, str],
    given: dict | None,
) -> pl.LazyFrame:
    """`as_learned` for a registered version. What is `given` is remembered for rows with the same columns."""
    columns = lf.collect_schema().names()
    names = given or remembered(store, model, columns)
    out = as_learned(lf, names, inputs)
    if given:
        remember(store, model, columns, names)
    return out
