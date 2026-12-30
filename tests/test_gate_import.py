"""What an assistant learns from a file: names of columns, line numbers and what is in doubt, but no value of a row."""

from __future__ import annotations

import json
import re

import polars as pl
import pytest
from test_gate import NO, P, T, ask, server

import lowcodeml as lc
from lowcodeml import counted
from lowcodeml.api import Workspace
from lowcodeml.mcp_server import Server

ROW = r"Hansen|Moreau|Fossum|9310190|8450077"
FOLDER = {"folder": "shared"}


@pytest.fixture
def anyio_backend():
    return "asyncio"


pytestmark = pytest.mark.anyio


@pytest.fixture
def home(tmp_path):
    (tmp_path / "work").mkdir()
    shared = tmp_path / "shared"
    shared.mkdir()
    lc.create(tmp_path / "work" / "demo")
    return tmp_path


def lines(home, name: str, *text: str) -> None:
    (home / "shared" / name).write_text("\n".join(text) + "\n", encoding="utf-8")


async def test_a_question_about_a_file_shows_no_row(home):
    lines(home, "bare.csv", "Hansen,9310190,4.5", *(f"n{i},{i},1.5" for i in range(40)))
    lines(home, "long.csv", "id,who,pay", "1,Hansen,Ola,9310190", *(f"{i},n{i},{i}" for i in range(2, 60)))
    lines(home, "short.csv", "id,who,pay", *("8450077,Moreau" for _ in range(5)), "7,a,1")
    lines(home, "two.csv", ",2023,,2024", "id,pay,age,pay", *(f"{i},{i},{i},{i}" for i in range(20)))
    (home / "shared" / "signs.csv").write_bytes(
        "id,who\n1,Fossumø\n2,Moreauå\n3,łHansen\n".encode("cp1250", "replace")
    )
    app = server(home)
    names = ("bare", "long", "short", "two", "signs")
    looked = await ask(app, [("look_at_file", {**P, **FOLDER, "file": f"{n}.csv"}) for n in names])
    added = await ask(app, [("import_file", {**P, **FOLDER, "file": f"{n}.csv", "table": n}) for n in names])
    for name, (_, error, text), (_, _, refused) in zip(names, looked, added, strict=True):
        assert not error, (name, text)
        for said in (text, refused):
            assert not any(one in said for one in ROW.split("|")), (name, said)
    seen = {n: json.loads(text) for n, (_, _, text) in zip(names, looked, strict=True)}
    assert "header_row" in seen["bare"]["questions"][0]["text"], "the assistant can still ask the person"
    assert seen["bare"]["questions"][0]["setting"] == {"header_row": 0}
    assert "line 2" in seen["long"]["questions"][0]["text"]
    assert [c["name"] for c in seen["long"]["columns"]] == ["column 1", "column 2", "column 3"]
    assert "long_lines" in added[1][2] and "header_row" in added[0][2]


async def test_a_row_of_data_is_not_sent_as_names(home):
    lines(home, "staff.csv", "id,who", "1,Hansen", *(f"{i},Moreau" for i in range(2, 40)))
    file = {**P, **FOLDER, "file": "staff.csv"}
    app = server(home)
    for chosen in ({"header_row": 2}, {"header_row": 1, "name_rows": 2}, {"name_rows": 2}):
        calls = [("look_at_file", {**file, **chosen}), ("import_file", {**file, **chosen, "table": "a"})]
        calls.append(("import_together", {**P, **FOLDER, "path": "staff.csv", "table": "b", **chosen}))
        found = await ask(app, calls, NO)
        assert [error for _, error, _ in found] == [False, True, True], found
        assert not any("Hansen" in text or "Moreau" in text for _, _, text in found), found


async def test_names_of_columns_that_are_people_stay_here(home):
    marks = "day,Anna Hansen,Luc Moreau,Ida Fossum"
    lines(home, "marks.csv", marks, *(f"2024-01-{d:02},{d},{d},{d}" for d in range(1, 29)))
    [(_, error, text)] = await ask(server(home), [("look_at_file", {**P, **FOLDER, "file": "marks.csv"})])
    assert not error and not any(n in text for n in ROW.split("|")), text
    assert [c["name"] for c in json.loads(text)["columns"]] == [f"column {i}" for i in range(1, 5)]


