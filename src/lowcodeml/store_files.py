"""The stored rows of a project. No other module knows whether they lie in a Parquet or in a DuckDB file.

A place is a path without an ending, such as data/<id>/source. `write` puts rows there in the form that the project
uses, `find` gives the file. A stored file is never changed or replaced, so any number of programs can read it. New
rows get a new place.

A DuckDB file holds the rows in `table_rows`, and in `ithax_rows` the exact names and types. DuckDB has no word for
some types, such as labels in a fixed order, and tells no column `x` from `X`.

A project can come from somebody else, so its files are not trusted: a view in a DuckDB file could read any file of
the user. `_about` lets only a file through that holds these two plain tables.
"""

from __future__ import annotations

import contextlib
import errno
import functools
import hashlib
import io
import itertools
import json
import os
import shutil
import threading
import uuid
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import duckdb
import numpy as np
import polars as pl
import psutil
from polars.io.plugins import register_io_source

from . import portable as core
from .portable import PipelineError
from .project import Store, file_lock, patiently, replace

FORMS = {"duckdb": ".duckdb", "parquet": ".parquet"}
BLOCK = 122_880  # rows that DuckDB keeps together
FIRST = 10 * 2048  # rows that are read before all others
STEP = 4 * BLOCK  # rows at a time when a DuckDB file is read bit by bit
CELLS = 30_000_000  # values that are written together. More would not fit in the memory below for very wide tables
MEMORY = 2**30  # what DuckDB may use while it writes
MORE_MEMORY = 4 * MEMORY  # the same where the computer has it to spare. It halves the time for a large table
_PLACE = "__place"
SMALL = 500_000  # bytes. Below this a file gets small blocks, else 100 rows would take 0.8 MB
FEW = 2_000_000  # values. Up to here a small file is written by the DuckDB that already runs


# ---- where rows lie


def form(store: Store) -> str:
    """How the project stores new rows. A project from before there was a choice has Parquet files."""
    return store.manifest().get("storage", "parquet")


def is_changed(file: Path, sha256: str) -> bool:
    """Whether a file is another one than its checksum says. Read once, and again only when it was written since."""
    return _sum(*_state(file)) != sha256


def rows_changed(file: Path, sha256: str) -> bool:
    """The same for a file that the app wrote, by its rows, because a conversion writes the file anew."""
    refuse_log(file)
    try:
        return rows_sha256(file) != sha256
    except (pl.exceptions.PolarsError, duckdb.Error, PipelineError):  # cut off, or a file of somebody else
        return True


@functools.lru_cache(maxsize=256)
def _sum(path: str, _changed: int, _size: int) -> str:
    return core.sha256_file(path)


def find(place: Path) -> Path | None:
    """The file with the rows of a place, in either form. Takes the place, or a file name with one of the endings.

    While a project is converted there can be two. The older one goes soon, so this gives the newer one."""
    if place.suffix in FORMS.values():
        place = place.with_suffix("")
    files = [f for ending in FORMS.values() if (f := place.with_name(place.name + ending)).is_file()]
    return max(files, key=_written) if len(files) > 1 else next(iter(files), None)


def _written(file: Path) -> int:
    try:
        return file.stat().st_mtime_ns
    except FileNotFoundError:
        return 0


def _there(path: Path) -> Path:
    """The file of a place, also when it was moved to the other form since somebody looked."""
    return path if path.is_file() else find(path) or path


def _is_duckdb(path: Path) -> bool:
    with open(path, "rb") as handle:
        return handle.read(12)[8:] == b"DUCK"


def ours(path: Path) -> bool:
    """Whether a DuckDB file holds the rows of one table, written here, and nothing else."""
    try:
        return bool(_about(*_state(path)))
    except (duckdb.Error, PipelineError):
        return False


def _again(work: Callable) -> Callable:
    """Look once more when the file is gone that was found: a conversion has just put the other form there."""

    @functools.wraps(work)
    def twice(*given: Any, **more: Any) -> Any:
        try:
            return work(*given, **more)
        except (OSError, duckdb.Error, pl.exceptions.PolarsError):
            return work(*given, **more)

    return twice


# ---- reading


def scan(path: Path, *, exact: bool = False) -> pl.LazyFrame:
    """The rows of a stored file, read when they are needed. Exact decimals come as Float64, which everything can
    calculate with, unless `exact` asks for them as they are stored: for SQL, files and copies."""
    return _scan(path) if exact else core.widened(_scan(path))


