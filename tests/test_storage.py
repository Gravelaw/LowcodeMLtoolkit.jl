"""Which form a project uses for its tables, and moving them to the other one."""

import errno
import json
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
import xlsxwriter
from conftest import people
from test_store_files import every_kind, leave_a_log

import lowcodeml as lc
from lowcodeml import data, project, storage
from lowcodeml import store_files as files
from lowcodeml.actions import run_action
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
from lowcodeml import data, project, storage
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


# ---- imported Parquet files


@pytest.fixture
def imported(tmp_path, monkeypatch):
    """A project that keeps its rows as DuckDB files, with a Parquet file that somebody imported, and that file."""
    monkeypatch.setattr(project, "STORAGE", "duckdb")
    monkeypatch.setattr(storage, "GRACE", 0)
    file = tmp_path / "people.parquet"
    people(300).write_parquet(file)
    p = lc.create(tmp_path / "project", task="classification")
    p.add(file)
    return p, file


def original(p, table: str = "people") -> Path:
    return data.source_file(p.store, p.store.table_entry(table)["snapshot"])


def test_an_imported_parquet_file_stays_as_it_was_given(imported, tmp_path):
    p, file = imported
    kept = original(p)
    assert (kept.name, kept.read_bytes()) == ("source.parquet", file.read_bytes())
    p.roles("people", left="target")
    p.split("people")
    p.save_query("SELECT city, count(*) AS n FROM people GROUP BY city", "cities")
    others = [f for f in p.store.path.rglob("*") if f.suffix in files.FORMS.values() and f != kept]
    assert len(others) >= 4 and {f.suffix for f in others} == {
        ".duckdb"
    }  # typed rows, both parts, the result
    # Several files put together are no file of the user, so they are kept like everything that the app makes.
    folder = tmp_path / "parts"
    folder.mkdir()
    for n in range(2):
        pl.DataFrame({"x": range(5)}).write_parquet(folder / f"{n}.parquet")
    p.add(folder, "parts")
    assert original(p, "parts").name == "source.duckdb"
    # And it is read like before: other types, steps and all rows.
    p.types("people", branch="category")
    typed = files.read(data.view_path(p.store, "people"))
    assert typed["income"].equals(people(300)["income"]) and typed["branch"].dtype == pl.String
    assert file.read_bytes() == kept.read_bytes()


def test_a_conversion_leaves_imported_files_out_and_says_so(imported, capsys):
    p, file = imported
    p.frame("people")
    p.save_query("SELECT city FROM people", "cities")
    kept, before = original(p), p.storage()
    size = file.stat().st_size
    assert (before["given"], before["given_bytes"], before["other_form"]) == (1, size, 0)
    assert before["files"] == len(list(p.store.path.glob("data/*/*.duckdb")))
    for form in ("parquet", "duckdb"):
        told = p.storage(form, convert=True)
        assert (told["converted"], told["other_form"], told["given"]) == (before["files"], 0, 1)
        assert kept.read_bytes() == file.read_bytes() and not kept.with_suffix(".duckdb").exists()
    assert main(["storage", "--project", str(p.store.path)]) == 0
    assert "Imported Parquet files stay as they were given: 1 file, " in capsys.readouterr().out


def test_a_changed_original_is_noticed_and_an_import_repairs_it(imported):
    p, file = imported
    rows, kept = p.frame("people"), original(p)
    whole = kept.read_bytes()
    people(300, seed=1).write_parquet(kept)
    assert p.frame("people").equals(rows)  # the typed rows are there already
    with pytest.raises(
        PipelineError, match=r"copy of people\.parquet is damaged.*Import people\.parquet again"
    ):
        p.types("people", branch="category")
        p.frame("people")
    p.add(file, "people")
    assert kept.read_bytes() == whole
    p.types("people", branch="category")
    assert p.frame("people").drop("branch").equals(rows.drop("branch"))


@pytest.mark.parametrize("size", [0.5, 0])
def test_a_cut_off_original_is_named_and_repaired_under_its_own_name(imported, size):
    p, file = imported
    rows, kept = p.frame("people"), original(p)
    whole = kept.read_bytes()
    for again in ({"name": "people"}, {"name": "next", "like": "people"}):
        p.types("people", branch="category" if "like" not in again else "text")  # not read in this type yet
        kept.write_bytes(whole[: int(len(whole) * size)])
        with pytest.raises(PipelineError, match=r"copy of people\.parquet is damaged") as error:
            p.frame("people")
        assert error.value.code == "integrity"
        p.add(file, **again)
        assert kept.read_bytes() == whole
        assert p.frame("people").drop("branch").equals(rows.drop("branch"))


