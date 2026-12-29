"""Time zones, times of day and lengths of time: moments stay exact, and days are the days of the zone."""

import datetime as dt
import itertools
import subprocess
import sys

import numpy as np
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import (
    clean,
    combine,
    data,
    queries,
    related,
    reshape,
    rules,
    sql,
    store_files,
    training,
    versus,
)
from lowcodeml import portable as core
from lowcodeml.actions import run_action

BERLIN = "datetime:Europe/Berlin"


def stored(p, table):
    return store_files.read(data.view_path(p.store, table), exact=True)


@pytest.fixture
def berlin(tmp_path):
    lines = [
        "2024-07-01T22:30:00Z,1",
        "2024-07-01T21:30:00+00:00,2",
        "2024-10-27T00:30:00Z,3",
        "2024-10-27T01:30:00Z,4",
    ]
    (tmp_path / "t.csv").write_text("when,n\n" + "\n".join(lines) + "\n")
    p = lc.create(tmp_path / "p", task="analysis")
    p.add(tmp_path / "t.csv", "t")
    return p


def test_a_file_with_offsets_asks_for_the_zone_and_counts_in_utc_until_then(berlin):
    assert berlin.types("t")["when"] == "datetime" and data.no_zone_yet(berlin.store, "t") == ["when"]
    assert any("not the time zone" in n for n in data.table_meta(berlin.store, "t")["notes"])
    assert berlin.frame("t")["when"].dt.day().to_list() == [1, 1, 27, 27]
    berlin.types("t", when=BERLIN)
    assert data.no_zone_yet(berlin.store, "t") == []


def test_half_past_ten_in_utc_is_the_next_day_in_berlin(berlin):
    berlin.types("t", when=BERLIN)
    assert stored(berlin, "t").schema["when"] == pl.Datetime("us", "Europe/Berlin")
    assert stored(berlin, "t")["when"].dt.epoch("s").to_list()[2:] == [
        1729989000,
        1729992600,
    ]  # an hour apart
    assert [str(d) for d in berlin.frame("t")["when"].dt.date()][:2] == ["2024-07-02", "2024-07-01"]
    found = berlin.query('SELECT CAST("when" AS DATE) AS day, count(*) AS n FROM t GROUP BY 1 ORDER BY 1')
    assert [(str(d), n) for d, n in found.rows()] == [("2024-07-01", 1), ("2024-07-02", 1), ("2024-10-27", 2)]
    berlin.steps(
        "t", [{"op": "derive", "name": "of", "formula": "day(when)"}, {"op": "filter", "formula": "n > 1"}]
    )
    assert berlin.frame("t")["of"].to_list() == [1, 27, 27]
    assert stored(berlin, "t")["when"].dt.epoch("s").to_list()[1:] == [1729989000, 1729992600]


def test_a_result_and_a_file_keep_the_zone(berlin, tmp_path):
    berlin.types("t", when=BERLIN)
    berlin.save_query('SELECT "when", n FROM t WHERE n < 3', "some")
    assert berlin.types("some")["when"] == BERLIN
    assert stored(berlin, "some")["when"].dt.epoch("s")[0] == 1719873000
    data.write_file(berlin.store, "t", tmp_path / "out.parquet")
    assert pl.read_parquet_schema(tmp_path / "out.parquet")["when"] == pl.Datetime("us", "Europe/Berlin")
    berlin.add(tmp_path / "out.parquet", "back")
    assert berlin.types("back")["when"] == BERLIN
    shown = sql.query(berlin.store, 'SELECT "when" FROM t ORDER BY n LIMIT 1')["rows"][0]["when"]
    assert shown.startswith("2024-07-02 00:30") and shown.endswith("+02:00")


def test_times_of_the_clock_are_read_in_the_zone(tmp_path):
    (tmp_path / "t.csv").write_text("when\n2024-07-02 00:30\n2024-10-27 02:30\n")
    p = lc.create(tmp_path / "p", task="analysis")
    p.add(tmp_path / "t.csv", "t")
    assert data.no_zone_yet(p.store, "t") == []
    p.types("t", when=BERLIN)
    assert stored(p, "t")["when"].dt.epoch("s").to_list() == [1719873000, 1729989000]
    (tmp_path / "gap.csv").write_text("when\n2024-03-31 02:30\n2024-04-01 02:30\n")
    p.add(tmp_path / "gap.csv", "gap")
    with pytest.raises(lc.PipelineError, match="skipped the hour of row 1,"):  # the clocks went from 2 to 3
        p.types("gap", when=BERLIN)
    with pytest.raises(lc.PipelineError, match="Unknown type"):
        p.types("t", when="datetime:Europe/Atlantis")


def test_a_frame_calculates_or_keeps_the_exact_types(tmp_path):
    (tmp_path / "t.csv").write_text(
        "price,sent,open\n$1.10,2024-07-01T22:30:00Z,16:30\n$2.25,2024-07-02T08:00:00Z,8:15\n"
    )
    p = lc.create(tmp_path / "p", task="analysis")
    p.add(tmp_path / "t.csv", "t")
    p.types("t", sent=BERLIN, open="time")
    usual, exact = p.frame("t"), p.frame("t", exact=True)
    assert usual["price"].to_list() == [1.1, 2.25] and usual["open"].to_list() == [16.5, 8.25]
    assert usual["sent"].dt.day().to_list() == [2, 2]
    assert exact.schema["sent"] == pl.Datetime("us", "Europe/Berlin") and isinstance(
        exact.schema["price"], pl.Decimal
    )
    assert exact["open"].to_list() == [dt.time(16, 30), dt.time(8, 15)]
    assert exact["sent"].dt.epoch("s")[0] == dt.datetime(2024, 7, 1, 22, 30, tzinfo=dt.UTC).timestamp()


