"""Which form a project uses for its tables, and moving them to the other one."""

import errno
import random
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import duckdb
import polars as pl
import pytest
from conftest import people
from test_store_files import every_kind, leave_a_log

import lowcodeml as lc
from lowcodeml import project, storage
from lowcodeml import store_files as files
from lowcodeml.cli import main
from lowcodeml.portable import PipelineError
from lowcodeml.project import Store, held


@pytest.fixture
def store(tmp_path, monkeypatch):
    """A project with two tables, a typed copy and a split, as Parquet files."""
    monkeypatch.setattr(project, "STORAGE", "parquet")
    monkeypatch.setattr(storage, "GRACE", 0)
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
        told = storage.convert_storage(store)
        assert (told["converted"], told["other_form"], told["failed"]) == (5, 0, [])
        assert {f.suffix for f in storage._stored(store)} == {files.FORMS[form]}
        assert same(content(store), before)
        assert storage.convert_storage(store)["converted"] == 0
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
    told = storage.convert_storage(store)
    assert (told["converted"], told["cannot"], told["other_form"]) == (5, ["earlier rows of a table"], 1)


def test_a_damaged_file_stops_nothing_and_shows_no_value(store):
    file = store.path / "data" / "bb" / "source.parquet"
    file.write_bytes(b"PAR1 secret PAR1")
    storage.set_storage(store, "duckdb")
    told = storage.convert_storage(store)
    assert (told["converted"], len(told["failed"])) == (4, 1) and file.exists()
    assert "secret" not in str(told) + str(store.audit_log())


def test_changes_beside_a_file_are_named_and_stop_nothing(store):
    storage.convert_storage(store, form="duckdb")
    file = store.path / "data" / "bb" / "source.duckdb"
    log = leave_a_log(file, "UPDATE table_rows SET x = 7")
    told = storage.convert_storage(store, form="parquet")
    assert (told["converted"], len(told["failed"])) == (4, 1) and file.exists()
    log.unlink()
    assert storage.convert_storage(store)["converted"] == 1
    log.write_bytes(b"left behind")  # and no DuckDB file is put beside it
    assert len(storage.convert_storage(store, form="duckdb")["failed"]) == 1
    assert files.read(files.find(file))["x"].sum() == 1_799_970_000


def test_it_waits_for_a_pipeline(store):
    storage.set_storage(store, "duckdb")
    with (
        held(store.path / ".pipeline.lock", "busy"),
        pytest.raises(PipelineError, match="pipeline is running"),
    ):
        storage.convert_storage(store)


def test_a_refusal_changes_nothing(store, monkeypatch):
    free = shutil.disk_usage(store.path)._replace(free=2**20)
    with monkeypatch.context() as patch:
        patch.setattr(storage.shutil, "disk_usage", lambda _: free)
        with pytest.raises(PipelineError, match=r"not enough free disk space.*1\.0 MB are free. Nothing"):
            storage.convert_storage(store, form="duckdb")
    with held(store.path / ".pipeline.lock", "busy"), pytest.raises(PipelineError):
        storage.convert_storage(store, form="duckdb")
    told = storage.storage(store)
    assert (told["form"], told["other_form"], told["older_apps"]) == ("parquet", 0, True)
    assert storage.convert_storage(store, form="duckdb")["older_apps"] is False


def test_a_disk_that_fills_up_is_named(store, monkeypatch):
    before, fill, full = content(store), files._fill, "Could not write file: No space left on device"

    def later(file, *rest):
        if pl.read_parquet_schema(file).keys() == {"x"}:
            raise duckdb.IOException(full)
        fill(file, *rest)

    monkeypatch.setattr(files, "_fill", later)
    with pytest.raises(
        PipelineError, match=r"The disk is full, at table|The disk is full, at earlier rows"
    ) as e:
        storage.convert_storage(store, form="duckdb")
    assert e.value.code == "disk" and same(content(store), before)

    def refuse(*_):
        raise OSError(errno.ENOSPC, "full")

    store.update(lambda m: m["tables"].update(t={"snapshot": "aa"}))
    monkeypatch.setattr(storage.data, "write_file", refuse)
    with pytest.raises(PipelineError, match="disk is full"):
        storage.save_tables(store)
    assert not (store.path / "exports" / "tables").exists()


