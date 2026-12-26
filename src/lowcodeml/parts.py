"""Files that hold several tables, and several files that belong together: the sheets of a workbook, the tables of a
database, the files in a zip or in a folder. Each part can become a table, or all of them one table."""

from __future__ import annotations

import contextlib
import fnmatch
import gzip
import re
import shutil
import sqlite3
import tempfile
import zipfile
import zlib
from collections.abc import Iterator
from pathlib import Path, PurePosixPath
from typing import NamedTuple

import polars as pl

from . import data, reading, statfiles
from . import portable as core
from .portable import ROW, PipelineError
from .project import Progress, Store, digest, silent, size_words

PACKED = {".gz", ".zip"}
MOST_UNPACKED = 50 << 30
MOST_FILES = 1_000
SOURCE_COLUMN = "from_file"
FIRST = 5_000  # rows of each part that tell the types, to compare the parts
KEEP, REFUSE = "keep", "refuse"  # what to do with parts that differ


class Part(NamedTuple):
    """One table in a file, or a whole file when `name` is None. `label` stands in the column that names the source."""

    path: Path
    name: str | None
    label: str
    settings: dict | None = None  # that hold for this one alone


def data_files() -> set[str]:
    kinds = data.TEXT_FILES | data.JSON_FILES | data.EXCEL_FILES | data.DATABASE_FILES
    return kinds | set(statfiles.PROGRAMS) | {".parquet"}


# ---- packed files


def members(archive: zipfile.ZipFile) -> list[zipfile.ZipInfo]:
    """The data files in a zip. One name that leads out of the folder refuses all of it."""
    found = []
    for one in archive.infolist():
        path = PurePosixPath(one.filename.replace("\\", "/"))
        if path.is_absolute() or ".." in path.parts or ":" in one.filename:
            raise PipelineError(f"The zip holds a file with an unsafe name: {one.filename}.", "forbidden")
        hidden = any(p.startswith((".", "__MACOSX")) for p in path.parts)
        if not one.is_dir() and not hidden and path.suffix.lower() in data_files() | {".gz"}:
            found.append(one)
    if len(found) > MOST_FILES:
        raise PipelineError(
            f"The zip holds {len(found):,} data files. Up to {MOST_FILES:,} can be read.", "too_large"
        )
    if sum(one.file_size for one in found) > MOST_UNPACKED:
        raise PipelineError(f"Unpacked, this is more than {size_words(MOST_UNPACKED)}.", "too_large")
    return found


@contextlib.contextmanager
def unpacked(path: Path, member: str | None, folder: Path, progress: Progress = silent) -> Iterator[Path]:
    """The file inside a .gz, or one file of a zip, for as long as it is read."""
    with tempfile.TemporaryDirectory(dir=folder, prefix="unpacked-", ignore_cleanup_errors=True) as place:
        progress("Unpacking")
        try:
            if path.suffix.lower() == ".gz":
                target = Path(place) / path.stem
                if target.suffix.lower() not in data_files():
                    raise PipelineError(
                        f"{path.name} does not say what is inside. A name such as sales.csv.gz does.",
                        "unsupported",
                    )
                with gzip.open(path, "rb") as packed:
                    _write_out(packed, target, None, progress)
            else:
                with zipfile.ZipFile(path) as archive:
                    found = {one.filename: one for one in members(archive)}
                    if not found:
                        raise PipelineError(f"{path.name} holds no data files.", "empty")
                    if member is None and len(found) > 1:
                        raise several([{"name": n} for n in found], "files")
                    one = found.get(member or next(iter(found)))
                    if one is None:
                        raise PipelineError(f"No file named '{member}' in {path.name}.", "not_found")
                    if one.flag_bits & 1:
                        raise PipelineError(f"{path.name} has a password. Unpack it first.", "unreadable")
                    target = Path(place) / PurePosixPath(one.filename.replace("\\", "/")).name
                    with archive.open(one) as packed:
                        _write_out(packed, target, one.file_size, progress)
        except (OSError, EOFError, zlib.error, zipfile.BadZipFile, NotImplementedError) as error:
            raise PipelineError(
                f"{path.name} could not be unpacked: {data._first_line(error)}", "unreadable"
            ) from error
        yield target


