"""A file as it would arrive, before it is added (IM-01): odd files, ordinary ones, and the same answer at all doors."""

import datetime as dt
import random
import re
import time

import openpyxl
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import PipelineError, data, reading
from lowcodeml import portable as core
from lowcodeml.look import look

ROWS = "".join(f"{i},Town {i % 7},{i * 1.5}\n" for i in range(1, 41))


def many(line: str, rows: int = 12) -> str:
    return "".join(line.format(i=i, d=f"{i + 1:02d}", x=i * 7 % 10) + "\n" for i in range(rows))


# Each odd file: what it holds, the names and first row that are right, and the question that is asked, if any.
ODD = {
    "semicolons": ("a;b\n" + many("{i},5;{i}"), ["a", "b"], ["0.5", 0], None),
    "tabs in a csv": ("a\tb c\n" + many("{i}\tx y"), ["a", "b c"], [0, "x y"], None),
    "vertical bars": ("a|b\n" + many("{i}|{x}"), ["a", "b"], [0, 0], None),
    "another sign": (
        "id^town^w\n" + many("{i}^Oslo^{x}.5"),
        ["id", "town", "w"],
        [0, "Oslo", 0.5],
        "separator",
    ),
    "colons": ("id:w\n" + many("{i}:{x}"), ["id", "w"], [0, 0], "separator"),
    "titles above": (
        "Sales of May\nby hand\n\nid,town,w\n" + ROWS,
        ["id", "town", "w"],
        [1, "Town 1", 1.5],
        "title_rows",
    ),
    "a title with a lone quote": ('Report "May\nid;w\n' + many("{i};{x}"), ["id", "w"], [0, 0], "title_rows"),
    "two rows of names": (
        "region,2023,,2024,\n,Q1,Q2,Q1,Q2\n" + many("north,{i},2,3,4"),
        ["region", "2023 Q1", "2023 Q2", "2024 Q1", "2024 Q2"],
        ["north", 0, 2, 3, 4],
        "two_rows",
    ),
    "no names": (
        many("{i},P00{x},8{x}.6", 30),
        ["column 1", "column 2", "column 3"],
        [0, "P000", 80.6],
        "names_or_data",
    ),
    "years as names": (
        "country,2021,2022\n" + many("no{i},5,{x}"),
        ["country", "2021", "2022"],
        ["no0", 5, 0],
        None,
    ),
    "zeros in front": ("id,w\n" + many("00{i},{x}"), ["id", "w"], ["000", 0], None),
    "lines too short": (
        "id,site,w\n" + many("{i},A,{x}") + "7,8\n9,8\n",
        ["id", "site", "w"],
        [0, "A", 0],
        "short_lines",
    ),
    "lines too long": (
        "id,site,w\n" + many("{i},A,{x}") + "7,A,8,9\n",
        ["id", "site", "w"],
        [0, "A", 0],
        "long_lines",
    ),
    "a break in a value": ('id,said\n1,"a\nb"\n' + many("{i},c"), ["id", "said"], [1, "a\nb"], None),
    "a separator in quotes": (
        'id,town\n1,"Oslo, Norway"\n' + many("{i},Rome"),
        ["id", "town"],
        [1, "Oslo, Norway"],
        None,
    ),
    "single quotes": (
        "id,town\n1,'Oslo, Norway'\n" + many("{i},'Rome, Italy'"),
        ["id", "town"],
        [1, "Oslo, Norway"],
        None,
    ),
    "a backslash before a quote": (
        'id,said\n1,"he said \\"no, never\\" twice"\n' + many('{i},"x"'),
        ["id", "said"],
        [1, 'he said "no, never" twice'],
        None,
    ),
    "doubled quotes": (
        'id,said\n1,"he said ""no"""\n' + many("{i},x"),
        ["id", "said"],
        [1, 'he said "no"'],
        None,
    ),
    "empty lines": ("id,w\n\n1,2\n\n" + many("{i},{x}"), ["id", "w"], [1, 2], None),
    "the same name twice": ("w,w\n" + many("{i},{x}"), ["w", "w (2)"], [0, 0], None),
    "a separator at the end": ("id,w,\n" + many("{i},{x},"), ["id", "w", "column 3"], [0, 0, None], None),
    "windows line ends": ("id,w\r\n1,2\r\n3,4\r\n", ["id", "w"], [1, 2], None),
    "old mac line ends": ("id,w\r1,2\r3,4\r", ["id", "w"], [1, 2], None),
}
LETTERS = {
    "western": ("stad,w\nMalmö,1\nÅrhus,2\nTromsø,3\n", "cp1252", "Malmö", None),
    "central european": (
        "miasto,w\nŁódź,1\nTomaszów Maz.,2\nPiła,3\nWłocławek,4\n",
        "cp1250",
        "Łódź",
        "encoding",
    ),
    "cyrillic": ("город,w\nМосква,1\nКазань,2\nТверь,3\n", "cp1251", "Москва", "encoding"),
    "japanese": ("都市,w\n東京,1\n大阪,2\n京都,3\n", "cp932", "東京", "encoding"),
    "utf-16": ("town,w\nMalmö,1\nRome,2\n", "utf-16", "Malmö", None),
    "utf-8 with a mark": ("town,w\nMalmö,1\nRome,2\n", "utf-8-sig", "Malmö", None),
}


