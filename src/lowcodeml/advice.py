"""Errors that say what would be right. The browser, the command line and AI assistants get the same words."""

from __future__ import annotations

import difflib
import re
from collections.abc import Iterable
from typing import Any

from . import counted, data
from .portable import PipelineError
from .project import ACTOR, Store
from .words import listed

_NO_COLUMN = re.compile(r"[Nn]o (?:column|input)|not a column|not an input|No table has a column")
_NAMED = re.compile(r"column named ([^'\"]+?)\.(?:\s|$)")
_HELPED = ("Closest:", "mean ", "instead", "Inputs:")


def closest(name: str, options: Iterable[str]) -> str | None:
    """The option that was probably meant. Small and capital letters count as the same."""
    folded = {o.lower(): o for o in options}
    found = difflib.get_close_matches(str(name).lower(), folded, 1, 0.6)
    return folded[found[0]] if found else None


def near(names: Iterable[str], options: Iterable[str]) -> str:
    """ " Closest: income." for the names that nothing is called, or no words at all."""
    options = list(options)
    found = dict.fromkeys(c for n in names if (c := closest(n, options)))
    return f" Closest: {listed(list(found))}." if found else ""


def columns(store: Store, table: str | None = None) -> list[str]:
    """The columns of one table, or of all. An assistant hears nothing of those that are closed for it."""
    tables = store.manifest()["tables"]
    names = [table] if table in tables else list(tables)
    found = dict.fromkeys(
        c for t in names for c in [*data.table_types(store, t), *data.derived_columns(store, t)]
    )
    closed = counted.closed(store) if ACTOR.get() else set()
    if ACTOR.get():
        closed = closed.union(*counted.by_place(store).values())
    return [c for c in found if c not in closed]


def helped(store: Store, error: PipelineError, asked: dict[str, Any]) -> PipelineError:
    """The same error. When it says that a column does not exist, it also names the closest one."""
    text = str(error)
    if not _NO_COLUMN.search(text) or any(h in text for h in _HELPED):
        return error
    known = columns(store, asked.get("table"))
    wrong = re.findall(r"'([^']+)'", text) + [n for part in _NAMED.findall(text) for n in part.split(", ")]
    hint = near((w for w in wrong if w not in known), known)
    return PipelineError(text + hint, error.code, error.details) if hint else error


# ---- inputs of the wrong kind

_KINDS = {
    "string": "text",
    "int": "a whole number",
    "float": "a number",
    "bool": "true or false",
    "list": "a list",
    "tuple": "a list",
    "dict": "names with values, as in {...}",
    "model": "names with values, as in {...}",
    "dataclass": "names with values, as in {...}",
}
_LIMITS = {
    "greater_than_equal": ("ge", "must be at least {}"),
    "greater_than": ("gt", "must be more than {}"),
    "less_than_equal": ("le", "must be at most {}"),
    "less_than": ("lt", "must be less than {}"),
    "too_short": ("min_length", "needs at least {} entries"),
    "too_long": ("max_length", "takes at most {} entries"),
    "string_too_short": ("min_length", "needs at least {} characters"),
    "string_too_long": ("max_length", "takes at most {} characters"),
}
# How pydantic names the alternatives of an input. A person never wrote these.
_ALTERNATIVE = re.compile(r"[\[\](]|^(str|int|float|bool|list|dict|constrained-\w+|literal|function-\w+)$")


def mistakes(errors: list[dict], inputs: list[str]) -> str:
    """What pydantic found wrong with the inputs of a tool, in words a person would use."""
    said: dict[str, list[str]] = {}
    for error in errors:
        path = [str(p) for p in error["loc"] if not _ALTERNATIVE.search(str(p))]
        said.setdefault(".".join(path), []).append(_mistake(error))
    lines = []
    for where, wrong in list(said.items())[:3]:
        what = " or ".join(
            dict.fromkeys(w.removeprefix("must be ") for w in wrong if w.startswith("must be "))
        )
        lines.append(f'"{where}" {"must be " + what if what else wrong[0]}.')
    names = ", ".join(inputs)
    return " ".join([*lines, f"Inputs: {names}." if names else "There are no inputs."])


def _mistake(error: dict) -> str:
    kind, context = error["type"], error.get("ctx") or {}
    if kind in ("literal_error", "enum"):
        options = re.findall(r"'([^']*)'", context["expected"]) or [context["expected"]]
        nearest = closest(error["input"], options) if isinstance(error["input"], str) else None
        many = ", ".join(options) if len(options) <= 30 else f"{', '.join(options[:30])} and others"
        return f"must be one of: {many}" + (f". Closest: {nearest}" if nearest else "")
    if kind == "missing":
        return "is missing"
    if kind == "unknown_setting":
        return context["said"]
    if kind == "extra_forbidden":
        return "is not an input here"
    if kind in _LIMITS:
        key, words = _LIMITS[kind]
        return words.format(context[key])
    for start, words in _KINDS.items():
        if kind.startswith(start):
            return f"must be {words}"
    return "does not fit here"
