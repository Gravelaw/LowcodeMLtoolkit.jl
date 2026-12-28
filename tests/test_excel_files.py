"""Tables and results as Excel files: the same cells come back, and text never becomes a formula (CL-29)."""

import asyncio
import datetime as dt
import zipfile

import fastexcel
import openpyxl
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import data
from lowcodeml.cli import main
from lowcodeml.look import look
from lowcodeml.portable import PipelineError

FRAME = pl.DataFrame(
    {
        "code": ["007", "=1+1", "Tromsø", None],
        "price": [1.25, -3.0, None, 0.1 + 0.2],
        "count": [1, None, 3, 999_999_999_999_999],
        "card": [1234567890123456789, 2, 3, None],
        "day": [dt.date(2026, 1, 31), None, dt.date(1999, 12, 31), dt.date(2024, 2, 29)],
        "seen": [dt.datetime(2026, 1, 31, 23, 59, 58), dt.datetime(2020, 1, 1), None, dt.datetime(2021, 6, 1, 12)],
        "yes": [True, False, None, True],
    }
)  # fmt: skip


@pytest.fixture
def kept(tmp_path):
    p = lc.create(tmp_path / "work" / "demo")
    FRAME.write_parquet(tmp_path / "t.parquet")
    p.add(tmp_path / "t.parquet", "t")
    return p


def cells(path):
    book = fastexcel.read_excel(path)
    return book.sheet_names, book.load_sheet(0, header_row=None, dtypes="string").to_polars().rows()


def test_the_same_cells_come_back(kept, tmp_path):
    made = kept.save_file("t", "t.xlsx")
    assert made["rows"] == 4 and made["notes"] == [
        "card is written as text: Excel cannot hold numbers of more than 15 digits."
    ]
    again = lc.create(tmp_path / "again")
    again.add(made["path"], "t")
    before, after = kept.frame("t"), again.frame("t")
    assert after.columns == before.columns
    for name in ("code", "count", "day", "seen", "yes"):
        assert after[name].to_list() == before[name].to_list(), name
    assert after["card"].cast(pl.String).to_list() == before["card"].cast(pl.String).to_list()
    assert after["price"].to_list() == pytest.approx(before["price"].to_list(), abs=1e-15)
    with zipfile.ZipFile(made["path"]) as book:
        assert not any(b"<f>" in book.read(n) for n in book.namelist() if "/sheet" in n)
    about = dict(
        fastexcel.read_excel(made["path"])
        .load_sheet("About", header_row=None)
        .to_polars()
        .select(pl.all())
        .rows()
    )
    assert about["Table"] == "t" and about["Made from"] == "t.parquet" and "15 digits" in about["Note"]


def test_every_door_writes_the_same_cells(kept, tmp_path):
    from test_mcp import Assistant, connect

    from lowcodeml.api import Workspace
    from lowcodeml.mcp_server import Server

    python = cells(kept.save_file("t", "one.xlsx")["path"])
    assert main(["save", "t", "--file", "two.xlsx", "-p", str(kept.store.path)]) == 0

    kept.assistants(people=["t"])  # none of its columns names people

    async def ask():
        client, answers = connect(Server(Workspace(tmp_path / "work", [])).mcp)
        async with client:
            await Assistant(client, answers)("write_table", project="demo", table="t", file="three.xlsx")

    asyncio.run(ask())
    for name in ("two.xlsx", "three.xlsx"):
        assert cells(kept.store.path / "exports" / name) == python


def test_what_a_sheet_cannot_hold_is_refused_in_words(tmp_path, monkeypatch):
    long = pl.DataFrame({"a": ["x" * 40_000]}).lazy()
    with pytest.raises(PipelineError, match="a has a longer text"):
        data.write_excel(long, tmp_path / "a.xlsx", [])
    monkeypatch.setattr(data, "EXCEL_ROWS", 3)
    with pytest.raises(PipelineError, match="holds 2 rows below the names"):
        data.write_excel(pl.DataFrame({"a": [1, 2, 3]}).lazy(), tmp_path / "b.xlsx", [])