def asked(seen: dict) -> list[str]:
    return [q["code"] for q in seen["questions"]]


@pytest.mark.parametrize("name", ODD)
def test_an_odd_file_is_read_rightly_or_asks(tmp_path, name):
    content, names, first, question = ODD[name]
    (tmp_path / "odd.csv").write_text(content, encoding="utf-8", newline="")
    seen = look(tmp_path / "odd.csv")
    assert asked(seen) == ([question] if question else []), seen["questions"]
    assert [c["name"] for c in seen["columns"]] == names
    if name == "semicolons":  # a decimal comma
        first = [0.5, 0]
    assert list(seen["rows"][0].values()) == first
    # The import refuses the same question, and the setting that is named answers it.
    p = lc.create(tmp_path / "p")
    if question:
        with pytest.raises(PipelineError) as refused:
            p.add(tmp_path / "odd.csv")
        assert refused.value.code == question and not p.store.manifest()["tables"]
    answers = {k: v for q in seen["questions"] for k, v in q["setting"].items()}
    added = p.add(tmp_path / "odd.csv", **answers)
    assert added["columns"] == names and added["types"] == {c["name"]: c["type"] for c in seen["columns"]}
    assert added["rows"] == seen["rows_in_file"] and seen["exact"]


@pytest.mark.parametrize("name", LETTERS)
def test_letters_of_other_lands(tmp_path, name):
    content, encoding, town, question = LETTERS[name]
    (tmp_path / "t.csv").write_bytes(content.encode(encoding))
    seen = look(tmp_path / "t.csv")
    assert asked(seen) == ([question] if question else [])
    assert next(iter(seen["rows"][0].values())) == town
    if question:
        assert town in seen["questions"][0]["details"][0]["reads"]


def test_ordinary_files_raise_no_question(tmp_path):
    rng = random.Random(7)
    words = ["Oslo", "New York", "São Paulo", "a, b", 'the "best"', "", "N/A", "x-1", "3 kg"]
    makers = [
        lambda: rng.randint(0, 9999),
        lambda: round(rng.uniform(-5, 5), 3),
        lambda: rng.choice(words),
        lambda: f"2024-0{rng.randint(1, 9)}-1{rng.randint(0, 9)}",
        lambda: rng.choice(["yes", "no"]),
        lambda: f"{rng.randint(1, 28)}/{rng.randint(1, 12)}/2024",
        lambda: f"user{rng.randint(1, 99)}@mail.org",
        lambda: "free text; with, signs: " * rng.randint(0, 3),
        lambda: f"0{rng.randint(0, 9)}:{rng.randint(10, 59)}",
    ]
    for number in range(50):
        chosen = [rng.choice(makers) for _ in range(rng.randint(2, 9))]
        rows = rng.choice([1, 2, 5, 300])
        frame = pl.DataFrame(
            {f"col_{i}": [str(make()) for _ in range(rows)] for i, make in enumerate(chosen)}
        )
        path, separator = tmp_path / f"{number}.csv", rng.choice(",;\t|")
        frame.write_csv(path, separator=separator)
        if not any(any(row) for row in frame.rows()):
            continue
        seen = look(path)
        # Numbers of 3 decimals between semicolons can be thousands, unless another column has a clear decimal.
        numbers = [
            [v for v in frame[c] if "." in v]
            for c in frame.columns
            if frame[c].str.contains(r"^-?\d+(\.\d+)?$").all()
            and frame[c].str.contains(".", literal=True).any()
        ]
        both = [all(re.fullmatch(r"-?[1-9]\d*\.\d{3}", v) for v in values) for values in numbers]
        doubt = separator == ";" and bool(both) and all(both)
        # So can a few dates in which no day is above 12.
        days = [
            [v.split("/") for v in frame[c]]
            for c in frame.columns
            if frame[c].str.contains(r"^\d+/\d+/2024$").all()
        ]
        unclear = any(all(int(day) <= 12 for day, _, _ in values) for values in days)
        assert asked(seen) == ["day_or_month"] * unclear + ["thousands"] * doubt, (
            path.read_text()[:300],
            seen["questions"],
        )
        assert [c["name"] for c in seen["columns"]] == frame.columns


