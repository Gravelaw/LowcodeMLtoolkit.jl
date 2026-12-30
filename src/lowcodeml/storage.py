"""Whether a project keeps its tables as DuckDB or as Parquet files: the setting, and moving existing files over."""

from __future__ import annotations

import itertools
import shutil
import time
from collections import deque
from pathlib import Path

import duckdb
import polars as pl

from . import data
from . import store_files as files
from .jobs import busy_elsewhere
from .portable import PipelineError
from .project import FORMATS, Progress, Store, held, read_json, silent, size_words

NAMES = {"duckdb": "DuckDB files", "parquet": "Parquet files"}
KINDS = ("parquet", "csv", "duckdb")
GRACE = 2.0  # seconds that an old file stays beside the new one, for whoever has looked it up but not opened it yet
FOLDERS = ("data", "splits", "locked")  # a finished run never changes, so its few rows stay as they are


def storage(store: Store) -> dict:
    """The form that new rows get, and how many stored files still have the other one."""
    form = files.form(store)
    every = _stored(store)
    other = [f for f in every if f.suffix != files.FORMS[form]]
    imported = [f for f in _stored(store, given=True) if f not in set(every)]
    return {
        "form": form,
        "files": len(every),
        "bytes": sum(map(_size, every)),
        "other_form": len(other),
        "other_bytes": sum(map(_size, other)),
        "given": len(imported),  # imported Parquet files, which stay as they are
        "given_bytes": sum(map(_size, imported)),
        "needs": max(map(_needs, every), default=0),  # free space that moving them takes, for a while
        "disk_free": shutil.disk_usage(store.path).free,
        "older_apps": store.manifest()["format_version"]
        < FORMATS["duckdb"],  # whether they can open the project
    }


def set_storage(store: Store, form: str) -> dict:
    """Choose the form of new rows. What is stored stays readable, and `convert_storage` moves it over."""
    _known(form)
    before = files.form(store)

    def change(manifest: dict) -> None:
        manifest["storage"] = form
        # An older version of the app must not open a project that it cannot read. The way back leaves some files.
        manifest["format_version"] = max(manifest["format_version"], FORMATS[form])

    if form != before:
        store.update(change)
        store.audit("storage chosen", before=before, after=form)
    return storage(store)


def convert_storage(store: Store, progress: Progress = silent, form: str | None = None) -> dict:
    """Move the tables and splits of a project to its form, one file at a time. Ids, splits, runs and row numbers stay.
    With `form`, choose that form first; when the project is busy, nothing is chosen either.

    It can be stopped at any moment: every table stays readable, and the next call goes on."""
    if form:
        _known(form)
    if job := busy_elsewhere(store):
        raise PipelineError(
            f"Something is still running in this project ({job['kind'].replace('_', ' ')}). "
            "Wait until it is done, then try again.",
            "locked",
        )
    with held(
        store.path / ".pipeline.lock", "A pipeline is running in this project. Try again when it is done."
    ):
        wanted = files.FORMS[form or files.form(store)]
        needs = max((_needs(f) for f in _stored(store) if f.suffix != wanted), default=0)
        if (free := shutil.disk_usage(store.path).free) < needs:
            raise PipelineError(
                f"There is not enough free disk space: this takes {size_words(needs)} for a while, and "
                f"{size_words(free)} are free. Nothing was changed.",
                "disk",
            )
        if form:
            set_storage(store, form)
        return _convert(store, progress)


def _known(form: str) -> None:
    if form not in NAMES:
        raise PipelineError(f"Unknown storage '{form}'. Use one of: {', '.join(NAMES)}.", "usage")