def test_odd_values_and_names(tmp_path):
    odd = pl.DataFrame(
        {
            "old": [dt.date(1850, 1, 1), dt.date(2000, 1, 1)],
            "end": [float("inf"), float("nan")],
            "zone": pl.Series([dt.datetime(2026, 1, 1, 12), None]).dt.replace_time_zone("Europe/Oslo"),
        }
    )
    notes = data.write_excel(odd.lazy(), tmp_path / "odd.xlsx", [("Table", "x")], "History")
    assert notes == ["old is written as text: Excel cannot hold dates before 1900."]
    names, rows = cells(tmp_path / "odd.xlsx")
    assert names == ["History 1", "About"]
    assert rows[1][0] == "1850-01-01" and rows[1][1] is None and "12:00" in rows[1][2]


def test_the_numbers_of_a_chart(tmp_path):
    columns = [{"key": "a", "label": "Group"}, {"key": "b", "label": "Rows"}, {"key": "c", "label": "Rows"}]
    rows = [{"a": "=1+1", "b": 3, "c": 0.5}, {"a": 7, "b": None, "c": 2}, {"a": True, "b": 1}]
    made = data.numbers_excel("Rows by group", columns, rows, [["Note", "Only a sample."]])
    (tmp_path / "n.xlsx").write_bytes(made)
    _, seen = cells(tmp_path / "n.xlsx")
    assert seen[0] == ("Group", "Rows", "Rows 2")
    assert [r[0] for r in seen[1:]] == ["=1+1", "7", "yes"] and float(seen[1][2]) == 0.5
    assert data.numbers_excel("Empty", columns, [], [])


def test_excel_days_keep_the_type_of_the_table_before(tmp_path):
    """A project from before days were read as days has them as moments. Its models and combinations must go on."""
    p = lc.create(tmp_path / "work" / "shop", task="regression")
    rows = 120
    old = pl.DataFrame(
        {
            "id": range(rows),
            "bought": [dt.datetime(2024, 1, 1) + dt.timedelta(days=i % 90) for i in range(rows)],
            "price": [float(i % 7) for i in range(rows)],
            "bill": [i % 90 + 2.0 * (i % 7) for i in range(rows)],
        }
    )
    old.write_csv(tmp_path / "orders.csv", datetime_format="%Y-%m-%d %H:%M:%S")
    p.add(tmp_path / "orders.csv", "orders")
    kind = data.file_types(p.store, "orders")["bought"]
    assert kind == "datetime"
    p.roles("orders", bill="target", id="id")
    p.split("orders")
    run = p.train("ridge")

    book = tmp_path / "june.xlsx"
    data.write_excel(old.lazy(), book, [("From", "June")], "orders")
    p.add(book, "fresh")
    assert data.file_types(p.store, "fresh")["bought"] == "date"  # a table of its own has days
    p.add(book, "june", like="orders")
    p.add(book, "orders")
    for name in ("june", "orders"):
        assert data.file_types(p.store, name)["bought"] == kind
        assert p.frame(name).height < rows  # the test rows of before are known by their id
        with data.every_row():
            assert p.frame(name)["bought"].to_list() == old["bought"].to_list()
    p.predict(run, tmp_path / "orders.csv", tmp_path / "csv.csv")
    p.predict(run, book, tmp_path / "xlsx.csv")
    assert (tmp_path / "csv.csv").read_bytes() == (tmp_path / "xlsx.csv").read_bytes()


SMALL = [7.826218347350036e-08, 1e-12, 0.12345678901234, 0.5]


def cut_digits(patch) -> None:
    """Read as before PR 214: numbers have 9 decimals."""
    patch.setattr(data, "_all_digits", lambda book, sheet, skip, cells: cells)


