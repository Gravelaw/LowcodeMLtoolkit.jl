"""Time and event from dates, the checks of how rows were watched, and rows that were there before the records begin.

The rows are made up. Expected numbers with late entry come from lifelines 0.30 on the same rows.
"""

import datetime as dt
import json
from pathlib import Path

import numpy as np
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import cli
from lowcodeml.portable import PipelineError
from lowcodeml.survival import _log_rank
from lowcodeml.watched import left_early, same_pace

DAY = dt.date(2025, 1, 1)


def add(p, name, df, tmp_path):
    df.write_parquet(tmp_path / f"{name}.parquet")
    p.add(tmp_path / f"{name}.parquet", name)
    return p


def customers(rows: int = 800, seed: int = 3) -> pl.DataFrame:
    """Half of them leave within a year. Who is still there on the last day has no end."""
    rng = np.random.default_rng(seed)
    joined = [DAY - dt.timedelta(days=int(d)) for d in rng.integers(1, 1000, rows)]
    stays = np.ceil(rng.exponential(365 / np.log(1 / 0.48), rows))
    left = [a + dt.timedelta(days=int(d)) for a, d in zip(joined, stays, strict=True)]
    return pl.DataFrame(
        {
            "joined": joined,
            "left": [d if d <= DAY else None for d in left],
            "plan": rng.choice(["basic", "large"], rows),
            "age": rng.integers(18, 80, rows),
        }
    )


@pytest.fixture
def shop(tmp_path):
    return add(lc.create(tmp_path / "shop", task="survival"), "customers", customers(), tmp_path)


def test_time_and_event_come_from_dates(shop):
    seen = shop.watched("customers", "joined", "left", "2025-01-01", save=False)
    assert not shop.store.table_entry("customers")["steps"]  # only told
    df = customers()
    assert seen["happened"] == df["left"].count() and seen["still"] == df["left"].null_count()
    assert seen["says"].endswith("rows were still there on 1 January 2025.")
    made = shop.watched("customers", "joined", "left", "2025-01-01")
    assert (made["time"], made["event"]) == ("days_watched", "has_left")
    r = shop.survival_curves("customers", "days_watched", "has_left", at=365)
    by = 1 - r["curves"][0]["at"]["share"]
    assert by == pytest.approx(0.52, abs=0.04)
    assert r["usual_watch"] > 365
    roles = shop.store.table_entry("customers")["roles"]
    assert roles == {"left": "ignore", "days_watched": "target", "has_left": "event"}


def test_the_dates_are_no_input_unless_somebody_chooses_them(shop, tmp_path):
    shop.watched("customers", "joined", "left", "2025-01-01")
    split = shop.split("customers")
    run = shop.train("cox")
    assert "left" not in run["spec"]["features"] and split["watched"]["usual"] > 365
    assert "left" not in run["spec"]["inputs"]  # so new rows need no end
    new = pl.DataFrame({"joined": [DAY], "plan": ["basic"], "age": [40]})
    add(shop, "new", new, tmp_path)
    assert shop.predict(run["id"], "new", tmp_path / "said.csv")["rows"] == 1
    shop.roles("customers", left="feature")
    assert "left" in shop.train("cox")["spec"]["features"]


def test_the_times_equal_a_plain_loop(tmp_path):
    rng = np.random.default_rng(0)

    def dates(blank):
        return [
            None if rng.random() < blank else dt.date(2023, 1, 1) + dt.timedelta(days=int(d))
            for d in rng.integers(0, 700, 1000)
        ]

    df = pl.DataFrame({"start": dates(0.02), "end": dates(0.5), "seen": dates(0.05)})
    p = add(lc.create(tmp_path / "p"), "t", df, tmp_path)
    r = p.watched("t", "start", "end", "seen")
    rows = p.frame("t").select("start", "end", "seen", "days_watched", "has_end").rows()
    wrong = {"no start in 'start'": 0, "an end before the start": 0}
    for start, end, seen, time, event in rows:
        happened = end is not None and (seen is None or end <= seen)
        stop = min((d for d in (end, seen) if d), default=None)
        expected = (stop - start).days if start and stop and stop >= start else None
        assert (time, event) == (expected, happened)
        wrong["no start in 'start'"] += start is None
        wrong["an end before the start"] += bool(start and end and end < start)
    told = {one["what"]: one["rows"] for one in r["problems"]}
    assert {k: told[k] for k in wrong} == wrong