def test_a_damaged_original_does_not_stop_another_file_with_its_layout(imported, tmp_path):
    p, _ = imported
    p.types("people", branch="category")
    original(p).write_bytes(b"")
    people(200, seed=2).write_parquet(tmp_path / "newer.parquet")
    made = p.add(tmp_path / "newer.parquet", "newer", like="people")
    assert "people.parquet is damaged" in made["compared"]["not_compared"]


def as_file(rows: pl.DataFrame, file: Path) -> Path:
    if file.suffix == ".parquet":
        rows.write_parquet(file)
    elif file.suffix == ".xlsx":
        rows.write_excel(file)
    else:
        rows.write_csv(file)
    return file


@pytest.mark.parametrize("ending", ["parquet", "csv", "xlsx"])
def test_another_file_in_the_place_of_an_original_is_never_used(tmp_path, ending):
    """Export and prediction read the original itself, so they would use other rows without a word."""
    file = as_file(people(300), tmp_path / f"people.{ending}")
    p = lc.create(tmp_path / "project", task="classification")
    p.add(file, "people")
    p.roles("people", left="target")
    p.split("people")
    run = p.train("logistic")["id"]
    before = p.predict(run, "people", tmp_path / "before.csv")
    kept = original(p)
    whole = kept.read_bytes()
    as_file(people(300, seed=1), kept)
    said = rf"copy of people\.{ending} is damaged"
    with pytest.raises(PipelineError, match=said):
        p.export(run, tmp_path / "script")
    with pytest.raises(PipelineError, match=said):
        p.predict(run, "people", tmp_path / "after.csv")
    with pytest.raises(PipelineError, match=said):
        p.types("people", branch="category")
        p.frame("people")
    assert not (tmp_path / "after.csv").exists()
    p.add(file, "people")
    assert kept.read_bytes() == whole
    after = p.predict(run, "people", tmp_path / "after.csv")
    assert (tmp_path / "after.csv").read_bytes() == (tmp_path / "before.csv").read_bytes()
    assert after["rows"] == before["rows"] == 300


def in_parts(rows: pl.DataFrame, folder: Path) -> Path:
    folder.mkdir(exist_ok=True)
    rows[:100].write_parquet(folder / "1.parquet")
    rows[100:].write_parquet(folder / "2.parquet")
    return folder