def test_settings_that_somebody_chooses(tmp_path):
    text = "# made by a machine\nid w  z\n-  kg -\n1  5  a\n# pause\n2 6 b\n"
    (tmp_path / "t.txt").write_text(text)
    how = {"separator": " ", "comment": "#", "skip_below": 1}
    seen = look(tmp_path / "t.txt", **how)
    assert (asked(seen), seen["rows"]) == ([], [{"id": 1, "w": 5, "z": "a"}, {"id": 2, "w": 6, "z": "b"}])
    assert seen["settings"]["separator"] == {"value": " ", "how": "chosen"}
    assert seen["settings"]["encoding"]["how"] == "found"
    p = lc.create(tmp_path / "p")
    p.add(tmp_path / "t.txt", **how)
    assert p.frame("t")["w"].to_list() == [5, 6]
    for wrong in (
        {"separator": "ab"},
        {"quote": "x"},
        {"name_rows": 3},
        {"skip_below": -1},
        {"colour": "red"},
    ):
        with pytest.raises(PipelineError):
            look(tmp_path / "t.txt", **wrong)


def test_a_chosen_type_is_the_same_after_adding_and_next_month(tmp_path):
    for name, extra in (("may", ""), ("june", "X9,3,5\n")):
        (tmp_path / f"{name}.csv").write_text(f"id,w,note\n{many('{i},{x},ab')}{extra}")
    types = {"id": "text", "w": "number", "note": "leave_out"}
    seen = look(tmp_path / "may.csv", types=types)
    assert [(c["type"], c["found"]) for c in seen["columns"]] == [
        ("text", "integer"),
        ("number", "integer"),
        ("leave_out", "category"),
    ]
    assert seen["rows"][1]["id"] == "1"
    p = lc.create(tmp_path / "p")
    p.add(tmp_path / "may.csv", types=types)
    assert p.types("may") == {"id": "text", "w": "number", "note": "category"}
    assert p.store.manifest()["tables"]["may"]["roles"] == {"note": "ignore"}
    p.add(tmp_path / "june.csv", like="may")
    assert p.types("june") == p.types("may")
    # With a chosen type of its own the new file does not follow the table before.
    p.add(tmp_path / "may.csv", "again", like="may", types={"w": "integer"})
    assert p.types("again")["w"] == "integer"


def test_values_that_do_not_fit_a_chosen_type(tmp_path):
    (tmp_path / "t.csv").write_text("id,day\n1,2024-01-02\n2,soon\n3,later\n")
    seen = look(tmp_path / "t.csv", types={"day": "date"})
    assert [r["day"] for r in seen["rows"]] == ["2024-01-02", {"raw": "soon"}, {"raw": "later"}]
    assert (seen["misfits"]["day"]["count"], seen["misfits"]["day"]["of"]) == (2, 3)
    p = lc.create(tmp_path / "p")
    with pytest.raises(PipelineError) as refused:
        p.add(tmp_path / "t.csv", types={"day": "date"})
    assert refused.value.code == "misfits" and not p.store.manifest()["tables"]
    p.add(tmp_path / "t.csv", types={"day": "date"}, accept_blanks=["day"])
    assert p.frame("t")["day"].to_list() == [dt.date(2024, 1, 2), None, None]
    p.add(tmp_path / "t.csv", "own", types={"day": "date"}, own_types=["day"])
    assert p.types("own")["day"] == "category"
    with pytest.raises(PipelineError, match="No column"):
        p.add(tmp_path / "t.csv", "none", types={"nope": "date"})


def test_a_split_stays_when_a_file_comes_again_with_other_types(tmp_path, csv):
    p = lc.create(tmp_path / "p", task="classification")
    first = p.add(csv)
    assert p.add(csv, types={"branch": "text"})["id"] == first["id"]
    assert "types" not in first["options"]


