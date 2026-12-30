"""What a user keeps for all projects: fixes with new columns, preparations, values to try, blocks of networks, and
reports as patterns.

Each kind has a folder in the user's home folder, and each saved thing a folder in it: <kind>/<name>/0001.json, 0002.json
and so on. The rule is the same for every kind:

- A version never changes. Whatever uses a saved thing keeps a full copy of it, with its `stamp`: name, version and
  checksum. So nothing breaks when the library is empty, and a newer version is offered, never taken by itself.
- A number is never used twice. The folder of a deleted thing stays, and remembers the last number.
- Only settings are kept: no rows, and nothing that was learned from rows. Python code is refused, because a file from
  somebody else must not bring a program along.

What a saved thing means for a table is in reuse.py. Networks of a project (networks.py) are kept in the same way, in the
folder of the project."""

from __future__ import annotations

import ast
import json
import os
import re
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import data as tables
from . import portable as core
from .own_code import home_folder
from .portable import PipelineError
from .project import check_name, digest, file_lock, now, read_json, write_json

LARGEST = 2_000_000  # letters of one saved thing, also as a file
LAST = "last.json"  # the last number that a deleted thing had
FILE_FORMAT = 1
ANY = "any"  # a column that may hold anything
COLUMN_KINDS = ("number", "text", "yes/no", "date", "time", ANY)

# ---------------------------------------------------------------- versions in a folder


def versions(folder: Path) -> list[int]:
    if not folder.is_dir():
        return []
    return sorted(int(p.stem) for p in folder.glob("*.json") if p.stem.isdigit())


def _last(folder: Path) -> int:
    """The highest number that was ever used in this folder."""
    gone = 0
    with suppress(OSError, ValueError, KeyError, TypeError):  # absent, or only half written
        gone = int(read_json(folder / LAST)["last"])
    return max([gone, *versions(folder)])


def append(home: Path, name: str, entry: dict, same: tuple[str, ...]) -> dict:
    """Write the next version, unless it is what the last one says already."""
    home.mkdir(parents=True, exist_ok=True)
    with file_lock(home / f".{name.lower()}.lock"):
        for other in home.iterdir():  # Windows takes both spellings for one folder
            if other.is_dir() and other.name != name and other.name.lower() == name.lower():
                if versions(other):
                    raise PipelineError(
                        f"There is already one called '{other.name}'. Use that name, or another."
                    )
                os.replace(other, home / name)  # deleted; its numbers stay used
        found = versions(home / name)
        if found:
            last = None
            with suppress(ValueError):  # a file that was only half written is not what is saved now
                last = read_json(home / name / f"{found[-1]:04d}.json")
            if isinstance(last, dict) and all(last.get(k) == entry.get(k) for k in same):
                return {**last, "unchanged": True}
        entry = {"name": name, "version": _last(home / name) + 1, "created": now(), **entry}
        (home / name).mkdir(exist_ok=True)
        write_json(home / name / f"{entry['version']:04d}.json", entry)
    return entry


def split_name(ref: str) -> tuple[str, int | None]:
    name, at, version = str(ref).strip().rpartition("@")
    if not at:
        return check_name(version, "name"), None
    if not version.isdigit():
        raise PipelineError(f"'{ref}' is not a version. Write it like {name}@2.", "usage")
    return check_name(name, "name"), int(version)


def read(home: Path, ref: str, what: str, others: list[str]) -> dict:
    name, version = split_name(ref)
    found = versions(home / name)
    if not found:
        known = f" Saved: {', '.join(others)}." if others else " None is saved yet."
        known += ' "auto" picks one for the table.' if what == "preparation" else ""
        raise PipelineError(f"There is no {what} called '{name}'.{known}", "not_found")
    if version is not None and version not in found:
        raise PipelineError(
            f"{name} has no version {version}. It has: {', '.join(map(str, found))}.", "not_found"
        )
    path = home / name / f"{version or found[-1]:04d}.json"
    try:
        entry = read_json(path)
    except ValueError as error:
        raise PipelineError(f"The file of {name} is damaged: {path}.") from error
    if not isinstance(entry, dict):
        raise PipelineError(f"The file of {name} is damaged: {path}.")
    return entry