def _convert(store: Store, progress: Progress) -> dict:
    form, before = files.form(store), storage(store)
    wanted = files.FORMS[form]
    todo = sorted((f for f in _stored(store) if f.suffix != wanted), key=_size)  # small ones first
    whole, done, moved, stay, open_, failed = sum(map(_size, todo)) or 1, 0, 0, [], [], []
    replaced: deque[tuple[float, Path]] = deque()  # old files with a new one beside them, and since when

    def let_go(wait: bool = False) -> None:
        while replaced and (wait or time.monotonic() - replaced[0][0] >= GRACE):
            since, file = replaced.popleft()
            time.sleep(max(0.0, GRACE - (time.monotonic() - since)))
            if not files.let_go(store, file):
                open_.append(_title(store, file))

    for file in todo:
        title, size = _title(store, file), _size(file)
        progress(f"Storing {title} as {NAMES[form].removesuffix('s')}", done / whole)
        let_go(wait=shutil.disk_usage(store.path).free < _needs(file))
        try:
            if files.change(store, file) == file:
                stay.append(title)
            else:
                moved += 1
                replaced.append((time.monotonic(), file))
        except FileNotFoundError:  # deleted meanwhile, to free disk space
            pass
        except (pl.exceptions.PolarsError, duckdb.Error, OSError, PipelineError) as error:
            if files.is_full(error):
                let_go(wait=True)
                raise PipelineError(
                    f"The disk is full, at {title}. {moved} of {len(todo)} files are done and all tables can be "
                    "used. Free some space, then go on.",
                    "disk",
                ) from None
            failed.append(title)  # without the reason, which can hold a value from the data
        done += size
    let_go(wait=True)
    after = storage(store)
    if moved:
        store.audit("tables converted", form=form, files=moved, failed=failed)
    return {
        **after,
        "converted": moved,
        "before": before["bytes"],
        "cannot": stay,  # DuckDB has no exact place for them, so they stay Parquet files
        "still_open": open_,
        "failed": failed,
    }


def save_tables(store: Store, kind: str = "parquet", progress: Progress = silent) -> dict:
    """Write every table as it is now, with all its rows, to a file of its own in a new folder of the exports."""
    if kind not in KINDS:
        raise PipelineError(f"Unknown kind of file '{kind}'. Use one of: {', '.join(KINDS)}.", "usage")
    tables = list(store.manifest()["tables"])
    if not tables:
        raise PipelineError("This project has no tables yet.", "empty")
    exports = store.path / "exports"
    names = ("tables" if n == 1 else f"tables {n}" for n in itertools.count(1))
    folder = next(exports / n for n in names if not (exports / n).exists())
    folder.mkdir(parents=True)
    saved = []
    try:
        for at, table in enumerate(tables):
            progress(f"Writing {table}", at / len(tables))
            # Windows and macOS take Orders and orders for the same file.
            twins = [t for t in tables[:at] if t.lower() == table.lower()]
            name = f"{table} ({len(twins) + 1})" if twins else table
            out = folder / f"{name}.{kind}"
            saved.append({"table": table, "file": out.name, "rows": data.write_file(store, table, out)[0]})
    except Exception as error:  # some of the tables would pass for all of them
        shutil.rmtree(folder, ignore_errors=True)
        if files.is_full(error):
            raise PipelineError(
                "The disk is full, so nothing was saved. Free some space, then try again.", "disk"
            ) from None
        raise
    store.audit("tables written to files", folder=folder.name, tables=tables, kind=kind)
    return {"folder": str(folder), "files": saved, "bytes": sum(_size(folder / f["file"]) for f in saved)}


def _stored(store: Store, given: bool = False) -> list[Path]:
    """The stored files of the project, `given` with the imported Parquet files, which no conversion touches. What a
    link leads to outside its folder belongs to somebody else."""
    endings, home = set(files.FORMS.values()), store.path.resolve()
    found = (f for name in FOLDERS for f in (store.path / name).rglob("*") if f.suffix in endings)
    found = (f for f in found if f.is_file() and f.resolve().is_relative_to(home))
    return sorted(f for f in found if given or not _as_given(f))


def _as_given(file: Path) -> bool:
    about = file.with_name("meta.json")
    return file.name == "source.parquet" and about.is_file() and data.given(read_json(about))


def sizes(store: Store) -> dict[str, int]:
    """What each table takes on the disk: the rows as imported, and the copies with types that the app reads."""
    tables = store.manifest()["tables"].items()
    return {
        name: sum(map(_size, (store.path / "data" / entry["snapshot"]).glob("*"))) for name, entry in tables
    }


def _needs(file: Path) -> int:
    """Free space for making the other form of a file: about as much again, and more for a small one."""
    return 2 * _size(file) + 50 * 2**20


def _title(store: Store, file: Path) -> str:
    folder, kind = file.parent.name, file.parent.parent.name
    if folder == "locked":
        return "numbers of locked test rows"
    if kind == "splits":
        return f"the {'test' if file.stem == 'test' else 'training'} rows of split {folder[:8]}"
    names = [t for t, e in store.manifest()["tables"].items() if e["snapshot"] == folder]
    return f"table {names[0]}" if names else "earlier rows of a table"


def _size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0
