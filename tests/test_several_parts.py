"""Sheets, tables of a database, packed files and folders: each part a table, or all of them one (IM-03)."""

import gzip
import sqlite3
import zipfile

import duckdb
import openpyxl
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import PipelineError, parts
from lowcodeml.look import look

MONTHS = ["Jan", "Feb", "Mar"]


@pytest.fixture
def book(tmp_path):
    made = openpyxl.Workbook()
    made.remove(made.active)
    for at, month in enumerate(MONTHS):
        sheet = made.create_sheet(month)
        for row in (["id", "w"], *[[i, i + at + 0.5] for i in range(3)]):
            sheet.append(row)
    made.create_sheet("Notes")
    made.save(tmp_path / "year.xlsx")
    return tmp_path / "year.xlsx"


@pytest.fixture
def p(tmp_path):
    return lc.create(tmp_path / "p")


def folder_of(tmp_path, **files):
    folder = tmp_path / "sales"
    folder.mkdir(exist_ok=True)
    for name, text in files.items():
        (folder / f"{name}.csv").write_text(text)
    return folder


def test_what_a_workbook_holds_and_all_of_it(p, book):
    seen = look(book)
    assert [(s["name"], s["rows"], s["columns"]) for s in seen["parts"][:3]] == [(m, 3, 2) for m in MONTHS]
    added = p.add(book, parts=True)
    assert [a["table"] for a in added] == MONTHS  # the empty sheet is no table
    one = p.add(book, "year", parts=MONTHS, as_one=True)
    assert (one["rows"], one["columns"]) == (9, ["id", "w", "from_file"])
    assert p.store.table_entry(one["table"])["roles"] == {"from_file": "ignore"}  # new rows come without it
    frame = p.frame("year")
    assert frame["from_file"].to_list() == [m for m in MONTHS for _ in range(3)]
    assert frame["w"].to_list() == [0.5, 1.5, 2.5, 1.5, 2.5, 3.5, 2.5, 3.5, 4.5]
    assert [f["name"] for f in one["source"]["files"]] == MONTHS and one["source"]["name"] == "year.xlsx"
    with pytest.raises(PipelineError, match="Not in the file: May"):
        p.add(book, parts=["May"])


def test_sheets_of_one_workbook_do_not_share_their_test_rows(tmp_path, book):
    from lowcodeml import data

    p = lc.create(tmp_path / "locked", task="regression")
    p.add(book, parts=True)
    assert not data._rows_alike(p.store, "Jan", "Feb")
    p.add(book, "again", sheet="Jan")
    assert data._rows_alike(p.store, "Jan", "again")


def test_a_folder_becomes_one_table(p, tmp_path):
    folder = folder_of(tmp_path, week10="id,w\n5,1.5\n", week2="id,w\n1,2\n2,3\n", other="x\n1\n")
    (folder / "read me.md").write_text("no data")
    one = p.add(folder, as_one=True, files="week*")
    frame = p.frame("sales")
    assert frame["from_file"].to_list() == ["week2.csv", "week2.csv", "week10.csv"]
    assert one["types"]["w"] == "number" and frame["w"].to_list() == [2, 3, 1.5]
    again = p.add([folder / "week2.csv", folder / "week10.csv"], "two", as_one=True, source_column="week")
    assert again["columns"][-1] == "week"
    with pytest.raises(PipelineError, match="No data files like"):
        p.add(folder, as_one=True, files="*.xlsx")
    outside = tmp_path / "secret.csv"
    outside.write_text("id\n1\n")
    (folder / "week3.csv").symlink_to(outside)
    with pytest.raises(PipelineError, match="leads out"):
        parts.files_in(folder, "week*", folder)


def test_parts_that_differ_are_named_first(p, tmp_path):
    folder = folder_of(
        tmp_path,
        jan="id,Qty,w\n1,2,1\n",
        feb="id,Quantity,w\n2,3,unknown\n",
        mar="id,Qty,w\n3,4,1\n",
        copy="id,Qty,w\n1,2,1\n",
    )
    with pytest.raises(PipelineError) as refused:
        p.add(folder, as_one=True)
    said = str(refused.value)
    assert "copy.csv and jan.csv are the same file" in said
    assert "feb.csv has no Qty and has Quantity" in said and "Quantity and Qty" in said
    assert refused.value.code == "parts_differ" and not p.store.manifest()["tables"]
    (folder / "copy.csv").unlink()
    one = p.add(folder, as_one=True, same={"Quantity": "Qty"})
    assert one["columns"] == ["id", "Qty", "w", "from_file"]
    assert p.frame("sales")["Qty"].to_list() == [3, 2, 4]
    assert any("'w' is text in feb.csv, and a number in the rest" in n for n in one["notes"])
    kept = p.add(folder, "kept", as_one=True, differ="keep")
    assert kept["columns"] == ["id", "Quantity", "w", "Qty", "from_file"]
    assert p.frame("kept")["Qty"].to_list() == [None, 2, 4]


