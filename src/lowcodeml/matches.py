"""How tables were matched before, so that nobody chooses the same columns twice. Every combination that is kept
leaves its links in project.toml: the two tables, the pairs of columns, the settings of time, and which of the two
had one row per match."""

from __future__ import annotations

from collections.abc import Collection, Iterable
from typing import TYPE_CHECKING

import polars as pl

from .in_time import listed

if TYPE_CHECKING:
    from .project import Store

TIME = ("repeats", "known_by", "dated", "until", "same_day", "back", "delay")
_FIRST, _SECOND = ("known_by",), ("dated", "until")  # which of the two tables these columns are in


def kept(store: Store) -> list[dict]:
    return store.manifest().get("links", [])


def between(links: list[dict], first: str, second: str) -> dict | None:
    """How rows of `second` were added to those of `first`, or the other way round. Then the time says nothing: what
    was known by the day of an order is not what was ordered by the day of a result."""
    for link in links:
        if (link["first"], link["second"]) == (first, second):
            return link
    for link in links:
        if (link["first"], link["second"]) == (second, first) and link["on"]:
            turned = {"on": [[b, a] for a, b in link["on"]], "one": link["one"]}
            return turned | ({"loose": True} if link.get("loose") else {})
    return None


def fits(link: dict, first: Collection[str], second: Collection[str]) -> bool:
    """Whether the columns of a link are still there."""
    mine = {a for a, _ in link["on"]} | {link[k] for k in _FIRST if k in link}
    theirs = {b for _, b in link["on"]} | {link[k] for k in _SECOND if k in link}
    return mine <= {*first} and theirs <= {*second}


def remember(store: Store, base: str, links: Iterable[tuple[dict, dict]]) -> None:
    """Keep the links of a combination, each as its settings and what was counted for it."""
    new = []
    for spec, facts in links:
        sides = (("left", spec.get("to") or base), ("right", None))
        by_time = spec["repeats"] in ("latest", "nearest", "period") or spec["known_by"]
        for table in spec["tables"]:
            new.append(
                {"first": spec.get("to") or base, "second": table, "on": spec["on"] or []}
                | {"one": [name or table for side, name in sides if facts[side]["most"] == 1 and spec["on"]]}
                | ({"loose": True} if spec["loose"] else {})
                | ({k: spec[k] for k in TIME if spec[k]} if by_time else {})
            )
    pairs = {frozenset((link["first"], link["second"])) for link in new}
    old = [k for k in kept(store) if frozenset((k["first"], k["second"])) not in pairs]
    if (now := [*new, *old]) != kept(store):
        store.update(lambda manifest: manifest.update(links=now))


def follow(manifest: dict, table: str, names: dict[str, str]) -> None:
    """Columns of a table have other names now."""
    for link in manifest.get("links", []) if names else ():
        for at, (key, columns) in enumerate((("first", _FIRST), ("second", _SECOND))):
            if link[key] != table:
                continue
            for pair in link["on"]:
                pair[at] = names.get(pair[at], pair[at])
            link |= {k: names.get(link[k], link[k]) for k in columns if k in link}


def forget(manifest: dict, table: str) -> None:
    if left := [k for k in manifest.pop("links", []) if table not in (k["first"], k["second"])]:
        manifest["links"] = left


def one_row(links: list[dict], table: str) -> list[tuple[list[str], bool]]:
    """The columns that had one row of this table per value, each with whether capitals and spaces did not count."""
    out = []
    for link in links:
        if table in link["one"]:
            at = 0 if link["first"] == table else 1
            if (found := ([pair[at] for pair in link["on"]], link.get("loose", False))) not in out:
                out.append(found)
    return out


def several_now(rows: pl.LazyFrame, table: str, keys: list[tuple[list[str], bool]]) -> list[str]:
    """What to say when a table had one row per match, and its new rows have more."""
    said, schema = [], rows.collect_schema()
    for columns, loose in keys:
        if not {*columns} <= {*schema}:
            continue
        by = [
            pl.col(c).str.strip_chars(" ").str.to_lowercase()
            if loose and schema[c] == pl.String
            else pl.col(c)
            for c in columns
        ]
        known = rows.select(by).drop_nulls()
        more = known.group_by(columns).len("__rows").filter(pl.col("__rows") > 1).select(pl.len())
        if count := more.collect(engine="streaming").item():
            said.append(
                f"{table} had one row per {listed(columns)}. Now {count:,} {'has' if count == 1 else 'have'} more."
            )
    return said
