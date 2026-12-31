"""The names of tables that nobody named: made from the names of files, the same at every door, and never those of a
table that came from something else."""

import gzip
import json
import shutil
import zipfile
from pathlib import Path

import openpyxl
import pytest
from test_ui import page, workbench  # noqa: F401

import lowcodeml as lc
from lowcodeml import PipelineError, parts
from lowcodeml.cli import main
from lowcodeml.data import table_name
from lowcodeml.project import check_name, fit_name

NAMES = {
    "sales_2024": "sales_2024",
    "sales+2024": "sales_2024",
    "sales.2024": "sales_2024",
    "sales,2024": "sales_2024",
    "sales (1)": "sales_1",
    "Q1 & Q2": "Q1_Q2",
    "(a) (b)": "a_b",
    "50% off": "50_off",
    "it's": "it_s",
    "umsätze": "umsatze",
    "umsa\u0308tze": "umsatze",  # as a Mac writes it
    "straße": "strasse",
    "बिक्री": "table",
    "_draft": "draft",
    "-draft": "draft",
    "draft_": "draft_",
    "a - b": "a - b",
    "a..b": "a__b",
    "con": "con_table",
    "+": "table",
    "x" * 70: "x" * 64,
    "y+" * 40: ("y_" * 32)[:63],
}


def rows(file, *values):
    file.parent.mkdir(exist_ok=True)
    file.write_text("id,v\n" + "".join(f"{i},{v}\n" for i, v in enumerate(values)), encoding="utf-8")
    return file


@pytest.fixture
def p(tmp_path):
    return lc.create(tmp_path / "p")


def tables(p):
    return {t: p.frame(t)["v"].to_list() for t in p.store.manifest()["tables"]}


@pytest.mark.parametrize("words", NAMES)
def test_words_become_a_usable_name(words):
    assert fit_name(words) == check_name(NAMES[words])


def test_the_page_makes_the_same_names(page, workbench):  # noqa: F811
    page.goto(workbench)
    made = "async (all) => { const { tableName } = await import('/core.js'); return all.map((w) => tableName(w)); }"
    assert page.evaluate(made, list(NAMES)) == list(NAMES.values())


def test_files_of_every_kind_with_other_signs(p, tmp_path):
    file = rows(tmp_path / "in" / "north+south.csv", 1, 2)
    packed = tmp_path / "in" / "east+west.csv.gz"
    packed.write_bytes(gzip.compress(b"id,v\n1,5\n"))
    with zipfile.ZipFile(tmp_path / "all+.zip", "w") as archive:
        archive.write(file, "in/one+two.csv")
        archive.write(file, "in/v1.2.csv")
    book = openpyxl.Workbook()
    book.active.title = "Q1.2024"
    book.active.append(["id", "v"])
    book.active.append([1, 2])
    shutil.copy(file, tmp_path / "in" / "copy.csv")
    book.save(tmp_path / "book+.xlsx")
    assert p.add(file)["table"] == "north_south"
    assert p.add(packed)["table"] == "east_west"
    assert p.add(tmp_path / "book+.xlsx")["table"] == "book"
    assert [t["table"] for t in p.add(tmp_path / "book+.xlsx", parts=True)] == ["Q1_2024"]
    assert [t["table"] for t in p.add(tmp_path / "all+.zip", parts=True)] == ["one_two", "v1_2"]
    folder = tmp_path / "in+out.old"
    (tmp_path / "in").rename(folder)
    assert table_name(folder) == "in_out_old"
    together = p.add(folder, as_one=True, files="*.csv", differ="keep")
    assert together["table"] == "in_out_old"


def test_parts_with_long_names_stay_apart():
    long = [parts.Part(Path(f"{'x' * 64}{n}.csv"), None, "") for n in (1, 2)]
    names = parts.names_for(long)
    assert len(set(names)) == 2 and all(check_name(n) for n in names)


@pytest.mark.parametrize(
    "first, second", [("sales_2024", "sales.2024"), ("x" * 64 + "1", "x" * 64 + "2"), ("s (1)", "s_1")]
)
def test_a_table_of_another_file_is_not_replaced(p, tmp_path, first, second):
    p.add(rows(tmp_path / f"{first}.csv", 1, 2))
    other = rows(tmp_path / f"{second}.csv", 3)
    before = tables(p)
    with pytest.raises(PipelineError, match="already, made from") as refused:
        p.add(other)
    assert refused.value.code == "exists" and tables(p) == before
    [name] = before
    p.add(other, name)  # somebody asked for it
    assert tables(p) == {name: [3]}