def test_the_way_of_reading_is_used_again(tmp_path):
    for name in ("may", "june"):
        (tmp_path / f"{name}.csv").write_text("Report\nx\nid^w\n" + many("{i}^{x}"))
    (tmp_path / "july.csv").write_text("id^w\n" + many("{i}^{x}"))
    p = lc.create(tmp_path / "p")
    p.add(tmp_path / "may.csv", separator="^", header_row=3)
    p.add(tmp_path / "june.csv", like="may")
    assert p.frame("june")["w"].to_list() == p.frame("may")["w"].to_list()
    # Without its title rows, the names of the next file stand elsewhere: no rows may get lost.
    p.add(tmp_path / "july.csv", like="may")
    assert p.frame("july").height == 12


def test_excel_with_two_rows_of_names_and_units(tmp_path):
    book = openpyxl.Workbook()
    for row in (
        ["Report of sales"],
        ["region", 2023, None, 2024],
        [None, "Q1", "Q2", "Q1"],
        *[["north", i, 2, 3] for i in range(9)],
    ):
        book.active.append(row)
    book.save(tmp_path / "b.xlsx")
    seen = look(tmp_path / "b.xlsx")
    assert seen["questions"][0]["setting"] == {"header_row": 2, "name_rows": 2}
    assert [c["name"] for c in seen["columns"]] == ["region", "2023 Q1", "2023 Q2", "2024 Q1"]
    assert seen["rows"][1] == {"region": "north", "2023 Q1": 1, "2023 Q2": 2, "2024 Q1": 3}
    p = lc.create(tmp_path / "p")
    assert p.add(tmp_path / "b.xlsx", header_row=2, name_rows=2)["rows"] == 9
    assert p.add(tmp_path / "b.xlsx", "less", header_row=2, name_rows=2, skip_below=2)["rows"] == 7


def test_a_large_file_shows_at_once(tmp_path):
    line = "".join(f"{i},Town {i % 7},{i * 1.5},2024-01-02\n" for i in range(1000, 2000)).encode()
    path = tmp_path / "large.csv"
    with open(path, "wb") as handle:
        handle.write(b"id,town,w,day\n")
        for _ in range(4000):
            handle.write(line)
        handle.write(b"X17,Rome,2.5,2024-01-02\n" * 5)
    began = time.perf_counter()
    seen = look(path)
    assert time.perf_counter() - began < 5  # below 1 s on a free computer
    # The last lines were read, too.
    assert seen["columns"][0]["found"] == "text"
    assert not seen["exact"] and seen["part"]
    assert seen["rows_in_file"] == pytest.approx(4_000_005, rel=0.02)
    p = lc.create(tmp_path / "p")
    look(path, folder=p.store.path)
    assert not list(p.store.path.glob("look-*"))


def test_a_large_file_in_utf_16(tmp_path):
    path = tmp_path / "wide.csv"
    path.write_bytes(("id,town\n" + "1,Malmö\n" * 200_000).encode("utf-16"))
    seen = look(path)
    assert seen["rows"][0] == {"id": 1, "town": "Malmö"} and not seen["exact"]


def test_other_kinds_of_files(tmp_path):
    frame = pl.DataFrame({"id": [1, 2], "day": [dt.date(2024, 1, 2)] * 2})
    frame.write_parquet(tmp_path / "t.parquet")
    (tmp_path / "t.json").write_text('[{"id": 1, "day": "2024-01-02"}, {"id": 2, "day": "2024-01-02"}]')
    for name in ("t.parquet", "t.json"):
        seen = look(tmp_path / name)
        assert (seen["rows_in_file"], seen["exact"]) == (2, True)
        assert seen["rows"] == [{"id": 1, "day": "2024-01-02"}, {"id": 2, "day": "2024-01-02"}]


def test_two_rows_of_names_are_only_seen_where_they_are():
    data = [["a", "1", "2", "3"]] * 4
    assert reading.two_name_rows([["", "2023", "", "2024"], ["town", "Q1", "Q2", "Q1"], *data], 0)
    assert not reading.two_name_rows([["Report:", "May 2024", "", ""], ["town", "x", "y", "z"], *data], 0)
    assert not reading.two_name_rows([["town", "x", "y", ""], ["a", "1", "2", "3"], *data], 0)
    assert reading.two_name_rows([["town", "2023", "", "2024"], ["", "Q1", "Q2", "Q1"], *data], 0)