async def test_values_that_do_not_fit_are_not_named(home):
    lines(home, "staff.csv", "id,pay", *(f"{i},{i * 3}" for i in range(300)))
    app = server(home)
    first = {**T, **FOLDER, "file": "staff.csv"}
    await ask(app, [("import_file", first)])
    lines(home, "staff.csv", "id,pay", *(f"{i},{i * 3}" for i in range(300)), "301,Hansen 9310190")
    found = await ask(app, [("import_file", {**first, "replace": True}), ("refresh_table", T)])
    for tool, error, text in found:
        assert error and "Hansen" not in text and "9310190" not in text, (tool, text)
        assert "accept_blanks" in text and "pay" in text, (tool, text)
    [(_, error, text)] = await ask(app, [("refresh_table", {**T, "accept_blanks": ["pay"]})])
    assert not error and "301 rows now, 300 before" in text, text
    assert "1 of 301" not in text


async def test_several_files_and_a_table_from_its_folder(home):
    folder = home / "shared" / "months"
    folder.mkdir()
    for name, columns in (("may", "id,pay"), ("june", "id,wage")):
        (folder / f"{name}.csv").write_text(f"{columns}\n" + "\n".join(f"{i},{i}" for i in range(50)) + "\n")
    app = server(home)
    asked = {**P, **FOLDER, "path": "months", "table": "all"}
    [(_, error, text)] = await ask(app, [("import_together", asked)])
    assert error and "may.csv lacks 1 and has 1 more" in text and "wage" not in text and "pay" not in text, (
        text
    )
    calls = [
        ("import_together", {**asked, "same": {"wage": "pay"}}),
        ("refresh_table", {**P, "table": "all"}),
        ("describe_project", P),
    ]
    made = await ask(app, calls)
    assert [error for _, error, _ in made] == [False] * 3, made
    assert json.loads(made[0][2])["rows"] == "about 100", "nobody has said yet who the rows are about"
    assert "Nothing new" in made[1][2]


async def test_names_without_a_match_stay_here(home):
    left = pl.DataFrame({"who": ["Ola Hansen", "Luc Moreau"] * 20, "pay": range(40)})
    left.write_csv(home / "shared" / "pay.csv")
    pl.DataFrame({"who": ["Ola Hanssen", "Luc Moreau"], "age": [1, 2]}).write_csv(home / "shared" / "age.csv")
    p = lc.open(home / "work" / "demo")
    p.add(home / "shared" / "pay.csv", "pay")
    p.add(home / "shared" / "age.csv", "age")
    p.combine("pay", "age", on="who", same={"who": {"Ola Hanssen": "Ola Hansen"}}, save="both")
    match = {**P, "recipe": {"base": "pay", "tables": ["age"], "on": [["who", "who"]]}}
    found = await ask(
        server(home),
        [
            ("suggest_names", match),
            ("save_unmatched", {**match, "table": "alone"}),
            ("try_combine", {**P, "recipe": {"base": "pay", "tables": ["age"]}}),
            ("column_origin", {**P, "table": "both", "column": "age"}),
            ("describe_project", P),
        ],
    )
    for tool, _, text in found:
        assert "Hans" not in text and "Moreau" not in text, (tool, text)
    assert [error for _, error, _ in found] == [True, False, False, False, False], found[1]
    assert "person" in found[0][2]


async def test_texts_that_could_be_numbers_are_not_shown(home):
    p = lc.open(home / "work" / "demo")
    pl.DataFrame({"id": range(30), "pay": range(30)}).write_csv(home / "a.csv")
    pl.DataFrame({"id": range(30), "pay": ["9310190 kr", *map(str, range(28)), "Hansen"]}).write_csv(
        home / "b.csv"
    )
    p.add(home / "a.csv", "a")
    p.add(home / "b.csv", "b")
    [(_, error, text)] = await ask(
        server(home), [("try_combine", {**P, "recipe": {"tables": ["a", "b"], "how": "rows"}})]
    )
    assert not error and "Hansen" not in text and "9310190" not in text, text
    assert json.loads(text)["mixed"] == [{"column": "pay", "numbers_in": ["a"], "text_in": ["b"]}]