def test_the_same_file_still_updates_its_table(p, tmp_path):
    twin = rows(tmp_path / "twin.csv", 1, 2)
    file = rows(tmp_path / "sales+1.csv", 1, 2)  # the same rows, so both share what is stored
    p.add(twin)
    p.add(file)
    assert p.add(file)["replaced"] == 2
    assert p.add(rows(file, 7, 8, 9))["replaced"] == 2
    assert tables(p) == {"twin": [1, 2], "sales_1": [7, 8, 9]}
    moved = rows(tmp_path / "later" / "sales+1.csv", 4)
    assert p.add(moved)["table"] == "sales_1"


def test_a_sheet_of_another_workbook_is_not_replaced(p, tmp_path):
    def book(name, **sheets):
        made = openpyxl.Workbook()
        made.remove(made.active)
        for title, value in sheets.items():
            sheet = made.create_sheet(title)
            sheet.append(["id", "v"])
            sheet.append([1, value])
        made.save(tmp_path / name)
        return tmp_path / name

    jan = book("jan.xlsx", A=1, B=2)
    p.add(jan, parts=True)
    p.add(jan, parts=True)
    with pytest.raises(PipelineError, match="Put a word before"):
        p.add(book("feb.xlsx", New=0, B=3), parts=True)
    assert tables(p) == {"A": [1], "B": [2]}
    p.add(tmp_path / "feb.xlsx", "feb", parts=True)
    p.add(jan, sheet="A")
    with pytest.raises(PipelineError, match=r"made from A in jan\.xlsx"):
        p.add(jan, sheet="B")
    assert tables(p) == {"A": [1], "B": [2], "feb New": [0], "feb B": [3], "jan": [1]}


def test_one_file_does_not_replace_the_table_of_several(p, tmp_path):
    files = [rows(tmp_path / f"{n}.csv", n) for n in (1, 2)]
    p.add(files, as_one=True)
    p.add(files, as_one=True)
    with pytest.raises(PipelineError, match="several parts"):
        p.add(files[0])


def test_a_folder_of_parquet_files_updates_its_table(p, tmp_path):
    folder = tmp_path / "year.24"
    folder.mkdir()
    p.add(rows(tmp_path / "a.csv", 1))
    p.frame("a").select("id", "v").write_parquet(folder / "1.parquet")
    assert p.add(folder)["source"]["name"] == "year.24"
    assert p.add(folder)["table"] == "year_24"


def test_the_command_checks_all_names_first(tmp_path, monkeypatch, capsys):
    main(["create", str(tmp_path / "p+q")])
    assert "name: p_q" in capsys.readouterr().out
    monkeypatch.chdir(tmp_path / "p+q")
    p = lc.Project(".")
    p.add(rows(tmp_path / "s_1.csv", 1))
    plain, clash = str(rows(tmp_path / "plain.csv", 1)), str(rows(tmp_path / "s (1).csv", 2))
    assert main(["add", plain, clash]) == 3 and tables(p) == {"s_1": [1]}
    assert "'s_1' already" in capsys.readouterr().err
    assert main(["add", clash, "--look"]) == 0
    assert "note: The project has a table 's_1' already" in capsys.readouterr().out
    assert main(["add", clash, "--look", "--name", "s_1"]) == 0
    assert "note: Adding it replaces 1 row of 's_1'" in capsys.readouterr().out
    assert main(["add", clash, "--look", "--name", "b+c"]) == 3
    assert main(["add", clash, "--look", "--name", "b", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["tables"] == ["b"]
    twins = [plain, str(rows(tmp_path / "other" / "plain.csv", 5))]
    assert main(["add", *twins, "--look"]) == 0
    seen = capsys.readouterr().out
    assert "would become: plain" in seen and "would both become the table 'plain'" in seen
    assert main(["add", plain, str(rows(tmp_path / "it's.csv", 3))]) == 0
    assert tables(p) == {"s_1": [1], "plain": [1], "it_s": [3]}


def test_a_project_can_have_another_name_than_its_folder(tmp_path):
    assert main(["create", str(tmp_path / "x+"), "--name", "My shop"]) == 0
    assert lc.Project(tmp_path / "x+").store.manifest()["name"] == "My shop"
    assert main(["create", str(tmp_path / "y"), "--name", "a+b"]) == 3 and not (tmp_path / "y").exists()
    assert lc.create(tmp_path / "नया").store.manifest()["name"] == "project"


def test_a_file_that_is_there_twice(p, tmp_path):
    folder = tmp_path / "twice"
    for name in ("a", "b"):
        rows(folder / f"{name}.csv", 1, 2)
    with pytest.raises(PipelineError) as refused:
        p.add(folder, as_one=True)
    said = str(refused.value)
    assert "same file, so their rows would count twice. Leave one of them out" in said
    assert "Put them together" not in said and refused.value.code == "parts_differ"
    kept = p.add(folder, as_one=True, differ="keep")
    assert kept["rows"] == 4 and any("rows count twice" in n for n in kept["notes"])
