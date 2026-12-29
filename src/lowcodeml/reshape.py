"""Columns to rows, rows to columns, a table turned on its side and lists taken apart, without SQL.

A file with visit_1 to visit_40 cannot be charted by visit. "rows" gives each visit a row of its own; "columns" is the
way back. "swap" makes every row a column, and "entries" gives each entry of a list such as ["a", "b"] a row. Each writes
one DuckDB query, which is saved with the new table and can be made again from newer rows.
"""

import json
import re
from collections import Counter
from collections.abc import Callable
from pathlib import Path

import duckdb

from . import counted, data, renames, sql
from . import portable as core
from .portable import DEEP, NULL_TOKENS, PipelineError
from .project import ACTOR, Store
from .sql import quoted

WAYS = ("rows", "columns", "swap", "entries")
MOST_SWAPPED = 1_000  # rows of a table that is turned on its side
EXACT = 2**53  # whole numbers above this change when they stand in a column with decimals

TOO_MANY = 50_000_000  # rows
MOST_COLUMNS, HIGHEST = 200, 1_000  # new columns, and as far as `most` can raise that
SHOWN = 5  # rows before and after
FEWEST = 2  # numbered columns that make a family
_NUMBERED = re.compile(r"^(.*?)(\d+)(\D*)$")
SUMMARIES = {
    "first": "first({0} ORDER BY {1}) FILTER (WHERE {2} AND {0} IS NOT NULL)",
    "average": "avg({0}) FILTER (WHERE {2})",
    "total": "sum({0}) FILTER (WHERE {2})",
    "lowest": "min({0}) FILTER (WHERE {2})",
    "highest": "max({0}) FILTER (WHERE {2})",
}
_NUMBERS_ONLY = ("average", "total")


def numbered(columns: list[str]) -> dict[str, dict[int, str]]:
    """Families of columns that differ only in their last number: {"visit": {1: "visit_1", 2: "visit_2"}}."""
    groups: dict[tuple[str, str], dict[int, str]] = {}
    for column in columns:
        if match := _NUMBERED.match(column):
            before, number, after = match.groups()
            if before.strip(" _.-") or after.strip(" _.-"):
                groups.setdefault((before, after), {}).setdefault(int(number), column)
    found: dict[str, dict[int, str]] = {}
    for (before, after), members in groups.items():
        if len(members) >= FEWEST:
            tail = after.strip(" _.-")
            name = tail if tail and tail.lower() not in {n.lower() for n in found} else ""
            name = name or f"{before}{after}".strip(" _.-")
            found[_free(name, set(found))] = dict(sorted(members.items()))
    return found


def new_in_families(
    families: dict[str, list[str]], before: set[str], columns: list[str]
) -> dict[str, list[str]]:
    """The numbered columns that belong to a family by their name and were not there before: a visit_4 after visit_1 to
    visit_3."""
    out = {}
    for name, members in families.items():
        ends = {(m[1], m[3]) for c in members if (m := _NUMBERED.match(c))}
        fresh = [c for c in columns if c not in before and c not in members]
        if more := [c for c in fresh if (m := _NUMBERED.match(c)) and (m[1], m[3]) in ends]:
            out[name] = more
    return out