def test_two_zones_match_by_the_moment(tmp_path):
    p = lc.create(tmp_path / "p", task="analysis")
    (tmp_path / "a.csv").write_text("when,a\n2024-07-02T00:30:00+02:00,1\n2024-07-02T01:30:00+02:00,2\n")
    (tmp_path / "b.csv").write_text("at,b\n2024-07-01T18:30:00-04:00,5\n")
    p.add(tmp_path / "a.csv", "a")
    p.add(tmp_path / "b.csv", "b")
    p.types("a", when=BERLIN)
    p.types("b", at="datetime:America/New_York")
    found = sql.query(p.store, 'SELECT a, b FROM a JOIN b ON a."when" = b."at"')
    assert found["rows"] == [{"a": 1, "b": 5}] and any("timezone(" in n for n in found["notes"])


def test_a_time_of_day_and_a_length_of_time(tmp_path):
    (tmp_path / "t.csv").write_text(
        "day,start,took,wait\n2024-07-01,22:30,36:15,90\n2024-07-02,6:05 AM,0:30:36,\n"
    )
    p = lc.create(tmp_path / "p", task="analysis")
    p.add(tmp_path / "t.csv", "t")
    p.types("t", start="time", took="duration_h", wait="duration_min")
    assert stored(p, "t")["start"].to_list() == [dt.time(22, 30), dt.time(6, 5)]
    assert p.frame("t")["start"].to_list() == [22.5, pytest.approx(6 + 5 / 60)]
    assert p.frame("t")["took"].to_list() == [36.25, 0.51] and p.frame("t")["wait"].to_list() == [90, None]
    for asked in ({}, {"sort": "start"}, {"sort": "took"}):  # people read a clock, not 22.5
        shown = [r["start"] for r in data.preview(p.store, "t", **asked)["rows"]]
        assert sorted(shown) == ["06:05:00", "22:30:00"]
    assert p.query("SELECT hour(start) AS h, took FROM t ORDER BY h").rows() == [(6, 0.51), (22, 36.25)]
    p.steps("t", [{"op": "derive", "name": "at", "formula": "with_time(day, start)"}])
    assert p.frame("t")["at"].to_list() == [dt.datetime(2024, 7, 1, 22, 30), dt.datetime(2024, 7, 2, 6, 5)]
    assert stored(p, "t").schema["start"] == pl.Time
    data.write_file(p.store, "t", tmp_path / "out.parquet")
    kept = pl.read_parquet(tmp_path / "out.parquet")
    assert kept["took"].to_list()[0] == dt.timedelta(hours=36, minutes=15) and kept.schema["start"] == pl.Time
    p.add(tmp_path / "out.parquet", "back")
    assert (p.types("back")["start"], p.types("back")["took"]) == ("time", "duration_h")
    assert core.TYPES["duration_h"] == "lengths of time, in hours"


def test_a_forecast_counts_the_days_of_the_zone_and_the_hour_that_comes_twice_once(tmp_path):
    start = dt.datetime(2024, 9, 1, tzinfo=dt.UTC)
    hours = [start + dt.timedelta(hours=h) for h in range(24 * 70)]
    berlin = pl.Series(hours).dt.convert_time_zone("Europe/Berlin").dt.hour().to_list()
    rows = "".join(
        f"{h:%Y-%m-%dT%H:%M:%SZ},{100 + 50 * (8 <= b < 20)}\n" for h, b in zip(hours, berlin, strict=True)
    )
    (tmp_path / "t.csv").write_text("when,load\n" + rows)
    errors = {}
    for kind in ("datetime", BERLIN):
        p = lc.create(tmp_path / f"p{len(errors)}", task="forecasting")
        p.add(tmp_path / "t.csv", "t")
        p.types("t", when=kind)
        p.roles("t", load="target", when="time")
        split = p.split("t", every="hour", horizon=48, folds=5, step=120)
        assert any("an hour comes twice" in w for w in split["warnings"]) == (kind == BERLIN)
        run = p.train("season_average")
        errors[kind] = run["summary"]["mae"]["mean"]
        made = p.forecast(run, tmp_path / "t.csv")
    assert errors[BERLIN] < errors["datetime"]  # the day begins at the same hour in summer and in winter
    assert made.height == 48


def test_a_model_reads_new_rows_in_the_zone(tmp_path):
    start = dt.datetime(2024, 1, 1, tzinfo=dt.UTC)
    hours = [start + dt.timedelta(hours=7 * h) for h in range(900)]
    berlin = pl.Series(hours).dt.convert_time_zone("Europe/Berlin")
    late = berlin.dt.hour().to_list()
    rows = "".join(f"{h:%Y-%m-%dT%H:%M:%SZ},{n}\n" for h, n in zip(hours, late, strict=True))
    (tmp_path / "t.csv").write_text("when,y\n" + rows)
    p = lc.create(tmp_path / "p", task="regression")
    p.add(tmp_path / "t.csv", "t")
    p.types("t", when=BERLIN)
    p.steps("t", [{"op": "derive", "name": "of", "formula": "hour(when)"}])
    p.roles("t", y="target", when="ignore")
    p.split("t")
    for model in ("linear", "lightgbm", "neural_network"):
        run = p.train(model)
        assert run["spec"]["inputs"]["when"] == BERLIN
        with (tmp_path / "new.csv").open("w") as f:
            f.write("when\n2024-07-01T22:30:00Z\n2024-07-02T00:30:00+02:00\n2024-07-02 00:30\n")
        p.predict(run, tmp_path / "new.csv", tmp_path / "out.csv")
        found = pl.read_csv(tmp_path / "out.csv")
        assert found.select(pl.last().n_unique()).item() == 1, model