def _write_out(packed, target: Path, size: int | None, progress: Progress) -> None:
    done = 0
    with open(target, "wb") as out:
        while chunk := packed.read(data.CHUNK):  # the size that a packed file states can be false
            done += len(chunk)
            if done > MOST_UNPACKED:
                raise PipelineError(f"Unpacked, this is more than {size_words(MOST_UNPACKED)}.", "too_large")
            if shutil.disk_usage(target.parent).free < (1 << 30):
                raise PipelineError("There is not enough free disk space to unpack this file.", "too_large")
            out.write(chunk)
            progress("Unpacking", min(done / size, 1) if size else None)


# ---- what a file holds


def several(found: list[dict], kind: str) -> PipelineError:
    names = [f["name"] for f in found]
    shown = ", ".join(names[:20]) + (f" and {len(names) - 20} more" if len(names) > 20 else "")
    return PipelineError(
        f"This file holds {len(names)} {kind}: {shown}. Name the one to read (sheet), or take all of them "
        "(parts, --all-sheets).",
        "parts",
        found,
    )


def contents(path: Path, folder: Path | None = None, progress: Progress = silent) -> list[dict]:
    """What there is to choose in a file: `name`, and `rows` and `columns` where they are known soon. Empty when the file
    is one table."""
    suffix = path.suffix.lower()
    if suffix == ".zip":
        try:
            with zipfile.ZipFile(path) as archive:
                found = members(archive)
        except (OSError, zipfile.BadZipFile) as error:
            raise PipelineError(f"{path.name} is not a zip file that can be read.", "unreadable") from error
        return [
            {"name": one.filename, "rows": None, "columns": None, "bytes": one.file_size} for one in found
        ]
    if suffix in data.EXCEL_FILES:
        return _sheets(path, progress)
    if suffix in data.DATABASE_FILES:
        return database_tables(path, folder)
    return []


def _sheets(path: Path, progress: Progress) -> list[dict]:
    import fastexcel

    try:
        book = fastexcel.read_excel(path)
        found = []
        for at, name in enumerate(book.sheet_names):
            progress(f"Reading the sheet {name}", at / len(book.sheet_names))
            sheet = book.load_sheet(name, header_row=None, n_rows=0)
            found.append({"name": name, "rows": max(sheet.total_height - 1, 0), "columns": sheet.width})
    except fastexcel.FastExcelError as error:
        raise PipelineError(
            f"The Excel file could not be read: {data._first_line(error)}", "unreadable"
        ) from error
    return found


def is_duckdb(path: Path) -> bool:
    with open(path, "rb") as handle:
        return handle.read(12)[8:] == b"DUCK"


def database_tables(path: Path, folder: Path | None = None) -> list[dict]:
    if is_duckdb(path):
        from .sql import tables_inside

        with tempfile.TemporaryDirectory(dir=folder, prefix="look-", ignore_cleanup_errors=True) as place:
            return tables_inside(path, Path(place))
    try:
        connection = data.open_sqlite(path)
        try:
            return [{"name": n, "rows": None, "columns": c} for n, c in _sqlite_tables(connection)]
        finally:
            connection.close()
    except sqlite3.Error as error:
        raise PipelineError(f"SQLite: {error}", "unreadable") from error


def _sqlite_tables(connection: sqlite3.Connection) -> list[tuple[str, int]]:
    return [
        (name, len(connection.execute(f"SELECT * FROM {data.quoted_name(name)} LIMIT 0").description))
        for name in data.sqlite_names(connection)
    ]