@pytest.mark.parametrize(
    "unit, expected", [("days", 2), ("hours", 36.5), ("months", 2 / 30.4375), ("years", 2 / 365.25)]
)
def test_units(tmp_path, unit, expected):
    start, end = dt.datetime(2024, 3, 1, 8), dt.datetime(2024, 3, 2, 20, 30)
    end = end if unit == "hours" else dt.datetime(2024, 3, 3, 1)
    df = pl.DataFrame({"a": [start] * 4, "b": [end, end, None, None]})
    p = add(lc.create(tmp_path / "p"), "t", df, tmp_path)
    p.watched("t", "a", "b", "2024-03-05", unit=unit)
    assert p.frame("t")[f"{unit}_watched"][0] == pytest.approx(expected)
    if unit == "hours":  # the day counts until its last minute
        assert p.frame("t")["hours_watched"][2] == pytest.approx(4 * 24 + 16, abs=0.1)
    # The records begin on the second or third day. What happened on that day itself is in them.
    p.watched("t", "a", "b", "2024-03-05", unit=unit, entry="2024-03-02" if unit == "hours" else "2024-03-03")
    assert p.frame("t")[f"{unit}_at_entry"][0] == pytest.approx(16 if unit == "hours" else expected / 2)


def test_what_is_asked_and_refused(shop, tmp_path):
    with pytest.raises(PipelineError, match="Until when do you know") as asked:
        shop.watched("customers", "joined", "left")
    assert asked.value.code == "until" and asked.value.details[0]["latest"] <= "2025-01-01"
    with pytest.raises(PipelineError, match="still to come"):
        shop.watched("customers", "joined", "left", "2999-01-01")
    with pytest.raises(PipelineError, match="is not a date"):
        shop.watched("customers", "age", "left", "2025-01-01")
    df = customers().with_columns(
        seen=pl.when(pl.int_range(pl.len()) % 2 == 0).then(pl.lit(DAY))  # unknown for a quarter
    )
    add(shop, "gaps", df, tmp_path)
    with pytest.raises(PipelineError, match="nobody knows when they were last seen"):
        shop.watched("gaps", "joined", "left", "seen")


def test_a_newer_file_asks_again(shop, tmp_path):
    shop.watched("customers", "joined", "left", "2025-01-01")
    asked = ("customers", "days_watched", "has_left")
    shop.survival_curves(*asked)
    add(shop, "customers", customers(seed=4), tmp_path)
    for question in (lambda: shop.survival_curves(*asked), lambda: shop.split("customers")):
        with pytest.raises(PipelineError, match="Say again until when") as error:
            question()
        assert error.value.code == "watched_again" and error.value.details[0]["until"] == "2025-01-01"
    shop.watched("customers", "joined", "left", "2025-01-01")
    assert len(shop.store.table_entry("customers")["steps"]) == 2  # in place of the old ones
    shop.survival_curves(*asked)


def test_columns_with_new_names(shop, tmp_path):
    """The dates and the columns made from them can get new names, before the last day is given again and after."""
    shop.watched("customers", "joined", "left", "2025-01-01", entry="2020-01-01")
    before = shop.survival_curves("customers", "days_watched", "has_left", at=365)["curves"][0]["at"]
    shop.rename("customers", {"left": "gone on", "days_watched": "tenure", "days_at_entry": "from"})
    r = shop.survival_curves("customers", "tenure", "has_left", at=365)
    assert r["curves"][0]["at"] == before
    r = shop.watched("customers", "joined", "gone on", "2025-01-01", entry="2020-01-01")
    assert [r[part] for part in ("time", "event", "entry")] == ["tenure", "has_left", "from"]
    roles = shop.store.table_entry("customers")["roles"]
    assert (roles["tenure"], roles["has_left"], roles["gone on"]) == ("target", "event", "ignore")
    assert shop.survival_curves("customers", "tenure", "has_left", at=365)["curves"][0]["at"] == before
    add(shop, "customers", customers(seed=4), tmp_path)
    with pytest.raises(PipelineError, match="Say again until when") as error:
        shop.survival_curves("customers", "tenure", "has_left")
    assert error.value.details[0]["end"] == "gone on"
    shop.watched("customers", "joined", "gone on", "2025-01-01")
    shop.survival_curves("customers", "tenure", "has_left")


def test_other_steps_still_cannot_use_the_answer(shop):
    shop.watched("customers", "joined", "left", "2025-01-01")
    steps = shop.store.table_entry("customers")["steps"]
    leak = {"op": "derive", "name": "x", "formula": "days_watched * 2"}
    with pytest.raises(PipelineError, match="uses the target"):
        shop.steps("customers", [*steps, leak])
    with pytest.raises(PipelineError, match="uses the target"):
        shop.steps("customers", [*steps, leak | {"watched": {"part": "time"}}])


