"""The notes beside the tables of a combination: short, about the right table, and the most serious first."""

import json

import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import combine
from lowcodeml.link_notes import KNOW, LOOK, WRONG, Note, in_two, one_and_many, sorted_out


@pytest.fixture
def trial(tmp_path):
    p = lc.create(tmp_path / "trial")
    tables = {
        "patients": {"patient_id": [f"p{i:03}" for i in range(20)], "age": [30 + i for i in range(20)]},
        # Two patients have two rows that differ, and room holds codes.
        "visits": {
            "patient_id": [f"p{i:03}" for i in [*range(10), 1, 2]],
            "pulse": [60 + i for i in range(12)],
            "room": [1, 2, 1, 2, 1, 2, 1, 2, 1, 2, 1, 2],
        },
        "consent": {"patient_id": [f"p{i:03}" for i in range(20)], "form": ["a", "b"] * 10},
        "stock": {"part": [901, 902, 903], "shelf": ["x", "y", "z"]},
    }
    for name, columns in tables.items():
        pl.DataFrame(columns).write_csv(tmp_path / f"{name}.csv")
        p.add(tmp_path / f"{name}.csv")
    return p


def looked_at(p, *names, **more):
    links = [{"tables": [n], **more} for n in names]
    return combine.check(p.store, base="patients", links=links)


def test_each_note_is_about_its_table(trial):
    found = looked_at(trial, "visits", "consent", "stock")
    of = {i: [n for n in found["notes"] if n["of"] == i] for i in range(3)}
    first = of[0][0]
    assert (first["short"], first["then"]) == (
        "2 patients have two rows",
        "Their values are mixed into one row.",
    )
    assert (first["do"], first["weight"] >= LOOK) == ("rows", True)
    assert "p001" in first["text"] and "p001" not in first["short"]
    assert not [n for n in of[1] if n["weight"] >= LOOK]
    assert of[2][0]["short"] == "Not linked yet"


def test_the_page_says_what_commands_and_reports_say(trial):
    found = looked_at(trial, "visits", "stock")
    assert {n["text"] for n in found["notes"]} == set(found["warnings"])
    assert all(type(w) is str for w in found["warnings"])
    json.dumps(found, default=str)


def test_the_most_serious_note_comes_first():
    notes = [
        (0, Note("a", "a", weight=KNOW)),
        (0, Note("b", "b", weight=LOOK)),
        (1, Note("c", "c", weight=WRONG, do="match")),
        (1, Note("d", "d", weight=WRONG, do="rows")),
        (None, "Written before notes had a short form. It still has one."),
    ]
    assert [n["short"] for n in sorted_out(notes)] == [
        "d",
        "c",
        "b",
        "Written before notes had a short form",
        "a",
    ]


def test_a_text_without_a_short_form_gets_one():
    assert in_two("3 rows have no date, so they find no match. Fill them.") == (
        "3 rows have no date",
        "So they find no match.",
    )
    assert in_two("Only one sentence.") == ("Only one sentence", "")


@pytest.mark.parametrize(
    ("on", "label", "one_row", "words"),
    [
        ([["patient_id", "x"]], "t", False, ("patient", "patients")),
        ([["USUBJID", "x"]], "t", False, ("subject", "subjects")),
        ([["companyId", "x"]], "t", False, ("company", "companies")),
        ([["person", "x"]], "t", False, ("person", "people")),
        ([["nfl_id", "x"]], "players", False, ("value of nfl_id", "values of nfl_id")),
        ([["widget_id", "x"]], "widgets", True, ("widget", "widgets")),
        ([["widget_id", "x"]], "widgets", False, ("value of widget_id", "values of widget_id")),
        ([["a", "b"], ["c", "d"]], "t", True, ("combination", "combinations")),
        ([], "t", True, ("moment", "moments")),
    ],
)
def test_what_a_match_is_about(on, label, one_row, words):
    assert one_and_many(on, label, one_row) == words


def test_a_table_may_have_any_name(tmp_path):
    """The query has names of its own, and a table called like one of them once broke it."""
    p = lc.create(tmp_path / "names")
    pl.DataFrame({"id": [101, 102], "a": [1, 2]}).write_csv(tmp_path / "start.csv")
    pl.DataFrame({"id": [101, 102, 102], "day": [1, 2, 3]}).write_csv(tmp_path / "other.csv")
    pl.DataFrame({"id": [101, 102], "kind": ["x", "y"]}).write_csv(tmp_path / "more.csv")
    for name in ("start", "other", "more"):
        p.add(tmp_path / f"{name}.csv")
    links = [
        {"tables": [n], "to": "start", "on": [["id", "id"]], "repeats": "summary"} for n in ("other", "more")
    ]
    links[0]["measures"] = {"day": ["highest"]}
    out = combine.check(p.store, base="start", links=links)
    assert out["ready"]
