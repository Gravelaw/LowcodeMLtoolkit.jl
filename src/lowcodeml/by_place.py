"""Columns told by their place: "column 3".

A file can come without names, and then its first row stands where they should be. Nobody can tell that from the row alone,
so an assistant that gets results only hears no name of a column before a person has said which columns identify people. That
answer confirms the names, because it is given in sight of them. `counted.by_place` knows the tables that wait, and `SEEN`
the files that were read for this answer.
"""

import contextvars
import re
from collections.abc import Callable, Iterable
from typing import Any

from .project import ACTOR

# What the files that an assistant asked for call their columns, one list for each file. None: nobody asks.
SEEN: contextvars.ContextVar[list[list[str]] | None] = contextvars.ContextVar("SEEN", default=None)
_PLACE = re.compile(r"column (\d+)")
# Under these keys stands a word of the program, also if a column is called the same.
_FIXED = {
    *("type", "types", "kind", "state", "table", "action", "op", "status", "how", "role", "roles", "code")
}
_BY_COLUMN = {"types", "roles", "titles", "missing_by_column", "setting"}


def note(names: Iterable[object]) -> None:
    """Remember what a file calls its columns, before anything can go wrong with it."""
    if ACTOR.get() and (seen := SEEN.get()) is not None:
        seen.append([str(n or "") for n in names])


def places(names: Iterable[str]) -> dict[str, str]:
    """The place of each column by its name. A name that says a place already keeps it."""
    out: dict[str, str] = {}
    for i, name in enumerate(names, 1):
        if name:
            out.setdefault(name, f"column {i}")
    return {n: p for n, p in out.items() if n != p}


def meant(asked: Any, names: Iterable[str]) -> Any:
    """What an assistant says by place, such as {"column 3": "date"}, with the names of the file."""
    names = list(names)

    def name(one: Any) -> Any:
        at = _PLACE.fullmatch(one) if isinstance(one, str) and one not in names else None
        return names[int(at[1]) - 1] if at and 0 < int(at[1]) <= len(names) else one

    if not ACTOR.get():
        return asked
    if isinstance(asked, dict):
        return {name(k): v for k, v in asked.items()}
    return [name(one) for one in asked] if isinstance(asked, list | tuple) else asked


def in_text(text: str, at: dict[str, str], is_word: Callable[[str], bool]) -> str:
    """A sentence with the places of columns instead of their names. A name that is also an ordinary word (`is_word`) is
    one only between quotes, in a list, or beside a colon."""
    if not at:
        return text
    every = "|".join(map(re.escape, sorted(at, key=len, reverse=True)))
    text = re.sub(rf"(?<!\w)(['\"])({every})\1(?!\w)", lambda m: f"{m[1]}{at[m[2]]}{m[1]}", text)
    if clear := [n for n in sorted(at, key=len, reverse=True) if not is_word(n)]:
        found = "|".join(map(re.escape, clear))
        text = re.sub(rf"(?<!\w)(?<!\d[.,])(?:{found})(?!\w)(?![.,]\d)", lambda m: at[m[0]], text)
    text = re.sub(
        rf"(?:(?<=[.;,?] )|(?<=: )|^)(?:{every})(?=[:,.;?]|$)", lambda m: at[m[0]], text, flags=re.M
    )
    before = None
    while text != before:
        before = text
        text = re.sub(
            rf"(column \d+(?:,| and| or) )({every})(?=[,.:;?)]| and | or |$)", lambda m: m[1] + at[m[2]], text
        )
        text = re.sub(rf"(?<!\w)({every})(?=(?:,| and| or) column \d+)", lambda m: at[m[1]], text)
    return re.sub(r"\bcolumn (?=column \d)", "", text)


def told(
    node: Any,
    at: dict[str, str],
    tables: dict[str, dict[str, str]],
    is_word: Callable[[str], bool],
    key: str = "",
) -> Any:
    """An answer with places instead of names. `tables` has those of each table, for what is said about it alone."""
    if isinstance(node, dict):
        of = next(
            (node[k] for k in ("table", "name") if isinstance(node.get(k), str) and node[k] in tables), None
        )
        at = {**at, **tables[of]} if of else at
        named = key in _BY_COLUMN
        out = {}
        for k, v in node.items():
            here = {**at, **tables[k]} if k in tables else at
            # The types of columns, also of each table, are words of the program: {"age": "date"}.
            inside = key if key in ("types", "roles") else str(k)
            out[at.get(k, k) if named or (k in at and not is_word(k)) else k] = told(
                v, here, tables, is_word, inside
            )
        return out
    if isinstance(node, list | tuple):
        return [told(v, at, tables, is_word, key) for v in node]
    if not isinstance(node, str) or key in _FIXED:
        return node
    return at[node] if node in at else in_text(node, at, is_word)