def forget(home: Path, name: str) -> None:
    """Delete all versions. Their numbers are not given again: something may still say that it came from one."""
    with file_lock(home / f".{name.lower()}.lock"):
        write_json(home / name / LAST, {"last": _last(home / name)})
        for number in versions(home / name):
            (home / name / f"{number:04d}.json").unlink()


# ---------------------------------------------------------------- the kinds


@dataclass(frozen=True)
class Kind:
    folder: str
    one: str  # as a sentence names one of them
    fields: tuple[str, ...]  # what it says, besides name, version, date and note
    check: Callable[[dict], dict]  # the content with nothing in it that does not belong there, or a refusal
    values: Callable[[dict], list[dict]]  # what was typed into it and may come from a table
    note: str = "note"


_STEP_KEYS = {
    "derive": ("name", "formula"),
    "filter": ("formula",),
    "replace": ("column", "columns", "values", "match", "any_case", "type", "only_where"),
    "fill": ("columns", "value", "how", "within", "order", "only_where"),
    "blank": ("columns", "values", "below", "above", "only_where"),
    "tidy": ("columns", "case", "accents", "only_where"),
    "letters": ("columns", "only_where"),
    "drop_missing": ("columns",),
    "dedupe": ("columns", "keep", "by", "take"),
    "rename": ("names",),
    "columns": ("order", "leave_out"),
}


def plain_step(step: Any) -> dict:
    """A table step without the name of the saved fixes it came from."""
    if not isinstance(step, dict) or step.get("op") not in core.STEPS:
        raise PipelineError(f"This is not a fix: {str(step)[:100]}.")
    if step["op"] == "python":
        raise PipelineError(
            f"{step.get('function')}() is Python code. Code needs its own permission in each project, so it cannot be "
            "kept with saved fixes. Copy steps.py instead, or write it as a formula.",
            "code",
        )
    if step["op"] == "cell":
        raise PipelineError(
            "A corrected value belongs to one row of this table, so it cannot be kept with saved fixes. Leave it out.",
            "one_row",
        )
    if step.get("alone"):
        raise PipelineError(
            "Which rows are the same person or thing goes by their names in this table, so it cannot be kept with saved "
            "fixes. Leave it out.",
            "one_row",
        )
    allowed = _STEP_KEYS[step["op"]]
    if unknown := sorted(set(step) - {"op", "saved", *allowed}):
        raise PipelineError(f"A fix '{step['op']}' has no setting {', '.join(unknown)}.")
    return {"op": step["op"], **{k: step[k] for k in allowed if step.get(k) is not None}}


def needs(steps: list[dict]) -> dict[str, int]:
    """The columns that fixes read and do not make themselves: {column: the first fix that reads it, from 0}."""
    made: set[str] = set()
    out: dict[str, int] = {}
    for number, step in enumerate(steps):
        for column in sorted(core.step_columns(step) or ()):
            if column not in made:
                out.setdefault(column, number)
        if step["op"] == "derive":
            made.add(step["name"])
        elif step["op"] == "rename":
            made |= set(step["names"].values())
    return out


def _check_fixes(content: dict) -> dict:
    steps = content.get("steps")
    if not isinstance(steps, list) or not steps:
        raise PipelineError("Choose at least one fix or new column to save.")
    steps = [plain_step(s) for s in steps]
    tables.check_steps(steps, {}, "analysis")
    for step in steps:
        core.step_columns(step)  # refuses a formula that cannot be read
    kinds = content.get("columns") if isinstance(content.get("columns"), dict) else {}
    return {
        "steps": steps,
        "columns": {c: k if (k := kinds.get(c)) in COLUMN_KINDS else ANY for c in needs(steps)},
    }


def in_formula(formula: str) -> list:
    """The words and numbers that somebody typed into a formula."""
    tree = core._parse_formula(formula)
    names = {
        id(n.args[0])
        for n in ast.walk(tree)
        if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "col" and n.args
    }
    return [
        n.value
        for n in ast.walk(tree)
        if isinstance(n, ast.Constant)
        and id(n) not in names
        and n.value is not None
        and not isinstance(n.value, bool)
    ]


