"""Getting data in: copy the file, work out types over every row, and keep typed snapshots."""

from __future__ import annotations

import codecs
import contextlib
import csv
import difflib
import functools
import glob
import gzip
import hashlib
import io
import itertools
import json
import math
import os
import re
import shutil
import sqlite3
import tempfile
import time
import uuid
import zipfile
import zlib
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from contextvars import ContextVar
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import IO, Any

import duckdb
import polars as pl

from . import by_place, locked, matches, own_code, places, reading, renames, statfiles, store_files
from . import portable as core
from .folds import free_memory
from .portable import ROW, PipelineError
from .project import (
    ACTOR,
    KNOWN_WHEN,
    ROLES,
    Progress,
    Store,
    check_name,
    digest,
    fill_folder,
    fit_name,
    no_room,
    now,
    read_json,
    read_kept,
    replace,
    silent,
    size_words,
    write_atomic,
    write_json,
)
from .words import listed

CHUNK = 8 << 20
MAX_CLASSES = 100  # different values that a target may have in a classification project
LARGE = 20_000  # rows; below this, checking every type at once is as fast as guessing first
TEXT_FILES = {".csv", ".tsv", ".txt"}
JSON_FILES = {".json", ".jsonl", ".ndjson"}
EXCEL_FILES = {".xlsx", ".xlsm", ".xls", ".xlsb", ".ods"}
# What is shown of a file whose column names seem to stand further down.
FIRST_ROWS, FIRST_CELLS, FIRST_LETTERS = 8, 8, 40
DATABASE_FILES = {".sqlite", ".sqlite3", ".db", ".duckdb", ".ddb"}  # the content says which of the two it is


# ---- import

HEADING_BYTES = 1 << 20  # what is read of a file to tell whether its first row can be data


def import_table(
    store: Store,
    path: str | Path,
    name: str | None = None,
    *,
    like: str | None = None,
    sheet: str | None = None,
    header_row: int | None = None,
    name_rows: int | None = None,
    separator: str | None = None,
    encoding: str | None = None,
    quote: str | None = None,
    escape: bool | None = None,
    comment: str | None = None,
    skip_below: int | None = None,
    sql: str | None = None,
    short_lines: str | None = None,
    long_lines: str | None = None,
    missing_codes: str | None = None,
    catalog: str | Path | None = None,
    types: dict[str, str] | None = None,
    accept_blanks: bool | list[str] = False,
    own_types: bool | list[str] = False,
    keep_test_rows: bool = False,
    progress: Progress = silent,
) -> dict:
    """Copy a file into the project, read every row and record its checksum.

    What is not given is found, and where that is in doubt nothing is imported: the error names the setting that
    answers the question, and its details hold the likely answer. `look.look` shows the same before an import.

    `header_row` is the row with the column names, and 0 when the file has none. With `name_rows` = 2 the names stand
    in that row and the one below it, such as 2023 over Q1. `skip_below` rows below the names hold no data, such as
    units. `quote` is the sign around values, or "none"; with `escape`, a backslash stands before a quote that belongs
    to the value. Lines that begin with `comment` are left out. Lines with too few values are kept or left out
    (`short_lines`: "keep" or "leave_out"), those with too many can only be left out (`long_lines`).

    A file from SAS, SPSS or Stata brings texts for its columns and names for its codes. Codes that it marks as missing
    become blanks, or stay numbers with `missing_codes` = "keep". `catalog` is the .sas7bcat file with the names of a SAS
    file; one that lies beside it as formats.sas7bcat, or with the same name, is found.

    `types` are types chosen for columns, by their names in the file. "leave_out" keeps the column out of use.

    `like` reuses the types, roles and steps of another table, for next month's file or a scoring file, and how that
    file was read, where somebody had to say so. The file is then compared with that table, as also happens when it
    replaces one. Values that do not fit its types are refused, unless they may become blanks (`accept_blanks`) or the
    columns get the type of this file (`own_types`): True for all columns, or a list of names.

    `keep_test_rows` refuses new rows in which the test rows of the table that is replaced are not found again.
    """
    path = Path(path)
    name = name or free_name(store, table_name(path), path.name or path.resolve().name, path, sheet=sheet)
    given = {
        "sheet": sheet,
        "header_row": header_row,
        "name_rows": name_rows,
        "separator": separator,
        "encoding": encoding,
        "quote": quote,
        "escape": escape,
        "comment": comment or None,
        "skip_below": skip_below or None,
        "sql": sql,
        "short_lines": short_lines,
        "long_lines": long_lines,
        "missing_codes": missing_codes,
        "catalog": str(catalog) if catalog else None,
    }
    from . import types_file

    reading.check_settings(given)
    settings = {**(settings_like(store, like, path) if like else {}), **_said(given)}
    return add_table(
        store,
        name,
        lambda work: read_file(path, work, settings, progress),
        like=like,
        # The first row holds the names unless somebody says otherwise. Written down since the first version.
        options={"header_row": 1, **settings},
        types=types,
        said=types_file.read(path),
        accept_blanks=accept_blanks,
        own_types=own_types,
        progress=progress,
        place=places.of_file(store, path, Path(catalog) if catalog else None),
        keep_test_rows=keep_test_rows,
        ask="header_row" not in settings,
    )


def add_rows(
    store: Store,
    rows: Any,
    name: str,
    *,
    origin: str | None = None,
    like: str | None = None,
    types: dict[str, str] | None = None,
    accept_blanks: bool | list[str] = False,
    own_types: bool | list[str] = False,
    progress: Progress = silent,
) -> dict:
    """Keep rows that a Python script made or fetched: a Polars, pandas or Arrow table.

    `origin` says in your words where they come from, and stands wherever the name of a file would. How to connect and
    with which password stays in the script, so words that look like a sign-in are refused."""
    words = " ".join((origin or "rows from Python").split())
    if len(words) > 200:
        raise PipelineError("Keep origin within 200 letters.", "usage")
    if _SECRET.search(words):
        raise PipelineError(
            "origin looks like it holds a password. It is kept in the project and shown in reports, so say only where "
            "the rows come from, such as 'orders of June, from the shop database'.",
            "secret",
        )
    frame = _as_polars(rows)

    def fetch(work: Path) -> tuple[Path, dict]:
        progress("Writing the rows")
        target = work / "source.parquet"
        frame.lazy().sink_parquet(target) if isinstance(frame, pl.LazyFrame) else frame.write_parquet(target)
        sha, size = core.sha256_file(target), target.stat().st_size
        return _with_columns_only(target, new_meta(words, sha, size, {}, []))

    return add_table(
        store,
        name,
        fetch,
        like=like,
        options={},
        types=types,
        accept_blanks=accept_blanks,
        own_types=own_types,
        progress=progress,
    )


_SECRET = re.compile(
    r"[^\s/@]+:[^\s@]+@\S+|\b(password|passwd|pwd|secret|token|api[_-]?key)\s*[=:]\s*\S", re.I
)


def _as_polars(rows: Any) -> pl.DataFrame | pl.LazyFrame:
    if isinstance(rows, pl.LazyFrame):
        return rows
    if isinstance(rows, pl.DataFrame):
        return rows.rechunk()
    kind = type(rows).__module__.split(".")[0]
    try:
        if kind == "pandas":  # an index with a name is a column that somebody set aside
            index = getattr(rows, "index", None)
            named = index is not None and any(n is not None for n in index.names)
            out = pl.from_pandas(rows, include_index=named)
        elif hasattr(rows, "__arrow_c_stream__"):
            out = pl.DataFrame(rows)
        else:
            raise PipelineError(
                f"add takes a path, or a Polars, pandas or Arrow table, not {type(rows).__name__}.", "usage"
            )
    except (ImportError, pl.exceptions.PolarsError, TypeError, ValueError) as error:
        raise PipelineError(f"These rows cannot be read: {_first_line(error)}.", "unreadable") from error
    return (out if isinstance(out, pl.DataFrame) else out.to_frame()).rechunk()


def _said(options: dict) -> dict:
    return {k: v for k, v in options.items() if v is not None}


def settings_like(store: Store, table: str, path: Path) -> dict:
    """How the file of this table was read, as far as somebody had to say so. Only for a file of the same kind."""
    meta = table_meta(store, table)
    if Path(meta["source"]["name"]).suffix.lower() != path.suffix.lower():
        return {}
    kept = {k: v for k, v in meta["options"].items() if k in reading.SETTINGS}
    if "header_row" not in meta.get("chosen", ()) and kept.get("header_row") == 1:
        del kept["header_row"]  # nobody chose it
    if "header_row" in kept:  # below it could be rows of data, when the new file has no title
        from .look import columns_of

        before = set(meta["columns"])
        if len(before & set(columns_of(path, kept))) < len(before) / 2:
            kept = {k: v for k, v in kept.items() if k not in ("header_row", "name_rows", "skip_below")}
    return kept


def read_file(path: Path, work: Path, settings: dict, progress: Progress = silent) -> tuple[Path, dict]:
    """Write the rows of a file into a work folder. What `settings` do not say is found, or asked."""
    asks = {"header_row", "separator", "encoding"} - settings.keys()
    options = {**dict.fromkeys(reading.SETTINGS), "header_row": 1, **settings, "ask": asks}
    before = path.stat() if path.is_file() else None
    source, meta = _copy_in(path, work, options, progress)
    if source.suffix == ".parquet":  # a file of text said its names where it was read
        by_place.note(
            c for c in store_files.scan_source(source, meta["dialect"]).collect_schema() if c != ROW
        )
    if before and not options.get("rows"):
        after = path.stat()
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise PipelineError(
                f"{path.name} is still being written: it changed while it was copied. Try again when it is ready.",
                "being_written",
            )
    return source, {**meta, "chosen": sorted(settings)}


def table_name(path: str | Path) -> str:
    """What the table of a file or a folder is called when nobody names it."""
    path = Path(path)
    if path.is_dir():
        return fit_name(path.resolve().name)
    path = Path(path.stem) if path.suffix.lower() == ".gz" else path
    return fit_name(path.stem.replace("*", ""))


def free_name(
    store: Store,
    name: str,
    source: str,
    path: Path | None = None,
    *,
    sheet: str | None = None,
    together: bool = False,
    part: bool = False,
) -> str:
    """The `name` that was made from the name of a file, unless a table from something else has it: nobody asked to
    replace that one. The same file again updates its table. `source` is what the table is said to come from, and `path`
    its file. `together` says that it is made of several parts, and `part` that it is one of several tables from a file."""
    if name not in store.manifest()["tables"]:
        return name
    meta = table_meta(store, name)
    # Tables with the same rows share their meta.json, and it names the first file. The place belongs to this table.
    before = places.name_of(store.table_entry(name).get("place")) or meta["source"]["name"]
    of = meta["options"].get("sheet")
    other_part = bool(sheet and of and sheet != of)
    same = before == source or (before == "*.parquet" and not Path(source).suffix)  # a folder, before 0.2.0b5
    if not same and path and path.is_file():  # an upload has no place, and the same rows can't be lost
        same = core.sha256_file(path) == meta["source"]["sha256"]
    if same and not other_part and together == ("together" in meta["options"]):
        return name
    was, new = (f"{of} in {before}", f"{sheet} in {source}") if other_part else (before, source)
    if was == new:
        was, new = (f"{before} alone", "several parts") if together else ("several parts", f"{source} alone")
    way = (
        "Put a word before the names (--name, in Python name=)."
        if part
        else f"Give it another name (--name, in Python name=), or the name '{name}' if it should replace that table."
    )
    raise PipelineError(
        f"The project has a table '{name}' already, made from {was}. The one from {new} would get the same name. {way}",
        "exists",
    )


def add_table(
    store: Store,
    name: str,
    fetch: Callable[[Path], tuple[Path, dict]],
    *,
    like: str | None = None,
    options: dict,
    defaults: dict | None = None,
    types: dict[str, str] | None = None,
    accept_blanks: bool | list[str] = False,
    own_types: bool | list[str] = False,
    progress: Progress = silent,
    ask: bool = False,
    place: dict | None = None,
    keep_test_rows: bool = False,
    as_text: bool = False,
    said: dict | None = None,
    logged: dict | None = None,
) -> dict:
    """Store what `fetch` writes into a work folder as an unchangeable snapshot, and name it in the project.

    `defaults` are types and roles to start with when the name is new and `like` is not used. `types` are chosen for
    this table and win over all others; values that do not fit them are refused like those of `like`. With `ask`, names that
    look like the first row of data are a question. `place` is where the file can be found again, see `places.py`.
    `as_text` says that a column of texts was meant as one, as in a database, so no number or date is looked for in it.
    `said` is what stands in the file with the types beside it.
    """
    from . import counted, types_file

    name = check_name(name, "table name")
    if like:
        store.table_entry(like)
    was = table_meta(store, name) if name in store.manifest()["tables"] else None
    with tempfile.TemporaryDirectory(dir=store.work_folder(), ignore_cleanup_errors=True) as folder:
        work = Path(folder) / "table"
        work.mkdir()
        source, meta = fetch(work)
        _known_again(store, name, meta)
        again = was and was["source"]["sha256"] == meta["source"]["sha256"]
        if again and "exact" in meta["source"] and "exact" not in was["source"]:
            meta["notes"].append(
                "This is the same file as before. An older version of the app cut its numbers after 9 decimals. Now "
                "they have all their digits, so what was made from the table is out of date."
            )
        kept = {
            k: v for k, v in options.items() if v is not None and k != "catalog"
        }  # a place on this computer
        meta |= {"imported": now(), "options": kept}
        try:
            progress("Counting the rows")
            lf = store_files.scan_source(source, meta["dialect"])
            meta["rows"] = lf.select(pl.len()).collect(engine="streaming").item()
            schema = lf.collect_schema()
            columns = [c for c in schema if c != ROW]
            if not columns or not meta["rows"]:
                empty = (
                    "The query returned no rows."
                    if "inputs" in meta["source"]
                    else "The file has no data rows."
                )
                raise _title_rows(empty, meta) or PipelineError(empty, "empty")
            meta["columns"] = columns
            if ACTOR.get() and not {"inputs", "copied", "files"} & meta["source"].keys():
                path = (place or {}).get("path")
                counted.check_closed(store, meta["source"], columns, options, path, meta.get("top", ()))
            types = by_place.meant(types, columns)
            own_types, accept_blanks = (by_place.meant(one, columns) for one in (own_types, accept_blanks))
            if source.suffix == ".csv":  # often not the bytes of the given file, such as an Excel file
                meta["checksum"] = core.sha256_file(source)
            elif not given(meta):  # written by the app, and again by every conversion
                meta["checksum"] = store_files.rows_sha256(source)
            if counted.loses_people(store, name, meta):
                meta["source"]["unsure"] = True
            # Used where the comma is the decimal mark. A table of several parts knows it by column.
            comma = meta.pop("comma", None) or meta["dialect"].get("separator") == ";"
            progress(f"Working out the types from {meta['rows']:,} rows")
            view = work / "typed.parquet"
            fits = source.stat().st_size < free_memory()  # Polars holds rows that the disk is too slow for
            meta["signs"] = {}
            doubts: list[dict] = []
            kinds = meta.pop("kinds", None) or {}
            meta["types"], notes = infer_types(
                lf,
                meta["rows"],
                prefer_comma=comma,
                view=view if fits else None,
                signs=meta["signs"],
                as_text=as_text,
                doubts=doubts,
                zone=meta["source"].get("zone"),
                kinds=kinds,
            )
            doubts += (of_parts := meta.pop("doubts", []))
            notes += [d["note"] for d in of_parts]
            settled = {d["note"] for d in doubts if d["column"] in (types or {})}  # somebody has answered
            notes = [n for n in notes if n not in settled]
            if offsets := _offsets(lf, meta["types"]):
                meta["offsets"] = offsets
                notes += [_NO_ZONE.format(c) for c in offsets if not core.zone_of((types or {}).get(c, ""))]
            same_names = columns == columns_of(store, like or name)  # somebody has looked at them before
            if ask and not same_names and (doubt := doubt_names(lf, meta, meta["types"])):
                raise doubt
            meta.pop("header", None)
            if ACTOR.get() and "inputs" not in meta["source"] and not keep_test_rows:
                _person_says(store, like or name, [d for d in doubts if d["note"] not in settled], columns)
            notes += _nones(lf, meta["types"])
            meta["row_numbers"] = _row_numbers(lf, meta["types"])
            meta["empty"] = _empty(lf, meta["types"])
            meta["few_values"] = _few_values(lf, meta["types"], meta["rows"])
            meta["id"] = snapshot = _snapshot_id(meta)
            _repair(store, meta, source)  # before anything reads the stored file, to compare it with this one
            missing = _layout(store, like or name, set(columns))
            chosen, unused = _chosen_types(types or {}, meta["types"])
            own: list[str] = []
            view_types = meta["types"]
            if chosen and not (like or name in store.manifest()["tables"]):
                own = _listed(own_types, columns)
                chosen = {c: t for c, t in chosen.items() if c not in own}
                _check_chosen(lf, chosen, meta, _listed(accept_blanks, columns))
            if like or name in store.manifest()["tables"]:
                progress(f"Comparing with {like or name}")
                known = _Before(store, like or name, chosen)
                own = known.own(own_types, meta["types"])
                meta["compared"] = known.compare(lf, view, fits, meta, own, accept_blanks) | missing
                several = known.several(name) if was else []
                meta["compared"]["says"] = several + _says(meta["compared"])
                view_types = known.view_types
            elif said:
                defaults, about = types_file.fits(said, lf, meta["types"])
                notes += about
            if view.exists():  # keep it under the name that a table with these types looks for
                kept = work / _view_name(view_types, [], "")
                with contextlib.suppress(OSError):
                    store_files.take(store, view, kept)
                    write_json(kept.with_suffix(".json"), [])
        except (pl.exceptions.PolarsError, OSError) as error:
            if full := no_room(store.path, error):
                raise full from error
            if isinstance(error, OSError):
                raise
            message = f"The file could not be read: {_first_line(error)}.{_quotes(error)}"
            raise _title_rows(message, meta) or PipelineError(message, "unreadable") from error
        del meta["likely_header"], meta["first_rows"]
        meta.pop("count", None)
        meta.pop("top", None)
        meta["notes"] += meta.get("compared", {}).get("says", []) + notes
        if sides := locked.sides(store, meta):
            meta["source"]["sides"] = sides
        if behind := locked.behind(store, meta, name):
            meta["source"]["behind"] = behind
        if steps := locked.steps(store, meta, name):
            meta["source"]["steps"] = steps
        held = _held(store, name, meta, lf, progress)
        missing_test = _lost(store, name, meta["id"], held)
        if keep_test_rows and missing_test:
            raise _all_locked(name, missing_test[0], meta.get("compared", {}))
        meta["notes"] += locked.words(name, held)
        if like in (None, name) and name in store.manifest()["tables"]:
            meta["notes"] += _without_name(store.table_entry(name), lf)
        if not meta["source"].keys() & {
            "inputs",
            "copied",
        }:  # what is made from a table comes without test rows
            said = {n for n, f in (held or {}).get("from", {}).items() if f["found"] and not f.get("nearly")}
            said |= {name} if store.sets_aside and name in locks(store.manifest()) else set()
            meta["notes"] += locked.not_found([m for m in missing_test if m["table"] not in said])
        others = locked.without(store, name) if was and was["id"] != meta["id"] else {}
        stored = store_files.find(store.path / "data" / snapshot / "source")
        # A given file stays as it is, like a text file. Everything above reads it.
        if not given(meta) and source.suffix in store_files.FORMS.values() and not stored:
            progress("Storing the rows")
            source = store_files.take(store, source, work / "source")
        meta["file"] = source.name
        write_json(work / "meta.json", meta)
        # Files and name appear under one lock, so a clean-up never sees the files as unused in between.
        store.update(
            lambda manifest: _name_table(
                store,
                manifest,
                name,
                like,
                meta,
                work,
                defaults,
                own,
                chosen,
                unused,
                held,
                place,
                others,
                was is None,
            )
        )
    replaced = was["rows"] if was else None
    blank = {c: f["count"] for c, f in meta.get("compared", {}).get("misfits", {}).items()}
    event, made = "table imported", {"file": meta["source"]["name"]}
    if "inputs" in meta["source"]:
        made_by = {"combine": "tables combined", "reshape": "table reshaped"}
        event = next((e for k, e in made_by.items() if k in meta["options"]), "table made with SQL")
        made = {"inputs": list(meta["source"]["inputs"])}
    elif "copied" in meta["source"]:
        event, made = "table copied", {"copy_of": meta["source"]["copied"]["table"]}
    store.audit(
        event,
        table=name,
        **made,
        sha256=meta["source"]["sha256"],
        rows=meta["rows"],
        **({"rows_before": replaced} if was else {}),
        **({"made_blank": blank} if blank else {}),
        **(logged or {}),
    )
    if ACTOR.get() and "inputs" not in meta["source"] and "copied" not in meta["source"]:
        meta["notes"] = [*meta["notes"], *counted.take_over(store, name)]
    more = {"replaced": replaced, "now_outdated": now_outdated(store, name)}
    if chosen:
        more["types"] = meta["types"] | chosen
    if names := meta["source"].get("codes"):
        from . import codes

        called, said = names_now(store, name), meta["source"].get("titles", {})
        ready = {called.get(c, c): {"names": n, "title": said.get(c, "")} for c, n in names.items()}
        found = codes.take(store, name, ready, only_new=True)
        meta["notes"] += [
            f"{c}: names for its codes, {len(e['names'])} in all." for c, e in found["codes"].items()
        ]
        meta["notes"] += [f"No names for the codes of {o['column']}: {o['why']}" for o in found["left_out"]]
    return {"table": name, **meta, **more}


def _snapshot_id(meta: dict) -> str:
    made_from = [
        meta["source"][k]
        for k in ("inputs", "origins", "copied", "rows_sha256", "unsure", "exact")
        if k in meta["source"]
    ]
    # `named` only says which columns the names meant, so it makes no other table.
    settings = {
        k: {a: b for a, b in v.items() if a != "named"} if k in ("combine", "reshape") else v
        for k, v in meta["options"].items()
    }
    return digest([meta["source"]["sha256"], meta["dialect"], settings, *made_from])


def _repair(store: Store, meta: dict, source: Path) -> None:
    """Put the file that is imported again in the place of the project's copy, when that is damaged."""
    folder = store.path / "data" / meta["id"]
    stored = store_files.find(folder / "source") or folder / source.name
    if not stored.is_file():
        return
    before = snapshot_meta(store, meta["id"])
    if not is_damaged(stored, {**meta, **before}):
        return
    copy = source.with_name(f"again{source.suffix}")
    shutil.copyfile(source, copy)
    if source.suffix != ".csv" and not given(meta):
        copy = store_files.take(store, copy, source.with_name("again"))
    whole = stored.with_name(f"source{copy.suffix}")
    replace(copy, whole)
    if whole != stored:  # it had the other form
        stored.unlink()
    if "checksum" in meta:  # another version of the app may write the same rows a little differently
        write_json(folder / "meta.json", {**before, "checksum": meta["checksum"]})


LEAVE_OUT = "leave_out"  # said in place of a type: the column stays in the file and gets no use


def _chosen_types(types: dict[str, str], found: dict[str, str]) -> tuple[dict[str, str], list[str]]:
    """Types that somebody chose before the import, and the columns that they do not want to use."""
    _check_columns(types, found)
    if wrong := next((t for t in types.values() if t != LEAVE_OUT and t not in core.TYPES), None):
        raise PipelineError(f"Unknown type '{wrong}'. Use one of: {', '.join(core.TYPES)} or {LEAVE_OUT}.")
    unused = [c for c, t in types.items() if t == LEAVE_OUT]
    if len(unused) == len(found):
        raise PipelineError("Every column is left out. Keep at least one.", "empty")
    return {c: t for c, t in types.items() if t != LEAVE_OUT}, unused


def _person_says(store: Store, model: str, doubts: list[dict], columns_of_file: Iterable[str]) -> None:
    """Refuse a file of an assistant in which a column can be read in two ways, unless the table before knows it. The
    columns are told by their place, and can be given so: a name can be that of the first row of data."""
    old = store.manifest()["tables"].get(model)
    known = snapshot_meta(store, old["snapshot"])["columns"] if old else ()
    asks, order = [], [c for c in columns_of_file if c != ROW]
    values = {d["column"] for d in doubts if like_data([d["column"]])[0]}
    for code, words in (
        ("day_or_month", "date_dmy if the day comes first, date_mdy if the month does, or text"),
        ("thousands", "number if the dot is the decimal mark, or amount_comma if it separates thousands"),
        ("commas", "amount_comma if the comma is the decimal mark, or amount if it separates thousands"),
    ):
        columns = [d["column"] for d in doubts if d["code"] == code and d["column"] not in known]
        columns = [f"column {order.index(c) + 1}" for c in dict.fromkeys(columns)]
        if columns:
            asks.append((columns, f"{', '.join(columns)}: {words}"))
    if asks:
        names = " If the file has no names of columns, set header_row to 0 first." if values else ""
        raise PipelineError(
            f"These columns can be read in two ways. {'; '.join(a for _, a in asks)}. Nothing was added. Ask the user which "
            f"is right, then give the types.{names}",
            "two_ways",
            [{"column": c} for columns, _ in asks for c in columns],
        )


def _check_chosen(lf: pl.LazyFrame, chosen: dict[str, str], meta: dict, accepted: list[str]) -> None:
    """Refuse values that do not fit a chosen type, and count those that may become blanks."""
    found = meta["types"]
    lost = core.cast_failures(lf, {c: t for c, t in chosen.items() if found[c] != t})
    lost = {c: {**f, "type": chosen[c], "own": found[c], "of": meta["rows"]} for c, f in lost.items()}
    if refused := {c: f for c, f in lost.items() if c not in accepted}:
        raise _refusal(None, refused)
    meta["notes"] += [
        f"'{c}': {f['count']:,} of {f['of']:,} values do not fit the type {f['type']} and were accepted as blanks."
        for c, f in lost.items()
    ]


def _known_again(store: Store, name: str, meta: dict) -> None:
    """Give a table its origin back when its file is one that the app wrote: what a model got in a run."""
    from . import counted

    source = meta["source"]
    if not source.keys() & {"inputs", "copied", "of_run", "origins"}:
        if known := locked.known_file(store, source["sha256"]):
            source |= known
            run, table = known["of_run"]["run"], known["of_run"]["table"]
            meta["notes"].append(
                f"This is the table that the model of run {run} got, made from {table}. Test rows of {table} stay "
                "locked in it too."
            )
        elif of := prepared_of(store, name):
            meta["notes"].append(not_known_again(of, "are no longer"))
    elif locked.came_prepared(store, counted.behind(meta)):
        source["after_prepared"] = True


CHANGED = "This file isn't recognised as the table that the model of run"


def prepared_of(store: Store, table: str) -> dict | None:
    """The run and the table that a prepared table came from, also when changed files took its place since."""
    if not (entry := store.manifest()["tables"].get(table)):
        return None
    source = snapshot_meta(store, entry["snapshot"])["source"]
    return source["of_run"] if "prepared" in source else entry.get("changed_prepared")


def not_known_again(of: dict, state: str) -> str:
    """What is lost when another file takes the place of a prepared table. `state` says since when."""
    return (
        f"{CHANGED} {of['run']} got, because it was changed. Test rows of {of['table']} in it {state} hidden. To hide "
        "them, save the table of the run again and add that file."
    )


def _held(store: Store, name: str, meta: dict, lf: pl.LazyFrame, progress: Progress) -> dict | None:
    """The test rows of other tables, and of the one that is replaced, that are in a new table too."""
    manifest = store.manifest()
    before = manifest["tables"].get(name)
    if before and before["snapshot"] == meta["id"]:
        return before.get("locked")
    own = locks(manifest).get(name)
    past = locked.ended(store, manifest)
    if not (splits := locked.candidates(manifest, name, meta["id"], past, {name: own} if own else None)):
        return None
    progress("Looking for locked test rows")
    known = locked.sure((before or {}).get("locked")) | ({own} if own else set())
    return locked.find(store, meta, core.cast_table(lf, meta["types"]), splits, before=known, table=name)


def _lost(store: Store, name: str, snapshot: str, held: dict | None) -> list[dict]:
    """Test rows that are not found among the rows that take the place of a table, see `locked.lost`."""
    manifest = store.manifest()
    of = {}
    if own := locks(manifest).get(name):
        of[own] = read_json(store.path / "splits" / own / "split.json")["rows"]["test"]
    return locked.lost(manifest, name, snapshot, held, of)


def _all_locked(name: str, lost: dict, compared: dict) -> PipelineError:
    """Rows are not replaced by an update when one of the test rows cannot be found among the new ones."""
    n = lost["missing"]
    if gone := compared.get("missing"):
        new = compared["new"]
        many, names = len(gone) > 1, ", ".join(gone[:5]) + (" …" if len(gone) > 5 else "")
        return PipelineError(
            f"The file no longer has the column{'s' * many} {names}"
            + (f", but it has {', '.join(new[:5])}, which {name} does not have" if new else "")
            + f". Without {'them' if many else 'it'}, {n:,} of the {lost['of']:,} test rows of {lost['table']} cannot "
            "be found in the new rows, and they would be shown and used for training. Nothing was changed. If a column "
            "only got another name, give it the old one in the file. If not, add the file by hand under the name "
            f"{name}, then set test rows aside again.",
            "test_rows",
            [lost | {"missing_columns": gone, "new_columns": new}],
        )
    return PipelineError(
        f"{n:,} of the {lost['of']:,} test rows of {lost['table']} {'was' if n == 1 else 'were'} not found in the new "
        "rows. They are gone, or a value in them changed, and then they would be shown and used for training. "
        f"Nothing was changed. To go on, add the file by hand under the name {name}, then set test rows aside again.",
        "test_rows",
        [lost],
    )


def types_like(store: Store, old: dict, found: dict[str, str]) -> dict[str, str]:
    """The types that a file gets from the table whose layout it follows, where they differ from what was `found`."""
    imported = snapshot_meta(store, old["snapshot"])["types"]
    # A column that was renamed can have its new name in the next file already.
    called = {c: n if c not in found else c for c, n in core.names_after(old["steps"], imported).items()}
    types = {called[c]: t for c, t in old["types"].items() if called.get(c, c) in found}
    # Same meaning as the reference table: its detected types win over this file's own detection.
    for column, kind in ((called[c], t) for c, t in imported.items()):
        if column in found and kind != found[column]:
            types.setdefault(column, kind)
    return types


def _mixed_words(column: str, marks: list[str]) -> str:
    return (
        f"'{column}' has values with {', '.join(marks[:-1])} and {marks[-1]}, which are not the same amounts."
    )


def _measures_kept(measures: dict[str, str | bool], columns: Iterable[str]) -> dict:
    """What was said about several measures in one column, as far as a new version of the table, or a copy, has the columns."""
    kept = {c: by for c, by in measures.items() if c in columns and (not by or by in columns)}
    return {"measures": kept} if kept else {}


def _layout(store: Store, model: str, present: set[str]) -> dict[str, list[str]]:
    """Columns that only one of the two has. Refuses when a step needs one that is missing."""
    old = store.manifest()["tables"].get(model)
    if old is None:
        return {}
    before = set(snapshot_meta(store, old["snapshot"])["columns"])
    missing, now, made = before - present, {c: c for c in before | present}, set()
    file_name = core.names_before(old["steps"], before)
    # New rows to score have none.
    target = {file_name.get(c, c) for c, r in old["roles"].items() if r in ("target", "event")}
    for number, step in enumerate(old["steps"], 1):
        reads = core.step_columns(step) or set()
        if step["op"] == "rename":
            _new_names_fit(number, step, now, missing, model)
            now = {c: step["names"].get(n, n) for c, n in now.items()}
            made = {step["names"].get(c, c) for c in made}
            continue
        if lost := {c for c in missing - target if now[c] in reads and now[c] not in made}:
            raise PipelineError(
                f"This file has no column {', '.join(sorted(lost))}, which step {number} of '{model}' uses. Add "
                "the column to the file, or import it as a table of its own, without the layout of another.",
                "column_missing",
            )
        if step["op"] == "derive":
            made.add(step["name"])
    return {"missing": sorted(missing), "new": sorted(present - before)}


def _new_names_fit(number: int, step: dict, now: dict[str, str], missing: set[str], model: str) -> None:
    """A file may have the old name of a column or the new one. With both, nobody knows which one is meant. With the new
    one alone, it is the column from here on."""
    there = {now[c]: c for c in now if c not in missing}
    for old, new in step["names"].items():
        if new not in there or new in step["names"]:
            continue
        if old in there:
            raise PipelineError(
                f"This file has both {there[old]} and {there[new]}, and step {number} of '{model}' gives {old} the "
                f"name {new}. Leave one of them out of the file, or import it as a table of its own.",
                "exists",
            )
        if gone := next((c for c in missing if now[c] == old), None):
            missing.discard(gone)