def _scan(path: Path) -> pl.LazyFrame:
    if not _is_duckdb(path := _there(path)):
        return pl.scan_parquet(path, glob=False)

    def some(
        columns: list[str] | None, predicate: pl.Expr | None, most: int | None, _size: int | None
    ) -> Iterator[pl.DataFrame]:
        if not _is_duckdb(now := _there(path)):  # converted since
            part = read(now, columns, exact=True).head(most)
            yield part if predicate is None else part.filter(predicate)
            return
        with _opened(now) as rows:
            wanted = rows.height if most is None else min(most, rows.height)
            # Whoever only looks for the first value is done after a small piece.
            ends = [min(FIRST, wanted), *range(STEP, wanted, STEP), wanted]
            for start, end in itertools.pairwise([0, *dict.fromkeys(ends)] if wanted else [0, 0]):
                part = rows.read(columns, start, end)
                yield part if predicate is None else part.filter(predicate)

    return register_io_source(some, schema=schema(path, exact=True), is_pure=True)


def scan_source(path: Path, dialect: dict | None = None) -> pl.LazyFrame:
    """The rows of an imported file, numbered from 0. It is a text file or a stored file."""
    if path.suffix != FORMS["duckdb"]:
        return core.scan(path, dialect)
    return scan(path, exact=True).with_row_index(core.ROW).with_columns(pl.col(core.ROW).cast(pl.Int64))


@_again
def read(path: Path, columns: list[str] | None = None, *, exact: bool = False) -> pl.DataFrame:
    """The rows of a stored file at once. `exact` is that of `scan`."""
    df = _read(path, columns)
    return df if exact else core.widened(df)


def _read(path: Path, columns: list[str] | None) -> pl.DataFrame:
    if not _is_duckdb(path := _there(path)):
        return pl.read_parquet(path, columns=columns, glob=False)
    with _opened(path) as rows:
        return rows.read(columns).rechunk()  # in one piece, so that sums agree to the last digit


@_again
def at(rows: Path | pl.LazyFrame, places: pl.Series, columns: list[str], clocks: bool = True) -> pl.DataFrame:
    """A few rows by their places, counted from 0, in the order of `places`. From a DuckDB file only the parts around
    them are read. Everything else is read whole. `clocks` is that of `core.widened`."""
    order = pl.DataFrame({_PLACE: places.cast(pl.Int64)})
    if isinstance(rows, Path) and _is_duckdb(path := _there(rows)):
        with _opened(path) as opened:
            found = core.widened(opened.at(places, columns), clocks)
    else:
        lf = core.widened(scan(rows, exact=True), clocks) if isinstance(rows, Path) else rows
        lf = lf.select(columns).with_row_index(_PLACE).with_columns(pl.col(_PLACE).cast(pl.Int64))
        found = lf.filter(pl.col(_PLACE).is_in(order[_PLACE].implode())).collect(engine="streaming")
    return order.join(found, on=_PLACE, how="left", maintain_order="left").drop(_PLACE)


@_again
def schema(path: Path, *, exact: bool = False) -> pl.Schema:
    """Names and types of the columns. `exact` is that of `scan`."""
    if not _is_duckdb(path := _there(path)):
        types = pl.scan_parquet(path, glob=False).collect_schema()  # brackets in a name are no pattern
    else:
        types = pl.Schema(_about(*_state(path))[0])
    if exact:
        return types
    return core.widened(pl.DataFrame(schema=types)).schema


@_again
def count(path: Path) -> int:
    """The number of rows."""
    if not _is_duckdb(path := _there(path)):
        return pl.scan_parquet(path, glob=False).select(pl.len()).collect().item()
    return _about(*_state(path))[2]


def _state(path: Path) -> tuple[str, int, int]:
    refuse_log(path)
    found = path.stat()
    return str(path), found.st_mtime_ns, found.st_size


