"""Who is behind the rows of a table. Numbers about fewer than a handful of people do not go to an AI assistant, so the
people have to be counted, also in a table that was made from others.

Most ways to make a table keep the column that says who a row is about. SQL does not have to: it can repeat one row
until it looks like many. A table that an assistant made in such a way is `unsure`, and stays so in every table made
from it, until a person allows its numbers.
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterable

from . import data
from .portable import PipelineError, names_after
from .project import ACTOR, Store

WHO = ("id", "group")  # roles of columns that say who a row is about
FEW = 5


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
    return found & set(types) - things(store)


def things(store: Store) -> set[str]:
    """Columns with the use ID or Group that a person said stand for things, such as shops, and not for people."""
    return set((store.manifest().get("assistants") or {}).get("things") or [])


def named(store: Store) -> list[str]:
    """The columns that say who or what a row is about, in any table."""
    tables = store.manifest()["tables"].values()
    return sorted({c for t in tables for c, r in t["roles"].items() if r in WHO})


def closed(store: Store) -> set[str]:
    """The columns that a person closed to assistants, by every name that they have in a table of this project."""
    never = set((store.manifest().get("assistants") or {}).get("never") or [])
    if not never:
        return never
    tables = store.manifest()["tables"]
    found: dict[str, set[str]] = {}

    def of(table: str) -> set[str]:
        if table in found:
            return found[table]
        found[table] = set()  # a table can be made from an older one of the same name
        meta, steps = data.table_meta(store, table), tables[table]["steps"]
        out = never & {*meta["types"], *data.derived_columns(store, table)}
        for column, made in (meta["source"].get("made") or {}).items():
            if any(t in tables and t != table and c in of(t) for t, c in made["from"]):
                out.add(column)
        for t in behind(meta):
            if t in tables and t != table and not meta["source"].get("made"):
                out |= of(t) & set(meta["types"])
        now = dict.fromkeys(meta["types"]) | names_after(steps, meta["types"])
        for number in range(len(steps) + 1):  # also a name that lies between the first and the last
            then = names_after(steps[:number], meta["types"])
            out |= {now[c] for c in meta["types"] if then.get(c, c) in never or c in out}
        found[table] = out
        return out

    return never.union(*(of(t) for t in tables))


def renamed(manifest: dict, old: dict[str, str], new: dict[str, str]) -> None:
    """A closed column stays closed under its new name. `old` and `new`: {name in the file: name}."""
    never = (manifest.get("assistants") or {}).get("never") or []
    more = [new[c] for c, name in old.items() if name in never and new.get(c, name) not in never]
    if more:
        manifest["assistants"]["never"] = [*never, *dict.fromkeys(more)]


def take_over(store: Store, table: str) -> list[str]:
    """An assistant can import a file again in another project. What a person said there about the same file holds here
    too: which columns are closed, and which ones say who a row is about. Returns what to tell."""
    meta = data.table_meta(store, table)
    source, columns = meta["source"], set(meta["types"])
    never: set[str] = set()
    roles: dict[str, str] = {}
    for file in sorted([*store.path.parent.glob("*/project.toml"), store.path.parent / "project.toml"]):
        if file.parent.resolve() == store.path.resolve() or not file.is_file():
            continue
        with contextlib.suppress(
            PipelineError, OSError, KeyError, ValueError
        ):  # a project that cannot be read
            other = Store(file.parent)
            for name, entry in other.manifest()["tables"].items():
                was = data.table_meta(other, name)
                same = was["source"].get("sha256") == source.get("sha256")
                if not (
                    same or was["source"].get("name") == source.get("name") or set(was["types"]) == columns
                ):
                    continue
                shut, now = closed(other), names_after(entry["steps"], was["types"])
                for column in columns:
                    called = now.get(column, column)
                    if {column, called} & shut:
                        never.add(column)
                    if (role := entry["roles"].get(called)) in WHO:
                        roles.setdefault(column, role)
    now = data.names_now(store, table)
    never = {now.get(c, c) for c in never} | never
    roles = {now.get(c, c): r for c, r in roles.items()}
    kept, before = store.table_entry(table)["roles"], closed(store)
    roles, never = {c: r for c, r in roles.items() if c not in kept}, never - before
    if not (roles or never):
        return []

    def change(manifest: dict) -> None:
        manifest["tables"][table]["roles"] = {**roles, **manifest["tables"][table]["roles"]}
        if never:
            section = manifest.setdefault("assistants", {})
            section["never"] = list(dict.fromkeys([*(section.get("never") or []), *sorted(never)]))

    store.update(change)
    store.audit("choices of another project taken over", table=table, roles=roles, never=sorted(never))
    said = (
        ["Which columns say who a row is about came along from another project with this file."]
        if roles
        else []
    )
    return said + (["Columns that are closed there are closed here too."] if never else [])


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
    # Nobody said which column names the people, so rows count. They must not become more than there were, and one row
    # must not be spread over many: by a match on a column that a formula made, or from a table filtered down to it.
    for matched, on in _links(combine or {}):
        for t in filter(None, matched):
            if t not in tables:
                continue
            if any(b in data.derived_columns(store, t) for _, b in on):
                return True
            log = data.step_log(store, t)
            if log and log[-1]["after"] < FEW <= log[0]["before"]:
                return True
    if combine and combine.get("how") == "rows":
        files = [f for t in before for f in data.origins(data.table_meta(store, t))]
        return len(set(files)) < len(files) or len(combine["tables"]) > len(before)
    first = combine["base"] if combine else before[0]
    return meta["rows"] > data.table_meta(store, first)["rows"]


def of_finding(store: Store, finding: dict) -> bool:
    """Whether a result of the report rests on such a table."""
    tables = store.manifest()["tables"]
    return any(t in tables and is_unsure(store, t) for t in finding.get("made") or {})
