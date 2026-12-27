"""What a file keeps of the types: a CSV file through a small file beside it, the others by themselves."""

import json

import openpyxl
import pytest
from test_api import client, finish, home, start  # noqa: F401

import lowcodeml as lc
from lowcodeml import codes, data, types_file

ROWS = """n,price,eu,day,at,start,took,sure,size,zip,grade,score
1,$1.10,"1.200,50",31/12/2024,2024-07-01T22:30:00+00:00,22:30,36:15,yes,3,01234,low,1
2,$2.25,"3,5",01/02/2024,2024-01-27T00:30:00+00:00,06:05,0:30:36,no,200,00001,high,2
3,,,,,,,,,,middle,
"""


@pytest.fixture
def full(tmp_path):
    (tmp_path / "t.csv").write_text(ROWS)
    p = lc.create(tmp_path / "p", task="analysis")
    p.add(tmp_path / "t.csv", "t")
    p.types("t", at="datetime:Europe/Berlin", took="duration_h", start="time", size="uint8", zip="text")
    codes.set_names(
        p.store,
        "t",
        {"grade": {"kind": "steps", "order": ["low", "middle", "high"]}, "score": {"1": "bad", "2": "good"}},
    )
    return p


@pytest.mark.parametrize("kind", ["csv", "parquet", "duckdb"])
def test_a_table_that_was_saved_and_added_again_is_the_same(full, kind):
    out = full.save_file("t", f"out.{kind}")["path"]
    made = full.add(out, "again")
    assert full.frame("again").equals(full.frame("t"))
    types = full.types("again")
    assert types["price"] == "decimal_2" and types["at"] == "datetime:Europe/Berlin"
    assert (types["start"], types["took"], types["day"]) == ("time", "duration_h", "date")
    if kind == "csv":
        assert (types["zip"], types["size"], types["eu"]) == ("text", "uint8", "number")
        entry = full.store.table_entry("again")["codes"]
        was = full.store.table_entry("t")["codes"]
        assert was["grade"]["said"] and "said" not in was["score"]  # nobody chose what the scores mean
        # The file can come from anybody, so it only proposes a meaning. Models follow it once a person saved it.
        assert entry == was | {"grade": {k: v for k, v in was["grade"].items() if k != "said"}}
        assert any("Models follow what grade means only once" in n for n in made["notes"])
        assert any("Types from out.csv.types.json" in n for n in made["notes"])


def test_an_excel_file_says_what_a_length_of_time_counts(full):
    book = openpyxl.load_workbook(full.save_file("t", "out.xlsx")["path"])
    about = {row[0].value: row[1].value for row in book["About"]}
    assert about["Column took"] == "Lengths of time, in hours" and "Berlin" in about["Column at"]


def test_a_type_that_does_not_fit_and_a_broken_file_are_said(tmp_path):
    (tmp_path / "t.csv").write_text("a,b,c\n1,2,x\n2,3.5,y\n")
    p = lc.create(tmp_path / "p", task="analysis")
    place = types_file.place(tmp_path / "t.csv")
    said = {
        "format": 1,
        "types": {"a": "number", "b": "integer", "c": "no such type", "gone": "text"},
        "meaning": {"a": {"kind": "labels", "names": {"1": "one"}, "said": True}, "c": {"names": 3}, "b": []},
    }
    place.write_text(json.dumps(said))
    made = p.add(tmp_path / "t.csv", "t")
    assert p.types("t") == {"a": "number", "b": "number", "c": "category"}
    assert any(
        "'b' the type integer, but 1 value does not fit it. It stays number." in n for n in made["notes"]
    )
    assert any("What c means could not be read" in n for n in made["notes"])
    for number, text in enumerate(("{", "[]", '{"format": 9, "types": {}}', "[" * 100_000)):
        place.write_text(text)
        made = p.add(tmp_path / "t.csv", f"broken_{number}")
        assert any("cannot be read, so the types were worked out" in n for n in made["notes"])


def test_a_table_that_is_replaced_keeps_its_own_types(full, tmp_path):
    out = full.save_file("t", "out.csv")["path"]
    full.add(out, "again")
    full.types("again", zip="category")
    full.add(out, "again")
    assert full.types("again")["zip"] == "category"


def test_every_table_as_a_csv_file_has_its_types(full):
    from lowcodeml.storage import save_tables

    folder = data.Path(save_tables(full.store, "csv")["folder"])
    assert {f.name for f in folder.iterdir()} == {"t.csv", "t.csv.types.json"}


def test_the_browser_sends_both_files(client, home):  # noqa: F811
    url = "/api/projects/demo/uploads"
    types = {"format": 1, "types": {"zip": "text", "at": "datetime:Europe/Berlin"}}
    rows = b"zip,at\n01234,2024-07-01 22:30\n00001,2024-07-02 10:00\n"
    key = client.post(url, params={"name": "mine.csv"}, content=rows).json()["upload"]
    for name, belongs in (("other.csv.types.json", key), ("mine.csv.types.json", "../x"), ("x.csv", key)):
        assert client.post(url, params={"name": name, "beside": belongs}, content=b"{}").status_code == 422
    sent = client.post(url, params={"name": "mine.csv.types.json", "beside": key}, content=json.dumps(types))
    assert (sent.status_code, sent.json()["upload"]) == (201, key)
    result = finish(client, start(client, "import", upload=key))["result"]
    assert result["table"] == "mine"
    assert client.get("/api/projects/demo").json()["tables"]["mine"]["types"] == types["types"]