def _values_of_fixes(content: dict) -> list[dict]:
    out = []
    for number, step in enumerate(content["steps"], 1):
        found = [v for k in ("formula", "only_where") if k in step for v in in_formula(step[k])]
        given = step.get("values", [])
        found += [v for pair in given.items() for v in pair] if isinstance(given, dict) else given
        found += [step[k] for k in ("value", "below", "above") if k in step]
        if found:
            out.append({"where": f"fix {number}", "values": list(dict.fromkeys(found))})
    return out


def _check_preparation(content: dict) -> dict:
    prep = content.get("prep")
    if not isinstance(prep, dict):
        raise PipelineError("A saved preparation needs its settings.")
    prep = core.check_prep(prep)
    kinds = content.get("columns") if isinstance(content.get("columns"), dict) else {}
    return {
        "prep": prep,
        "columns": {c: k if (k := kinds.get(c)) in COLUMN_KINDS else ANY for c in prep["columns"]},
    }


def _values_of_preparation(content: dict) -> list[dict]:
    each = {"all columns": content["prep"], **content["prep"]["columns"]}
    return [{"where": c, "values": [s["separator"]]} for c, s in each.items() if s.get("separator")]


def _check_search(content: dict) -> dict:
    model, search = content.get("model"), content.get("search")
    if not isinstance(model, str) or not isinstance(search, dict):
        raise PipelineError("Saved values to try need the model they are for, and the values.")
    from . import tuning

    task = content.get("task")
    if task not in ("classification", "regression", "survival", "forecasting"):
        raise PipelineError("Saved values to try must say for which kind of answer they are.")
    params = content.get("params") or {}
    if not isinstance(params, dict) or "saved" in search:
        raise PipelineError("Saved values to try hold the settings themselves, as names with values.")
    search = {k: v for k, v in search.items() if k != "start_from"}  # a run belongs to one project
    out = {"model": model, "task": task, "params": params, "search": search}
    if model == "custom_network":
        if not isinstance(content.get("drawing"), str):
            raise PipelineError("Values for a drawn network must say for which drawing they are.")
        out["drawing"] = content["drawing"]
        out["search"] = {**search, "trials": tuning.check_limits(search, task, False)[0]}
        if not isinstance(search.get("space"), dict) or not search["space"]:
            raise PipelineError("Say which settings of the drawing to try, and where.", "usage")
        if "network" in (search.get("space") or {}):
            raise PipelineError("Values for several drawings at once cannot be saved. Choose one drawing.")
    else:
        plan = tuning.plan(model, task, params, search, 0)
        out["search"] = {**search, "trials": plan.trials}
        if not plan.auto:  # the usual places may be others in a later version of the app
            out["search"]["space"] = {k: tuning.shown(v) for k, v in plan.space[model].items()}
    return out


def _check_block(content: dict) -> dict:
    from . import networks

    graph = {k: content.get(k) for k in ("nodes", "edges", "blocks")}
    if not isinstance(graph["nodes"], list) or not isinstance(graph["edges"], list):
        raise PipelineError("A block needs its parts and the arrows between them.", "network")
    found = networks.plain({**graph, "blocks": graph["blocks"] or {}})
    said = networks.inspect_block(
        {"name": "this block", **{k: found[k] for k in ("nodes", "edges")}}, found["blocks"]
    )
    if not said["ready"]:
        raise PipelineError(said["problems"][0]["text"], "network", said["problems"])
    return {k: found[k] for k in ("nodes", "edges", "blocks")}


def _check_report(content: dict) -> dict:
    from .several import check_template

    return check_template(content)


def _values_of_report(content: dict) -> list[dict]:
    from .several import typed_values

    return typed_values(content)


def _check_summary(content: dict) -> dict:
    from . import own_summary

    kinds = content.get("columns")
    if not isinstance(kinds, dict):
        raise PipelineError("A saved summary says which columns it reads.")
    own = own_summary.read(content.get("sql"), list(kinds))
    return {
        "sql": own.sql,
        "columns": {c: k if (k := kinds[c]) in COLUMN_KINDS else ANY for c in own.columns},
    }