def files_in(folder: Path, names: str | None = None, within: Path | None = None) -> list[Path]:
    """The data files directly in a folder, in the order of their names. `names` is a pattern such as `*.csv`. A link
    that leads out of `within` is refused."""
    if not folder.is_dir():
        raise PipelineError(f"{folder.name} is not a folder.", "not_found")
    found = []
    for path in sorted(folder.iterdir(), key=lambda p: _in_order(p.name)):
        suffix = path.suffix.lower()
        wanted = fnmatch.fnmatch(path.name.lower(), names.lower()) if names else True
        if (
            path.name.startswith(".")
            or not wanted
            or suffix not in data_files() | PACKED
            or not path.is_file()
        ):
            continue
        if within is not None and not path.resolve().is_relative_to(within.resolve()):
            raise PipelineError(f"{path.name} is a link that leads out of the approved folder.", "forbidden")
        found.append(path)
    if not found:
        raise PipelineError(f"No data files{f' like {names}' if names else ''} in {folder.name}.", "empty")
    if len(found) > MOST_FILES:
        raise PipelineError(
            f"{len(found):,} files are too many. Up to {MOST_FILES:,} can be read.", "too_large"
        )
    return found


def _in_order(name: str) -> list:
    """week2 before week10."""
    return [(0, int(p), "") if p.isdecimal() else (1, 0, p.lower()) for p in re.split(r"(\d+)", name) if p]


def parts_of(paths: list[Path], chosen: list[str] | None = None, folder: Path | None = None) -> list[Part]:
    """The tables in these files: all of them, or those with a name in `chosen`."""
    out = []
    for path in paths:
        inside = contents(path, folder)
        if chosen is None:  # an empty sheet is no table
            inside = [one for one in inside if one["rows"] != 0] or inside
        for one in inside or [{"name": None}]:
            name = one["name"]
            label = path.name if name is None else name if len(paths) == 1 else f"{path.name}, {name}"
            out.append(Part(path, name, label))
    if chosen is not None:
        known = {p.name if p.name is not None else p.label for p in out}
        if missing := [c for c in chosen if c not in known]:
            raise PipelineError(
                f"Not in the file: {', '.join(missing)}. It holds {', '.join(sorted(known)[:20])}.",
                "not_found",
            )
        out = [p for p in out if (p.name if p.name is not None else p.label) in chosen]
    if not out:
        raise PipelineError("Choose at least one part.", "usage")
    return out


def from_sources(sources: list[dict]) -> list[Part]:
    """The parts of several files. Each source has a `path`, and `sheet` for one part of it; without it all parts
    count. `settings` of a source hold for it alone."""
    chosen, one_file = [], len({s["path"] for s in sources}) == 1
    for one in sources:
        path, own = Path(one["path"]), one.get("settings") or {}
        found = parts_of([path], [one["sheet"]] if one.get("sheet") else None)
        if len(sources) > 1 and one.get("sheet") and not one_file:
            found = [p._replace(label=f"{path.name}, {p.name}") for p in found]
        elif len(sources) > 1 and not one.get("sheet"):
            found = [
                p._replace(label=path.name if len(found) == 1 else f"{path.name}, {p.name}") for p in found
            ]
        chosen += [p._replace(settings=own) for p in found]
    return chosen


def names_for(parts: list[Part], prefix: str | None = None) -> list[str]:
    """A free table name for each part."""
    out: list[str] = []
    for part in parts:
        own = PurePosixPath(part.name.replace("\\", "/")).name if part.name else part.path.name
        own = re.sub(r"\.[A-Za-z0-9]{1,8}$", "", own) if not part.name or "." in own else own
        base = " ".join(filter(None, (prefix, own)))
        base = re.sub(r"[^A-Za-z0-9 _-]+", "_", base).strip("_- ")[:60] or "table"
        name, copy = base, 2
        while name.lower() in {n.lower() for n in out}:
            name, copy = f"{base}_{copy}", copy + 1
        out.append(name)
    return out