def test_a_length_of_time_can_be_the_time_until_something_happens(tmp_path):
    rng = np.random.default_rng(1)
    age = rng.integers(20, 80, 250)
    seconds = [int(s) for s in rng.exponential(2e8 / age)]
    pl.DataFrame(
        {
            "age": age,
            "took": [f"{s // 3600}:{s // 60 % 60:02}:{s % 60:02}" for s in seconds],
            "over": rng.random(250) < 0.7,
        }
    ).write_csv(tmp_path / "t.csv")
    p = lc.create(tmp_path / "p", task="survival")
    p.add(tmp_path / "t.csv", "t")
    p.types("t", took="duration_days")
    p.roles("t", took="target", over="event")
    p.split("t", test_size=0)
    run = p.train("cox")
    assert run["summary"]["concordance"]["mean"] > 0.5
    assert p.frame("t")["took"].max() == pytest.approx(max(seconds) / 86400)
    p.predict(run["id"], tmp_path / "t.csv", tmp_path / "out.csv")
    assert pl.read_csv(tmp_path / "out.csv").height == 250


def test_new_rows_from_the_original_tables_match_by_exact_keys_as_by_numbers(tmp_path):
    """FE-19: the same predictions, to the last byte, whether the key is an exact decimal or a number."""
    keys = [f"{i / 4:.2f}" for i in range(60)]
    at = [f"2024-07-{1 + i % 28:02}T{i % 24:02}:30:00+00:00" for i in range(60)]
    pl.DataFrame({"k": keys, "at": at, "x": range(60)}).write_csv(tmp_path / "a.csv")
    pl.DataFrame({"k": keys * 3, "y": np.sin(np.arange(180))}).write_csv(tmp_path / "b.csv")
    made = []
    for kind in ("number", "decimal_2"):
        p = lc.create(tmp_path / kind, task="regression")
        for name in "ab":
            p.add(tmp_path / f"{name}.csv", name)
            p.types(name, k=kind)
        p.types("a", at="datetime:Europe/Berlin")
        p.save_query("SELECT b.k, b.y, a.x, hour(a.at) AS h FROM b JOIN a USING (k)", "both")
        assert p.types("both")["k"] == kind and p.frame("both").filter(pl.col("x") == 0)["h"][0] == 2
        p.roles("both", y="target")
        p.split("both", test_size=0)
        run, out = p.train("ridge"), tmp_path / f"{kind}.csv"
        p.predict(run["id"], {n: tmp_path / f"{n}.csv" for n in "ab"}, out)
        made.append(out.read_bytes())
    assert made[0] == made[1]


def test_two_tables_are_compared_by_the_moment_and_the_clock_and_kept_rows_stay_exact(tmp_path):
    def write(name, rows, late=()):
        pl.DataFrame(
            {
                "id": range(rows),
                "at": [f"2026-03-{1 + i % 28:02d}T10:{i % 60:02d}:00Z" for i in range(rows)],
                "clock": [f"{(i + (i in late)) % 24:02d}:30:00" for i in range(rows)],
                "wait": [i * 1.5 for i in range(rows)],
                "paid": [f"${i}.10" for i in range(rows)],
            }
        ).write_csv(tmp_path / f"{name}.csv")
        p.add(tmp_path / f"{name}.csv", name)

    p = lc.create(tmp_path / "p", task="analysis")
    write("old", 60)
    write("new", 70, late=[3])
    p.types("new", at="datetime:Europe/Berlin", clock="time", wait="duration_min")
    p.types("old", at="datetime:America/New_York", clock="text")
    found = p.compare_tables("new", "old", by=["id"])
    # The same moments in two zones are equal, and so are a time of day and its text.
    assert (found["rows"]["new"], found["rows"]["changed"], found["rows"]["same"]) == (10, 1, 59)
    assert found["rows"]["examples"]["changed"][0]["cells"] == [
        {"column": "clock", "now": "04:30:00", "before": "03:30:00"}
    ]
    about = {c["column"]: c["text"] for c in found["columns"]}
    assert about["clock"] == "It holds times of day now, text before."
    p.keep_differences("new", "old", "new", "fresh", by=["id"])
    assert p.types("fresh") == p.types("new") | {"paid": "decimal_2"}
    p.keep_differences("new", "old", "changed", "moved", by=["id"])
    assert p.frame("moved")["clock"].to_list() == [4.5]
    assert p.types("moved")["at"] == "datetime:Europe/Berlin"


def test_unusual_rows_are_kept_with_their_exact_types(tmp_path):
    rows = 200
    pl.DataFrame(
        {
            "at": [f"2026-03-{1 + i % 28:02d}T10:{i % 60:02d}:00Z" for i in range(rows)],
            "clock": [f"{i % 24:02d}:30:00" for i in range(rows)],
            "wait": [(i * 37 % 50) * 1.5 for i in range(rows)],
            "paid": [f"${i * 13 % 90}.10" for i in range(rows)],
        }
    ).write_csv(tmp_path / "t.csv")
    p = lc.create(tmp_path / "p", task="analysis")
    p.add(tmp_path / "t.csv", "t")
    p.types("t", at="datetime:Europe/Berlin", clock="time", wait="duration_min")
    run = p.find_unusual("t", features=["clock", "wait", "paid"])
    p.save_result(run["id"] if isinstance(run, dict) else run.id, "kept")
    before, after = p.types("t"), p.types("kept")
    assert {c: after[c] for c in ("at", "clock", "wait")} == {c: before[c] for c in ("at", "clock", "wait")}
    assert after["paid"] in ("amount_2", "decimal_2")