def test_command_line(shop, capsys):
    at = ["-p", str(shop.store.path)]
    cli.main(["watched", "customers", "--start", "joined", "--end", "left", "--until", "2025-01-01", *at])
    said = capsys.readouterr().out
    assert "were still there on 1 January 2025" in said and "days_watched, has_left" in said
    cli.main(["survival", "customers", "days_watched", "has_left", "--after", "30", *at])
    assert "rows that got to 30" in capsys.readouterr().out


# ---- who was lost before the records end

END = 5 * 365


def people(rng, loss=0.0004, new_leaves=1, visits=0, risk=0.0):
    """1,000 rows over five years. One product was sold only in the last two. Dates in days."""
    n = 1000
    new = rng.random(n) < 0.3
    start = np.where(new, rng.integers(3 * 365, END - 1, n), rng.integers(0, END - 1, n)).astype(float)
    x = rng.normal(size=n)
    end = np.floor(start + rng.exponential(1200 * np.exp(-0.7 * x)))
    pace = loss * np.where(new, new_leaves, 1) * np.exp(risk * x)
    gone = np.minimum(start + (rng.exponential(1 / pace) if loss else np.full(n, 1e9)), END)
    seen = start + np.floor((gone - start) / visits) * visits if visits else np.floor(gone)
    happened = end <= gone
    dates = {"__start": start, "__end": pl.Series(end).set(pl.Series(~happened), None)}
    return pl.DataFrame(dates | {"__until": np.where(happened, np.maximum(seen, end), seen)}), new, x


@pytest.mark.parametrize(
    "made, told, low, high",
    [
        ({}, None, 0, 0.08),
        ({"loss": 0}, None, 0, 0),
        ({"visits": 90}, 90, 0, 0.08),
        ({"new_leaves": 2}, None, 0.9, 1),
        ({"risk": 0.7}, None, 0.95, 1),
    ],
)
def test_leaving_early_is_told_when_it_is_not_by_chance(made, told, low, high):
    rng, groups, models = np.random.default_rng(5), 0, 0
    for _ in range(200):
        dates, new, x = people(rng, **made)
        time, lost, keep, about = left_early(dates, told)
        assert not about["asks"]
        if not lost[keep].any():
            continue
        groups += _log_rank(time[keep], lost[keep].astype(int), new[keep].astype(int), None)[1] < 0.05
        models += same_pace(time[keep], lost[keep], np.column_stack([new, x]).astype(float)[keep]) < 0.05
    assert low <= models / 200 <= high
    if "risk" not in made:  # there the groups do not differ in who leaves
        assert low <= groups / 200 <= high


def test_visits_are_asked_for():
    dates, _, _ = people(np.random.default_rng(1), visits=90)
    assert left_early(dates, None)[3]["asks"]
    assert not left_early(dates, 90)[3]["asks"]


def test_every_door_tells_who_left_early(tmp_path):
    dates, new, x = people(np.random.default_rng(2), risk=0.9, new_leaves=3)
    first = dt.date(2020, 1, 1)
    days = [pl.lit(first) + pl.duration(days=pl.col(c)) for c in dates.columns]
    df = dates.select(d.cast(pl.Date).alias(n) for d, n in zip(days, ("a", "b", "seen"), strict=True))
    df = df.with_columns(pl.Series("sort", np.where(new, "new", "old")), pl.Series("x", x))
    p = add(lc.create(tmp_path / "p", task="survival"), "t", df, tmp_path)
    p.watched("t", "a", "b", "seen")
    r = p.survival_curves("t", "days_watched", "has_b", group="sort")
    assert "lost before the last day" in next(c for c in r["checks"] if c["check"] == "left early")["detail"]
    r = p.survival_factors("t", "days_watched", "has_b", ["x"])
    assert not next(c for c in r["checks"] if c["check"] == "left early")["ok"]
    split = p.split("t")
    assert any("goes with the inputs who was lost" in w for w in split["warnings"])
    assert split["watched"]["left_early"]["p"] < 0.05