def test_a_file_that_an_older_version_cut_is_read_again(tmp_path, monkeypatch):
    book = openpyxl.Workbook()
    for row in (["n", "w"], *([i, w] for i, w in enumerate(SMALL))):
        book.active.append(row)
    book.save(tmp_path / "lab.xlsx")
    p = lc.create(tmp_path / "p")
    with monkeypatch.context() as older:
        cut_digits(older)
        old = p.add(tmp_path / "lab.xlsx")
        p.add(tmp_path / "lab.xlsx", "kept")
    assert p.frame("lab")["w"].to_list() == [0.000000078, 0.0, 0.123456789, 0.5]
    new = p.add(tmp_path / "lab.xlsx", "other")
    assert p.frame("other")["w"].to_list() == SMALL and new["id"] != old["id"]
    assert not any("older version" in n for n in new["notes"])
    again = p.add(tmp_path / "lab.xlsx")
    assert p.frame("lab")["w"].to_list() == SMALL and again["id"] == new["id"]
    assert any("cut its numbers after 9 decimals" in n for n in again["notes"])
    assert p.frame("kept")["w"].to_list()[1] == 0.0  # nothing that is there changes by itself
    assert not any("older version" in n for n in p.add(tmp_path / "lab.xlsx")["notes"])


def test_test_rows_stay_locked_when_an_older_version_cut_the_file(tmp_path, monkeypatch):
    book = openpyxl.Workbook()
    book.active.append(["nr", "x", "y"])
    for i in range(100):
        x = (i * 37 % 101 + 0.123456) * 1e-8  # the first 9 decimals leave one digit or two
        book.active.append([i, x, i % 7 + x])
    book.save(tmp_path / "lab.xlsx")
    p = lc.create(tmp_path / "p", task="regression")
    with monkeypatch.context() as older:
        cut_digits(older)
        p.add(tmp_path / "lab.xlsx")
    p.roles("lab", y="target", nr="id")
    p.split("lab")
    seen = set(p.query("SELECT nr FROM lab")["nr"])
    assert len(seen) == 80
    for name in ("copy", "lab"):  # under another name, then in place of the table
        p.add(tmp_path / "lab.xlsx", name)
        rows = p.query(f"SELECT nr, x FROM {name}")
        assert set(rows["nr"]) == seen
        assert rows["x"].to_list() == pytest.approx(
            [(i * 37 % 101 + 0.123456) * 1e-8 for i in rows["nr"]], rel=1e-12
        )


def test_a_file_without_long_numbers_stays_the_same_table(tmp_path, monkeypatch):
    book = openpyxl.Workbook()
    for row in (["n", "w"], [1, 0.5], [2, 1.25]):
        book.active.append(row)
    book.save(tmp_path / "t.xlsx")
    p = lc.create(tmp_path / "p")
    with monkeypatch.context() as older:
        cut_digits(older)
        old = p.add(tmp_path / "t.xlsx")
    assert p.add(tmp_path / "t.xlsx")["id"] == old["id"]


def test_merged_cells_are_told(tmp_path):
    book = openpyxl.Workbook()
    sheet = book.active
    for row in (["site", "w", "x"], *([f"S{i}", i, i] for i in range(6))):
        sheet.append(row)
    sheet.merge_cells("A2:A4")
    sheet.merge_cells("B5:C5")  # within one row nothing is missing below
    book.save(tmp_path / "t.xlsx")
    notes = look(tmp_path / "t.xlsx")["notes"]
    assert [n.split(":")[0] for n in notes if "merged" in n] == ["site"]


def test_errors_and_empty_formulas_are_still_counted(tmp_path):
    book = openpyxl.Workbook()
    for row in (["a", "b"], ["=1/0", 1], [2, "#DIV/0!"], [3, "=1+1"]):
        book.active.append(row)
    book.save(tmp_path / "t.xlsx")
    notes = " ".join(look(tmp_path / "t.xlsx")["notes"])
    assert "b: 1 cell holds an Excel error" in notes and "a: 1 cell holds a formula" in notes
