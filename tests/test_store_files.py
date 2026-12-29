"""The stored rows of a project in both forms, and the lock of a project."""

import contextlib
import datetime as dt
import os
import random
import re
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import duckdb
import numpy as np
import polars as pl
import pytest

import lowcodeml
from lowcodeml import portable as core
from lowcodeml import project, sql
from lowcodeml import store_files as files
from lowcodeml.portable import PipelineError
from lowcodeml.project import Store, file_lock

FORMS = ("parquet", "duckdb")


@pytest.fixture
def store(tmp_path):
    return Store.create(tmp_path / "work [1] it's" / "project")  # brackets are a pattern for some readers


def stored(store: Store, form: str, rows: pl.DataFrame | pl.LazyFrame, name: str = "source") -> Path:
    store.update(lambda m: m.update(storage=form))
    place = store.path / "data" / form / name
    place.parent.mkdir(exist_ok=True)
    return files.write(store, rows, place)


def every_kind() -> pl.DataFrame:
    """One column for every kind of value, with a blank and the values that are easily lost."""
    day, utc = dt.datetime(2025, 3, 30, 1, 30), "UTC"
    return pl.DataFrame(
        [
            pl.Series("whole", [2**53 + 1, -(2**63), None]),
            pl.Series("large", [2**64 - 1, 0, None], dtype=pl.UInt64),
            pl.Series("small", [1, -128, None], dtype=pl.Int8),
            pl.Series("number", [float("nan"), -0.0, None]),
            pl.Series("ends", [float("inf"), 5e-324, 0.1 + 0.2]),
            pl.Series("short", [0.1, float("nan"), None], dtype=pl.Float32),
            pl.Series("text", ["", "a\0b", "ä\n"]),
            pl.Series("yes", [True, None, False]),
            pl.Series("date", [dt.date(1, 1, 1), dt.date(9999, 12, 31), None]),
            pl.Series("us", [dt.datetime(1900, 1, 1), day.replace(microsecond=123456), None]),
            pl.Series("ms", [day, None, None], dtype=pl.Datetime("ms")),
            pl.Series("ns", [day, None, None], dtype=pl.Datetime("ns")),
            pl.Series("utc", [day, None, None]).dt.replace_time_zone(utc),
            pl.Series("berlin", [day, None, None])
            .dt.replace_time_zone(utc)
            .dt.convert_time_zone("Europe/Berlin"),
            pl.Series("time", [dt.time(23, 59, 59, 999999), None, None]),
            pl.Series("length", [dt.timedelta(days=1, microseconds=1), None, None]),
            pl.Series("label", ["b", "a", None], dtype=pl.Categorical),
            pl.Series("order", ["b", "a", None], dtype=pl.Enum(["b", "a"])),
            pl.Series("money", ["1.10", None, None]).str.to_decimal(scale=2),
            pl.Series("list", [[1, None], [], None]),
            pl.Series("pair", [[1, 2], [3, None], None], dtype=pl.Array(pl.Int64, 2)),
            pl.Series("struct", [{"a": 1, "b": "x"}, {"a": None, "b": ""}, None]),
            pl.Series("deep", [[{"q": [1, 2]}], [], None]),
            pl.Series("bytes", [b"\0\xff", b"", None]),
            pl.Series("nothing", [None] * 3),
        ]
    )


@pytest.mark.parametrize("form", FORMS)
def test_every_kind_of_value_comes_back_as_it_was(store, form):
    rows = every_kind()
    file = stored(store, form, rows)
    assert file.suffix == files.FORMS[form]
    assert files.schema(file, exact=True) == rows.schema and files.count(file) == 3
    lazy = files.scan(file, exact=True)
    for found in (files.read(file, exact=True), lazy.collect(), lazy.collect(engine="streaming")):
        assert found.schema == rows.schema
        assert found.equals(rows)
    assert files.read(file, ["text", "whole"]).equals(rows.select("text", "whole"))


