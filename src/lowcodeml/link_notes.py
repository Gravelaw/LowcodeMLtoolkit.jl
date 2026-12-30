"""The notes of a combination, short enough to stand beside the table they are about.

A note stays the full text that commands, reports and assistants get. What it says in one line, how serious it is and
which step helps go with it, and only the page reads those.
"""

from __future__ import annotations

import re

KNOW, LOOK, WRONG = 1, 2, 3  # good to know, needs a look, likely to give a wrong result

# What a match is about, where the name of its column says so. Other names, such as nfl_id, stay as they are.
_PEOPLE = {"person": "people", "child": "children"}
_THINGS = {
    *(
        "account",
        "address",
        "animal",
        "article",
        "batch",
        "book",
        "building",
        "camera",
        "car",
        "case",
        "centre",
        "child",
        "city",
        "class",
        "client",
        "company",
        "contract",
        "country",
        "course",
        "customer",
        "department",
        "device",
        "doctor",
        "driver",
        "employee",
        "event",
        "family",
        "field",
        "flight",
        "game",
        "hospital",
        "house",
        "household",
        "invoice",
        "item",
        "lab",
        "machine",
        "meter",
        "member",
        "order",
        "parcel",
        "patient",
        "payment",
        "person",
        "plant",
        "player",
        "policy",
        "product",
        "project",
        "recipe",
        "region",
        "room",
        "route",
        "sample",
        "school",
        "sensor",
        "session",
        "shift",
        "shipment",
        "shop",
        "site",
        "song",
        "station",
        "store",
        "student",
        "subject",
        "supplier",
        "team",
        "ticket",
        "trip",
        "user",
        "vehicle",
        "vendor",
        "video",
        "visit",
        "ward",
        "week",
        "worker",
    )
}
_SUBJECT = re.compile(r"^u?subj(ect)?_?id$", re.IGNORECASE)  # the usual name in clinical tables


class Note(str):
    """A text with its short form. `do` names the step of the page that helps."""

    __slots__ = ("do", "short", "then", "weight")

    def __new__(cls, text: str, short: str = "", then: str = "", weight: int = LOOK, do: str | None = None):
        self = super().__new__(cls, text)
        self.short, self.then, self.weight, self.do = short, then, weight, do
        return self


def sorted_out(notes: list[tuple[int | None, str]]) -> list[dict]:
    """Every note with the link it is about, or None, the most serious first."""
    out = []
    for of, text in notes:
        note = text if isinstance(text, Note) else Note(text)
        short, then = (note.short, note.then) if note.short else in_two(note)
        out.append(
            {"of": of, "text": str(note), "short": short, "then": then, "weight": note.weight, "do": note.do}
        )
    return sorted(
        out, key=lambda n: (-n["weight"], n["do"] != "rows")
    )  # which row counts comes before the rest


def in_two(text: str) -> tuple[str, str]:
    """The first sentence and the second one, or what follows from the first."""
    sentences = re.split(r"(?<=[^\s.]{2}\.) (?=[A-Z])", text)
    first = sentences[0].removesuffix(".")
    then = sentences[1] if len(sentences) > 1 else ""
    if ", so " in first:
        first, _, then = first.partition(", so ")
        then = f"So {then}."
    return first, then


def one_and_many(on: list[list[str]], label: str, one_row: bool) -> tuple[str, str]:
    """What one match is about, for one and for several: patient and patients, or the name of the column.
    `label` is the table that the match starts from, and `one_row` says that it has one row for each."""
    if len(on) != 1:
        return ("combination", "combinations") if on else ("moment", "moments")
    column = on[0][0]
    if _SUBJECT.match(column):
        return "subject", "subjects"
    name = re.sub(r"(_id|(?<=[a-z])I[dD])$", "", column, flags=re.ASCII).lower()
    if name in _THINGS or (one_row and label.lower() in (name, many(name))):
        return name, many(name)
    return f"value of {column}", f"values of {column}"


def many(name: str) -> str:
    if name in _PEOPLE:
        return _PEOPLE[name]
    if re.search(r"[^aeiou]y$", name):
        return f"{name[:-1]}ies"
    return f"{name}es" if re.search(r"(s|x|ch|sh)$", name) else f"{name}s"