def test_groups_that_wait_and_moments_too_late(tmp_path):
    rng = np.random.default_rng(0)
    df = pl.DataFrame(
        {"t": np.ceil(rng.exponential(100, 300)), "e": rng.choice(["yes", "no"], 300, p=[0.7, 0.3])}
    ).with_columns(responded=pl.Series(rng.choice(["yes", "no"], 300)))
    p = add(lc.create(tmp_path / "p"), "t", df, tmp_path)
    late = float(df["t"].sort()[-4])
    r = p.survival_curves("t", "t", "e", group="responded", at=late)
    told = {c["check"]: c["detail"] for c in r["checks"]}
    assert "Was 'responded' known at the start?" in told["known at the start"]
    assert "still watched" in told["few rows at the moment"]


# ---- rows that were there before the records begin


@pytest.fixture(scope="module")
def machines(tmp_path_factory):
    """Built since 2000, in records that begin in 2020. Those that failed before are in no file."""
    folder = tmp_path_factory.mktemp("machines")
    rng, base, begin = np.random.default_rng(1), dt.date(2000, 1, 1), 7305
    last = (DAY - base).days
    built = rng.integers(0, last - 1, 35_000)
    failed = built + 11.6 * 365.25 * rng.weibull(2.0, 35_000)  # 52% within ten years
    here = failed > begin
    day = [base + dt.timedelta(days=int(d)) for d in built[here]]
    end = [base + dt.timedelta(days=int(d)) if d <= last else None for d in failed[here]]
    return add(
        lc.create(folder / "p", task="survival"), "m", pl.DataFrame({"built": day, "failed": end}), folder
    )


def test_late_entry(machines):
    asked = ("m", "years_watched", "has_failed")
    r = machines.watched("m", "built", "failed", "2025-01-01", unit="years")
    assert r["records"]["begin"] == "2020-01-01" and r["records"]["rows"] > 10_000
    wrong = machines.survival_curves(*asked, at=10)["curves"][0]["at"]["share"]
    assert 1 - wrong < 0.31
    r = machines.watched("m", "built", "failed", "2025-01-01", unit="years", entry="2020-01-01")
    assert r["entry"] == "years_at_entry" and r["records"] is None
    r = machines.survival_curves(*asked, at=10)  # it knows the entry from the answers
    assert 1 - r["curves"][0]["at"]["share"] == pytest.approx(1 - np.exp(-((10 / 11.6) ** 2)), abs=0.015)
    assert r["entry"] == "years_at_entry" and "entry=came" in r["code"]
    plain = machines.survival_curves(*asked, at=10, entry="")
    assert plain["curves"][0]["at"]["share"] == wrong
    with pytest.raises(PipelineError, match="cannot learn from such rows yet"):
        machines.split("m")


def test_the_question_about_older_rows_stays_until_it_is_answered(machines):
    asked = ("m", "years_watched", "has_failed")
    machines.watched("m", "built", "failed", "2025-01-01", unit="years")
    # Nobody has said yet when the records begin. So the question stands beside every result.
    plain = machines.survival_curves(*asked, at=10)
    asks = "rows started before 2020-01-01, the first day on which anything ended"
    assert any(asks in c["detail"] for c in plain["checks"])
    split = machines.split("m")
    assert any(asks in note for note in split["warnings"])
    assert any(asks in note for note in machines.train("cox", at=10)["notes"])
    machines.watched("m", "built", "failed", "2025-01-01", unit="years", from_start=True)
    assert not any(asks in c["detail"] for c in machines.survival_curves(*asked, at=10)["checks"])
    assert not any(asks in note for note in machines.split("m")["warnings"])
    with pytest.raises(PipelineError, match="or none was"):
        machines.watched("m", "built", "failed", "2025-01-01", entry="2020-01-01", from_start=True)


@pytest.fixture
def late(tmp_path):
    rng = np.random.default_rng(1)
    n = 300
    x, g = rng.normal(size=n).round(2), rng.choice(["a", "b"], n)
    real = np.ceil(100 * rng.exponential(size=n) * np.exp(-0.5 * x) * np.where(g == "a", 1, 1.6))
    lost, came = np.ceil(rng.uniform(20, 300, n)), np.floor(rng.uniform(0, 40, n)) * (rng.random(n) < 0.7)
    time, keep = np.minimum(real, lost), np.minimum(real, lost) > came
    df = {"T": time, "E": np.where(real <= lost, "yes", "no"), "came": came, "zero": 0.0, "x": x, "g": g}
    df = pl.DataFrame(df).filter(pl.Series(keep))
    return add(lc.create(tmp_path / "p"), "t", df, tmp_path)


LIFELINES = {
    "share": 0.6137690222730177,
    "half": 101.0,
    "watched": 153.0,
    "cox": [(0.4769444002, 0.0914194114), (-0.8144245919, 0.1693623763)],
}


