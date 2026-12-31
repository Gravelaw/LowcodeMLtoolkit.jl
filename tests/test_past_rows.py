"""Columns from the earlier rows of the same table, and the measures that need them (FE-16 and FE-18 of the specs)."""

import datetime as dt
import json
import random
import subprocess
import sys

import numpy as np
import polars as pl
import pytest
from polars.testing import assert_frame_equal
from sklearn.metrics import roc_auc_score
from test_known_by_then import project, read

from lowcodeml import actions, origin, past_rows
from lowcodeml.portable import PipelineError

START = dt.datetime(2024, 3, 1)
DAY, HOUR = dt.timedelta(days=1), dt.timedelta(hours=1)
SPANS = {None: None, "10 days": 10 * DAY, "2 days": 2 * DAY, "30 hours": 30 * HOUR}
MEASURES = {
    "hb": ["first", "slope", "change", "average_of", "last", "average", "rows_back"],
    "late": ["share", "first", "average_of"],
    "ward": ["share=new york", "first"],
    "seen": ["days_since"],
}


def visits(n=600, days=False, seed=3):
    """Shuffled rows at uneven moments, many of them at the same one, with blanks everywhere."""
    rng = random.Random(seed)
    when = (
        (lambda: START.date() + rng.randrange(60) * DAY)
        if days
        else (lambda: START + rng.randrange(240) * 6 * HOUR)
    )
    some = lambda f, blank: [None if rng.random() < blank else f() for _ in range(n)]  # noqa: E731
    return {
        "patient": some(lambda: rng.randrange(20), 0.03),
        "seen": some(when, 0.05),
        "hb": some(lambda: rng.randrange(90) / 10, 0.2),
        "late": some(lambda: rng.random() < 0.4, 0.2),
        "ward": some(lambda: rng.choice(["new york", "b", "it's"]), 0.2),
    }


def moment(value):
    return value if isinstance(value, dt.datetime) else dt.datetime.combine(value, dt.time())


def expected(rows, by_day, back, delay, k):
    """The rule in words, row by row and without any window."""

    def day(at):
        return dt.datetime.combine(at.date(), dt.time()) if by_day else at

    table, out = list(zip(*rows.values(), strict=True)), []
    for who, seen, *_ in table:
        before = []
        for j, (other, then, hb, late, ward) in enumerate(table):
            if None in (who, seen, then) or other != who:
                continue
            now, was = moment(seen), moment(then)
            known = day(was + delay) + DAY if by_day else was + delay
            ready = known <= now if by_day or delay else known < now
            near = back is None or (now - was <= back if by_day or not delay else now - was < back)
            if ready and near:
                before.append((was, j, hb, late, ward))
        before.sort(key=lambda b: b[:2])
        hbs = [(was, hb) for was, _, hb, *_ in before if hb is not None]
        lates, wards = [b[3] for b in before if b[3] is not None], [b[4] for b in before if b[4] is not None]
        x, y = np.array([(w - START) / DAY for w, _ in hbs]), np.array([h for _, h in hbs])
        some = [b[2] for b in before[-k:] if b[2] is not None]
        some_late = [b[3] for b in before[-k:] if b[3] is not None]
        mean = lambda v: float(np.mean(v)) if len(v) else None  # noqa: E731
        out.append({
            "number_of_earlier_visits": None if seen is None else len(before),
            "first_hb": hbs[0][1] if hbs else None,
            "slope_hb": float(np.polyfit(x, y, 1)[0]) if len(set(x)) > 1 else None,
            "change_hb": hbs[-1][1] - hbs[-2][1] if len(hbs) > 1 else None,
            f"average_of_last_{k}_hb": mean(some),
            "last_hb": hbs[-1][1] if hbs else None,
            "average_hb": mean(y),
            "hb_back_1": before[-1][2] if before else None,
            "hb_back_2": before[-2][2] if len(before) > 1 else None,
            "share_late": mean(lates),
            "first_late": lates[0] if lates else None,
            f"average_of_last_{k}_late": mean(some_late),
            "share_new york_ward": mean([w == "new york" for w in wards]),
            "first_ward": wards[0] if wards else None,
            "days_since_last": (moment(seen) - before[-1][0]) / DAY if before else None,
        })  # fmt: skip
    return out