@functools.lru_cache(maxsize=256)
def _about(path: str, _changed: int, _size: int) -> tuple[pl.Schema, dict[str, str], int]:
    """The true names and types, the name of each column inside the file, and the number of rows."""
    with _attached(Path(path)) as (connection, name):
        try:
            inside = _columns(connection, name)
            blob, names, height = connection.execute(
                f"SELECT types, names, height FROM {name}.main.ithax_rows"
            ).fetchone()
            types, names = pl.read_ipc(io.BytesIO(blob)).schema, json.loads(names)
            found = connection.execute(f"SELECT count(*) FROM {name}.main.table_rows").fetchone()[0]
            if (names, height) != (inside, found) or len(types) != len(names):
                raise ValueError
        except (
            *(TypeError, ValueError, OSError, RecursionError),
            *(pl.exceptions.PolarsError, pl.exceptions.PanicException),
        ) as error:
            raise PipelineError(
                f"{Path(path).name} is no file that this app wrote, or somebody changed it. It is not read, because "
                "a database file can hold commands that read other files.",
                "integrity",
            ) from error
    return types, dict(zip(types, names, strict=True)), height


def _columns(connection: duckdb.DuckDBPyConnection, name: str) -> list[str]:
    """The columns of `table_rows` in a file with just the two tables that `_fill` makes. Anything that does work when
    it is read, a view or a column with a formula, is refused before it is touched. Other things in a file, such as
    its own functions, are never called."""
    ask = f"SELECT %s FROM %s WHERE database_name = '{name}'"
    if connection.execute(ask % ("1", "duckdb_views()") + " AND NOT internal").fetchall():
        raise ValueError
    tables = connection.execute(ask % ("schema_name, table_name", "duckdb_tables()")).fetchall()
    if sorted(tables) != [("main", "ithax_rows"), ("main", "table_rows")]:
        raise ValueError
    columns = connection.execute(
        ask % ("table_name, column_name, is_generated", "duckdb_columns()") + " ORDER BY column_index"
    ).fetchall()
    if any(worked_out for *_, worked_out in columns):
        raise ValueError
    return [column for table, column, _ in columns if table == "table_rows"]


class _Rows:
    """The rows of one open DuckDB file."""

    def __init__(self, path: Path, connection: duckdb.DuckDBPyConnection, name: str):
        self.types, self.names, self.height = _about(*_state(path))
        self.connection, self.table = connection, f"{name}.main.table_rows"

    def read(self, columns: list[str] | None = None, start: int = 0, end: int | None = None) -> pl.DataFrame:
        columns = list(self.types) if columns is None else list(dict.fromkeys(columns))
        if missing := [c for c in columns if c not in self.types]:
            raise pl.exceptions.ColumnNotFoundError(f'unable to find column "{missing[0]}"')
        end = self.height if end is None else end
        if not columns:
            return pl.DataFrame(height=end - start)
        where = "" if (start, end) == (0, self.height) else f" WHERE rowid >= {start} AND rowid < {end}"
        asked = ", ".join(self._asked(columns))
        return self._typed(
            pl.DataFrame(self.connection.sql(f"SELECT {asked} FROM {self.table}{where}")), columns
        )

    def at(self, places: pl.Series, columns: list[str]) -> pl.DataFrame:
        """The rows at these places in any order, with their place in front."""
        asked = ", ".join(["rowid", *self._asked(columns)])
        # A list inside IN (...) makes DuckDB read far more than a list that is joined.
        wanted = f"SELECT unnest([{', '.join(map(str, places))}]::BIGINT[])"
        df = pl.DataFrame(self.connection.sql(f"SELECT {asked} FROM {self.table} WHERE rowid IN ({wanted})"))
        return self._typed(df[:, 1:], columns).insert_column(0, df.to_series(0).alias(_PLACE))

    def _asked(self, columns: list[str]) -> list[str]:
        return [f"{quoted(self.names[c])} AS c{i}" for i, c in enumerate(columns)]

    def _typed(self, df: pl.DataFrame, columns: list[str]) -> pl.DataFrame:
        """With the true names and types."""
        df.columns = columns
        changed = {c: t for c, t in zip(columns, df.dtypes, strict=True) if t != self.types[c]}
        return df.with_columns(_as_was(c, t, self.types[c]) for c, t in changed.items()) if changed else df


def _as_was(column: str, now: pl.DataType, was: pl.DataType) -> pl.Expr:
    value = pl.col(column)
    if isinstance(now, pl.Datetime) and isinstance(was, pl.Datetime) and was.time_zone:
        value = value.dt.convert_time_zone(was.time_zone)
    return value.cast(was)


@contextlib.contextmanager
def _opened(path: Path) -> Iterator[_Rows]:
    with _attached(path) as (connection, name):
        yield _Rows(path, connection, name)