def test_late_entry_equals_lifelines(late):
    r = late.survival_curves("t", "T", "E", entry="came", at=60)
    assert r["curves"][0]["at"]["share"] == pytest.approx(LIFELINES["share"], rel=1e-6)
    assert (r["curves"][0]["median"], r["usual_watch"]) == (LIFELINES["half"], LIFELINES["watched"])
    terms = late.survival_factors("t", "T", "E", ["x", "g"], entry="came")["terms"]
    for term, (size, error) in zip(terms, LIFELINES["cox"], strict=True):
        assert (term["estimate"], term["se"]) == pytest.approx((size, error), abs=1e-5)


def test_entry_at_the_start_changes_nothing(late):
    for ask in (
        lambda **more: late.survival_curves("t", "T", "E", group="g", **more),
        lambda **more: late.survival_factors("t", "T", "E", ["x", "g"], **more),
    ):
        first, second = ask(), ask(entry="zero")
        assert second.pop("repeat_of") and first.pop("repeat_of") is None
        assert second.pop("number") == first.pop("number") + 1
        assert json.dumps(first, default=str) == json.dumps(second, default=str)


def test_a_row_that_ends_on_its_first_day_still_counts(late, tmp_path, monkeypatch, capsys):
    """Ten rows, two over at time 0, one that came later: 2 of 9 at the start, then 1 of 7 and 1 of 7."""
    pl.DataFrame(
        {"T": [0, 0, 1, 3, 4, 5, 6, 7, 8, 9], "came": [0, 0, 0, 0, 0, 0, 0, 0, 0, 2]}
        | {"E": ["yes"] * 4 + ["no"] * 6}
    ).write_csv(tmp_path / "zero.csv")
    late.add(tmp_path / "zero.csv", "zero")
    r = late.survival_curves("zero", "T", "E", entry="came", at=3)
    assert r["curves"][0]["at"]["share"] == pytest.approx(7 / 9 * 6 / 7 * 6 / 7)
    monkeypatch.chdir(late.store.path.parent)
    exec(r["code"], {})
    assert "0.571" in capsys.readouterr().out


def test_entry_after_the_end_and_few_rows_at_the_start(late, tmp_path):
    df = (
        late.frame("t")
        .drop("__row", strict=False)
        .with_columns(
            came=pl.when(pl.int_range(pl.len()) < 3).then(pl.col("T")).otherwise("came"),
            older=pl.when(pl.int_range(pl.len()) < 6)
            .then(0.0)
            .otherwise(pl.min_horizontal(15.0, pl.col("T") - 1)),
        )
    )
    add(late, "wrong", df, tmp_path)
    with pytest.raises(PipelineError, match=r"3 rows had already ended .*row 1, 2, 3"):
        late.survival_curves("wrong", "T", "E", entry="came")
    first = df.with_columns(T=pl.when(pl.int_range(pl.len()) == 2).then(2.0).otherwise("T"), E=pl.lit("yes"))
    add(
        late,
        "thin",
        first.with_columns(E=pl.when(pl.int_range(pl.len()) > 200).then(pl.lit("no")).otherwise("E")),
        tmp_path,
    )
    r = late.survival_curves("thin", "T", "E", entry="older")
    found = next(c for c in r["checks"] if c["check"] == "few rows at the start")
    assert "rests on" in found["detail"]
    r = late.survival_curves("thin", "T", "E", entry="older", after=r["curves"][0]["thin"]["before"])
    assert not [c for c in r["checks"] if c["check"] == "few rows at the start"]


def test_printed_code_gives_the_same(late, monkeypatch, capsys):
    monkeypatch.chdir(late.store.path.parent)
    r = late.survival_curves("t", "T", "E", entry="came", after=20)
    exec(r["code"], {})
    assert f"half by {r['curves'][0]['median']}" in capsys.readouterr().out
    r = late.survival_factors("t", "T", "E", ["x"], entry="came")
    space: dict = {}
    exec(r["code"], space)
    assert space["model"].params[0] == pytest.approx(r["terms"][0]["estimate"], abs=1e-4)


# ---- rows already under way