def test_a_folder_of_somebody_else_is_left_alone(store, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    pl.DataFrame({"x": [1]}).write_parquet(outside / "theirs.parquet")
    try:
        (store.path / "data" / "linked").symlink_to(outside, target_is_directory=True)
        (store.path / "locked").rmdir() if (store.path / "locked").exists() else None
        (store.path / "locked").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("this computer allows no links")
    assert storage.convert_storage(store, form="duckdb")["converted"] == 5
    assert [f.name for f in outside.iterdir()] == ["theirs.parquet"]


def test_reading_goes_on_while_a_project_is_converted(store, monkeypatch):
    """Every way of reading finds the rows, also when it looks up the file just before the old one goes."""
    monkeypatch.setattr(storage, "GRACE", 0.3)
    place, wrong, ended = store.path / "data" / "bb" / "source", [], threading.Event()

    def look():
        while not ended.is_set():
            try:
                file = files.find(place)
                with duckdb.connect() as connection:
                    query = files.query_of(connection, file)
                    found = connection.execute(f"SELECT sum(x) FROM ({query})").fetchone()[0]
                sums = {
                    found,
                    files.read(file)["x"].sum(),
                    files.scan(files.find(place)).sum().collect().item(),
                }
                if (
                    sums != {1_799_970_000}
                    or files.count(place) != 60_000
                    or list(files.schema(place)) != ["x"]
                ):
                    wrong.append(sums)
            except Exception as error:
                wrong.append(error)

    readers = [threading.Thread(target=look) for _ in range(3)]
    for reader in readers:
        reader.start()
    for turn in range(8):
        assert storage.convert_storage(store, form=("duckdb", "parquet")[turn % 2])["converted"] == 5
    ended.set()
    for reader in readers:
        reader.join()
    assert wrong == []


def test_the_same_split_keeps_its_id(tmp_path, monkeypatch):
    monkeypatch.setattr(project, "STORAGE", "parquet")
    people(300).write_csv(tmp_path / "people.csv")
    p = lc.create(tmp_path / "p", "classification")
    p.add(tmp_path / "people.csv")
    p.roles("people", left="target", id="id")
    first = p.split("people")["id"]
    p.train("logistic")
    p.storage("duckdb", convert=True)
    assert p.split("people")["id"] == first
    p.train("logistic")
    assert p.compare(1, 2)["comparable"]


def test_a_stop_at_any_moment_leaves_every_table_readable(store):
    before = content(store)
    code = f"""
import lowcodeml as lc
from lowcodeml import project, storage
from lowcodeml.project import Store
print("on", flush=True)
storage.convert_storage(Store({str(store.path)!r}))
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
    storage.convert_storage(store)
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
        told = storage.convert_storage(store)
    assert len(told["still_open"]) == 2 and told["other_form"] == 2
    assert storage.convert_storage(store)["other_form"] == 0


@pytest.mark.parametrize("kind", ["parquet", "csv", "duckdb"])
def test_every_table_is_saved_as_a_file(tmp_path, kind):
    (tmp_path / "a.csv").write_text("id,day\n1,2025-01-05\n2,\n")
    p = lc.create(tmp_path / "p")
    p.add(tmp_path / "a.csv")
    p.add(tmp_path / "a.csv", "second table")
    first, again = p.save_tables(kind), p.save_tables(kind)
    assert [Path(f["folder"]).name for f in (first, again)] == ["tables", "tables 2"]
    assert [f["file"] for f in first["files"]] == [f"a.{kind}", f"second table.{kind}"]
    other = lc.create(tmp_path / "other")
    other.add(Path(first["folder"]) / f"a.{kind}")  # and it can be read again, with its types
    assert other.frame("a").equals(p.frame("a"))


def test_the_command_line(tmp_path, capsys):
    (tmp_path / "a.csv").write_text("id,x\n1,2\n2,3\n")
    p = lc.create(tmp_path / "p")
    p.add(tmp_path / "a.csv")
    p.frame("a")
    place = ["--project", str(p.store.path)]
    assert main(["storage", "duckdb", "--convert", *place]) == 0
    assert p.storage()["form"] == "duckdb" and p.storage()["other_form"] == 0
    said = capsys.readouterr().out
    assert "New tables are stored as DuckDB files." in said and "files converted. Before: " in said
    assert "cannot open this project" in said
    file = next((p.store.path / "data").rglob("*.duckdb"))
    whole = file.read_bytes()
    file.write_bytes(whole[:3000])
    assert main(["storage", "parquet", "--convert", *place]) == 1
    assert "NOT converted" in capsys.readouterr().out
    file.write_bytes(whole)
    assert main(["save-all", "--kind", "csv", *place]) == 0
    assert (p.store.path / "exports" / "tables" / "a.csv").is_file()
    assert capsys.readouterr().out