# ---- several parts as one table


def import_together(
    store: Store,
    parts: list[Part],
    name: str,
    *,
    source: str,
    like: str | None = None,
    source_column: str | None = None,
    differ: str | None = None,
    same: dict[str, str] | None = None,
    types: dict[str, str] | None = None,
    accept_blanks: bool | list[str] = False,
    own_types: bool | list[str] = False,
    place: dict | None = None,
    keep_test_rows: bool = False,
    progress: Progress = silent,
    **settings,
) -> dict:
    """Put parts under each other as one table, with a column that names the part of each row. The types are worked out
    over all rows together. `source` is what the table is said to come from.

    Parts with other columns, or a file that is there twice, are a question: `differ` = "keep" leaves blank what a part
    lacks, and "refuse" stops. `same` says which columns are the same under another name: {name there: name here}.
    """
    if differ not in (None, KEEP, REFUSE):
        raise PipelineError(f"Unknown choice '{differ}' for parts that differ. Use: {KEEP} or {REFUSE}.")
    settings = {k: v for k, v in settings.items() if v is not None and k != "sheet"}
    for some in (settings, *(p.settings or {} for p in parts)):
        if unknown := some.keys() - set(reading.SETTINGS):
            raise PipelineError(f"Unknown setting '{min(unknown)}'.", "usage")
        reading.check_settings(some)
    options = {
        "header_row": 1,
        **settings,
        "together": [p.label for p in parts],
        "source_column": source_column,
    }
    options |= {"differ": differ, "same": same or None}
    options |= {"each": {p.label: p.settings for p in parts if p.settings} or None}

    def fetch(work: Path) -> tuple[Path, dict]:
        with tempfile.TemporaryDirectory(dir=work.parent, ignore_cleanup_errors=True) as place:
            read = _read_all(parts, Path(place), settings, progress)
            file, meta = _under_each_other(
                read, work, source, source_column or SOURCE_COLUMN, differ, same or {}, progress
            )
            return file, meta | {"chosen": sorted(settings)}

    return data.add_table(
        store,
        name,
        fetch,
        like=like,
        options=options,
        types=types,
        accept_blanks=accept_blanks,
        own_types=own_types,
        progress=progress,
        ask=False,
        place=place,
        keep_test_rows=keep_test_rows,
    )


class _Read(NamedTuple):
    part: Part
    rows: pl.LazyFrame
    meta: dict
    types: dict[str, str]
    count: int


def _read_all(parts: list[Part], place: Path, settings: dict, progress: Progress) -> list[_Read]:
    out = []
    for at, part in enumerate(parts):
        work = place / str(at)
        work.mkdir()

        def say(stage: str, share: float | None = None, label: str = part.label, at: int = at) -> None:
            progress(f"{label}: {stage}", (at + (share or 0)) / len(parts))

        own = {**settings, **(part.settings or {}), **({"sheet": part.name} if part.name else {})}
        try:
            file, meta = data.read_file(part.path, work, own, say)
            rows = core.scan(file, meta["dialect"]).drop(ROW)
            first = rows.head(FIRST).with_row_index(ROW).collect()
            if not first.height:
                raise PipelineError("it has no data rows.", "empty")
            comma = meta["dialect"].get("separator") == ";"
            types, _ = data.infer_types(first.lazy(), first.height, prefer_comma=comma)
            if "header_row" not in own and meta.get("header") and data._header_is_data(meta["header"], types):
                raise data._ask_names(meta["header"])
            count = rows.select(pl.len()).collect(engine="streaming").item()
        except PipelineError as error:
            raise PipelineError(f"{part.label}: {error}", error.code, error.details) from error
        except pl.exceptions.PolarsError as error:
            raise PipelineError(
                f"{part.label} could not be read: {data._first_line(error)}.", "unreadable"
            ) from error
        out.append(_Read(part, rows, meta, types, count))
    return out