@pytest.mark.parametrize("days", [False, True])
@pytest.mark.parametrize(
    "settings",
    [{}, {"back": "10 days"}, {"delay": "2 days"}, {"back": "10 days", "delay": "30 hours"}],
    ids=str,
)
def test_every_cell_equals_a_plain_loop(tmp_path, days, settings):
    rows = visits(days=days)
    p = project(tmp_path, visits=rows)
    recipe = {
        "on": "patient",
        "measures": MEASURES,
        "average_of": 3,
        "rows_back": 2,
        "age": False,
        **settings,
    }
    p.combine("visits", "visits", save="t", **recipe)
    wanted = expected(rows, days, SPANS[settings.get("back")], SPANS[settings.get("delay")] or 0 * DAY, 3)
    got = read(p, "t")
    assert got.columns == ["__row", *rows, *wanted[0]]
    for row, want in zip(got.select(list(wanted[0])).rows(named=True), wanted, strict=True):
        assert row == pytest.approx(want, abs=1e-8)


def test_measures_with_the_most_common_value_go_another_way(tmp_path):
    """All pairs are compared for it, so every measure is worked out by another query. It has to say the same."""
    p = project(tmp_path, visits=visits())
    settings = {"on": "patient", "average_of": 3, "rows_back": 2}
    p.combine("visits", "visits", save="one", measures=MEASURES, **settings)
    p.combine(
        "visits",
        "visits",
        save="two",
        measures=MEASURES | {"hb": [*MEASURES["hb"], "most_common"]},
        **settings,
    )
    one, two = read(p, "one"), read(p, "two")
    same = [c for c in one.columns if c != "seen"]
    for a, b in zip(one.select(same).rows(), two.select(same).rows(), strict=True):
        assert a == pytest.approx(b, abs=1e-8)


def test_no_later_value_changes_an_earlier_row(tmp_path):
    rows = visits()
    late = START + 40 * DAY
    other = dict(rows)
    for column, value in (("hb", 1000.0), ("late", True), ("ward", "zzz")):
        other[column] = [
            value if seen and seen >= late else v for v, seen in zip(rows[column], rows["seen"], strict=True)
        ]
    found = []
    for name, columns in (("a", rows), ("b", other)):
        p = project(tmp_path / name, visits=columns)
        p.combine("visits", "visits", on="patient", measures=MEASURES, average_of=3, rows_back=2, save="t")
        found.append(read(p, "t").drop("hb", "late", "ward").filter(pl.col("seen") <= late))
    assert found[0].height > 300
    assert_frame_equal(*found, check_exact=False, abs_tol=1e-9)  # sums can differ in the last digit


def test_what_is_left_open_is_filled_in(tmp_path):
    rows = visits(days=True)
    p = project(tmp_path, visits=rows)
    with pytest.raises(PipelineError, match="Say who or what a row of visits is about"):
        p.combine("visits", "visits")
    p.roles("visits", patient="group")
    found = p.combine("visits", "visits")
    recipe = found["recipe"]
    assert (recipe["on"], recipe["known_by"], recipe["dated"]) == ([["patient", "patient"]], "seen", "seen")
    assert recipe["measures"] == {"hb": ["last"], "late": ["last"], "seen": ["days_since"]}
    assert "get figures from earlier rows with the same patient" in found["sentence"]
    assert "come first" in found["sentence"]
    assert found["preview"]["columns"][-4:] == [
        "number_of_earlier_visits",
        "last_hb",
        "last_late",
        "days_since_last",
    ]
    said = p.combine("visits", "visits", measures={"hb": ["average_of"]}, average_of=5)["warnings"]
    assert any("fewer than 5 rows before them" in w for w in said)