DOUBTS = "day;due;price;w\n" + "".join(f"0{i}/03/2024;04/0{i}/2024;1.00{i};{i}\n" for i in range(1, 8))


def test_a_doubt_about_dates_or_thousands_is_an_open_question(tmp_path):
    path = tmp_path / "t.csv"
    path.write_text(DOUBTS, encoding="utf-8")
    seen = look(path)
    days, thousands = seen["questions"]
    assert days["code"] == "day_or_month" and [d["column"] for d in days["details"]] == ["day", "due"]
    assert days["setting"] == {"types": {"day": "date_dmy", "due": "date_dmy"}}
    assert "01/03/2024" in days["text"] and "written day first, 31/12/2024" in days["text"]
    assert thousands["code"] == "thousands" and thousands["setting"] == {"types": {"price": "number"}}
    # Nobody is stopped: until there is an answer, dates stay text and the dot is the decimal mark.
    p = lc.create(tmp_path / "p")
    assert p.add(path)["types"]["day"] == "category"
    answered = {"day": "date_dmy", "due": "date_mdy", "price": "amount_comma"}
    assert look(path, types={"day": "date_dmy"})["questions"][0]["details"][0]["column"] == "due"
    assert not look(path, types=answered)["questions"]
    assert (
        p.add(path, "again", types=answered)["types"] | answered
        == p.add(path, "third", like="again")["types"] | answered
    )
    assert p.frame("third")["price"].to_list()[:2] == [1001.0, 1002.0]
    # Another number shows what the dot is in this file.
    path.write_text(DOUBTS.replace(";1\n", ";0.25\n").replace("w\n", "w\n", 1), encoding="utf-8")
    assert asked(look(path)) == ["day_or_month"]


def test_a_wide_file_is_soon_there(tmp_path):
    rows = [",".join(f"c{i}" for i in range(400))]
    rows += [
        ",".join(["a", "7", "1.5", f"{r % 28 + 1}/03/2024", "2024-01-05 10:00"] * 80) for r in range(300)
    ]
    (tmp_path / "wide.csv").write_text("\n".join(rows), encoding="utf-8")
    asked_for: list[str] = []
    real = core.cast_expr

    def cast(name, kind, dtype, **more):
        asked_for.append(kind)
        return real(name, kind, dtype, **more)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(core, "cast_expr", cast)
        seen = look(tmp_path / "wide.csv")
    assert [c["type"] for c in seen["columns"][:5]] == [
        "category",
        "integer",
        "number",
        "date_dmy",
        "datetime",
    ]
    # Reading dates is the slow part, so it is only tried where values look like one.
    assert sum(kind.startswith("date") for kind in asked_for) <= 6 * 80


def test_norway_is_not_a_no(tmp_path):
    rows = zip(
        ["NO", "NA", "NO", "NA"], ["Null", "Berg", "O’Neil", "Å. Li"], ["no", "no", "no", "no"], ["yes", "no", "", "yes"],
        ["true"] * 4, ["1'234.50", "2'000", "3", "15"], ["\u22123", "4", "5", "6"], strict=True,
    )  # fmt: skip
    text = "land,name,flag,both,sure,swiss,minus\n" + "".join(",".join(r) + "\n" for r in rows)
    (tmp_path / "t.csv").write_text(text, encoding="utf-8")
    seen = look(tmp_path / "t.csv")
    kinds = {c["name"]: c["type"] for c in seen["columns"]}
    assert kinds == dict.fromkeys(("land", "name", "flag", "swiss", "minus"), "category") | dict.fromkeys(
        ("both", "sure"), "boolean"
    )
    assert [r["land"] for r in seen["rows"]] == ["NO", None, "NO", None]
    said = {n.split("'")[1]: n for n in seen["notes"]}
    assert "NA is read as blank, in 2 rows" in said["land"] and "Namibia" in said["land"]
    assert "Null or Na is read as blank, in 1 row." in said["name"]
    assert "a sign that is not read" in said["swiss"] and "a sign that is not read" in said["minus"]
    assert said.keys() == {"land", "name", "swiss", "minus"}


