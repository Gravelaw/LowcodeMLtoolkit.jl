"""Who is behind the rows of a table. Numbers about fewer than a handful of people do not go to an AI assistant, so the
people have to be counted, also in a table that was made from others.

Most ways to make a table keep the column that says who a row is about. SQL does not have to: it can repeat one row
until it looks like many. A table that an assistant made in such a way is `unsure`, and stays so in every table made
from it, until a person allows its numbers.
"""

from __future__ import annotations

from collections.abc import Iterable

from . import data
from .project import ACTOR, Store

WHO = ("id", "group")  # roles of columns that say who a row is about


def behind(meta: dict) -> list[str]:
    """The names of the tables that a table was made from."""
    source = meta["source"]
    one = [(source.get(k) or {}).get("table") for k in ("copied", "of_run")]
    return [*dict.fromkeys([*(source.get("inputs") or {}), *filter(None, one)])]


def _links(recipe: dict) -> Iterable[tuple[list[str], list]]:
    """The tables that were matched to the first one, each with the pairs of columns they were matched on."""
    for link in recipe.get("links") or [recipe]:
        yield link.get("tables") or [link.get("table")], link.get("on") or []


def who(store: Store, table: str, seen: frozenset[str] = frozenset()) -> set[str]:
    """The columns that say who a row is about: those with such a use here, in any other table under the same name, or
    in a table that this one was made from."""
    tables = store.manifest()["tables"]
    types, now = data.table_types(store, table), data.names_now(store, table)
    found = {c for t in tables.values() for c, r in t["roles"].items() if r in WHO and c in types}
    if table in seen:
        return found
    meta, seen = data.table_meta(store, table), seen | {table}
    before = {t: who(store, t, seen) for t in behind(meta) if t in tables and t != table}
    for old in set().union(*before.values()):
        found.add(now.get(old, old))
    for column, made in (meta["source"].get("made") or {}).items():
        if not made["how"] and any(c in before.get(t, ()) for t, c in made["from"]):
            found.add(now.get(column, column))
    for matched, on in _links(meta["options"].get("combine") or {}):
        ids = set().union(*(before.get(t, set()) for t in matched if t))
        found |= {now.get(a, a) for a, b in on if b in ids}
    return found & set(types)


def is_unsure(store: Store, table: str) -> bool:
    """Whether nobody can tell how many people are behind this table, and no person allowed its numbers."""
    meta = data.table_meta(store, table)
    return bool(meta["source"].get("unsure")) and meta["id"] not in allowed(store)


def allowed(store: Store) -> list[str]:
    """The tables, by their exact rows, whose numbers a person allowed."""
    return (store.manifest().get("assistants") or {}).get("tables") or []


def unsure(store: Store) -> list[str]:
    """All tables made by an assistant without a count of people, also those that a person allowed."""
    return [t for t in store.manifest()["tables"] if data.table_meta(store, t)["source"].get("unsure")]


def loses_people(store: Store, name: str, meta: dict) -> bool:
    """Asked once, when a table is made."""
    tables = store.manifest()["tables"]
    before = [t for t in behind(meta) if t in tables]
    if any(is_unsure(store, t) for t in before):
        return True
    options, source = meta["options"], meta["source"]
    combine, reshape = options.get("combine"), options.get("reshape")
    was = data.table_meta(store, name) if name in tables else {"source": {}}
    if was["source"].get("unsure") and options.get("sql") and was["options"].get("sql") == options["sql"]:
        return True  # the same query on newer rows
    if not ACTOR.get():
        return False
    if not (combine or reshape):
        return bool(options.get("sql"))
    kept = {tuple(f) for m in (source.get("made") or {}).values() if not m["how"] for f in m["from"]}
    ids = {t: {c for c in who(store, t) if (t, c) in kept} for t in before}
    counted = {t for t in before if ids[t]}
    named = {t for t in before if who(store, t)}
    for matched, on in _links(combine or {}):
        counted |= {t for t in matched if t in named and any(b in who(store, t) for _, b in on)}
    if named - counted:
        return True
    if named:
        return False
    # Nobody said which column names the people, so rows count. They must not become more than there were.
    if combine and combine.get("how") == "rows":
        files = [f for t in before for f in data.origins(data.table_meta(store, t))]
        return len(set(files)) < len(files) or len(combine["tables"]) > len(before)
    first = combine["base"] if combine else before[0]
    return meta["rows"] > data.table_meta(store, first)["rows"]


def of_finding(store: Store, finding: dict) -> bool:
    """Whether a result of the report rests on such a table."""
    tables = store.manifest()["tables"]
    return any(t in tables and is_unsure(store, t) for t in finding.get("made") or {})
