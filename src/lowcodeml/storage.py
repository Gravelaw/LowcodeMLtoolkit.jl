"""Whether a project keeps its tables as DuckDB or as Parquet files: the setting, and moving existing files over."""

from __future__ import annotations

import itertools
import shutil
from pathlib import Path

import duckdb
import polars as pl

from . import data
from . import store_files as files
from .jobs import busy_elsewhere
from .portable import PipelineError
from .project import FORMATS, Progress, Store, held, silent

NAMES = {"duckdb": "DuckDB files", "parquet": "Parquet files"}
KINDS = ("parquet", "csv", "duckdb")
FOLDERS = ("data", "splits", "locked")  # a finished run never changes, so its few rows stay as they are


def storage(store: Store) -> dict:
    """The form that new rows get, and how many stored files still have the other one."""
    form = files.form(store)
    every = _stored(store)
    other = [f for f in every if f.suffix != files.FORMS[form]]
    return {
        "form": form,
        "files": len(every),
        "bytes": sum(map(_size, every)),
        "other_form": len(other),
        "other_bytes": sum(map(_size, other)),
    }


def set_storage(store: Store, form: str) -> dict:
    """Choose the form of new rows. What is stored stays readable, and `convert_storage` moves it over."""
    if form not in NAMES:
        raise PipelineError(f"Unknown storage '{form}'. Use one of: {', '.join(NAMES)}.", "usage")
    before = files.form(store)

    def change(manifest: dict) -> None:
        manifest["storage"] = form
        # An older version of the app must not open a project that it cannot read. The way back leaves some files.
        manifest["format_version"] = max(manifest["format_version"], FORMATS[form])

    if form != before:
        store.update(change)
        store.audit("storage chosen", before=before, after=form)
    return storage(store)


def convert_storage(store: Store, progress: Progress = silent) -> dict:
    """Move the tables and splits of a project to its form, one file at a time. Ids, splits, runs and row numbers stay.

    It can be stopped at any moment: every table stays readable, and the next call goes on."""
    if job := busy_elsewhere(store):
        raise PipelineError(
            f"Something is still running in this project ({job['kind'].replace('_', ' ')}). "
            "Wait until it is done, then try again.",
            "locked",
        )
    with held(
        store.path / ".pipeline.lock", "A pipeline is running in this project. Try again when it is done."
    ):
        return _convert(store, progress)


def _convert(store: Store, progress: Progress) -> dict:
    form, before = files.form(store), storage(store)
    wanted = files.FORMS[form]
    todo = sorted((f for f in _stored(store) if f.suffix != wanted), key=_size)  # small ones first
    whole, done, moved, stay, open_, failed = sum(map(_size, todo)) or 1, 0, 0, [], [], []
    for file in todo:
        title, size = _title(store, file), _size(file)
        progress(f"Storing {title} as {NAMES[form].removesuffix('s')}", done / whole)
        if (
            shutil.disk_usage(store.path).free < 3 * size
        ):  # the new file, and a temporary one while it is made
            raise PipelineError(
                f"There is not enough free disk space for {title}. {moved} of {len(todo)} files are done and all "
                "tables can be used. Free some space, then go on.",
                "disk",
            )
        try:
            now = files.change(store, file)
            if now == file:
                stay.append(title)
            else:
                moved += 1
                if file.exists():
                    open_.append(title)
        except FileNotFoundError:  # deleted meanwhile, to free disk space
            pass
        except (pl.exceptions.PolarsError, duckdb.Error, OSError, PipelineError):
            failed.append(title)  # without the reason, which can hold a value from the data
        done += size
    after = storage(store)
    if moved:
        store.audit("tables converted", form=form, files=moved, failed=failed)
    return {
        **after,
        "converted": moved,
        "freed": before["bytes"] - after["bytes"],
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
    for at, table in enumerate(tables):
        progress(f"Writing {table}", at / len(tables))
        out = folder / f"{table}.{kind}"
        saved.append({"table": table, "file": out.name, "rows": data.write_file(store, table, out)})
    store.audit("tables written to files", folder=folder.name, tables=tables, kind=kind)
    return {"folder": str(folder), "files": saved, "bytes": sum(_size(folder / f["file"]) for f in saved)}


def _stored(store: Store) -> list[Path]:
    endings = set(files.FORMS.values())
    found = (
        f for name in FOLDERS for f in (store.path / name).rglob("*") if f.suffix in endings and f.is_file()
    )
    return sorted(found)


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
