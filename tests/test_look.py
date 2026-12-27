"""A file as it would arrive, before it is added (IM-01): odd files, ordinary ones, and the same answer at all doors."""

import datetime as dt
import random
import time

import openpyxl
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import PipelineError, reading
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
        path = tmp_path / f"{number}.csv"
        frame.write_csv(path, separator=rng.choice(",;\t|"))
        if not any(any(row) for row in frame.rows()):
            continue
        seen = look(path)
        assert asked(seen) == [], (path.read_text()[:300], seen["questions"])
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
