"""Spellings that may be the same. Every one is a question, and nothing is changed by asking."""

import json
import random
import string

import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import similar, store_files
from lowcodeml.cli import main
from lowcodeml.portable import PipelineError


def table(tmp_path, values, **options):
    pl.DataFrame({"city": values}).write_csv(tmp_path / "t.csv", quote_style="always")
    p = lc.create(tmp_path / "p", **options)
    p.add(tmp_path / "t.csv", "t")
    p.types("t", city="text")
    return p


def pairs(found):
    return {old: g["to"] for g in found["groups"] for old in g["replace"]}


def test_spellings_and_typing_errors(tmp_path):
    cities = (
        ["Trondheim"] * 60 + ["TRONDHEIM"] * 4 + ["Trondhiem"] * 3 + ["São Paulo"] * 30 + ["Sao Paulo"] * 2
    )
    cities += (
        ["Tromsø"] * 20 + ["tromso"] + ["New York"] * 20 + ["New-York", "york new"] + ["Oslo"] * 20 + ["Osla"]
    )
    p = table(tmp_path, cities)
    before = p.store.audit_log()
    found = p.similar_spellings("t", "city")
    assert pairs(found) == {
        "TRONDHEIM": "Trondheim",
        "Trondhiem": "Trondheim",
        "Sao Paulo": "São Paulo",
        "tromso": "Tromsø",
        "New-York": "New York",
        "york new": "New York",
    }
    assert [g["kind"] for g in found["groups"]] == ["the same"] * 4 + ["perhaps"]  # Osla is too short to say
    assert p.frame("t")["city"].to_list() == cities and p.store.audit_log() == before
    assert "Trondhiem" not in pairs(p.similar_spellings("t", "city", alike="strict"))
    assert "Trondhiem" not in pairs(p.similar_spellings("t", "city", times=50))


def test_numbers_and_single_letters_are_never_the_same(tmp_path):
    values = [f"visit {i % 12}" for i in range(400)] + [
        "visit 13",
        "visit 1.5",
        "visit 15",
        "visit -5",
        "visit 5",
    ]
    values += ["Vitamin B"] * 50 + ["Vitamin C"] + ["C"] * 20 + ["C+", "C++"] + ["2 of 3"] * 20 + ["3 of 2"]
    assert not table(tmp_path, values).similar_spellings("t", "city", alike="loose", times=1)["groups"]


def test_every_planted_error_is_found(tmp_path):
    rng = random.Random(1)
    names = set()
    while len(names) < 1000:
        names.add(
            " ".join("".join(rng.choices(string.ascii_lowercase, k=rng.randint(5, 9))) for _ in range(2))
        )
    names, wrong = sorted(names), {}
    for name in rng.sample(names, 50):
        at = rng.randrange(1, len(name) - 2)
        way = rng.randrange(4)
        new = rng.choice(string.ascii_lowercase)
        odd = (
            name[:at] + name[at + 1] + name[at] + name[at + 2 :]
            if way == 0
            else name[:at] + name[at + 1 :]
            if way == 1
            else name[:at] + new + name[at:]
            if way == 2
            else name[:at] + new + name[at + 1 :]
        )
        if odd != name:
            wrong[odd] = name
    found = pairs(table(tmp_path, names * 12 + list(wrong)).similar_spellings("t", "city"))
    assert all(found.get(odd, name) == name for odd, name in wrong.items())
    assert set(wrong) <= set(found) and len(found) < 60


def test_no_value_is_replaced_with_one_that_goes_itself(tmp_path):
    p = table(tmp_path, ["Birmingham"] * 400 + ["Birminghan"] * 20 + ["Birminghans"] * 1)
    found = pairs(p.similar_spellings("t", "city"))
    assert not set(found) & set(found.values())
    assert found["Birminghan"] == "Birmingham"


def test_a_value_only_in_locked_rows_never_shows(tmp_path):
    odd = [f"Trondhe{a}m" for a in string.ascii_lowercase if a != "i"]
    cities = ["Trondheim"] * 400 + odd
    pl.DataFrame({"city": cities, "y": [i % 2 for i in range(len(cities))]}).write_csv(tmp_path / "t.csv")
    p = lc.create(tmp_path / "p", task="classification")
    p.add(tmp_path / "t.csv", "t")
    p.types("t", city="text")
    p.roles("t", y="target")
    split = p.split("t")
    open_rows = store_files.read(p.store.path / "splits" / split["id"] / "dev")["city"]
    seen = set(odd) & set(open_rows)
    assert set(pairs(p.similar_spellings("t", "city"))) == seen and len(seen) < len(odd)


def test_many_values_ask_first(tmp_path, monkeypatch):
    monkeypatch.setattr(similar, "FAST", 3)
    p = table(tmp_path, ["Trondheim"] * 20 + ["Trondhiem", "Bergen", "Oslo"])
    assert p.similar_spellings("t", "city")["asks"]["seconds"] >= 1
    assert p.similar_spellings("t", "city", accept_time=True)["groups"]
    assert "asks" not in p.similar_spellings("t", "city", alike="strict")


def test_what_cannot_be_compared_is_refused(tmp_path):
    p = table(tmp_path, ["a", "b"])
    with pytest.raises(PipelineError, match="No column named town"):
        p.similar_spellings("t", "town")
    with pytest.raises(PipelineError, match="alike must be"):
        p.similar_spellings("t", "city", alike="much")


def test_the_command_line(tmp_path, capsys):
    p = table(tmp_path, ["Trondheim"] * 20 + ["Trondhiem", "TRONDHEIM"])
    here = ["--project", str(p.store.path)]
    assert main(["clean", "t", "--similar", "city", *here]) == 0
    said = capsys.readouterr().out
    assert "Trondheim 21: Trondhiem 1  (perhaps a typing error)" in said
    assert main(["clean", "t", "--alike", "loose", *here]) == 2
    step = json.loads(said.splitlines()[-1])
    p.steps("t", step)
    assert p.frame("t")["city"].unique().to_list() == ["Trondheim"]