# Starting DuckDB takes about 17 ms, opening one more file in it 1 ms. So each process starts it once.
_engines: dict[int, duckdb.DuckDBPyConnection] = {}
_writers: dict[int, duckdb.DuckDBPyConnection] = {}
_STARTING, _WRITING = threading.Lock(), threading.Lock()
_numbers = itertools.count()


def _engine() -> duckdb.DuckDBPyConnection:
    with _STARTING:
        if os.getpid() not in _engines:
            _engines[os.getpid()] = duckdb.connect(config=_settings(threads=pl.thread_pool_size()))
        return _engines[os.getpid()].cursor()


def _settings(**more: Any) -> dict[str, Any]:
    return {"autoinstall_known_extensions": False, "autoload_known_extensions": False, **more}


def _attach(connection: duckdb.DuckDBPyConnection, path: Path, name: str) -> None:
    refuse_log(path)
    connection.execute(f"ATTACH {text(path)} AS {name} (READ_ONLY)")


def change_log(path: Path) -> Path | None:
    """The changes that another program made to a DuckDB file and has not put into it yet. DuckDB carries them out when
    it opens the file, before anybody can look at them."""
    return next((f for f in path.parent.iterdir() if f.name.startswith(f"{path.name}.wal")), None)


def refuse_log(path: Path) -> None:
    """The app closes its files completely, so changes beside a stored file are never its own."""
    if path.suffix == FORMS["duckdb"] and (log := change_log(path)):
        raise PipelineError(
            f"{path.name} has changes beside it that this app did not make, in {log.name}, so it is not read. If you "
            "know that they are not needed, move that file away.",
            "integrity",
        )


@contextlib.contextmanager
def _attached(path: Path) -> Iterator[tuple[duckdb.DuckDBPyConnection, str]]:
    connection, name = _engine(), f"file_{next(_numbers)}"
    try:
        _attach(connection, path, name)
        try:
            yield connection, name
        finally:
            connection.execute(f"DETACH {name}")  # Windows deletes no file that is open
    finally:
        connection.close()


def save_as(rows: pl.LazyFrame, out: Path) -> None:
    """Write rows to a file that somebody takes away: .csv, .parquet or .duckdb."""
    if out.suffix == ".csv":
        rows.sink_csv(out, include_bom=True)  # without the mark, Excel misreads letters such as ø
    elif out.suffix == ".parquet":
        rows.sink_parquet(out)
    else:
        work = out.with_name(f"{out.name}-{uuid.uuid4().hex}")
        work.mkdir()
        try:
            rows.sink_parquet(work / "rows.parquet", compression="lz4")
            made = _to_duckdb(work / "rows.parquet", work)
            if made is None:
                raise PipelineError(
                    "A DuckDB file cannot hold this table exactly. Save it as Parquet.", "unsupported"
                )
            made.replace(out)
        finally:
            shutil.rmtree(work, ignore_errors=True)


# ---- SQL


@_again
def query_of(connection: duckdb.DuckDBPyConnection, path: Path, hidden: list[str] = ()) -> str:
    """A query for all rows of a stored file without the `hidden` columns, for a view in this connection. Call it
    before the connection is locked: a DuckDB file is opened here, for reading."""
    if not _is_duckdb(path := _there(path)):
        without = f" EXCLUDE ({', '.join(map(quoted, hidden))})" if hidden else ""
        return f"SELECT *{without} FROM read_parquet({text(path)})"
    inside = _about(*_state(path))[1]
    name = f"file_{uuid.uuid4().hex}"
    _attach(connection, path, name)
    taken = {inside[c].lower() for c in inside if c.lower() != "rowid"}
    columns = [
        f"{quoted(kept)} AS {quoted(c)}" if c.lower() == "rowid" and c.lower() not in taken else quoted(kept)
        for c, kept in inside.items()
        if c not in hidden
    ]
    return f"SELECT {', '.join(columns)} FROM {name}.main.table_rows"


def quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def text(value: Path | str) -> str:
    return "'" + Path(value).as_posix().replace("'", "''") + "'"


# ---- writing