def check(
    store: Store,
    table: str,
    way: str = "rows",
    *,
    families: dict[str, list[str]] | list[str] | None = None,
    counter: str | None = None,
    drop_blank: bool = False,
    row: list[str] | None = None,
    names: str | None = None,
    values: list[str] | None = None,
    summary: str | None = None,
    most: int = MOST_COLUMNS,
    as_text: bool = False,
    named: dict | None = None,
) -> dict:
    """What the new table would be, before anything is stored: its size, five rows before and after, and the SQL.

    way="rows" makes one row per number of `families`: names of families that `found` lists, or {new name: columns}.
    `counter` names the column with the number. `drop_blank` leaves out rows where all folded values are blank.

    way="columns" makes one column per value of `names`, filled from `values`. `row` are the columns that say what one
    row is about. `summary` (first, average, total, lowest or highest) is needed when several values fall into one
    place. At most `most` new columns, 200 unless you say more, up to 1,000.

    way="swap" makes every column a row and every row a column, which gets its name from the column `names`. `values` are
    the columns to turn, all others if left out. Text and numbers in one column become text, with `as_text`.

    way="entries" makes one row per entry of the lists in the column `names`. An empty list keeps its row with a blank,
    unless `drop_blank`. Fields inside the entries become columns. `counter` names the column with the place in the list.

    `named` belongs to a saved shape and says which columns its names meant.
    """
    if way not in WAYS:
        raise PipelineError(f"way must be one of: {', '.join(WAYS)}.")
    entry = store.table_entry(table)
    if way == "swap":
        _may_swap(store, table)
    now = _by_new_names(store, table, named, families=families, row=row, names=names, values=values)
    families, row, names, values = now.values()
    with (
        sql.workspace(store) as folder,
        sql.session(store, [table], Path(folder)) as (connection, notes, scope),
    ):
        kinds = {n: _kind(t) for n, t, *_ in connection.execute(f"DESCRIBE {quoted(table)}").fetchall()}
        rows = connection.sql(f"SELECT count(*) FROM {quoted(table)}").fetchall()[0][0]
        if way == "rows":
            plan = _to_rows(kinds, table, rows, families, counter, drop_blank, entry["roles"])
        elif way == "swap":
            plan = _swapped(connection, kinds, table, rows, names, values, as_text)
        elif way == "entries":
            plan = _to_entries(
                connection,
                kinds,
                table,
                rows,
                names,
                counter,
                drop_blank,
                entry["roles"],
                counted.least(store),
            )
        else:
            plan = _to_columns(connection, kinds, table, row, names, values, summary, most, entry["roles"])
        out = {"way": way, "rows_before": rows, "columns_before": len(kinds), "ready": "sql" in plan, **plan}
        out["warnings"] = [*plan.get("warnings", []), *notes]
        if out["ready"]:
            if way == "columns" or drop_blank:
                out["rows"] = sql._count(connection, plan["sql"])
            if out["rows"] > TOO_MANY:
                raise PipelineError(
                    f"The result would have {out['rows']:,} rows. At most {TOO_MANY:,} are possible. Leave some "
                    "rows or columns out first.",
                    "too_large",
                )
            read = [*dict.fromkeys(plan["reads"])]
            before = f"SELECT {', '.join(map(quoted, read))} FROM {quoted(table)}"
            out["before"] = _look(connection, before, Path(folder))
            out["after"] = _look(connection, plan["sql"], Path(folder))
            out["columns_after"] = len(out["after"]["columns"])
    if apart := data.rows_apart(store, [table]):
        out["warnings"].append(apart)
    out.pop("reads", None)
    return out | {"scope": {"note": scope}}


def saved(store: Store, name: str) -> dict | None:
    """The shape of a saved table, by the names that the columns of its table have today."""
    recipe = data.table_meta(store, name)["options"].get("reshape")
    if not recipe or recipe["table"] not in store.manifest()["tables"]:
        return recipe
    chosen = {k: recipe.get(k) for k in ("families", "row", "names", "values")}
    now = _by_new_names(
        store, recipe["table"], (renames.kept_by(recipe) or {}).get(recipe["table"]), **chosen
    )
    return {k: now.get(k, v) for k, v in recipe.items() if k != "named"}


def _by_new_names(store: Store, table: str, named: dict | None, *, families, row, names, values) -> dict:
    """What a shape chose before a column was renamed, by the names of today."""
    new = renames.since(store, table, named)
    if isinstance(families, dict):
        families = {n: [new.get(c, c) for c in made] for n, made in families.items()}
    return {
        "families": families,
        "row": row and [new.get(c, c) for c in row],
        "names": new.get(names, names),
        "values": values and [new.get(c, c) for c in values],
    }


def save(
    store: Store,
    name: str,
    table: str,
    accept_blanks: bool | list[str] = False,
    own_types: bool | list[str] = False,
    progress=None,
    tell: Callable[[dict], None] | None = None,
    **recipe,
) -> dict:
    """Keep the new table. Saving again under the same name makes it from the rows as they are today. `tell` gets what
    `check` found."""
    if progress:
        progress("Looking at the columns", None)
    found = check(store, table, **recipe)
    if not found["ready"]:
        raise PipelineError(found["sentence"], "not_ready")
    if tell:
        tell(found)
    if progress:
        progress("Saving the table", None)
    types, roles = {}, dict(found["roles"])
    source, was = data.table_types(store, table), store.table_entry(table)["roles"]
    for column, origin in found["came_from"].items():
        if source.get(origin) in core.WORD_TYPES or source.get(origin) in core.LENGTHS:
            types[column] = source[origin]
        if column == origin and was.get(origin) and column not in roles and was[origin] != "id":
            roles[column] = was[origin]
    if "group" in found["roles"].values():  # only one column can keep rows together
        roles = {c: r for c, r in roles.items() if r != "group" or c in found["roles"]}
    return sql.keep_result(
        store,
        found["sql"],
        name,
        label=f"{table}, {'one column' if found['way'] in ('columns', 'swap') else 'one row'} per {found['per']}",
        options={"reshape": found["recipe"] | {"named": {table: renames.names_kept(store, table)}}},
        warnings=[sql.TOTALS] if found["recipe"].get("summary") else [],
        defaults={"types": types, "roles": roles},
        came_from={c: (table, o) for c, o in found["came_from"].items()},
        fits={"accept_blanks": accept_blanks, "own_types": own_types},
        made={
            c: {"from": [[table, o] for o in m["from"]], "how": m["how"]} for c, m in found["made"].items()
        },
    )