async def test_one_file_for_each_person(home):
    folder = home / "shared" / "patients"
    folder.mkdir()
    people = ("Anna Hansen", "Luc Moreau", "Ida Fossum", "Per Lund", "Eva Berg", "Jon Dahl", "Kim Vik")
    for i, name in enumerate(people):
        rows = "\n".join(f"{n},{n * 1.5}" for n in range(1131 + i))
        (folder / f"{name}.csv").write_text(f"day,pay\n{rows}\n")
    app, p = server(home), lc.open(home / "work" / "demo")
    calls = [("import_together", {**P, **FOLDER, "path": "patients", "table": "all"})]
    look = [("describe_project", P), ("refresh_table", {**P, "table": "all"})]
    made = await ask(app, calls + look, answered=False)
    assert counted.candidates(p.store, "all")["from_file"], "the files are called after people"
    counted.answer(p.store, ["all.from_file"])
    with (folder / "Kim Vik.csv").open("a") as file:
        file.write("9999,1\n")
    made += await ask(app, look[::-1], answered=False)
    for tool, error, text in made:
        assert not error, text
        assert not re.search(rf"\b113\d\b|{'|'.join(n.split()[1] for n in people)}", text), (tool, text)
    assert json.loads(made[-1][2])["tables"]["all"]["source"]["files"] == 7


@pytest.mark.parametrize(
    "names, people",
    [
        (("may.csv", "june.csv", "july 2.csv"), False),
        (("a.xlsx, Anna Hansen", "b.xlsx, Luc Moreau", "Vik, Kim.sas7bdat"), True),
    ],
)
def test_files_of_people_by_their_names(home, monkeypatch, names, people):
    p = lc.open(home / "work" / "demo")
    pl.DataFrame({"x": range(30), "of": [names[i % 3] for i in range(30)]}).write_csv(home / "a.csv")
    p.add(home / "a.csv", "a")
    meta = counted.data.table_meta(p.store, "a")
    meta["source"]["part_column"] = "of"
    monkeypatch.setattr(counted.data, "table_meta", lambda store, table: meta)
    assert counted._files_of_people(p.store, "a") == ({"of"} if people else set())


async def test_rows_at_the_same_moment_are_told_without_their_number(home):
    pl.DataFrame({"patient": [f"P{i // 2:03}" for i in range(60)], "at": ["2025-02-01"] * 60}).write_csv(
        home / "visits.csv"
    )
    labs = [(f"P{i:03}", "2025-01-01", i * 1.5) for i in range(30)] + [("P003", "2025-01-01", 99.5)]
    pl.DataFrame(labs, schema=["patient", "taken", "lab"], orient="row").write_csv(home / "labs.csv")
    p = lc.open(home / "work" / "demo")
    p.add(home / "visits.csv", "visits")
    p.add(home / "labs.csv", "labs")
    recipe = {"base": "visits", "tables": ["labs"], "on": [["patient", "patient"]], "repeats": "latest"}
    asked = {**P, "recipe": {**recipe, "known_by": "at", "dated": "taken"}}
    calls = [("try_combine", asked), ("save_combine", {**asked, "table": "both"}), ("describe_project", P)]
    found = await ask(server(home), calls)
    assert not any(error for _, error, _ in found), found
    assert "Some values of patient have several rows in labs" in found[0][2]
    assert not any("1 value of patient" in text for _, _, text in found)