@pytest.mark.parametrize(
    ("settings", "why"),
    [
        ({"same_day": True}, "a row would count itself"),
        ({"repeats": "latest"}, "repeats='summary'"),
        ({"known_by": "seen", "dated": "left"}, "need one date"),
        ({"measures": {"left": ["days_since"]}, "known_by": "seen"}, "by its date seen"),
        ({"measures": {"ward": ["share"]}, "known_by": "seen"}, "Say whose share"),
        ({"measures": {"late": ["share=yes"]}, "known_by": "seen"}, "Leave out the label"),
        ({"measures": {"ward": ["slope"]}, "known_by": "seen"}, "has no slope"),
        ({"average_of": 1, "known_by": "seen"}, "from 2 to 100"),
        ({}, "has several dates"),
    ],
    ids=str,
)
def test_what_makes_no_sense_is_refused(tmp_path, settings, why):
    rows = visits(50)
    p = project(tmp_path, visits=rows | {"left": rows["seen"]})
    with pytest.raises(PipelineError, match=why):
        p.combine("visits", "visits", on="patient", **settings)


def test_a_summary_of_another_table_has_them_too(tmp_path):
    p = project(
        tmp_path,
        people={"who": ["a", "b", "c"], "asked": [START + 30 * DAY] * 3},
        visits={"who": ["a", "a", "a", "b"], "at": [START, START + 10 * DAY, START + 40 * DAY, START],
                "x": [1.0, 3.0, 99.0, 5.0], "ok": ["yes", "no", "yes", "yes"]},
    )  # fmt: skip
    recipe = {"on": "who", "repeats": "summary", "known_by": "asked", "dated": "at"}
    measures = {"x": ["first", "slope", "change"], "ok": ["share"], "at": ["days_since"]}
    p.combine("people", "visits", measures=measures, save="t", **recipe)
    got = read(p, "t").select("first_x", "slope_x", "change_x", "share_ok", "days_since_last").rows()
    assert got[0] == pytest.approx((1.0, 0.2, 2.0, 0.5, 20.0))
    assert got[1:] == [(5.0, None, None, 1.0, 30.0), (None,) * 5]
    # The share needs no date, the others do.
    assert (
        "share_ok"
        in p.combine("people", "visits", on="who", measures={"ok": ["share"]})["preview"]["columns"]
    )
    # Without the moment of each row, the one date of the visits gives their order, and all visits count.
    found = p.combine("people", "visits", on="who", measures={"x": ["slope", "change"]})
    assert found["recipe"]["order"] == "at" and found["preview"]["rows"][0]["change_x"] == 96
    with pytest.raises(PipelineError, match="up to the moment of each row"):
        p.combine("people", "visits", on="who", measures={"at": ["days_since"]})


def test_numbers_can_say_what_came_first(tmp_path):
    p = project(tmp_path, runs={"unit": ["a"] * 4, "cycle": [1, 2, 4, 8], "heat": [10.0, 12.0, 16.0, 0.0]})
    p.combine("runs", "runs", on="unit", known_by="cycle", save="t",
              measures={"heat": ["slope", "change"], "cycle": ["days_since"]})  # fmt: skip
    got = read(p, "t").select("slope_heat", "change_heat", "days_since_last").rows()
    assert got == [
        (None, None, None),
        (None, None, 1),
        (pytest.approx(2.0), 2.0, 2),
        (pytest.approx(2.0), 4.0, 4),
    ]


def by_chance(n=600, each=8, seed=5):
    """Whether somebody falls ill is chance at every visit, and so is the value."""
    rng = np.random.default_rng(seed)
    who = np.repeat(np.arange(n), each)
    seen = [START.date() + int(d) * DAY for d in rng.integers(0, 700, len(who))]
    order = rng.permutation(len(who))
    return {
        "patient": [f"p{who[i]}" for i in order],
        "seen": [seen[i] for i in order],
        "hb": rng.normal(size=len(who)).tolist(),
        "ill": rng.choice(["no", "yes"], len(who)).tolist(),
    }