def test_the_choices_behind_a_query_know_times_of_day_and_days_of_a_zone(tmp_path):
    (tmp_path / "t.csv").write_text(
        "n,seen,clock\n1,2024-07-01T22:30:00Z,08:15\n2,2024-07-01T12:30:00Z,16:30\n3,2024-07-03T12:30:00Z,\n"
    )
    p = lc.create(tmp_path / "p", task="analysis")
    p.add(tmp_path / "t.csv", "t")
    p.types("t", seen=BERLIN, clock="time")

    def asked(column, how, *values):
        test = {"column": ["t", column], "is": how, "values": list(values)}
        recipe = {"table": "t", "columns": [["t", "n"]], "filters": [test]}
        text = queries.write_query(p.store, recipe)["sql"]
        back = queries.read_query(p.store, text)["recipe"]
        assert queries.write_query(p.store, back)["sql"] == text
        return [r["n"] for r in queries.try_query(p.store, text, recipe)["rows"]]

    assert asked("seen", "is", "2024-07-02") == [1]  # half past midnight in Berlin
    assert asked("clock", "more", "10:00") == [2]
    assert asked("clock", "between", "08:00", "08:15:00") == [1]
    assert asked("clock", "in", "16:30") == [2]
    test = {"column": ["t", "clock"], "is": "is", "values": ["8.5"]}
    said = queries.write_query(p.store, {"table": "t", "columns": [["t", "n"]], "filters": [test]})
    assert said["problem"] == "'8.5' is not a time of day. Write it as 16:30."


@pytest.fixture
def two_clocks(tmp_path):
    """The same three moments, once with their zone and once as somebody read them off a clock."""
    (tmp_path / "a.csv").write_text(
        "id,seen,x\n1,2024-07-01T08:00:00Z,1\n2,2024-07-01T10:00:00Z,2\n3,2024-07-02T08:00:00Z,3\n"
    )
    (tmp_path / "b.csv").write_text(
        "id,seen,z\n1,2024-07-01 10:00:00,1\n2,2024-07-01 12:00:00,2\n3,2024-07-02 10:00:00,3\n"
    )
    p = lc.create(tmp_path / "p", task="analysis")
    p.add(tmp_path / "a.csv", "a")
    p.add(tmp_path / "b.csv", "b")
    p.types("a", seen=BERLIN)
    return p


def test_times_with_and_without_a_zone_are_not_matched_before_somebody_says_the_zone(two_clocks):
    p, asks = two_clocks, "In which zone are the times of seen in b"
    recipes = [
        {"tables": ["b"], "base": "a", "on": [["seen", "seen"]]},
        {"tables": ["a"], "base": "b", "on": [["seen", "seen"]]},
        {
            "tables": ["b"],
            "base": "a",
            "on": [["id", "id"]],
            "repeats": "latest",
            "known_by": "seen",
            "dated": "seen",
        },
        {"tables": ["b"], "base": "a", "on": [["id", "id"]], "repeats": "each", "fill": ["seen"]},
        {"tables": ["a", "b"], "how": "rows"},
    ]
    for recipe in recipes:
        with pytest.raises(lc.PipelineError, match=asks) as error:
            combine.check(p.store, **recipe)
        assert error.value.code == "which_zone"
        assert {k: error.value.details[0][k] for k in ("table", "column", "zone")} == {
            "table": "b",
            "column": "seen",
            "zone": "Europe/Berlin",
        }
    for how in (
        lambda: versus.compare(p.store, "a", "b"),
        lambda: versus.keep(p.store, "a", "b", "new", "n"),
    ):
        with pytest.raises(lc.PipelineError, match=asks):
            how()
    p.types("b", seen=BERLIN)
    assert combine.check(p.store, **recipes[0])["preview"]["rows"][2]["z"] == 3
    assert combine.check(p.store, **recipes[-1])["rows"] == 6
    assert versus.compare(p.store, "a", "b", by=["id"])["rows"]["changed"] == 0


@pytest.mark.parametrize(
    "query",
    [
        "SELECT * FROM a JOIN b ON a.seen = b.seen",
        "SELECT * FROM a JOIN b USING (seen)",
        "SELECT seen FROM a UNION ALL SELECT seen FROM b",
        "SELECT * FROM a WHERE seen IN (SELECT seen FROM b)",
        "SELECT coalesce(a.seen, b.seen) FROM a JOIN b USING (id)",
        "SELECT * FROM a ASOF JOIN b ON a.id = b.id AND a.seen >= b.seen",
        "WITH d AS (SELECT date_trunc('hour', seen) AS h FROM b) SELECT * FROM a JOIN d ON a.seen = d.h",
        "SELECT * FROM a JOIN b USING (id) WHERE a.seen BETWEEN b.seen AND b.seen",
        "SELECT a.seen - b.seen FROM a JOIN b USING (id)",
        "SELECT id, seen FROM a UNION ALL BY NAME SELECT seen FROM b",
        "SELECT a.id FROM a JOIN b ON (a.id, a.seen) = (b.id, b.seen)",
        "SELECT a.id FROM a JOIN b ON {'k': a.seen} = {'k': b.seen}",
        "SELECT id FROM a, (SELECT list(seen) AS l FROM b) WHERE list_contains(l, a.seen)",
        "SELECT * FROM a JOIN b USING (seen), range(2)",
    ],
)
def test_sql_does_not_mix_times_with_and_without_a_zone(two_clocks, query):
    with pytest.raises(lc.PipelineError, match="In which zone are they") as error:
        two_clocks.query(query)
    assert error.value.code == "sql"