def write(store: Store, rows: pl.DataFrame | pl.LazyFrame, place: Path) -> Path:
    """Write rows in the form that the project uses, and return the file. Until it is complete nobody sees it.

    When another program was faster with the same place, its file stays and this one is thrown away."""
    with _work(store) as work:
        file = work / "rows.parquet"
        quick = "lz4" if form(store) == "duckdb" else "zstd"  # nobody keeps a file on its way into DuckDB
        if isinstance(rows, pl.DataFrame):
            rows.write_parquet(file, compression=quick, row_group_size=together(rows.width))
        else:
            rows.sink_parquet(file, compression=quick, row_group_size=together(len(rows.collect_schema())))
        return _keep(file, place, work, form(store))


def take(store: Store, file: Path, place: Path) -> Path:
    """Make a finished Parquet or DuckDB file of ours the stored rows of a place, in the form that the project uses.
    The file is moved, and may already lie at the place."""
    with _work(store) as work:
        given = work / f"given{file.suffix}"
        replace(file, given)
        if not _is_duckdb(given):
            return _keep(given, place, work, form(store))
        return (
            _name_it(given, place, "duckdb")
            if form(store) == "duckdb"
            else write(store, scan(given, exact=True), place)
        )


def change(store: Store, file: Path) -> Path:
    """Put the rows of a stored file into the form that the project uses, beside the old file, which `let_go` removes.
    Gives the file that holds the rows from now on: still the old one, when a DuckDB file cannot hold them."""
    wanted = file.with_suffix(FORMS[form(store)])
    if file == wanted:
        return file
    refuse_log(wanted)
    with _work(store) as work:
        made = work / f"rows{wanted.suffix}"
        if not wanted.exists():
            if wanted.suffix == FORMS["parquet"]:
                scan(file, exact=True).sink_parquet(made, row_group_size=together(len(schema(file))))
            elif found := _to_duckdb(file, work):
                made = found
            else:
                return file
            if rows_sha256(made) != rows_sha256(file):
                raise PipelineError(
                    "The rows did not come back as they were, so the old file stays.", "storage"
                )
            with open(made, "r+b") as handle:  # on the disk before the old file goes, in case the power fails
                os.fsync(handle.fileno())
        with file_lock(store.path / ".lock"):  # nobody frees disk space meanwhile
            if not file.exists():
                raise FileNotFoundError(file)
            if wanted.exists():
                os.utime(wanted)  # from now on it is the newer one, see `find`
            else:
                give_name(made, wanted)
    return wanted


def let_go(store: Store, file: Path) -> bool:
    """Remove the old file of a place that has its rows in the other form too. Not on Windows while somebody reads it:
    then it stays beside the new one until the next time."""
    with file_lock(store.path / ".lock"):
        if all(file.with_suffix(ending).is_file() for ending in FORMS.values()):
            with contextlib.suppress(PermissionError):
                file.unlink()
    return not file.exists()


@contextlib.contextmanager
def _work(store: Store) -> Iterator[Path]:
    work = store.path / ".tmp" / uuid.uuid4().hex
    work.mkdir(parents=True)
    try:
        yield work
    finally:
        shutil.rmtree(work, ignore_errors=True)