def _values_of_summary(content: dict) -> list[dict]:
    words = [w.replace("''", "'") for w in re.findall(r"'((?:[^']|'')*)'", content["sql"])]
    return [{"where": "the summary", "values": list(dict.fromkeys(words))}] if words else []


KINDS = {
    "fixes": Kind("fixes", "set of fixes", ("steps", "columns"), _check_fixes, _values_of_fixes),
    "preparation": Kind(
        "preparations", "preparation", ("prep", "columns"), _check_preparation, _values_of_preparation
    ),
    "search": Kind(
        "searches",
        "set of values to try",
        ("model", "task", "params", "search", "drawing"),
        _check_search,
        lambda content: [],
    ),
    "block": Kind(
        "blocks", "block", ("nodes", "edges", "blocks"), _check_block, lambda content: [], note="about"
    ),
    "report": Kind(
        "reports", "report pattern", ("title", "style", "entries"), _check_report, _values_of_report
    ),
    "summary": Kind("summaries", "summary", ("sql", "columns"), _check_summary, _values_of_summary),
}


def _kind(kind: str) -> Kind:
    if kind not in KINDS:
        raise PipelineError(f"There is no kind '{kind}' of saved things. Use: {', '.join(KINDS)}.", "usage")
    return KINDS[kind]


def folder(kind: str) -> Path:
    return home_folder() / _kind(kind).folder


# ---------------------------------------------------------------- saved things


def _content(kind: str, entry: dict) -> dict:
    return {k: entry[k] for k in _kind(kind).fields if k in entry}


def _shown(kind: str, entry: dict) -> dict:
    """An entry as every door gets it: with its checksum, its note under one name, and the numbers there are."""
    if absent := {*_kind(kind).fields} - {*entry, "drawing"}:
        raise PipelineError(f"The file of {entry.get('name', 'a saved thing')} lacks {', '.join(absent)}.")
    if "checksum" not in entry:  # nothing says that this is what was saved
        _look_through(kind, entry)
    checksum = digest(_content(kind, entry), 16)
    if entry.get("checksum", checksum) != checksum:
        raise PipelineError(
            f"Version {entry['version']} of {entry['name']} was changed outside the app, so it is not the one that was "
            "saved. Save it under a new name, or delete it."
        )
    return {
        **entry,
        "kind": kind,
        "note": entry.get(_kind(kind).note, ""),
        "checksum": checksum,
        "versions": versions(folder(kind) / entry["name"]),
    }


def _look_through(kind: str, entry: dict) -> None:
    try:
        if kind == "block":  # those from before the checksum may be drafts
            sound = all(isinstance(entry[k], list) for k in ("nodes", "edges"))
        else:
            sound = bool(_kind(kind).check(_content(kind, entry)))
    except (PipelineError, AttributeError, KeyError, TypeError, ValueError) as error:
        raise PipelineError(
            f"The file of {entry.get('name', 'a saved thing')} is damaged: {error}"
        ) from error
    if not sound:
        raise PipelineError(f"The file of {entry.get('name', 'a saved thing')} is damaged.")


def names(kind: str) -> list[str]:
    home = folder(kind)
    found = home.iterdir() if home.is_dir() else ()
    return sorted((p.name for p in found if versions(p)), key=str.lower)


def saved(kind: str | None = None) -> list[dict]:
    """The newest version of everything that is saved, or of one kind. A damaged one is named, and hides no other."""
    out = []
    for each in [kind] if kind else KINDS:
        for name in names(each):
            try:
                out.append(get(each, name))
            except (PipelineError, KeyError, TypeError, OSError) as error:
                numbers = versions(folder(each) / name)
                out.append({"kind": each, "name": name, "version": numbers[-1], "versions": numbers})
                out[-1] |= {"damaged": True, "why": str(error)}
    return out


def get(kind: str, ref: str) -> dict:
    """One saved thing, as name (the newest version) or name@version."""
    return _shown(kind, read(folder(kind), ref, _kind(kind).one, names(kind)))