def autumn(folder, step="1h"):
    """A row for each hour of the night in which the clocks of Berlin went back, otherwise all the same."""
    hours = pl.datetime_range(pl.datetime(2024, 10, 26, 20), pl.datetime(2024, 10, 27, 6), step, eager=True)
    pl.DataFrame({"at": hours.dt.strftime("%Y-%m-%dT%H:%M:%SZ"), "x": 1}).write_csv(folder / "night.csv")
    p = lc.create(folder / "p", task="regression")
    p.add(folder / "night.csv", "t")
    p.types("t", at="datetime:Europe/Berlin")
    return p


def test_rows_an_hour_apart_are_no_copies_anywhere(tmp_path):
    p = autumn(tmp_path)
    assert "repeated rows" not in {f["kind"] for f in clean.suggest(p.store, "t")["found"]}
    assert related.related_rows(p.store, "t")["copies"] == 0
    [rule] = rules.check_table(p.store, "t", [{"unique": ["at"]}])["rules"]
    assert (rule["rows"], rule["broken"]) == (0, False)
    p.roles("t", at="id")
    assert data.repeated_names(p.store, "t", "at") == {}


def test_a_clock_time_that_came_twice_is_named(tmp_path):
    (tmp_path / "t.csv").write_text(
        "id,at\n1,2024-10-27 01:30:00\n2,2024-10-27 02:30:00\n3,2024-10-27 02:45:00\n"
    )
    p = lc.create(tmp_path / "p", task="analysis")
    p.add(tmp_path / "t.csv", "t")
    done = run_action(p.store, "types", {"table": "t", "types": {"at": "datetime:Europe/Berlin"}})
    assert "2 times lie in the hour that came twice" in done["notes"][0]
    assert data.hour_twice(p.store, "t") == {"at": 2}
    assert "notes" not in run_action(p.store, "types", {"table": "t", "types": {"at": "datetime"}})
    assert data.hour_twice(p.store, "t") == {}


@pytest.fixture
def two_units(tmp_path):
    p = lc.create(tmp_path / "p", task="analysis")
    for name, took in (("h", "duration_h"), ("m", "duration_min")):
        (tmp_path / f"{name}.csv").write_text("id,took\n1,1.5\n2,90\n3,2.25\n")
        p.add(tmp_path / f"{name}.csv", name)
        p.types(name, took=took)
    return p


@pytest.mark.parametrize(
    "query",
    [
        "SELECT h.id FROM h JOIN m ON h.took = m.took",
        "SELECT * FROM h JOIN m USING (took)",
        "SELECT took FROM h UNION ALL SELECT took FROM m",
        "SELECT took FROM h UNION BY NAME SELECT took FROM m",
        "SELECT id FROM h WHERE took IN (SELECT took FROM m)",
        "SELECT h.took + m.took FROM h JOIN m USING (id)",
        "SELECT coalesce(h.took, m.took) FROM h JOIN m USING (id)",
        "WITH x AS (SELECT max(took) AS t FROM h) SELECT * FROM x JOIN m ON x.t > m.took WHERE m.took > 3",
    ],
)
def test_sql_does_not_mix_hours_with_minutes(two_units, query):
    with pytest.raises(lc.PipelineError, match=r"holds .* the same number does not mean the same") as error:
        two_units.query(query)
    assert error.value.code == "sql"


def test_a_unit_that_is_brought_to_the_other_may_be_compared_and_stays_under_another_name(two_units):
    p = two_units
    assert p.query("SELECT h.id FROM h JOIN m ON h.took * 60 = m.took")["id"].to_list() == [1]
    assert p.query("SELECT a.id FROM h a JOIN h b ON a.took = b.took WHERE a.took > 2")["id"].len() == 2
    p.save_query(
        "SELECT id, took AS spent, took * 60 AS minutes, max(took) OVER () AS longest, sqrt(took) AS r FROM h",
        "s",
    )
    kinds = p.types("s")
    assert (kinds["spent"], kinds["longest"], kinds["minutes"]) == ("duration_h", "duration_h", "number")


def test_sql_still_compares_days_texts_and_what_somebody_wrote_out(two_clocks):
    def rows(where, table="a"):
        return two_clocks.query(f"SELECT id FROM {table} WHERE {where} ORDER BY id")["id"].to_list()

    assert rows("seen >= DATE '2024-07-02'") == rows("seen > '2024-07-02'") == [3]
    assert rows("seen > TIMESTAMP '2024-07-01 11:00'") == [2, 3]
    assert rows("seen::DATE = DATE '2024-07-01'") == [1, 2]
    assert rows("id IN (SELECT range FROM range(3))") == [1, 2]
    assert rows("seen < now()", "b") == rows("seen < now()") == [1, 2, 3]
    assert rows("seen IN (SELECT timezone('Europe/Berlin', seen) FROM b)") == [1, 2, 3]
    assert rows("seen::TIMESTAMP IN (SELECT seen FROM b)") == [1, 2, 3]