def _look(connection: duckdb.DuckDBPyConnection, query: str, folder: Path) -> dict:
    import polars as pl

    df = pl.read_parquet(
        sql.write(connection, query, folder / "look.parquet", SHOWN, []), glob=False, memory_map=False
    )
    return {"columns": df.columns, "rows": data.json_rows(df)}


# ---- columns to rows


def _to_rows(
    kinds: dict[str, str],
    table: str,
    rows: int,
    families: dict[str, list[str]] | list[str] | None,
    counter: str | None,
    drop_blank: bool,
    roles: dict[str, str],
) -> dict:
    found = numbered(list(kinds))
    listed = [{"name": n, "columns": list(m.values()), "numbers": list(m)} for n, m in found.items()]
    if not families:
        say = (
            "Choose the columns that belong in rows."
            if found
            else "No columns here differ only in a number, such as visit_1 and visit_2."
        )
        return {"found": listed, "sentence": say, "rows": rows, "recipe": {"table": table, "way": "rows"}}
    chosen = _chosen(families, found, kinds)
    folded = [c for members in chosen.values() for c in members.values()]
    kept = [c for c in kinds if c not in folded]
    counters = sorted({n for members in chosen.values() for n in members})
    warnings, person, extra = [], _person(kept, roles), []
    counter = _free(counter or "number", {*kept, *chosen})
    parts = [quoted(c) for c in kept]
    if person is None:
        extra = [_free("source_row", {*kept, *chosen, counter})]
        person = extra[0]
        parts.insert(0, f"row_number() OVER () AS {quoted(extra[0])}")
        warnings.append(f"No column says whose row it is, so {person} counts the rows of {table}.")
    inner = [*parts, f"unnest([{', '.join(map(str, counters))}]) AS {quoted(counter)}"]
    for name, members in chosen.items():
        kind = {kinds[c] for c in members.values()}
        mixed = len(kind) > 1
        if mixed:
            warnings.append(f"{name} holds {' and '.join(sorted(kind))}, so it becomes text.")
        cells = [
            f"CAST({quoted(members[n])} AS VARCHAR)"
            if mixed and n in members
            else quoted(members[n])
            if n in members
            else "NULL"
            for n in counters
        ]
        inner.append(f"unnest([{', '.join(cells)}]) AS {quoted(name)}")
        if gone := [n for n in counters if n not in members]:
            warnings.append(f"{name} has no column for {_listed(gone)}, so it is blank there.")
    text = f"SELECT {', '.join(inner)}\nFROM {quoted(table)}"
    if drop_blank:
        blank = " AND ".join(f"{quoted(n)} IS NULL" for n in chosen)
        text = f"SELECT * FROM (\n{text}\n)\nWHERE NOT ({blank})"
    size = rows * len(counters)
    new = f"{len(folded):,} columns become {len(chosen):,}"
    first = next(iter(chosen))
    return {
        "found": listed,
        "sentence": f"Each row becomes {len(counters):,}, one per {counter}. {new}.",
        "per": counter,
        "rows": size,
        "sql": text,
        "warnings": warnings,
        "roles": {person: "group"},
        "came_from": {c: c for c in kept} | {n: next(iter(m.values())) for n, m in chosen.items()},
        "made": {c: {"from": [c], "how": []} for c in kept}
        | {n: {"from": list(m.values()), "how": [f"one row per {counter}"]} for n, m in chosen.items()}
        | {counter: {"from": [], "how": ["number in the names of the columns"]}}
        | {c: {"from": [], "how": ["number of the row"]} for c in extra},
        "reads": [*([person] if not extra else []), *list(chosen[first].values())[:4], *kept[:3]],
        "recipe": {
            "table": table,
            "way": "rows",
            "families": {n: list(m.values()) for n, m in chosen.items()},
            "counter": counter,
            "drop_blank": drop_blank,
        },
    }


