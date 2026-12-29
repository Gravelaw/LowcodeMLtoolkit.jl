"""Formulas: an answer while they are written, and the functions for one row."""

import calendar
import json
import math
import random
import re
import time
from datetime import date, timedelta

import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import formulas, portable
from lowcodeml.cli import main
from lowcodeml.portable import PipelineError


@pytest.fixture
def people(tmp_path):
    p = lc.create(tmp_path / "p", task="regression")
    lines = [
        f"{1950 + i % 50}-0{i % 9 + 1}-1{i % 9},2024-06-{i % 28 + 1:02},{i % 7},{20 + i % 9},Oslo {i % 3}"
        for i in range(3000)
    ]
    (tmp_path / "people.csv").write_text("born,Seen on,pay,left,city\n" + "\n".join(lines) + "\n")
    p.add(tmp_path / "people.csv")
    p.roles("people", pay="target")
    return p


def value(formula, **row):
    df = pl.DataFrame({k: [v] for k, v in row.items()})
    return df.select(portable.compile_formula(formula, df.schema)).item()


def months(a, b):
    """Counted with the calendar, one month after the other."""
    if a > b:
        return -months(b, a)
    n = 0
    while True:
        year, month = divmod(a.year * 12 + a.month + n, 12)
        year, month = year, month + 1
        if a.day <= calendar.monthrange(year, month)[1]:
            due = date(year, month, a.day)
        else:
            due = date(year, month, calendar.monthrange(year, month)[1]) + timedelta(days=1)
        if due > b:
            return n
        n += 1


def test_years_and_months_against_the_calendar():
    pick = random.Random(1)
    first = date(1920, 1, 1)
    pairs = [[first + timedelta(days=pick.randrange(45_000)) for _ in "ab"] for _ in range(10_000)]
    pairs += [[date(2004, 2, 29), date(2022, 2, 28)], [date(2004, 2, 29), date(2022, 3, 1)]]
    pairs += [[date(2024, 1, 31), date(2024, 2, 29)], [date(2024, 1, 31), date(2024, 3, 1)]]
    df = pl.DataFrame(pairs, schema=["a", "b"], orient="row")
    made = df.select(
        y=portable.compile_formula("years_between(a, b)", df.schema),
        m=portable.compile_formula("months_between(a, b)", df.schema),
    )

    def years(a, b):
        return -years(b, a) if a > b else b.year - a.year - ((b.month, b.day) < (a.month, a.day))

    assert made["y"].to_list() == [years(a, b) for a, b in pairs]
    assert made["m"].to_list()[-504:] == [months(a, b) for a, b in pairs[-504:]]
    assert made["y"].to_list()[-4:-2] == [17, 18] and made["m"].to_list()[-2:] == [0, 1]
    for born in (date(1990, 1, 1) + timedelta(days=i) for i in range(365)):
        assert value("years_between(a, b)", a=born, b=born.replace(year=born.year + 18)) == 18


def test_the_other_functions():
    day = date(2024, 12, 30)
    assert [value(f"{f}(d)", d=day) for f in ("quarter", "week", "day_of_year")] == [4, 1, 365]
    assert value("start_of_month(d)", d=day) == date(2024, 12, 1)
    assert value("wave(month(d), 12)", d=day) == pytest.approx(0, abs=1e-9)
    assert value("wave(n, 24)", n=6) == 1
    assert [value(f, n=-1.5) for f in ("floor(n)", "ceil(n)")] == [-2, -1]
    assert value('starts_with(t, "New")', t="New York") and not value('ends_with(t, "New")', t="New York")
    assert value("words(t)", t="  New  York ") == 2
    nothing = pl.DataFrame({"a": [None], "b": [day]}, schema={"a": pl.Date, "b": pl.Date})
    for name in ("years_between", "months_between", "days_between"):
        assert nothing.select(portable.compile_formula(f"{name}(a, b)", nothing.schema)).item() is None
    with pytest.raises(PipelineError, match="period above 0"):
        value("wave(n, 0)", n=1)


def test_every_function_has_help_that_works(people):
    assert set(formulas.HELP) == set(portable.FUNCTIONS)
    words = {"number": 1.5, "number2": 2.5, "text": "11/02/2024", "date": date(2024, 2, 1)}
    words |= {"latitude": 52.5, "longitude": 13.4}
    words |= {"date2": date(2024, 5, 1)}
    for name, (example, _) in formulas.HELP.items():
        df = pl.DataFrame({k: [v] for k, v in words.items()}).with_columns(
            time=pl.col("date").cast(pl.Datetime)
        )
        one = "with_time(date, text)" if name == "with_time" else re.sub(r"[{}]", "", example)
        df.select(portable.compile_formula(one, df.schema))  # whether the example can run at all
    shown = formulas.functions(people.store, "people")
    assert shown["years_between"]["example"] == "years_between(born, [Seen on])"
    assert shown["hour"]["example"] == "hour(time)"  # this table has no times