def test_lengths_of_time_keep_their_unit_on_every_way_to_a_new_table(tmp_path):
    (tmp_path / "a.csv").write_text("id,took,v_1,v_2\n1,1,5,6\n2,2,7,8\n3,3,9,9\n")
    (tmp_path / "b.csv").write_text("id,took\n4,60\n5,120\n")
    p = lc.create(tmp_path / "p", task="analysis")
    for name in "ab":
        p.add(tmp_path / f"{name}.csv", name)
    p.types("a", took="duration_h")
    data.save_copy(p.store, "a", "copy")
    sql.save_query(p.store, "SELECT id, took FROM a WHERE id > 1", "asked")
    sql.save_query(p.store, "SELECT id, took * 60 AS took FROM a", "other")
    reshape.save(p.store, "long", "a", way="rows", families=["v"])
    assert [p.types(t)["took"] for t in ("copy", "asked", "long")] == ["duration_h"] * 3
    assert "duration" not in p.types("other")["took"]
    p.types("b", took="duration_min")
    for recipe in (
        {"tables": ["a", "b"], "how": "rows"},
        {"tables": ["b"], "base": "a", "on": [["took", "took"]]},
    ):
        with pytest.raises(lc.PipelineError, match="the same number does not mean the same"):
            combine.check(p.store, **recipe)
    with pytest.raises(lc.PipelineError, match="the same number does not mean the same"):
        versus.compare(p.store, "a", "b")


def test_an_hour_that_the_clocks_skipped_is_named(tmp_path):
    (tmp_path / "t.csv").write_text("seen\n2024-03-31 01:30:00\n2024-03-31 02:30:00\n")
    p = lc.create(tmp_path / "p", task="analysis")
    p.add(tmp_path / "t.csv", "t")
    with pytest.raises(lc.PipelineError, match="clocks in Europe/Berlin skipped the hour of row 2, when"):
        p.types("t", seen=BERLIN)


@pytest.mark.parametrize("more", ["a.n > 1", "b.n > 1", "a.n + b.n > 2", "a.at > timestamptz '2024-01-01'"])
@pytest.mark.parametrize("price", ["1.5", "a.price"])
def test_a_join_can_have_one_more_condition_beside_exact_values(tmp_path, more, price):
    """DuckDB plans such a condition as a comparison with one side only."""
    lines = ["id,n,price,took,at", "1,1,1.10,5,2024-07-01 10:00:00", "2,2,2.20,6,2024-07-02 10:00:00"]
    (tmp_path / "a.csv").write_text("\n".join(lines) + "\n")
    (tmp_path / "b.csv").write_text("\n".join(lines) + "\n")
    p = lc.create(tmp_path / "p", task="analysis")
    for table in ("a", "b"):
        p.add(tmp_path / f"{table}.csv", table)
    text = f"SELECT a.id, b.id AS other FROM a LEFT JOIN b ON a.id = b.id AND {more} AND b.price <= {price} ORDER BY 1"
    if "timestamptz" not in more:
        plain = p.query(text).rows()
        for kinds in ({"price": "decimal_2"}, {"took": "duration_min"}, {"at": BERLIN}):
            p.types("a", **kinds)
            assert p.query(text).rows() == plain, kinds
    p.types("a", price="decimal_2", took="duration_min", at=BERLIN)
    assert p.query(text).height == 2


def test_a_condition_of_a_join_does_not_mix_times_with_and_without_a_zone(two_clocks):
    for time in ("a.seen > b.seen", "b.z > 1 AND coalesce(b.seen, a.seen) = a.seen"):
        with pytest.raises(core.PipelineError, match="times without a time zone"):
            two_clocks.query(f"SELECT * FROM a LEFT JOIN b ON a.id = b.id AND {time}")


WEEKS = [dt.datetime(2024, 3, 28, tzinfo=dt.UTC), dt.datetime(2024, 10, 24, tzinfo=dt.UTC)]
MINUTE, HOUR, DAY = dt.timedelta(minutes=1), dt.timedelta(hours=1), dt.timedelta(days=1)


def two_tables(folder, start, n=260):
    """Shuffled rows of a few people at every quarter of an hour in the week in which the clocks change, and most of
    them in the hours around it. The moments are read in the zone of Berlin."""
    rng = np.random.default_rng(start.month)
    change = start + 3 * DAY
    p = lc.create(folder / "p", task="regression")
    made = {}
    for name, when, value in (("v", "seen", "x"), ("w", "at", "y")):
        near, far = (
            change + 15 * MINUTE * rng.integers(-16, 24, n),
            start + 15 * MINUTE * rng.integers(0, 672, n),
        )
        at = [a if some else b for a, b, some in zip(near, far, rng.random(n) < 0.6, strict=True)]
        rows = [(int(who), t, i) for i, (who, t) in enumerate(zip(rng.integers(0, 4, n), at, strict=True))]
        made[name] = rows
        pl.DataFrame(
            {
                "who": [r[0] for r in rows],
                when: [f"{t:%Y-%m-%dT%H:%M:%SZ}" for _, t, _ in rows],
                value: range(n),
            }
        ).write_csv(folder / f"{name}.csv")
        p.add(folder / f"{name}.csv", name)
        p.types(name, **{when: BERLIN})
    return p, made


def before(rows, who, now, back=None, delay=None):
    """The rows of somebody that count at a moment, in the order in which they came."""
    ready = [
        r for r in rows if r[0] == who and (r[1] + delay <= now if delay else r[1] < now)
        and (back is None or (now - r[1] < back if delay else now - r[1] <= back))
    ]  # fmt: skip
    return sorted(ready, key=lambda r: r[1:])