def test_the_target_is_only_used_when_it_was_known(tmp_path):
    rows = by_chance()
    p = project(tmp_path, "classification", visits=rows)
    p.roles("visits", patient="group", seen="time", ill="target")
    assert "ill" not in p.combine("visits", "visits")["recipe"]["measures"]
    asked = {"ill": ["share", "last"], "hb": ["last", "slope"]}
    with pytest.raises(PipelineError, match=r"ill is what the project wants to find out.*with delay"):
        p.combine("visits", "visits", measures=asked)
    p.combine("visits", "visits", measures=asked, delay="30 days", save="t")
    df = read(p, "t").drop_nulls(["share_ill", "slope_hb"])
    ill = df["ill"].cast(pl.Int8)
    for column in ("share_ill", "last_hb", "slope_hb", "number_of_earlier_visits"):
        assert 0.45 < roc_auc_score(ill, df[column].cast(pl.Float64)) < 0.55, column
    told = origin.origins(p.store, "t")["share_ill"]
    assert told["only_earlier"] and told["reads_target"] == "ill of visits"


# ---- new rows from the original table


def same(one, other):
    a, b = (pl.read_csv(p) for p in (one, other))
    assert a.height > 0
    assert_frame_equal(a, b, check_exact=False, abs_tol=1e-9)


@pytest.fixture
def clinic(tmp_path):
    rows = pl.DataFrame(by_chance(n=150, each=6))
    first = rows.filter(pl.col("seen") < START.date() + 600 * DAY)
    later = rows.filter(pl.col("seen") >= START.date() + 600 * DAY)
    p = project(tmp_path, "classification", visits=first)
    p.roles("visits", patient="group", seen="time", ill="target")
    measures = {
        "hb": ["last", "average_of", "slope", "change", "first"],
        "ill": ["share"],
        "seen": ["days_since"],
    }
    settings = {"on": "patient", "measures": measures, "delay": "30 days"}
    p.combine("visits", "visits", save="t", **settings)
    p.split("t", strategy="time")
    return p, first, later, settings


@pytest.mark.parametrize("model", ["logistic", "lightgbm", "neural_network"])
def test_new_rows_find_the_earlier_ones_of_the_project(clinic, tmp_path, model):
    p, first, later, settings = clinic
    run = p.train(model)
    assert run["originals"]["ready"], run["originals"]
    assert [t["name"] for t in run["originals"]["tables"]] == ["visits", "earlier_visits"]
    assert run["originals"]["tables"][1]["earlier"] == "visits"
    # The rows it learned from count once, although they are in both.
    p.predict(run, "t", tmp_path / "t.csv", output="both")
    p.predict(run, {"visits": tmp_path / "visits.parquet"}, tmp_path / "v.csv", output="both")
    same(tmp_path / "t.csv", tmp_path / "v.csv")
    # New ones: the same as putting all rows together first, where the answers of the new ones are not known either.
    new = later.with_columns(pl.lit(None, pl.String).alias("ill"))
    new.drop("ill").write_parquet(tmp_path / "new.parquet")
    found = p.predict(run, {"visits": tmp_path / "new.parquet"}, tmp_path / "a.csv", output="both")
    (tmp_path / "whole").mkdir()
    q = project(tmp_path / "whole", "classification", visits=pl.concat([first, new]))
    q.combine("visits", "visits", save="t", **settings)
    read(q, "t")[first.height :].drop("ill", "__row").write_parquet(tmp_path / "whole.parquet")
    p.predict(run, tmp_path / "whole.parquet", tmp_path / "b.csv", output="both")
    assert found["rows"] == later.height > 100
    same(tmp_path / "a.csv", tmp_path / "b.csv")
    notes = " ".join(found["notes"])
    assert "The earlier rows are those of visits" in notes and "history is missing" not in notes