def together(columns: int) -> int:
    """How many rows are written together, in either form."""
    return min(BLOCK, max(2048, CELLS // max(columns, 1) // 2048 * 2048))


def _keep(file: Path, place: Path, work: Path, wanted: str) -> Path:
    if wanted == "duckdb" and (made := _to_duckdb(file, work)):
        return _name_it(made, place, "duckdb")
    return _name_it(file, place, "parquet")  # also a table that a DuckDB file cannot hold


def _name_it(file: Path, place: Path, kind: str) -> Path:
    if there := find(place):
        return there
    to = place.with_name(place.name + FORMS[kind])
    refuse_log(to)
    return give_name(file, to)


def _to_duckdb(file: Path, work: Path) -> Path | None:
    """The rows of a Parquet file as a DuckDB file. None when DuckDB cannot hold them just as they are, such as whole
    numbers of 128 bits."""
    types, height = schema(file, exact=True), count(file)
    if not types:
        return None
    file = _in_pieces(file, together(len(types)), work)
    for threads in (min(8, os.cpu_count() or 1), 1):  # one thread needs the least memory
        made = work / f"rows-{threads}.duckdb"
        try:
            _fill(file, made, types, height, work, threads)
            if _reads_back(file, made, types, height):
                return made
            return None
        except duckdb.OutOfMemoryException:
            continue
        except (duckdb.Error, pl.exceptions.PolarsError) as error:
            if is_full(error):
                raise
            return None
    return None


def _in_pieces(file: Path, size: int, work: Path) -> Path:
    """The same rows in pieces as large as those of the DuckDB file. DuckDB fills its own pieces from other ones twice:
    that takes more than twice the time and leaves a file of twice the size."""
    with contextlib.closing(_engine()) as connection:
        pieces = connection.execute(
            f"SELECT DISTINCT row_group_id, row_group_num_rows FROM parquet_metadata({text(file)}) ORDER BY 1"
        ).fetchall()
    if all(rows == size for _, rows in pieces[:-1]):
        return file
    other = work / "pieces.parquet"
    pl.scan_parquet(file, glob=False).sink_parquet(other, compression="lz4", row_group_size=size)
    return other


def is_full(error: BaseException) -> bool:
    """Whether something failed because the disk is full."""
    said = str(error).lower()
    return getattr(error, "errno", None) == errno.ENOSPC or any(
        words in said for words in ("no space left", "not enough space", "disk full", "os error 112")
    )


def _fill(file: Path, made: Path, types: pl.Schema, height: int, work: Path, threads: int) -> None:
    small = file.stat().st_size < SMALL
    empty = io.BytesIO()
    pl.DataFrame(schema=types).write_ipc(empty)
    names = _inside(list(types))
    columns = ", ".join(f"#{i} AS {quoted(name)}" for i, name in enumerate(names, 1))
    # The older version of the format costs nothing, and DuckDB from 1.4 on can open the file.
    options = [f"ROW_GROUP_SIZE {together(len(types))}", "STORAGE_VERSION 'v1.4.0'"]
    if small:
        options.append("BLOCK_SIZE 16384")
    # A small file can still hold many equal rows, and those need memory.
    started = small and height * len(types) <= FEW
    with _writer() if started else _own_engine(work, threads) as connection:
        connection.execute(f"ATTACH {text(made)} AS made ({', '.join(options)})")
        try:
            connection.execute(
                f"CREATE TABLE made.table_rows AS SELECT {columns} FROM read_parquet({text(file)})"
            )
            connection.execute(
                "CREATE TABLE made.ithax_rows (version INTEGER, types BLOB, names VARCHAR, height BIGINT)"
            )
            connection.execute(
                "INSERT INTO made.ithax_rows VALUES (1, ?, ?, ?)",
                [empty.getvalue(), json.dumps(names, ensure_ascii=False), height],
            )
        finally:
            connection.execute("DETACH made")


@contextlib.contextmanager
def _writer() -> Iterator[duckdb.DuckDBPyConnection]:
    """A DuckDB that keeps running and writes one small file after the other. It has a single connection: with others
    beside it, DuckDB can put off closing a file, and then leaves changes beside it."""
    with _WRITING:
        me = os.getpid()
        if me not in _writers:
            _writers[me] = duckdb.connect(config=_settings(threads=pl.thread_pool_size()))
        try:
            yield _writers[me]
        except BaseException:  # after some faults, such as a full disk, it refuses everything
            _writers.pop(me).close()
            raise


def _own_engine(work: Path, threads: int) -> duckdb.DuckDBPyConnection:
    """DuckDB with a limit for its memory, for one large file."""
    from .folds import free_memory

    least = min(MEMORY, psutil.virtual_memory().total // 2)
    memory = int(max(least, min(MORE_MEMORY, free_memory() / 2))) // 2**20
    settings = _settings(memory_limit=f"{memory}MiB", threads=threads, temp_directory=str(work / "spill"))
    return duckdb.connect(config=settings)


def _inside(names: list[str]) -> list[str]:
    """Names that DuckDB can tell apart. It calls the number of a row `rowid`."""
    taken, out = {"rowid"}, []
    for name in names:
        free = (f"{name or 'column'}_{i}" if i else name or "column" for i in itertools.count())
        out.append(next(n for n in free if n.lower() not in taken))
        taken.add(out[-1].lower())
    return out


def _reads_back(file: Path, made: Path, types: pl.Schema, height: int) -> bool:
    """Whether the first and last rows come back with the same types and values."""
    before, ends = pl.scan_parquet(file, glob=False), {0, max(height - 100, 0)}
    with _opened(made) as rows:
        if rows.types != types or rows.height != height:
            return False
        found = rows.connection.sql(f"SELECT count(*) FROM {rows.table}").fetchall()[0][0]
        return found == height and all(
            rows.read(None, at, min(at + 100, height)).equals(before.slice(at, 100).collect()) for at in ends
        )


def give_name(new: Path, to: Path) -> Path:
    """Give a finished file its name, but never over another file: that one holds the same rows and stays."""
    try:
        if os.name == "nt":
            patiently(lambda: os.rename(new, to))  # refuses a name that is taken
        else:
            os.link(new, to)
            new.unlink()
    except FileExistsError:
        new.unlink(missing_ok=True)
    except OSError:  # a drive that knows no second name for a file
        if to.exists():
            new.unlink(missing_ok=True)
        else:
            replace(new, to)
    return to


# ---- what makes rows the same rows


def rows_sha256(rows: Path | pl.DataFrame) -> str:
    """A checksum of names, types and values in their order. Neither the form, the file, the computer nor the size of
    the pieces changes it. A table that the app made is known by it.

    What goes in is written down here and starts with a version, because the ids of tables depend on it."""
    return _rows_sum(*_state(rows)) if isinstance(rows, Path) else _sum_of(rows)


@functools.lru_cache(maxsize=256)
def _rows_sum(path: str, _changed: int, _size: int) -> str:
    return _sum_of(Path(path))


def _sum_of(rows: Path | pl.DataFrame) -> str:
    types = schema(rows, exact=True) if isinstance(rows, Path) else rows.schema
    height = count(rows) if isinstance(rows, Path) else rows.height
    names, sums = list(types), []
    many = max(1, min(len(names), 20_000_000 // max(height, 1)))  # columns that are in memory together
    with ThreadPoolExecutor(pl.thread_pool_size()) as pool:
        for at in range(0, len(names), many):
            part = names[at : at + many]
            df = read(rows, part, exact=True) if isinstance(rows, Path) else rows.select(part)
            sums += pool.map(_column_sum, [df[c] for c in part])
    head = ["ithax-rows-1", height, [[c, _kind(t)] for c, t in types.items()]]
    whole = hashlib.sha256(json.dumps(head, ensure_ascii=False).encode())
    for one in sums:
        whole.update(one)
    return whole.hexdigest()


def _kind(t: pl.DataType) -> list:
    """Our own words for types. Another version of Polars may print them in another way."""
    match t:
        case pl.Enum():
            return ["enum", t.categories.to_list()]
        case pl.Struct():
            return ["struct", [[f.name, _kind(f.dtype)] for f in t.fields]]
        case pl.List():
            return ["list", _kind(t.inner)]
        case pl.Array():
            return ["array", t.size, _kind(t.inner)]
        case pl.Datetime():
            return ["datetime", t.time_unit, t.time_zone]
        case pl.Duration():
            return ["duration", t.time_unit]
        case pl.Decimal():
            return ["decimal", t.precision, t.scale]
    return [t.base_type().__name__.lower()]


def _column_sum(values: pl.Series) -> bytes:
    found = hashlib.sha256()
    for at in range(0, len(values), BLOCK):
        _feed(found, values.slice(at, BLOCK))
    return found.digest()


def _feed(found: Any, values: pl.Series) -> None:
    present = values.is_not_null()
    found.update(len(values).to_bytes(8, "little") + np.packbits(present.to_numpy()).tobytes())
    values = values.filter(present).rechunk()
    if not len(values) or values.dtype == pl.Null:
        return
    if isinstance(values.dtype, pl.Array):
        values = values.arr.to_list()
    kind = values.dtype
    if isinstance(kind, pl.List):
        lengths = values.list.len()
        found.update(_plain(lengths))
        _feed(found, values.filter(lengths > 0).explode())
    elif isinstance(kind, pl.Struct):
        for field in kind.fields:
            _feed(found, values.struct.field(field.name))
    elif kind == pl.Binary:
        found.update(_plain(values.bin.size()) + b"".join(values.to_list()))
    elif isinstance(kind, pl.Enum | pl.Decimal) or kind in (pl.String, pl.Categorical, pl.Int128):
        values = values.cast(pl.String)
        found.update(_plain(values.str.len_bytes()) + values.str.join("").item().encode())
    elif kind == pl.Boolean:
        found.update(np.packbits(values.to_numpy()).tobytes())
    else:
        numbers = values.to_physical().to_numpy()
        found.update(numbers.astype(numbers.dtype.newbyteorder("<")).tobytes())


def _plain(lengths: pl.Series) -> bytes:
    return lengths.to_numpy().astype("<u4").tobytes()