def test_packed_files(p, tmp_path):
    (tmp_path / "t.csv.gz").write_bytes(gzip.compress(b"id,w\n1,2\n2,3\n"))
    assert look(tmp_path / "t.csv.gz")["rows"] == [{"id": 1, "w": 2}, {"id": 2, "w": 3}]
    added = p.add(tmp_path / "t.csv.gz")
    assert (added["table"], added["rows"], added["source"]["name"]) == ("t", 2, "t.csv.gz")
    with zipfile.ZipFile(tmp_path / "all.zip", "w") as archive:
        archive.writestr("a/jan.csv", "id,w\n1,2\n")
        archive.writestr("a/feb.csv", "id,w\n2,3\n4,5\n")
        archive.writestr("__MACOSX/a/._jan.csv", "x")
        archive.writestr("about.txt.md", "x")
    assert [s["name"] for s in look(tmp_path / "all.zip")["parts"]] == ["a/jan.csv", "a/feb.csv"]
    with pytest.raises(PipelineError, match="holds 2 files") as several:
        p.add(tmp_path / "all.zip")
    assert several.value.code == "parts"
    assert p.add(tmp_path / "all.zip", "one", sheet="a/feb.csv")["rows"] == 2
    assert [a["table"] for a in p.add(tmp_path / "all.zip", parts=True)] == ["jan", "feb"]
    assert p.add(tmp_path / "all.zip", "both", as_one=True)["rows"] == 3
    assert not list((p.store.path / ".tmp").glob("*"))


@pytest.mark.parametrize("name", ["../evil.csv", "/etc/evil.csv", "a/../../evil.csv", "C:\\evil.csv"])
def test_a_zip_with_an_unsafe_name_is_refused(p, tmp_path, name):
    with zipfile.ZipFile(tmp_path / "bad.zip", "w") as archive:
        archive.writestr(name, "id\n1\n")
    with pytest.raises(PipelineError, match="unsafe name"):
        p.add(tmp_path / "bad.zip")


def test_a_packed_file_that_is_larger_than_it_says(p, tmp_path, monkeypatch):
    monkeypatch.setattr(parts, "MOST_UNPACKED", 1000)
    (tmp_path / "t.csv.gz").write_bytes(gzip.compress(b"id,w\n" + b"1,2\n" * 1000))
    with pytest.raises(PipelineError, match="more than") as refused:
        p.add(tmp_path / "t.csv.gz")
    assert refused.value.code == "too_large"
    (tmp_path / "bad.csv.gz").write_bytes(b"no gzip at all")
    with pytest.raises(PipelineError, match="could not be unpacked"):
        p.add(tmp_path / "bad.csv.gz")


def databases(tmp_path):
    with sqlite3.connect(tmp_path / "s.sqlite") as one:
        one.executescript(
            "CREATE TABLE a(id, w); INSERT INTO a VALUES (1, 2.5), (2, 3); CREATE TABLE b(id, w);"
        )
        one.execute("INSERT INTO b VALUES (7, 1)")
    one.close()
    with duckdb.connect(str(tmp_path / "d.duckdb")) as two:
        two.execute(
            "CREATE TABLE a AS SELECT 1 AS id, 2.5 AS w UNION ALL SELECT 2, 3; CREATE TABLE b AS SELECT 7 AS id, 1.0 AS w"
        )
    return ["s.sqlite", "d.duckdb"]