def test_a_missing_history_is_said(clinic, tmp_path):
    p, _first, later, _ = clinic
    run = p.train("logistic")
    new = later.drop("ill").with_columns(pl.format("new {}", "patient").alias("patient"))
    new.write_parquet(tmp_path / "new.parquet")
    notes = " ".join(p.predict(run, {"visits": tmp_path / "new.parquet"}, tmp_path / "a.csv")["notes"])
    assert "have no earlier row" in notes and "the history is missing" in notes
    # Rows of long after the last one that is known.
    late = later.drop("ill").with_columns(pl.col("seen") + dt.timedelta(days=900))
    late.write_parquet(tmp_path / "late.parquet")
    notes = " ".join(p.predict(run, {"visits": tmp_path / "late.parquet"}, tmp_path / "b.csv")["notes"])
    assert "The earlier rows of visits end on" in notes


def test_an_export_takes_the_history_as_a_file(clinic, tmp_path):
    p, _first, later, _ = clinic
    run = p.train("logistic")
    p.export(run, tmp_path / "out")
    later.drop("ill").write_parquet(tmp_path / "new.parquet")
    p.predict(run, {"visits": tmp_path / "new.parquet"}, tmp_path / "a.csv", output="both")
    (tmp_path / "out" / "lowcodeml.py").write_text("raise ImportError")
    files = {"visits": tmp_path / "new.parquet", "earlier_visits": tmp_path / "visits.parquet"}
    line = [sys.executable, "predict.py", *(f"{n}={f}" for n, f in files.items())]
    done = subprocess.run(line, cwd=tmp_path / "out", capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr
    same(tmp_path / "a.csv", tmp_path / "out" / "new-predictions.csv")


def test_the_same_again_for_another_table(clinic, tmp_path):
    p, _, later, _settings = clinic
    later.write_parquet(tmp_path / "later.parquet")
    p.add(tmp_path / "later.parquet")
    p.combine("later", [], like="t", save="later_t")
    assert read(p, "later_t").columns == read(p, "t").columns


# ---- test rows


def test_earlier_answers_need_a_split_that_keeps_them_apart(tmp_path):
    rows = by_chance(n=200) | {"ward": None}
    rows["ward"] = [f"w{int(who[1:]) % 12}" for who in rows["patient"]]
    rows["asked"] = rows["seen"][::-1]
    p = project(tmp_path, "classification", visits=rows)
    p.roles("visits", ill="target")
    p.combine(
        "visits", "visits", on="patient", known_by="seen", measures={"ill": ["share"]}, delay=0, save="t"
    )
    with pytest.raises(PipelineError, match="share_ill holds earlier values of ill"):
        p.split("t")
    for column in ("patient", "ward"):  # every patient has one ward
        p.roles("t", **{column: "group"})
        p.split("t", strategy="group")
        p.roles("t", **{column: "feature"})
    p.roles("t", asked="time")
    with pytest.raises(PipelineError, match="which rows came earlier"):
        p.split("t", strategy="time")
    p.roles("t", asked="feature", seen="time")
    p.split("t", strategy="time")
    with pytest.raises(PipelineError, match="share_ill"):
        p.split("t", strategy="random")
    p.roles("t", share_ill="ignore")
    p.split("t", strategy="random")


def test_groups_that_meet_do_not_keep_answers_apart(tmp_path):
    rows = by_chance(n=100)
    rows["ward"] = random.Random(1).choices(["a", "b", "c", "d", "e", "f", "g"], k=len(rows["seen"]))
    p = project(tmp_path, "classification", visits=rows)
    p.roles("visits", ill="target", ward="group")
    p.combine(
        "visits", "visits", on="patient", known_by="seen", measures={"ill": ["last"]}, delay=0, save="t"
    )
    with pytest.raises(PipelineError, match="last_ill"):
        p.split("t")


def test_test_rows_stay_locked(tmp_path):
    p = project(tmp_path, "classification", visits=by_chance(n=100))
    p.roles("visits", ill="target", patient="group", seen="time")
    p.split("visits", strategy="time")
    held = p.combine("visits", "visits", on="patient", save="t")
    assert "locked test rows" in held.get("sentence", "") or "test rows" in " ".join(
        held["source"]["without"]
    )
    assert read(p, "t").height == 639


def test_a_forecast_cannot_know_them_ahead(tmp_path):
    days = [START.date() + d * DAY for d in range(120)] * 2
    p = project(tmp_path, "forecasting", sales={"shop": ["a"] * 120 + ["b"] * 120, "day": days,
                "sold": [float(d % 7 + 3) for d in range(240)]})  # fmt: skip
    p.roles("sales", sold="target", day="time", shop="group")
    p.combine("sales", "sales", measures={"sold": ["average_of"]}, average_of=7, delay="1 day", save="t")
    p.roles("t", average_of_last_7_sold="ahead")
    with pytest.raises(PipelineError, match="until_now"):
        p.split("t", horizon=7)
    p.roles("t", average_of_last_7_sold="until_now")
    p.split("t", horizon=7)


@pytest.fixture
def answered(tmp_path):
    """Visits with the share of earlier answers (t), a second date that says nothing about them, and a list of people."""
    rows = by_chance(n=200)
    rows["asked"] = rows["seen"][::-1]
    who = sorted(set(rows["patient"]))
    people = {"patient": who, "ward": [f"w{i % 12}" for i, _ in enumerate(who)]}
    p = project(tmp_path, "classification", visits=rows, people=people)
    p.roles("visits", ill="target")
    p.combine(
        "visits",
        "visits",
        on="patient",
        known_by="seen",
        measures={"ill": ["share", "last"]},
        delay=0,
        save="t",
    )
    return p


def answers_refused(p, table, strategy, **roles):
    p.roles(table, ill="target", **roles)
    try:
        p.split(table, strategy=strategy)
    except PipelineError as error:
        assert error.code == "past_answers", error
        return True
    finally:
        p.roles(table, **dict.fromkeys(roles, "feature"))
    return False


QUERIES = {
    "all": ("SELECT * FROM t", True, True),
    "with answers": ("SELECT * FROM t WHERE ill IS NOT NULL", True, True),
    "named anew": ("SELECT ill, share_ill * 100 AS part, seen, asked, patient FROM t", True, True),
    "with people": ("SELECT t.*, ward FROM t JOIN people USING (patient)", True, True),
    "without the date": ("SELECT ill, share_ill, asked, asked AS seen, patient FROM t", False, True),
    "without the people": ("SELECT ill, share_ill, seen, asked, 'a' AS patient FROM t", True, False),
    "dates of other rows": ("SELECT a.ill, b.share_ill, a.seen, a.asked, a.patient FROM t a JOIN t b ON a.asked = b.seen",
        False, False),
    "in steps": ("WITH x AS (SELECT * FROM t) SELECT * FROM x", False, False),
}  # fmt: skip


@pytest.mark.parametrize("how", QUERIES)
def test_a_query_does_not_hide_earlier_answers(answered, how):
    query, by_time, by_person = QUERIES[how]
    name = how.replace(" ", "_")
    answered.save_query(query, name)
    assert answers_refused(answered, name, "random")
    assert answers_refused(answered, name, "time", asked="time")
    assert answers_refused(answered, name, "time", seen="time") != by_time
    assert answers_refused(answered, name, "group", patient="group") != by_person


def test_a_query_that_cannot_be_followed_is_said(answered):
    p = answered
    p.save_query(QUERIES["in steps"][0], "steps")
    p.roles("steps", ill="target")
    with pytest.raises(PipelineError, match="steps was made with a query that Ithax-ML cannot follow"):
        p.split("steps", strategy="random")


def test_earlier_answers_are_followed_into_other_tables(answered):
    p = answered
    p.combine("t", "people", on="patient", save="joined")
    p.save_query("SELECT patient, seen, asked, ill FROM t", "bare")
    p.combine("bare", "t", on=["patient", "seen"], columns=["share_ill"], repeats="each", save="fetched")
    p.save_query("SELECT * FROM joined", "asked_again")
    p.steps("asked_again", [{"op": "rename", "names": {"seen": "day", "share_ill": "part"}}])
    for table, date in {"joined": "seen", "fetched": "seen", "asked_again": "day"}.items():
        assert answers_refused(p, table, "random"), table
        assert answers_refused(p, table, "time", asked="time"), table
        assert not answers_refused(p, table, "time", **{date: "time"}), table
        assert not answers_refused(p, table, "group", patient="group"), table
    p.steps("asked_again", [{"op": "derive", "name": "day", "formula": "asked"}])
    assert answers_refused(p, "asked_again", "time", day="time")


@pytest.mark.parametrize(
    "step, by_time, by_person",
    [
        ({"op": "columns", "order": ["ill", "seen"], "leave_out": ["last_ill"]}, True, True),
        ({"op": "dedupe", "columns": ["patient", "seen"], "keep": "last"}, True, True),
        # The row that stays has a date from another row then, so it says nothing about what came before.
        ({"op": "dedupe", "columns": ["patient", "asked"], "take": {"seen": "highest"}}, False, True),
        (
            {"op": "tidy", "columns": ["patient"], "case": "upper", "only_where": 'patient == "p1"'},
            True,
            False,
        ),
    ],
    ids=["order", "repeats", "merged", "some rows"],
)
def test_earlier_answers_are_followed_through_cleaning(answered, step, by_time, by_person):
    answered.steps("t", [step])
    assert answers_refused(answered, "t", "random")
    assert answers_refused(answered, "t", "time", seen="time") != by_time
    assert answers_refused(answered, "t", "group", patient="group") != by_person


def test_a_model_is_checked_again_when_it_learns(answered):
    p = answered
    p.save_query("SELECT * FROM t", "later")
    p.roles("later", ill="target", share_ill="ignore", last_ill="ignore")
    p.split("later", strategy="random")
    p.train("logistic")
    with pytest.raises(PipelineError, match="share_ill holds earlier values of ill"):
        p.train("logistic", features=["share_ill"])
    p.roles("later", share_ill="feature")
    with pytest.raises(PipelineError, match="by seen, which says which rows came earlier"):
        p.train("logistic")


def test_nobody_with_two_rows_is_said(tmp_path):
    rows = {"visit": list(range(30)), "seen": [START + d * DAY for d in range(30)], "hb": [1.5] * 30}
    p = project(tmp_path, "regression", visits=rows)
    for asked in ({}, {"measures": {"hb": ["last"]}}):
        with pytest.raises(PipelineError, match="No two rows of visits have the same visit"):
            p.combine("visits", "visits", on="visit", known_by="seen", **asked)


def test_many_rows_of_one_are_said_to_take_long(tmp_path, monkeypatch):
    monkeypatch.setattr(past_rows, "MANY", 20)
    p = project(tmp_path, "regression", visits=visits())
    asked = {"on": "patient", "known_by": "seen", "back": "10 days"}
    slow = p.combine("visits", "visits", measures={"hb": ["median", "average"]}, **asked)
    assert any("median looks through all earlier ones" in n for n in slow["warnings"])
    quick = p.combine("visits", "visits", measures={"hb": ["average"]}, **asked)
    assert "minute" not in json.dumps(quick["warnings"])


def test_earlier_answers_are_known_after_the_tables_before_are_removed(answered):
    p = answered
    p.save_query("SELECT * FROM t", "q")
    p.combine("t", "people", on="patient", save="joined")
    p.save_query("SELECT * FROM joined", "last")
    for table in ("t", "visits", "joined"):
        actions.remove_table(p.store, table)
    for table in ("q", "last"):
        assert answers_refused(p, table, "random"), table
        assert answers_refused(p, table, "time", asked="time"), table
        assert not answers_refused(p, table, "time", seen="time"), table
        assert not answers_refused(p, table, "group", patient="group"), table