@pytest.mark.parametrize("start", WEEKS, ids=["spring", "autumn"])
@pytest.mark.parametrize("again", [True, False], ids=["its own rows", "another table"])
@pytest.mark.parametrize(
    ("back", "delay"), [(None, None), ("2 hours", None), (None, "40 minutes"), ("5 hours", "1 hour")]
)
def test_the_time_before_a_row_is_counted_in_moments_when_the_clocks_change(
    tmp_path, start, again, back, delay
):
    p, made = two_tables(tmp_path, start)
    other, when, value = ("v", "seen", "x") if again else ("w", "at", "y")
    spans = {"2 hours": 2 * HOUR, "5 hours": 5 * HOUR, "40 minutes": 40 * MINUTE, "1 hour": HOUR, None: None}
    wanted = {value: ["last", "first", "highest", "average", "rows_back", "slope"], when: ["days_since"]}
    options = {"known_by": "seen", "dated": when, "measures": wanted, "rows_back": 2}
    p.combine("v", other, on="who", repeats="summary", back=back, delay=delay, save="made", **options)
    found = p.frame("made")
    since = next(c for c in found.columns if c.startswith("days_since"))
    slope = f"slope_{value}"
    for (who, now, _), row in zip(made["v"], found.iter_rows(named=True), strict=True):
        rows = before(made[other], who, now, spans[back], spans[delay])
        values = [r[2] for r in rows]
        assert row[f"last_{value}"] == (values[-1] if rows else None)
        assert row[f"first_{value}"] == (values[0] if rows else None)
        assert row[f"highest_{value}"] == max(values, default=None)
        assert row[f"average_{value}"] == (pytest.approx(np.mean(values)) if rows else None)
        assert row[f"{value}_back_2"] == (values[-2] if len(rows) > 1 else None)
        assert row[since] == (pytest.approx((now - rows[-1][1]) / DAY) if rows else None)
        days = [(r[1] - start) / DAY for r in rows]
        expected = pytest.approx(np.polyfit(days, values, 1)[0], rel=1e-6) if len(set(days)) > 1 else None
        assert row[slope] == expected


@pytest.mark.parametrize("start", WEEKS, ids=["spring", "autumn"])
def test_the_last_and_the_nearest_row_are_found_by_the_moment_when_the_clocks_change(tmp_path, start):
    p, made = two_tables(tmp_path, start)
    p.combine(
        "v", "w", on="who", known_by="seen", dated="at", repeats="latest", delay="20 minutes", save="last"
    )
    p.combine("v", "w", on="who", known_by="seen", dated="at", repeats="nearest", save="near")
    rows = zip(made["v"], p.frame("last").rows(named=True), p.frame("near").rows(named=True), strict=True)
    for (who, now, _), last, near in rows:
        ready = before(made["w"], who, now, delay=20 * MINUTE)
        assert last["y"] == (ready[-1][2] if ready else None)
        assert last["hours_since_w"] == (pytest.approx((now - ready[-1][1]) / HOUR) if ready else None)
        apart = min(abs(now - at) for other, at, _ in made["w"] if other == who)
        assert abs(near["hours_since_w"]) == pytest.approx(apart / HOUR)


def test_days_are_those_of_the_zone_beside_a_date_without_a_time(tmp_path):
    """A sample of 23:30 in Berlin is known on the next day there, in both weeks, although UTC has another day."""
    pl.DataFrame(
        {"who": [1, 1], "at": ["2024-03-30T22:30:00Z", "2024-10-26T21:30:00Z"], "y": [1, 2]}
    ).write_csv(tmp_path / "w.csv")
    days = ["2024-03-30", "2024-03-31", "2024-04-01", "2024-10-26", "2024-10-27", "2024-10-28"]
    pl.DataFrame({"who": [1] * 6, "day": days}).write_csv(tmp_path / "v.csv")
    p = lc.create(tmp_path / "p")
    for name in "vw":
        p.add(tmp_path / f"{name}.csv", name)
    p.types("w", at=BERLIN)
    same = {"on": "who", "known_by": "day", "dated": "at"}
    p.combine("v", "w", repeats="summary", measures={"y": ["last"], "at": ["days_since"]}, save="sum", **same)
    assert p.frame("sum")["last_y"].to_list() == [None, 1, 1, 1, 2, 2]
    assert p.frame("sum")["days_since_last"].to_list() == [None, 1, 2, 210, 1, 2]
    p.combine("v", "w", repeats="latest", delay="1 day", save="later", **same)
    assert p.frame("later")["y"].to_list() == [None, None, 1, 1, 1, 2]
    # 26 hours after 22:30 it is only 23:30 on the next day, because that night has an hour more.
    pl.DataFrame({"who": [1], "at": ["2024-10-26T20:30:00Z"], "y": [3]}).write_csv(tmp_path / "u.csv")
    p.add(tmp_path / "u.csv", "u")
    p.types("u", at=BERLIN)
    p.combine("v", "u", repeats="latest", delay="26 hours", same_day=True, save="soon", **same)
    assert p.frame("soon")["y"].to_list() == [None, None, None, None, 3, 3]