def look(kind: str, content: dict) -> dict:
    """What would be saved: the content, checked, and the values in it that may come from a table."""
    one = _kind(kind)
    try:
        text = json.dumps(content, allow_nan=False, ensure_ascii=False)
    except (TypeError, ValueError) as error:
        raise PipelineError(f"This cannot be saved: {error}.") from error
    if len(text.encode()) > LARGEST:
        raise PipelineError("This is larger than 2 MB, too large for a saved thing.", "too_large")
    found = one.check(json.loads(text))
    return {"content": found, "values": one.values(found)}


def save(kind: str, name: str, content: dict, note: str = "") -> dict:
    """Keep something for all projects. A name that is there already gets a new version."""
    one, name = _kind(kind), check_name(name, "name")
    if kind == "block":
        from . import networks

        networks.refuse_built_in(name)
    found = look(kind, content)["content"]
    entry = {one.note: str(note).strip()[:300], **found, "checksum": digest(found, 16)}
    made = append(folder(kind), name, entry, (one.note, *one.fields))
    return {**_shown(kind, made), **({"unchanged": True} if made.get("unchanged") else {})}


def delete(kind: str, name: str) -> dict:
    """Forget all versions. What uses them has its own copy and keeps working."""
    name, version = split_name(name)
    if version is not None:
        raise PipelineError("Versions are deleted together. Give the name alone.", "usage")
    if not versions(folder(kind) / name):
        read(folder(kind), name, _kind(kind).one, names(kind))  # says that there is none
    forget(folder(kind), name)
    return {"deleted": name, "kind": kind}


# ---------------------------------------------------------------- copies elsewhere


def stamp(entry: dict) -> dict:
    """What a copy says about where it came from."""
    return {k: entry[k] for k in ("name", "version", "checksum")}


def newer(kind: str, mark: dict | None) -> int | None:
    """The number of a version that came after this one and says something else. Nobody has to take it."""
    if not mark or not (found := versions(folder(kind) / mark["name"])) or found[-1] <= mark["version"]:
        return None
    try:
        last = get(kind, mark["name"])
    except (PipelineError, KeyError, TypeError, OSError):
        return None
    return None if last["checksum"] == mark["checksum"] else last["version"]


def as_file(kind: str, ref: str) -> dict:
    """One version as a file for another computer: {name, text}."""
    entry = get(kind, ref)
    about = {"ithax-ml": "saved", "format": FILE_FORMAT, "kind": kind}
    about |= {k: entry[k] for k in ("name", "version", "created", "note", "checksum")}
    text = json.dumps({**about, **_content(kind, entry)}, indent=2, ensure_ascii=False)
    return {"name": f"{entry['name']} {entry['version']}.{kind}.json", "text": text}


def from_file(text: str, name: str | None = None, only: str | None = None, keep: bool = True) -> dict:
    """Add what `as_file` wrote, as the next version here. Without `keep`, only say what is in it. `only`: the kind that
    is wanted."""
    if len(text.encode()) > LARGEST:
        raise PipelineError("Files above 2 MB are not read as saved things.", "too_large")
    try:
        found = json.loads(text.removeprefix("\ufeff"))
    except (ValueError, RecursionError) as error:
        raise PipelineError(f"This file cannot be read: {error}.") from error
    if not isinstance(found, dict) or found.get("ithax-ml") != "saved" or found.get("kind") not in KINDS:
        raise PipelineError("This is not a file of saved things. Make one with 'Save as a file'.")
    if found.get("format") != FILE_FORMAT:
        raise PipelineError("This file was written by a newer version of the app. Update the app to read it.")
    kind = found["kind"]
    if only and kind != only:
        raise PipelineError(f"This file holds a {KINDS[kind].one}, not a {_kind(only).one}.")
    content = _content(kind, found)
    if found.get("checksum") != digest(content, 16):
        raise PipelineError("This file was changed after it was saved, or is damaged. Ask for it again.")
    called, note = check_name(str(name or found.get("name", "")), "name"), str(found.get("note", ""))
    if not keep:
        return {"kind": kind, "name": called, "note": note, **look(kind, content)}
    return save(kind, called, content, note)