_SEEN_AGAIN = (
    "replace",
    "blank",
    "tidy",
    "letters",
    "filter",
)  # a fix of these kinds that finds nothing may be out of date


class _Before:
    """The table whose layout a new file follows, or that it replaces, to compare the file with it. Locked test rows
    stay out: a label that only they have counts as new, because naming it as known would show what they hold."""

    def __init__(self, store: Store, table: str, chosen: dict[str, str] | None = None):
        self.store, self.table, self.chosen = store, table, chosen or {}
        self.entry = store.manifest()["tables"][table]
        self.meta = snapshot_meta(store, self.entry["snapshot"])

    def own(self, asked: bool | list[str], found: dict[str, str]) -> list[str]:
        """The columns that keep the type found in the new file. Money with more places than before is one of them."""
        before = types_like(self.store, self.entry, found)
        longer = [
            c
            for c, t in before.items()
            if {t, found[c]} <= core.EXACT_TYPES
            and core.read_as(t) == core.read_as(found[c])
            and core.REGISTER[t].polars.scale < core.REGISTER[found[c]].polars.scale
        ]
        return list(dict.fromkeys([*_listed(asked, list(found)), *longer]))

    def rows(self) -> pl.LazyFrame:
        lf = _typed_rows(self.store, self.table, file_types(self.store, self.table))
        active = self.store.manifest().get("active_split")
        return (
            _without_test_rows(self.store, self.table, lf, active["id"])
            if active and active["table"] == self.table
            else lf
        )

    def known(self, types: dict[str, str], rows: pl.LazyFrame) -> dict[str, dict]:
        """What to compare per column. New ids, dates and columns that are not used are no news."""
        now, compared = core.names_after(self.entry["steps"], types), {}
        roles = {c: self.entry["roles"].get(n) for c, n in now.items()}
        described = core.describe_columns(rows, {c: t for c, t in types.items() if c in self.meta["types"]})
        for column, facts in described.items():
            role = roles.get(column)
            if role == "ignore":
                continue
            if role in ("target", "event"):  # rows to score have none
                facts.pop("blanks")
            if role in ("id", "group", "time") or names_rows(column):
                facts.pop("labels", None)
            compared[column] = facts
        amounts = [c for c in compared if types[c] in core.SIGNED_TYPES]
        signs = self.meta.get("signs", {})
        signs |= core.signs_of(source_scan(self.store, self.table), [c for c in amounts if c not in signs])
        for column in amounts:
            compared[column]["signs"] = signs[column]
        return compared

    def compare(
        self,
        lf: pl.LazyFrame,
        view: Path,
        fits: bool,
        meta: dict,
        own: list[str],
        accept: bool | list[str],
    ) -> dict:
        """What is different in the new rows `lf`. Refuses values that do not fit and were not accepted as blanks.

        `view` has the typed rows, if all types were clear at once. Otherwise they are written there now when that
        `fits` in memory: they are read several times here, and the first look at the table needs them too."""
        found, accepted = meta["types"], _listed(accept, list(meta["types"]))
        file = lf
        taken = types_like(self.store, self.entry, found) | self.chosen
        taken = {c: t for c, t in taken.items() if c not in own}
        types = {**found, **taken}
        self.view_types = found
        if view.exists():
            typed = core.widened(_with_types(store_files.scan(view, exact=True), found, lf, types))
        else:
            typed = core.cast_table(lf, types)
            if fits:
                core.cast_table(lf, types, exact=True).sink_parquet(
                    view, row_group_size=store_files.together(len(types) + 1)
                )
                typed, self.view_types = store_files.scan(view), types
        self.typed = typed
        said: dict = {"with": self.table}
        try:
            before, was = self.rows(), file_types(self.store, self.table)
            # Values of a column that has another type now cannot be compared with those of before.
            known = self.known({c: t for c, t in types.items() if c not in own or was.get(c) == t}, before)
        except PipelineError as error:  # its rows were deleted, or its own code may not run
            before, known = None, {}
            said["not_compared"] = str(error)
        said |= core.compare(
            lf, types, known, typed=typed, signs=meta["signs"], sure=found.keys() - taken.keys()
        )
        lost = said["misfits"] = {
            c: {**f, "type": types[c], "own": found[c], "of": meta["rows"]}
            for c, f in said["misfits"].items()
        }
        if refused := {c: f for c, f in lost.items() if c not in accepted}:
            raise _refusal(self.table, refused)
        now = {c: t for c, t in file_types(self.store, self.table).items() if c in own and t != found[c]}
        said["own"] = {c: {"type": found[c], "before": t} for c, t in now.items()}
        said["zeros"] = _zeros(
            file, [c for c in taken if found[c] in core.WORD_TYPES and taken[c] in core.NUMERIC_TYPES]
        )
        said["idle"] = [] if before is None else self.idle(typed, before)
        return said

    def several(self, name: str) -> list[str]:
        """Whether a table that had one row for each match in a combination has more in the new rows."""
        if not (keys := matches.one_row(matches.kept(self.store), name)):
            return []
        rows = self.typed
        if steps := self.entry["steps"]:
            code = steps_file(self.store)
            try:
                rows = core.apply_steps(rows.collect(), steps, code=code)[0].lazy()
            except PipelineError:  # it is said when the steps run on the table itself
                return []
        return matches.several_now(rows, name, keys)

    def idle(self, rows: pl.LazyFrame, before: pl.LazyFrame) -> list[str]:
        """Fixes that changed something in the table before and find nothing in the new rows."""
        from .report import step_told

        def changes(step: dict, lf: pl.LazyFrame, columns: list[str]) -> bool:
            df = lf.select(ROW, *columns).collect()
            after, _ = core.apply_steps(df, [step])
            if after.height < df.height:
                return True
            pairs = zip(df.get_columns(), after.get_columns(), strict=True)
            return any(not b.cast(pl.String).equals(a.cast(pl.String)) for a, b in pairs)

        found = []
        for step in self.entry["steps"]:
            columns = core.step_columns(step) if step["op"] in _SEEN_AGAIN else None
            if not columns or not columns <= {*rows.collect_schema()} & {*before.collect_schema()}:
                continue  # it reads what an earlier fix made
            with contextlib.suppress(PipelineError):
                if not changes(step, rows, sorted(columns)) and changes(step, before, sorted(columns)):
                    found.append(step_told({**step, "saved": None}, self.store))
        return found


def _listed(asked: bool | list[str], columns: list[str]) -> list[str]:
    """Columns named one by one, or all of them."""
    if isinstance(asked, bool):
        return columns if asked else []
    _check_columns(dict.fromkeys(asked), dict.fromkeys(columns))
    return list(asked)


def _quotes(error: Exception) -> str:
    """The way out when a sign such as the one for inches is taken for the begin of a text."""
    if not re.search(r"malformed|quot|escap", str(error), re.IGNORECASE):
        return ""
    return (
        ' A quote inside a value, such as 3" for inches, can be the reason. Then choose None for the sign around texts '
        "(quote = none)."
    )


def _refusal(table: str | None, lost: dict[str, dict]) -> PipelineError:
    parts = [
        f"{c}: {f['count']:,} of {f['of']:,} values are not {core.TYPES[f['type']]}" for c, f in lost.items()
    ]
    more = f"; and {len(parts) - 5} more columns" if len(parts) > 5 else ""
    details = [
        {
            "column": c,
            "row": e["row"],
            "value": e["value"],
            "count": f["count"],
            "type": f["type"],
            "own": f["own"],
        }
        for c, f in lost.items()
        for e in f["examples"]
    ]
    rows = "the new rows" if table else "the file"
    table = f"'{table}'" if table else "the types that were chosen"
    return PipelineError(
        f"This does not fit {table}. {'; '.join(parts[:5])}{more}. "
        f"Nothing was imported. Use the type of {rows} for these columns "
        "(own_types), or accept these values as blanks (accept_blanks).",
        "misfits",
        details,
    )


def _zeros(lf: pl.LazyFrame, columns: list[str]) -> list[str]:
    """Columns that are read as numbers, but have codes such as 01067 now."""
    if not columns:
        return []
    ask = (core.clean_text(c).str.contains(r"^0\d+$").any().alias(c) for c in columns)
    seen = lf.select(ask).collect(engine="streaming").row(0, named=True)
    return [c for c in columns if seen[c]]


def _gone(compared: dict) -> list[str]:
    missing = compared.get("missing")
    return (
        [f"Columns of '{compared['with']}' that are missing here: {', '.join(missing)}."] if missing else []
    )


def _new(compared: dict) -> list[str]:
    new = compared.get("new")
    return [f"Columns that '{compared['with']}' did not have: {', '.join(new)}."] if new else []


def other_columns(compared: dict) -> list[str]:
    """Which columns a newer file lost and which are new, in sentences. One with another name is both."""
    return [*_gone(compared), *_new(compared)]


def _says(compared: dict) -> list[str]:
    """The differences in sentences, the most serious first."""
    table, said = compared["with"], []
    for column, f in compared["misfits"].items():
        values = list(dict.fromkeys(e["value"].strip() for e in f["examples"]))
        shown = ", ".join(f'"{v[:40]}"' for v in values[:3]) + (" and others" if len(values) > 3 else "")
        said.append(
            f"'{column}': {f['count']:,} of {f['of']:,} values do not fit the type {f['type']} and were accepted as "
            f"blanks: {shown}."
        )
    for column in compared.get("zeros", []):
        said.append(
            f"'{column}' has values with leading zeros now. They are read as numbers, as in '{table}', so 007 and 7 are "
            "the same here. If they are codes, give this column the type Text."
        )
    for column, f in compared["signs"].items():
        before = f"only {_and(f['before'])}" if f["before"] else "no sign"
        said.append(
            f"'{column}' has values with {_and(f['now'])}; '{table}' had {before}. They are read as plain numbers "
            "all the same."
        )
    for column, f in compared["blanks"].items():
        where = "every row" if f["count"] == f["of"] else f"{f['count']:,} of {f['of']:,} rows"
        before = "values" if f["count"] == f["of"] else "no blanks"
        said.append(f"'{column}' is blank in {where}. In '{table}' it had {before}.")
    gone, new = _gone(compared), _new(compared)
    said += gone
    for column, f in compared["labels"].items():
        what = "a value" if f["count"] == 1 else f"{f['count']:,} values"
        shown = ", ".join(f'"{v[:40]}"' for v in f["labels"][:3]) + (" and others" if f["count"] > 3 else "")
        said.append(
            f"'{column}' has {what} that '{table}' did not have"
            f"{f': {shown}' if f['labels'] else ''}, in {f['rows']:,} row{'s' * (f['rows'] != 1)}."
        )
    for column, f in compared["own"].items():
        said.append(f"'{column}' has the type {f['type']} here. In '{table}' it is {f['before']}.")
    for step in compared["idle"]:
        said.append(f"A fix taken over from '{table}' found nothing to change: {step}.")
    said += new
    if compared.get("not_compared"):
        said.append(f"Labels and blanks were not compared with '{table}'. {compared['not_compared']}")
    return said


def _and(parts: list[str]) -> str:
    return " and ".join([", ".join(parts[:-1]), parts[-1]] if len(parts) > 1 else parts)


def _name_table(
    store: Store,
    manifest: dict,
    name: str,
    like: str | None,
    meta: dict,
    work: Path,
    defaults: dict | None,
    own: list[str],
    chosen: dict[str, str] | None = None,
    unused: list[str] | None = None,
    held: dict | None = None,
    place: dict | None = None,
    others: dict[str, dict | None] | None = None,
    free: bool = False,
) -> None:
    """Put the finished files in place and the table in the manifest. A name that was `free` must still be so."""
    if free and name in manifest["tables"]:
        raise PipelineError(
            f"Another table was given the name '{name}' in the meantime. Choose another name.", "exists"
        )
    snapshot, of = meta["id"], prepared_of(store, name)
    (store.path / "data").mkdir(exist_ok=True)
    store.coming(snapshot)
    fill_folder(work, store.path / "data" / snapshot, "source")
    entry = {"snapshot": snapshot, "types": {}, "roles": {}, "steps": []}
    old, before = manifest["tables"].get(like or name), manifest["tables"].get(name)
    if old:
        entry["types"] = {c: t for c, t in types_like(store, old, meta["types"]).items() if c not in own}
        entry["roles"], entry["steps"] = old["roles"], old["steps"]
        for kept in (
            "prep",
            "known_before",
            "independent",
            "rules",
            "answer_rules",
            "outcomes",
            "once",
            "endings",
        ):
            if old.get(kept):
                entry[kept] = old[kept]
        # The types from before may have changed, so names stay only with columns that are still there.
        there = renames.there(entry["steps"], meta["types"])
        if names := {c: n for c, n in old.get("codes", {}).items() if c in there}:
            entry["codes"] = names
        if titles := {c: t for c, t in old.get("titles", {}).items() if c in there}:
            entry["titles"] = titles
        entry |= _measures_kept(old.get("measures", {}), there)
        # Whether a column names people or things is an answer about these very values, so no other table takes it over.
        # Newer rows of the same table keep it, unless a column that named people is gone: then it is asked again.
        if like in (None, name):
            if old.get("near"):  # which rows are the same, by their IDs
                entry["near"] = old["near"]
            if old.get("stands_for"):
                entry["stands_for"] = {c: a for c, a in old["stands_for"].items() if c in there}
            gone = [c for c, a in old.get("stands_for", {}).items() if a == "person" and c not in there]
            if "names_seen" in old:
                entry["names_seen"] = old["names_seen"]
            if "people_said" in old and not gone:
                entry["people_said"] = old["people_said"]
                # An answer from before the names were kept was given in sight of all columns that there were.
                entry.setdefault(
                    "names_seen", [*read_json(store.path / "data" / old["snapshot"] / "meta.json")["types"]]
                )
    elif defaults:
        entry["types"] = {c: t for c, t in defaults["types"].items() if meta["types"].get(c, t) != t}
        entry["roles"] = {c: r for c, r in defaults["roles"].items() if c in meta["types"]}
        if names := {c: n for c, n in defaults.get("codes", {}).items() if c in meta["types"]}:
            entry["codes"] = names
        if titles := {c: t for c, t in defaults.get("titles", {}).items() if c in meta["types"]}:
            entry["titles"] = titles
        entry |= _measures_kept(defaults.get("measures", {}), meta["types"])
    entry["types"] |= {c: t for c, t in (chosen or {}).items() if c not in own}
    now = core.names_after(entry["steps"], meta["types"])
    if not old and (column := meta["source"].get("part_column")):
        entry["roles"][column] = "ignore"  # the name of a file says nothing about rows that come later
    entry["roles"] = {**entry["roles"], **{now[c]: "ignore" for c in unused or ()}}
    if titles := meta["source"].get("titles"):
        entry["titles"] = {**entry.get("titles", {}), **{now[c]: t for c, t in titles.items()}}
    if held:
        entry["locked"] = held
    if unsure := locked.carried(manifest, name, meta["source"]):
        entry["unsure"] = unsure
    if place:
        entry["place"] = place
        if not places.AGAIN.get() and not ACTOR.get():  # a person added it here
            places.remember(place)
    manifest["tables"][name] = entry
    if before:  # the rows before these say which period was the last one then, see again.py
        earlier = before["snapshot"] if before["snapshot"] != snapshot else before.get("earlier")
        entry |= {"earlier": earlier} if earlier else {}
    if before and before["snapshot"] != snapshot:
        unlock(manifest, name)  # a split belongs to the exact data it was made from
        locked.lock(manifest, others or {})
        if of and "of_run" not in meta["source"]:
            entry["changed_prepared"] = of


STAND_ALONE = (
    "so your answers about records that are the same don't count for them. Each of them stands alone."
)


def _without_name(entry: dict, lf: pl.LazyFrame) -> list[str]:
    """What to know when rows of a newer file have no name of their own, though answers of a person go by it."""
    if not (kept := entry.get("near")) or not kept["same"]:
        return []
    column = core.names_before(entry["steps"], lf.collect_schema()).get(kept["id"])
    if column is None:
        return []
    name = pl.col(column).cast(pl.String).str.strip_chars().replace("", None)
    if lf.select(core.names_one(name).all()).collect(engine="streaming").item():
        return []
    return [f"Some rows have no '{column}', or one that other rows have too, {STAND_ALONE}"]


def _title_rows(message: str, meta: dict) -> PipelineError | None:
    """An error that points to the real header, when the table clearly starts further down."""
    row = meta["likely_header"]
    if row is None:
        return None
    hint = f"The column names seem to be in row {row}. Set 'Row with the column names' (header_row) to {row}."
    return PipelineError(
        f"{message} {hint}".strip(), "title_rows", [{"header_row": row}, *meta["first_rows"]]
    )


def _ask_two_rows(rows: list, meta: dict, header_row: int, first: int = 1) -> None:
    """Ask whether two rows hold the names together. `first` is the number of the first of these rows in the file."""
    likely = meta["likely_header"]
    for row in dict.fromkeys((header_row, (likely or 1) - 1, likely or header_row)):
        if row >= max(header_row, first, 1) and reading.two_name_rows(rows, row - first):
            names = [n for n in reading.joined_names(rows[row - first : row - first + 2]) if n]
            raise PipelineError(
                f"Do the names stand in two rows, {row} and {row + 1}: {', '.join(names[:5])}? If so, set 'Row with the "
                f"column names' (header_row) to {row} and name_rows to 2. If not, set header_row alone.",
                "two_rows",
                [{"header_row": row, "name_rows": 2}, *_first_rows(rows, row, first)],
            )


def _header_is_data(header: list, types: dict[str, str]) -> bool:
    """Whether every column of numbers or dates has a number or a date as its name. Years that rise, and numbers that
    count the columns, are names."""
    names = [str(raw or "").strip() for raw in header]
    measured = [n for n, kind in zip(names, types.values(), strict=True) if not _all_text({n: kind})]
    if ACTOR.get():
        return bool(measured) and can_be_data(names, measured)
    if not measured or not all(map(reading.looks_like_data, measured)):
        return False
    if all(name.isdecimal() for name in measured):
        numbers = [int(name) for name in measured]
        rising = all(b > a for a, b in itertools.pairwise(numbers))
        if rising and all(1900 <= n <= 2100 for n in numbers):
            return False
        if len(header) > 1 and [str(raw) for raw in header] in (
            [str(i) for i in range(start, start + len(header))] for start in (0, 1)
        ):
            return False
    return True


def can_be_data(names: list[str], measured: list[str]) -> bool:
    """Whether the names of a file can be its first row of data, for an assistant, which would receive that row: one of
    those above numbers or dates (`measured`) looks like a value, or all of them are blank. Three and more years in a
    row, and numbers that count the columns, are names. It asks a person once too often rather than too seldom."""
    if names in ([str(i) for i in range(start, start + len(names))] for start in (0, 1)) and len(names) > 2:
        return False
    said = [n for n in measured if n.strip().lower() not in core.NULL_TOKENS]
    if len(said) > 2 and all(re.fullmatch(r"(?:19|20)\d\d", n) for n in said):
        return any(int(b) - int(a) != 1 for a, b in itertools.pairwise(said))
    return not said or any(like_data(said))


def text_heading(path: Path, *how: Any) -> list[str] | None:
    """The first row of a file in which every column holds text, by its beginning. Nothing tells then whether that row
    has the names of the columns or is the first row of data. None for every other file. It may ask once too often: if
    the beginning cannot be read, the row counts as one that nobody can tell. `how` it is read: see `first_row`."""
    found = first_row(path, *how)
    return found[0] if found and found[1] else None


def first_row(
    path: Path,
    sheet: str | None = None,
    separator: str | None = None,
    encoding: str | None = None,
    header_row: int | None = None,
) -> tuple[list[str], bool, bool] | None:
    """What a file would call its columns, by its beginning, whether every column holds text, and whether the row can
    be one of data, see `can_be_data`. None if the file has names of its own, or none at all."""
    if header_row == 0 or not may_lack_names(path):
        return None
    options = {"sheet": sheet, "separator": separator, "encoding": encoding, "sql": None}
    options |= {"header_row": header_row or 1, "short_lines": "keep", "long_lines": "leave_out"}
    with tempfile.TemporaryDirectory(prefix="lowcodeml-", ignore_cleanup_errors=True) as folder:
        work = Path(folder) / "table"
        work.mkdir()
        try:
            first, inside = _beginning(path, sheet, Path(folder))
            if first is None:
                return None
            source, meta = _copy_in(first, work, {**options, "sheet": inside})
            lf = store_files.scan_source(source, meta["dialect"])
            types, _ = infer_types(lf, lf.select(pl.len()).collect().item())
        except (
            PipelineError,
            pl.exceptions.PolarsError,
            OSError,
            ValueError,
            EOFError,
            RuntimeError,
            zipfile.BadZipFile,
        ) as error:
            return None if getattr(error, "code", "") in ("not_found", "empty") else ([], True, True)
        names = [str(n or "") for n in meta["header"]]
        above = [n for n, kind in zip(names, types.values(), strict=False) if not _all_text({n: kind})]
        return names, _all_text(types), not above or can_be_data(names, above)


def may_lack_names(name: str | Path) -> bool:
    """Whether a file of this kind can begin with a row of data. Others say what their columns are called."""
    path = Path(name)
    inner = Path(path.stem) if path.suffix.lower() == ".gz" else path
    return inner.suffix.lower() in (*TEXT_FILES, *EXCEL_FILES, ".zip")


def _beginning(path: Path, sheet: str | None, folder: Path) -> tuple[Path | None, str | None]:
    """A small file with the first lines of a text file, which may be packed, or the file itself, and the sheet to
    read. No file if nobody has said yet which one of several inside is meant."""
    from .parts import members

    name, kind = path.name, path.suffix.lower()
    with contextlib.ExitStack() as opened:
        if kind == ".gz":
            name, stream = path.stem, opened.enter_context(gzip.open(path))
        elif kind == ".zip":
            archive = opened.enter_context(zipfile.ZipFile(path))
            inside = [m for m in members(archive) if sheet in (None, m.filename)]
            if len(inside) != 1:
                return (path, sheet) if sheet else (None, None)
            name, stream, sheet = Path(inside[0].filename).name, archive.open(inside[0]), None
            opened.enter_context(stream)
        else:
            stream = opened.enter_context(open(path, "rb"))
        if Path(name).suffix.lower() not in TEXT_FILES:
            packed = kind == ".zip" and may_lack_names(name)
            return (path, None) if packed else (path, sheet) if may_lack_names(path) else (None, None)
        head = stream.read(HEADING_BYTES + 1)
    first = folder / f"first{Path(name).suffix}"
    first.write_bytes(head if len(head) <= HEADING_BYTES else head.rpartition(b"\n")[0] + b"\n")
    return first, sheet


def like_data(names: list[str]) -> list[bool]:
    """Which names of columns are a number, an amount or a date, as in the first row of a file without names."""
    kinds = ("number", "amount", "amount_comma", "date", "date_dmy", "date_mdy", "datetime")
    all_ = pl.DataFrame({"n": names}, schema={"n": pl.String})
    fits = all_.select(pl.any_horizontal(core.cast_expr("n", k, pl.String()).is_not_null() for k in kinds))
    return [bool(fit) or reading.looks_like_data(n) for n, fit in zip(names, fits.to_series(), strict=True)]


def _all_text(types: dict[str, str]) -> bool:
    return {*types.values()} <= core.WORD_TYPES | core.YES_NO_TYPES


_CLOCK = re.compile(r"(?<!\d)\d{1,2}:[0-5]\d(?!\d)")
FIRST_LINES = 200  # of a file, to see whether its names are one row of its data


def columns_of(store: Store, table: str) -> list[str] | None:
    """The names that a table had in its file, or none for a new table."""
    return table_meta(store, table)["columns"] if table in store.manifest()["tables"] else None


def doubt_names(lf: pl.LazyFrame, meta: dict, types: dict[str, str]) -> PipelineError | None:
    """The question whether the row taken as the names has the names of the columns, for a file that leaves it open."""
    header = meta.get("header")
    if not header:
        return None
    if _header_is_data(header, types):
        return _ask_names(header)
    first = lf.select(*types).head(FIRST_LINES).collect().cast(pl.String)
    if below := _names_below(first, types):
        row = (meta.get("found") or {}).get("header_row") or 1
        shown = "" if ACTOR.get() else f": {', '.join(below[:5])}"  # an assistant gets no cells
        return PipelineError(
            f"The row below the names looks like the names{shown}. If it is, set 'Row with the column names' "
            f"(header_row) to {row + 1}. If it holds units, or the second half of the names, say that the names stand in two "
            f"rows (name_rows = 2). If it is data, set header_row to {row}.",
            "title_rows",
            [{"header_row": row + 1}, *meta.get("first_rows", [])],
        )
    if not ACTOR.get() and _all_text(types) and _among_values(header, first):
        return _ask_names(header)
    return None


def _names_below(first: pl.DataFrame, types: dict[str, str]) -> list[str] | None:
    """The first row of data, if it has the names: words above numbers in half of the columns or more."""
    texts = [c for c, kind in types.items() if kind in core.WORD_TYPES]
    if first.height < 4 or len(texts) < 2 or 2 * len(texts) < len(types):
        return None
    names = [str(v or "").strip() for v in first.row(0)]
    if not all(names) or len({*names}) < len(names) or any(map(reading.looks_like_data, names)):
        return None
    numbers = [
        c
        for c in texts
        if all(map(reading.looks_like_data, first[c][1:].drop_nulls())) and first[c][1:].count()
    ]
    return names if len(numbers) >= 2 and 2 * len(numbers) >= len(types) else None


def _among_values(header: list, first: pl.DataFrame) -> bool:
    """Whether the names of a file full of text come again as values, as in a log: a time of day above times of day, or
    half of the names among the values of their own columns. Names that stand in the file again as a whole row, as where
    several files were put together, are names."""
    names = [str(raw or "").strip() for raw in header]
    rows = [r for r in first.iter_rows() if [str(v or "").strip() for v in r] != names]
    if len(rows) < 4:
        return False
    again = 0
    for name, values in zip(names, zip(*rows, strict=True), strict=True):
        said = [v.strip() for v in values if v]
        if _CLOCK.search(name) and 2 * sum(bool(_CLOCK.search(v)) for v in said) > len(said):
            return True
        again += bool(name) and name in said
    return 2 * again >= len(names)


def _ask_names(header: list) -> PipelineError:
    shown = ", ".join(str(raw or "") for raw in header[:6]) + (", …" if len(header) > 6 else "")
    return PipelineError(
        f"Are these the names of the columns: {shown}? They look like the first row of data. If the file has no names, "
        "set 'Row with the column names' (header_row) to 0. If they are names, set it to 1.",
        "names_or_data",
        [{"first_row": [str(raw or "") for raw in header]}],
    )


def _check_header(header: list, meta: dict, ask: bool) -> None:
    """For a title row that was read as the header without any error: a note above all others, or a question."""
    likely = meta["likely_header"]
    if likely is None or (len(header) > 1 and sum(map(bool, header)) > len(header) / 2):
        return
    if ask:
        raise _title_rows("", meta)
    meta["notes"].insert(
        0,
        f"This does not look like one row of column names. The names seem to be in row {likely}: "
        f"set 'Row with the column names' (header_row) to {likely}.",
    )


def _first_rows(rows: list, likely: int | None, first: int = 1) -> list[dict]:
    """Eight rows of a file, among them the one that seems to hold the names, to look at before importing.
    `first` is the number of the first of these rows in the file."""
    start = max(first, (likely or 1) - FIRST_ROWS + 3)
    shown = rows[start - first :][:FIRST_ROWS]
    return [
        {"row": number, "cells": [str(v or "")[:FIRST_LETTERS] for v in row[:FIRST_CELLS]]}
        for number, row in enumerate(shown, start)
    ]


def _likely_header(widths: list[int], header_row: int) -> int | None:
    """First row about as wide as most others, if that is below the chosen header. `widths`: filled cells per row."""
    common = Counter(w for w in widths if w > 1).most_common(1)
    if not common or common[0][1] < 2:
        return None
    row = next(i for i, w in enumerate(widths, 1) if w >= 0.7 * common[0][0])
    return row if row > header_row else None


def _copy_in(path: Path, work: Path, options: dict, progress: Progress = silent) -> tuple[Path, dict]:
    return _with_columns_only(*_copied(path, work, options, progress))


def _with_columns_only(file: Path, meta: dict) -> tuple[Path, dict]:
    """Rows with fields inside a field, or lists, are written again with a column for each. See `core.opened`."""
    if file.suffix != ".parquet":
        return file, meta
    try:
        kinds = pl.scan_parquet(file, glob=False).collect_schema()
    except (pl.exceptions.PolarsError, OSError):
        return file, meta  # a damaged file is refused with its own words, where it is read
    if ROW in kinds or any(kind.is_nested() for kind in kinds.values()):
        original = file.rename(file.with_name("given.parquet"))
        lf, made = core.opened(pl.scan_parquet(original, glob=False))
        if ROW in kinds:  # the numbers that `frame` gives to the rows
            lf, here = core.own_numbers(lf)
            meta["notes"].append(f"The column '{ROW}' of the file is named '{here}' here.")
        lf.sink_parquet(file)
        del lf
        with contextlib.suppress(OSError):  # Windows can hold on to a file that was just read
            original.unlink()
        meta["source"]["opened"] = made
        for column, columns in made.items():
            if columns != [column]:
                shown = ", ".join(columns[:5]) + (f" and {len(columns) - 5:,} more" if columns[5:] else "")
                meta["notes"].append(f"The fields inside '{column}' are columns now: {shown}.")
        if lists := [c for c, columns in made.items() if columns == [c]]:
            meta["notes"].append(
                f'{", ".join(lists)}: lists, kept as text. "Combine tables" can give each entry a row of its own.'
            )
    return file, meta


def _copied(path: Path, work: Path, options: dict, progress: Progress = silent) -> tuple[Path, dict]:
    suffix = path.suffix.lower()
    pattern = str(path)
    if not path.is_file() and ("*" in pattern or path.is_dir()):
        progress("Reading the files")
        return _copy_parquet_files(
            pattern if "*" in pattern else f"{glob.escape(pattern)}/**/*.parquet",
            work,
            path.name or path.resolve().name,
        )
    if not path.is_file():
        raise PipelineError(f"File not found: {path}", "not_found")
    if options.get("sql") and suffix not in DATABASE_FILES:
        raise PipelineError(
            "A query at import only works for SQLite and DuckDB files. Import this file first, then query it as "
            "a table.",
            "usage",
        )
    real = path.resolve()  # follow links once, here; everything after reads our own copy
    if suffix in (".gz", ".zip"):
        return _copy_packed(real, work, options, path, progress)
    if suffix == ".parquet":
        if options.get("rows"):
            _head_of_parquet(real, work / "source.parquet", options["rows"])
            sha, size = "", real.stat().st_size
        else:
            sha, size = _copy(real, work / "source.parquet", progress)
        return work / "source.parquet", new_meta(path.name, sha, size, {}, [])
    if suffix in TEXT_FILES:
        return _copy_text(real, work, options, path, progress)
    if suffix in JSON_FILES:
        return _copy_json(real, work, options, path, progress)
    if suffix in EXCEL_FILES:
        return _copy_excel(real, work, options, path, progress)
    if suffix in statfiles.PROGRAMS:
        return _copy_statistics(real, work, options, path, progress)
    if suffix == statfiles.CATALOG:
        raise PipelineError(
            f"{path.name} holds only names for codes. Add the .sas7bdat file, and give this one as its catalog.",
            "unsupported",
        )
    if suffix in DATABASE_FILES:
        from .parts import is_duckdb

        progress("Reading the database")
        return (_copy_duckdb if is_duckdb(real) else _copy_sqlite)(real, work, options, path)
    raise PipelineError(
        f"Files of type '{suffix or path.name}' are not supported. Use CSV, TSV, Excel, JSON, Parquet, SQLite, "
        "DuckDB, SAS, SPSS or Stata, also packed as .gz or .zip.",
        "unsupported",
    )


