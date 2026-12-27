"""After a person has said which columns name people, none of their names and codes leaves (issue 188)."""

import re

import polars as pl
import pytest

pytest.importorskip("mcp")

from test_gate import ask, server

import lowcodeml as lc
from lowcodeml import check, counted, gate, net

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
    look = net.Net(p.store, {"staff": counted.who(p.store, "staff")}, set(said), gate.vocabulary, {})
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
    assert caught(p, "nr is 4001 in 20 rows, others 4,002")[0] == "nr is (not sent) in 20 rows, others 4,002"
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


async def test_a_new_file_brings_a_ward_with_one_person(tmp_path):
    """A label that is new and rare stays here: in the look before, in what was made again and in the project."""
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