async def test_a_doubt_about_dates_says_the_place_and_no_value(home):
    lines(home, "visits.csv", "day;price", *(f"0{i}/03/2024;1.00{i}" for i in range(1, 9)))
    lines(home, "bare.csv", "05/03/2024;1.005", *(f"0{i}/03/2024;1.00{i}" for i in range(1, 9)))
    asks = [("look_at_file", {**P, **FOLDER, "file": n}) for n in ("visits.csv", "bare.csv")]
    asks.append(("look_at_file", {**asks[0][1], "types": {"column 1": "date_dmy", "column 2": "number"}}))
    (_, _, seen), (_, _, bare), (_, _, told) = await ask(server(home), asks)
    questions = json.loads(seen)["questions"]
    assert [q["setting"] for q in questions] == [
        {"types": {"column 1": "date_dmy"}},
        {"types": {"column 2": "number"}},
    ]
    assert "/03/2024" not in seen and "1.00" not in seen
    assert "05/03/2024" not in bare and "1.005" not in bare
    assert json.loads(told)["questions"] == []


async def test_the_person_says_how_a_date_or_a_dot_is_meant(home):
    lines(home, "visits.csv", "day;price;w", *(f"0{i}/03/2024;1.00{i};{i}" for i in range(1, 9)))
    app = server(home)
    file = {**T, **FOLDER, "file": "visits.csv"}
    both = {**T, **FOLDER, "path": "visits.csv"}
    for tool, asked in (("import_file", file), ("import_together", both)):
        [(_, error, text)] = await ask(app, [(tool, asked)])
        assert (
            error
            and "date_dmy" in text
            and "amount_comma" in text
            and "column 1:" in text
            and "column 2:" in text
        )
        assert "price" not in text
        assert "/03/2024" not in text and "1.00" not in text
    chosen = {"column 1": "date_dmy", "column 2": "number"}
    for reply, words in ((NO, "said no"), (None, "cannot ask them")):
        for tool, asked in (("import_file", file), ("import_together", both)):
            [(_, error, text)] = await ask(app, [(tool, {**asked, "types": chosen})], reply)
            assert error and words in text, text
    assert (
        "'column 2' with the dot as the decimal mark" in text
        and "'column 1' as dates with the day first" in text
    )
    [(_, error, text)] = await ask(app, [("import_file", {**file, "types": chosen})])
    assert not error, text
    p = lc.Project(home / "work" / "demo")
    assert [str(d) for d in p.frame(T["table"])["day"].to_list()[:2]] == ["2024-03-01", "2024-03-02"]
    # Next month's file is read as this one, and nobody is asked again how.
    lines(home, "visits.csv", "day;price;w", *(f"0{i}/04/2024;1.00{i};{i}" for i in range(1, 9)))
    [(_, error, text)] = await ask(app, [("import_file", {**file, "replace": True})])
    assert not error, text
    lines(home, "clear.csv", "day;price;w", *(f"1{i}/03/2024;1.5;{i}" for i in range(1, 9)))
    [(_, error, text)] = await ask(app, [("import_file", {**file, "file": "clear.csv", "table": "c"})], NO)
    assert not error, text


async def test_files_of_another_project_keep_what_is_closed_there(home):
    people = home / "shared" / "people.csv"
    pl.DataFrame({"person": [f"p{i}" for i in range(90)], "pay": range(90), "note": ["a"] * 90}).write_csv(
        people
    )
    shut = lc.create(home / "work" / "shut")
    shut.add(people, "people")
    shut.assistants(never=["pay"], people=["people.person"])
    lc.create(home / "work" / "rows").assistants(send="rows")
    exports = home / "work" / "shut" / "exports"
    exports.mkdir(exist_ok=True)
    pl.read_csv(people).drop("note").write_csv(exports / "y.csv")
    app = Server(Workspace(home / "work", [home / "work"]))
    asked = {"folder": "work", "file": "shut/exports/y.csv", "table": "z"}
    [refused] = await ask(app, [("import_file", {"project": "rows", **asked})])
    assert refused[1] and "sends no rows to assistants" in refused[2]
    [taken] = await ask(app, [("import_file", {**P, **asked})])
    assert not taken[1], taken[2]
    assert "pay" in counted.closed(lc.open(home / "work" / "demo").store)