def test_a_function_gives_one_row_the_same_as_a_table():
    n = 40
    df = pl.DataFrame(
        {
            "number": [i * 1.37 - 9 for i in range(n)],
            "number2": [None if i % 7 == 0 else float(i) for i in range(n)],
            "latitude": [None if i % 9 == 0 else i * 4.0 - 70 for i in range(n)],
            "longitude": [i * 9.0 - 175 for i in range(n)],
            "text": [["11/02/2024", "52 kg", "$1.50", "  Ab c", None][i % 5] for i in range(n)],
            "date": [date(2023, 12, 28) + timedelta(days=i * 11) for i in range(n)],
            "date2": [date(2024, 2, 29) for _ in range(n)],
        }
    ).with_columns(time=pl.col("date").cast(pl.Datetime))
    for name, (example, _) in formulas.HELP.items():
        test = portable.compile_formula(re.sub(r"[{}]", "", example), df.schema)
        whole = df.select(made=test)["made"]
        alone = pl.concat([row.select(made=test)["made"] for row in df.iter_slices(1)])
        assert whole.equals(alone, null_equal=True) or whole.is_nan().any(), name


def test_an_answer_while_it_is_written(people, capsys):
    good = people.check_formula("people", "years_between(born, [Seen on])")
    assert (good["kind"], good["reads"], good["blank"]) == ("a number", ["born", "Seen on"], 0)
    assert len(good["examples"]) == 5 and good["examples"][0] == {
        "Seen on": "2024-06-01",
        "born": "1950-01-10",
        "result": 74,
    }
    assert good["looked_at"] == 1000
    assert people.check_formula("people", 'city == "Oslo 1"', filters=True)["kind"] == "yes or no"

    def wrong(formula, **more):
        found = people.check_formula("people", formula, **more)
        at = found["at"]
        return found["wrong"], at and formula[at["from"] : at["to"]]

    assert wrong('contains(city, "borm") or borm > 1') == (
        "The formula refers to 'borm', which is not a column. Did you mean born?",
        "borm",
    )
    text, word = wrong("born - sum(left)")
    assert text.startswith("A formula sees one row at a time") and "Combine tables" in text and word == "sum"
    assert wrong("round(left")[1] == "("
    assert wrong("yers_between(born, born)")[1] == "yers_between"
    assert "to predict" in wrong("pay * 2")[0] or "target" in wrong("pay * 2")[0]
    assert "true or false" in wrong("left + 1", filters=True)[0]
    assert people.store.table_entry("people")["steps"] == []

    here = ["-p", str(people.store.path), "--json"]
    assert main(["formula", "people", "left * 2", *here]) == 0
    assert json.loads(capsys.readouterr().out)["kind"] == "a number"
    assert main(["formula", "people", "lefty * 2", *here]) == 2
    capsys.readouterr()
    assert main(["formula", "people", *here]) == 0
    assert "week" in json.loads(capsys.readouterr().out)

    started = time.perf_counter()
    people.check_formula("people", "wave(month(born), 12)")
    assert time.perf_counter() - started < 0.3
    assert math.isclose(value("wave(n, 12)", n=3), 1)