def test_a_large_table_is_read_in_the_same_way(tmp_path, monkeypatch):
    n = 6000
    columns = {
        "land": ["NO"] * n,
        "late": ["yes"] * (n - 1) + ["no"],
        "swiss": ["1'234.50"] * n,
        "word": ["a", "b"] * (n // 2),
    }
    lf = pl.DataFrame({"__row": range(n), **columns}).lazy()
    monkeypatch.setattr(data, "LARGE", 5000)
    kinds, notes = data.infer_types(lf, n)
    assert kinds == {"land": "category", "late": "boolean", "swiss": "category", "word": "category"}
    assert len(notes) == 1 and notes[0].startswith("'swiss'")


@pytest.mark.parametrize(
    "values", [["250", "1.234", "12.500", "980", "3.750", "15"], ["1.001"], ["1.001", "2.500"]]
)
def test_whole_amounts_with_dots_are_a_question(tmp_path, values):
    path = tmp_path / "t.csv"
    path.write_text("k;umsatz\n" + "".join(f"a{i};{v}\n" for i, v in enumerate(values)), encoding="utf-8")
    seen = look(path)
    assert asked(seen) == ["thousands"] and "." in seen["questions"][0]["details"][0]["value"]
    right = look(path, types={"umsatz": "amount_comma"})
    assert [r["umsatz"] for r in right["rows"]] == [float(v.replace(".", "")) for v in values]
    assert not right["questions"] and not right["misfits"]
    path.write_text(path.read_text(encoding="utf-8").replace("1.", "1.5"), encoding="utf-8")
    assert asked(look(path)) == []


@pytest.mark.parametrize("rows", [30, 30_000])  # a large file is settled another way
def test_times_of_day_are_found(tmp_path, rows):
    made = pl.DataFrame(
        {
            "day": [f"{1 + i % 28:02}/03/2024" for i in range(rows)],
            "at": [f"{i % 24:02}:{i % 60:02}:07" for i in range(rows)],
            "short": [f"{i % 24}:{i % 60:02}" for i in range(rows)],
            "half": [f"{1 + i % 12}:{i % 60:02} {'AP'[i % 2]}M" for i in range(rows)],
            "lap": [f"{10 + i % 40}:{i % 60:02}" for i in range(rows)],  # minutes and seconds
        }
    )
    made.write_csv(tmp_path / "t.csv")
    seen = look(tmp_path / "t.csv")
    assert [c["type"] for c in seen["columns"]] == [
        "date_dmy",
        "time",
        "time",
        "time",
        "category",
    ]
    assert seen["rows"][1]["at"] == "01:01:07" and seen["rows"][1]["half"] == "14:01:00"
    assert any("'at' is read as a time of day. If it says how long" in n for n in seen["notes"])
    assert not any(n.startswith("'half' is read") for n in seen["notes"])  # AM and PM leave no doubt
    assert any("'day' has the date and 'at' the time of day" in n for n in seen["notes"])
    p = lc.create(tmp_path / "p")
    p.add(tmp_path / "t.csv")
    assert p.types("t") == {c["name"]: c["type"] for c in seen["columns"]}
    assert p.frame("t", exact=True)["at"][1] == dt.time(1, 1, 7)
    found = [f["steps"][0]["formula"] for f in p.suggest_cleaning("t")["found"] if f["kind"] == "dates"]
    assert "with_time([day], at)" in found and "with_time([day], lap)" not in found


def test_a_chosen_type_says_how_it_is_written(tmp_path):
    (tmp_path / "t.csv").write_text("day,paid\n25/01/2024,1.125\n26/01/2024,2.5\n")
    seen = look(tmp_path / "t.csv", types={"day": "date", "paid": "decimal_2"})
    assert {c: f["written"] for c, f in seen["misfits"].items()} == {"day": "date_dmy", "paid": "decimal_3"}
    (tmp_path / "t.csv.types.json").write_text(
        '{"format": 1, "types": {"paid": "decimal_3", "day": "integer"}}'
    )
    seen = look(tmp_path / "t.csv")
    assert [c["type"] for c in seen["columns"]] == ["date_dmy", "decimal_3"]
    assert any("gives 'day' the type integer" in n for n in seen["notes"])


@pytest.mark.parametrize("other, likely", [("2,5", "amount_comma"), ("2,500", "number"), ("x", "number")])
def test_a_decimal_comma_elsewhere_says_what_a_dot_is(tmp_path, other, likely):
    (tmp_path / "t.csv").write_text(f"price;w\n1.200;{other}\n3.400;{other}\n")
    question, *others = look(tmp_path / "t.csv")["questions"]
    assert question["setting"] == {"types": {"price": likely}}
    assert [q["code"] for q in others] == (["commas"] if other == "2,500" else [])
