"""Which form a project uses for its tables, and moving them to the other one."""

import random
import subprocess
import sys
import time

import polars as pl
import pytest
from test_store_files import every_kind

from lowcodeml import project, storage
from lowcodeml import store_files as files
from lowcodeml.portable import PipelineError
from lowcodeml.project import Store, held


@pytest.fixture
def store(tmp_path, monkeypatch):
    """A project with two tables, a typed copy and a split, as Parquet files."""
    monkeypatch.setattr(project, "STORAGE", "parquet")
    store = Store.create(tmp_path / "project")
    for place, rows in {
        "data/aa/source": every_kind(),
        "data/aa/view-1": every_kind().with_row_index("__row"),
        "data/bb/source": pl.DataFrame({"x": range(60_000)}),
        "splits/cc/dev": pl.DataFrame({"__row": [0, 2]}),
        "splits/cc/test": pl.DataFrame({"__row": [1]}),
    }.items():
        (store.path / place).parent.mkdir(exist_ok=True, parents=True)
        files.write(store, rows, store.path / place)
    return store


def content(store):
    return {
        f.relative_to(store.path).with_suffix("").as_posix(): files.read(f) for f in storage._stored(store)
    }


def same(a, b):
    return a.keys() == b.keys() and all(a[k].equals(b[k]) and a[k].schema == b[k].schema for k in a)


def test_a_project_can_be_moved_there_and_back(store):
    before = content(store)
    assert storage.storage(store)["form"] == "parquet"
    for form in ("duckdb", "parquet"):
        told = storage.set_storage(store, form)
        assert told["other_form"] == told["files"] == 5
        assert same(content(store), before)
        told = storage.convert(store)
        assert (told["converted"], told["other_form"], told["failed"]) == (5, 0, [])
        assert {f.suffix for f in storage._stored(store)} == {files.FORMS[form]}
        assert same(content(store), before)
        assert storage.convert(store)["converted"] == 0
    assert [e["event"] for e in store.audit_log()][1:] == ["storage chosen", "tables converted"] * 2
    assert store.manifest()["format_version"] == 2 and Store(store.path)


def test_the_choice_must_be_known(store):
    with pytest.raises(PipelineError, match="duckdb, parquet"):
        storage.set_storage(store, "csv")


def test_what_duckdb_cannot_hold_stays_and_is_named(store):
    files.write(
        store, pl.DataFrame({"n": pl.Series([2**100], dtype=pl.Int128)}), store.path / "data/bb/view-2"
    )
    storage.set_storage(store, "duckdb")
    told = storage.convert(store)
    assert (told["converted"], told["cannot"], told["other_form"]) == (5, ["earlier rows of a table"], 1)


def test_a_damaged_file_stops_nothing_and_shows_no_value(store):
    file = store.path / "data" / "bb" / "source.parquet"
    file.write_bytes(b"PAR1 secret PAR1")
    storage.set_storage(store, "duckdb")
    told = storage.convert(store)
    assert (told["converted"], len(told["failed"])) == (4, 1) and file.exists()
    assert "secret" not in str(told) + str(store.audit_log())


def test_it_waits_for_a_pipeline(store):
    storage.set_storage(store, "duckdb")
    with (
        held(store.path / ".pipeline.lock", "busy"),
        pytest.raises(PipelineError, match="pipeline is running"),
    ):
        storage.convert(store)


def test_a_stop_at_any_moment_leaves_every_table_readable(store):
    before = content(store)
    code = f"""
from lowcodeml import project, storage
from lowcodeml.project import Store
print("on", flush=True)
storage.convert(Store({str(store.path)!r}))
"""
    pick = random.Random(1)
    for turn in range(10):
        storage.set_storage(store, ("duckdb", "parquet")[turn % 2])
        program = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE)
        program.stdout.readline()
        time.sleep(pick.uniform(0, 0.4))
        program.kill()
        program.wait()
        assert same(content(store), before)
    storage.convert(store)
    assert storage.storage(store)["other_form"] == 0 and same(content(store), before)


def test_a_file_that_somebody_reads_goes_at_the_next_time(store, monkeypatch):
    storage.set_storage(store, "duckdb")
    unlink = type(store.path).unlink

    def refuse(path, **more):
        if path.name == "source.parquet":
            raise PermissionError(path)
        unlink(path, **more)

    with monkeypatch.context() as patch:
        patch.setattr(type(store.path), "unlink", refuse)
        told = storage.convert(store)
    assert len(told["still_open"]) == 2 and told["other_form"] == 2
    assert storage.convert(store)["other_form"] == 0