def test_what_does_not_go_together_is_said_in_one_sentence(people):
    schema = pl.Schema(
        {
            "came": pl.Date,
            "went": pl.Date,
            "seen": pl.Datetime("us"),
            "age": pl.Float64,
            "city": pl.String,
            "ok": pl.Boolean,
        }
    )
    wrong = {
        "went - came": "write days_between(came, went)",
        "came + 1": "came is a date",
        "came > 3": "do not go together",
        "if_else(ok, came, age)": "do not go together",
        "if_else(age, 1, 2)": "such as age > 0",
        "not age": "true or false",
        "age and ok": "true or false",
        "hour(came)": "no hour",
        "min()": "at least one column",
        "total(city, age)": "write number(city)",
        "months_between(age, came)": "needs a date",
        'days_between(came, "2024-05-01")': "Write date('2024-05-01')",
        "log(came)": "works on numbers",
        "-came": "works on numbers",
    }
    for formula, words in wrong.items():
        with pytest.raises(PipelineError) as error:
            portable.check_kinds(formula, schema)
        assert words in str(error.value), formula
        assert "\n" not in str(error.value) and "dtype" not in str(error.value)
    for right in (
        "days_between(came, went)",
        "went > came",
        'came >= "2024-01-01"',
        "hour(seen)",
        "total(ok, age)",
        "not ok and age > 3",
        "if_else(ok, None, age)",
        "max(came, went)",
        "came == None",
    ):
        portable.check_kinds(right, schema)

    # The same answer while it is written, before it is saved and when it is saved.
    assert "days_between(born, [Seen on])" in people.check_formula("people", "[Seen on] - born")["wrong"]
    with pytest.raises(PipelineError, match="days_between"):
        people.steps("people", [{"op": "derive", "name": "stay", "formula": "[Seen on] - born"}])
    with pytest.raises(PipelineError, match="Step 2: total works on numbers"):
        people.steps(
            "people",
            [
                {"op": "derive", "name": "town", "formula": "upper(city)"},
                {"op": "derive", "name": "both", "formula": "total(town, left)"},
            ],
        )


# ---- distance between two places


@pytest.mark.parametrize(
    ("places", "km"),
    [
        ((48.8566, 2.3522, 51.5074, -0.1278), 343.6),  # Paris to London
        ((48.8566, 2.3522, 48.8566, 2.3522), 0),
        ((0.0, 0.0, 0.0, 180.0), math.pi * 6371.0088),  # opposite points
        ((90.0, 10.0, -90.0, 70.0), math.pi * 6371.0088),
        ((10.0, 179.5, 10.0, -179.5), 109.5),  # over the date line, and not once around
    ],
)
def test_the_distance_between_two_places(places, km):
    names = dict(zip("abcd", places, strict=True))
    assert value("distance_km(a, b, c, d)", **names) == pytest.approx(km, abs=0.1)
    fixed = value(f"distance_km(a, b, {places[2]}, {places[3]})", **names)
    assert fixed == value("distance_km(a, b, c, d)", **names)
    assert value("distance_km(c, d, a, b)", **names) == pytest.approx(fixed)


def test_many_distances_agree_with_another_formula():
    rng = random.Random(4)
    rows = [[f(rng) for f in (lat, lon, lat, lon)] for _ in range(500)]
    df = pl.DataFrame(rows, schema=list("abcd"), orient="row")
    got = df.select(portable.compile_formula("distance_km(a, b, c, d)", df.schema)).to_series()

    def on_a_ball(lat, lon):
        a, b = math.radians(lat), math.radians(lon)
        return math.cos(a) * math.cos(b), math.cos(a) * math.sin(b), math.sin(a)

    want = [
        6371.0088
        * math.acos(
            max(-1, min(1, sum(map(math.prod, zip(on_a_ball(*r[:2]), on_a_ball(*r[2:]), strict=True)))))
        )
        for r in rows
    ]
    assert got.to_list() == pytest.approx(want, abs=1e-3)


def lat(rng):
    return rng.uniform(-90, 90)


def lon(rng):
    return rng.uniform(-180, 180)


def test_places_that_are_none_are_blank_and_counted(tmp_path):
    p = lc.create(tmp_path / "p")
    df = pl.DataFrame(
        {
            "lat": [40.0, 91.0, None, 40.0, 41.0, 42.0, 43.0, 44.0],
            "lon": [-100.0, 5.0, 5.0, 181.0, -99.0, -98.0, -97.0, -96.0],
            "shop lat": [41.0] * 8,
            "shop lon": [-101.0] * 8,
        }
    )
    df.write_csv(tmp_path / "stops.csv")
    p.add(tmp_path / "stops.csv")
    right = "distance_km(lat, lon, [shop lat], [shop lon])"
    found = formulas.check_formula(p.store, "stops", right)
    assert found["blank"] == 3 and found["notes"][0].startswith("2 rows have a latitude beyond 90")
    assert "asks" not in found
    turned = formulas.check_formula(p.store, "stops", "distance_km(lon, lat, [shop lon], [shop lat])")
    assert turned["asks"]["formula"] == right
    step = {"op": "derive", "name": "km", "formula": right}
    seen = p_preview(p, step)
    assert "2 rows" in seen["notes"][0]
    assert formulas.functions(p.store, "stops")["distance_km"]["example"].startswith("distance_km(lat, lon,")
    with pytest.raises(PipelineError, match="needs two places"):
        portable.check_kinds("distance_km(lat, lon)", df.schema)


def p_preview(p, step):
    from lowcodeml import clean

    return clean.preview_step(p.store, "stops", step)