def _chosen(families, found: dict[str, dict[int, str]], kinds: dict[str, str]) -> dict[str, dict[int, str]]:
    """{new name: {number: column}} for what was asked for."""
    if isinstance(families, list):
        if gone := [n for n in families if n not in found]:
            raise PipelineError(
                f"No numbered columns called {', '.join(gone)}. Found: {', '.join(found) or 'none'}.",
                "column_missing",
            )
        return {n: found[n] for n in families}
    chosen: dict[str, dict[int, str]] = {}
    for name, columns in families.items():
        if gone := [c for c in columns if c not in kinds]:
            raise PipelineError(f"No column named {', '.join(gone)}.", "column_missing")
        members = {int(m[2]): c for c in columns if (m := _NUMBERED.match(c))}
        if len(members) < len(
            columns
        ):  # names without a number, or with the same one twice: counted in order
            members = dict(enumerate(columns, 1))
        if len(members) < FEWEST:
            raise PipelineError(f"{name} needs at least {FEWEST} columns.")
        chosen[name] = dict(sorted(members.items()))
    every = [c for members in chosen.values() for c in members.values()]
    if twice := [c for c, n in Counter(every).items() if n > 1]:
        raise PipelineError(f"{', '.join(twice)} can only be in one group of columns.")
    if taken := [n for n in chosen if n in kinds and n not in every]:
        raise PipelineError(
            f"There is already a column called {', '.join(taken)}. Choose another name.", "exists"
        )
    return chosen


# ---- each entry of a list in a row of its own


def _to_entries(
    connection: duckdb.DuckDBPyConnection,
    kinds: dict[str, str],
    table: str,
    rows: int,
    column: str | None,
    counter: str | None,
    drop_blank: bool,
    roles: dict[str, str],
    few: int | None,
) -> dict:
    source, texts = quoted(table), [c for c, kind in kinds.items() if kind == "text"]
    recipe = {"table": table, "way": "entries", "names": column, "drop_blank": drop_blank}
    if not column:
        held = ", ".join(f"count(*) FILTER (WHERE {_is_list(quoted(c))})" for c in texts)
        seen = connection.sql(f"SELECT {held} FROM {source}").fetchall()[0] if texts else ()
        lists = [c for c, n in zip(texts, seen, strict=True) if n]
        say = (
            "Choose the column with the lists." if lists else 'No column here holds lists such as ["a", "b"].'
        )
        return {"lists": lists, "sentence": say, "rows": rows, "recipe": recipe}
    if column not in kinds:
        raise PipelineError(f"No column named {column}.", "column_missing")
    list_ = _is_list(quoted(column))
    lists, bare, size, empty = (
        connection.sql(
            f"SELECT count(*) FILTER (WHERE {list_}), count({quoted(column)}) FILTER (WHERE NOT {list_}), "
            f"sum(greatest(coalesce(CASE WHEN {list_} THEN json_array_length({quoted(column)}) END, 1), 1)), "
            f"count(*) FILTER (WHERE {quoted(column)} IS NULL OR CASE WHEN {list_} THEN "
            f"json_array_length({quoted(column)}) = 0 END) FROM {source}"
        ).fetchall()[0]
        if kinds[column] == "text"
        else (0, 0, 0, 0)
    )
    if not lists:
        raise PipelineError(f'{column} holds no lists such as ["a", "b"].')
    if size > TOO_MANY:
        raise PipelineError(
            f"The result would have {size:,} rows. At most {TOO_MANY:,} are possible. Leave some rows out first.",
            "too_large",
        )
    items = (
        f"CASE WHEN {list_} AND json_array_length({quoted(column)}) > 0 THEN from_json({quoted(column)}, "
        f"'[\"JSON\"]') WHEN {list_} OR {quoted(column)} IS NULL THEN [NULL] ELSE [to_json({quoted(column)})] END"
    )
    [[found]] = connection.sql(
        f"SELECT json_group_structure(e) FROM (SELECT unnest({items}) AS e FROM {source}) WHERE e IS NOT NULL"
    ).fetchall()
    fields = _fields(json.loads(found)) if found else []
    kept = [c for c in kinds if c != column]
    if len(fields) > MOST_COLUMNS:
        raise PipelineError(
            f"The entries of {column} have {len(fields):,} fields, and {MOST_COLUMNS} are allowed.",
            "too_large",
        )
    warnings, person, parts = [], _person(kept, roles), [quoted(c) for c in kept]
    taken = {*kept}
    counter = _free(counter or "number", taken)
    taken.add(counter)
    extra = []
    if person is None:
        extra = [_free("source_row", taken)]
        person = extra[0]
        taken.add(person)
        parts.insert(0, f"{quoted(person)}")
        warnings.append(f"No column says whose row it is, so {person} counts the rows of {table}.")
    if bare:
        warnings.append(
            f"{_so_many(bare, few)} without a list in {column}: what is written there stays, in one row."
        )
    if empty and not drop_blank:
        warnings.append(f"{_so_many(empty, few)} with nothing in the list: kept, with a blank.")
    new = {}
    for path in fields or [()]:
        name = _free(".".join([column, *path]), taken)
        taken.add(name)
        at = "".join("/" + p.replace("~", "~0").replace("/", "~1") for p in path)
        new[name] = f'json_extract_string("__entry", {_literal(at or "$")})'
    inside = (
        f'SELECT *, unnest(range(1, len("__items") + 1)) AS "__place", unnest("__items") AS "__entry"\n'
        f'FROM (SELECT *, {items} AS "__items"{f", row_number() OVER () AS {quoted(extra[0])}" if extra else ""} '
        f"FROM {source})"
    )
    shown = [*parts, f'"__place" AS {quoted(counter)}', *(f"{e} AS {quoted(n)}" for n, e in new.items())]
    text = f"SELECT {', '.join(shown)}\nFROM (\n{inside}\n)"
    if drop_blank:
        text += '\nWHERE "__entry" IS NOT NULL'
    many = f" The {len(new):,} fields inside them become columns." if fields else ""
    return {
        "sentence": f"Each entry of {column} gets a row of its own, counted in {counter}.{many}",
        "per": f"entry of {column}",
        "rows": size,
        "sql": text,
        "warnings": warnings,
        "roles": {person: "group"},
        "came_from": {c: c for c in kept},
        "made": {c: {"from": [c], "how": []} for c in kept}
        | {n: {"from": [column], "how": [f"one row per entry of {column}"]} for n in new}
        | {counter: {"from": [column], "how": ["place in the list"]}}
        | {c: {"from": [], "how": ["number of the row"]} for c in extra},
        "reads": [*([person] if not extra else []), column, *kept[:3]],
        "recipe": recipe | {"counter": counter},
    }