@pytest.mark.parametrize("start", WEEKS, ids=["spring", "autumn"])
def test_new_rows_find_their_earlier_ones_by_the_moment_when_the_clocks_change(tmp_path, start):
    p, made = two_tables(tmp_path, start)
    p.combine(
        "v", "v", on="who", known_by="seen", measures={"x": ["last"], "seen": ["days_since"]}, save="made"
    )
    p.steps("made", [{"op": "derive", "name": "z", "formula": "who * 3 + 1"}])
    p.roles("made", z="target", x="ignore", who="ignore", seen="ignore")
    p.split("made", test_size=0)
    run = p.train("linear")
    p.predict(run, {"v": tmp_path / "v.csv"}, tmp_path / "from_v.csv")
    known = [before(made["v"], who, now) for who, now, _ in made["v"]]
    seen = [now for _, now, _ in made["v"]]
    by_hand = p.frame("made").with_columns(
        pl.Series("number_of_earlier_v", [len(k) for k in known]),
        pl.Series("last_x", [k[-1][2] if k else None for k in known]),
        pl.Series(
            "days_since_last",
            [(now - k[-1][1]) / DAY if k else None for now, k in zip(seen, known, strict=True)],
        ),
    )
    by_hand.drop("z", "__row").write_csv(tmp_path / "by_hand.csv")
    p.predict(run, tmp_path / "by_hand.csv", tmp_path / "from_hand.csv")
    answers = [pl.read_csv(tmp_path / f"from_{f}.csv")[:, -1].to_list() for f in ("v", "hand")]
    assert answers[0] == pytest.approx(answers[1])


@pytest.mark.parametrize(("earlier", "test_size"), [(290, 0.2), (60, 0.2), (140, 0.2), (80, 0)])
def test_rows_set_aside_by_time_come_after_all_others_when_the_clocks_change(tmp_path, earlier, test_size):
    """A cut into parts of the same size would fall into the hour that comes twice."""
    rng, night = np.random.default_rng(earlier), dt.datetime(2024, 10, 27, tzinfo=dt.UTC)
    minutes = [
        *rng.integers(-6000, 0, earlier),
        *rng.integers(0, 120, 60),
        *rng.integers(120, 9000, 340 - earlier),
    ]
    at = [night + int(m) * MINUTE for m in rng.permutation(minutes)]
    x = rng.random(400)
    pl.DataFrame({"at": [f"{t:%Y-%m-%dT%H:%M:%SZ}" for t in at], "x": x, "y": x + rng.random(400)}).write_csv(
        tmp_path / "t.csv"
    )
    p = lc.create(tmp_path / "p", task="regression")
    p.add(tmp_path / "t.csv", "t")
    p.types("t", at=BERLIN)
    p.roles("t", y="target", at="time")
    split = p.split("t", test_size=test_size, folds=3)
    assert split["settings"]["zone"] == "Europe/Berlin"
    home = p.store.path / "splits" / split["id"]
    dev = store_files.read(home / "dev", exact=True)
    parts = [dev.filter(pl.col(core.FOLD) == f)["at"] for f in range(4)]
    parts += [store_files.read(home / "test", exact=True)["at"]] if test_size else []
    assert all(a.max() < b.min() for a, b in itertools.pairwise(parts))
    shown = pl.Series("at", at).dt.convert_time_zone("Europe/Berlin").dt.replace_time_zone(None)
    without = {k: v for k, v in split["settings"].items() if k != "zone"}
    clock = core.assign_folds(pl.DataFrame({"at": shown, "y": x}), without, "y")
    in_turn = np.where(clock == core.TEST, 9, clock)[np.argsort(at)]
    assert (np.diff(in_turn) < 0).any()  # what the clocks showed would have mixed them
    # The rows to learn from are split again in the same way, and an exported run finds the same parts.
    spec = {"split": split["settings"], "seed": 1, "model": "lightgbm", "task": "regression", "target": "y"}
    for learn, check in core.inner_folds(core.widened(dev), spec, None, 3):
        assert dev.filter(pl.Series(learn))["at"].max() < dev.filter(pl.Series(check))["at"].min()
    if earlier == 290:
        p.export(p.train("linear"), tmp_path / "out")
        script = next((tmp_path / "out").rglob("run.py"))
        done = subprocess.run(
            [sys.executable, script.name], cwd=script.parent, capture_output=True, text=True
        )
        assert done.returncode == 0, done.stdout + done.stderr


def test_a_split_by_a_zone_without_such_an_hour_is_the_usual_one(tmp_path):
    p, made = {}, []
    lines = [f"2024-07-{1 + i % 28:02}T{i % 24:02}:30:00Z,{i % 7}" for i in range(200)]
    (tmp_path / "t.csv").write_text("at,y\n" + "\n".join(lines) + "\n")
    for kind in ("datetime", BERLIN):
        p = lc.create(tmp_path / str(len(made)), task="regression")
        p.add(tmp_path / "t.csv", "t")
        p.types("t", at=kind)
        p.roles("t", y="target", at="time")
        split = p.split("t")
        assert "zone" not in split["settings"]
        made.append(store_files.read(p.store.path / "splits" / split["id"] / "dev")[core.FOLD].to_list())
    assert made[0] == made[1]


def test_a_forecast_in_a_zone_can_be_set_aside_again(tmp_path):
    start = dt.datetime(2024, 10, 1, tzinfo=dt.UTC)
    lines = [f"{start + h * HOUR:%Y-%m-%dT%H:%M:%SZ},{h % 24}" for h in range(24 * 40)]
    (tmp_path / "t.csv").write_text("at,y\n" + "\n".join(lines) + "\n")
    p = lc.create(tmp_path / "p", task="forecasting")
    p.add(tmp_path / "t.csv", "t")
    p.types("t", at=BERLIN)
    p.roles("t", y="target", at="time")
    split = p.split("t", every="hour", horizon=24, folds=3)
    again = training.make_split(p.store, "t", **training.split_options(split))
    assert again["settings"] == split["settings"] and again["settings"]["zone"] == "Europe/Berlin"