def _copy_statistics(
    source: Path, work: Path, options: dict, original: Path, progress: Progress
) -> tuple[Path, dict]:
    catalog = Path(options["catalog"]) if options.get("catalog") else None
    if catalog is not None and not catalog.is_file():
        raise PipelineError(f"File not found: {catalog}", "not_found")
    if catalog is None and original.suffix.lower() == ".sas7bdat":
        beside = (original.with_suffix(statfiles.CATALOG), original.with_name(f"formats{statfiles.CATALOG}"))
        home = original.resolve().parent
        catalog = next((p for p in beside if p.is_file() and p.resolve().parent == home), None)
    raw = source
    sha, size = "", source.stat().st_size
    if not options.get("rows"):
        raw = work / "original"
        sha, size = _copy(source, raw, progress)
    found = statfiles.read(raw, original.name, work / "source.parquet", options, catalog, progress)
    notes = found["notes"] + ([f"Names for codes come from {catalog.name}."] if catalog else [])
    meta = new_meta(original.name, sha, size, {}, notes)
    meta["source"] |= {k: found[k] for k in ("titles", "codes") if found[k]}
    meta["count"] = found["count"]
    return work / "source.parquet", meta


def _head_of_parquet(source: Path, target: Path, rows: int) -> None:
    try:
        pl.scan_parquet(source, glob=False).head(rows).collect().write_parquet(target)
    except pl.exceptions.PolarsError as error:
        raise PipelineError(f"The file could not be read: {_first_line(error)}.", "unreadable") from error


def _copy_packed(
    source: Path, work: Path, options: dict, original: Path, progress: Progress
) -> tuple[Path, dict]:
    """Read the file inside. In a zip, the sheet says which file, and for a workbook in it `file.xlsx/sheet`."""
    from .parts import unpacked

    member = options.get("sheet") if source.suffix.lower() == ".zip" else None
    with unpacked(source, member, work.parent, progress) as inner:
        if inner.suffix.lower() in (".gz", ".zip") and source.suffix.lower() != ".zip":
            raise PipelineError("Packed files inside packed files are not read.", "unsupported")
        within = dict(options) if member is None else {**options, "sheet": None}
        target, meta = _copy_in(inner, work, within, progress)
    meta["source"] |= {
        "name": original.name,
        "sha256": core.sha256_file(source),
        "bytes": source.stat().st_size,
    }
    if inner.name != Path(original.name).stem:
        meta["notes"].insert(0, f"Read {inner.name} from {original.name}.")
    if member:
        meta["source"]["part"] = member
    return target, meta


def new_meta(name: str, sha: str, size: int, dialect: dict, notes: list[str]) -> dict:
    source = {"name": name, "sha256": sha, "bytes": size}
    return {"source": source, "dialect": dialect, "notes": notes, "likely_header": None, "first_rows": []}


def given(meta: dict) -> bool:
    """Whether the stored rows of a snapshot are a Parquet file just as somebody imported it. Such a file is never
    written again, also not in another form. What the app made, or put together from several files, says so."""
    source = meta["source"]
    made = {"files", "inputs", "origins", "copied", "collected", "rows_sha256", "opened"}
    if (
        "prepared" in source
    ):  # a file of ours that came back, which knows its origins, see `locked.known_file`
        made.remove("origins")
    return source["name"].lower().endswith(".parquet") and not made & source.keys()


def _copy(source: Path, target: Path, progress: Progress) -> tuple[str, int]:
    """Copy and hash in one pass, so the checksum describes exactly the bytes that are later parsed."""
    sha, size, total = hashlib.sha256(), 0, source.stat().st_size
    if source.parent.name.startswith("upload-") and source.parent.parent == target.parents[2]:
        try:  # an upload is our own copy already, so it only gets a second name
            os.link(source, target)
        except OSError:  # not every drive can do that
            pass
        else:
            with open(target, "rb") as reader:
                while chunk := reader.read(CHUNK):
                    sha.update(chunk)
                    size += len(chunk)
                    progress("Checking the file", min(size / max(total, 1), 1))
            return sha.hexdigest(), size
    with open(source, "rb") as reader, open(target, "wb") as writer:
        while chunk := reader.read(CHUNK):
            sha.update(chunk)
            size += len(chunk)
            writer.write(chunk)
            progress("Copying the file into the project", min(size / max(total, 1), 1))
    return sha.hexdigest(), size