def _so_many(rows: int, few: int | None) -> str:
    """A number of rows, which an assistant does not get when it is about a few people."""
    if few and rows < few:
        return "A few rows"
    return f"{rows:,} row{'' if rows == 1 else 's'}"


def _is_list(column: str) -> str:
    """SQL for whether a text is a list. Blanks are none."""
    return f"coalesce(starts_with(ltrim({column}), '[') AND json_valid({column}), false)"


def _fields(shape, before: tuple[str, ...] = ()) -> list[tuple[str, ...]]:
    """The paths to all fields of entries that hold fields, none for plain entries."""
    if not isinstance(shape, dict) or not shape or len(before) == DEEP:
        return [before] if before else []
    return [path for key, inner in shape.items() for path in _fields(inner, (*before, key))]


# ---- rows and columns swapped


def _may_swap(store: Store, table: str) -> None:
    if data.lock_of(store, table):
        raise PipelineError(
            f"Test rows of {table} are set aside. In a swapped table each row is a column, so nothing could keep them "
            "apart. Swap the table first, or a copy of it from before.",
            "locked",
        )
    if ACTOR.get() and (counted.lone(store, table) or counted.is_unsure(store, table)):
        raise PipelineError(
            f"Rows of {table} can be about people, and a swap turns each of them into a column with a name. Only a person "
            "can do this, on the page 'Combine tables'.",
            "people",
        )


