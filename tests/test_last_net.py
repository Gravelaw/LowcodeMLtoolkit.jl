"""After a person has said which columns name people, none of their names and codes leaves (issue 188)."""

import datetime as dt
import json
import re

import polars as pl
import pytest

pytest.importorskip("mcp")

from test_gate import NO, YES, ask, server

import lowcodeml as lc
from lowcodeml import check, counted, data, gate, net

pytestmark = pytest.mark.anyio
P = {"project": "demo"}
S = {**P, "table": "staff"}
ROWS = 1600
ALONE = "Single"  # a ward with one of them, called by a word that the program uses too
FAR = 9_999  # the number of somebody who stands apart from all others


@pytest.fixture(scope="module")
def anyio_backend():
    return "asyncio"


def staff(rows=ROWS, start=4_001):
    """80 people with plain staff numbers. One is alone in a ward, and one has a number far from the others."""
    who = [i % 80 for i in range(rows)]
    return pl.DataFrame(
        {
            "emp_no": [FAR if w == 79 else start + w for w in who],
            "ward": [ALONE if w == 7 else ("North", "South", "East")[w % 3] for w in who],
            "shift": [i // 80 for i in range(rows)],
            "hours": [4.5 + (i * 7919) % 97 / 10 for i in range(rows)],
            "salary": [9_310_190.0 if w == 7 else 30_000.0 + (w * 6151) % 20_000 for w in who],
            "left": [None if w == 79 else ("yes" if (w * 31 + i) % 3 else "no") for i, w in enumerate(who)],
        }
    )


@pytest.fixture(scope="module")
def home(tmp_path_factory):
    home = tmp_path_factory.mktemp("net")
    (home / "work").mkdir()
    (home / "shared").mkdir()
    staff().write_csv(home / "staff.csv")
    p = lc.create(home / "work" / "demo", task="classification")
    p.add(home / "staff.csv", "staff")
    p.roles("staff", left="target")
    p.split("staff")
    p.train("logistic")
    month = pl.col("shift") == 0
    p.save_query("SELECT * FROM staff WHERE shift < 12", "short")
    p.reshape("short", save="wide", way="columns", names="emp_no", values=["hours"], row=["shift"])
    p.reshape(
        "short", save="wards", way="columns", names="ward", values=["hours"], row=["shift"], summary="average"
    )
    names = ["Anna Smit", "Bram Bos", "Cleo Vos", "Daan Mol"]
    pl.DataFrame(
        {"day": [*range(60)], **{n: [5.5 + (i * k) % 9 for i in range(60)] for k, n in enumerate(names, 3)}}
    ).write_csv(home / "marks.csv")
    p.add(home / "marks.csv", "marks")
    staff().filter(month).with_columns(ward=pl.lit(ALONE), emp_no=FAR, salary=9_310_190.0).write_csv(
        home / "shared" / "one.csv"
    )
    staff(start=4_101).with_columns(ward=pl.col("ward").replace("East", "Lighthouse")).write_csv(
        home / "shared" / "next.csv"
    )
    return p, home


CALLS = [
    ("describe_project", P),
    ("overview", S),
    *(("about_column", {**S, "column": c}) for c in ("emp_no", "ward", "salary", "left")),
    ("relate_columns", {**S, "first": "emp_no", "second": "hours"}),
    ("relate_columns", {**S, "first": "emp_no", "second": "left"}),
    ("regression", {**S, "outcome": "hours", "factors": ["emp_no", "salary"]}),
    ("profile_table", S),
    ("profile_table", {**P, "table": "wide"}),
    ("profile_table", {**P, "table": "wards"}),
    ("stands_out", {**S, "value": "hours"}),
    ("suggest_cleaning", S),
    ("try_row", {**P, "run": "0001", "values": {}}),
    ("describe_groups", {**P, "table": "wide"}),
    ("describe_groups", {**P, "table": "marks"}),
    ("get_run", {**P, "run": "0001"}),
    ("look_at_new_file", {**S, "folder": "shared", "file": "next.csv"}),
    ("look_at_new_file", {**S, "folder": "shared", "file": "one.csv"}),
]
SINGLE = re.compile(rf"(?<![\d.,])(4[01]\d\d|{FAR})(?![\d,.]\d|\d)|{ALONE}|9,?310,?190")


@pytest.mark.parametrize("answered", [False, True])
async def test_no_number_of_a_person_and_no_ward_of_one(home, answered):
    _, folder = home
    found = await ask(server(folder), CALLS, answered=answered)
    for (tool, error, text), (_, asked) in zip(found, CALLS, strict=True):
        assert not SINGLE.search(text), (tool, asked, text[:3000])
        assert "Error executing" not in text, (tool, text)
        if answered and "one.csv" not in str(asked):
            assert not error or "are sent" in text, (tool, text)


def caught(p, answer, said=()):
    judge = gate.Gate(p.store, set(said))
    look = net.Net(p.store, judge._people, set(said), gate.vocabulary, {}, judge._shared_labels)
    return look.clean(answer), look.found


def test_the_net_takes_out_what_everybody_missed(tmp_path):
    """Names, codes with a letter and numbers of four digits, wherever they stand in an answer."""
    names = ["Rose Field", "José-María Ñúñez", "Will", "P-0417/b", "ana.lima@clinic.org", "x7"]
    pl.DataFrame({"who": names * 9, "nr": [2024, 4001, 4002, 4003, 12, 4005] * 9}).write_csv(
        tmp_path / "s.csv"
    )
    p = lc.create(tmp_path / "p")
    p.add(tmp_path / "s.csv", "staff")
    p.assistants(people=["staff.who", "staff.nr"])
    for name in names:
        for answer in (
            name,
            f"The highest is {name}.",
            [{"text": f"pay_{name}"}],
            {"notes": f"where who = '{name}'"},
        ):
            out, found = caught(p, answer)
            assert name not in str(out) and "(not sent)" in str(out) and found == 1, (answer, out)
        assert caught(p, {f"pay_{name}": 1, "rows": 9})[0] == {"rows": 9}, "also as the name of a column"
    assert caught(p, "nr is 4001 in 4,002 rows, others 4,002")[0] == (
        "nr is (not sent) in 4,002 rows, others (not sent)"
    )
    assert caught(p, "Others have 4,002 in all")[1] == 0, "most numbers of this form are counts"
    assert caught(p, [{"nr": 12, "pay": 3.5}, {"feature": "nr", "value": 4005, "contribution": 0.2}])[0] == [
        {"pay": 3.5},
        {"feature": "nr", "contribution": 0.2},
    ]
    for fine in (
        {"time": "2024-01-31T10:00:00+00:00", "text": "Will it go up? 0.4001 on 2024-01-31, in run 4001."},
        {"columns": ["who", "nr"], "types": {"nr": "integer"}, "missing": {"nr": 3}, "rows": 4001},
    ):
        assert caught(p, fine) == (fine, 0)
    assert caught(p, "Rose Field has 9 rows", said=["rose", "field"])[1] == 0, "the assistant said it itself"


async def test_what_the_net_caught_is_on_record(home, monkeypatch):
    p, folder = home
    monkeypatch.setitem(gate.SHAPES, "test_log", lambda *_: {"note": "emp_no 4007 is on leave"})
    monkeypatch.setattr(gate.Gate, "_said", lambda self, node, key="": node)
    monkeypatch.setattr(gate.Gate, "_with_a_count", lambda self, tool, asked, result: result)
    [(_, error, text)] = await ask(server(folder), [("test_log", P)])
    assert not error and "4007" not in text and "emp_no (not sent) is on leave" in text
    last = p.assistants()["calls"][0]
    assert last["masked"] == 1 and "1 name or code" in last["said"] and "4007" not in str(last)


async def test_a_file_is_counted_by_people_or_refused(home):
    p, folder = home
    (folder / "shared" / "other.csv").write_text("nurse,pay\n" + "n1,5\n" * 9)
    contract = check.draft_contract(p.store, "staff") + '\n[[rules]]\ncolumn = "salary"\nmax = 100000\n'
    calls = [
        ("check_file", {**P, "folder": "shared", "file": f, "contract": contract})
        for f in ("next.csv", "other.csv")
    ]
    (_, error, text), (_, refused, why) = await ask(server(folder), calls)
    assert not error and "20 of" not in text and "fewer than 5" in text
    assert refused and "Import the file first" in why


def test_a_second_column_of_people_is_ticked_too(tmp_path):
    rows = [
        {
            "teacher": f"Ann B{'abcdefgh'[i % 8]}",
            "kid": f"{'BCDFGHKLMN'[i % 10]}o{'abcdef'[i % 6]}y",
            "grade": 1 + i % 6,
        }
        for i in range(600)
    ]
    more = [
        {"doctor": f"Dr {'ABCDEFGH'[i % 8]}", "admission": 70_001 + i % 90, "cost": 100 + (i * 7919) % 90_000}
        for i in range(600)
    ]
    p = lc.create(tmp_path / "p")
    for name, found in (("school", rows), ("ward", more)):
        pl.DataFrame(found).write_csv(tmp_path / f"{name}.csv")
        p.add(tmp_path / f"{name}.csv", name)
    school, ward = (counted.unsaid(p.store, t) for t in ("school", "ward"))
    assert school["kid"] and school["teacher"] and not school["grade"]
    assert ward["admission"] and not ward.get("cost")


@pytest.mark.parametrize("told", [False, True])
async def test_a_new_file_brings_a_ward_with_one_person(tmp_path, monkeypatch, told):
    """A label that is new and rare stays here: in the look before, in what was made again and in the project. Also
    when a message about the progress was looked at after the tables changed (`told`)."""
    if told:
        clean = gate.Gate.clean

        def later(self, tool, *others):
            said = self.words(f"Columns that 'wards' did not have: hours_{ALONE}.")
            assert tool != "do_again" or ALONE not in said
            return clean(self, tool, *others)

        monkeypatch.setattr(gate.Gate, "clean", later)
    for name in ("work", "shared"):
        (tmp_path / name).mkdir()
    staff().with_columns(ward=pl.col("ward").replace(ALONE, "North")).write_csv(tmp_path / "staff.csv")
    p = lc.create(tmp_path / "work" / "demo")
    p.add(tmp_path / "staff.csv", "staff")
    p.assistants(people=["staff.emp_no"])
    shape = {"way": "columns", "names": "ward", "values": ["hours"], "row": ["shift"], "summary": "average"}
    p.reshape("staff", save="wards", **shape)
    staff().write_csv(tmp_path / "shared" / "next.csv")
    new = {**S, "folder": "shared", "file": "next.csv"}
    calls = [("look_at_new_file", new), ("do_again", new), ("describe_project", P), ("profile_table", S)]
    for tool, error, text in await ask(server(tmp_path), calls):
        assert not error and not SINGLE.search(text), (tool, text)


CODES = ["2024-0417", "#4417", "+31612345678", "123456789012345", "Smit A.", "a1b2c3d4e5f6", "77-1031-9"]


def test_the_net_knows_codes_with_signs_and_many_digits(tmp_path):
    pl.DataFrame({"who": CODES * 9, "pay": range(len(CODES) * 9)}).write_csv(tmp_path / "s.csv")
    p = lc.create(tmp_path / "p")
    p.add(tmp_path / "s.csv", "staff")
    p.assistants(people=["staff.who"])
    for code in CODES:
        for answer in (code, f"It is {code} here", {"start": f"like {code}."}):
            out, found = caught(p, answer)
            assert found == 1 and code.strip("#+.") not in str(out), (answer, out)
    fine = {"text": "On 2024-04-17 and in 2024-04, from 2024-04-17T10:31:00.123+00:00"}
    assert caught(p, fine) == (fine, 0)


async def test_an_error_shows_no_row_and_no_value(home):
    """Numbers that do not fit are named to a person with their row and value. An assistant gets how many there are."""
    folder = home[1]
    cents = staff().with_columns(shift=pl.col("shift") + 0.25)
    cents.write_csv(folder / "shared" / "cents.csv")
    calls = [
        ("set_columns", {**S, "types": {"salary": "integer", "ward": "number"}}),
        ("look_at_new_file", {**S, "folder": "shared", "file": "cents.csv"}),
        ("import_file", {**S, "folder": "shared", "file": "cents.csv", "replace": True}),
        ("do_again", {**S, "folder": "shared", "file": "cents.csv"}),
    ]
    values = "|".join(f"{v:.0f}|{v:,.0f}" for v in staff()["salary"].unique())
    for answered in (False, True):
        waits = not answered and "salary" in counted.by_place(home[0].store).get("staff", {})
        for tool, _, text in await ask(server(folder), calls, answered=answered):
            assert not re.search(rf"\b(?:row|value) \d|\b\d+\.25\b|{values}|value (?:North|South)", text), (
                tool,
                text,
            )
            if tool == "set_columns":
                assert ("column 5" if waits else "column salary") in text and "count" in text, text
                assert "column column" not in text and waits != ("salary" in text), text


async def test_a_column_of_people_can_only_be_counted(home):
    calls = [
        ("chart", {**S, "across": "ward", "up": "emp_no", "summary": "median"}),
        ("chart", {**S, "across": "emp_no"}),
        ("value_spread", {**S, "column": "emp_no"}),
        ("averages", {**S, "value": "emp_no", "by": "ward"}),
        ("summarize", {**S, "by": ["ward"], "value": "emp_no", "how": "median"}),
        ("compare_groups", {**S, "value": "emp_no", "group": "left"}),
    ]
    for tool, error, text in await ask(server(home[1]), calls):
        assert error and "says who a row is about" in text, (tool, text)
    fine = [
        ("chart", {**S, "across": "ward", "up": "emp_no", "summary": "unique"}),
        ("summarize", {**S, "by": ["ward"], "value": "emp_no", "how": "unique"}),
        ("describe_groups", S),
        ("try_row", {**P, "run": "0001", "values": {}}),
    ]
    for tool, error, text in await ask(server(home[1]), fine):
        assert not error, (tool, text)
        if tool in ("describe_groups", "try_row"):
            assert "emp_no" not in text and "salary" in text, (tool, text)


async def test_the_net_leaves_what_belongs_to_nobody(tmp_path):
    """A ward called like a nurse, the number of a run that is also a badge, and the rows of a file."""
    for name in ("work", "shared"):
        (tmp_path / name).mkdir()
    badges = [f"{b:04}" for b in (1, 2, *range(1598, 1616))]
    nurses = ["Florence", "Austin", "Paris", *(f"Nurse{chr(97 + i)}" for i in range(17))]
    frame = pl.DataFrame(
        {
            "badge": [badges[i % 20] for i in range(1600)],
            "nurse": [nurses[i % 20] for i in range(1600)],
            "ward": [("Florence", "Austin", "Paris")[i % 3] for i in range(1600)],
            "hours": [4.5 + (i * 7919) % 97 / 10 for i in range(1600)],
            "left": ["yes" if (i * 31) % 7 > 2 else "no" for i in range(1600)],
        }
    )
    frame.write_csv(tmp_path / "s.csv")
    p = lc.create(tmp_path / "work" / "demo", task="classification")
    p.add(tmp_path / "s.csv", "staff")
    p.assistants(people=["staff.badge", "staff.nurse"])
    p.roles("staff", left="target")
    p.split("staff")
    p.train("logistic")
    p.train("baseline")
    calls = [
        ("summarize", {**S, "by": ["ward"]}),
        ("compare_runs", {**P, "runs": ["0001", "0002"]}),
        ("draft_contract", S),
        ("compare_tables", {**S, "other": "again"}),
    ]
    frame.with_columns(hours=pl.col("hours") + 1).write_csv(tmp_path / "again.csv")
    p.add(tmp_path / "again.csv", "again")
    wards, runs, contract, tables = await ask(server(tmp_path), calls)
    assert all(w in wards[2] for w in ("Florence", "Austin", "Paris")), wards
    assert '"reference":"0001"' in runs[2] and "(not sent)" not in runs[2], runs
    written = tmp_path / "contract.toml"
    written.write_text(json.loads(contract[2])["contract"], "utf-8")
    read = check._read_contract(written)
    assert read["rows"]["expected"] == 1600 and read["columns"]["ward"]["labels"] == [
        "Austin",
        "Florence",
        "Paris",
    ]
    assert "labels" not in read["columns"]["nurse"] and "Nurse" not in contract[2]
    assert not tables[1] and "Error executing" not in tables[2], tables


async def test_two_tables_whose_people_have_other_numbers(tmp_path):
    """The sentence of the answer is about a column of people, so it stays here, and the rest comes."""
    for name in ("work", "shared"):
        (tmp_path / name).mkdir()
    p = lc.create(tmp_path / "work" / "demo")
    for name, found in (("staff", staff()), ("later", staff(start=6_001))):
        found.write_csv(tmp_path / f"{name}.csv")
        p.add(tmp_path / f"{name}.csv", name)
    for more in ({}, {"by": ["emp_no", "shift"]}):
        [(_, error, text)] = await ask(
            server(tmp_path), [("compare_tables", {**S, "other": "later", **more})]
        )
        assert not error and "hours" in text and not SINGLE.search(text), text


async def test_a_file_in_which_all_is_text_needs_a_person_for_its_heading(tmp_path):
    """The first row can be that of somebody. Only a person knows, and other tools do not name it either."""
    for name in ("work", "shared"):
        (tmp_path / name).mkdir()
    staff().write_csv(tmp_path / "staff.csv")
    p = lc.create(tmp_path / "work" / "demo")
    p.add(tmp_path / "staff.csv", "staff")
    rows = [["Hansen", "Oslo", "Nurse"], *(["Moreau", "Paris", "Doctor"] for _ in range(30))]
    (tmp_path / "shared" / "all.csv").write_text("\n".join(map(",".join, rows)), "utf-8")
    pl.DataFrame(rows, orient="row").write_excel(tmp_path / "shared" / "all.xlsx", include_header=False)
    (tmp_path / "shared" / "age.csv").write_text("Hansen,31\n" + "Moreau,44\n" * 30, "utf-8")
    (tmp_path / "shared" / "known.csv").write_text("ward,town\n" + "North,Paris\n" * 30, "utf-8")
    F = {"folder": "shared"}
    contract = check.draft_contract(p.store, "staff")
    calls = [
        *(("import_file", {**P, **F, "file": f, "table": "new"}) for f in ("all.csv", "all.xlsx", "age.csv")),
        ("look_at_new_file", {**S, **F, "file": "all.csv"}),
        ("check_file", {**P, **F, "file": "all.csv", "contract": contract}),
        ("do_again", {**S, **F, "file": "all.csv"}),
    ]
    for tool, error, text in await ask(server(tmp_path), calls, NO):
        assert error and not re.search("Hansen|Oslo|Nurse", text), (tool, text)
    fine = [
        ("import_file", {**P, **F, "file": "known.csv", "table": "known"}),
        ("import_file", {**P, **F, "file": "all.csv", "table": "new", "header_row": 0}),
    ]
    for tool, error, text in await ask(server(tmp_path), fine, NO):
        assert not error and "Hansen" not in text, (tool, text)
    [(_, error, text)] = await ask(server(tmp_path), calls[:1], YES)
    assert error and "already" in text
    [(_, error, text)] = await ask(server(tmp_path), [(calls[0][0], {**calls[0][1], "table": "said"})], YES)
    assert not error and "column 2" in text and "Oslo" not in text, "the names wait for the answer on people"
    [(_, _, text)] = await ask(server(tmp_path), [("describe_project", P)])
    assert "Oslo" in text, "a person has seen the names and said who the rows are about"


async def test_blanks_beside_the_word_none_are_not_counted_out(tmp_path):
    """All real blanks belong to one patient, so their number is the number of rows of that patient."""
    for name in ("work", "shared"):
        (tmp_path / name).mkdir()
    who = [*(i % 79 for i in range(1600)), *[79] * 37]
    words = ["" if w == 79 else ("none", "knee", "hip")[w % 3] for w in who]
    pl.DataFrame({"emp_no": [4001 + w for w in who], "injury": words}).write_csv(tmp_path / "s.csv")
    p = lc.create(tmp_path / "work" / "demo")
    p.add(tmp_path / "s.csv", "staff")
    assert "in 37 rows" in str(data.table_meta(p.store, "staff")["notes"])
    for tool, error, text in await ask(server(tmp_path), [("describe_project", P), ("profile_table", S)]):
        assert not error and not re.search(r"\b37\b", re.sub(r"\d\d:\d\d:\d\d", "", text)), (tool, text)
        assert tool != "describe_project" or "real blanks there" in text


async def test_the_rows_of_one_person_under_a_new_number_are_not_counted_out(tmp_path):
    for name in ("work", "shared"):
        (tmp_path / name).mkdir()
    df = staff(3200).drop("salary").with_columns(hours=pl.Series(range(3200)) / 7)
    again = df.filter(pl.col("emp_no").is_in(range(4001, 4021))).with_columns(pl.col("emp_no") + 500)
    pl.concat([df, again]).write_csv(tmp_path / "s.csv")
    p = lc.create(tmp_path / "work" / "demo", task="classification")
    p.add(tmp_path / "s.csv", "staff")
    p.roles("staff", left="target", emp_no="group")
    [(_, error, text)] = await ask(server(tmp_path), [("split_data", S)], YES)
    assert not error and '"Some test rows are the same as a row that models learn from, apart from' in text, (
        text
    )
    [said] = [w for w in p.split("staff", seed=1)["warnings"] if "new numbers" in w]
    assert re.match(r"\d+ of \d+ test rows", said), "a person sees the number"
    run = p.train("logistic")["id"]
    p.register(run, "leaver")
    assert re.search(r"\d+ of \d+ test rows are the same", str(p.model_card("leaver@1")))
    calls = [
        ("model_card", {**P, "model": "leaver@1"}),
        ("get_run", {**P, "run": run}),
        ("describe_project", P),
    ]
    for tool, error, text in await ask(server(tmp_path), calls):
        assert not error and not re.search(r"\d test rows are the same", text), (tool, text)
        assert tool != "model_card" or "ome test rows are the same" in text, text


async def test_blanks_of_a_few_people_are_not_counted_out(tmp_path):
    """One file for each patient, and one of them lacks a column: the blanks are the rows of that patient."""
    for name in ("work", "shared"):
        (tmp_path / name).mkdir()
    who = [*(i % 79 for i in range(1600)), *[79] * 37]
    gone = [w == 79 for w in who]
    pl.DataFrame(
        {
            "emp_no": [4001 + w for w in who],
            "ward": [
                None if g else ("North", "South", "East")[w % 3] for w, g in zip(who, gone, strict=True)
            ],
            "hours": [None if g else 4.5 + (i * 7919) % 97 / 10 for i, g in enumerate(gone)],
            "bonus": [None if w % 2 else 100 + i % 50 for i, w in enumerate(who)],
            "left": ["yes" if (w * 31 + i) % 3 else "no" for i, w in enumerate(who)],
        }
    ).write_csv(tmp_path / "s.csv")
    p = lc.create(tmp_path / "work" / "demo")
    p.add(tmp_path / "s.csv", "staff")
    calls = [
        ("profile_table", S),
        ("suggest_fills", S),
        ("suggest_cleaning", S),
        ("compare_groups", {**S, "value": "hours", "group": "left"}),
        ("relate_columns", {**S, "first": "ward", "second": "hours"}),
        ("regression", {**S, "outcome": "hours", "factors": ["ward"]}),
        ("averages", {**S, "value": "hours", "by": "left"}),
        ("value_spread", {**S, "column": "hours"}),
        ("describe_groups", S),
        ("overview", S),
        ("about_column", {**S, "column": "hours"}),
        ("preview_table_step", {**S, "step": {"op": "drop_missing", "columns": ["hours"]}}),
    ]
    for tool, error, text in await ask(server(tmp_path), calls):
        numbers = re.sub(r"\d\d:\d\d:\d\d", "", text)  # the time of an answer can hold a 37 by chance
        assert not error and not re.search(r"(?<![\d.,])(?:37|1,?600|2\.26\d*)(?![\d]|[.,]\d)", numbers), (
            tool,
            text,
        )
        if tool == "profile_table":
            columns = {c["name"]: c for c in json.loads(text)["columns"]}
            assert columns["hours"]["missing"] == "fewer than 5 people" and "mean" in columns["hours"]
            assert columns["bonus"]["missing"] > 700, "the blanks of many are counted"


@pytest.mark.parametrize("shape", ["close", "whole", "wide"])
async def test_the_ends_of_a_bar_are_the_values_of_two_people(tmp_path, shape):
    """One person earns by far the most and one the least. Where classes are described, neither is told."""
    for name in ("work", "shared"):
        (tmp_path / name).mkdir()
    who = [i % 80 for i in range(1600)]
    others = {
        "close": lambda i, w: 45_000 + i * 7919 % 900,
        "whole": lambda i, w: 2 + w % 3,
        "wide": lambda i, w: 30_000 + w * 6151 % 40_000,
    }[shape]
    frame = pl.DataFrame(
        {
            "emp_no": [4001 + w for w in who],
            "ward": [("North", "South", "East")[w % 3] for w in who],
            "pay": [{79: 412_345, 78: -87_654}.get(w) or others(i, w) for i, w in enumerate(who)],
            "kids": [{79: 11, 78: -7}.get(w, w % 3) for w in who],
            "left": ["yes" if (w * 31 + i) % 3 else "no" for i, w in enumerate(who)],
        }
    )
    frame.write_csv(tmp_path / "s.csv")
    p = lc.create(tmp_path / "work" / "demo", task="classification")
    p.add(tmp_path / "s.csv", "staff")
    p.roles("staff", left="target")
    p.split("staff", test_size=0)
    p.train("logistic")
    calls = [
        ("profile_table", S),
        ("overview", S),
        ("describe_groups", S),
        ("compare_tables", {**S, "other": "staff"}),
        ("find_weak_spots", {**P, "run": "0001", "smallest": 10}),
    ]
    for c in ("pay", "kids"):
        calls += [
            ("about_column", {**S, "column": c}),
            ("chart", {**S, "across": c}),
            ("chart", {**S, "across": c, "panels": "left"}),
            ("value_spread", {**S, "column": c}),
            ("value_spread", {**S, "column": c, "by": "left"}),
            ("value_spread", {**S, "column": c, "by": "left", "kind": "boxes"}),
            ("relate_columns", {**S, "first": c, "second": "ward"}),
            ("add_to_dashboard", {**P, "table": "staff", "name": c, "settings": {"across": c}}),
            ("read_dashboard", {**P, "name": c}),
            ("column_effect", {**P, "run": "0001", "column": c}),
            ("score_by_group", {**P, "run": "0001", "column": c}),
        ]
    ends = re.compile(r"(?<![\w.])(?:4[12]\d,?\d{3}|-\d{2},?\d{3}|-7|11)(?![\w,:]|\.\d)")
    clock = re.compile(r"\d{4}-\d\d-\d\dT[\d:.]+")  # when it was made, whatever second that was
    for (tool, _, text), (_, asked) in zip(await ask(server(tmp_path), calls), calls, strict=True):
        assert not ends.search(clock.sub("", text)), (tool, asked, text[:2500])
        assert "Error executing" not in text, (tool, text)
        if tool == "value_spread" and asked == {**S, "column": "kids"}:
            assert "The highest bar, " in text and " to 11" not in text


async def test_a_person_called_like_a_ward_and_a_formula_of_a_code(tmp_path):
    """`nurse = Paris` is a person also where a ward is called Paris, and `badge + 0` is a badge."""
    for name in ("work", "shared"):
        (tmp_path / name).mkdir()
    nurses = ["Paris", *(f"Nurse{chr(97 + i)}" for i in range(19))]
    pl.DataFrame(
        {
            "count": [4001 + i % 20 for i in range(1600)],
            "nurse": [nurses[i % 20] for i in range(1600)],
            "ward": [("Paris", "Rome")[i % 2] for i in range(1600)],
            "hours": [4.5 + (i * 7919) % 97 / 10 for i in range(1600)],
            "left": ["yes" if (i * 31) % 7 > 2 else "no" for i in range(1600)],
        }
    ).write_csv(tmp_path / "s.csv")
    p = lc.create(tmp_path / "work" / "demo", task="classification")
    p.add(tmp_path / "s.csv", "staff")
    p.assistants(people=["staff.count", "staff.nurse"])
    p.steps(
        "staff",
        [
            {"op": "derive", "name": "again", "formula": "count + 0"},
            {"op": "derive", "name": "third", "formula": "again * 1"},
            {"op": "derive", "name": "late", "formula": "count > 4010"},
        ],
    )
    assert caught(p, "nurse = Paris, ward = Paris")[0] == "nurse = (not sent), ward = Paris"
    assert caught(p, {"feature": "nurse", "value": "Paris"})[0] == {"feature": "nurse", "value": "(not sent)"}
    p.roles("staff", left="target")
    p.split("staff", test_size=0)
    p.train("logistic")
    calls = [
        ("chart", {**S, "across": "again"}),
        ("averages", {**S, "value": "third", "by": "ward"}),
        ("averages", {**S, "value": "hours", "by": "late"}),
        ("get_run", {**P, "run": "0001"}),
        ("prepared_table", {**P, "run": "0001"}),
        ("summarize", {**S, "by": ["ward"]}),
    ]
    again, third, late, run, table, wards = await ask(server(tmp_path), calls)
    assert (
        again[1] and third[1] and "says who a row is about" in again[2] and "4,0" not in again[2] + third[2]
    )
    assert not late[1] and not wards[1] and "Paris" in wards[2], (late, wards)
    for _, error, text in (run, table):
        assert not error and "nurse = Paris" not in text and "Nursea" not in text, text


async def test_answers_stay_whole_beside_groups_ranges_and_years(tmp_path):
    """Averages that were saved as a table are nobody's own values, a 95% range is no point of a column, and the first
    year of an axis has a name, also if somebody came on its first day."""
    for name in ("work", "shared"):
        (tmp_path / name).mkdir()
    rows = [
        {
            "nurse_id": f"N{who}",
            "ward": ("North", "South", "East")[who % 3],
            "pay": 30_011 + who * 6151 % 40_000 + i,
            "hours": round(20 + (who * 6151 % 40_000) / 3_000 + i, 2),
            "hired": dt.date(2015, 1, 1) if who == 0 else dt.date(2015 + who % 5, 1 + who % 12, 2 + i),
        }
        for who in range(200)
        for i in range(6)
    ]
    pl.DataFrame(rows).write_csv(tmp_path / "staff.csv")
    p = lc.create(tmp_path / "work" / "demo", task="regression")
    p.add(tmp_path / "staff.csv", "staff")
    p.assistants(people=["staff.nurse_id"])
    means = "SELECT ward, avg(pay) AS pay FROM staff GROUP BY ward"
    calls = [
        ("averages", {**S, "value": "pay", "by": "ward"}),
        ("save_query", {**P, "sql": means, "table": "means"}),
        ("averages", {**S, "value": "pay", "by": "ward"}),
        ("about_column", {**S, "column": "pay"}),
        ("chart", {**S, "across": "hired:year"}),
    ]
    found = await ask(server(tmp_path), calls, answered=False)
    assert not any(error for _, error, _ in found)
    before, _, after, about, years = (text for _, _, text in found)
    assert before == after and net.MASK not in after
    links = [one for one in json.loads(about)["with"] if "strength" in one]
    assert links and all(one["low"] is not None and one["high"] is not None for one in links), about
    assert '"2015-01-01"' in years and net.MASK not in years


def test_the_first_day_alone_is_that_of_a_person():
    days = ["2015-01-01", "2016-01-01", "2017-01-01"]
    assert net._periods({"rows": [{"year": d} for d in days], "first": days[0]}) == {"year"}
    assert net._periods({"day": [*days, "2017-05-03"]}) == set()


@pytest.mark.parametrize(
    "column",
    [
        "診療科",
        "部署",
        "カテゴリ",
        "科室",
        "部门名称",
        "부서",
        "القسم",
        "اسم القسم",
        "отдел",
        "Abteilung",
        "name of the ward",
        "reason of visit",
        "country of birth",
    ],
)
def test_a_department_in_another_language_is_no_person(tmp_path, column):
    names = ["内科", "外科", "小児科", "眼科", "皮膚科", "神経科"]
    pl.DataFrame({column: names * 20, "x": range(120)}).write_csv(tmp_path / "a.csv")
    p = lc.create(tmp_path / "demo", task="regression")
    p.add(tmp_path / "a.csv", "a")
    assert counted.unsaid(p.store, "a") == {column: False}


@pytest.mark.parametrize("column", ["head of department", "name of head of ward", "رئيس القسم", "科室主任"])
def test_the_head_of_a_department_is_a_person(tmp_path, column):
    names = ["Ann Smith", "Bob Jones", "Cy Young", "Di Lee", "Ed Ross", "Flo Hill"]
    pl.DataFrame({column: names * 20, "x": range(120)}).write_csv(tmp_path / "a.csv")
    p = lc.create(tmp_path / "demo", task="regression")
    p.add(tmp_path / "a.csv", "a")
    assert counted.unsaid(p.store, "a") == {column: True}


def test_names_that_are_there_once_are_answered_once(tmp_path):
    names = [a + b for a in ("Ann", "Bob", "Cyd", "Dee", "Eve", "Fay") for b in ("a", "ina", "o", "is")]
    pl.DataFrame({"nm": names, "ward": ["N", "S"] * 12, "x": range(24)}).write_csv(tmp_path / "a.csv")
    p = lc.create(tmp_path / "demo", task="regression")
    p.add(tmp_path / "a.csv", "a")
    p.assistants(people=["a.nm"])
    assert not counted.waits(p.store, "a")