def differences(columns: dict[str, dict[str, str]]) -> list[dict]:
    """Which parts have other columns than most, and which columns have another kind there. `columns` holds the types of
    each part by its label."""
    layouts = [frozenset(c) for c in columns.values()]
    usual = max(layouts, key=layouts.count)
    out = []
    for label, types in columns.items():
        lacks, more = (
            [c for c in _order_of(columns, usual) if c not in types],
            [c for c in types if c not in usual],
        )
        if lacks or more:
            out.append({"part": label, "lacks": lacks, "more": more})
    return out


def _order_of(columns: dict[str, dict[str, str]], wanted: frozenset[str]) -> list[str]:
    return [c for c in next(t for t in columns.values() if frozenset(t) == wanted) if c in wanted]


def other_kinds(columns: dict[str, dict[str, str]]) -> list[str]:
    """Columns that are numbers in most parts and text in a few, in sentences."""
    said = []
    for column in dict.fromkeys(c for types in columns.values() for c in types):
        there = {label: _kind(types[column]) for label, types in columns.items() if column in types}
        kinds = list(there.values())
        usual = max(kinds, key=kinds.count)
        if odd := [label for label, kind in there.items() if kind != usual]:
            found = ", ".join(f"{there[label]} in {label}" for label in odd[:3])
            said.append(
                f"'{column}' is {found}{' and others' if len(odd) > 3 else ''}, and {usual} in the rest."
            )
    return said


def _kind(kind: str) -> str:
    if kind in core.NUMERIC_TYPES:
        return "a number"
    if kind in core.DATE_TYPES:
        return "a date"
    return "yes or no" if kind == "boolean" else "text"


def _ask_differ(found: list[dict], twice: list[list[str]], renamed: dict[str, str], of: int) -> PipelineError:
    said = [f"{' and '.join(labels)} are the same file" for labels in twice]
    for one in found[:3]:
        words = [f"has no {', '.join(one['lacks'][:5])}"] if one["lacks"] else []
        words += (
            [
                f"has {', '.join(one['more'][:5])}, which {'the other lacks' if of == 2 else 'most others lack'}"
            ]
            if one["more"]
            else []
        )
        said.append(f"{one['part']} {' and '.join(words)}")
    more = f"; and {len(found) - 3} more differ" if len(found) > 3 else ""
    hint = (
        f" Perhaps the same: {', '.join(f'{a} and {b}' for a, b in renamed.items())} (same)."
        if renamed
        else ""
    )
    return PipelineError(
        f"The parts are not alike. {'; '.join(said)}{more}.{hint} Put them together all the same, with blanks where a "
        "part has no such column (differ = keep), or leave a part out.",
        "parts_differ",
        [*found, *({"same_file": labels} for labels in twice), *([{"renamed": renamed}] if renamed else [])],
    )