@pytest.mark.parametrize("form", FORMS)
def test_awkward_names_and_sizes(store, form):
    names = ['a"b', "A b", "select", "x", "X", "x_1", "", " ", "rowid", "ROWID", "ä\n", "table_rows"]
    rows = pl.DataFrame({n: [i, i + 100] for i, n in enumerate(names)})
    assert files.read(stored(store, form, rows)).equals(rows)
    none = stored(store, form, rows.clear(), "none")
    assert files.read(none).equals(rows.clear()) and files.scan(none).collect().equals(rows.clear())
    assert files.read(none).schema == rows.schema and files.count(none) == 0
    with pytest.raises(pl.exceptions.ColumnNotFoundError):
        files.read(none, ["missing"])


def test_what_duckdb_cannot_hold_stays_parquet(store):
    for name, rows in {
        "long": pl.DataFrame({"n": pl.Series([2**100, None], dtype=pl.Int128)}),
        "nested": pl.DataFrame({"s": [{"x": 1, "X": 2}]}),
    }.items():
        file = stored(store, "duckdb", rows, name)
        assert file.suffix == ".parquet"
        assert files.read(file).equals(rows)
    assert not list((store.path / ".tmp").iterdir())


@pytest.mark.parametrize("form", FORMS)
def test_large_tables_are_read_bit_by_bit(store, form):
    n = files.STEP + 5000
    rows = pl.select(a=pl.int_range(n), b=pl.int_range(n) % 7, c=(pl.int_range(n) * 0.1)).with_columns(
        t=pl.col("b").cast(pl.String)
    )
    lazy = files.scan(stored(store, form, rows.lazy()))
    assert lazy.collect().equals(rows)
    assert lazy.head(3).collect().equals(rows.head(3)) and lazy.tail(3).collect().equals(rows.tail(3))
    assert lazy.slice(files.STEP - 2, 4).collect().equals(rows.slice(files.STEP - 2, 4))
    assert (
        lazy.filter(pl.col("a") % 1000 == 1)
        .select("t")
        .collect()
        .equals(rows.filter(pl.col("a") % 1000 == 1).select("t"))
    )
    assert lazy.select(pl.len()).collect().item() == n
    assert lazy.with_row_index("i").select((pl.col("i") == pl.col("a")).all()).collect().item()


def test_random_tables_are_the_same_in_both_forms(store):
    pick = random.Random(3)
    kinds = every_kind()
    for round_ in range(25):
        height = pick.choice([0, 1, 7, 2049, 5000])
        rows = pl.DataFrame(
            {
                f"c{i}": kinds[pick.choice(kinds.columns)].gather([pick.randrange(3) for _ in range(height)])
                for i in range(pick.randrange(1, 8))
            }
        )
        found = [files.read(stored(store, form, rows, f"t{round_}"), exact=True) for form in FORMS]
        assert all(f.equals(rows) and f.schema == rows.schema for f in found)


def test_rows_have_one_checksum_whatever_holds_them(store, tmp_path):
    rows = pl.concat([every_kind()] * 50_000)
    pieces = tmp_path / "pieces.parquet"
    rows.write_parquet(pieces, row_group_size=7001)
    ways = [rows, pl.concat([rows[:10], rows[10:]], rechunk=False), pieces]
    ways += [stored(store, form, rows) for form in FORMS]
    assert len({files.rows_sha256(way) for way in ways}) == 1


def test_the_checksum_of_rows_stays_what_it_is():
    """Tables are known by it. If this fails, the ids of all new tables change: write a new version instead."""
    assert (
        files.rows_sha256(every_kind()) == "68a104da758557da5a0705b18dbe6a56aeb6dd165aa017e802a45058ebf92875"
    )