def _swapped(
    connection: duckdb.DuckDBPyConnection,
    kinds: dict[str, str],
    table: str,
    rows: int,
    names: str | None,
    values: list[str] | None,
    as_text: bool,
) -> dict:
    recipe = {"table": table, "way": "swap", "names": names, "values": values, "as_text": as_text}
    if gone := [c for c in [*([names] if names else []), *(values or [])] if c not in kinds]:
        raise PipelineError(f"No column named {', '.join(gone)}.", "column_missing")
    if rows > MOST_SWAPPED:
        raise PipelineError(
            f"{table} has {rows:,} rows, and each would become a column. At most {MOST_SWAPPED:,} are possible. Leave "
            'rows out first, or choose "one column per value".',
            "too_large",
        )
    source = quoted(table)
    if not names:
        every = ", ".join(f"count(DISTINCT CAST({quoted(c)} AS VARCHAR))" for c in kinds)
        seen = connection.sql(f"SELECT {every} FROM {source}").fetchall()[0]
        naming = [c for c, n in zip(kinds, seen, strict=True) if n == rows]
        say = "Choose the column that gives the new names."
        if not naming:
            say = "No column is different in every row, so nothing here can name the new columns."
        return {"naming": naming, "sentence": say, "rows": rows, "recipe": recipe}
    key = quoted(names)
    called = [v for (v,) in connection.sql(f"SELECT CAST({key} AS VARCHAR) FROM {source}").fetchall()]
    if blank := sum(v is None or not v.strip() for v in called):
        raise PipelineError(
            f"{names} is blank in {blank:,} rows, so {'they have' if blank > 1 else 'it has'} no name."
        )
    # SQL does not tell Visit from visit.
    if twice := [v for v, n in Counter(v.lower() for v in called).items() if n > 1]:
        raise PipelineError(
            f"{len(twice):,} values of {names} are there more than once, so they cannot name a column each. Choose a "
            'column that is different in every row, or "one column per value".'
        )
    turned = [c for c in values or kinds if c != names]
    if not turned:
        raise PipelineError("Choose at least one column to turn.")
    if lost := [c for c in turned if c.strip().lower() in NULL_TOKENS]:
        raise PipelineError(
            f"'{lost[0]}' as a value means a blank, so the name of this column would be lost. Rename it first."
        )
    of = {k: [c for c in turned if kinds[c] == k] for k in dict.fromkeys(kinds[c] for c in turned)}
    if names.lower() in {v.lower() for v in called}:
        raise PipelineError(
            f"A row is called {names}, like the column itself. Rename the column first.", "exists"
        )
    whole = _whole(connection, source, turned) if list(of) == ["numbers"] else []
    if (len(of) > 1 or whole) and not as_text:
        mixed = (
            f"{_and([f'{kind} ({_short(columns)})' for kind, columns in of.items()])}"
            if len(of) > 1
            else f"decimals and whole numbers with more than 15 digits ({_short(whole)})"
        )
        return {
            "sentence": f"The new columns would hold {mixed}. Make all of them text, or turn fewer columns.",
            "mixed": of if len(of) > 1 else {"long numbers": whole},
            "rows": rows,
            "recipe": recipe,
        }
    kind = "VARCHAR" if as_text and (len(of) > 1 or whole) else None
    cells = [f"CAST({quoted(c)} AS {kind})" if kind else quoted(c) for c in turned]
    columns = [f'any_value("__value") FILTER (WHERE "__name" = {_literal(v)}) AS {quoted(v)}' for v in called]
    text = (
        f'SELECT "__column" AS {key}, {", ".join(columns)}\n'
        f'FROM (SELECT CAST({key} AS VARCHAR) AS "__name", unnest(range({len(turned)})) AS "__at", '
        f'unnest([{", ".join(map(_literal, turned))}]) AS "__column", unnest([{", ".join(cells)}]) AS "__value" '
        f'FROM {source})\nGROUP BY "__column", "__at"\nORDER BY "__at"'
    )
    return {
        "sentence": f"Each of the {rows:,} rows becomes a column with its name from {names}, and each column a row.",
        "per": "row, turned on its side",
        "rows": len(turned),
        "sql": text,
        "warnings": ["All new columns hold text."] if kind else [],
        "roles": {},
        "came_from": {},
        "made": {names: {"from": [], "how": ["the names of the columns"]}}
        | {v: {"from": turned, "how": [f"the row where {names} is {v}"]} for v in called},
        "reads": [names, *turned[:6]],
        "recipe": recipe,
    }


def _whole(connection: duckdb.DuckDBPyConnection, source: str, columns: list[str]) -> list[str]:
    """Columns of whole numbers that decimals beside them would round."""
    types = dict(connection.execute(f"SELECT column_name, column_type FROM (DESCRIBE {source})").fetchall())
    integers = [c for c in columns if "INT" in types[c]]
    if len(integers) == len(columns) or not integers:
        return []
    far = ", ".join(f"coalesce(max(abs(CAST({quoted(c)} AS HUGEINT))), 0) > {EXACT}" for c in integers)
    seen = connection.sql(f"SELECT {far} FROM {source}").fetchall()[0]
    return [c for c, yes in zip(integers, seen, strict=True) if yes]


