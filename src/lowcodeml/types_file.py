"""The types of a CSV file, in a small file beside it. A CSV file holds only text, so without it the zone of a moment, the
places of an amount or the meaning of a code would be lost on the way out and guessed on the way in."""

from __future__ import annotations

import json
from pathlib import Path

import polars as pl

from . import portable as core
from .portable import PipelineError
from .project import Store, write_json

ENDING = ".types.json"  # customers.csv.types.json belongs to customers.csv
LARGEST = 20_000_000  # bytes


def place(file: Path) -> Path:
    file = file if file.name else file.resolve()  # "." is a folder with a name too
    return file.parent / f"{file.name}{ENDING}"


def _as_written(kind: str) -> str:
    """The type in which a CSV file from the app holds these values: a date is year first there, whatever it was, and an
    amount has no sign."""
    return core.ways_of(kind)[0] if core.REGISTER[kind].written else kind


def write(store: Store, table: str, out: Path) -> None:
    from . import codes, data

    types = {c: _as_written(k) for c, k in data.table_types(store, table).items()}
    write_json(
        place(out),
        {
            "format": 1,
            "about": f"The types of the columns in {out.name}, written by Ithax-ML. Keep it beside that file.",
            "types": types,
            "meaning": codes.codes_of(store, table),
        },
    )


def read(file: Path) -> dict | None:
    """What stands beside a file that is to be added, not yet compared with its rows. A file that cannot be read says so
    in place of its types."""
    beside = place(file)
    if file.suffix.lower() != ".csv" or not beside.is_file():
        return None
    try:
        if beside.stat().st_size > LARGEST:
            raise ValueError
        said = json.loads(beside.read_text(encoding="utf-8"))
        types, meaning = said["types"], said.get("meaning", {})
        if said["format"] != 1 or not isinstance(types, dict) or not isinstance(meaning, dict):
            raise ValueError
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return {"wrong": f"{beside.name} cannot be read, so the types were worked out from the values."}
    return {"name": beside.name, "types": types, "meaning": meaning}


def fits(said: dict, lf: pl.LazyFrame, found: dict[str, str]) -> tuple[dict | None, list[str]]:
    """The types and meanings for the columns that are there, where every value fits, and notes. `found` are the types that
    the values alone gave. The file can come from anybody, so nothing in it is taken as it stands."""
    from . import codes
    from .data import came_twice, said_twice

    if "wrong" in said:
        return None, [said["wrong"]]
    wanted = {
        c: k for c, k in said["types"].items() if c in found and isinstance(k, str) and k in core.REGISTER
    }
    other = {c: k for c, k in wanted.items() if k != found[c]}
    failed = core.cast_failures(lf, other, 1) if other else {}
    types = {c: k for c, k in wanted.items() if c not in failed}
    taken, notes = [c for c in other if c not in failed], []
    if taken:
        notes.append(f"Types from {said['name']}: {', '.join(taken)}.")
    for column, f in failed.items():
        notes.append(
            f"{said['name']} gives '{column}' the type {other[column]}, but {f['count']:,} "
            f"value{'s do' if f['count'] != 1 else ' does'} not fit it. It stays {found[column]}."
        )
    for column, count in came_twice(lf, {c: types[c] for c in taken}).items():
        notes.append(said_twice(column, count))
    schema = core.cast_table(lf, {**found, **types}).collect_schema()
    meaning, proposed = {}, []
    for column, given in said["meaning"].items():
        if column not in found or column in failed or not isinstance(given, dict):
            continue
        try:
            if not isinstance(given.get("names", {}), dict):
                raise ValueError
            entry = codes._entry(
                column, {k: v for k, v in given.items() if k != "said"}, None, schema[column]
            )
        except (PipelineError, TypeError, ValueError, AttributeError):
            notes.append(f"What {column} means could not be read from {said['name']}.")
            continue
        meaning[column] = {k: v for k, v in entry.items() if k != "said"}
        if given.get("said") is True:
            proposed.append(column)
    if meaning:
        notes.append(f"What the values mean came from {said['name']}: {', '.join(meaning)}.")
    if proposed:
        notes.append(
            f"Models follow what {', '.join(proposed)} mean{'s' if len(proposed) == 1 else ''} only once you have looked at "
            "it and saved it: open the column to do so."
        )
    return {"types": types, "roles": {}, "codes": meaning}, notes