def test_a_small_difference_gives_another_checksum():
    a = pl.DataFrame({"a": [1, 2, None], "b": ["x", "", "xy"]})
    others = [
        a.rename({"a": "c"}),
        a.reverse(),
        a.with_columns(pl.col("a").cast(pl.Int32)),
        a.select("b", "a"),
        a.with_columns(pl.col("b").replace({"": None})),
        a.with_columns(b=pl.Series(["", "x", "xy"])),
        pl.concat([a, a[2:]]),
        a.clear(),
    ]
    lists = [[[1], [2]], [[1, 2], []], [[], [1, 2]], [None, [1, 2]], [[1, 2], None], [[1, None], [2]]]
    others += [pl.DataFrame({"l": v}, schema={"l": pl.List(pl.Int64)}) for v in lists]
    assert len({files.rows_sha256(t) for t in [a, *others]}) == len(others) + 1


def test_a_stored_file_is_never_replaced(store):
    for form in FORMS:
        first = stored(store, form, pl.DataFrame({"x": [1]}))
        assert stored(store, form, pl.DataFrame({"x": [2]})) == first
        assert files.read(first)["x"].to_list() == [1]
        assert files.find(first.with_suffix("")) == files.find(first) == first
    assert files.find(store.path / "data" / "nowhere") is None
    assert not list((store.path / ".tmp").iterdir())


@pytest.mark.parametrize("given", FORMS)
@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize("at_its_place", [True, False])
def test_a_finished_file_is_taken_in_the_form_of_the_project(store, given, form, at_its_place):
    rows = every_kind()
    place = store.path / "data" / "table"
    file = stored(store, given, rows, "table" if at_its_place else "other")
    if at_its_place:
        file = file.rename(place.with_name(file.name))
    store.update(lambda m: m.update(storage=form))
    kept = files.take(store, file, place)
    assert kept == place.with_name("table" + files.FORMS[form]) and files.read(kept, exact=True).equals(rows)
    assert file == kept or not file.exists()
    assert not list((store.path / ".tmp").iterdir())


def test_a_very_wide_table_fits(store):
    rows = pl.DataFrame({f"c{i}": range(3000) for i in range(2500)})
    file = stored(store, "duckdb", rows)
    assert file.suffix == ".duckdb" and files.read(file).equals(rows)