def _short(names: list[str]) -> str:
    return ", ".join(names[:3]) + (f" and {len(names) - 3:,} more" if names[3:] else "")


# ---- rows to columns


def _to_columns(
    connection: duckdb.DuckDBPyConnection,
    kinds: dict[str, str],
    table: str,
    row: list[str] | None,
    names: str | None,
    values: list[str] | None,
    summary: str | None,
    most: int,
    roles: dict[str, str],
) -> dict:
    if summary is not None and summary not in SUMMARIES:
        raise PipelineError(f"summary must be one of: {', '.join(SUMMARIES)}.")
    if not 1 <= most <= HIGHEST:
        raise PipelineError(f"most must be from 1 to {HIGHEST:,}.")
    for column in [*(row or []), *([names] if names else []), *(values or [])]:
        if column not in kinds:
            raise PipelineError(f"No column named {column}.", "column_missing")
    recipe = {"table": table, "way": "columns", "row": row, "names": names, "values": values}
    recipe |= {"summary": summary, "most": most}
    rows = connection.sql(f"SELECT count(*) FROM {quoted(table)}").fetchall()[0][0]
    if not names or not values:
        guess = row or ([p] if (p := _person(list(kinds), roles)) else [])
        return {
            "sentence": "Choose the column that gives the names and at least one with the values.",
            "rows": rows,
            "recipe": recipe | {"row": guess},
        }
    person = _person([c for c in kinds if c != names and c not in values], roles)
    row = row or ([person] if person else [])
    if not row:
        raise PipelineError("Say which columns name one row of the new table, such as a patient.", "no_row")
    if clash := {*row} & {names, *values} | ({names} & {*values}):
        raise PipelineError(f"{', '.join(sorted(clash))} can only have one job.")
    if summary in _NUMBERS_ONLY and (words := [v for v in values if kinds[v] != "numbers"]):
        raise PipelineError(
            f"{', '.join(words)} is no number, so it has no {summary}. Use first, lowest or highest."
        )
    source, key = quoted(table), quoted(names)
    found = [
        v
        for (v,) in connection.sql(
            f"SELECT DISTINCT {key} FROM {source} WHERE {key} IS NOT NULL ORDER BY 1 LIMIT {HIGHEST + 1}"
        ).fetchall()
    ]
    new = len(found) * len(values)
    if new > most:
        many = f"more than {HIGHEST:,}" if len(found) > HIGHEST else f"{new:,}"
        raise PipelineError(
            f"{names} would make {many} new columns, and {most:,} are allowed. "
            + (
                f"Set most to {new:,}, or leave rows out first."
                if new <= HIGHEST
                else "Leave rows out first."
            ),
            "too_large",
        )
    if not found:
        raise PipelineError(f"{names} is blank in every row.")
    by = ", ".join(map(quoted, row))
    warnings = []
    crowded, worst = connection.sql(
        f"SELECT count(*), coalesce(max(n), 0) FROM (SELECT count(*) AS n FROM {source} WHERE {key} IS NOT NULL "
        f"GROUP BY {by}, {key} HAVING count(*) > 1)"
    ).fetchall()[0]
    if blank := connection.sql(f"SELECT count(*) FROM {source} WHERE {key} IS NULL").fetchall()[0][0]:
        warnings.append(f"{blank:,} rows with a blank {names} have no column to go to.")
    unknown = " AND ".join(f"{quoted(c)} IS NULL" for c in row)
    if blank := connection.sql(f"SELECT count(*) FROM {source} WHERE {unknown}").fetchall()[0][0]:
        one = blank == 1
        warnings.append(
            f"{blank:,} {'row has' if one else 'rows have'} no {_and(row)}. "
            f"{'It becomes a row of its own' if one else 'They become one row together'}, as if "
            f"{'it' if one else 'they'} belonged to nobody. Leave {'it' if one else 'them'} out first if you know no better."
        )
    for column in row if row[1:] else ():
        others = _and([c for c in row if c != column])
        if blank := connection.sql(
            f"SELECT count(*) FROM {source} WHERE {quoted(column)} IS NULL AND NOT ({unknown})"
        ).fetchall()[0][0]:
            warnings.append(
                f"{blank:,} {'row has' if blank == 1 else 'rows have'} no {column}. Those with the same {others} become one "
                f"row, as if they belonged together. Leave them out first if you know no better."
            )
    others = [c for c in kinds if c not in {*row, names, *values}]
    same = _same_within(connection, source, by, others)
    if lost := [c for c in others if c not in same]:
        shown = ", ".join(lost[:5]) + (f" and {len(lost) - 5:,} more" if len(lost) > 5 else "")
        warnings.append(f"Left out, because it changes within one row of the new table: {shown}.")
    recipe |= {"row": row}
    if crowded and summary is None:
        return {
            "sentence": f"In {crowded:,} places up to {worst:,} values fall together. Choose which one to take: "
            f"{', '.join(SUMMARIES)}.",
            "crowded": crowded,
            "rows": rows,
            "warnings": warnings,
            "recipe": recipe,
        }
    taken, columns, came_from = {*row, *same}, [], {c: c for c in [*row, *same]}
    made = {c: {"from": [c], "how": []} for c in came_from}
    # Where every place has one value there is no order to look at, which is much faster.
    how = SUMMARIES[summary] if summary else "any_value({0}) FILTER (WHERE {2})"
    for value in values:
        for name in found:
            column = _free(f"{value}_{_plain(name)}", taken)
            taken.add(column)
            came_from[column] = value
            made[column] = {
                "from": [value],
                "how": [*([summary] if summary else []), f"where {names} is {name}"],
            }
            is_it = f"{key} = {_literal(name)}"
            columns.append(f"{how.format(quoted(value), quoted('__at'), is_it)} AS {quoted(column)}")
    kept = [f"first({quoted(c)}) AS {quoted(c)}" for c in same]
    text = (
        f"SELECT {', '.join([*map(quoted, row), *kept, *columns])}\n"
        f'FROM (SELECT *, row_number() OVER () AS "__at" FROM {source})\n'
        f'GROUP BY {by}\nORDER BY min("__at")'
    )
    return {
        "sentence": f"One row per {_and(row)}, with {new:,} new {'column' if new == 1 else 'columns'}.",
        "per": f"value of {names}",
        "rows": rows,
        "sql": text,
        "warnings": warnings,
        "roles": {},
        "came_from": came_from,
        "made": made,
        "reads": [*row, names, *values],
        "recipe": recipe,
    }