def test_tables_of_a_database(p, tmp_path):
    for name in databases(tmp_path):
        seen = look(tmp_path / name)
        assert [(s["name"], s["columns"]) for s in seen["parts"]] == [("a", 2), ("b", 2)]
        assert (seen["rows_in_file"], len(seen["rows"])) == (2, 2)
        with pytest.raises(PipelineError, match="holds 2 tables: a, b"):
            p.add(tmp_path / name)
        assert p.add(tmp_path / name, "b", sheet="b")["rows"] == 1
        assert p.add(tmp_path / name, "both", as_one=True)["rows"] == 3
        assert p.frame("both")["from_file"].to_list() == ["a", "a", "b"]
        with pytest.raises(PipelineError, match="No table named 'c'"):
            p.add(tmp_path / name, sheet="c")
        assert p.add(tmp_path / name, "asked", sql="SELECT max(w) AS w FROM a")["rows"] == 1


def test_parquet_and_text_together(p, tmp_path):
    folder = tmp_path / "mixed"
    folder.mkdir()
    pl.DataFrame({"id": [1, 2], "w": [1.5, 2.5]}).write_parquet(folder / "a.parquet")
    (folder / "b.csv").write_text("id,w\n3,4\n")
    p.add(folder, as_one=True)
    assert p.frame("mixed")["w"].to_list() == [1.5, 2.5, 4]
    assert p.types("mixed")["w"] == "number"


GERMAN = "id;price\n1;1,5\n2;2,25\n"
ENGLISH = 'id,price\n3,"1,500"\n4,"12,000"\n'


def test_each_part_is_read_by_its_own_decimal_mark(p, tmp_path):
    folder = folder_of(tmp_path, de=GERMAN, us=ENGLISH)
    added = p.add(folder, "prices", as_one=True)
    assert p.frame("prices")["price"].to_list() == [1.5, 2.25, 1500, 12000]
    assert any("decimal mark in de.csv" in n for n in added["notes"])
    folder_of(tmp_path, de="id;price\n1;1,500\n", us=ENGLISH)  # here only the semicolon tells
    p.refresh("prices")
    assert p.frame("prices")["price"].to_list() == [1.5, 1500, 12000]


def test_a_later_file_with_another_decimal_mark(p, tmp_path):
    folder = folder_of(tmp_path, a=GERMAN)
    folder_of(tmp_path, b=GERMAN + "5;3,5\n")
    p.add(folder, "prices", as_one=True)
    folder_of(tmp_path, us=ENGLISH)
    p.refresh("prices")
    assert p.frame("prices")["price"].to_list() == [1.5, 2.25, 1.5, 2.25, 3.5, 1500, 12000]


def test_a_part_that_does_not_say_its_decimal_mark_is_a_question(p, tmp_path):
    folder = folder_of(tmp_path, de=GERMAN)
    (folder / "x.txt").write_text("id\tprice\n3\t1,500\n")
    with pytest.raises(PipelineError, match=r"'price' of x\.txt") as caught:
        p.add(folder, "prices", as_one=True)
    assert caught.value.code == "decimal_mark"
    for kind, value in (("amount", 1500), ("amount_comma", 1.5)):
        p.add(folder, kind, as_one=True, types={"price": kind})
        assert p.frame(kind)["price"].to_list() == [1.5, 2.25, value]
    (folder / "x.txt").write_text("id\tprice\n3\t2,500\n")
    p.refresh("amount")  # the answer holds for the next time
    assert p.frame("amount")["price"].to_list() == [1.5, 2.25, 2500]


def test_a_workbook_that_is_open_in_excel_does_not_stop_its_folder(p, tmp_path, book):
    folder = tmp_path / "books"
    folder.mkdir()
    (folder / "m1.xlsx").write_bytes(book.read_bytes())
    (folder / "~$m1.xlsx").write_bytes(b"\x05me" * 50)
    assert [f.name for f in parts.files_in(folder)] == ["m1.xlsx"]
    (folder / "m2.xlsx").write_bytes(b"no workbook")
    with pytest.raises(PipelineError, match=r"m2\.xlsx"):
        p.add(folder, "all", as_one=True)


def test_one_cell_in_the_last_corner_does_not_end_the_app(p, tmp_path):
    import openpyxl

    far = openpyxl.Workbook()
    far.active.append(["a", "b"])
    far.active.append([1, 2])
    far.active["XFD1048576"] = 1
    far.save(tmp_path / "far.xlsx")
    for read in (look, p.add):
        with pytest.raises(PipelineError, match="reaches to cell XFD1048576, but only 5 of its"):
            read(tmp_path / "far.xlsx")