@pytest.fixture(scope="module")
def parts(tmp_path_factory):
    """Parts that wear out: Weibull with shape 3 and scale 10 years, all watched for up to 14 years."""
    folder = tmp_path_factory.mktemp("parts")
    rng = np.random.default_rng(0)
    life, seen = 10 * rng.weibull(3, 4000), rng.uniform(4, 14, 4000)
    df = pl.DataFrame(
        {
            "size": rng.normal(size=4000).round(2),
            "years": np.minimum(life, seen).round(3),
            "failed": np.where(life <= seen, "yes", "no"),
        }
    )
    p = add(lc.create(folder / "p", task="survival"), "t", df, folder)
    p.roles("t", years="target", failed="event")
    p.split("t")
    run = p.train("cox", at=2)
    new = pl.DataFrame({"size": [0.0] * 5, "age": [8.0, 0.0, None, 12.5, -1.0]})
    return add(p, "new", new, folder), run["id"], folder


def read(done):
    return pl.read_csv(done["path"])


def test_the_chance_of_rows_already_under_way(parts):
    p, run, folder = parts
    done = p.predict(run, "new", folder / "a.csv", since="age", ahead=2)
    chance = read(done)["failed_within_2"].to_list()
    assert 0.35 <= chance[0] <= 0.43 and chance[1] < 0.02  # a new one fails within 2 years with 0.8%
    assert chance[2:] == [None] * 3
    said = " ".join(done["notes"])
    assert "nothing is known about 14.5" in said and "2 row(s) have no usable 'age'" in said
    assert done["under_way"] == {"since": "age", "ahead": 2}


def test_a_row_that_starts_now_gets_the_same_answer_as_today(parts):
    p, run, folder = parts
    add(p, "zero", pl.DataFrame({"size": [-1.0, 0.3, 2.0], "age": [0.0] * 3}), folder)
    today = p.predict(run, "zero", folder / "b.csv", output="probability")
    asked = p.predict(run, "zero", folder / "c.csv", output="probability", since="age")
    one, two = (Path(d["path"]).read_text(encoding="utf-8").splitlines() for d in (today, asked))
    assert one[1:] == two[1:] and one[0] == "failed_by_2" and two[0] == "failed_within_2"


def test_what_cannot_be_asked(parts):
    p, run, folder = parts
    for options, message in (
        ({"since": "age", "ahead": 20}, "Nothing is known about 20"),
        ({"since": "years"}, "is what the model learned from"),
        ({"ahead": 2}, "Say in `since`"),
        ({"since": "nothing"}, "nothing"),
        ({"since": "age", "ahead": -1}, "above 0"),
    ):
        with pytest.raises(PipelineError, match=message):
            p.predict(run, "new", folder / "d.csv", **options)


@pytest.mark.parametrize("model", ["cox", "lightgbm", "stack"])
def test_every_door_gives_the_same_chance(parts, model, tmp_path):
    from fastapi.testclient import TestClient

    from lowcodeml.serve import create_app

    p, run, _ = parts
    if model != "cox":
        params = {"n_estimators": 40}
        if model == "stack":
            params = {"models": ["cox", "lightgbm"], "lightgbm.n_estimators": 40}
        run = p.train(model, params=params, at=2)["id"]
    expected = read(p.predict(run, "new", tmp_path / "a.csv", since="age", ahead=3))[
        "failed_within_3"
    ].to_list()
    assert expected[0] > 0.4
    version = p.register(run, f"parts_{model}")
    folder = p.store.path / "models" / f"parts_{model}" / "0001"
    assert version
    with TestClient(create_app(folder, since="age", ahead=3)) as web:
        schema = web.get("/v1/schema").json()
        assert schema["inputs"]["age"] == "number" and schema["under_way"] == {"since": "age", "ahead": 3}
        rows = p.frame("new").select("size", "age").to_dicts()
        got = web.post("/v1/predict", json={"rows": rows}).json()["predictions"]
    assert [r["failed_within_3"] for r in got] == pytest.approx(expected, nan_ok=True)
    lines = tmp_path / "in.jsonl"
    lines.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    at = ["-p", str(p.store.path), "--since", "age", "--ahead", "3", "--model", str(folder)]
    cli.main(["stream", "--in", str(lines), "--out", str(tmp_path / "out.jsonl"), "--once", *at])
    said = [json.loads(line) for line in (tmp_path / "out.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [r["failed_within_3"] for r in said] == pytest.approx(expected, nan_ok=True)


def test_the_export_repeats_it(parts, tmp_path):
    import subprocess
    import sys

    p, run, _ = parts
    done = p.export(run, tmp_path / "out", score_table="new", since="age", ahead=3)
    r = subprocess.run([sys.executable, "run.py"], cwd=done["path"], capture_output=True, text=True)
    assert "identical to the original" in r.stdout, r.stdout + r.stderr