def _same_within(
    connection: duckdb.DuckDBPyConnection, source: str, by: str, columns: list[str]
) -> list[str]:
    """The columns with one value, or only blanks, in all rows of each group."""
    if not columns:
        return []
    each = ", ".join(
        f"count(DISTINCT {quoted(c)}) + CAST(count({quoted(c)}) BETWEEN 1 AND count(*) - 1 AS INTEGER) AS c{i}"
        for i, c in enumerate(columns)
    )
    worst = ", ".join(f"max(c{i})" for i in range(len(columns)))
    seen = connection.sql(f"SELECT {worst} FROM (SELECT {each} FROM {source} GROUP BY {by})").fetchall()[0]
    return [c for c, n in zip(columns, seen, strict=True) if (n or 0) <= 1]


# ---- helpers


def _person(columns: list[str], roles: dict[str, str]) -> str | None:
    """The column that says whose row it is."""
    for role in ("group", "id"):
        if one := next((c for c in columns if roles.get(c) == role), None):
            return one
    return next((c for c in columns if data.names_rows(c) and roles.get(c) is None), None)


def _kind(dtype: str) -> str:
    kind = str(dtype).upper()
    if kind.startswith(("DATE", "TIME")):
        return "dates"
    if kind == "BOOLEAN":
        return "yes and no"
    return "text" if kind.startswith(("VARCHAR", "ENUM")) else "numbers"


def _literal(value) -> str:
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, int | float):
        return repr(value)
    return "'" + str(value).replace("'", "''") + "'"


def _plain(value) -> str:
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip().lower() if isinstance(value, bool) else str(value).strip()


def _free(wanted: str, taken: set[str]) -> str:
    """The name, with a number behind it when there is one like it. SQL does not tell Visit from visit."""
    small, name, i = {t.lower() for t in taken}, wanted, 2
    while name.lower() in small:
        name, i = f"{wanted}_{i}", i + 1
    return name


def _listed(numbers: list[int]) -> str:
    return ", ".join(map(str, numbers[:5])) + (f" and {len(numbers) - 5:,} more" if len(numbers) > 5 else "")


def _and(words: list[str]) -> str:
    return " and ".join(filter(None, [", ".join(words[:-1]), words[-1]]))