@pytest.mark.parametrize("form", ["duckdb", "parquet"])
@pytest.mark.parametrize("made", ["query", "copy", "files"])
@pytest.mark.parametrize("damage", ["cut", "empty", "another"])
def test_a_damaged_table_that_the_app_wrote_is_noticed_and_made_again(
    tmp_path, monkeypatch, form, made, damage
):
    monkeypatch.setattr(storage, "GRACE", 0)
    monkeypatch.setattr(project, "STORAGE", {"duckdb": "parquet", "parquet": "duckdb"}[form])
    p = lc.create(tmp_path / "project", task="classification")
    p.add(as_file(people(300), tmp_path / "people.csv"), "people")

    def make(name="made"):
        if made == "query":
            p.save_query("SELECT * FROM people", "made")
        elif made == "copy":
            p.save_copy("people", name)
        else:
            p.add(in_parts(people(300), tmp_path / "parts"), "made")

    make()
    p.storage(form, convert=True)  # the file is another one now, with the same rows
    kept = original(p, "made")
    assert kept.suffix == f".{form}"
    p.roles("made", left="target")
    p.split("made")
    run = p.train("logistic")["id"]
    p.predict(run, "made", tmp_path / "before.csv")
    rows, whole = files.read(kept), kept.read_bytes()
    kept.unlink()
    if damage == "another":
        assert files.write(p.store, rows.reverse(), kept.with_suffix("")) == kept
    else:
        kept.write_bytes(whole[: len(whole) // 2] if damage == "cut" else b"")
    again = {
        "query": "Make it again",
        "copy": "Make a copy of 'people' again",
        "files": "Import the same files",
    }
    for read in (
        lambda: p.predict(run, "made", tmp_path / "after.csv"),
        lambda: p.export(run, tmp_path / "script"),
    ):
        with pytest.raises(PipelineError, match=f"is damaged.*{again[made]}"):
            read()
    p.storage(
        {"duckdb": "parquet", "parquet": "duckdb"}[form]
    )  # and the project may want the other form by now
    make("another" if made == "copy" else "made")
    assert files.read(original(p, "made")).equals(rows)
    assert len([f for f in kept.parent.iterdir() if f.stem == "source"]) == 1
    p.predict(run, "made", tmp_path / "after.csv")
    assert (tmp_path / "after.csv").read_bytes() == (tmp_path / "before.csv").read_bytes()


def test_a_damaged_table_of_several_sheets_is_repaired_by_the_same_file(tmp_path):
    with xlsxwriter.Workbook(tmp_path / "book.xlsx") as book:
        for sheet, seed in (("north", 1), ("south", 2)):
            people(80, seed=seed).write_excel(book, worksheet=sheet)
    p = lc.create(tmp_path / "project")

    def add():
        p.add(tmp_path / "book.xlsx", "both", parts=["north", "south"], as_one=True)

    add()
    kept = original(p, "both")
    rows = files.read(kept)
    kept.unlink()
    kept.write_bytes(b"")
    with pytest.raises(PipelineError, match=r"copy of several files is damaged.*Import the same files again"):
        data.source_scan(p.store, "both")
    add()
    assert files.read(original(p, "both")).equals(rows)


def test_a_damaged_saved_result_says_how_to_get_it_back(tmp_path):
    p = lc.create(tmp_path / "project", task="analysis")
    p.add(as_file(people(300), tmp_path / "people.csv"), "people")
    run = p.find_groups("people", 3)
    p.save_result(run, "groups")
    kept = original(p, "groups")
    rows = files.read(kept)
    kept.unlink()
    kept.write_bytes(b"")
    with pytest.raises(PipelineError, match=r"is damaged.*Save this result again, under another name"):
        data.source_scan(p.store, "groups")
    p.save_result(run, "again")
    assert files.read(original(p, "groups")).equals(rows)


def test_a_text_file_from_before_its_checksum_was_noted_works_and_gets_one(tmp_path):
    file = as_file(people(50), tmp_path / "people.csv")
    p = lc.create(tmp_path / "project")
    p.add(file, "people")
    kept = original(p)
    about = kept.with_name("meta.json")
    about.write_text(json.dumps({k: v for k, v in json.loads(about.read_text()).items() if k != "checksum"}))
    whole = kept.read_bytes()
    kept.write_bytes(whole[:-20])
    p.add(file, "people")
    assert kept.read_bytes() == whole and json.loads(about.read_text())["checksum"]


def test_a_table_takes_the_room_of_both_files(imported):
    p, file = imported
    p.frame("people")
    folder = original(p).parent
    typed = [f for f in folder.glob("*.duckdb")]
    both = file.stat().st_size + sum(f.stat().st_size for f in typed)
    assert typed and both <= storage.sizes(p.store)["people"] <= both + 20_000  # and what describes them
    run_action(p.store, "remove_table", {"table": "people"})
    item = next(i for i in p.disk_space()["items"] if i["kind"] == "table")
    assert item["bytes"] >= both
    p.free_space([item["id"]])
    assert not [f for f in folder.glob("*") if f.suffix in files.FORMS.values()]


def test_a_project_with_an_original_can_be_handed_on(imported, tmp_path):
    p, file = imported
    p.roles("people", left="target")
    p.split("people")
    run = p.train("logistic")
    shutil.copytree(p.store.path, tmp_path / "with somebody [else]")
    shutil.rmtree(p.store.path)
    other = lc.open(tmp_path / "with somebody [else]")
    assert original(other).read_bytes() == file.read_bytes()
    other.types("people", branch="category")  # typed rows are made from the original once more
    assert files.count(data.view_path(other.store, "people")) == 300
    assert other.storage("parquet", convert=True)["failed"] == []
    other.export(run["id"], tmp_path / "script")
    assert (tmp_path / "script" / "data" / "train.parquet").read_bytes() == file.read_bytes()


def test_a_table_with_an_original_is_updated_from_a_new_file(imported, tmp_path):
    p, file = imported
    steps = [{"op": "drop_missing", "columns": ["age"]}]
    data.set_steps(p.store, "people", steps)
    first, before = original(p), p.frame("people")
    (tmp_path / "new").mkdir()
    newer = tmp_path / "new" / "people.parquet"
    people(350, seed=2).write_parquet(newer)
    p.add(newer)
    assert original(p).read_bytes() == newer.read_bytes() and p.store.table_entry("people")["steps"] == steps
    assert p.frame("people").height == people(350, seed=2)["age"].drop_nulls().len()
    assert first.read_bytes() == file.read_bytes()  # for whoever goes back, until the disk space is freed
    old = next(i for i in p.disk_space()["items"] if i["kind"] == "table")
    assert old["title"] == "Earlier rows of people" and old["bytes"] > file.stat().st_size
    p.add(file)
    assert original(p) == first and p.frame("people").equals(before)


def test_steps_on_an_original_can_be_undone(imported):
    p, file = imported
    before = p.frame("people")
    data.set_steps(p.store, "people", [{"op": "drop_missing", "columns": ["age"]}])
    p.types("people", branch="category")
    assert p.frame("people").height < 300
    data.set_steps(p.store, "people", [])
    p.types("people", branch="integer")
    assert p.frame("people").equals(before) and original(p).read_bytes() == file.read_bytes()
