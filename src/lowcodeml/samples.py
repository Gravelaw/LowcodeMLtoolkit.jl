"""Rows picked at random from a large table, kept so that a look at them does not read the whole table again.

Counts, averages and shares always come from all rows. How strongly two columns go together hardly changes after some
thousand rows, so that comes from a sample. A sample holds only rows that may be explored: locked test rows are never
in it. The files lie in overviews/, with a name for the exact rows they were taken from, and can be deleted at any time.
"""

from __future__ import annotations

import contextlib
import re
import uuid
from pathlib import Path

import numpy as np
import polars as pl

from . import counted, store_files
from . import data as tables
from .portable import ROW
from .project import Store, digest, replace, write_atomic

ROWS = 200_000  # in random order, so its first rows are a sample too
FEW, ADDED = 1_000, 5_000  # an outcome with fewer rows in a sample gets up to so many more


def folder(store: Store) -> Path:
    place = store.path / "overviews"
    if not place.is_dir():
        place.mkdir(exist_ok=True)
        write_atomic(place / ".gitignore", "*\n")  # can be made again at any time
    return place


def _beside(store: Store, rows: Path) -> Path:
    """Some rows of a filter lie with that filter, so they come and go without the sample of the whole table."""
    return rows.parent if rows.parent.name == "only" else folder(store)


def _name(store: Store, table: str, rows: Path, part: str = "") -> Path:
    key = digest([str(rows.relative_to(store.path).as_posix()), ROWS, part])
    return _beside(store, rows) / f"{table}-{key}.sample"


def _keep(store: Store, rows: pl.DataFrame, place: Path) -> None:
    (store.path / ".tmp").mkdir(exist_ok=True)
    temporary = store.path / ".tmp" / f"{uuid.uuid4().hex}.parquet"
    try:
        rows.write_parquet(temporary, compression="lz4")
        replace(temporary, place)
    except PermissionError:  # Windows: another process finished the same file and reads it
        if not place.exists():
            raise
    finally:
        temporary.unlink(missing_ok=True)


def _remove_others(store: Store, table: str, rows: Path) -> None:
    """Samples of the table as it was before. After a split they would still hold test rows."""
    mine = re.compile(rf"{re.escape(table)}-[0-9a-f]+\.sample")
    now = _name(store, table, rows)
    for file in folder(store).iterdir() if rows.parent.name != "only" else []:
        if mine.fullmatch(file.name) and file != now:
            with contextlib.suppress(OSError):  # Windows: still being read
                file.unlink()
    filters, own = re.compile(rf"{re.escape(table)}-[0-9a-f]+-"), tables.only_of(store, table, rows)
    place = folder(store) / "only"
    for file in place.iterdir() if place.is_dir() and rows.parent != place else []:
        if filters.match(file.name) and not file.name.startswith(own):
            with contextlib.suppress(OSError):
                file.unlink()


def _rows(store: Store, table: str) -> tuple[Path, pl.LazyFrame, int]:
    path, hidden, scope = tables.scoped_file(store, table)
    return path, store_files.scan(path).drop(set(hidden) - {ROW}), scope["total"]


def _at(lf: pl.LazyFrame, places: np.ndarray) -> pl.LazyFrame:
    chosen = pl.Series(np.sort(places), dtype=pl.UInt32).implode()
    return lf.with_row_index("__at").filter(pl.col("__at").is_in(chosen)).drop("__at")


def ready(store: Store, table: str) -> bool:
    """Whether some rows can be had at once: the table is small, or its sample was made."""
    path, _, total = _rows(store, table)
    return total <= ROWS or _name(store, table, path).is_file()


def prepare(store: Store, table: str) -> Path | None:
    """Make the sample of a large table, unless it is there. A small table needs none."""
    path, lf, total = _rows(store, table)
    place = _name(store, table, path)
    if place.is_file():
        return place
    _remove_others(store, table, path)
    if total <= ROWS:
        return None
    picked = np.random.default_rng(0).choice(total, ROWS, replace=False)
    df = _at(lf, picked).collect(engine="streaming")
    _keep(store, df[np.random.default_rng(1).permutation(df.height)], place)
    return place


def some_rows(store: Store, table: str, columns: list[str], most: int) -> pl.DataFrame:
    """At most so many rows, picked at random and the same ones each time, in the order of the table. For an assistant
    a label that only a few people share is blank in them."""
    _, lf, total = _rows(store, table)
    columns = list(dict.fromkeys([ROW, *columns]))
    small = counted.rare(store, table, lf, columns)
    if total <= most:
        return counted.without(lf.select(columns), small).collect(engine="streaming")
    if place := prepare(store, table):
        some = pl.scan_parquet(place, glob=False).head(most).select(columns).collect()
    else:
        picked = np.random.default_rng(0).choice(total, most, replace=False)
        some = _at(lf, picked).select(columns).collect(engine="streaming")
    return counted.without(some.lazy(), small).sort(ROW).collect()


def rare_rows(
    store: Store, table: str, target: str, some: pl.DataFrame, person: str | None = None
) -> tuple[pl.DataFrame | None, dict[str, int]]:
    """More rows of every outcome that `some` holds few of, and how many of each. Only the link of a column with the
    target may read them: two columns that both rise with a rare yes would seem to go together."""
    path, lf, _ = _rows(store, table)
    known = lf.select(pl.col(target).cast(pl.String).alias("value")).drop_nulls()
    sizes = dict(known.group_by("value").len().collect(engine="streaming").iter_rows())
    here = dict(
        some.select(pl.col(target).cast(pl.String).alias("v")).drop_nulls()["v"].value_counts().iter_rows()
    )
    few = sorted(v for v, n in sizes.items() if here.get(v, 0) < min(FEW, n))
    if not few or len(sizes) > 50:
        return None, {}
    place = _name(store, table, path, f"{target}|{person}")
    if not place.is_file():
        parts = []
        for value in few:
            mine = lf.filter(pl.col(target).cast(pl.String) == value)
            seed = pl.col(person).hash(0) if person else pl.col(ROW).hash(0)  # whole people, picked at random
            keys = (
                mine.select(ROW, seed.alias("__by")).collect(engine="streaming").sort("__by", ROW).head(ADDED)
            )
            parts.append(mine.join(keys.lazy().select(ROW), on=ROW, how="semi").collect(engine="streaming"))
        _keep(store, pl.concat(parts), place)
    more = pl.read_parquet(place, columns=some.columns, glob=False)
    more = more.join(some.select(ROW), on=ROW, how="anti")
    added = dict(more.select(pl.col(target).cast(pl.String).alias("v"))["v"].value_counts().iter_rows())
    return (more, {v: added.get(v, 0) for v in few if added.get(v)}) if more.height else (None, {})