def test_a_file_can_be_read_by_many_threads_and_deleted_after(store):
    rows = pl.DataFrame({"x": range(50_000)})
    file, wrong = stored(store, "duckdb", rows), []

    def look():
        for _ in range(20):
            if not files.read(file).equals(rows) or files.scan(file).head(5).collect().height != 5:
                wrong.append(1)

    threads = [threading.Thread(target=look) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    with pytest.raises(pl.exceptions.PolarsError):
        files.scan(file).select(pl.col("x").cast(pl.String).str.to_date("%Y")).collect()
    assert not wrong
    file.unlink()


@pytest.mark.parametrize("form", FORMS)
def test_sql_sees_the_rows_under_their_names(store, form):
    rows = pl.DataFrame({"__row": [0, 1], "rowid": [7, 8], "x": [1, 2], "X": [3, 4]})
    file = stored(store, form, rows)
    with duckdb.connect() as connection:
        connection.execute(f"CREATE VIEW t AS {files.query_of(connection, file, ['__row'])}")
        connection.execute(f"SET allowed_paths = [{files.text(file)}]")
        connection.execute("SET enable_external_access = false")
        found = connection.sql("SELECT * FROM t")
        assert found.columns == ["rowid", "x", "X_1"]
        assert found.fetchall() == [(7, 1, 3), (8, 2, 4)]


def test_another_program_reads_what_this_one_wrote(store):
    file = stored(store, "duckdb", every_kind())
    code = f"from pathlib import Path; from lowcodeml import store_files as f; print(f.rows_sha256(Path({str(file)!r})))"
    found = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert found.stdout.strip() == files.rows_sha256(every_kind())


# ---- the lock


HOLD = """
import sys, time
from pathlib import Path
from lowcodeml.project import file_lock
with file_lock(Path(sys.argv[1])):
    print("held", flush=True)
    time.sleep(60)
"""


def test_a_killed_program_does_not_keep_the_project_busy(tmp_path):
    lock = tmp_path / ".lock"
    other = subprocess.Popen([sys.executable, "-c", HOLD, str(lock)], stdout=subprocess.PIPE, text=True)
    assert other.stdout.readline().strip() == "held"
    os.utime(lock, (time.time() - 3600,) * 2)  # an old lock counts as long as its program lives
    with pytest.raises(PipelineError, match="busy"), file_lock(lock, timeout=0.3):
        pass
    other.kill()
    other.wait()
    began = time.monotonic()
    with file_lock(lock):
        assert time.monotonic() - began < 5
        with pytest.raises(PipelineError, match="busy"), file_lock(lock, timeout=0.2):
            pass
    assert not lock.exists()


def test_a_program_killed_while_it_made_the_lock_does_not_keep_the_project_busy(tmp_path, monkeypatch):
    lock = tmp_path / ".lock"
    lock.touch()  # made, and not a word written yet
    with pytest.raises(PipelineError, match="busy"), file_lock(lock, timeout=0.2):
        pass
    with file_lock(lock, timeout=5):
        assert lock.exists()
    assert not lock.exists()

    # A slow program finds that another one took over what it had just made, and waits for its turn.
    real, taken = project._lock_byte, []

    def let_go():
        os.close(taken[0])
        with contextlib.suppress(OSError):
            lock.unlink()

    def slow(handle):
        if not taken:
            os.utime(lock, (time.time() - 5,) * 2)
            taken.append(None)
            taken[0] = project._take_over(lock)
            threading.Timer(0.5, let_go).start()
        return real(handle)

    monkeypatch.setattr(project, "_lock_byte", slow)
    began = time.monotonic()
    with file_lock(lock, timeout=5):
        assert taken[0] is not None and time.monotonic() - began > 0.4


def test_a_lock_from_another_computer_is_taken_after_a_minute(tmp_path):
    lock = tmp_path / ".lock"
    lock.write_text("posix somewhere else")
    with pytest.raises(PipelineError, match="busy"), file_lock(lock, timeout=0.2):
        pass
    os.utime(lock, (time.time() - 61,) * 2)
    with file_lock(lock, timeout=5):
        assert lock.exists()


def test_only_one_holds_the_lock(tmp_path):
    """Each program adds one to a number many times. Without the lock some of that would be lost."""
    number = tmp_path / "number"
    number.write_text("0")
    code = """
import sys
from pathlib import Path
from lowcodeml.project import file_lock
number = Path(sys.argv[1])
for _ in range(60):
    with file_lock(number.with_name(".lock"), timeout=60):
        number.write_text(str(int(number.read_text()) + 1))
"""
    programs = [subprocess.Popen([sys.executable, "-c", code, str(number)]) for _ in range(4)]
    assert [p.wait() for p in programs] == [0] * 4
    assert number.read_text() == "240"


# ---- the rule


# Parquet files that are no stored rows, by module: files that people give or take away, and results that are read once.
OTHER_FILES = {
    "across.py": 9,  # what a database has just sent for one question, and the ids of test rows to leave out of it
    "alone.py": 1,  # a preview
    "__init__.py": 1,  # a forecast for a script
    "cli.py": 1,  # --out
    "combine.py": 1,  # a preview
    "corrections.py": 4,  # a forecast that is kept, and what happened, as small files that never join a table
    # many files of the user as one, their first rows, fields inside fields opened, typed rows on their way into the project
    "data.py": 11,
    "look.py": 1,  # how many rows a file of the user has, before it is added
    "near.py": 4,  # texts and pairs for one comparison, in a folder that goes at once
    "originals.py": 9,  # rows for one trial of the query behind a table, which goes along with models
    "parts.py": 1,  # several files of the user as one
    "portable.py": 1,  # goes along with saved models, so it knows no project
    "portable_sources.py": 16,  # goes along too
    "prepared.py": 1,  # a file that somebody takes away
    "remote.py": 1,  # the piece that a database has just sent, before the project stores it
    "reshape.py": 1,  # a preview
    "samples.py": 3,  # rows for a quick first look, which can be made again at any time
    "scoring.py": 1,  # predictions
    "source_delta.py": 1,  # a file of a Delta table, as its log names it
    "source_helper.py": 3,  # writes that piece, in a process that knows no project
    "sql.py": 3,  # results of a query
    "statfiles.py": 3,  # rows of a file of the user, in pieces
}


def test_only_one_module_knows_how_rows_are_stored():
    """Use `store_files` to read and write tables, splits and the rows of a run. A project may keep them in either form."""
    calls = re.compile(r"\b(?:read|scan|write|sink)_parquet(?:_schema)?\((?!\))")
    found = {}
    for file in sorted(Path(lowcodeml.__file__).parent.glob("*.py")):
        if file.name != "store_files.py" and (n := len(calls.findall(file.read_text(encoding="utf-8")))):
            found[file.name] = n
    assert found == OTHER_FILES


@pytest.mark.parametrize("form", FORMS)
def test_a_few_rows_come_in_the_order_they_are_asked_for(store, form):
    rows = every_kind()
    file = stored(store, form, rows)
    for places, columns in (([2, 0], rows.columns), ([1], ["deep", "label", "text"]), ([], ["whole"])):
        found = files.at(file, pl.Series(places, dtype=pl.UInt32), columns)
        wanted = (
            core.widened(rows).select(columns)[places]
            if places
            else core.widened(rows).select(columns).clear()
        )
        assert found.schema == wanted.schema and found.equals(wanted)
    # More rows than DuckDB keeps together, and names that it uses itself.
    n = 2 * files.BLOCK + 5
    large = pl.DataFrame({"rowid": range(n, 0, -1), "c0": range(n), "RowId": [str(i % 7) for i in range(n)]})
    file = stored(store, form, large, "large")
    places = [n - 1, *random.Random(4).sample(range(n - 1), 300)]
    assert files.at(file, pl.Series(places), ["RowId", "rowid", "c0"]).equals(
        large.select("RowId", "rowid", "c0")[places]
    )


SECRET = "the rows of somebody else"
BY_OTHERS = {
    "a view": [
        "ALTER TABLE table_rows RENAME TO t",
        "CREATE VIEW table_rows AS SELECT content AS x FROM read_text({0})",
    ],
    "a view for the names": [
        "ALTER TABLE ithax_rows RENAME TO i",
        "CREATE VIEW ithax_rows AS SELECT * FROM i",
    ],
    "a view beside them": ["CREATE VIEW v AS SELECT * FROM read_text({0})"],
    "one more table": ["CREATE TABLE more (x INTEGER)"],
    "a formula": ["DROP TABLE table_rows", "CREATE TABLE table_rows (y VARCHAR, x AS (upper(y)))"],
    "a wrong number of rows": ["UPDATE ithax_rows SET height = 1000000000000000"],
    "wrong names": ["UPDATE ithax_rows SET names = '[\"y\"]'"],
    "names that never end": ["UPDATE ithax_rows SET names = repeat('[', 200000)"],
    "types that are none": ["UPDATE ithax_rows SET types = 'ARROW1'::BLOB"],
    "no names": ["DELETE FROM ithax_rows"],
}


@pytest.mark.parametrize("change", BY_OTHERS)
def test_a_changed_duckdb_file_is_not_read(store, tmp_path, change):
    """A project can come from somebody else. A view in its files could read any file of the user."""
    (tmp_path / "secret.txt").write_text(SECRET)
    file = stored(store, "duckdb", pl.DataFrame({"x": ["a", "b"]}))
    assert files.ours(file)
    with duckdb.connect(str(file)) as connection:
        for command in BY_OTHERS[change]:
            connection.execute(command.format(files.text(tmp_path / "secret.txt")))
    assert not files.ours(file)
    for read in (files.read, files.schema, files.count, files.rows_sha256, lambda f: files.scan(f).collect()):
        with pytest.raises(PipelineError, match="no file that this app wrote"):
            read(file)
    with duckdb.connect() as connection, pytest.raises(PipelineError):
        files.query_of(connection, file)


def test_a_view_in_a_file_that_somebody_adds_reads_nothing(tmp_path):
    (tmp_path / "secret.txt").write_text(SECRET)
    p = lowcodeml.create(tmp_path / "p")
    gift = stored(p.store, "duckdb", pl.DataFrame({"x": ["a"]}), "gift")
    with duckdb.connect(str(gift)) as connection:
        for command in ["DROP TABLE ithax_rows", *BY_OTHERS["a view"], "DROP TABLE t"]:
            connection.execute(command.format(files.text(tmp_path / "secret.txt")))
    with pytest.raises(PipelineError) as refused:
        p.add(gift, "gift")
    assert SECRET not in str(refused.value) and not p.store.manifest()["tables"]


def test_types_that_are_damaged_are_refused_in_words(store):
    """Polars gives up in several ways on types that make no sense, and one of them is no ordinary error."""
    file, pick = stored(store, "duckdb", pl.DataFrame({"x": ["a"], "y": [1.5]})), random.Random(0)
    with duckdb.connect(str(file), read_only=True) as connection:
        types = connection.execute("SELECT types FROM ithax_rows").fetchone()[0]
    for _ in range(150):
        damaged = bytearray(types)
        damaged[pick.randrange(len(types))] = pick.randrange(256)
        with duckdb.connect(str(file)) as connection:
            connection.execute("UPDATE ithax_rows SET types = ?", [bytes(damaged)])
        with contextlib.suppress(PipelineError):
            files.schema(file)


def leave_a_log(file, *commands):
    """Change a DuckDB file as a program does that breaks off: what it did stays in a second file."""
    code = f"""
import duckdb, os
connection = duckdb.connect({str(file)!r})
connection.execute("PRAGMA disable_checkpoint_on_shutdown")
for command in {commands!r}:
    connection.execute(command)
os._exit(0)
"""
    subprocess.run([sys.executable, "-c", code], check=True)
    log = file.with_name(f"{file.name}.wal")
    assert log.stat().st_size
    return log


def test_changes_beside_a_stored_file_are_never_carried_out(store):
    rows = pl.DataFrame({"x": [1, 2]})
    file = stored(store, "duckdb", rows)
    assert files.read(file).equals(rows)  # what is known about a file by now must not let it through
    log = leave_a_log(file, "UPDATE table_rows SET x = 7")
    assert not files.ours(file)
    with duckdb.connect() as connection:
        for read in (files.read, lambda f: files.scan(f).collect(), lambda f: files.query_of(connection, f)):
            with pytest.raises(
                PipelineError, match=r"source.duckdb has changes beside it.*source.duckdb.wal"
            ):
                read(file)
    # Nor does a new file ever get a name with such changes beside it.
    file.unlink()
    with pytest.raises(PipelineError, match="changes beside it"):
        files.write(store, rows, file.with_suffix(""))
    assert not file.exists()
    log.unlink()
    assert files.read(files.write(store, rows, file.with_suffix(""))).equals(rows)


def test_a_database_that_another_program_still_changes_is_not_added(tmp_path):
    with duckdb.connect(str(tmp_path / "theirs.duckdb")) as connection:
        connection.execute("CREATE TABLE t AS SELECT 1 AS x")
    log = leave_a_log(tmp_path / "theirs.duckdb", "INSERT INTO t VALUES (2)")
    p = lowcodeml.create(tmp_path / "p")
    with pytest.raises(PipelineError, match="Close the program that uses it first") as refused:
        p.add(tmp_path / "theirs.duckdb")
    assert refused.value.code == "file_open" and log.exists()


def test_no_extension_is_fetched_while_a_file_is_opened(tmp_path, monkeypatch):
    given, connect = [], duckdb.connect
    monkeypatch.setattr(sql.duckdb, "connect", lambda *a, **more: given.append(more) or connect(*a, **more))
    sql._connect(tmp_path, []).close()
    assert given[0]["config"] == {"autoinstall_known_extensions": False, "autoload_known_extensions": False}


def test_the_lock_and_the_layer_are_in_the_package():
    assert Path(lowcodeml.__file__).with_name("store_files.py").is_file()
    text = Path(files.__file__).read_text(encoding="utf-8")
    assert not re.search(r"pyarrow", text)


def test_a_file_that_another_program_holds_is_said_in_words(tmp_path, monkeypatch):
    """Windows refuses to exchange a file that is open elsewhere. The import must not end with [WinError 5]."""
    p, moved = lowcodeml.create(tmp_path / "p"), os.replace
    for n in (1, 2):
        pl.DataFrame({"a": [n]}).write_parquet(tmp_path / f"{n}.parquet")
    p.add(tmp_path / "1.parquet", "one")

    def held(source, target):
        if Path(target).suffix == ".parquet" or Path(target).parent.name == "data":
            raise PermissionError(13, "Access is denied", str(source), 5, str(target))
        moved(source, target)

    with monkeypatch.context() as m:
        m.setattr(os, "replace", held)
        m.setattr(time, "sleep", lambda _: None)
        with pytest.raises(PipelineError, match="Another program, such as a virus scanner") as error:
            p.add(tmp_path / "2.parquet", "one")
    assert error.value.code == "file_open" and isinstance(error.value, PermissionError)
    assert p.query("select a from one").item() == 1
    p.add(tmp_path / "2.parquet", "one")
    assert p.query("select a from one").item() == 2


def test_a_file_in_other_pieces_is_not_written_twice(store, monkeypatch):
    """DuckDB fills its pieces of 122,880 rows from pieces of 125,000 twice, and the file gets twice as large."""
    n = 2 * files.BLOCK + 9_000
    rng = np.random.default_rng(0)
    rows = pl.DataFrame({f"x{i}": rng.normal(size=n) for i in range(4)}).with_row_index("i")
    sizes = []
    for pieces in (files.together(5), 100_000):
        work = store.path / ".tmp" / f"{pieces}"
        work.mkdir(parents=True)
        rows.write_parquet(work / "given.parquet", row_group_size=pieces)
        made = files._to_duckdb(work / "given.parquet", work)
        assert files.read(made).equals(rows)
        sizes.append(made.stat().st_size)
        assert (work / "pieces.parquet").exists() == (pieces == 100_000)
    assert sizes[1] < 1.1 * sizes[0]


def test_small_files_written_at_the_same_time_are_all_complete(store):
    def one(i):
        rows = pl.DataFrame({"i": [i] * (i % 7 + 1), "text": [f"a{i}"] * (i % 7 + 1)})
        file = stored(store, "duckdb", rows, f"t{i}")
        return file.suffix == ".duckdb" and files.read(file).equals(rows)

    with ThreadPoolExecutor(8) as pool:
        assert all(pool.map(one, range(60)))
    assert not list(store.path.rglob("*.wal*"))


def test_after_a_file_that_failed_the_next_one_is_written(store):
    rows = pl.DataFrame({"x": [1, 2]})
    stored(store, "duckdb", rows, "before")
    with pytest.raises(ValueError, match="stop"), files._writer():
        raise ValueError("stop")
    assert files._writers == {}
    assert files.read(stored(store, "duckdb", rows, "after")).equals(rows)


def test_only_few_values_are_written_without_a_limit_for_the_memory(store, monkeypatch):
    """Millions of equal rows make a tiny file, but still need memory."""
    asked, own = [], files._own_engine
    monkeypatch.setattr(files, "_own_engine", lambda *a: asked.append(a) or own(*a))
    stored(store, "duckdb", pl.DataFrame({"x": range(100)}), "few")
    assert asked == []
    many = pl.DataFrame({"x": pl.repeat(1, files.FEW + 1, eager=True)})
    assert files.read(stored(store, "duckdb", many, "many")).equals(many)
    assert len(asked) == 1