def _under_each_other(
    read: list[_Read],
    work: Path,
    source: str,
    source_column: str,
    differ: str | None,
    same: dict[str, str],
    progress: Progress,
) -> tuple[Path, dict]:
    columns = {r.part.label: {same.get(c, c): t for c, t in r.types.items()} for r in read}
    if clash := next((r for r in read if len(columns[r.part.label]) < len(r.types)), None):
        raise PipelineError(
            f"{clash.part.label} has both names of a column that you called the same.", "exists"
        )
    found = differences(columns)
    twice = _twice(read)
    if (found or twice) and differ != KEEP:
        raise _ask_differ(found, twice, {} if same else likely_renamed(columns, found), len(read))
    names = list(dict.fromkeys(c for types in columns.values() for c in types))
    column, copy = source_column, 2
    while column in names:
        column, copy = f"{source_column} ({copy})", copy + 1
    part_column = column
    frames = [
        r.rows.rename(lambda c: same.get(c, c)).with_columns(pl.lit(r.part.label).alias(column)) for r in read
    ]
    kinds: dict[str, set] = {}
    for frame in frames:
        for name, dtype in frame.collect_schema().items():
            kinds.setdefault(name, set()).add(dtype)
    mixed = [c for c, k in kinds.items() if len(k) > 1 and not all(d.is_numeric() for d in k)]
    frames = [
        f.with_columns(pl.col(c).cast(pl.String) for c in mixed if c in f.collect_schema()) for f in frames
    ]
    progress("Putting the parts under each other")
    # Decimal marks can differ between parts, but a column has one type.
    pl.concat(frames, how="diagonal_relaxed").select(*names, column).sink_parquet(work / "source.parquet")
    notes = [
        f"One table from {len(read)} parts. The column {column} names the part of each row. Models leave it out, because "
        "new rows come from other files."
    ]
    if found:
        notes += [
            f"{one['part']} has no {', '.join(one['lacks'])}. Blank there." for one in found if one["lacks"]
        ]
    notes += other_kinds(columns)
    for r in read:
        notes += [f"{r.part.label}: {n}" for n in r.meta["notes"] if not n.startswith("Read sheet")]
    files = [
        {
            "name": r.part.label,
            "sha256": r.meta["source"]["sha256"],
            "rows": r.count,
            "file": r.part.path.name,
        }
        for r in read
    ]
    shas = {f["sha256"] for f in files}
    size = sum(p.stat().st_size for p in {r.part.path for r in read})
    sha = next(iter(shas)) if len(shas) == 1 else digest([[f["name"], f["sha256"]] for f in files], 64)
    meta = data.new_meta(source, sha, size, {}, notes)
    meta["source"] |= {"files": files, "origins": {s: [] for s in sorted(shas)}, "part_column": part_column}
    for kind in ("titles", "codes"):  # what the files say about their columns, where they agree
        told: dict[str, list] = {}
        for r in read:
            for column, what in r.meta["source"].get(kind, {}).items():
                told.setdefault(same.get(column, column), []).append(what)
        if agreed := {c: w[0] for c, w in told.items() if all(one == w[0] for one in w)}:
            meta["source"][kind] = agreed
    return work / "source.parquet", meta


def _twice(read: list[_Read]) -> list[list[str]]:
    seen: dict[tuple, list[str]] = {}
    for r in read:
        seen.setdefault((r.meta["source"]["sha256"], r.part.name), []).append(r.part.label)
    return [labels for labels in seen.values() if len(labels) > 1]


def likely_renamed(columns: dict[str, dict[str, str]], found: list[dict]) -> dict[str, str]:
    """Names in a part that may be other names of what it lacks: {name there: name in the others}."""
    from .similar import same_column

    out: dict[str, str] = {}
    for one in found:
        types = columns[one["part"]]
        others = {c: t for label, ts in columns.items() if label != one["part"] for c, t in ts.items()}
        for name in one["more"]:
            fits = [
                c for c in one["lacks"] if _kind(types[name]) == _kind(others[c]) and same_column(name, c)
            ]
            if len(fits) == 1 and fits[0] not in out.values():
                out[name] = fits[0]
    return out


def import_each(
    store: Store, parts: list[Part], names: list[str], *, progress: Progress = silent, **options
) -> list[dict]:
    """One table per part. One that cannot be read stops the rest, and the message says how far it came."""
    added: list[dict] = []
    for at, (part, name) in enumerate(zip(parts, names, strict=True)):

        def say(stage: str, share: float | None = None, label: str = part.label, at: int = at) -> None:
            progress(f"{label}: {stage}", (at + (share or 0)) / len(parts))

        try:
            sheet = {"sheet": part.name} if part.name else {}
            added.append(data.import_table(store, part.path, name, **{**options, **sheet}, progress=say))
        except PipelineError as error:
            so_far = ", ".join(a["table"] for a in added) or "none"
            raise PipelineError(
                f"{part.label}: {error} Added before it: {so_far}.", error.code, error.details
            ) from error
    return added