def _copy_text(
    source: Path, work: Path, options: dict, original: Path, progress: Progress
) -> tuple[Path, dict]:
    target, notes, asks = work / "source.csv", [], options.get("ask", ())
    sha, size = _copy(source, target, progress)
    progress("Checking how the file is written")
    encoding, damaged = (options["encoding"], 0) if options["encoding"] else _detect_encoding(target)
    if encoding == "cp1252" and "encoding" in asks:
        raw = target.read_bytes() if size <= CHUNK else _some_letters(target)
        if (likely := reading.likely_letters(raw)) != encoding:
            raise reading.ask_letters(raw, likely)
    if encoding != "utf-8" or damaged or options["encoding"]:  # what somebody chose may not fit the file
        _transcode(target, encoding, damaged=bool(damaged))
        if damaged:
            notes.append(
                f"{damaged:,} place{'' if damaged == 1 else 's'} in the file cannot be read as text, such as a letter "
                "that was cut in half. They show as \ufffd. Everything else is complete."
            )
        elif not options["encoding"]:
            notes.append(f"Read as {encoding}. Set the encoding if letters look wrong.")
    _fix_line_ends(target)
    header_row, name_rows = options["header_row"], options.get("name_rows") or 1
    dropped: set[int] = set()
    if sign := options.get("comment"):
        dropped = set(reading.comment_lines(target, sign))
        if "header_row" in asks:  # comments above the names are the usual place for them
            header_row = next(n for n in itertools.count(1) if n not in dropped)
        if dropped:
            count = f"{len(dropped):,} line{' that begins' if len(dropped) == 1 else 's that begin'}"
            notes.append(f"{count} with {sign} {'was' if len(dropped) == 1 else 'were'} left out.")
    with open(target, encoding="utf-8", newline="") as handle:
        head = handle.read(256 << 10)
    if not options["separator"] and (apart := _set_apart_by_spaces(head)):
        _tabs_for_spaces(target, apart)
        head = "".join(re.sub(apart, "\t", line.strip()) + "\n" for line in head.splitlines())
        notes.append("The columns are set apart by spaces.")
    # Lines are read one by one, so that a lone quote in a title cannot swallow the table.
    lines = [line for n, line in enumerate(head.splitlines()[:60], 1) if n not in dropped][:50]
    top = [n for n in range(1, 61) if n not in dropped]  # the numbers of these lines in the file
    body = lines[next((i for i, n in enumerate(top) if n >= header_row), 0) :] if header_row > 1 else lines
    quote = options.get("quote")
    separator = options["separator"] or _detect_separator(head, max(header_row, 1))
    if quote is None:
        quote = reading.find_quote(body, separator)
        if (
            quote == "'" and not options["separator"]
        ):  # the separators inside the quotes misled the first look
            separator = _detect_separator("\n".join(body), 1, quote)
    escape = options.get("escape")
    if escape is None:
        escape = reading.find_escape("\n".join(body), separator, quote)
    sign = None if quote == "none" else quote
    found = {"encoding": encoding, "separator": separator, "quote": quote, "escape": escape}
    by_separator = [[reading.cells(line, s, sign) for line in lines] for s in reading.SEPARATORS]
    filled = [[sum(map(bool, row)) for row in rows] for rows in by_separator]
    best = max(range(len(filled)), key=lambda i: sorted(filled[i])[len(lines) // 2] if lines else 0)
    likely = _likely_header(filled[best], header_row) if header_row and not dropped else None
    if "separator" in asks and likely is None:
        other = reading.other_separator(body, separator, sign) or _second_opinion(
            target, body, separator, sign
        )
        if other:
            raise reading.ask_separator(other, separator)
    if quote != '"' or escape or separator == " ":
        separator = reading.rewrite(target, separator, quote, escape, max(header_row - 1, 0), dropped)
        with open(target, encoding="utf-8", newline="") as handle:
            head = handle.read(256 << 10)
    shown = {"likely_header": likely, "first_rows": _first_rows(by_separator[best], likely)}
    shown["top"] = [row for rows in by_separator for row in rows]
    if "header_row" in asks and options.get("name_rows") is None and not dropped:
        _ask_two_rows(by_separator[best], shown, header_row)
    dialect, header = _csv_dialect(head, separator, header_row, notes, name_rows)
    meta = new_meta(original.name, sha, size, dialect, notes) | shown
    _check_header(header, meta, "header_row" in asks)
    if below := options.get("skip_below") or 0:
        first = header_row + name_rows if header_row else 1
        dropped |= set(range(first, first + below))
        notes.append(_not_data(below))
    uneven = _even_lines(target, dialect, header, options, notes, dropped) if likely is None else {}
    return target, {**meta, "header": header, "found": {**found, "header_row": header_row}, **uneven}


def _not_data(rows: int) -> str:
    return f"{'A row' if rows == 1 else f'{rows} rows'} below the names {'was' if rows == 1 else 'were'} left out."


def _some_letters(path: Path) -> bytes:
    """Lines of a large file that hold more than plain letters, enough to tell how they are written."""
    found, size = [], 0
    with open(path, "rb") as handle:
        for line in handle:
            if not line.isascii():
                found.append(line)
                size += len(line)
                if size > 256 << 10:
                    break
    return b"".join(found)


def _second_opinion(path: Path, lines: list[str], separator: str, quote: str | None) -> str | None:
    """What DuckDB takes for the separator, when the lines are not even with the one that was found."""
    widths = [len(reading.cells(line, separator, quote)) for line in lines if line.strip()]
    if len(widths) < 3 or (widths[0] > 1 and reading.steady(widths) >= 0.5):
        return None
    import duckdb

    try:
        with duckdb.connect(":memory:") as connection:
            asked = "SELECT Delimiter, len(Columns) FROM sniff_csv(?, sample_size = 2000)"
            other, columns = connection.execute(asked, [str(path)]).fetchone()
    except (duckdb.Error, TypeError):  # it has no answer either
        return None
    known = {s for s in reading.SEPARATORS if s != separator}
    return other if other in known and columns > max(widths[0], 1) else None


def _csv_dialect(
    head: str, separator: str, header_row: int, notes: list[str], name_rows: int = 1
) -> tuple[dict, list]:
    # Skip physical lines first: title rows above the header may contain unbalanced quotes.
    body = "".join(head.splitlines(keepends=True)[max(header_row - 1, 0) :])
    rows = list(itertools.islice(csv.reader(io.StringIO(body), delimiter=separator), max(name_rows, 1)))
    header = reading.joined_names(rows) if any(rows) else None
    if not header:
        raise PipelineError(f"Row {header_row} is empty, so there are no column names.", "empty")
    if header_row == 0:
        widths = Counter(
            len(row) for row in itertools.islice(csv.reader(io.StringIO(body), delimiter=separator), 50)
        )
        columns = column_names([""] * widths.most_common(1)[0][0], [])
        return {"separator": separator, "skip_rows": 0, "columns": columns, "header": False}, []
    columns = _names_in_file(header, notes)
    return {"separator": separator, "skip_rows": header_row + name_rows - 2, "columns": columns}, header


def _even_lines(
    path: Path,
    dialect: dict,
    header: list,
    options: dict,
    notes: list[str],
    dropped: frozenset[int] | set[int] = frozenset(),
) -> dict:
    """Lines with fewer or more values than there are names. A missing value in the middle moves the ones behind it
    into the wrong columns, so many short lines are a question. Lines that are left out go into a file of their own.
    Those in `dropped` are no rows, whatever they hold."""
    width = len(dialect["columns"])
    named = max(
        (i for i, raw in enumerate(header, 1) if raw), default=width
    )  # a last separator makes an empty name
    lines, short, long, empty = _uneven(path, dialect, named, width)
    if dropped:
        short, long = ([(a, b) for a, b in found if a not in dropped] for found in (short, long))
        empty = [n for n in empty if n not in dropped]
    out: list[tuple[int, int]] = []
    if long:
        many = "1 line has" if len(long) == 1 else f"{len(long):,} of {lines:,} lines have"
        text = f"{many} more values than there are names, {'in' if len(long) == 1 else 'first in'} line {long[0][0]:,}."
        if len(long) > lines / 2:
            raise PipelineError(
                f"{text} Check the row with the column names: a name may be missing there.", "uneven_header"
            )
        if options.get("long_lines") != "leave_out":
            shown = _show_lines(path, long[:5])
            raise PipelineError(
                f"{text} Leave {'it' if len(long) == 1 else 'them'} out (long_lines = leave_out), or correct the file. "
                f"{shown}",
                "long_lines",
                [{"lines": len(long), "of": lines}],
            )
        out += long
        notes.append(f"{text} {'It was' if len(long) == 1 else 'They were'} left out.")
    if short:
        many = "1 line has" if len(short) == 1 else f"{len(short):,} of {lines:,} lines have"
        text = (
            f"{many} fewer values than names, {'in' if len(short) == 1 else 'first in'} line {short[0][0]:,}."
        )
        choice = options.get("short_lines")
        if choice is None and len(short) > 0.01 * lines:
            raise PipelineError(
                f"{text} When a value in the middle is missing, the ones behind it stand under the wrong names. Say "
                "what to do: read them, with blanks at the end (short_lines = keep), or leave them out (short_lines = "
                f"leave_out). {_show_lines(path, short[:5])}",
                "short_lines",
                [{"lines": len(short), "of": lines}],
            )
        if choice == "leave_out":
            out += short
            notes.append(f"{text} {'It was' if len(short) == 1 else 'They were'} left out.")
        else:
            notes.append(
                f"{text} The last columns are blank there. Check that no value stands under a wrong name."
            )
    if empty and width == 1:  # there it can be a value that is missing
        empty = []
    if empty:
        notes.append(
            f"{len(empty):,} empty line{' was' if len(empty) == 1 else 's were'} passed over, "
            f"{'' if len(empty) == 1 else 'first '}line {empty[0]:,}."
        )
    if out or empty or dropped:
        above = sum(n <= dialect["skip_rows"] for n in dropped)
        dialect["skip_rows"] -= above
        _take_out(path, sorted(out), {*empty, *dropped})
    return {"left_out_lines": len(out)} if out else {}


def _uneven(path: Path, dialect: dict, named: int, width: int) -> tuple[int, list, list, list]:
    """The number of lines with values, first and last line of those with fewer values than `named` or more than
    `width`, and the empty lines. Counting separators is fast; only files with a quoted line break are read value by
    value."""
    separator, first = dialect["separator"], dialect["skip_rows"] + (1 if dialect.get("header", True) else 0)
    text = pl.col("line")
    bare = (
        pl.when(text.str.contains('"', literal=True))
        .then(text.str.replace_all(r'"[^"]*"', ""))
        .otherwise(text)
    )
    lines = (
        pl.scan_csv(
            path,
            separator="\x1f",
            quote_char=None,
            has_header=False,
            new_columns=["line"],
            glob=False,
            schema_overrides={"line": pl.String},
            infer_schema=False,
            truncate_ragged_lines=True,
            row_index_name="at",
        )
        .slice(first)
        .select(
            (pl.col("at").cast(pl.Int64) + 1).alias("at"),
            (text.str.strip_chars().fill_null("") != "").alias("filled"),
            (bare.str.count_matches(separator, literal=True) + 1).alias("n"),
            bare.str.contains('"', literal=True).alias("open"),
        )
    )
    filled, empty = pl.col("filled"), ~pl.col("filled") & (pl.col("n").fill_null(1) == 1)
    wrong = filled & ~pl.col("n").is_between(named, width)
    counts = lines.select(filled.sum(), (pl.col("open") & filled).any())
    total, open_ = counts.collect(engine="streaming").row(0)
    if open_:
        return _uneven_records(path, dialect, first, named, width)
    found = lines.filter(wrong).select("at", "n").collect(engine="streaming")
    short, long = ([(at, at) for at, n in found.iter_rows() if (n < named) == low] for low in (True, False))
    blank = lines.filter(empty).select("at").collect(engine="streaming")
    return total, short, long, blank["at"].to_list()


def _uneven_records(
    path: Path, dialect: dict, first: int, named: int, width: int
) -> tuple[int, list, list, list]:
    total, short, long, empty = 0, [], [], []
    with open(path, encoding="utf-8", newline="") as handle:
        for _ in range(dialect["skip_rows"]):
            handle.readline()
        skipped, before = dialect["skip_rows"], dialect["skip_rows"]
        reader = csv.reader(handle, delimiter=dialect["separator"])
        header = first > skipped
        for row in reader:
            start, before = before + 1, skipped + reader.line_num
            if header:
                header = False
                continue
            if not row or (len(row) == 1 and not row[0].strip()):
                empty.append(start)
                continue
            total += 1
            if len(row) < named:
                short.append((start, before))
            elif len(row) > width:
                long.append((start, before))
    return total, short, long, empty


def _show_lines(path: Path, places: list[tuple[int, int]]) -> str:
    wanted, out = {first for first, _ in places}, []
    with open(path, "rb") as handle:
        for number, line in enumerate(handle, 1):
            if number in wanted:
                text = line.decode("utf-8", "replace").strip()
                out.append(f"Line {number:,}: {text[:80]}{'…' if len(text) > 80 else ''}")
            if len(out) == len(wanted):
                break
    return " ".join(out)


LEFT_OUT = "left_out.csv"  # lines of the file that were not read, beside the rows that were


def _take_out(path: Path, places: list[tuple[int, int]], drop: set[int]) -> None:
    """Move these lines into a file of their own, and leave out the ones to `drop`."""
    wanted = {n for first, last in places for n in range(first, last + 1)}
    kept = path.with_suffix(".even")
    aside = path.with_name(LEFT_OUT) if wanted else os.devnull
    with open(path, "rb") as reader, open(kept, "wb") as rows, open(aside, "wb") as rest:
        for number, line in enumerate(reader, 1):
            if number not in drop:
                (rest if number in wanted else rows).write(line)
    replace(kept, path)


def _names_in_file(header: list, notes: list[str]) -> list[str]:
    names = column_names(header, notes)
    by_place.note(header)
    by_place.note(names)
    return names


def column_names(header: list, notes: list[str]) -> list[str]:
    names: list[str] = []
    for position, raw in enumerate(header, 1):
        base = " ".join(str(raw or "").split()) or f"column {position}"
        if base.startswith("__"):
            base = "x" + base
        name, copy = base, 2
        while name in names:
            name, copy = f"{base} ({copy})", copy + 1
        if name != str(raw):
            notes.append(f"Column {position} is named '{name}' here; the file says '{raw or ''}'.")
        names.append(name)
    return names


def _fix_line_ends(path: Path) -> None:
    """Files from very old Mac programs end their lines with a carriage return alone."""
    with open(path, "rb") as handle:
        head = handle.read(256 << 10)
    if b"\r" not in head or b"\n" in head:
        return
    converted = path.with_suffix(".lines")
    with open(path, "rb") as reader, open(converted, "wb") as writer:
        while chunk := reader.read(CHUNK):
            writer.write(chunk.replace(b"\r", b"\n"))
    converted.replace(path)


def _detect_encoding(path: Path) -> tuple[str, int]:
    """How the file writes its letters, and how many places are damaged in a file that is otherwise UTF-8."""
    with open(path, "rb") as handle:
        start = handle.read(4)
    if start.startswith(codecs.BOM_UTF8):
        return "utf-8-sig", 0
    if start.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return "utf-16", 0
    if len(start) == 4 and 0 in start:  # plain letters in UTF-16 have a zero in every second byte
        if start[1] == start[3] == 0 and start[0] and start[2]:
            return "utf-16-le", 0
        if start[0] == start[2] == 0 and start[1] and start[3]:
            return "utf-16-be", 0
    decoder = codecs.getincrementaldecoder("utf-8")()
    try:
        with open(path, "rb") as handle:
            while chunk := handle.read(CHUNK):
                decoder.decode(chunk)
        decoder.decode(b"", final=True)
    except UnicodeDecodeError:
        return _mostly_utf8(path)
    return "utf-8", 0


def _mostly_utf8(path: Path) -> tuple[str, int]:
    """Programs that cut long text after so many bytes leave half letters in a file of good ones. In a file of
    another encoding, hardly any letter beyond plain English happens to be valid UTF-8."""
    decoder = codecs.getincrementaldecoder("utf-8")("replace")
    good = bad = 0
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(CHUNK)
            text = decoder.decode(chunk, final=not chunk)
            marks = text.count("\ufffd") - chunk.count(b"\xef\xbf\xbd")  # some files hold the sign itself
            bad += max(marks, 0)
            good += len(text) - len(text.encode("ascii", "ignore")) - text.count("\ufffd")
            if not chunk:
                break
    return ("utf-8", max(bad, 1)) if good > 20 * bad else ("cp1252", 0)


def _transcode(path: Path, encoding: str, *, damaged: bool = False) -> None:
    converted = path.with_suffix(".utf8")
    try:
        with (
            open(path, encoding=encoding, errors="replace" if damaged else None, newline="") as reader,
            open(converted, "w", encoding="utf-8", newline="") as w,
        ):
            while text := reader.read(CHUNK):
                w.write(text)
    except (UnicodeDecodeError, LookupError) as error:
        raise PipelineError(
            f"The file is not valid {encoding}. Choose another encoding.", "encoding"
        ) from error
    converted.replace(path)


def _copy_json(
    source: Path, work: Path, options: dict, original: Path, progress: Progress
) -> tuple[Path, dict]:
    """A list of records, a list inside an object, or one record per line. Fields inside a field become columns such
    as `snippet.title`; a list inside a record stays as text."""
    raw, notes = work / "original", []
    if source.stat().st_size * 10 > free_memory():  # Python needs about that much to hold the records
        raise PipelineError(
            "This JSON file is too large to read here. Save it as CSV or Parquet.", "too_large"
        )
    sha, size = _copy(source, raw, progress)
    progress("Reading the records")
    encoding = options["encoding"] or "utf-8-sig"
    try:
        text = raw.read_text(encoding)
        raw.unlink()
        by_line = original.suffix.lower() != ".json"
        lines = [line for line in text.splitlines() if line.strip()] if by_line else []
        content = [json.loads(line) for line in lines] if by_line else json.loads(text)
    except (UnicodeDecodeError, LookupError) as error:
        raise PipelineError(
            f"The file is not valid {encoding}. Choose another encoding.", "encoding"
        ) from error
    except (json.JSONDecodeError, RecursionError) as error:
        if not by_line and (each := _records_by_line(text)):
            content = each
        else:
            raise PipelineError(f"This is not valid JSON: {_first_line(error)}.", "unreadable") from error
    records = _records(content, options["sheet"], notes)
    names: dict[str, None] = {}
    flat = []
    for record in records:
        flat.append(row := _flat(record))
        names.update(dict.fromkeys(row))
    if not names:
        raise PipelineError("The file has no data rows.", "empty")
    with open(work / "source.csv", "w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(names)
        writer.writerows([row.get(n) for n in names] for row in flat)
    dialect = {"separator": ",", "skip_rows": 0, "columns": _names_in_file(list(names), notes)}
    return work / "source.csv", new_meta(original.name, sha, size, dialect, notes)


def _records_by_line(text: str) -> list | None:
    """Files called .json often hold one record per line."""
    try:
        found = [json.loads(line) for line in text.splitlines() if line.strip()]
    except (json.JSONDecodeError, RecursionError):
        return None
    return found if all(isinstance(r, dict) for r in found) else None


def _records(content, wanted: str | None, notes: list[str]) -> list[dict]:
    def is_table(value) -> bool:
        return isinstance(value, list) and bool(value) and all(isinstance(r, dict) for r in value)

    if is_table(content):
        return content
    if isinstance(content, dict):
        lists = [k for k, v in content.items() if is_table(v)]
        if wanted is not None and wanted not in lists:
            raise PipelineError(
                f"No list named '{wanted}'. Lists: {', '.join(lists) or 'none'}.", "not_found"
            )
        if len(lists) > 1 and wanted is None:
            raise PipelineError(
                f"The file has several lists of records: {', '.join(lists)}. Choose one as the sheet.",
                "usage",
            )
        if lists:
            chosen = wanted or lists[0]
            if others := [k for k in content if k != chosen]:
                notes.append(f"Read the list '{chosen}'. Not used: {', '.join(others)}.")
            return content[chosen]
        lengths = {len(v) if isinstance(v, list) else -1 for v in content.values()}
        if len(lengths) == 1 and lengths.isdisjoint({-1, 0}):  # one list of values per column
            return [dict(zip(content, values, strict=True)) for values in zip(*content.values(), strict=True)]
    raise PipelineError(
        'A JSON file needs a list of records, such as [{"name": "Ada", "age": 36}], or an object that holds '
        "one.",
        "unreadable",
    )


def _flat(record: dict, before: str = "") -> dict:
    out = {}
    for key, value in record.items():
        name = f"{before}{key}"
        if isinstance(value, dict) and value:
            out |= _flat(value, f"{name}.")
        elif isinstance(value, dict | list):
            out[name] = json.dumps(value, ensure_ascii=False) if value else None
        else:
            out[name] = str(value).lower() if isinstance(value, bool) else value
    return out


def _detect_separator(head: str, header_row: int, quote: str = '"') -> str:
    lines = head.splitlines()[header_row - 1 :][:50]
    best, best_score = ",", 0
    for candidate in (",", ";", "\t", "|"):
        widths = [len(row) for row in csv.reader(lines, delimiter=candidate, quotechar=quote)]
        if not widths or widths[0] < 2:
            continue
        score = widths[0] * sum(w == widths[0] for w in widths) / len(widths)
        if score > best_score:
            best, best_score = candidate, score
    return best


def _is_number(text: str) -> bool:
    try:
        float(text)
    except ValueError:
        return False
    return True


def _set_apart_by_spaces(head: str) -> str | None:
    """What stands between the columns of a file that is aligned with spaces: two or more, or at least one. Every line
    needs as many values as the others, and no other separator may split them."""
    lines = [line.strip() for line in head.splitlines()[:-1][:200] if line.strip()]
    if len(lines) < 5 or any(re.search(r'[,;\t|"]', line) for line in lines):
        return None
    for apart in (r" {2,}", r" +"):
        widths = {len(re.split(apart, line)) for line in lines}
        if len(widths) != 1 or max(widths) < 2:
            continue
        # A single space also stands within a name, so then most of the columns have to be numbers.
        last = re.split(apart, lines[-1])
        if apart == r" {2,}" or 2 * sum(map(_is_number, last)) > len(last):
            return apart
    return None


def _tabs_for_spaces(path: Path, apart: str) -> None:
    aside = path.with_name(f"{path.name}.tabs")
    with (
        open(path, encoding="utf-8", newline="") as reader,
        open(aside, "w", encoding="utf-8", newline="") as out,
    ):
        for line in reader:
            out.write(re.sub(apart, "\t", line.strip()) + "\n")
    replace(aside, path)


def _copy_excel(
    source: Path, work: Path, options: dict, original: Path, progress: Progress
) -> tuple[Path, dict]:
    import fastexcel

    raw = work / "original"
    sha, size = _copy(source, raw, progress)
    progress("Reading the sheet")
    data = raw.read_bytes()
    raw.unlink()
    check_book(data)
    try:
        book = fastexcel.read_excel(data)
        sheet = options["sheet"] or book.sheet_names[0]
        if sheet not in book.sheet_names:
            raise PipelineError(
                f"No sheet named '{sheet}'. Sheets: {', '.join(book.sheet_names)}.", "not_found"
            )
        _check_size(data, sheet)
        # The header is read as data, because the reader would silently rename repeated names.
        cells = book.load_sheet(
            sheet,
            header_row=None,
            skip_rows=max(options["header_row"] - 1, 0),
            dtypes="string",
            skip_whitespace_tail_rows=True,
        ).to_polars()
        if not cells.height:
            raise PipelineError(
                f"Row {options['header_row']} is empty, so there are no column names.", "empty"
            )
        read = cells
        above = cells.head(50).rows()
        if options["header_row"] > 1 and ACTOR.get():
            whole = book.load_sheet(sheet, header_row=None, n_rows=options["header_row"], dtypes="string")
            above += whole.to_polars().rows()
        cells = _all_digits(book, sheet, max(options["header_row"] - 1, 0), cells)
        exact = not cells.equals(read)
    except fastexcel.FastExcelError as error:
        raise PipelineError(
            f"The Excel file could not be read: {_first_line(error)}", "unreadable"
        ) from error
    notes = [f"Read sheet '{sheet}'. Other sheets: {', '.join(s for s in book.sheet_names if s != sheet)}."]
    if len(book.sheet_names) == 1:
        notes = []
    named, name_rows = options["header_row"] > 0, options.get("name_rows") or 1
    header, frame = [], cells
    if named:
        header, frame = reading.joined_names(cells.head(name_rows).rows()), cells[name_rows:]
    top = max(options["header_row"] + name_rows - 1, 0) if named else 0  # rows above the data
    asks = options.get("ask", ())
    filled = [sum(bool(v) for v in row) for row in cells.head(50).iter_rows()]
    likely = None
    if named:
        likely = _likely_header([0] * (options["header_row"] - 1) + filled, options["header_row"])
        columns = _names_in_file(header, notes)
    else:
        columns = column_names([""] * cells.width, [])
    if below := options.get("skip_below") or 0:
        frame, top = frame[below:], top + below
        notes.append(_not_data(below))
    dialect = {"separator": ",", "skip_rows": 0, "columns": columns}
    notes += _excel_faults(data, sheet, top, columns)
    if lengths := _excel_lengths(book, sheet, top, frame):
        frame = frame.with_columns(lengths)
        names = [columns[frame.columns.index(c.name)] for c in lengths]
        notes.append(
            f"{', '.join(names)}: lengths of time, read as a number of hours. 26:30 in Excel is 26.5 here."
        )
    # Excel keeps a time of day as a part of its day 0.
    clocks = [
        c for c in frame.columns if frame[c].str.contains(r"^1899-12-3[01] ").all() and frame[c].count()
    ]
    frame = frame.with_columns(pl.col(clocks).str.slice(11)) if clocks else frame
    # Excel has no day without a time: a column of days comes as midnight each time.
    days = [
        c
        for c in frame.columns
        if frame[c].count() and frame[c].str.contains(r"^\d{4}-\d\d-\d\d 00:00:00$").all()
    ]
    frame = frame.with_columns(pl.col(days).str.slice(0, 10)) if days else frame
    frame.write_csv(work / "source.csv")
    meta = new_meta(original.name, sha, size, dialect, notes)
    first = _first_rows(cells.head(50).rows(), likely, max(options["header_row"], 1))
    found = {"sheet": sheet, "header_row": options["header_row"]}
    meta |= {"header": header, "likely_header": likely, "first_rows": first, "found": found, "top": above}
    meta["source"]["part"] = sheet
    if exact:  # Versions before 2026-12-27 kept 9 decimals. Rows that they stored are not used for this file.
        meta["source"]["exact"] = True
    if "header_row" in asks and options.get("name_rows") is None:
        _ask_two_rows(cells.head(60).rows(), meta, 1)
    _check_header(header, meta, "header_row" in asks)
    return work / "source.csv", meta


def _all_digits(book: object, sheet: str, skip: int, cells: pl.DataFrame) -> pl.DataFrame:
    """The reader writes numbers as text with 9 decimals, so 6.37e-08 would become 6.4e-08. Where a cell holds another
    number than its text says, the text gets all its digits."""
    numbers = book.load_sheet(
        sheet, header_row=None, skip_rows=skip, dtypes="float", dtype_coercion="coerce"
    ).to_polars()[: cells.height]
    if numbers.shape != cells.shape:
        raise PipelineError("The numbers of this sheet could not be read.", "unreadable")
    exact = []
    for name, number in zip(cells.columns, numbers.get_columns(), strict=True):
        said = pl.col(name).cast(pl.Float64, strict=False)
        cut = said.is_finite() & number.is_finite() & (said != number)
        exact.append(pl.when(cut).then(number.cast(pl.String)).otherwise(pl.col(name)).alias(name))
    return cells.with_columns(exact)


def _excel_lengths(book: object, sheet: str, first: int, frame: pl.DataFrame) -> list[pl.Series]:
    """Columns with lengths of time, such as 26:30 written as [h]:mm, in hours. As text they would be days in 1900."""
    if not any(frame[c].str.contains(r"^(1899|1900)-").any() for c in frame.columns):
        return []
    typed = book.load_sheet(
        sheet, header_row=None, skip_rows=first, schema_sample_rows=None, skip_whitespace_tail_rows=True
    ).to_polars()
    if typed.shape != frame.shape:
        return []
    pairs = zip(frame.columns, typed.get_columns(), strict=True)
    return [
        (one.dt.total_milliseconds() / 3_600_000).round(6).cast(pl.String).alias(name)
        for name, one in pairs
        if one.dtype == pl.Duration
    ]


_CELL = re.compile(rb"<(?:\w+:)?c\s([^>]*?)(?:/>|>(.*?)</(?:\w+:)?c>)", re.DOTALL)


_OTHER_EXCEL = (
    zipfile.BadZipFile,
    KeyError,
    StopIteration,
    SyntaxError,
)  # an older kind, or it has no such part
_MERGED = re.compile(rb'<mergeCell ref="([A-Z]+)(\d+):([A-Z]+)(\d+)"')
_ROW = re.compile(rb"<(?:\w+:)?row\s[^>]*?\br=\"(\d+)\"")
_COLUMN = re.compile(rb"<(?:\w+:)?c\s[^>]*?\br=\"([A-Z]{1,3})\d")
MOST_LISTING = (
    20 << 20
)  # bytes of the part that lists the sheets; a thousand sheets need a few hundred thousand
CELL_BYTES = 64  # that the reader needs for each cell of the area, also for an empty one
MOST_EMPTY = 20_000_000  # cells of an area with hardly anything in it


@contextlib.contextmanager
def _cells_of(data: bytes, sheet: str) -> Iterator[IO[bytes]]:
    """The part of an .xlsx or .xlsm file that holds the cells of a sheet."""
    from xml.etree import ElementTree

    with zipfile.ZipFile(io.BytesIO(data)) as book:
        rels = ElementTree.fromstring(book.read("xl/_rels/workbook.xml.rels"))
        links = {r.get("Id"): r.get("Target", "") for r in rels}
        parts = [
            e for e in ElementTree.fromstring(book.read("xl/workbook.xml")).iter() if e.tag.endswith("}sheet")
        ]
        target = next(
            links[v]
            for e in parts
            if e.get("name") == sheet
            for k, v in e.attrib.items()
            if k.endswith("}id")
        )
        with book.open(target.lstrip("/") if target.startswith("/") else f"xl/{target}") as handle:
            yield handle


def check_book(data: bytes) -> None:
    """Refuse a workbook whose other parts than its sheets are too large, before anything reads them as a whole. A packed
    part can be a thousand times larger than it looks, so it is unpacked piece by piece and counted."""
    try:
        book = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:  # an older kind, which is not packed
        return
    total, most = 0, free_memory()
    with book:
        for part in book.infolist():
            name, size = part.filename.lower(), 0
            if name.startswith(("xl/worksheets/", "xl/media/")) and not name.endswith(".rels"):
                continue  # `_check_size` looks at a sheet before it is read, and pictures are not read
            listing = name.endswith(".rels") or name.startswith("xl/workbook.")
            try:
                with book.open(part) as handle:
                    while chunk := handle.read(CHUNK):
                        size, total = size + len(chunk), total + len(chunk)
                        if total > most or (listing and size > MOST_LISTING):
                            raise PipelineError(
                                f"This workbook holds more than {size_words(size)} in {part.filename}, which is too "
                                "much to read. Save the sheet as a CSV file.",
                                "too_large",
                            )
            except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError, RuntimeError) as error:
                raise PipelineError(
                    f"The Excel file is damaged: {part.filename} cannot be unpacked.", "unreadable"
                ) from error


def _check_size(data: bytes, sheet: str) -> None:
    """Refuse a sheet that the reader could not hold. It makes room for all cells from the first to the last one, so a
    single cell in the last corner of a sheet would need hundreds of gigabytes and end the app."""
    last, filled, letters, size, rest = 0, 0, set(), 0, b""
    try:
        with _cells_of(data, sheet) as handle:
            while chunk := handle.read(CHUNK):
                size += len(chunk)
                if size > free_memory():
                    raise PipelineError(
                        f"The sheet '{sheet}' holds more than {size_words(size)} of text, and this computer has no "
                        "memory left for it. Save it as a CSV file.",
                        "too_large",
                    )
                text = rest + chunk
                cut = text.rfind(b"<") if b"<" in text else 0  # a tag can go on in the next piece
                found = _COLUMN.findall(text, 0, cut)
                letters.update(found)
                filled += len(found)
                last = max(last, max(map(int, _ROW.findall(text, 0, cut)), default=0))
                rest = text[cut:]
    except _OTHER_EXCEL as error:
        if isinstance(error, zipfile.BadZipFile) and zipfile.is_zipfile(io.BytesIO(data)):
            # Its size is not the one that is written down, so nobody knows how large it is.
            raise PipelineError(
                f"The Excel file is damaged: the sheet '{sheet}' cannot be unpacked.", "unreadable"
            ) from error
        return
    wide = max((_column_number(c) for c in letters), default=0)
    area, end = last * wide, f"{max(letters, key=_column_number, default=b'A').decode()}{last}"
    if area > MOST_EMPTY and area > 50 * filled:
        raise PipelineError(
            f"The sheet '{sheet}' reaches to cell {end}, but only {filled:,} of its {area:,} cells are in use. Delete the "
            "cells far from the table in Excel, save the file and add it again.",
            "too_large",
        )
    if area * CELL_BYTES > free_memory():
        raise PipelineError(
            f"The sheet '{sheet}' has {area:,} cells, about {size_words(area * CELL_BYTES)} in memory, and that is not "
            "free. Save it as a CSV file, which is read in pieces.",
            "too_large",
        )


def _column_number(letters: bytes) -> int:
    number = 0
    for letter in letters:
        number = number * 26 + letter - 64
    return number


def _excel_faults(data: bytes, sheet: str, header_row: int, columns: list[str]) -> list[str]:
    """Notes about cells that arrive as blanks: errors such as #DIV/0!, formulas whose result was never stored, and
    those below the first one of merged cells.
    Only .xlsx and .xlsm files can be asked."""
    errors, unsolved, merged = Counter(), Counter(), set()
    try:
        with _cells_of(data, sheet) as handle:
            rest = b""
            while chunk := handle.read(CHUNK):
                text = rest + chunk
                cut = text.rfind(b"</row>") + 6 if b"</row>" in text else 0
                if b'"e"' in text or b"<f" in text:  # most sheets have neither, and reading each cell is slow
                    for head, inside in _CELL.findall(text[:cut]):
                        if b"<f" in inside or b'"e"' in head:
                            _count_fault(head, inside, header_row, errors, unsolved)
                rest = text[cut:]
                if b"<mergeCell " in rest:  # they stand below the last row
                    merged |= set(_MERGED.findall(rest))
    except _OTHER_EXCEL:
        return []
    said = []
    tall: Counter = Counter()
    for first, top, last, end in merged:
        if int(end) > max(int(top), header_row + 1):
            tall.update(range(_column_number(first) - 1, _column_number(last)))
    if here := [columns[c] for c in sorted(tall) if c < len(columns)]:
        names = ", ".join(here[:5]) + (f" and {len(here) - 5} more" if len(here) > 5 else "")
        said.append(
            f"{names}: cells are merged over several rows. Only the first row holds the value, and the others are blank "
            "here. To repeat it, fill the blanks from the row before."
        )
    for found, one, many, why in (
        (errors, "cell holds an Excel error", "cells hold an Excel error", ", such as #DIV/0!, and"),
        (unsolved, "cell holds a formula", "cells hold a formula", " without a stored result, and"),
    ):
        for column, count in sorted(found.items()):
            if column < len(columns):
                text = f"{columns[column]}: {count:,} {one if count == 1 else many}{why} "
                text += "is blank here." if count == 1 else "are blank here."
                said.append(
                    text + (" Save the file in Excel to store the results." if found is unsolved else "")
                )
    return said


def _count_fault(head: bytes, inside: bytes, header_row: int, errors: Counter, unsolved: Counter) -> None:
    kind = re.search(rb'\bt="(\w+)"', head)
    kind = kind[1] if kind else b""
    broken = kind == b"e"
    empty = not broken and kind != b"str" and b"<f" in inside and not re.search(rb"<v>[^<]", inside)
    if not (broken or empty):
        return
    place = re.search(rb'\br="([A-Z]+)(\d+)"', head)
    if place and int(place[2]) > header_row:
        column = 0
        for letter in place[1]:
            column = 26 * column + letter - 64
        (errors if broken else unsolved)[column - 1] += 1


_SQLITE_READS = {
    *(sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE),
}


def open_sqlite(source: Path) -> sqlite3.Connection:
    """For reading rows of this file, and nothing else."""
    connection = sqlite3.connect(f"{source.resolve().as_uri()}?mode=ro", uri=True)
    # Read-only covers this file alone: VACUUM INTO and ATTACH would still write or open others.
    connection.set_authorizer(
        lambda action, *_: sqlite3.SQLITE_OK if action in _SQLITE_READS else sqlite3.SQLITE_DENY
    )
    return connection


def quoted_name(name: str) -> str:
    return '"{}"'.format(name.replace('"', '""'))


def sqlite_names(connection: sqlite3.Connection) -> list[str]:
    query = "SELECT name FROM sqlite_master WHERE type IN ('table','view') AND name NOT LIKE 'sqlite\\_%' ESCAPE '\\'"
    return [r[0] for r in connection.execute(query)]


def _checksum(source: Path, options: dict) -> str:
    """Of the whole file, unless only a few rows are looked at."""
    return "" if options.get("rows") else core.sha256_file(source)


def _copy_sqlite(source: Path, work: Path, options: dict, original: Path) -> tuple[Path, dict]:
    from .parts import database_tables, several

    sha, size = _checksum(source, options), source.stat().st_size
    connection = open_sqlite(source)
    try:
        query, wanted, limit = options["sql"], options.get("sheet"), options.get("rows")
        if not query:
            tables = sqlite_names(connection)
            if wanted is None and len(tables) != 1:
                if not tables:
                    raise PipelineError("The database holds no tables.", "empty")
                raise several(database_tables(source), "tables")
            if wanted is not None and wanted not in tables:
                raise PipelineError(f"No table named '{wanted}'. Tables: {', '.join(tables)}.", "not_found")
            query = (
                f"SELECT * FROM {quoted_name(wanted or tables[0])}{f' LIMIT {int(limit)}' if limit else ''}"
            )
        cursor = connection.execute(query)
        if cursor.description is None:
            raise PipelineError("The SQL must be a query that returns rows.")
        notes: list[str] = []
        header = [d[0] for d in cursor.description]
        with open(work / "source.csv", "w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle, lineterminator="\n")
            writer.writerow(header)
            while rows := cursor.fetchmany(10_000):
                writer.writerows(rows)
                if limit:  # a query of the user's own has no limit
                    break
    except sqlite3.Error as error:
        if "not authorized" in str(error) or "prohibited" in str(error):
            raise PipelineError("Only a query that reads rows can run here.", "forbidden") from error
        raise PipelineError(f"SQLite: {error}", "unreadable") from error
    finally:
        connection.close()
    dialect = {"separator": ",", "skip_rows": 0, "columns": _names_in_file(header, notes)}
    meta = new_meta(original.name, sha, size, dialect, notes)
    if wanted:
        meta["source"]["part"] = wanted
    newest = source.with_name(source.name + "-wal")
    if (
        newest.is_file() and newest.stat().st_size
    ):  # part of the database: the checksum of the main file misses it
        meta["source"]["rows_sha256"] = core.sha256_file(work / "source.csv")
    elif source.parent.name.startswith("upload-") and _kept_in_two(source):
        notes.append(
            "The program that writes this database keeps its newest rows in a second file, whose name ends in -wal. They "
            "may be missing here. Close that program first, or choose the file from its folder."
        )
    return work / "source.csv", meta


def _kept_in_two(source: Path) -> bool:
    with open(source, "rb") as handle:
        return handle.read(20)[18:] == b"\x02\x02"


def _copy_duckdb(source: Path, work: Path, options: dict, original: Path) -> tuple[Path, dict]:
    from .sql import copy_duckdb

    sha, size = _checksum(source, options), source.stat().st_size
    if not options["sql"] and store_files.ours(source):  # a table that was saved here as a DuckDB file
        target, notes = work / "source.parquet", []
        rows = store_files.scan(source, exact=True)
        store_files.save_as(rows.head(options["rows"]) if options.get("rows") else rows, target)
    else:
        target, notes = copy_duckdb(source, work, options["sql"], options.get("sheet"), options.get("rows"))
    meta = new_meta(original.name, sha, size, {}, notes)
    if options.get("sheet"):
        meta["source"]["part"] = options["sheet"]
    return target, meta


def _copy_parquet_files(pattern: str, work: Path, name: str) -> tuple[Path, dict]:
    files = sorted(glob.glob(pattern, recursive=True))
    if not files:
        raise PipelineError(f"No Parquet files match {pattern}.", "not_found")
    parts = [{"name": Path(f).name, "sha256": core.sha256_file(f)} for f in files]
    try:
        pl.scan_parquet(files, hive_partitioning=True, glob=False).sink_parquet(work / "source.parquet")
    except pl.exceptions.PolarsError as error:
        raise PipelineError(f"The files do not share one schema: {_first_line(error)}", "schema") from error
    meta = new_meta(name, digest(parts, 64), sum(Path(f).stat().st_size for f in files), {}, [])
    meta["source"]["files"] = parts
    return work / "source.parquet", meta


def _first_line(error: Exception) -> str:
    return str(error).strip().splitlines()[0][:300]


# ---- types


SAMPLE = 5_000  # so many rows say which types a column can have
# What a date or an amount looks like in each type. Whatever `portable.cast_expr` can read has this form, and more may have it.
_MONTH = "(?i:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)"
_FORMS = {
    "date": rf"^[+-]?\d{{4}}[-/][^:]*$|{_MONTH}",
    "date_dmy": r"^\d{1,2}[-/.]\s*(0?[1-9]|1[0-2])\s*[-/.]|^[+-]?\d{4}-[^:]*$",
    "date_mdy": r"^(0?[1-9]|1[0-2])[-/]|^[+-]?\d{4}-[^:]*$",
    "datetime": r"^[+-]?\d{4}[-/]",
    "time": r"^\d{1,2}:\d{2}",
    "amount": r"\d",
    "amount_comma": r"\d",
}


def _fits(
    sample: pl.LazyFrame, columns: list[str], kinds: list[str], whole: bool
) -> tuple[dict[str, int], set[str]]:
    """How many values each type can read, as `number of the column|type`, and `|any` for all values.

    Trying a type is slow, above all a date, so it is tried only where nearly all values have its form. The second
    answer are columns that need no other type because all values fit: only where the sample is the `whole` table."""
    of = list(enumerate(columns))
    like = _asked(
        sample,
        [
            [
                core.clean_text(c).count().alias(f"{i}|any"),
                *(core.clean_text(c).str.contains(f).sum().alias(f"{i}|{k}") for k, f in _FORMS.items()),
            ]
            for i, c in of
        ],
    )
    count = {f"{i}|any": like[f"{i}|any"] for i, _ in of}
    count |= {f"{i}|{k}": 0 for i, _ in of for k in kinds}
    clear: set[str] = set()
    for some in (
        ("boolean", "integer", "number", "date"),
        ("date_dmy", "date_mdy", "datetime", "time", "amount", "amount_comma"),
    ):
        asks = [
            [
                core.cast_expr(c, k, pl.String()).count().alias(f"{i}|{k}")
                for k in some
                if c not in clear and (k not in _FORMS or like[f"{i}|{k}"] >= max(0.95 * like[f"{i}|any"], 1))
            ]
            for i, c in of
        ]
        count |= _asked(sample, asks)
        if whole:
            clear = {c for i, c in of if count[f"{i}|any"] in (count[f"{i}|number"], count[f"{i}|date"])}
    return count, clear


# A number that can be read in one way only and keeps all its digits. 3.10 is left out, which may be a version.
_PLAIN = r"^-?(0|[1-9]\d{0,8})(\.(0|\d{0,4}[1-9]))?$"
AT_ONCE = (
    250  # columns in one query: each has up to 30 expressions, and those of thousands need many gigabytes
)


def _asked(lf: pl.LazyFrame, asks: list[list[pl.Expr]], **how: Any) -> dict[str, Any]:
    """The answers to what is asked of each column, for some columns at a time."""
    found: dict[str, Any] = {}
    for i in range(0, len(asks), AT_ONCE):
        if some := [e for ask in asks[i : i + AT_ONCE] for e in ask]:
            found |= lf.select(some).collect(**how).row(0, named=True)
    return found


def _plain_numbers(sample: pl.LazyFrame, columns: list[str]) -> dict[str, str]:
    """The type of the columns in which every value is an ordinary number. Nothing else has to be tried for them, which
    matters in a table with thousands of columns."""
    asks = [
        [
            core.clean_text(c).str.contains(_PLAIN).all().alias(f"{i}|plain"),
            core.clean_text(c).count().alias(f"{i}|any"),
            pl.col(c).str.contains(".", literal=True).any().alias(f"{i}|dot"),
        ]
        for i, c in enumerate(columns)
    ]
    seen = _asked(sample, asks)
    return {
        c: "number" if seen[f"{i}|dot"] else "integer"
        for i, c in enumerate(columns)
        if seen[f"{i}|plain"] and seen[f"{i}|any"]
    }


def infer_types(
    lf: pl.LazyFrame,
    rows: int,
    *,
    prefer_comma: bool | list[str] = False,
    view: Path | None = None,
    signs: dict | None = None,
    as_text: bool = False,
    doubts: list[dict] | None = None,
    zone: str | None = None,
    kinds: dict[str, str] | None = None,
) -> tuple[dict[str, str], list[str]]:
    """Pick the narrowest type that fits every value in the file, not just the first rows.

    `prefer_comma` reads 1,200 as 1.2 when a column could be read both ways; a list names the columns. When all types of a large file are
    clear at once, the typed rows are also written to `view`, because they have been read anyway. `signs` is filled
    with the currency and percent signs of each column that may hold amounts, and `doubts` with the columns that can be
    read in two ways: their `types`, the likely one first, and the `note` that says so. With `as_text`, texts stay texts.
    `zone` is where moments that are stored in UTC belong, when that is known. `kinds` is what a database knows of its
    columns, see `sources.meant`.
    """
    schema = lf.collect_schema()
    doubts = [] if doubts is None else doubts
    comma = {*prefer_comma} if isinstance(prefer_comma, list) else {*schema} if prefer_comma else set()
    types, notes, to_check = {}, [], {}
    text_columns, kinds = [], kinds or {}
    for column, dtype in schema.items():
        if column == ROW:
            continue
        if dtype == pl.String or isinstance(dtype, pl.Categorical | pl.Enum):
            text_columns.append(column)
        elif dtype.is_integer():
            types[column] = "integer"
        elif dtype.is_numeric():
            types[column] = "number"
            if isinstance(dtype, pl.Decimal):
                types[column] = _exact_in_file(lf, column, dtype, notes)
        elif dtype == pl.Boolean:
            types[column] = "boolean"
        elif dtype == pl.Time:
            types[column] = "time"
        elif dtype == pl.Duration:
            types[column] = _length_in(lf, column)
        elif dtype.is_temporal():
            there = getattr(dtype, "time_zone", None)
            there = kinds.get(column) or zone if there in _UTC else there
            there = f"{core.ZONED}{there}" if core.zone_of(f"{core.ZONED}{there}") else "datetime"
            types[column] = "date" if dtype == pl.Date else there
        elif dtype.is_nested() or dtype in (pl.Binary, pl.Object):
            raise PipelineError(f"Column '{column}' has type {dtype}, which is not supported.", "unsupported")
        else:
            types[column] = "text"
    notes += _typed_losses(lf, schema, types)
    if not text_columns:
        return _in_order(types, schema), notes
    if as_text:
        for column in [c for c in text_columns if c in kinds]:
            if known := _known_kind(lf, column, kinds[column], notes):
                types[column] = known
                text_columns.remove(column)
        found, said = _texts(lf, rows, text_columns) if text_columns else ({}, [])
        return _in_order(types | found, schema), notes + said

    sample = lf.select(text_columns).head(SAMPLE).collect().lazy()
    candidates = ["boolean", "integer", "number", "date", "date_dmy", "date_mdy", "datetime", "time"]
    candidates += ["amount", "amount_comma"]
    notes += _blank_names(lf, sample, text_columns)
    if rows <= SAMPLE and not comma and not kinds:
        plain = _plain_numbers(sample, text_columns)
        types |= plain
        text_columns = [c for c in text_columns if c not in plain]
        if signs is not None:
            signs |= {c: [] for c in plain}
        if not text_columns:
            types = _in_order(types, schema)
            return types, notes + _about_clocks(sample, types)
    likely, clear = _fits(sample, text_columns, candidates, whole=rows <= SAMPLE)
    for i, column in enumerate(text_columns):
        present = likely[f"{i}|any"]
        in_order = [*candidates[:-2], *reversed(candidates[-2:])] if column in comma else candidates
        to_check[column] = [k for k in in_order if likely[f"{i}|{k}"] >= 0.95 * present]
    if rows >= LARGE:
        guesses = {}
        for i, column in enumerate(text_columns):
            fitting = [k for k in to_check[column] if likely[f"{i}|{k}"] == likely[f"{i}|any"] > 0]
            guesses[column] = _guess(to_check[column], fitting, column in comma)
        if numbers := [
            c for c, g in guesses.items() if g == "number"
        ]:  # digits alone: too large for a number
            digits = (
                core.clean_text(c).str.contains(r"^[+-]?\d+$").all().alias(f"{i}")
                for i, c in enumerate(numbers)
            )
            every = sample.select(digits).collect().row(0)
            guesses |= {c: None for c, plain in zip(numbers, every, strict=True) if plain}
        whole = len(text_columns) == len(schema) - 1 and all(guesses.values())
        types |= _settle(lf, rows, {c: g for c, g in guesses.items() if g}, view if whole else None)
        text_columns = [c for c in text_columns if c not in types]
        if not text_columns:
            types = _in_order(types, schema)
            return types, notes + _about_clocks(sample, types)
    asks = []
    for i, column in enumerate(text_columns):
        value = core.clean_text(column)
        expressions = [
            value.is_not_null().sum().alias(f"{i}|any"),
            value.str.contains(r"^[+-]?0\d").any().alias(f"{i}|zeros"),
            value.str.contains(r"^[+-]?\d+$").all().alias(f"{i}|digits"),
            value.str.contains(",", literal=True).any().alias(f"{i}|commas"),
            (
                value.str.contains(r"^[+-]?(\d+|[1-9]\d{0,2}(\.\d{3})+)$").all()
                & value.str.contains(".", literal=True).any()
            ).alias(f"{i}|dots"),  # each dot may separate thousands: 250, 1.234, 12.500
            # Each comma may separate thousands as well: $1,200 and 12,500, but not 2,5.
            (
                value.str.replace_all(r"[^0-9.,+-]", "")
                .str.contains(r"^[+-]?(\d+|[1-9]\d{0,2}(,\d{3})+)$")
                .all()
                & value.str.contains(",", literal=True).any()
            ).alias(f"{i}|by_thousands"),
            value.str.contains(r"^\d{1,2}\D\d{1,2}\D\d{2}$").any().alias(f"{i}|short_years"),
            value.str.contains(r"^\d{1,2}\D\d{1,2}\D\d$").any().alias(f"{i}|no_years"),
            value.str.contains(r"^[+-]?\d+\.\d+$").any().alias(f"{i}|points"),
            value.str.contains(_A_DAY).all().alias(f"{i}|days"),
            value.str.contains(r"^\d+[eE]\d+$").all().alias(f"{i}|powers"),
            (
                value.str.contains(r"^\d{1,3}\.\d{1,2}$").all()
                & value.str.contains(r"\.\d0$").any()
                & value.str.contains(r"\.\d$").any()
            ).alias(f"{i}|chapters"),  # 3.10 beside 3.1
            value.str.ends_with("%").mean().alias(f"{i}|percent"),
            _other_signs(value).alias(f"{i}|odd"),
            value.approx_n_unique().alias(f"{i}|unique"),
            # More than 9 places were measured or calculated, as in most files from pandas or R. Nobody misses their end.
            (value.str.len_bytes().gt(DIGITS) & ~value.str.contains(r"[.,]\d{10}")).any().alias(f"{i}|long"),
        ]
        if "boolean" in to_check[column]:
            expressions.append(_yes_and_no(value).alias(f"{i}|both"))
        ways = {"amount", "amount_comma"} & set(to_check[column]) if column not in clear else set()
        for way in ways:
            mark = r"[^,]*," if way == "amount_comma" else r"[^.]*\."
            after = value.str.replace_all(r"[^0-9.,]", "").str.replace(rf"^({mark}|.*$)", "")
            expressions += [
                after.str.strip_chars_end("0").str.len_chars().max().alias(f"{i}|{way}|places"),
                core.cast_expr(column, way, pl.String()).abs().max().alias(f"{i}|{way}|most"),
            ]
        if ways:
            expressions += [e.alias(f"{i}|{m}") for m, e in core.signs_in(column).items()]
        if rows > SAMPLE:
            expressions += [
                core.cast_expr(column, k, pl.String()).count().alias(f"{i}|{k}") for k in to_check[column]
            ]
        asks.append(expressions)
    full = likely | _asked(lf, asks, engine="streaming")
    # A number such as 0.25 in another column says that the dot is the decimal mark of this file.
    points = any(
        "number" in to_check[c] and full[f"{i}|points"] and not full[f"{i}|dots"]
        for i, c in enumerate(text_columns)
    )
    # And 2,5, which only a decimal comma reads, says that a dot separates thousands.
    commas = any(
        full[f"{i}|any"] == full[f"{i}|amount_comma"] > max(full[f"{i}|amount"], full[f"{i}|number"])
        for i, _ in enumerate(text_columns)
    )
    for i, column in enumerate(text_columns):
        present, unique = full[f"{i}|any"], full[f"{i}|unique"]
        fitting = [k for k in to_check[column] if full[f"{i}|{k}"] == present] if present else []
        if full[f"{i}|zeros"]:
            if set(fitting) & {"integer", "number"}:
                notes.append(f"'{column}' keeps its leading zeros, so it is treated as a code, not a number.")
            fitting = [
                k for k in fitting if k != "boolean" and k not in core.NUMERIC_TYPES - core.CLOCK_TYPES
            ]
        elif present and full[f"{i}|digits"] and "integer" not in fitting:
            notes.append(f"'{column}' has whole numbers too large to calculate with exactly. Kept as text.")
            types[column] = "text"
            continue
        if "integer" in fitting or not full.get(f"{i}|both"):
            fitting = [k for k in fitting if k != "boolean"]
        mixed = [m for m in core.SIGNS if full.get(f"{i}|{m}")]
        if signs is not None and {"number", "amount", "amount_comma"} & set(to_check[column]):
            signs[column] = mixed
        if fitting and fitting[0] in ("amount", "amount_comma") and len(mixed) > 1:
            types[column] = "category" if unique <= max(50, min(0.05 * rows, 1000)) else "text"
            notes.append(
                f"{_mixed_words(column, mixed)} Kept as text. If the signs do not matter, choose {fitting[0]}."
            )
            continue
        if fitting and fitting[0] in ("amount", "amount_comma") and 0 < full[f"{i}|percent"] < 0.95:
            types[column] = "category" if unique <= max(50, min(0.05 * rows, 1000)) else "text"
            notes.append(
                f"'{column}': {full[f'{i}|percent']:.0%} of the values are written with % and the others without. Kept "
                f"as text, because 5% and 5 may not mean the same. If they do, choose {fitting[0]}."
            )
            continue
        # Year first also fits the other two. No year has one digit: 1.2.3 is a version or a chapter.
        if "date" in fitting or full[f"{i}|no_years"]:
            fitting = [k for k in fitting if k not in ("date_dmy", "date_mdy")]
        if "date_dmy" in fitting and "date_mdy" in fitting:
            notes.append(
                f"'{column}' could be day-first or month-first dates. Choose the type Date and how it is "
                "written (date_dmy or date_mdy)."
            )
            two = {"code": "day_or_month", "types": ["date_dmy", "date_mdy"]}
            doubts.append({**two, "column": column, "note": notes[-1]})
            fitting = []
        if fitting:
            types[column] = fitting[0]
            if fitting[0] in ("amount", "amount_comma") and mixed and mixed != ["%"]:
                way = fitting[0]
                types[column] = _money(way, full[f"{i}|{way}|places"] or 0, full[f"{i}|{way}|most"] or 0)
            if types[column] == "number" and present and (full[f"{i}|powers"] or full[f"{i}|chapters"]):
                same = "1E5 and 100000" if full[f"{i}|powers"] else "3.1 and 3.10"
                what = "codes" if full[f"{i}|powers"] else "versions or chapters"
                notes.append(
                    f"'{column}' is read as numbers, so {same} are the same. If they are {what}, choose text."
                )
            if types[column] in ("number", "amount", "amount_comma") and full[f"{i}|long"]:
                notes += _digits_lost(lf, column, types[column])
            if column in comma and fitting[0] == "number" and full[f"{i}|dots"]:
                notes.append(
                    f"'{column}': the dot is read as the decimal mark, so 1.500 is one and a half. If it separates "
                    "thousands, choose how it is written (amount_comma)."
                )
                if not points:
                    ways = ["amount_comma", "number"] if commas else ["number", "amount_comma"]
                    two = {"code": "thousands", "types": ways}
                    doubts.append({**two, "column": column, "note": notes[-1]})
            if fitting[0] in ("date_dmy", "date_mdy") and full[f"{i}|short_years"]:
                notes.append(
                    f"'{column}' has years of two digits: 00 to 69 are read as 20.., 70 to 99 as 19..."
                )
            if fitting[0] in ("amount", "amount_comma") and full[f"{i}|percent"] >= 0.95:
                notes.append(  # the browser looks for "is in percent"
                    f"'{column}' is in percent: 5 means 5%. In a formula, divide it by 100 first."
                )
            if fitting[0] in ("amount", "amount_comma") and full[f"{i}|commas"]:
                mark = "the decimal mark" if fitting[0] == "amount_comma" else "a thousands separator"
                other = [k for k in fitting[1:] if k in ("amount", "amount_comma")]
                if other or fitting[0] == "amount_comma":
                    change = f" If that is wrong, choose {other[0]}." if other else ""
                    notes.append(f"'{column}': the comma is read as {mark}.{change}")
                if fitting[0] == "amount_comma" and other and full[f"{i}|by_thousands"] and not commas:
                    two = {"code": "commas", "types": ["amount_comma", "amount"]}
                    doubts.append({**two, "column": column, "note": notes[-1]})
            continue
        types[column] = "category" if unique <= max(50, min(0.05 * rows, 1000)) else "text"
        nearly = [k for k in to_check[column] if 0.95 * present <= full[f"{i}|{k}"] < present]
        if nearly and not full[f"{i}|zeros"] and "could be day-first" not in (notes[-1] if notes else ""):
            bad = present - full[f"{i}|{nearly[0]}"]
            notes.append(f"'{column}' looks like {nearly[0]}, but {bad:,} value(s) do not fit. Kept as text.")
        elif present and full[f"{i}|days"] and "could be day-first" not in (notes[-1] if notes else ""):
            notes.append(_dates_kept_as_text(lf, column))
        elif full[f"{i}|odd"]:
            notes.append(
                f"'{column}' holds numbers with a sign that is not read, such as 1'234.50 or a long minus. Kept as text. To "
                "calculate with them, write 1234.50 and -3 in the file."
            )
    types = _in_order(types, schema)
    return types, notes + _about_clocks(sample, types)


def _dates_kept_as_text(lf: pl.LazyFrame, column: str) -> str:
    """A note on dates that no type of a column reads, such as 19/07/2008 11:55:00. It says what Clean will find."""
    from .clean import forms_of_dates

    forms = forms_of_dates(lf.select(core.clean_text(column).alias(column)), column)[0]
    if len(forms) == 1:
        return (
            f"'{column}' holds dates written as {forms[0]}. Kept as text. To use them as dates, take the step that Clean "
            "offers."
        )
    if forms:
        return (
            f"'{column}' holds dates that can be read as {' or '.join(forms)}. Kept as text. To use them as dates, say "
            "under Clean which one is right."
        )
    return (
        f"'{column}' looks like dates that are written in several ways, such as day first and month first. Kept as "
        "text. Write them all in one way, such as 2024-01-31, to use them as dates."
    )


def _about_clocks(sample: pl.LazyFrame, types: dict[str, str]) -> list[str]:
    """What a person should know of texts that are read as times of day: 12:30 can also be how long something took,
    and a time without its date is only half of a moment."""
    notes = []
    for column in [c for c in sample.collect_schema() if types.get(c) in core.CLOCK_TYPES]:
        in_halves = core.clean_text(column).str.contains(r"(?i)[ap]\.?m\.?$").any()
        if not sample.select(in_halves).collect().item():
            notes.append(
                f"'{column}' is read as a time of day. If it says how long something took, choose a length of time."
            )
        if day := day_beside(column, types):
            notes.append(
                f"'{day}' has the date and '{column}' the time of day. A forecast by hour needs both in one column: "
                "the formula with_time(day, clock) makes it."
            )
    return notes


def day_beside(clock: str, types: dict[str, str]) -> str | None:
    """The column with the date that belongs to a time of day: the nearest one."""
    order = list(types)
    days = [c for c in order if types[c] in core.DATE_TYPES - core.MOMENT_TYPES]
    return min(days, key=lambda c: abs(order.index(c) - order.index(clock)), default=None)


def _texts(lf: pl.LazyFrame, rows: int, columns: list[str]) -> tuple[dict[str, str], list[str]]:
    """Columns that are texts by their type: labels or free text, and what a person should know of them."""
    ask, looks = [], ("integer", "number", "date", "datetime")
    for i, column in enumerate(columns):
        value = core.clean_text(column)
        ask += [
            value.approx_n_unique().alias(f"{i}|unique"),
            value.count().alias(f"{i}|any"),
            (pl.col(column).str.strip_chars().ne("") & value.is_null()).sum().alias(f"{i}|words"),
            value.str.contains(r"^[+-]?0\d").any().alias(f"{i}|zeros"),
            *(core.cast_expr(column, k, pl.String()).count().alias(f"{i}|{k}") for k in looks),
        ]
    seen = lf.select(ask).collect(engine="streaming").row(0, named=True)
    types, notes = {}, []
    for i, column in enumerate(columns):
        few = seen[f"{i}|unique"] <= max(50, min(0.05 * rows, 1000))
        types[column] = "category" if few else "text"
        present = seen[f"{i}|any"]
        like = next((k for k in looks if present and seen[f"{i}|{k}"] == present), None)
        if like and not seen[f"{i}|zeros"]:
            what = {"integer": "whole numbers", "number": "numbers", "date": "dates"}.get(like, "times")
            notes.append(
                f"'{column}' is text there, so it stays text. To use it as {what}, choose the type {like}."
            )
        if words := seen[f"{i}|words"]:
            said = "1 text says" if words == 1 else f"{words:,} texts say"
            notes.append(
                f"'{column}': {said} that there is no value, such as N/A, NULL or -. They count as blanks."
            )
    return types, notes


def _yes_and_no(value: pl.Expr) -> pl.Expr:
    """Whether a column that can be read as yes or no has both. NO alone can be Norway. True and false are clear."""
    word = value.str.to_lowercase()
    clear = word.is_in(["true", "false"]).all()
    return (word.is_in(core.YES).any() & word.is_in(core.NO).any()) | clear


def _other_signs(value: pl.Expr) -> pl.Expr:
    """Whether a column holds numbers that no type reads: 1'234.50 as in Switzerland, or a minus that is a dash."""
    number = value.str.contains(r"^[+\-\u2212\u2013]?\d+(['\u2019]\d{3})*([.,]\d+)?$").all()
    return number & value.str.contains(r"['\u2019\u2212\u2013]").any()


# What stands for "nothing" in most files, and is a value in some: among codes of two letters NA can be Namibia, and
# among names Null and Na are surnames.
_CODES, _REGION = r"^[A-Z]{2,5}$", r"(?i)(^|[ _])(region|continent|country|nation)([ _]?code)?$"
_NAMES = r"^\p{Lu}[\p{L}'’ .-]*\p{Ll}[\p{L}'’ .-]*$"


def _blank_names(lf: pl.LazyFrame, sample: pl.LazyFrame, columns: list[str]) -> list[str]:
    """Notes on codes and names that are read as blanks, because they are also the usual words for a blank."""
    ask = []
    for i, column in enumerate(columns):
        raw, value = pl.col(column).cast(pl.String).str.strip_chars(), core.clean_text(column)
        codes = value.str.contains(_CODES if not re.search(_REGION, column) else r"\p{L}").all()
        codes &= ~(value.is_in(["YES", "NO"]).all() & value.eq("YES").any())  # NO alone may be Norway
        ask.append(
            [
                (raw.eq("NA").any() & codes & value.count().gt(0)).alias(f"{i}|NA"),
                (
                    raw.is_in(["Null", "Na"]).any() & value.str.contains(_NAMES).all() & value.count().gt(0)
                ).alias(f"{i}|Null"),
            ]
        )
    if not ask:
        return []
    seen, notes = _asked(sample, ask), []
    for i, column in enumerate(columns):
        words = ["NA"] if seen[f"{i}|NA"] else ["Null", "Na"] if seen[f"{i}|Null"] else None
        if words:
            raw = pl.col(column).cast(pl.String).str.strip_chars()
            count = lf.select(raw.is_in(words).sum()).collect(engine="streaming").item()
            what = "a code, such as Namibia or North America" if words == ["NA"] else "a name"
            notes.append(
                f"'{column}': {' or '.join(words)} is read as blank, in {count:,} row{'s' * (count != 1)}. If this is {what}, "
                "write it in another way in the file and add it again."
            )
    return notes


_UTC = ("UTC", "Etc/UTC", "Z", "+00:00")
_OFFSET = r"\d[ T]\d\d:\d\d.*(Z|[+-]\d\d:?\d\d)$"
_NO_ZONE = (
    "'{}' has times with an offset such as +02:00, but not the time zone. Days and hours are counted in UTC until you "
    "choose the zone. Open the column to do so."
)


def _offsets(lf: pl.LazyFrame, types: dict[str, str]) -> list[str]:
    """Columns with exact moments of which nobody said yet in which time zone their days begin."""
    schema = lf.collect_schema()
    moments = [c for c, t in types.items() if core.no_zone(t)]
    sure = [c for c in moments if getattr(schema[c], "time_zone", None)]
    texts = [c for c in moments if schema[c] == pl.String]
    if texts:
        ask = (core.clean_text(c).str.contains(_OFFSET).any().alias(c) for c in texts)
        found = lf.select(texts).head(5000).select(ask).collect().row(0, named=True)
        sure += [c for c in texts if found[c]]
    return [c for c in moments if c in sure]


def _known_kind(lf: pl.LazyFrame, column: str, kind: str, notes: list[str]) -> str | None:
    """The type for texts that a database calls a time of day or a length of time, if every value fits."""
    first = next(iter(core.CLOCK_TYPES if kind == "clock" else core.LENGTHS))
    failed = core.cast_failures(lf, {column: first}, 1).get(column)
    if failed:
        why = (
            "24:00:00, which no clock shows"
            if kind == "clock"
            else "months or years, which are not always equally long"
        )
        notes.append(f"'{column}' has {failed['count']:,} value(s) with {why}. Kept as text.")
        return None
    return first if kind == "clock" else _length_in(lf, column)


def _length_in(lf: pl.LazyFrame, column: str) -> str:
    """The unit in which most lengths of time in a column are easy to read."""
    dtype = lf.collect_schema()[column]
    first, unit = next(iter(core.LENGTHS.items()))
    long = core.cast_expr(column, first, dtype) * unit
    usual = lf.select(long.abs().median()).collect(engine="streaming").item() or 0
    fits = [kind for kind, unit in core.LENGTHS.items() if usual >= unit]
    return fits[-1] if fits else next(iter(core.LENGTHS))


def _exact_in_file(lf: pl.LazyFrame, column: str, dtype: pl.Decimal, notes: list[str]) -> str:
    """The type of a column that is an exact decimal in the file: the same, if its places and digits are ones of ours."""
    kind = f"decimal_{dtype.scale}" if dtype.scale else "integer"
    if kind in core.TYPES:
        fits = core.cast_expr(column, kind, dtype).is_not_null().sum() == pl.col(column).is_not_null().sum()
        if lf.select(fits).collect(engine="streaming").item():
            return kind
    notes.append(
        f"'{column}' is an exact decimal in the file with more places or digits than the {core.DIGITS} that are kept "
        "exactly. It is read as a usual decimal number, which keeps about 15 digits."
    )
    return "number"


def _money(written: str, places: int, most: float) -> str:
    """The exact type for money that a file writes in this way, or the way itself when an amount has too many digits."""
    places = max(places, 2)
    kind = f"{written}_{places}"
    return kind if kind in core.TYPES and most < 10.0 ** (15 - places) else written


DIGITS = 15  # what a usual number keeps for certain


_A_DAY = r"^(\d{4}[-/.]\d{1,2}[-/.]\d{1,2}|\d{1,2}[-/.]\d{1,2}[-/.](\d{4}|\d{2}))([ T]\d.*)?$"


def _digits_lost(lf: pl.LazyFrame, column: str, kind: str) -> list[str]:
    """A note when values are written with more digits than a usual number keeps. Numbers with more than 9 places are
    measured or calculated, and nobody misses their last digits."""
    plain = core.clean_text(column)
    long = lf.select(plain.alias("text")).filter(pl.col("text").str.len_bytes() > DIGITS)
    texts = long.unique().head(5000).collect(engine="streaming")["text"].to_list()
    lost, places, whole, comma = 0, 0, 0, kind == "amount_comma"
    for text in texts:
        text = re.sub(r"[^0-9.,eE+-]", "", text)
        text = text.replace(".", "").replace(",", ".") if comma else text.replace(",", "")
        try:
            value = Decimal(text)
        except InvalidOperation:
            continue
        behind = max(0, -int(value.normalize().as_tuple().exponent))
        if behind <= core.PLACES[-1]:
            places, whole = max(places, behind), max(whole, value.adjusted() + 1)
            lost += value != Decimal(repr(float(value)))
    if not lost:
        return []
    exact = f"{'decimal' if kind == 'number' else kind}_{max(places, 1)}"
    way = (
        f"choose the type {core.REGISTER[exact].called or exact} ({exact})"
        if whole + max(places, 1) <= 18
        else "choose the type Text; nothing can be calculated with it then"
    )
    return [
        f"'{column}' has numbers of more than {DIGITS} digits, and a usual number keeps about {DIGITS}. To keep every "
        f"digit, {way}."
    ]


def _guess(likely: list[str], fitting: list[str], prefer_comma: bool) -> str | None:
    """The type that the first rows point to, when it is one that `_settle` can confirm."""
    if not likely:
        return "text"
    if "number" in fitting:
        return None if prefer_comma else "integer" if "integer" in fitting else "number"
    if "boolean" in fitting:
        return "boolean"
    if {"boolean", "integer", "number"} & set(likely):
        return None
    if "date" in fitting:
        return "date"
    if len(days := [k for k in fitting if k in ("date_dmy", "date_mdy")]) == 1:
        return days[0]
    return fitting[0] if fitting == likely and fitting in (["datetime"], ["time"]) else None


def _settle(lf: pl.LazyFrame, rows: int, guesses: dict[str, str], view: Path | None) -> dict[str, str]:
    """Check guessed types on every row in one pass, trying one type per column instead of all.

    Returns the types of the columns whose guess holds without anything to report. The others need the full
    test. The result is the same as that test gives, only sooner.
    """
    if not guesses:
        return {}
    names = list(guesses)
    clean = lf.select(ROW, *(core.clean_text(c).alias(f"{i}") for i, c in enumerate(names)))
    typed = clean.with_columns(
        core.cast_expr(f"{i}", guesses[c], pl.String(), exact=True).alias(f"{i}|typed")
        for i, c in enumerate(names)
        if guesses[c] != "text"
    )
    ask = []
    for i, column in enumerate(names):
        value, guess = pl.col(f"{i}"), guesses[column]
        if guess == "text":
            ask += [
                value.approx_n_unique().alias(f"{i}|unique"),
                value.count().alias(f"{i}|any"),
                value.str.contains(r"^[+-]?\d+$").all().alias(f"{i}|digits"),
                _other_signs(value).alias(f"{i}|odd"),
            ]
            continue
        ask += [value.count().alias(f"{i}|any"), pl.col(f"{i}|typed").count().alias(f"{i}|fit")]
        if guess == "number":
            ask.append(value.str.len_bytes().max().gt(DIGITS).alias(f"{i}|long"))
        if guess in ("integer", "number"):
            ask.append(value.str.contains(r"^[+-]?0\d").any().alias(f"{i}|zeros"))
        elif guess in core.YES_NO_TYPES:
            ask.append(_yes_and_no(value).alias(f"{i}|both"))
        elif guess in ("date_dmy", "date_mdy"):
            ask.append(value.str.contains(r"^\d{1,2}\D\d{1,2}\D\d{2}$").any().alias(f"{i}|short"))
    plans = [typed.select(ask)]
    if view:
        final = [
            pl.col(f"{i}" if guesses[c] == "text" else f"{i}|typed").alias(c) for i, c in enumerate(names)
        ]
        part = view.with_suffix(".part")
        size = store_files.together(len(final) + 1)
        plans.append(typed.select(ROW, *final).sink_parquet(part, row_group_size=size, lazy=True))
    try:
        found = pl.collect_all(plans, engine="streaming")[0].row(0, named=True)
    except (OSError, pl.exceptions.ComputeError):
        if not view:
            raise
        with contextlib.suppress(OSError):
            part.unlink(missing_ok=True)
        return _settle(lf, rows, guesses, None)  # the disk is full, or the file has a fault: this tells which
    types = {}
    for i, column in enumerate(names):
        guess, present = guesses[column], found[f"{i}|any"]
        if guess == "text":
            if not found[f"{i}|digits"] and not found[f"{i}|odd"]:
                few = found[f"{i}|unique"] <= max(50, min(0.05 * rows, 1000))
                types[column] = "category" if few else "text"
        elif (
            found[f"{i}|fit"] == present
            and not any(found.get(f"{i}|{why}") for why in ("zeros", "short", "long"))
            and found.get(f"{i}|both", True)
        ):
            types[column] = guess
    if view:  # only a shortcut: without it, the first look at the table writes the typed rows
        with contextlib.suppress(OSError):
            if all(c in types and g in ("text", types[c]) for c, g in guesses.items()):
                replace(part, view)
            else:
                part.unlink()  # some column turned out to have another type
    return types


def _typed_losses(lf: pl.LazyFrame, schema: pl.Schema, types: dict[str, str]) -> list[str]:
    """Values in typed (Parquet) columns that our types cannot hold. Large whole numbers become text."""
    wide = [c for c, d in schema.items() if d in (pl.UInt64, pl.Int128)]
    floats = [c for c, d in schema.items() if d.is_float()]
    if not wide + floats:
        return []
    counts = lf.select(
        [(pl.col(c).cast(pl.Int64, strict=False).is_null() & pl.col(c).is_not_null()).sum() for c in wide]
        + [pl.col(c).is_infinite().sum() for c in floats]
    )
    found = {c: n for c, n in counts.collect(engine="streaming").row(0, named=True).items() if n}
    notes = []
    for column, count in found.items():
        if column in wide:
            types[column] = "text"
            notes.append(f"'{column}' has whole numbers too large to calculate with exactly. Kept as text.")
        else:
            notes.append(f"'{column}' has {count:,} infinite value(s), which are read as missing.")
    return notes


def _in_order(types: dict[str, str], schema: pl.Schema) -> dict[str, str]:
    return {c: types[c] for c in schema if c != ROW}


def table_meta(store: Store, table: str) -> dict:
    return snapshot_meta(store, store.table_entry(table)["snapshot"])


def snapshot_meta(store: Store, snapshot: str) -> dict:
    """The record of an import. It is never changed; only `keep_named` adds what an older version did not note."""
    return json.loads(read_kept(store.path / "data" / snapshot / "meta.json"))


def named_now(store: Store, table: str, snapshot: str) -> dict:
    """Where a snapshot came from. Files with the same rows share one, so the name is that of the file of this table."""
    source, entry = snapshot_meta(store, snapshot)["source"], store.manifest()["tables"].get(table) or {}
    place = entry.get("place") or {}
    if entry.get("snapshot") == snapshot and place.get("kind") == "file":
        return source | {"name": Path(place["path"]).name}
    return source


def file_types(store: Store, table: str) -> dict[str, str]:
    """The types by the names that the columns have in the file, whatever they are called now."""
    return {**table_meta(store, table)["types"], **store.table_entry(table)["types"]}


def table_types(store: Store, table: str) -> dict[str, str]:
    """The types by the names of today. Columns that a formula makes have none. An exact decimal that a step made a usual
    number, such as an average in place of its blanks, is one here too."""
    steps = store.table_entry(table)["steps"]
    types = types_after(steps, file_types(store, table))
    if steps and any(t in core.EXACT_TYPES for t in types.values()) and (log := step_log(store, table)):
        types |= {c: core.read_as(types[c]) for c in log[-1].get("rounded", ()) if c in types}
        types |= dict.fromkeys((c for c in log[-1].get("texts", ()) if c in types), "text")
    return types


def types_after(steps: list[dict], types: dict[str, str]) -> dict[str, str]:
    """The types by the names after these steps, in that order and without the columns that they leave out."""
    now = core.names_after(steps, types)
    found = {now[c]: t for c, t in types.items()}
    return {c: found[c] for c in core.columns_after(steps, types) if c in found}


def same_values(one: list[dict], other: list[dict]) -> bool:
    """Whether these steps give the same rows and values. Only the order of the columns may differ."""

    def told(steps: list[dict]) -> list[dict]:
        return [s for s in steps if s["op"] != "columns" or s.get("leave_out")]

    def out(steps: list[dict]) -> list[dict]:
        return [{**s, "order": []} if s["op"] == "columns" else s for s in told(steps)]

    # Which of the same columns comes first can matter to own code, and to repeated rows of no named columns it cannot.
    return one == other or (not any(s["op"] == "python" for s in one) and out(one) == out(other))


def names_now(store: Store, table: str) -> dict[str, str]:
    """What the columns of the file are called now: {name in the file: name now}."""
    return core.names_after(store.table_entry(table)["steps"], table_meta(store, table)["types"])


def origins(meta: dict) -> dict[str, list[str]]:
    """Checksums of the imported files behind a table. A table made with SQL can have several, and lists the
    splits whose test rows it never saw."""
    source = meta["source"]
    return source["origins"] if "origins" in source else {source["sha256"]: []}


SERVER = "server:"  # in front of what a table of a database is recognised by, see `connections.places`


def on_servers(meta: dict) -> dict[str, list[str]]:
    """The same for the tables of databases behind a table: those that a kept question read, and that of a copy."""
    asked = {k: splits for k, splits in origins(meta).items() if k.startswith(SERVER)}
    copied = meta["source"].get("remote", {}).get("places", {}).get("all", ())
    return {k: [] for k in copied} | asked


def meet(some: Iterable[str], others: Iterable[str]) -> list[str]:
    """Which of `some` places can hold the same rows as one of the `others`. A view that can't be followed can show every
    table of its server."""
    others = {*others}
    known = {o.partition("/")[0] for o in others}
    open_ = {o.partition("/")[0] for o in others if o.endswith("/*")}
    return [
        k
        for k in some
        if k in others or (s := k.partition("/")[0]) in open_ or (k.endswith("/*") and s in known)
    ]


def found_columns(store: Store, table: str) -> dict[str, list[str]]:
    """Columns that a search for groups or unusual rows added, each with the columns it was worked out from."""
    found, now = table_meta(store, table)["source"].get("found", {}), names_now(store, table)
    return {now.get(c, c): [now.get(f, f) for f in made] for c, made in found.items()}


# Part of a note on a summary that counts later rows. Setting test rows aside looks for it.
NOT_KNOWN_YET = "A model that has to answer on that date cannot know them yet"
_NAMES_ROWS = re.compile(r"(^|[^A-Za-z])(id|Id|ID)$|[a-z](Id|ID)$|^U?SUBJID$")  # the last ones: clinical data
_AMOUNTS = re.compile(
    r"^(number_of|different|average|total|median|spread)_"
)  # what "Combine tables" worked out


# Names in small letters, such as kepid and userid. Words that only end like that are no ids.
_SMALL = re.compile(r"(?:^|[^A-Za-z])([a-z]+id)$")
_WORDS = re.compile(
    r"(paid|valid|covid|grid|acid|void|solid|liquid|fluid|humid|rapid|hybrid|android|steroid|centroid|thyroid)$|"
    r"^(aid|bid|did|hid|kid|lid|mid|rid|arid|avid|laid|maid|raid|said|skid|braid|plaid|rigid|vivid|lipid|timid|"
    r"squid|orchid|pyramid|plasmid|sigmoid|opioid|asteroid|medicaid)$"
)


def names_rows(column: str) -> bool:
    """Whether a column called this, such as customer_id, only tells rows apart. The number of different ones is an
    amount like any other. The browser asks the same."""
    small = _SMALL.search(column)
    named = _NAMES_ROWS.search(column) or (small and not _WORDS.search(small[1]))
    return bool(named) and not _AMOUNTS.match(column)


PEOPLE = {"patient", "player", "customer", "subject", "participant", "person"}


def names_things(column: str) -> bool:
    """Whether a column may say who or what a row is about, by its name alone. Its values have to look like it too."""
    return names_rows(column) or column.lower() in PEOPLE


_PEOPLE = re.compile(
    r"^(.*[^a-z])?(patient|u?subj|subject|person|participant|player|customer|client|user|member|student|pupil|"
    r"employee|athlete|respondent|child|donor|animal|mouse)s?[ _.-]*(id)?$",
    re.IGNORECASE,
)


_KINDS = re.compile(
    r"^\W*(type|kind|group|class|segment|tier|level|cluster|category|grade|plan|size|stage|arm|cohort)\b",
    re.IGNORECASE,
)
_FEW_PEOPLE = 10


def names_kinds(lf: pl.LazyFrame, column: str) -> bool:
    """Whether the words in a column are kinds, such as "Group A" and "Group B"."""
    names = lf.select(pl.col(column).cast(pl.String).drop_nulls().unique().head(_FEW_PEOPLE)).collect()[
        column
    ]
    return bool(names.len()) and all(_KINDS.match(n) for n in names)


def names_people(lf: pl.LazyFrame, column: str) -> bool:
    """Whether a column that names things names people, so that a few different values are already enough to say that
    rows belong together. A category_id is no person, words in a column "customer" can be kinds of customers, and a few
    numbers in "customer" or "person" can be codes or the size of a household."""
    if not names_things(column) or not _PEOPLE.match(column):
        return False
    if names_rows(column):
        return True
    if lf.collect_schema()[column] != pl.String:
        if column.lower() not in ("customer", "person"):
            return True
        return lf.select(pl.col(column).drop_nulls().n_unique()).collect().item() >= _FEW_PEOPLE
    return not names_kinds(lf, column) and bool(
        lf.select(pl.col(column).str.contains(r"\d").mean() > 0.5).collect().item()
    )


def counts_things(lf: pl.LazyFrame, column: str) -> bool:
    """Whether a column called customer holds how many there were on a day. Then the table has one row for each day,
    and the number changes from row to row. Names such as customer_id are never an amount."""
    schema = lf.collect_schema()
    if names_rows(column) or not schema[column].is_numeric():
        return False
    days = [c for c, kind in schema.items() if kind == pl.Date]
    if not days:
        return False
    one_each = pl.all_horizontal(pl.col(days).count() > 0) & pl.any_horizontal(
        pl.col(days).n_unique() == pl.col(days).count()
    )
    changes = (pl.col(column) != pl.col(column).shift()).mean() > 0.5
    return bool(lf.select(one_each & changes).collect().item())


_COUNTS_ROWS = re.compile(
    r"^(row|record|rec|line|sr|serial|s|unnamed: ?0)?[ _.]*(id|no|nr|num|number|index|idx|#)?\.?$",
    re.IGNORECASE,
)


def _row_numbers(lf: pl.LazyFrame, types: dict[str, str]) -> list[str]:
    """Columns that count the rows from 0 or 1. They say where a row stood in the file, which a model can take for a
    pattern when the file is sorted. The name must say so too: a day can count from 1 as well."""
    whole = [c for c, kind in types.items() if kind in core.WHOLE_TYPES]
    ours = [
        c for c in whole if re.fullmatch(f"x+{ROW}", c)
    ]  # from `frame`, also when rows were left out of it
    maybe = [c for c in whole if _COUNTS_ROWS.match(c)]
    if not maybe:
        return ours
    steps = [
        (pl.col(c).cast(pl.String).str.strip_chars().cast(pl.Int64, strict=False) - pl.col(ROW)).alias(c)
        for c in maybe
    ]
    ends = lf.select(steps).select(
        pl.col(c).is_in([0, 1]).all() & (pl.col(c).n_unique() == 1) & pl.col(c).is_not_null().all()
        for c in maybe
    )
    return ours + [c for c, yes in ends.collect(engine="streaming").row(0, named=True).items() if yes]


def _nones(lf: pl.LazyFrame, types: dict[str, str]) -> list[str]:
    """Labels spelled "none" are read as blanks, though none can be an answer, such as no other illness."""
    labels = [c for c, kind in types.items() if kind in core.WORD_TYPES]
    if not labels:
        return []
    word = (pl.col(c).cast(pl.String).str.strip_chars().str.to_lowercase() for c in labels)
    asked = [(w == "none").sum().alias(c) for c, w in zip(labels, word, strict=True)]
    found = {c: n for c, n in lf.select(asked).collect(engine="streaming").row(0, named=True).items() if n}
    if not found:
        return []
    blank = (
        lf.select(core.clean_text(c).is_null().sum().alias(c) for c in found)
        .collect(engine="streaming")
        .row(0)
    )
    return [
        f"{c}: 'none' in {n:,} rows was read as blank. If it is an answer there, fill the blanks of {c} with a word such "
        f"as 'no {c}' on the Data page."
        + (
            f" Then the real blanks there, in {more:,} rows, get the same word."
            if (more := blanks - n)
            else ""
        )
        for (c, n), blanks in zip(found.items(), blank, strict=True)
    ][:10]


def _empty(lf: pl.LazyFrame, types: dict[str, str]) -> list[str]:
    """Columns without any value. Only those that start with blanks are read to the end."""

    def filled(names: list[str], rows: pl.LazyFrame) -> dict[str, bool]:
        schema = rows.collect_schema()
        ask = (
            (pl.col(c) if schema[c] == pl.Duration else core.clean_text(c)).is_not_null().any().alias(c)
            for c in names
        )
        return rows.select(ask).collect(engine="streaming").row(0, named=True) if names else {}

    maybe = [c for c, some in filled(list(types), lf.head(1000)).items() if not some]
    return [c for c, some in filled(maybe, lf).items() if not some]


def _few_values(lf: pl.LazyFrame, types: dict[str, str], rows: int) -> dict[str, int]:
    """Columns that are called an id but hold few values, each many times, such as category_id: how many values."""
    named = [c for c in types if names_rows(c)]
    if not named or rows < 200:
        return {}
    ask = (core.clean_text(c).approx_n_unique().alias(c) for c in named)
    maybe = [c for c, n in lf.select(ask).collect(engine="streaming").row(0, named=True).items() if n <= 120]
    if not maybe:
        return {}
    ask = (core.clean_text(c).drop_nulls().n_unique().alias(c) for c in maybe)
    exact = lf.select(ask).collect(engine="streaming").row(0, named=True)
    return {c: n for c, n in exact.items() if 1 < n <= min(100, rows / 100)}


def few_values(store: Store, table: str) -> dict[str, int]:
    """Columns that should name rows but have few values, by the names of today."""
    now = names_now(store, table)
    return {now.get(c, c): n for c, n in table_meta(store, table).get("few_values", {}).items()}


# R writes the names of its rows beside the table: numbers, unless somebody gave them names.
_ROW_NAMES = re.compile(r"^(row[ _.]?names?|\.\.\.1)$", re.IGNORECASE)


def row_numbers(store: Store, table: str) -> list[str]:
    """Columns that count the rows of the file, by the names of today."""
    now, meta = names_now(store, table), table_meta(store, table)
    types = meta["types"]
    named = [c for c, kind in types.items() if kind in core.WHOLE_TYPES and _ROW_NAMES.match(c)]
    # A first column without a name, beside others with one, was written by a program. Its numbers start again where
    # several tables were put together.
    if types.get("column 1") in core.WHOLE_TYPES and "column 2" not in types:
        named.append("column 1")
    return [now.get(c, c) for c in dict.fromkeys([*meta.get("row_numbers", []), *named])]


def beside_rows(store: Store, table: str) -> list[str]:
    """Columns that do not count when rows are compared: those that number the rows, and those that nobody uses."""
    ignored = [c for c, role in store.table_entry(table)["roles"].items() if role == "ignore"]
    return list(dict.fromkeys([*row_numbers(store, table), *ignored]))


def keep_named(store: Store, table: str, kind: str, named: dict) -> None:
    """Note which columns the settings of a table meant, where that is missing. The same rows keep the version, and so
    the settings, that they were first stored with."""
    path = store.path / "data" / store.table_entry(table)["snapshot"] / "meta.json"
    meta = read_json(path)
    if "named" not in meta["options"].get(kind, {"named": 0}):
        meta["options"][kind]["named"] = named
        write_json(path, meta)


def empty_columns(store: Store, table: str) -> list[str]:
    """Columns without any value, by the names of today. A step may have filled one, and Python can do anything."""
    left = list(table_meta(store, table).get("empty", []))
    for step in store.table_entry(table)["steps"]:
        if step["op"] == "python":
            return []
        filled = core.changes(step)
        names = step["names"] if step["op"] == "rename" else {}
        left = [names.get(c, c) for c in left if c not in filled]
    return left


def repeated_names(store: Store, table: str, marked: str | None = None) -> dict[str, tuple[int, int]]:
    """Columns that say which thing a row is about, where a thing has several rows: (rows, different values).

    Without the use Id (`marked`) the name must say so, and the values must look like it. Either nearly all are
    different, so a repeat is a copy, or things have several rows, such as a video on each day. A few values, such as
    category_id, are labels."""
    lf = store_files.scan(view_path(store, table), exact=True)
    roles = store.table_entry(table)["roles"]
    names = [c for c in lf.collect_schema() if c == marked or (names_things(c) and c not in roles)]
    if not names:
        return {}
    counts = lf.select(
        *(pl.col(c).count().alias(f"{i}") for i, c in enumerate(names)),
        *(pl.col(c).drop_nulls().n_unique().alias(f"{i} different") for i, c in enumerate(names)),
    )
    seen = counts.collect(engine="streaming").row(0, named=True)
    found = {}
    for i, name in enumerate(names):
        rows, different = seen[f"{i}"], seen[f"{i} different"]
        copies, several = different >= 0.9 * rows, different >= 20
        if different < rows and (name == marked or copies or several):
            found[name] = (rows, different)
    return found


def person_of(store: Store, table: str, lf: pl.LazyFrame) -> str | None:
    """The column whose rows belong together: by its use, or the likeliest by its name and values."""
    roles, schema = store.table_entry(table)["roles"], lf.collect_schema()
    for wanted in ("group", "id"):
        for column in [c for c, r in roles.items() if r == wanted and c in schema]:
            count, different = (
                lf.select(pl.col(column).count(), pl.col(column).drop_nulls().n_unique().alias("u"))
                .collect(engine="streaming")
                .row(0)
            )
            if different < count:
                return column
    # Nearly all different means copies of rows, and copies are a finding of their own.
    several = {c: rows / k for c, (rows, k) in repeated_names(store, table).items() if k <= rows / 3}
    return max(several, key=several.get, default=None)


def left_out(store: Store, table: str, target: str | None = None) -> dict[str, str]:
    """Columns that are no input of a model unless somebody chooses them (role "feature"), and why: "names rows",
    when both the name and the number of values say so, "row number", "empty", or "same rows" when they were summarised from the rows that the target was summarised from."""
    roles = store.table_entry(table)["roles"]
    target = target or next((c for c, r in roles.items() if r == "target"), None)
    columns = [*table_types(store, table), *derived_columns(store, table)]
    now = names_now(store, table)
    labels = {
        now.get(c) for c, kind in store.table_entry(table)["types"].items() if kind in core.LABEL_TYPES
    }  # somebody said so
    meta = table_meta(store, table)
    few = few_values(store, table)
    out = {c: "names rows" for c in columns if names_rows(c) and c not in labels and c not in few}
    out |= dict.fromkeys(row_numbers(store, table), "row number")
    # A first column without a name holds the row numbers that a program wrote beside its table.
    if meta["types"].get("column 1") in core.WHOLE_TYPES:
        out[now["column 1"]] = "row number"
    out |= dict.fromkeys(empty_columns(store, table), "empty")
    # "Stack" writes which table a row came from. A file with new rows does not say that.
    source = meta["source"].get("made", {})
    out |= {now.get(c, c): "table name" for c, one in source.items() if one.get("how") == ["name"]}
    out |= dict.fromkeys(from_same_rows(store, table, target), "same rows")
    return {c: why for c, why in out.items() if c != target and c not in roles}


def from_same_rows(store: Store, table: str, target: str | None) -> list[str]:
    """The columns that "Combine tables" summarised from the rows that the target was summarised from. A count for
    each year holds what the count itself does."""
    from .combine import summarised_together

    meta, now = table_meta(store, table), names_now(store, table)
    if not (recipe := meta["options"].get("combine")):
        return []
    per = counted_over(store.table_entry(table))
    if per and per["target"] == target:
        target = per["count"]
    # The recipe gives its columns names of its own, which a table that was made again does not store.
    made = meta["source"].get("made", {})
    was = {n: made.get(c, {}).get("called", c) for c, n in now.items()}
    columns = [*table_types(store, table), *derived_columns(store, table)]
    together = summarised_together(recipe, was.get(target, target), [was.get(c, c) for c in columns])
    called = {b: a for a, b in was.items()}
    return [c for c in (called.get(c, c) for c in together) if c != target]


_NOT_YET = re.compile(
    r"(n|no|not|none|never|false|0|cens|alive|living|lost|ongoing|working|works|active|stays?|stayed|staying|still"
    r"|running|open|in use|in progress|current|currently|pending|remains|remaining|retained|event[- ]?free)"
    r"([^a-z]|$|ored)",
    re.IGNORECASE,
)


MOST_EVENTS = 20  # values of a column that says if something happened


def event_values(column: pl.Series) -> list[str]:
    """The values of a column that says if something happened. The last one is the likely "it happened", by its name."""
    values = sorted(column.drop_nulls().unique().cast(pl.String).to_list())
    return sorted(values, key=lambda v: not _NOT_YET.match(v))


def likely_event(values: list[str]) -> str | None:
    """Which of these values means that it happened. None: their names do not say, so somebody has to."""
    if len(values) < 2:
        return values[-1] if values else None
    known = [v for v in values if not _NOT_YET.match(v)]
    return known[0] if len(values) == 2 and len(known) == 1 else None


def open_values(values: list[str]) -> list[str]:
    """Those of these values whose names say that it is still going on."""
    return [v for v in values if _NOT_YET.match(v)]


def event_choices(store: Store, table: str, column: str) -> list[str]:
    """The values of a column that may say if something happened, with the likely "it happened" last."""
    lf, _ = scoped_scan(store, table)
    if column not in lf.collect_schema():
        raise PipelineError(f"No column named '{column}'.", "column_missing")
    values = event_values(lf.select(pl.col(column).unique()).collect().to_series())
    if len(values) > MOST_EVENTS:
        raise PipelineError(
            f"'{column}' has {len(values):,} different values. A column that says if something happened has a few, such "
            "as yes and no."
        )
    return values


NOT_KNOWN = "no longer known before the outcome"


def known_before(store: Store, table: str, target: str) -> list[str]:
    """Columns of which somebody said that they are known before the outcome."""
    said = store.table_entry(table).get("known_before", {})
    return said.get("columns", []) if said.get("target") == target else []


def set_known_before(
    store: Store,
    table: str,
    columns: list[str],
    revision: int | None = None,
    known: bool = True,
    by: str | None = None,
) -> dict:
    """Remember that these columns are known before the outcome, so that nobody is asked again. With `known` false
    that answer is taken back, and the question comes again."""
    target = next((c for c, r in store.table_entry(table)["roles"].items() if r == "target"), None)
    if target is None:
        raise PipelineError("Choose the target column first: the column you want to predict.", "no_target")
    _check_columns(columns, {**table_types(store, table), **dict.fromkeys(derived_columns(store, table), "")})
    before = known_before(store, table, target)
    now_ = list(dict.fromkeys([*before, *columns])) if known else [c for c in before if c not in columns]
    if now_ != before:
        store.update(
            lambda m: m["tables"][table].update(known_before={"target": target, "columns": now_}), revision
        )
        changed = [c for c in columns if (c in before) != known]
        who = {"by": by} if by else {}
        store.audit("known before the outcome" if known else NOT_KNOWN, table=table, columns=changed, **who)
    return {"known_before": now_}


def outdated(store: Store, table: str, seen: frozenset[str] = frozenset()) -> list[str]:
    """Tables this one was made from that changed or went away since, also further back."""
    source, known = table_meta(store, table)["source"], store.manifest()["tables"]
    made_from = {**source.get("inputs", {}), **source.get("made_from", {})}
    seen = seen | {table}
    return [
        n
        for n, was in made_from.items()
        if n not in known
        or fingerprint(store, n) != was
        or (n not in seen and bool(outdated(store, n, seen)))
    ]


def now_outdated(store: Store, changed: str) -> list[str]:
    """The tables that were made from this one, also over others, and do not have its new rows."""

    def reaches(table: str, seen: frozenset[str] = frozenset()) -> bool:
        source = table_meta(store, table)["source"]
        made_from = {**source.get("inputs", {}), **source.get("made_from", {})}
        known = store.manifest()["tables"]
        return changed in made_from or any(
            n in known and n not in seen and reaches(n, seen | {table}) for n in made_from
        )

    return [t for t in store.manifest()["tables"] if t != changed and reaches(t) and outdated(store, t)]


def outdated_note(store: Store, table: str) -> list[str]:
    changed = outdated(store, table)
    if not changed:
        return []
    return [
        f"'{table}' is out of date: {', '.join(changed)} changed after it was made. Make it again to use the new rows."
    ]


def fingerprint(store: Store, table: str) -> str:
    """Changes with the data, the types and the steps of a table."""
    entry = store.table_entry(table)
    return digest([entry["snapshot"], file_types(store, table), entry["steps"]])


def source_scan(store: Store, table: str) -> pl.LazyFrame:
    return source_rows(store, table_meta(store, table)["id"])


def source_rows(store: Store, snapshot: str) -> pl.LazyFrame:
    """The rows of a snapshot as they were imported. Refused when somebody changed the file since."""
    return store_files.scan_source(checked_source(store, snapshot), snapshot_meta(store, snapshot)["dialect"])


def checked_source(store: Store, snapshot: str) -> Path:
    """The file with the imported rows of a snapshot, for everything that reads it: another file in its place would
    give other rows without a word. A file is read for this once in each process."""
    file, meta = source_file(store, snapshot), snapshot_meta(store, snapshot)
    if is_damaged(file, meta):
        raise PipelineError(
            f"The project's copy of {_called(meta)} is damaged, or somebody changed it: its checksum is another one than "
            f"at the import. {_again(meta)}, then everything goes on as before.",
            "integrity",
        )
    return file


def _called(meta: dict) -> str:
    return "several files" if "files" in meta["source"] else meta["source"]["name"]


def _again(meta: dict) -> str:
    """How to get the rows of a table back."""
    source, known = meta["source"], meta["source"].keys()
    if "inputs" in known:
        return "Make it again in the same way"
    if "copied" in known:  # a copy never replaces a table
        return f"Make a copy of '{source['copied']['table']}' again, with the same fixes and another name"
    if "origins" in known and not known & {
        "prepared",
        "files",
    }:  # groups, unusual rows, a comparison, rows with outcomes
        return "Save this result again, under another name"
    return f"Import {'the same files' if 'files' in known else source['name']} again in the same way"


def is_damaged(file: Path, meta: dict) -> bool:
    """Whether the stored file is another one than at the import. Not known for files from before the app noted their
    checksum, except for a Parquet file that stays as it was given."""
    if given(meta) and file.suffix == ".parquet":
        return store_files.is_changed(file, meta["source"]["sha256"])
    if "checksum" not in meta:
        return False
    changed = store_files.is_changed if file.suffix == ".csv" else store_files.rows_changed
    return changed(file, meta["checksum"])


def source_file(store: Store, snapshot: str) -> Path:
    """Where the imported rows of a snapshot lie. To read them, use `checked_source`."""
    meta = snapshot_meta(store, snapshot)
    path = store.path / "data" / snapshot / meta["file"]
    path = store_files.find(path) or path  # the project may have moved to the other form since
    if not path.is_file():
        raise PipelineError(
            f"The rows of {_called(meta)} were deleted, for example to free up disk space. {_again(meta)} to get them "
            "back.",
            "deleted",
        )
    return path


def split_file(store: Store, split_id: str, part: str) -> Path:
    """The rows of a split: `dev` to learn from, or the locked `test`."""
    folder = store.path / "splits" / split_id
    path = store_files.find(folder / part)
    if not path and (folder / "split.json").is_file():
        split = read_json(folder / "split.json")
        source_file(store, split["snapshot"])  # says how to get everything back when the import is gone too
        raise PipelineError(
            "The rows of this split were deleted to free up disk space. To get them back, set test rows aside "
            f"again with the same settings: {split['settings']['strategy']}, seed {split['settings']['seed']}, "
            f"{split['settings']['folds']} folds.",
            "deleted",
        )
    return path or folder / f"{part}.parquet"


def rows_deleted(store: Store, run: dict) -> bool:
    """Whether rows behind a run were deleted to free disk space. Groups and unusual rows are read from the
    imported file, not from a split."""
    try:
        source_file(store, run["snapshot"])
        if run["split"] and run["task"] not in core.PATTERN_TASKS:
            split_file(store, run["split"], "dev")
        return False
    except PipelineError:
        return True


def _places_kept(
    lf: pl.LazyFrame, column: str, dtype: pl.DataType, ways: list[str], known: str | None
) -> str:
    """The exact decimal with the fewest places, two or more, that leaves out the fewest values. Of several that leave out
    as few, the one that is written like the type it has now, and then the decimal point: with a decimal comma, 1.125
    would be 1125."""
    now = core.REGISTER[known].written if known else ""
    by_way = sorted(ways, key=lambda w: core.REGISTER[w].written != now)
    tries = [f"{way.rpartition('_')[0]}_{n}" for way in by_way for n in core.PLACES if n > 1]
    fits = lf.select(core.cast_expr(column, t, dtype).count().alias(t) for t in tries).collect(
        engine="streaming"
    )
    return max(tries, key=lambda t: fits[t].item())  # the first of several that are alike


def ways_written(store: Store, table: str, column: str, kind: str, places: bool = False) -> dict:
    """See `ways_in`, for a column of a table."""
    known, now = table_types(store, table), names_now(store, table)
    _check_columns([column], known)
    if kind not in core.TYPES:
        raise PipelineError(f"Unknown type '{kind}'. Use one of: {core.names_of_types()}.")
    source = next(c for c, n in now.items() if n == column)
    return ways_in(source_scan(store, table), source, kind, places, known[column])


def ways_in(lf: pl.LazyFrame, source: str, kind: str, places: bool = False, known: str | None = None) -> dict:
    """How well the values of a column fit each way of writing a type, such as day first or month first. `best` leaves
    out the fewest values. `open` says that another way fits as well and reads some values differently, as 01/02/2024.
    With `places`, an exact decimal gets as many places as the values need. `known` is the type it has now."""
    ways = core.ways_of(kind)
    if len(ways) == 1:
        return {"best": ways[0], "ways": [], "open": False}
    dtype = lf.collect_schema()[source]
    if places and kind in core.EXACT_TYPES:
        kind = _places_kept(lf, source, dtype, ways, known)
        ways = core.ways_of(kind)
    read = lf.select(core.cast_expr(source, way, dtype).alias(way) for way in ways)
    pairs = list(itertools.combinations(ways, 2))
    counts = (
        read.select(
            *(pl.col(way).count() for way in ways),
            *((pl.col(a) != pl.col(b)).sum().alias(f"{a}|{b}") for a, b in pairs),
        )
        .collect(engine="streaming")
        .row(0, named=True)
    )
    most = max(counts[way] for way in ways)
    alike = [way for way in ways if counts[way] == most]
    best = next((way for way in (kind, known) if way in alike), alike[0])
    return {
        "best": best,
        "ways": [{"type": way, "fits": counts[way]} for way in ways],
        "open": any(counts[f"{a}|{b}"] > 0 for a, b in pairs if a in alike and b in alike),
    }


def _skipped_hour(store: Store, table: str, column: str, kind: str, failed: dict) -> str | None:
    """In words, when all that keeps times from a zone is the hour that its clocks leave out in spring."""
    if not (zone := core.zone_of(kind)):
        return None
    if core.cast_failures(source_scan(store, table), {column: "datetime"}, 1):
        return None
    first, many = failed["examples"][0], failed["count"]
    which = f"row {first['row']:,}" + (f" and {many - 1:,} more" if many > 1 else "")
    return (
        f"{names_now(store, table)[column]}: the clocks in {zone} skipped the hour of {which}, when summer time began, so "
        f"{'these times' if many > 1 else 'this time'} did not exist there. The clock may have been in another zone"
    )


def set_types(
    store: Store, table: str, types: dict[str, str], *, accept_blanks: bool = False, revision=None
) -> dict:
    """Change column types. Values that do not fit are listed, and refused unless `accept_blanks`."""
    known, now = table_types(store, table), names_now(store, table)
    _check_columns(types, known)
    in_file = {n: c for c, n in now.items()}
    asked = {in_file[c]: t for c, t in types.items()}
    failures = {now[c]: f for c, f in core.cast_failures(source_scan(store, table), asked).items()}
    if failures and not accept_blanks:
        details = [
            {"column": c, "row": e["row"], "value": e["value"], "count": f["count"]}
            for c, f in failures.items()
            for e in f["examples"]
        ]
        summary = "; ".join(
            _skipped_hour(store, table, in_file[c], types[c], f)
            or f"{c}: {f['count']:,} value{'s are' if f['count'] != 1 else ' is'} not {core.TYPES[types[c]]}"
            for c, f in failures.items()
        )
        raise PipelineError(
            f"{summary}. Fix the file, choose another type, or accept them as blanks.",
            "type_mismatch",
            details,
        )
    doubled = came_twice(source_scan(store, table), asked)

    def change(manifest: dict) -> None:
        entry = manifest["tables"][table]
        entry["types"].update(asked)
        twice = {c: n for c, n in entry.pop("came_twice", {}).items() if c not in asked} | doubled
        if twice:
            entry["came_twice"] = twice

    store.update(change, revision)
    return failures


def came_twice(lf: pl.LazyFrame, types: dict[str, str]) -> dict[str, int]:
    """How many times of each column lie in the hour that came twice in autumn, where the file does not say which."""
    zones, schema = {c: z for c, t in types.items() if (z := core.zone_of(t))}, lf.collect_schema()
    if not zones:
        return {}
    ask = lf.select(core.came_twice(c, z, schema[c]).sum().alias(c) for c, z in zones.items())
    return {c: n for c, n in ask.collect(engine="streaming").row(0, named=True).items() if n}


def hour_twice(store: Store, table: str) -> dict[str, int]:
    """`came_twice` as it was found when the types were chosen, by the names of today."""
    now = names_now(store, table)
    return {now[c]: n for c, n in store.table_entry(table).get("came_twice", {}).items() if c in now}


def said_twice(column: str, count: int) -> str:
    return (
        f"{column}: {count:,} time{'s lie' if count > 1 else ' lies'} in the hour that came twice, when summer time ended. The "
        f"file does not say which one it was, so {'they count' if count > 1 else 'it counts'} as the first, still in summer time."
    )


def set_roles(store: Store, table: str, roles: dict[str, str | None], revision=None) -> None:
    """Give columns a role; None takes it away. Only one target, event, id, group, time and weight column; the target is never a feature."""
    columns = {**table_types(store, table), **dict.fromkeys(derived_columns(store, table), "")}
    _check_columns(roles, columns)
    forecast = store.manifest()["task"] == "forecasting"
    for role in filter(None, roles.values()):
        if role in KNOWN_WHEN and not forecast:
            raise PipelineError(
                f"The use '{role}' says when a value is known, which only a forecast needs. Use 'feature' instead."
            )
        if role not in ROLES + KNOWN_WHEN:
            allowed = ROLES + (KNOWN_WHEN if forecast else ())
            meant = {"know_ahead": "ahead", "known_ahead": "ahead", "label": "target", "input": "feature"}
            near = difflib.get_close_matches(meant.get(str(role), str(role)), allowed, 1)
            hint = f" Did you mean '{near[0]}'?" if near else ""
            raise PipelineError(f"Unknown role '{role}'.{hint} Use one of: {', '.join(allowed)}.")

    if now := counted_over(store.table_entry(table)):
        chosen = [c for c, r in roles.items() if r == "weight"]
        stays = roles.get(now["target"], "target") == "target" and not (
            {c for c, r in roles.items() if r == "target"} - {now["target"]}
        )
        by = next(c for c, r in store.table_entry(table)["roles"].items() if r == "weight")
        other = [c for c in chosen if c not in (by, now["over"])]
        lost = roles.get(by, "weight") != "weight" or (by != now["over"] and now["over"] in chosen)
        lost = lost or roles.get(now.get("weight"), "ignore") not in ("ignore", "weight")
        if stays and len(chosen) < 2 and (other or (lost and "weight" in now)):
            set_counted_over(store, table, now["over"], revision, weight=other[0] if other else None)
            parts = {by, now["over"], *chosen}
            if rest := {c: r for c, r in roles.items() if c not in parts}:
                set_roles(store, table, rest)
            return
        if stays and lost:
            raise PipelineError(
                f"{now['count']} is counted over {now['over']}, so each row counts by {now['over']}. To change that, say "
                "first that every row covers the same, beside the column to predict (counted_over).",
                "usage",
            )

    unsure: list[str] = []  # who leaves a column out no longer says that it is known before the outcome

    def change(manifest: dict) -> None:
        said = manifest["tables"][table].get("known_before", {}).get("columns", [])
        unsure[:] = [c for c in said if roles.get(c) == "ignore"]
        if unsure:
            manifest["tables"][table]["known_before"]["columns"] = [c for c in said if c not in unsure]
        current = manifest["tables"][table]["roles"]
        for role in ("target", "event", "id", "group", "time", "weight"):
            chosen = [c for c, r in roles.items() if r == role]
            if len(chosen) > 1:
                raise PipelineError(f"Only one column can be the {role}. You chose {', '.join(chosen)}.")
            if chosen:
                for column in [c for c, r in current.items() if r == role]:
                    del current[column]
        current.update(roles)
        for column in [c for c, r in current.items() if not r]:
            del current[column]
        if "weight" in current.values() or "group" not in current.values():  # one way to weigh rows at a time
            manifest["tables"][table].pop("once", None)
        steps = manifest["tables"][table]["steps"]
        check_steps(steps, current, manifest["task"], kept=steps)

    store.update(change, revision)
    if unsure:
        store.audit(NOT_KNOWN, table=table, columns=unsure)


def counts_once(store: Store, table: str) -> str | None:
    """The column whose IDs each count once in models of this table, however many rows they have."""
    entry = store.table_entry(table)
    return next((c for c, r in entry["roles"].items() if r == "group"), None) if entry.get("once") else None


def set_counts_once(store: Store, table: str, on: bool = True, revision: int | None = None) -> dict:
    """Let each ID count once: a row weighs 1 divided by the rows of its ID. Takes the place of a weight column."""
    roles = store.table_entry(table)["roles"]
    if on and (now := counted_over(store.table_entry(table))):
        raise PipelineError(
            f"{now['count']} is counted over {now['over']}, so each row counts by {now['over']}, and an ID cannot also "
            "count once. Say first that every row covers the same, beside the column to predict (counted_over).",
            "usage",
        )
    if on and "group" not in roles.values():
        raise PipelineError(
            "Give the column with the IDs the use Group first. Then each of them can count once.", "usage"
        )

    def change(manifest: dict) -> None:
        entry = manifest["tables"][table]
        entry.pop("once", None)
        if on:
            entry["once"] = True
            entry["roles"] = {c: "ignore" if r == "weight" else r for c, r in entry["roles"].items()}

    if bool(store.table_entry(table).get("once")) != on:
        store.update(change, revision)
        store.audit("each ID counts once" if on else "each row counts the same", table=table)
    return {"once": counts_once(store, table)}


def _per_one(target: str, over: str) -> dict:
    """The step that makes a count comparable. Where the time or size is blank or 0, nothing can be said."""
    named = lambda c: c if c.isidentifier() and c not in {*core.FUNCTIONS, "col"} else f"col({json.dumps(c)})"  # noqa: E731
    formula = f"if_else({named(over)} > 0, {named(target)} / {named(over)}, None)"
    name = f"{target} per {over}"
    return {"op": "derive", "name": name, "formula": formula, "counts": target, "per": over}


def _weight_times(weight: str, over: str) -> dict:
    """The step for a row that already had a weight: it counts by both."""
    named = lambda c: f"col({json.dumps(c)})"  # noqa: E731
    name = f"{weight} times {over}"
    formula = f"{named(weight)} * {named(over)}"
    return {"op": "derive", "name": name, "formula": formula, "weighs": weight, "by": over}


def counted_over(entry: dict) -> dict | None:
    """What a count is divided by, if somebody chose that: {count, over, target}, and `weight` when the rows also count
    by a column of their own. Read from the uses and the steps, so it is no longer true once one of them changed."""
    uses = {r: c for c, r in entry["roles"].items()}
    both = next((s for s in entry["steps"] if s.get("weighs") and s["name"] == uses.get("weight")), None)
    for step in entry["steps"]:
        if step.get("per") and step["name"] == uses.get("target"):
            found = {"count": step["counts"], "over": step["per"], "target": step["name"]}
            if step["per"] == uses.get("weight"):
                return found
            if both and both["by"] == step["per"]:
                return found | {"weight": both["weighs"]}
    return None


AS_NOW = "as now"


def set_counted_over(
    store: Store, table: str, over: str | None, revision: int | None = None, weight: str | None = AS_NOW
) -> dict:
    """Predict a count for each one of `over`, such as visits per day where every row covers other days. The row counts
    as much as it covers, which is the same as learning the count itself with that time or size held in (an offset, or
    exposure). None goes back to the count. A column that says already how much each row counts, such as a survey weight,
    goes on counting: both are multiplied. `weight` names another one, or None for no other."""
    entry = store.table_entry(table)
    now, uses = counted_over(entry), {r: c for c, r in entry["roles"].items()}
    before_it = now.get("weight") if now else uses.get("weight")
    weight = before_it if weight == AS_NOW else weight
    weight = None if weight == over else weight
    if (now or {}).get("over") == over and (over is None or weight == before_it):
        return {"counted_over": now}
    if over is not None and counts_once(store, table):
        raise PipelineError(
            f"Each {counts_once(store, table)} counts once here, and rows cannot also count by {over}. Take that back "
            "first.",
            "usage",
        )
    count = now["count"] if now else next((c for c, r in entry["roles"].items() if r == "target"), None)
    if over is not None:
        if store.manifest()["task"] != "regression":
            raise PipelineError(
                "Only a number that is predicted can be counted over a time or size.", "usage"
            )
        if count is None:
            raise PipelineError("Choose the column to predict first.", "usage")
        types = types_after(entry["steps"], table_types(store, table))
        for one in filter(None, (over, weight)):
            if one == count or not all(types.get(c, "number") in core.NUMERIC_TYPES for c in (one, count)):
                raise PipelineError(
                    f"{one} and {count} have to be two different columns with numbers.", "usage"
                )
    # A step must not read the target, so for a moment the table has none.
    before = dict(entry["roles"])
    try:
        if now:  # back to the count first
            gone = {now["target"], uses["weight"]} - {now["over"]}
            free = {c: None for c in (*gone, now["over"], count, now.get("weight")) if c}
            set_roles(store, table, free, revision)
            set_steps(store, table, [s for s in entry["steps"] if s.get("name") not in gone])
        if over is None:
            set_roles(store, table, {count: "target", **({weight: "weight"} if weight else {})})
        else:
            steps, apart = [_per_one(count, over)], {}
            if weight:
                steps.append(_weight_times(weight, over))
                apart = {over: "ignore", weight: "ignore"}
            set_roles(store, table, {count: "ignore"}, None if now else revision)
            set_steps(store, table, [*store.table_entry(table)["steps"], *steps])
            much = steps[1]["name"] if weight else over
            set_roles(store, table, {steps[0]["name"]: "target", much: "weight", **apart})
    except PipelineError:
        store.update(lambda m: m["tables"][table].update(roles=before, steps=entry["steps"]))
        raise
    store.audit("counted over" if over else "counted as it is", table=table, count=count, over=over)
    return {"counted_over": counted_over(store.table_entry(table))}


def was_checked(store: Store, table: str) -> bool:
    """Is this the table of a checked list, or a copy of one? Then models learn without its weights unless asked."""
    known, seen = store.manifest()["tables"], set()
    while table in known and table not in seen:
        seen.add(table)
        source = table_meta(store, table)["source"]
        if "judged" in source:
            return True
        table = (source.get("copied") or {}).get("table")
    return False


def rows_per_id(store: Store, table: str) -> dict | None:
    """How unevenly the rows are spread over the IDs of the group column. `uneven`: a few IDs have so many rows that
    all together tell about as much as less than half of them would with equal numbers."""
    group = next((c for c, r in store.table_entry(table)["roles"].items() if r == "group"), None)
    if group is None:
        return None
    lf = store_files.scan(view_path(store, table)).select(group).drop_nulls()
    counts = lf.group_by(group).len("__rows").select(pl.col("__rows").cast(pl.Float64)).collect()["__rows"]
    if not len(counts):
        return None
    like = float(counts.sum() ** 2 / (counts**2).sum())
    return {
        "column": group,
        "ids": len(counts),
        "rows": int(counts.sum()),
        "usual": int(counts.median()),
        "most": int(counts.max()),
        "uneven": like < len(counts) / 2,
    }


def _as_it_was(manifest: dict, table: str, entry: dict, said: str = "") -> dict:
    """The table in a manifest that is about to change. Work on many rows takes seconds, and what somebody saved in the
    meantime must not be lost."""
    now = manifest["tables"].get(table)
    if now is None or any(now[k] != entry[k] for k in ("snapshot", "types", "steps")):
        said = said or f"'{table}'"
        raise PipelineError(
            f"{said} was changed at the same moment. Look at it again and repeat this.", "stale"
        )
    return now


def set_steps(store: Store, table: str, steps: list[dict], revision=None) -> list[dict]:
    """Replace the table steps after proving that they run. Returns row counts before and after each."""
    from . import counted

    entry, columns = store.table_entry(table), table_meta(store, table)["columns"]
    steps = [{k: v for k, v in step.items() if v is not None} for step in steps]  # TOML has no empty value
    steps = renames.settled(entry["steps"], steps, columns)
    follows = renames.follow(entry, steps, columns)
    now = {**entry, **follows}
    check_steps(steps, now["roles"], store.manifest()["task"], kept=entry["steps"])
    _check_left_out(steps, now["roles"], columns, now.get("rules", []))
    steps = _new_replaces(store, table, steps, entry["steps"])
    _check_new_formulas(store, table, steps, entry["steps"])
    check_cells(store, table, steps, entry["steps"])
    check_merges(store, table, steps, entry["steps"])
    path, before = _view(store, table, steps), step_log(store, table)
    log = read_json(path.with_suffix(".json"))
    for number, (step, done) in enumerate(zip(steps, log, strict=True), 1):
        if done.get("absent") and step not in entry["steps"]:
            raise PipelineError(
                f"Step {number}: No column named {', '.join(done['absent'])}.", "column_missing"
            )
        if done.get("not_done") and step not in entry["steps"]:  # a row that nobody may see has the same name
            raise PipelineError(
                f"Step {number}: {step['id']} = {step['is']} does not name one row alone. Choose a column that names "
                "each row.",
                "twice",
            )

    # Read again under the lock: a use that was given meanwhile follows too.
    def change(manifest: dict) -> None:
        changed = _as_it_was(manifest, table, entry)
        counted.renamed(
            manifest, core.names_after(changed["steps"], columns), core.names_after(steps, columns)
        )
        matches.follow(manifest, table, renames.changed(changed["steps"], steps, columns))
        changed.update(renames.follow(changed, steps, columns), steps=steps)

    store.update(change, revision)
    renames.charts_follow(store, table, entry["steps"], steps, columns)
    _audit_steps(store, table, entry["steps"], steps, before, log)
    return log


def _check_new_formulas(store: Store, table: str, steps: list[dict], kept: list[dict]) -> None:
    """Refuse a new formula that adds what does not go together. Those that are saved stay as they are."""
    rules = [s.get("formula") if s.get("op") in ("derive", "filter") else s.get("only_where") for s in steps]
    new = [i for i, s in enumerate(steps) if s not in kept and rules[i]]
    if not new:
        return
    rows = _typed_rows(store, table, table_meta(store, table)["types"]).head(200).collect()
    for number, step in enumerate(steps[: new[-1] + 1], 1):
        try:
            if number - 1 in new:
                core.check_kinds(rules[number - 1], rows.schema)
                core.check_written(rules[number - 1], rows)
        except PipelineError as error:
            raise PipelineError(f"Step {number}: {error}", error.code, error.details) from error
        if step.get("op") == "python":
            return  # it may not run before the person agreed to it
        try:
            if step.get("op") != "filter":  # only the types count here, not the rows
                rows = core.apply_steps(rows, [step])[0]
        except PipelineError:
            return  # the whole table says it with the right number


SLOWEST = 5.0  # seconds that a pattern may need for the first rows


def keeps_type(step: dict, schema: pl.Schema) -> dict:
    """A `replace` step that says what becomes of a column of numbers, dates or yes and no: it stays what it is, unless
    the step says otherwise. Steps from before there was a choice made text of it."""
    if step.get("op") != "replace" or step.get("type") or step.get("saved"):
        return step
    named = step.get("columns") or [step.get("column")]
    return {**step, "type": "keep"} if any(schema.get(c, pl.String) != pl.String for c in named) else step


NOT_DONE = {  # why a step that corrects one value changes nothing
    "absent": "no row has {id} = {is}",
    "twice": "{id} = {is} stands in more than one row",
    "changed": "{column} holds another value there than the one that was corrected",
}


def not_done(step: dict, why: str) -> str:
    """The reason in words, for whoever may see the values of the step."""
    return NOT_DONE[why].format(**step)


def check_merges(store: Store, table: str, steps: list[dict], saved: list[dict]) -> None:
    """Refuse a new fix in which a value of a locked test row could be seen: taken over by another row, or higher than
    those of a row that then goes."""
    new = [s for s in steps if s not in saved and (s.get("take") or s.get("keep") in ("highest", "lowest"))]
    if not new or not lock_of(store, table):
        return
    raise PipelineError(
        "Test rows are set aside, and a row could take values from one of them. Merge the rows first, then set test "
        "rows aside again."
        if any(s.get("take") for s in new)
        else f"Test rows are set aside, and which row has the {new[0]['keep']} {new[0].get('by')} depends on them too. "
        "Remove the repeated rows first, then set test rows aside again.",
        "locked",
    )


def check_cells(store: Store, table: str, steps: list[dict], kept: list[dict]) -> None:
    """Refuse a new correction that finds no row, several, or another value there. Locked test rows cannot be corrected,
    and nothing says that a row is one of them. Blanks and fills are refused a time of day in a column of usual numbers."""
    for at, step in enumerate(steps):
        if step in kept:
            continue
        if step.get("op") in ("fill", "blank"):
            wanted = [step.get("value"), *(step.get("values") or []), step.get("below"), step.get("above")]
            try:
                _check_clocks(
                    dict.fromkeys(core.changes(step), wanted), _types_before(store, table, steps[:at])
                )
            except PipelineError as error:
                raise PipelineError(f"Step {at + 1}: {error}", error.code, error.details) from error
        if step.get("op") != "cell":
            continue
        rows = rows_at(store, table, at, steps)[0]
        if absent := [c for c in (step["id"], step["column"]) if c not in rows.collect_schema()]:
            raise PipelineError(f"Step {at + 1}: No column named {', '.join(absent)}.", "column_missing")
        types = _types_before(store, table, steps[:at])
        try:
            here = rows.select({step["id"], step["column"]}).collect()
            _check_clocks({step["id"]: [step["is"]], step["column"]: [step.get("old")]}, types)
            why = core.cell_at(here, step)[1]
            check_fits([step.get("new")], step["column"], here.schema[step["column"]], types)
        except PipelineError as error:
            raise PipelineError(f"Step {at + 1}: {error}", error.code, error.details) from error
        if why:
            said = {
                "absent": f"no row that you can see has {step['id']} = {step['is']}.",
                "twice": f"{step['id']} = {step['is']} stands in more than one row. Choose a column that names each row.",
                "changed": f"{step['column']} holds another value there now. Look at the row again.",
            }[why]
            raise PipelineError(f"Step {at + 1}: {said}", why)


def _types_before(store: Store, table: str, steps: list[dict]) -> dict[str, str]:
    """The types of the imported columns, under their names after these steps."""
    types = file_types(store, table)
    return {now: types[c] for c, now in core.names_after(steps, types).items()}


def _check_clocks(values: dict[str, list], types: dict[str, str]) -> None:
    """Steps see a time of day in hours, so 9:30 would become 9.5 in a column of usual numbers."""
    for column, some in values.items():
        kind = types.get(column)
        wrong = next((v for v in some if core.is_clock(v)), None)
        if wrong is not None and kind in core.NUMERIC_TYPES - core.CLOCK_TYPES:
            raise PipelineError(f"'{wrong}' does not fit in '{column}', which holds numbers.", "type_changes")


def check_fits(values: list, column: str, dtype: pl.DataType, types: dict[str, str]) -> None:
    """Refuse a new value that would cost a whole column its exact type, such as 0.255 among amounts with two places."""
    _check_clocks({column: values}, types)
    kind = types.get(column)
    values = [v for v in values if v not in (None, "")]
    if not values or kind not in core.REGISTER:
        return
    if dtype.is_temporal() and core.zone_of(kind):
        what = "a time that the clocks in its zone never showed"
    elif dtype.is_float() and kind in core.CLOCK_TYPES:
        what = "no time of day, such as 16:55"
    elif dtype.is_float() and kind in core.EXACT_TYPES:
        what = f"not an exact decimal with {core.REGISTER[kind].polars.scale} places and at most 15 digits"
    else:
        return
    for value in values:
        one = pl.select(core._exactly(value, dtype, column).cast(dtype).alias(column))
        if core.as_kept(one, {column: kind}).schema[column] != core.REGISTER[kind].polars:
            raise PipelineError(
                f"'{value}' does not fit in '{column}': it is {what}. Choose another type for the column first.",
                "type_changes",
            )


def check_replaced(step: dict, schema: pl.Schema, types: dict[str, str]) -> None:
    """`check_fits` for a `replace` step whose columns stay what they are. `schema` is that of rows to calculate with."""
    becomes = step.get("type")
    if step["op"] != "replace" or step.get("match", "whole") != "whole" or step.get("alone") or not becomes:
        return
    core.check_replace(step)
    for column in step.get("columns") or [step.get("column")]:
        if schema.get(column, pl.String) == pl.String:
            continue
        if becomes == "text":
            if types.get(column) in core.CLOCK_TYPES:
                raise PipelineError(
                    f"A step sees '{column}' in hours, so 08:30 would become the text 8.5. Choose the type text for the "
                    "column first.",
                    "type_changes",
                )
            continue
        _check_clocks({column: [*step["values"], *step["values"].values()]}, types)
        if becomes == "keep":
            check_fits([*step["values"].values()], column, schema[column], types)


def _new_replaces(store: Store, table: str, steps: list[dict], kept: list[dict]) -> list[dict]:
    """New `replace` steps with what their columns become, and without a pattern that takes too long."""
    new = [i for i, s in enumerate(steps) if s not in kept and s.get("op") == "replace"]
    if not new:
        return steps
    rows, out = _typed_rows(store, table, file_types(store, table)).head(10_000).collect(), [*steps]
    for i, step in enumerate(steps[: new[-1] + 1]):
        if step.get("op") == "python":
            break  # it may not run before the person agreed to it
        if i in new:
            out[i] = step = keeps_type(step, rows.schema)
            check_replaced(step, rows.schema, _types_before(store, table, steps[:i]))
        if step.get("op") in core.ROW_REMOVING:
            continue  # only the types count here, not the rows
        began = time.monotonic()
        try:
            rows = core.apply_steps(rows, [step])[0]
        except PipelineError:
            break  # the whole table says it with the right number
        if i in new and step.get("match") == "pattern" and time.monotonic() - began > SLOWEST:
            raise PipelineError(
                f"Step {i + 1}: this pattern takes too long, more than {SLOWEST:g} seconds for {rows.height:,} rows. "
                "Write a simpler one.",
                "pattern",
            )
    return out


def _audit_steps(store: Store, table: str, old: list, new: list, before: list | None, after: list) -> None:
    """Note which cleaning steps came and went, and what that did to the number of rows."""
    if old == new:
        return
    rows = table_meta(store, table)["rows"]
    was = None if before is None else before[-1]["after"] if before else rows
    detail = {"rows_before": was, "rows_after": after[-1]["after"] if after else rows}
    added, undone = [s for s in new if s not in old], [s for s in old if s not in new]
    if added:
        more = {"undone": [step_kind(s) for s in undone]} if undone else {}
        store.audit("cleaning changed", table=table, steps=[step_kind(s) for s in added], **more, **detail)
    else:
        event = "cleaning undone" if undone else "order of cleaning changed"
        store.audit(event, table=table, steps=[step_kind(s) for s in undone or new], **detail)


def step_kind(step: dict) -> str:
    """What a step does and to which columns. Never a value from the data: the log is not cleaned afterwards."""
    columns, op = ", ".join(sorted(core.step_columns(step) or ())), step["op"]
    return {
        "derive": lambda: f"new column {step['name']}" + (f" from {columns}" if columns else ""),
        "filter": lambda: f"keep rows by a rule on {columns}",
        "replace": lambda: f"replace values in {columns}",
        "fill": lambda: (
            f"fill blanks in {', '.join(sorted(step['columns']))}"
            + (f" ({step['how']})" if step.get("how") else "")
        ),
        "blank": lambda: f"make values blank in {columns}",
        "tidy": lambda: f"tidy the text in {columns}",
        "letters": lambda: f"repair broken letters in {columns}",
        "drop_missing": lambda: f"remove rows with a blank in {columns}",
        "rename": lambda: "rename " + ", ".join(f"{a} to {b}" for a, b in step["names"].items()),
        "dedupe": lambda: (
            "remove repeated rows"
            + (f" (same {', '.join(sorted(step['columns']))})" if step.get("columns") else "")
            + (f", keep {step['keep']}" if step.get("keep", "first") != "first" else "")
            + (f" {step['by']}" if step.get("by") else "")
            + (", take values of the others" if step.get("take") else "")
        ),
        "columns": lambda: (
            f"leave out {', '.join(sorted(step['leave_out']))}"
            if step.get("leave_out")
            else "order the columns"
        ),
        "cell": lambda: f"correct one value in {step['column']}, found by {step['id']}",
        "python": lambda: f"run {step['function']}() from steps.py",
    }[op]()


def steps_meant(store: Store, table: Any, steps: Any) -> Any:
    """The steps with those of now in place of `{"step": 2}`. An assistant does not see every value in them, so it names
    those that stay by their number."""
    if table not in store.manifest()["tables"] or not isinstance(steps, list):
        return steps
    from .words import plural

    now_, out = store.table_entry(table)["steps"], []
    for step in steps:
        number = step.get("step") if isinstance(step, dict) and "op" not in step else None
        if number is not None:
            if not isinstance(number, int) or not 1 <= number <= len(now_):
                raise PipelineError(
                    f"There is no step {number}. {table} has {plural(len(now_), 'step')}.", "usage"
                )
            step = now_[number - 1]
        out.append(step)
    return out


def step_log(store: Store, table: str) -> list[dict] | None:
    """Row counts before and after each step, or None when the steps have not run on these rows yet."""
    steps = store.table_entry(table)["steps"]
    if not steps:
        return []
    path = view_file(store, table, steps).with_suffix(".json")
    return json.loads(read_kept(path)) if path.is_file() else None


def save_copy(
    store: Store, table: str, name: str, restore: bool = False, progress: Progress = silent
) -> dict:
    """Keep a table as it is now under a new name. The steps become part of its rows, so later changes to
    either table do not touch the other. With `restore`, the first table goes back to how it was imported.

    The copy holds every row. Those that a split of the first table has set aside as test rows are locked in the copy
    too."""
    entry = store.table_entry(table)
    name = check_name(name, "table name")
    if name in store.manifest()["tables"]:
        raise PipelineError(f"There is already a table named '{name}'. Choose another name.", "exists")
    made = _copy_rows(store, store, table, name, progress)
    if entry.get("prep"):
        kept = {k: entry[k] for k in ("prep", "prep_from") if k in entry}
        store.update(lambda m: m["tables"][name].update(kept))
    if restore:
        before = step_log(store, table)
        columns = table_meta(store, table)["columns"]

        def back(manifest: dict) -> None:
            now = _as_it_was(
                manifest,
                table,
                entry,
                f"The copy '{name}' was made. But '{table}' keeps its changes, because it",
            )
            matches.follow(manifest, table, renames.changed(now["steps"], [], columns))
            _restore(now, columns)

        store.update(back)
        _audit_steps(store, table, entry["steps"], [], before, [])
    return {"table": name, "rows": made["rows"], "columns": len(made["columns"]), "restored": restore}


def _copy_rows(store: Store, seen: Store, table: str, name: str, progress: Progress, **fits) -> dict:
    """Write the rows of a table with its fixes as the table `name`. `seen` is the project as the copy sees it."""
    entry, source = seen.table_entry(table), table_meta(seen, table)["source"]
    progress("Applying the fixes")
    view, types = view_path(seen, table), table_types(seen, table)
    columns = [c for c in store_files.scan(view).collect_schema() if c != ROW]

    def fetch(work: Path) -> tuple[Path, dict]:
        progress("Writing the new table")
        file = store_files.write(store, store_files.scan(view, exact=True).drop(ROW), work / "source")
        meta = new_meta(f"copy of {table}", store_files.rows_sha256(file), file.stat().st_size, {}, [])
        meta["source"]["copied"] = {"table": table, "steps": entry["steps"], "types": entry["types"]}
        meta["source"]["origins"] = origins(table_meta(seen, table))
        if made_up := {c: how for c, how in guessed(seen, table, steps=True).items() if c in columns}:
            meta["source"]["guessed"] = made_up
        if "without" in source:
            meta["source"]["without"] = source["without"]
        if found := {c: made for c, made in source.get("found", {}).items() if c in columns}:
            meta["source"]["found"] = found
        return file, meta

    # Labels stay labels, also when they are written as numbers, and a length of time keeps its unit. The file knows all
    # other types.
    own = core.WORD_TYPES | core.YES_NO_TYPES | {*core.LENGTHS}
    labels = {c: t for c, t in types.items() if t in own and c in columns}
    defaults = {"types": labels, "roles": {c: r for c, r in entry["roles"].items() if c in columns}}
    defaults["codes"], defaults["titles"] = entry.get("codes", {}), entry.get("titles", {})
    defaults["measures"] = entry.get("measures", {})
    return add_table(store, name, fetch, options={}, defaults=defaults, progress=progress, **fits)


def copy_again(store: Store, name: str, progress: Progress = silent, **fits) -> dict:
    """Make a copy again from the rows that its table has today, with the fixes that it had when it was copied."""
    made = table_meta(store, name)["source"]["copied"]
    table = made["table"]
    was = store.table_entry(table)
    seen = _As(store, table, {**was, "steps": made["steps"], "types": made.get("types", was["types"])})
    return _copy_rows(store, seen, table, name, progress, **fits)


class _As(Store):
    """The project with other settings for one table. It is only read."""

    def __init__(self, store: Store, table: str, entry: dict):
        self._manifest = store.manifest()
        super().__init__(store.path)
        self._manifest["tables"][table] = entry

    def _shared(self) -> dict:
        return self._manifest


def _restore(entry: dict, columns: list[str]) -> None:
    """Take away changed types and steps, and what was set for columns that only the steps made."""
    entry |= {**renames.follow(entry, [], columns), "types": {}, "steps": []}
    entry["roles"] = {c: r for c, r in entry["roles"].items() if c in columns}
    if "columns" in entry.get("prep", {}):
        left = {c: s for c, s in entry["prep"]["columns"].items() if c in columns}
        if len(left) < len(entry["prep"]["columns"]) and "prep_from" in entry:
            entry["prep_from"] = {**entry["prep_from"], "changed": True}
        entry["prep"]["columns"] = left
    if "stands_for" in entry:
        entry["stands_for"] = {c: a for c, a in entry["stands_for"].items() if c in columns}
    codes, measures = entry.pop("codes", {}), entry.pop("measures", {})
    if titles := {c: t for c, t in entry.pop("titles", {}).items() if c in columns}:
        entry["titles"] = titles
    if names := {c: n for c, n in codes.items() if c in columns}:
        entry["codes"] = names
    entry |= _measures_kept(measures, columns)


EXCEL_ROWS, EXCEL_COLUMNS, EXCEL_TEXT = 1_048_576, 16_384, 32_767  # what one sheet and one cell can hold
EXCEL_DIGITS = 999_999_999_999_999  # Excel keeps 15 digits of a number and makes the others 0


def _excel_text(lf: pl.LazyFrame, schema: pl.Schema) -> dict[str, str]:
    """Columns that a sheet can only hold as text, and why."""
    whole = [c for c, t in schema.items() if t.is_integer()]
    dates = [c for c, t in schema.items() if t == pl.Date or isinstance(t, pl.Datetime)]
    checks = [pl.col(c).cast(pl.Int128).abs().max().gt(EXCEL_DIGITS).alias(c) for c in whole]
    exact = [c for c, t in schema.items() if t.is_decimal()]
    checks += [
        pl.col(c)
        .cast(pl.String)
        .str.replace_all(r"^[-0.]+|\.|\.0+$", "")
        .str.len_bytes()
        .max()
        .gt(15)
        .alias(c)
        for c in exact
    ]
    checks += [pl.col(c).dt.year().min().lt(1900).alias(c) for c in dates]
    if not checks:
        return {}
    long = lf.select(checks).collect().row(0, named=True)
    why = {
        **dict.fromkeys(whole + exact, "numbers of more than 15 digits"),
        **dict.fromkeys(dates, "dates before 1900"),
    }
    return {c: why[c] for c, found in long.items() if found}


def write_excel(
    lf: pl.LazyFrame,
    path: Path,
    about: list[tuple[str, Any]],
    sheet: str = "Table",
    *,
    yes_or_no: str | None = None,
) -> list[str]:
    """Write rows to an Excel file, cell by cell as they are: text stays text, also 007 and =1+1. The last sheet says
    where they come from: pairs of a name and what it says. Returns notes about columns that had to become text.

    The cells of the column `yes_or_no` offer these two words, for a person to fill in. Such a sheet can be sorted by
    its headings, which keeps every row together."""
    import xlsxwriter

    schema = lf.collect_schema()
    rows = lf.select(pl.len()).collect().item()
    if rows >= EXCEL_ROWS or len(schema) > EXCEL_COLUMNS:
        raise PipelineError(
            f"A sheet of Excel holds {EXCEL_ROWS - 1:,} rows below the names and {EXCEL_COLUMNS:,} columns. This has "
            f"{rows:,} rows and {len(schema):,} columns. Save it as CSV or Parquet.",
            "too_large",
        )
    texts = [c for c, t in schema.items() if t in (pl.String, pl.Categorical, pl.Enum)]
    if texts and rows:
        longest = lf.select(pl.col(texts).cast(pl.String).str.len_chars().max()).collect().row(0, named=True)
        if over := [c for c, n in longest.items() if n and n > EXCEL_TEXT]:
            raise PipelineError(
                f"A cell of Excel holds {EXCEL_TEXT:,} letters, and {over[0]} has a longer text. Save it as CSV or "
                "Parquet.",
                "too_large",
            )
    as_text = _excel_text(lf, schema)
    notes = [f"{c} is written as text: Excel cannot hold {why}." for c, why in as_text.items()]
    name = re.sub(r"[\[\]:*?/\\]", " ", sheet).strip(" '")[:31] or "Table"
    name = (
        f"{name[:29]} 1" if name.lower() in ("about", "history") else name
    )  # one is ours, the other Excel's own
    with xlsxwriter.Workbook(path, {"constant_memory": True}) as book:
        head = book.add_format({"bold": True})
        looks = {"date": "yyyy-mm-dd", "time": "yyyy-mm-dd hh:mm:ss", "clock": "hh:mm:ss"}
        looks = {k: book.add_format({"num_format": v}) for k, v in looks.items()}
        page = book.add_worksheet(name)
        page.freeze_panes(1, 0)
        writers = []
        for at, (column, kind) in enumerate(schema.items()):
            page.write_string(0, at, column, head)
            look = "date" if kind == pl.Date else "clock" if kind == pl.Time else "time"
            if column in as_text or not (kind.is_numeric() or kind.is_temporal() or kind == pl.Boolean):
                writers.append((page.write_string, ()))
            elif kind == pl.Boolean:
                writers.append((page.write_boolean, ()))
            elif kind.is_numeric():
                writers.append((page.write_number, ()))
            else:
                writers.append((page.write_datetime, (looks[look],)))
            page.set_column(at, at, 20 if kind.is_temporal() else min(max(len(column) + 2, 10), 40))
        plain = [
            pl.col(c).cast(pl.Float64).pipe(lambda x: x.replace([math.inf, -math.inf, math.nan], None))
            if t.is_float() or (t.is_decimal() and c not in as_text)
            else pl.col(c).dt.replace_time_zone(None)
            if isinstance(t, pl.Datetime) and t.time_zone and c not in as_text
            else pl.col(c).cast(pl.String)
            if c in as_text or not (t.is_numeric() or t.is_temporal() or t == pl.Boolean) or t == pl.Duration
            else pl.col(c)
            for c, t in schema.items()
        ]
        line = 0
        for part in lf.select(plain).collect(engine="streaming").iter_slices(20_000):
            for row in part.iter_rows():
                line += 1
                for at, value in enumerate(row):
                    if value is not None:
                        write, more = writers[at]
                        write(line, at, value, *more)
        if yes_or_no and rows:
            page.autofilter(0, 0, rows, len(schema) - 1)
            at = schema.names().index(yes_or_no)
            offered = {
                "validate": "list",
                "source": ["yes", "no"],
                "error_type": "warning",  # another way to write it, such as Yes, may stay
                "error_title": "Yes or no?",
                "error_message": "Write yes or no. Leave the cell blank when nobody knows.",
            }
            page.data_validation(1, at, rows, at, offered)
        page = book.add_worksheet("About")
        page.set_column(0, 0, 22)
        page.set_column(1, 1, 90)
        for at, (what, says) in enumerate([*about, *(("Note", n) for n in notes)]):
            page.write_string(at, 0, what, head)
            page.write_string(at, 1, str(says)[:EXCEL_TEXT])
    return notes


def _about_table(store: Store, table: str, rows: int) -> list[tuple[str, Any]]:
    from .report import step_said

    entry, source = store.table_entry(table), table_meta(store, table)["source"]
    steps = [(f"Fix {n}", step_said(s)) for n, s in enumerate(entry["steps"], 1)]
    kinds = {c: k for c, k in table_types(store, table).items() if k in core.LENGTHS or core.zone_of(k)}
    return [
        ("Table", table),
        ("Project", store.path.name),
        ("Rows", f"{rows:,}, with every row, also those set aside for the test"),
        ("Made from", source["name"]),
        ("Written", now()),
        *(steps or [("Fixes", "none, as imported")]),
        *((f"Column {c}", f"{core.TYPES[k][0].upper()}{core.TYPES[k][1:]}") for c, k in kinds.items()),
        ("Written by", "Ithax-ML"),
    ]


def save_file(store: Store, table: str, name: str, progress: Progress = silent) -> dict:
    """Write a table as it is now, with every row, to a CSV, Excel, Parquet or DuckDB file in the exports folder."""
    store.table_entry(table)
    kind = Path(name).suffix.lower()
    if Path(name.replace("\\", "/")).name != name or name.startswith("."):
        raise PipelineError("The file needs a plain name, without a folder.", "usage")
    check_name(Path(name).stem, "file name")
    if kind not in (".csv", ".xlsx", ".parquet", ".duckdb"):
        raise PipelineError("The name must end in .csv, .xlsx, .parquet or .duckdb.", "usage")
    out = store.path / "exports" / name
    if out.exists():
        raise PipelineError(f"There is already a file {out}. Choose another name.", "exists")
    progress("Applying the fixes")
    rows, notes = write_file(store, table, out, progress)
    store.audit("table written to a file", table=table, file=name, rows=rows)
    if held := can_show(store, table):
        notes = [*notes, f"{table} has every row{held}."]
    done = {"file": name, "path": str(out), "rows": rows, "bytes": out.stat().st_size}
    return {**done, **({"notes": notes} if notes else {})}


def numbers_excel(title: str, columns: list[dict], rows: list[dict], about: list[list[str]]) -> bytes:
    """The numbers behind a chart, a test or a list, as an Excel file. `columns`: [{key, label}]."""
    names: list[str] = []
    for one in columns:  # two columns of a chart may carry the same words
        label, number = str(one.get("label") or one["key"]), 2
        while label in names:
            label, number = f"{one.get('label') or one['key']} {number}", number + 1
        names.append(label)
    cells = []
    for name, one in zip(names, columns, strict=True):
        values = [row.get(one["key"]) for row in rows]
        kinds = {type(v) for v in values if v is not None}
        if not kinds <= {int, float} and kinds != {bool}:  # a column of numbers and words is text
            values = [
                None if v is None else "yes" if v is True else "no" if v is False else str(v) for v in values
            ]
            cells.append(pl.Series(name, values, dtype=pl.String))
        else:
            cells.append(pl.Series(name, values, strict=False))
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "numbers.xlsx"
        said = [(str(a), str(b)) for a, b in about]
        write_excel(
            pl.DataFrame(cells).lazy(), path, [("Title", title), *said, ("Written", now())], "Numbers"
        )
        return path.read_bytes()


def same_measure(store: Store, pairs: Iterable[tuple[tuple[str, str], tuple[str, str]]]) -> None:
    """Refuse to put values beside each other that do not measure the same: times with a zone and times without one, where
    nobody can tell which are the same moment, and lengths of time in two units. The columns are given as (table, column),
    and only dates with dates and numbers with numbers."""
    found, known = {}, {}
    for pair in pairs:
        kinds = [known.setdefault(table, table_types(store, table)).get(column) for table, column in pair]
        if kinds[0] != kinds[1] and all(k in core.LENGTHS for k in kinds):
            (table, column), (other, theirs) = pair
            units = [core.TYPES[k] for k in kinds]
            raise PipelineError(
                f"{column} in {table} holds {units[0]}, and {theirs} in {other} holds {units[1]}, so the same number does "
                "not mean the same. Bring one of them to the unit of the other first, with a formula or its type on the "
                "Data page.",
                "usage",
            )
        zoned = [core.zone_of(k or "") for k in kinds]
        if any(zoned) and not all(zoned):
            (table, column), kind = next((p, k) for p, k, z in zip(pair, kinds, zoned, strict=True) if not z)
            if kind in core.DATE_TYPES and kind not in core.MOMENT_TYPES:
                continue
            other = next(p for p, z in zip(pair, zoned, strict=True) if z)
            found[table, column] = {
                "table": table,
                "column": column,
                "kind": kind,
                "zone": next(filter(None, zoned)),
                "other": other[0],
                "other_column": other[1],
            }
    if found:
        first = next(iter(found.values()))
        if first["kind"] is None:
            raise PipelineError(
                f"A formula made {first['column']} in {first['table']}, and its times say no zone. Those of "
                f"{first['other_column']} in {first['other']} are in {first['zone']}, so nobody can tell which are the "
                f"same moment. Give {first['other_column']} the type date and time without a zone on the Data page, or "
                "choose another column.",
                "usage",
            )
        raise PipelineError(
            f"In which zone are the times of {first['column']} in {first['table']}? Those of {first['other_column']} in "
            f"{first['other']} are in {first['zone']}, and the others say no zone, so nobody can tell which are the same "
            f"moment. Choose the zone as the type of {first['column']} on the Data page.",
            "which_zone",
            [*found.values()],
        )


def no_zone_yet(store: Store, table: str) -> list[str]:
    """The columns, by their names of today, whose moments have an offset and still wait for a time zone."""
    types, now = file_types(store, table), names_now(store, table)
    return [
        now[c]
        for c in table_meta(store, table).get("offsets", [])
        if c in now and core.no_zone(types.get(c, ""))
    ]


def write_file(store: Store, table: str, out: Path, progress: Progress = silent) -> tuple[int, list[str]]:
    """Write every row of a table as it is now to a .csv, .xlsx, .parquet or .duckdb file. Returns how many there are,
    and notes about columns that had to become text. A CSV file holds only text, so its types go into a small file
    beside it, see types_file.py."""
    from . import types_file

    lf = store_files.scan(view_path(store, table), exact=True).drop(ROW)
    lf = core.in_size(lf, table_types(store, table), lengths=out.suffix in (".parquet", ".duckdb"))
    for folder in (out.parent, store.path / ".tmp"):
        folder.mkdir(exist_ok=True)
    temporary = store.work_folder() / f"{uuid.uuid4().hex}{out.suffix}"
    progress("Writing the file")
    rows, notes = lf.select(pl.len()).collect().item(), []
    try:
        if out.suffix == ".xlsx":
            notes = write_excel(lf, temporary, _about_table(store, table, rows), table)
        else:
            store_files.save_as(lf, temporary)
        if out.suffix == ".csv":
            types_file.write(store, table, out)
        replace(temporary, out)
    finally:
        temporary.unlink(missing_ok=True)
    return rows, notes


def fills_ahead(steps: list[dict], task: str, *, now: bool = False) -> list[dict]:
    """The steps that fill blanks with what a model may not know: a value worked out from all rows, also the test rows,
    or for a forecast from later rows. An analysis may do both. With `now`, they name columns as they are called after
    all steps."""
    if task == "analysis":
        return []
    allowed = {"forward"} if task == "forecasting" else core.NEIGHBOURS
    found = [
        (at, s)
        for at, s in enumerate(steps, 1)
        if s.get("op") == "fill" and s.get("how") and s["how"] not in allowed
    ]
    if not now:
        return [s for _, s in found]
    return [core.rename_step(s, core.names_after(steps[at:], core.step_columns(s) or ())) for at, s in found]


def guessed(store: Store, table: str, *, steps: bool = False) -> dict[str, str]:
    """Columns whose blanks were filled from all rows before this table was made, and with what. No step can undo that
    here. With `steps`, also those that its own steps fill, for a table that is made from this one."""

    def filled(some: list[dict]) -> dict[str, str]:
        return {c: s["how"] for s in fills_ahead(some, "regression", now=True) for c in s["columns"]}

    entry, source = store.table_entry(table), table_meta(store, table)["source"]
    if "guessed" in source:
        found = source["guessed"]
    elif "copied" in source:  # a copy from before this was written down
        known, copied = store.manifest()["tables"], source["copied"]
        found = guessed(store, copied["table"]) if copied["table"] in known else {}
        found = {**found, **filled(copied["steps"])}
    else:
        found = {}
    called = core.names_after(entry["steps"], found)
    found = {called[c]: how for c, how in found.items()}
    return {**found, **filled(entry["steps"])} if steps else found


def move_fills(store: Store, table: str) -> list[dict]:
    """Undo the fills that a model may not know, and let the preparation fill the same columns with the same kind of
    value, learned from training rows. A setting that somebody chose for a column stays. Returns what was undone."""
    entry, task = store.table_entry(table), store.manifest()["task"]
    undone = fills_ahead(entry["steps"], task)
    if not undone:
        return []
    types = store_files.scan(view_path(store, table)).collect_schema()
    answers = {c for c, r in entry["roles"].items() if r in ("target", "event")}
    own = {c: dict(s) for c, s in entry.get("prep", {}).get("columns", {}).items()}
    for step in fills_ahead(entry["steps"], task, now=True):
        for column in (c for c in step["columns"] if c not in answers):
            label = types[column] == pl.String
            own.setdefault(column, {}).setdefault(
                "label_missing" if label else "numeric_missing", step["how"]
            )
    set_steps(store, table, [s for s in entry["steps"] if s not in undone])
    if task != "forecasting":  # its methods have no such preparation
        came = {"saved": {**mark, "changed": True}} if (mark := entry.get("prep_from")) else {}
        set_prep(store, table, {**entry.get("prep", {}), "columns": own, **came})
    return undone


def check_steps(steps: list[dict], roles: dict[str, str], task: str, kept: list[dict] | None = None) -> None:
    """A forecast is made from a history that holds the target, so there steps may use it. Fills that are in the table
    already (`kept`) stay when the purpose of the project changes; `make_split` asks to move them."""
    answers = {c for c, r in roles.items() if r == "target" or (r == "event" and task == "survival")}
    called = [answers]  # what the targets are called after each step, from the last one back
    for step in reversed(steps):
        said = step.get("op") == "rename" and isinstance(step.get("names"), dict)
        called.append(core.back_through(step, called[-1]) if said else called[-1])
    for number, (step, targets) in enumerate(zip(steps, reversed(called[:-1]), strict=True), 1):
        required = {"derive": ("name", "formula"), "filter": ("formula",), "replace": ("values",)}
        required |= {"python": ("function",), "drop_missing": ("columns",)}
        required |= {"cell": ("id", "is", "column", "reason")}
        required |= {"rename": ("names",), **{op: ("columns",) for op in core.VALUE_STEPS}}
        absent = [k for k in required.get(step.get("op"), ()) if step.get(k) in (None, "", [], {})]
        if step.get("op") == "replace" and not (step.get("column") or step.get("columns")):
            absent.insert(0, "column")
        if absent:
            raise PipelineError(f"Step {number} needs: {', '.join(absent)}.")
        if step.get("op") == "fill":
            _check_fill(number, step, "analysis" if step in (kept or ()) else task)
        if step.get("op") == "rename":
            renames.check(number, step)
        if step.get("op") == "blank" and not (step.get("values") or {"below", "above"} & set(step)):
            raise PipelineError(f"Step {number} needs values, below or above: what to turn into blanks.")
        if step.get("only_where") and step.get("op") not in core.FOR_SOME_ROWS:
            raise PipelineError(f"Step {number}: '{step.get('op')}' cannot be done for some rows only.")
        _check_choices(number, step)
        if step.get("op") == "replace":
            try:
                core.check_replace(step)
            except PipelineError as error:
                raise PipelineError(f"Step {number}: {error}", error.code, error.details) from error
        listed = step.get("columns", [])
        if not isinstance(listed, list) or not all(isinstance(c, str) for c in listed):
            raise PipelineError(f"Step {number}: columns must be a list of column names.")
        if step.get("op") == "derive" and step["name"].startswith("__"):
            raise PipelineError(f"Step {number}: names starting with __ are reserved.")
        reads = core.step_columns(step) if step.get("op") in core.STEPS else set()
        changes = step.get("name") or step.get("column")
        if task == "forecasting" or step.get("op") not in {"derive", "replace", *core.VALUE_STEPS}:
            continue
        if step in (kept or ()) and fills_ahead([step], "regression"):
            continue  # it goes before a model is made, so the filled column can still be chosen as the target
        for target in sorted(c for c in targets if c in (reads or ()) or changes == c):
            made = step["op"] == "derive" or step.get("watched") or step.get("per")
            if made and target not in reads:
                continue  # it makes the target from other columns, and new rows never need it
            raise PipelineError(
                f"Step {number} uses the target '{target}'. New rows have no target, so it would give the answer away.",
                "target_leak",
            )


def _check_choices(number: int, step: dict) -> None:
    """The settings of the steps that remove repeated rows, order columns and correct one value."""
    op = step.get("op")
    if op == "dedupe":
        keep, by = step.get("keep", "first"), step.get("by")
        if keep not in core.KEEPS:
            raise PipelineError(
                f"Step {number}: keep must be one of: {', '.join(core.KEEPS)}. Got: {keep!r}."
            )
        if (keep in ("highest", "lowest")) != isinstance(by, str):
            raise PipelineError(
                f"Step {number}: say in `by` which column holds the {keep} value."
                if by is None
                else f"Step {number}: `by` names one column, and goes with keep = highest or lowest."
            )
        if (take := step.get("take")) is not None:
            if not isinstance(take, dict) or not {*take.values()} <= {*core.TAKES}:
                raise PipelineError(
                    f"Step {number}: take says for each column how: {', '.join(core.TAKES)}, such as "
                    '{"phone": "filled"}.'
                )
            if keep == "none" or not step.get("columns"):
                raise PipelineError(
                    f"Step {number}: take needs the columns that say which rows are the same, and a row that stays."
                )
            if both := sorted({*take} & {*step["columns"]}):
                raise PipelineError(f"Step {number}: {both[0]} is the same in these rows already.")
    if op == "columns":
        for key in ("order", "leave_out"):
            given = step.get(key, [])
            if not isinstance(given, list) or not all(isinstance(c, str) for c in given):
                raise PipelineError(f"Step {number}: {key} must be a list of column names.")
        if not (step.get("order") or step.get("leave_out")):
            raise PipelineError(f"Step {number} needs order or leave_out: names of columns.")
    if op == "cell":
        if not all(isinstance(step[k], str) for k in ("id", "column", "reason")):
            raise PipelineError(f"Step {number}: id and column are names of columns, and reason is text.")
        if step["id"] == step["column"]:
            raise PipelineError(
                f"Step {number}: {step['id']} is what names the row, so it cannot be corrected by itself. Choose another "
                "column that names the row."
            )
        if step.get("old") == step.get("new"):
            raise PipelineError(f"Step {number}: the old and the new value are the same.")


def check_left_out(store: Store, table: str, steps: list[dict]) -> None:
    """Refuse steps that leave out a column which something still needs."""
    entry = store.table_entry(table)
    _check_left_out(steps, entry["roles"], table_meta(store, table)["columns"], entry.get("rules", []))


def _check_left_out(
    steps: list[dict], roles: dict[str, str], columns: Iterable[str], rules: Iterable[dict]
) -> None:
    """Refuse to leave out a column that something still needs, and say what."""
    out: dict[str, int] = {}
    for number, step in enumerate(steps, 1):
        if needed := sorted((core.step_columns(step) or set()) & set(out)):
            raise PipelineError(
                f"Step {number} ({step_kind(step)}) needs {needed[0]}, which step {out[needed[0]]} leaves out. Put the "
                "column back, or leave it out after that step.",
                "needed",
            )
        made = {step["name"]} if step["op"] == "derive" else set(step.get("names", {}).values())
        if taken := sorted(made & set(out)):
            raise PipelineError(
                f"Step {number}: {taken[0]} is the name of a column that step {out[taken[0]]} leaves out. Choose another "
                "name.",
                "exists",
            )
        for column in step.get("leave_out", []) if step["op"] == "columns" else ():
            out.setdefault(column, number)
    if not out:
        return
    uses = {
        "target": "it is the target",
        "group": "it says which rows belong together",
        "time": "it is the time",
    }
    uses |= {
        "event": "it says whether it happened",
        "weight": "it says how much a row counts",
        "id": "it is the Id",
    }
    for column in out:
        if why := uses.get(roles.get(column, "")):
            raise PipelineError(f"{column} cannot be left out: {why}. Change its use first.", "needed")
        if any(column in core.rule_columns(rule) for rule in rules):
            raise PipelineError(
                f"{column} cannot be left out: a rule for new files checks it. Remove the rule first.",
                "needed",
            )
    if not set(core.columns_after(steps, columns)):
        raise PipelineError("At least one column has to stay.", "needed")


def _check_fill(number: int, step: dict, task: str) -> None:
    how, within = step.get("how"), step.get("within", [])
    if how is None:
        if step.get("value") in (None, ""):
            raise PipelineError(f"Step {number} needs the value to fill in.")
        return
    if how not in core.FILL_WAYS:
        raise PipelineError(f"Step {number}: how must be one of: {', '.join(sorted(core.FILL_WAYS))}.")
    if not isinstance(within, list) or not all(isinstance(c, str) for c in within):
        raise PipelineError(f"Step {number}: within must be a list of column names.")
    if how == "same" and not within:
        raise PipelineError(f"Step {number}: {core.NEEDS_WITHIN}")
    order = step.get("order")
    if order and not (
        isinstance(order, str) or (isinstance(order, list) and all(isinstance(c, str) for c in order))
    ):
        raise PipelineError(f"Step {number}: order must be a column name or a list of them.")
    if both := sorted({*within, *core.as_names(order)} & set(step["columns"])):
        raise PipelineError(f"Step {number}: {', '.join(both)} cannot be filled by itself.")
    if not fills_ahead([step], task):
        return
    if how not in core.NEIGHBOURS:
        raise PipelineError(
            f"Step {number} fills blanks with a value worked out from all rows, also the test rows, which makes a "
            "model look better than it is. Undo it and choose this in the preparation, which learns from training rows "
            'only. In Python: p.prep(table, {"numeric_missing": "auto"}).'
        )
    raise PipelineError(
        f"Step {number} fills blanks from later rows. A forecast cannot know them. Use how='forward'."
    )


def set_prep(store: Store, table: str, prep: dict | str | None, revision=None) -> dict:
    """Keep preparation settings with a table: "auto", settings by name, the name of a saved preparation, or None for
    the standard ones. New runs use them unless they bring their own. Nothing is learned here."""
    from . import reuse

    prep, mark = reuse.split_prep(prep)
    if mark:  # columns that are not here are left out; the page names them before
        there = [*table_types(store, table), *derived_columns(store, table)]
        prep, _ = reuse.comparable(reuse.fitting(prep, there)[0], there)
    settings = core.check_prep(core.AUTO_PREP if prep == "auto" else prep or {})
    _check_columns(
        settings["columns"],
        {**table_types(store, table), **dict.fromkeys(derived_columns(store, table), "")},
    )
    changed = {k: v for k, v in settings.items() if v != core.DEFAULT_PREP.get(k)}

    def change(manifest: dict) -> None:
        entry = manifest["tables"][table]
        entry.pop("prep", None)
        entry.pop("prep_from", None)
        if changed:
            entry["prep"] = changed
        if mark:
            entry["prep_from"] = mark

    store.update(change, revision)
    return changed


def derived_columns(store: Store, table: str) -> list[str]:
    return renames.derived(store.table_entry(table)["steps"])


def _check_columns(chosen: dict, known: dict) -> None:
    unknown = [c for c in chosen if c not in known]
    if unknown:
        raise PipelineError(f"No column named {', '.join(map(repr, unknown))}.", "column_missing")


# ---- typed views


def steps_file(store: Store) -> Path:
    """The file with the steps that somebody wrote in Python."""
    return store.path / "steps.py"


def view_file(store: Store, table: str, steps: list[dict]) -> Path:
    """The place of the typed rows of a table. The name changes with everything that shapes them."""
    code = steps_file(store)
    uses_code = any(s.get("op") == "python" for s in steps)
    sha = core.sha256_file(code) if uses_code and code.is_file() else ""
    return (
        store.path
        / "data"
        / table_meta(store, table)["id"]
        / _view_name(file_types(store, table), steps, sha)
    )


RULES = 2  # one more when a type or a fix gives other values than before, or the kept copies would hold the old ones
APART = False  # whether large copies are made in a process of their own; the workbench and the assistants' server set it
MANY_CELLS = 20_000_000


def _view_name(types: dict[str, str], steps: list[dict], code_sha256: str) -> str:
    return f"view-{digest([types, steps, code_sha256, pl.__version__, RULES])}"


def _view(store: Store, table: str, steps: list[dict]) -> Path:
    """Typed rows after the table steps. Built once and reused until something changes."""
    place, types = view_file(store, table, steps), file_types(store, table)
    code = steps_file(store)
    if place.with_suffix(".json").exists() and (kept := store_files.find(place)):
        if _opens(kept, kept.stat().st_mtime_ns):
            return kept
        with contextlib.suppress(
            OSError
        ):  # damaged, such as by a power cut. It only holds what is worked out below
            place.with_suffix(".json").unlink()
            kept.unlink()
    if any(s.get("op") == "python" for s in steps) and code.is_file():
        code = core.Code(code, own_code.approved(code))
        if _view_name(types, steps, hashlib.sha256(code.source).hexdigest()) != place.name:
            raise PipelineError("steps.py changed just now. Try again.", "stale")
    if APART and (table_meta(store, table).get("rows") or 0) * len(types) > MANY_CELLS:
        from . import apart

        apart.view(store, table, steps)
        if place.with_suffix(".json").exists() and (kept := store_files.find(place)):
            return kept
    rows, log = _typed_rows(store, table, types, exact=True), []
    if steps:
        rows, log = core.steps_done(rows.collect(), steps, types, code=code)
    path = store_files.write(store, rows, place)
    write_json(place.with_suffix(".json"), log)
    return path


@functools.lru_cache(4096)
def _opens(file: Path, changed: int) -> bool:
    try:
        return bool(store_files.schema(file, exact=True))
    except (pl.exceptions.PolarsError, duckdb.Error, OSError, PipelineError):
        return False


def _typed_rows(store: Store, table: str, types: dict[str, str], *, exact: bool = False) -> pl.LazyFrame:
    """The imported rows in these types, before any step. Columns that already have their type in a kept copy
    come from there, because reading them from the imported file again takes several times as long."""
    if not exact:
        return core.widened(_typed_rows(store, table, types, exact=True))
    meta = table_meta(store, table)
    source_file(store, meta["id"])  # says so when the rows were deleted
    for known in (types, meta["types"]):
        place = store.path / "data" / meta["id"] / _view_name(known, [], "")
        kept = store_files.find(place)
        if not (kept and place.with_suffix(".json").exists()):
            continue
        if any(known.get(c) == t for c, t in types.items()):
            rows = store_files.scan(kept, exact=True)
            if all(known.get(c) == t for c, t in types.items()):
                return rows
            return _with_types(rows, known, source_scan(store, table), types)
    return core.cast_table(source_scan(store, table), types, exact=True)


def _with_types(
    rows: pl.LazyFrame, known: dict[str, str], source: pl.LazyFrame, types: dict[str, str]
) -> pl.LazyFrame:
    """Rows that are kept in the types `known`, with only the columns read again that have another type now."""
    changed = {c: t for c, t in types.items() if known.get(c) != t}
    if not changed:
        return rows
    fresh = core.cast_table(source, changed, exact=True).drop(
        ROW
    )  # both files hold every row, in the same order
    return pl.concat([rows.drop(changed), fresh], how="horizontal").select(ROW, *types)


def before_fixes(store: Store, table: str) -> pl.LazyFrame:
    """All rows as they are before the first fix, also those that a split has locked. Nothing of them may be shown."""
    return _typed_rows(store, table, file_types(store, table))


def view_path(store: Store, table: str) -> Path:
    return _view(store, table, store.table_entry(table)["steps"])


def unlock(manifest: dict, table: str) -> None:
    """Forget the split of a table that is gone or holds other rows now."""
    manifest.get("locks", {}).pop(table, None)
    if manifest.get("active_split", {}).get("table") == table:
        manifest.pop("active_split")


def locks(manifest: dict) -> dict[str, str]:
    """The split whose test rows are locked, by table. Each table keeps its own when another one is split. A project
    from before that only knows the split that is in use."""
    active = manifest.get("active_split")
    found = {**manifest.get("locks", {}), **({active["table"]: active["id"]} if active else {})}
    return {table: split for table, split in found.items() if table in manifest["tables"]}


def lock_of(store: Store, table: str) -> str | None:
    """The split whose test rows this table may not show: its own, that of a table with the very same rows, or one
    whose rows were found here by their values. Of several, the first."""
    if _every_row.get():
        return None
    found = locks(store.manifest())
    if table in found:
        return found[table]
    if same := alike_splits(store, table):
        return same[0]
    held = held_rows(store, table)
    return next((f["split"] for f in held["from"].values() if not f.get("unclear")), None) if held else None


def alike_splits(store: Store, table: str) -> list[str]:
    """The splits in use of tables with the very same rows, for a table that has no test rows of its own."""
    found = locks(store.manifest())
    if table in found:
        return []
    return [split for other, split in found.items() if rows_alike(store, table, other)]


_made_again: ContextVar[str | None] = ContextVar("made_again", default=None)


@contextlib.contextmanager
def made_again(name: str) -> Iterator[None]:
    """While a table is made again under its own name, its sources give all rows that only it has locked: without them
    it would lose its test rows. The new table locks them before anybody sees it."""
    before = _made_again.set(name)
    try:
        yield
    finally:
        _made_again.reset(before)


_every_row: ContextVar[bool] = ContextVar("every_row", default=False)


@contextlib.contextmanager
def every_row() -> Iterator[None]:
    """While a pipeline makes its tables again, all of them give all rows. Test rows were set aside in a copy that no
    pipeline changes, and the new tables lock those that they hold, too, before anybody sees them."""
    before = _every_row.set(True)
    try:
        yield
    finally:
        _every_row.reset(before)


@contextlib.contextmanager
def locked_as_usual() -> Iterator[None]:
    """Inside of `every_row`, for rows that come straight from a database: test rows of a copy stay out of them always."""
    before = _every_row.set(False)
    try:
        yield
    finally:
        _every_row.reset(before)


def held_rows(store: Store, table: str) -> dict | None:
    """What `locked.find` kept about test rows of other tables in this one. None for a table with test rows of its own,
    or with the very same rows as another: there the row numbers of the split count."""
    found = locks(store.manifest())
    if _every_row.get() or table in found or any(rows_alike(store, table, other) for other in found):
        return None
    held = store.table_entry(table).get("locked")
    if held and {*held["from"], *held.get("unclear", []), *held.get("ask", [])} == {_made_again.get()}:
        return None
    return held


def locked_files(store: Store, table: str, split_id: str) -> list[Path]:
    """Where the numbers of all locked rows of this table stand: those of its split with the rows that repeat them, and
    those that were found by their values. A table with test rows of its own can hold test rows of another table too."""
    if held := held_rows(store, table):
        return [locked.file_of(store, held["id"])]
    others = _of_other_splits(store, table)
    splits = dict.fromkeys([split_id, *alike_splits(store, table)])
    files = [*(split_file(store, s, "test") for s in splits), *_repeats_files(store, splits)]
    return [*files, *([others] if others else [])]


def files_of(store: Store, split_id: str) -> list[Path]:
    """The numbers of the test rows of one split, and of the rows that repeat them."""
    return [split_file(store, split_id, "test"), *_repeats_files(store, [split_id])]


def _repeats_files(store: Store, splits: Iterable[str]) -> list[Path]:
    places = (store.path / "splits" / s / locked.REPEATS for s in splits)
    return [file for place in places if (file := store_files.find(place))]


def _split_name(store: Store, split_id: str) -> str:
    """Of two versions of the app that make the same split, only the newer one locks the rows that repeat test rows."""
    again = read_json(store.path / "splits" / split_id / "split.json").get(locked.REPEATS)
    return f"{split_id}-{again}" if again else split_id


def _of_other_splits(store: Store, table: str) -> Path | None:
    """Where the test rows of other tables stand that a table with test rows of its own holds too."""
    more = store.table_entry(table).get("locked")
    return locked.file_of(store, more["id"]) if more and more["rows"] else None


def locked_name(store: Store, table: str, split_id: str) -> str:
    """Changes with the rows that are locked in this table."""
    if held := held_rows(store, table):
        [first, *more] = [*held["from"].values()] or [{}]
        # The very rows of a split keep its name when its table goes, so nothing counts as changed then.
        return _split_name(store, first["split"]) if first.get("same") and not more else held["id"]
    others, own = _of_other_splits(store, table), _split_name(store, split_id)
    more = [_split_name(store, s) for s in alike_splits(store, table)[1:]]
    return digest([own, *more, *([others.stem] if others else [])]) if others or more else own


def splits_of(store: Store, table: str) -> list[str]:
    """Every split whose test rows this table leaves out."""
    if not (lock := lock_of(store, table)):
        return []
    held = store.table_entry(table).get("locked", {}).get("from", {})
    return list(
        dict.fromkeys(
            [lock, *alike_splits(store, table), *(f["split"] for f in held.values() if not f.get("unclear"))]
        )
    )


def test_count(store: Store, table: str, split: dict) -> int:
    """How many rows of this table are locked test rows."""
    if held := held_rows(store, table):
        return held["rows"]
    if not _of_other_splits(store, table) and len(alike_splits(store, table)) < 2:
        return split["rows"]["test"]
    return _locked_rows(_test_files(store, table, split["id"])).select(pl.len()).collect().item()


def _test_files(store: Store, table: str, split_id: str) -> list[Path]:
    """The same as `locked_files` without the rows that repeat test rows, for a table with a split of its rows."""
    files = [split_file(store, s, "test") for s in dict.fromkeys([split_id, *alike_splits(store, table)])]
    if others := _of_other_splits(store, table):
        files.append(locked.file_of(store, store.table_entry(table)["locked"].get("tests", others.name)))
    return files


def repeats_count(store: Store, table: str, split: dict, rows: pl.LazyFrame | None = None) -> int:
    """How many rows of this table are locked because they repeat a test row. They are none themselves. Only those
    among `rows`, when these are given: a step can leave them out anyway."""
    if held := held_rows(store, table):
        return held.get(locked.REPEATS, 0)
    every = locked_files(store, table, split["id"])
    if every == (tests := _test_files(store, table, split["id"])):
        return 0
    again = _locked_rows(every).join(_locked_rows(tests), on=ROW, how="anti")
    if rows is not None:
        again = again.join(rows.select(pl.col(ROW).cast(pl.UInt32)), on=ROW, how="semi")
    return again.select(pl.len()).collect().item()


def aside_words(test: int, again: int, what: str = "test rows") -> str:
    """How many rows are locked, and why."""
    more = "row that repeats one of them" if again == 1 else "rows that repeat them"
    return f"{test:,} {what}" + (f" and {again:,} {more}" if again else "")


def _locked_rows(files: list[Path]) -> pl.LazyFrame:
    return pl.concat([store_files.scan(f).select(pl.col(ROW).cast(pl.UInt32)) for f in files]).unique()


def unsure(store: Store, table: str) -> list[str]:
    """The tables whose test rows can hide in this one under another name, until a person says that it is fine."""
    held = store.table_entry(table).get("locked") or {}
    return [] if table in locks(store.manifest()) or held.get("fine") else held.get("ask", [])


def wait_for_yes(store: Store, table: str) -> None:
    """Nothing on Explore uses a table that can show locked test rows, until a person says that it is fine."""
    if sources := unsure(store, table):
        whose = " and ".join(sources)
        raise PipelineError(
            f"{table} can show test rows of {whose}, and nobody can tell which rows they are. Best make {table} again: "
            "then it comes without them. Or a person says in its overview that it may be explored.",
            "unsure",
            [{"table": table, "of": sources}],
        )


def can_show(store: Store, table: str) -> str:
    """What stands beside every result of a table that can hold test rows of others, also after a person allowed it."""
    held = store.table_entry(table).get("locked") or {}
    asked = [] if table in locks(store.manifest()) else held.get("ask", [])
    others = dict.fromkeys([*asked, *held.get("maybe", [])])
    if not lock_of(store, table):
        others |= dict.fromkeys(shares_locked(store, table))
    return f". Test rows that are locked in {' and '.join(others)} can be among them" if others else ""


def set_fine(store: Store, table: str, revision: int | None = None) -> dict:
    """A person says that a table may be explored, though it can show test rows of the table it was made from."""
    if sources := unsure(store, table):
        store.update(lambda m: m["tables"][table]["locked"].update(fine=True), revision)
        store.audit("may show test rows", table=table, of=sources)
    return {"table": table, "unsure": []}


def rows_alike(store: Store, one: str, two: str) -> bool:
    """Whether row 5 of one table is row 5 of the other: the same file was added twice, or one is a copy of the other."""
    a, b = table_meta(store, one), table_meta(store, two)
    # Sheets of a workbook can look alike, and so can other choices of files from one folder.
    parts = {str(m["source"].get("part") or m["source"].get("files")) for m in (a, b)} - {"None"}
    if (a["source"]["sha256"], a["dialect"]) == (b["source"]["sha256"], b["dialect"]) and len(parts) < 2:
        return a["rows"] == b["rows"]
    for copy, other, name in ((a, b, two), (b, a, one)):
        made = copy["source"].get("copied")
        if made and made["table"] == name and copy["rows"] == other["rows"]:
            whole = not any(s["op"] in core.ROW_REMOVING for s in made["steps"])
            return whole and origins(copy).keys() == origins(other).keys()
    return False


def shares_locked(store: Store, table: str) -> list[str]:
    """Tables with locked test rows that come from the same file as this one, which can therefore show them."""
    mine = table_meta(store, table)
    own, asked = origins(mine), on_servers(mine)
    held = store.table_entry(table).get("locked", {}).get("from", {})

    def can(other: str, split: str) -> bool:
        theirs = table_meta(store, other)
        if any(split not in own[sha] for sha in own.keys() & origins(theirs).keys()):
            return True
        both_copied = "remote" in mine["source"] and "remote" in theirs["source"]
        return not both_copied and any(split not in asked[k] for k in meet(asked, on_servers(theirs)))

    return [
        other
        for other, split in locks(store.manifest()).items()
        if other != table and other not in held and can(other, split)
    ]


_only: ContextVar[tuple[str, str] | None] = ContextVar("only", default=None)
ONLY_KEPT = 5  # so many filters of a table stay ready


@contextlib.contextmanager
def only_rows(table: str, where: str | None) -> Iterator[None]:
    """Inside this, everything that explores the table reads only the rows where `where` is true."""
    before = _only.set((table, where) if where else None)
    try:
        yield
    finally:
        _only.reset(before)


def only_of(store: Store, table: str, path: Path) -> str:
    """How the names of all filters of these rows begin."""
    return f"{table}-{digest(str(path.relative_to(store.path).as_posix()))}-"


def _only_file(store: Store, table: str, where: str, whole: tuple[Path, list[str], dict]) -> tuple:
    """The rows to explore of which a formula is true, kept beside the samples like a table of their own."""
    path, hidden, found = whole
    lf = store_files.scan(path).drop(set(hidden) - {ROW})
    folder = store.path / "overviews" / "only"
    begins = only_of(store, table, path)
    place = folder / f"{begins}{digest(where)}"
    file = store_files.find(place)
    if not file:
        folder.mkdir(parents=True, exist_ok=True)
        write_atomic(folder.parent / ".gitignore", "*\n")
        file = store_files.write(store, core.filter_rows(lf, where), place)
        mine = [p for p in folder.glob(f"{begins}*") if p.suffix in store_files.FORMS.values()]
        for old in sorted(mine, key=lambda p: p.stat().st_mtime)[:-ONLY_KEPT]:
            for part in folder.glob(f"{old.stem}*"):
                with contextlib.suppress(OSError):  # Windows: still being read
                    part.unlink()
    kept = store_files.count(file)
    if not kept:
        raise PipelineError("No rows match the filter.", "empty")
    _, _, left_out = found["note"].partition("; ")
    note = f"{kept:,} of {found['total']:,} rows, where {where}"
    note = f"{note}; {left_out}" if left_out else note
    return file, [ROW], found | {"filter": where, "of": found["total"], "total": kept, "note": note}


def scoped_file(store: Store, table: str, scope: str = "auto") -> tuple[Path, list[str], dict]:
    """The stored file with the rows to explore, and its columns that are not data. Once a split exists, the
    test rows are left out unless `scope="all"`. Inside `only_rows` it holds only those."""
    whole, only = _whole_file(store, table, scope), _only.get()
    return (
        _only_file(store, table, only[1], whole) if only and only[0] == table and scope == "auto" else whole
    )


def _whole_file(store: Store, table: str, scope: str) -> tuple[Path, list[str], dict]:
    if scope not in ("auto", "all"):
        raise PipelineError("scope must be auto or all.")
    lock = lock_of(store, table) if scope == "auto" else None
    if lock:
        from .training import get_split

        split = get_split(store, lock)
        if split["stale"] or split["table"] != table or _of_other_splits(store, table):
            path, apart, found = _changed_since(store, table, split)
            hidden, said = hidden_columns(store, table)
            note = found["note"] + _of_others(store, table) + can_show(store, table) + said
            return path, apart + hidden, found | {"note": note}
        note = f"{split['rows']['dev']:,} rows; the {split['rows']['test']:,} test rows are left out"
        found = {"scope": "development rows", "total": split["rows"]["dev"], "note": note}
        return split_file(store, lock, "dev"), [ROW, core.FOLD], found
    path = view_path(store, table)
    rows = store_files.count(path)
    note = f"all {rows:,} rows"
    if without := table_meta(store, table)["source"].get("without"):
        note += f", made without the {' and '.join(without)}"
    if scope == "auto":
        note += can_show(store, table)
    hidden, said = hidden_columns(store, table) if scope == "auto" else ([], "")
    note += said
    return path, [ROW, *hidden], {"scope": "all rows", "total": rows, "note": note}


def hidden_columns(store: Store, table: str) -> tuple[list[str], str]:
    """The target of a table that was made from this one, or of which this one was made, when its test rows are among
    these and their values do not say which they are. Without the target they give nothing away."""
    held = held_rows(store, table) or {}
    if not held.get("hidden"):
        return [], ""
    there = store_files.scan(view_path(store, table)).collect_schema()
    hidden = _made_of(store, table, store.table_entry(table)["steps"], held["hidden"], there)
    said = (
        f". {' and '.join(hidden)} is hidden, because locked test rows of {' and '.join(held['unclear'])} are among "
        "these rows and cannot be told apart. Make this table again, then it comes without them"
    )
    return hidden, said


def _made_of(
    store: Store, table: str, steps: list[dict], hidden: list[str], columns: Iterable[str]
) -> list[str]:
    """Those of these columns that show a hidden one of the file, under its new name or through a formula."""
    if not hidden:
        return []
    file = table_meta(store, table)["types"]
    return [c for c in columns if c != ROW and locked.in_file(steps, file, [c]) & {*hidden}]


def rows_apart(store: Store, tables: list[str]) -> str:
    """Which rows of these tables no query reads, in one sentence: the locked test rows and those without a target."""
    from .training import get_split

    said = []
    for table in tables:
        if not (lock := lock_of(store, table)):
            continue
        split = get_split(store, lock)
        whole = split["stale"] or split["table"] != table
        test, bare = test_count(store, table, split), 0 if whole else split.get("excluded", 0)
        again = repeats_count(store, table, split, store_files.scan(view_path(store, table))) if whole else 0
        parts = [f"{test:,} locked test rows"] * (test > 0)
        parts += [f"{again:,} that repeat{'s' * (again == 1)} a test row"] * (again > 0)
        parts += [f"{bare:,} without a {split['target']}"] * (bare > 0)
        if parts:
            said.append(f"{test + again + bare:,} rows of {table} are left out: {listed(parts)}.")
    return " ".join(said)


def learn_file(store: Store, table: str, view: Path, split: dict) -> tuple[Path, bool]:
    """The place of the rows of a changed table without the test rows of a split made before the change, and whether
    they are those of the split: then rows without a target are left out as before."""
    own = not split["stale"] and split["table"] == table
    without = locked_name(store, table, split["id"])
    return view.with_name(f"{view.stem}-without-{without}{'-own' if own else ''}"), own


def _changed_since(store: Store, table: str, split: dict) -> tuple[Path, list[str], dict]:
    """The table as it is now, for a split that was made before its types or steps changed. The rows of the
    split would show the table without that change. Its test rows stay out."""
    view = view_path(store, table)
    place, own = learn_file(store, table, view, split)
    path = store_files.find(place)
    if not path:
        rows = split_file(store, split["id"], "dev") if own else view
        path = store_files.write(
            store, _without_test_rows(store, table, store_files.scan(rows, exact=True), split["id"]), place
        )
    rows = store_files.count(path)
    as_now = "" if own else " of the table as it is now"
    again = 0 if own else repeats_count(store, table, split, store_files.scan(view))
    note = f"{rows:,} rows{as_now}; the {aside_words(test_count(store, table, split), again)} are left out"
    apart = [ROW, core.FOLD] if own else [ROW]
    return path, apart, {"scope": "development rows", "total": rows, "note": note}


def _of_others(store: Store, table: str) -> str:
    """Whose test rows stay out of a table that has its own."""
    if held_rows(store, table):
        return ""
    held = store.table_entry(table).get("locked", {}).get("from", {})
    whose = [name for name, f in held.items() if not f.get("unclear")]
    return f", also those of {' and '.join(whose)}" if whose else ""


def _without_test_rows(store: Store, table: str, lf: pl.LazyFrame, split_id: str) -> pl.LazyFrame:
    test = _locked_rows(locked_files(store, table, split_id))
    return lf.with_columns(pl.col(ROW).cast(pl.UInt32)).join(test, on=ROW, how="anti", maintain_order="left")


def scoped_scan(
    store: Store, table: str, scope: str = "auto", *, exact: bool = False
) -> tuple[pl.LazyFrame, dict]:
    """The same rows as a lazy table, with their row numbers. `exact` is that of `store_files.scan`."""
    path, hidden, found = scoped_file(store, table, scope)
    return store_files.scan(path, exact=exact).drop(set(hidden) - {ROW}), found


def rows_at(
    store: Store, table: str, at: int, steps: list[dict] | None = None, *, exact: bool = False
) -> tuple[pl.LazyFrame, str]:
    """The rows as they are before the table step number `at`, counted from 0, without locked test rows. `steps` are
    those that are about to be saved."""
    steps = (store.table_entry(table)["steps"] if steps is None else steps)[:at]
    lf, held = store_files.scan(_view(store, table, steps), exact=exact), held_rows(store, table)
    if lock := lock_of(store, table):
        lf = _without_test_rows(store, table, lf, lock)
    lf = lf.drop(_made_of(store, table, steps, (held or {}).get("hidden", []), lf.collect_schema()))
    return lf, f"the rows before fix {at + 1}"


def _as_imported(store: Store, table: str) -> tuple[pl.LazyFrame, dict]:
    """The rows as they were read from the file, without the types and steps that were changed since. Locked
    test rows stay out here too."""
    meta = table_meta(store, table)
    lf, rows, left_out = _typed_rows(store, table, meta["types"]), meta["rows"], ""
    if lock := lock_of(store, table):
        lf = _without_test_rows(store, table, lf, lock)
        split = read_json(store.path / "splits" / lock / "split.json")
        test, again = (count(store, table, split) for count in (test_count, repeats_count))
        rows, left_out = rows - test - again, f"; the {aside_words(test, again)} are left out"
    said = hidden_columns(store, table)[1]
    lf = lf.drop((held_rows(store, table) or {}).get("hidden", []), strict=False)
    note = f"{rows:,} rows as they were imported, without your fixes{left_out}{said}"
    return lf, {"scope": "imported rows", "total": rows, "note": note}


TOP_ROWS = 100_000  # so many first rows of a sorted table are found without sorting all of it


def preview(
    store: Store,
    table: str,
    offset: int = 0,
    limit: int = 100,
    imported: bool = False,
    sort: str | None = None,
    down: bool = False,
) -> dict:
    """Some rows of a table as it is now, or as it was when it was `imported`. `sort` names a column: then all
    rows are put in its order first, blanks last, and rows with the same value stay as they are in the table."""
    if imported:
        lf, scope = _as_imported(store, table)
        stored = lf
    else:
        stored, hidden, scope = scoped_file(store, table)
        lf = core.widened(store_files.scan(stored, exact=True), clocks=False).drop(set(hidden) - {ROW})
    offset, limit = max(offset, 0), min(max(limit, 1), 1000)
    if sort is None:
        df = lf.slice(offset, limit).collect()
    else:
        if sort == ROW or sort not in lf.collect_schema():
            raise PipelineError(f"No column named {sort}.", "column_missing")
        # Only this column is sorted, by the place of its rows. The others are read for the rows that are shown.
        text = lf.collect_schema()[sort] == pl.String
        value = pl.col(sort).str.to_lowercase() if text else pl.col(sort)  # capitals do not count
        places = lf.select(value.alias("value"), place=pl.int_range(pl.len(), dtype=pl.UInt32))
        if offset + limit <= TOP_ROWS:
            first = places.sort("value", "place", descending=[down, False], nulls_last=True)
            places = first.slice(offset, limit).collect(engine="streaming")
        else:
            places = places.collect(engine="streaming")
            places = places.sort("value", descending=down, nulls_last=True, maintain_order=True)
            places = places.slice(offset, limit)
        df = store_files.at(stored, places["place"], lf.collect_schema().names(), clocks=False)
    return {"columns": [c for c in df.columns if c != ROW], "rows": json_rows(df), "offset": offset, **scope}


EXACT = 2**53  # a browser rounds larger whole numbers


def json_rows(df: pl.DataFrame) -> list[dict]:
    """Rows that survive JSON and a browser: dates as text and integers beyond 2^53 as strings."""
    out = []
    for column in df.get_columns():
        if isinstance(column.dtype, pl.Decimal):  # beyond fifteen digits a browser would round it
            large = column.len() and (column.cast(pl.Float64).abs().max() or 0) >= 10.0 ** (
                15 - column.dtype.scale
            )
            column = column.cast(pl.String if large else pl.Float64)
        if column.dtype == pl.Time:
            column = column.dt.to_string("%H:%M:%S")
        elif column.dtype.is_temporal():
            column = column.dt.to_string("iso") if column.dtype != pl.Date else column.cast(pl.String)
        elif column.dtype.is_integer() and column.len() and (column.abs().max() or 0) > EXACT:
            column = column.cast(pl.String)
        elif column.dtype.is_float():
            column = pl.select(
                pl.when(column.is_finite()).then(column).otherwise(None).alias(column.name)
            ).to_series()
        out.append(column)
    return pl.DataFrame(out).to_dicts() if out else []
