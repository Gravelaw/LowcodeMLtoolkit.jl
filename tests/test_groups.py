"""One table summarized: every kind of grouping against values worked out by hand, and against plain SQL."""

import datetime as dt
import re

import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import PipelineError, actions, alone, combine, data, grouping, pipelines, sql, try_summary
from lowcodeml.cli import main
from lowcodeml.project import ACTOR

LOG = {
    "machine": ["a", "a", "a", "b", "b", None, "a", "b"],
    "time": [
        "2025-03-01 08:00:00",
        "2025-03-01 08:59:59",
        "2025-03-01 09:00:00",
        "2025-03-01 08:10:00",
        "2025-03-01 11:30:00",
        "2025-03-01 08:20:00",
        "2025-03-01 08:30:00",
        "2025-03-01 11:45:00",
    ],
    "temperature": [20.0, 39.9, 40.0, 19.5, 60.0, 30.0, None, 45.0],
    "speed": [10.0, 30.0, 50.0, 7.0, 9.0, 1.0, 20.0, 5.0],
    "state": ["on", "off", "on", "on", "off", "on", "off", "off"],
}


def project(tmp_path, **tables):
    p = lc.create(tmp_path / "p")
    for name, columns in tables.items():
        pl.DataFrame(columns).write_csv(tmp_path / f"{name}.csv")
        p.add(tmp_path / f"{name}.csv")
    return p


@pytest.fixture
def log(tmp_path):
    return project(tmp_path, log=LOG)


def rows(found, *columns):
    return [tuple(r[c] for c in columns) for r in found["preview"]["rows"]]


def test_each_value_with_blanks_as_a_group_of_their_own(log):
    found = log.group_by("log", "machine", measures={"speed": ["average", "total"]})
    assert found["preview"]["columns"] == ["machine", "rows", "average_speed", "total_speed"]
    assert rows(found, *found["preview"]["columns"]) == [
        ("a", 4, 27.5, 110),
        ("b", 3, 7, 21),
        (None, 1, 1, 1),
    ]
    assert found["sentence"] == "8 rows of log become 3, one for each machine."
    assert "1 row of log has no machine. It forms a group of its own." in found["warnings"]
    without = log.group_by("log", {"machine": {"blanks": False}}, measures={"speed": ["total"]})
    assert rows(without, "machine", "rows") == [("a", 4), ("b", 3)]
    assert "1 row of log has no machine. It is left out." in without["warnings"]


def test_values_put_together(log):
    found = log.group_by("log", {"state": {"together": {"not on": ["off", "gone"]}}}, measures={})
    assert rows(found, "state", "rows") == [("not on", 4), ("on", 4)]
    assert any("state has no “gone” any more" in w for w in found["warnings"])
    with pytest.raises(PipelineError, match="in two groups"):
        log.group_by("log", {"state": {"together": {"x": ["on"], "y": ["on"]}}})


def test_own_limits_and_a_value_on_a_limit(log):
    """20.0 and 40.0 and 60.0 stand on a limit: each belongs to the range that begins there."""
    found = log.group_by("log", {"temperature": [40, 20, 60]}, measures={"speed": ["total"]})
    assert rows(found, "temperature", "rows", "total_speed") == [
        ("under 20", 1, 7),
        ("20 to under 40", 3, 41),
        ("40 to under 60", 2, 55),
        ("60 or more", 1, 9),
        (None, 1, 20),
    ]
    assert any("outside your limits" in w and "1 row in “under 20”" in w for w in found["warnings"])
    assert found["groups"]["by"][0]["says"] == "A value of exactly 20 belongs to 20 to under 40."
    assert found["groups"]["fewest"][0] == {"group": "under 20", "rows": 1}


def test_ranges_of_one_width_with_decimals(tmp_path):
    """0.3 divided by 0.1 is a little less than 3 for a computer, and still belongs to 0.3 to under 0.4."""
    p = project(tmp_path, t={"x": [0.1, 0.2, 0.3, 0.6, 0.7, 0.65, -0.05]})
    found = p.group_by("t", {"x": "width 0.1"}, measures={})
    assert rows(found, "x", "rows") == [
        ("-0.1 to under 0", 1),
        ("0.1 to under 0.2", 1),
        ("0.2 to under 0.3", 1),
        ("0.3 to under 0.4", 1),
        ("0.6 to under 0.7", 2),
        ("0.7 to under 0.8", 1),
    ]
    full = p.group_by("t", {"x": {"size": 0.1, "empty": True}}, measures={})
    assert rows(full, "x", "rows")[1] == ("0 to under 0.1", 0)
    assert full["rows"] == 9
    with pytest.raises(PipelineError, match="At most 200"):
        p.group_by("t", {"x": "width 0.0001"})


def test_ranges_with_the_same_number_of_rows_keep_their_limits(tmp_path):
    p = project(tmp_path, t={"x": [1, 2, 3, 4, 5, 6, 7, 8]})
    found = p.group_by("t", {"x": "equal 4"}, "q", measures={})
    assert found["rows"] == 4
    assert log_of(p, "q")["by"][0]["limits"] == [3, 5, 7]
    assert kept_in(p, "q") == [("under 3", 2), ("3 to under 5", 2), ("5 to under 7", 2), ("7 or more", 2)]
    pl.DataFrame({"x": [1, 1, 1, 6, 100]}).write_csv(tmp_path / "t.csv")
    p.add(tmp_path / "t.csv")
    combine.save(p.store, "q", **{k: v for k, v in combine.saved(p.store, "q").items() if k != "named"})
    assert kept_in(p, "q") == [("under 3", 3), ("5 to under 7", 1), ("7 or more", 1)]
    # Many equal values can't be cut apart.
    pl.DataFrame({"x": [1, 1, 1, 1, 1, 2, 3, 4]}).write_csv(tmp_path / "s.csv")
    p.add(tmp_path / "s.csv")
    few = p.group_by("s", {"x": "equal 4"}, measures={})
    assert (
        rows(few, "x", "rows") == [("under 2", 5), ("2 to under 3", 1), ("3 or more", 2)] or few["rows"] < 4
    )
    assert any("because many rows share a value" in w for w in few["warnings"])


def kept_in(p, name):
    return p.frame(name).drop("__row").rows() if "__row" in p.frame(name).columns else p.frame(name).rows()


def log_of(p, name):
    return data.table_meta(p.store, name)["options"]["combine"]


def test_steps_of_time_with_first_and_last(log):
    found = log.group_by(
        "log", {"machine": "each", "time": "hour"}, measures={"speed": ["first", "last", "average"]}
    )
    assert found["preview"]["columns"] == [
        "machine",
        "time",
        "rows",
        "first_speed",
        "last_speed",
        "average_speed",
    ]
    eight = [r for r in found["preview"]["rows"] if r["machine"] == "a"]
    assert [(r["rows"], r["first_speed"], r["last_speed"], r["average_speed"]) for r in eight] == [
        (3, 10, 30, 20),
        (1, 50, 50, 50),
    ]
    assert [str(r["time"])[11:16] for r in eight] == ["08:00", "09:00"]
    assert found["sentence"] == "8 rows of log become 5, one for each machine and hour."
    assert any("1 of 4 steps of time have no rows" in w for w in found["warnings"])


def test_empty_steps_are_blank_and_not_zero(log):
    """Between 8:00 and 11:00 there are four hours: three groups of machines have twelve rows together."""
    by = {"machine": "each", "time": {"unit": "hour", "empty": True}}
    found = log.group_by("log", by, measures={"speed": ["total"]})
    assert found["rows"] == 12
    b = [(r["rows"], r["total_speed"]) for r in found["preview"]["rows"] if r["machine"] == "b"]
    assert b == [(1, 7), (0, None), (0, None), (2, 14)]


def test_categories_that_no_row_has(log):
    """What a dictionary lists beside the rows gets a row of its own when it is asked for, and only then."""
    log.names("log", machine={"kind": "labels", "expected": {"spare": {}}})
    for empty, there in ((False, 3), (True, 4)):
        found = log.group_by("log", {"machine": {"empty": empty}}, measures={"speed": ["total"]})
        rows = {r["machine"]: (r["rows"], r["total_speed"]) for r in found["preview"]["rows"]}
        assert len(rows) == found["rows"] == there
        assert rows.get("spare") == ((0, None) if empty else None)


def test_quarter_hours_weeks_months_and_parts_of_the_day(tmp_path):
    days = [
        "2024-12-29 10:07",
        "2024-12-30 23:59",
        "2025-01-05 00:00",
        "2025-01-06 00:14",
        "2025-04-01 10:15",
    ]
    p = project(tmp_path, t={"at": [f"{d}:00" for d in days], "x": [1, 2, 3, 4, 5]})

    def of(how):
        return [
            (re.sub(r"(?<=\d)T", " ", str(a)[:16]), n)
            for a, n in rows(p.group_by("t", {"at": how}, measures={}), next(iter(name(how))), "rows")
        ]

    def name(how):
        return {"weekday": ["weekday_of_at"], "hour of the day": ["hour_of_at"]}.get(how, ["at"])

    assert [a[11:] for a, _ in of("15 minutes")] == ["10:00", "23:45", "00:00", "00:00", "10:15"]
    assert of("week") == [("2024-12-23", 1), ("2024-12-30", 2), ("2025-01-06", 1), ("2025-03-31", 1)]
    sunday = p.group_by("t", {"at": {"unit": "week", "week": "sunday"}}, measures={})
    assert [(str(a), n) for a, n in rows(sunday, "at", "rows")] == [
        ("2024-12-29", 2),
        ("2025-01-05", 2),
        ("2025-03-30", 1),
    ]
    assert of("month") == [("2024-12-01", 2), ("2025-01-01", 2), ("2025-04-01", 1)]
    assert of("quarter") == [("2024-10-01", 2), ("2025-01-01", 2), ("2025-04-01", 1)]
    assert of("year") == [("2024-01-01", 2), ("2025-01-01", 3)]
    assert of("weekday") == [("Monday", 2), ("Tuesday", 1), ("Sunday", 2)]
    assert of("hour of the day") == [("0", 2), ("10", 2), ("23", 1)]
    with pytest.raises(PipelineError, match="don't fill an hour"):
        p.group_by("t", {"at": "7 minutes"})


@pytest.fixture
def clocks(tmp_path):
    """The night in which the clocks go back in Berlin: 2:00 to 3:00 comes twice. And one in which 2:00 is left out."""
    p = lc.create(tmp_path / "z")
    utc = [
        "2025-10-25T23:30",
        "2025-10-26T00:20",
        "2025-10-26T01:20",
        "2025-10-26T02:10",
        "2025-03-30T00:30",
        "2025-03-30T01:30",
    ]
    moments = pl.Series("at", utc).str.to_datetime(time_zone="UTC").dt.convert_time_zone("Europe/Berlin")
    pl.DataFrame({"at": moments, "x": [1, 2, 3, 4, 5, 6]}).write_parquet(tmp_path / "t.parquet")
    p.add(tmp_path / "t.parquet")
    return p


def test_the_hour_that_comes_twice_stays_two_hours(clocks):
    p = clocks
    assert data.table_types(p.store, "t")["at"] == "datetime:Europe/Berlin"
    p.group_by("t", {"at": "hour"}, "hours", measures={"x": ["total"]})
    kept = p.frame("hours", exact=True)
    assert kept.schema["at"].time_zone == "Europe/Berlin"
    said = [(a.strftime("%d %H %z"), x) for a, x in kept.select("at", "total_x").rows()]
    assert said == [
        ("30 01 +0100", 5),
        ("30 03 +0200", 6),
        ("26 01 +0200", 1),
        ("26 02 +0200", 2),
        ("26 02 +0100", 3),
        ("26 03 +0100", 4),
    ]
    days = p.group_by("t", {"at": "day"}, measures={"x": ["total"]})
    assert [(str(a), x) for a, x in rows(days, "at", "total_x")] == [("2025-03-30", 11), ("2025-10-26", 10)]
    assert "Europe/Berlin" in days["groups"]["by"][0]["says"]
    six = p.group_by("t", {"at": "6 hours"}, measures={"x": ["total"]})
    assert [x for (x,) in rows(six, "total_x")] == [11, 10]


def test_two_groupings_give_the_same_as_sql(log):
    log.group_by("log", {"machine": "each", "time": "hour", "temperature": [20, 40]}, "s",
              measures={"speed": ["average", "median"], "state": ["different"]})  # fmt: skip
    text = """SELECT machine, date_trunc('hour', time) AS t, CASE WHEN temperature IS NULL THEN NULL WHEN temperature < 20
        THEN 'under 20' WHEN temperature < 40 THEN '20 to under 40' ELSE '40 or more' END AS r, count(*) AS n, avg(speed) AS a,
        median(speed) AS m, count(DISTINCT state) AS d FROM log GROUP BY ALL"""
    sql.save_query(log.store, text, "q")
    ours, theirs = (sorted(str(r[1:]) for r in log.frame(t).rows()) for t in "sq")
    assert len(ours) == 6
    assert ours == theirs


def test_what_is_suggested_and_what_is_refused(log):
    found = log.group_by("log", ["machine", "time", "temperature"])
    assert [k["way"] for k in found["recipe"]["by"]] == ["each", "every", "each"]
    assert found["recipe"]["measures"]["speed"] == ["average"]
    assert "temperature" not in found["recipe"]["measures"]
    assert any("nearly one per row" in w for w in found["warnings"]) is (found["rows"] > 20)
    assert not log.group_by("log")["ready"]
    for by, said in (
        ({"machine": "hour"}, "machine holds texts, so it can't be grouped by every"),
        ({"gone": None}, "no column named 'gone'"),
        (
            {"machine": "each", "time": {"way": "every", "size": 3}},
            "Unknown setting for time with every: size",
        ),
    ):
        with pytest.raises(PipelineError, match=said):
            log.group_by("log", by)
    with pytest.raises(PipelineError, match="by is for"):
        combine.check(log.store, base="log", tables=["log"], by=[{"column": "machine"}])


def test_a_new_name_an_update_and_new_ranges(log, tmp_path):
    log.group_by("log", {"temperature": "width 20", "machine": "each"}, "s", measures={"speed": ["average"]},
              own={"swing": "max(speed) - min(speed)"}, equations={"double": "average_speed * 2"})  # fmt: skip
    order = log.store.table_entry("s")["codes"]["temperature"]["order"]
    assert order == [
        "under 0",
        "0 to under 20",
        "20 to under 40",
        "40 to under 60",
        "60 to under 80",
        "80 or more",
    ]
    log.steps("log", [{"op": "rename", "names": {"speed": "pace", "temperature": "heat"}}])
    now = combine.saved(log.store, "s")
    assert now["by"][0]["column"] == "heat"
    assert now["measures"] == {"pace": ["average"]}
    assert "pace" in now["own"][0]["sql"]
    more = pl.DataFrame(LOG).with_columns(pl.col("temperature") + 100)
    more.write_csv(tmp_path / "log.csv")
    log.add(tmp_path / "log.csv")
    combine.save(log.store, "s", **{k: v for k, v in combine.saved(log.store, "s").items() if k != "named"})
    entry = log.store.table_entry("s")
    order = next(e for c, e in entry["codes"].items())["order"]
    assert order.index("60 to under 80") < order.index("100 to under 120") < order.index("160 to under 180")
    kept = log.frame("s").drop_nulls("double")
    assert (kept["double"] == kept["average_pace"] * 2).all() and kept.height == log.frame("s").height


def test_the_same_summary_for_a_new_table(log, tmp_path):
    log.group_by("log", {"temperature": [40], "machine": "each"}, "s", measures={"speed": ["average"]})
    pl.DataFrame(LOG).head(3).write_csv(tmp_path / "new.csv")
    log.add(tmp_path / "new.csv")
    found = log.group_by("new", like="s")
    assert rows(found, "temperature", "machine", "average_speed") == [
        ("under 40", "a", 20),
        ("40 or more", "a", 50),
    ]


def test_words_are_read():
    read = grouping.written
    assert read("machine") == [{"column": "machine"}]
    assert read({"time": ["2 weeks", "weekday"]}) == [
        {"column": "time", "way": "every", "number": 2, "unit": "week"},
        {"column": "time", "way": "weekday"},
    ]
    assert read({"x": "18, 40"})[0]["limits"] == [18, 40]
    with pytest.raises(PipelineError, match="says no way"):
        read({"x": "somehow"})


def test_an_own_summary_is_tried_on_groups(log):
    by = {"machine": "each", "time": "hour"}
    found = log.try_summary("log", None, "max(speed) - min(speed)", by=by, groups=9)
    assert found["kind"] == "number"
    assert [(g["count"], g["value"]) for g in found["groups"] if g["who"].startswith("a")] == [
        (1, 0),
        (3, 20),
    ]
    assert any(g["who"].startswith("(blank)") for g in found["groups"])
    assert found["columns"] == ["time", "speed"]
    with pytest.raises(PipelineError, match="what one row stands for"):
        with_none = {"how": "groups", "base": "log"}
        try_summary.check(log.store, "max(speed)", groups=2, **with_none)
    with pytest.raises(PipelineError, match="matches no other rows"):
        alone.rows(log.store, **{"how": "groups", "base": "log", "by": [{"column": "machine"}]})


def shops(first, last):
    n = last - first
    return pl.DataFrame({"visit": range(first, last), "shop": [i % 60 for i in range(first, last)],
                         "paid": [float(i % 7 + i % 60) for i in range(first, last)], "seen": [i % 3 for i in range(n)]})  # fmt: skip


def test_test_rows_stay_out_of_a_summary(tmp_path):
    p = lc.create(tmp_path / "p", task="regression")
    shops(0, 900).write_csv(tmp_path / "visits.csv")
    p.add(tmp_path / "visits.csv")
    p.group_by("visits", "shop", "before", measures={"paid": ["average"]})
    p.roles("visits", paid="target", visit="id")
    split = p.split("visits")
    p.group_by("visits", "shop", "after", measures={"paid": ["average"]})
    assert p.frame("after")["rows"].sum() == split["rows"]["dev"]
    assert "locked in visits can be among them" in data.scoped_file(p.store, "before")[2]["note"]


def test_a_model_of_a_summary_says_why_it_takes_no_original_tables(tmp_path):
    p = lc.create(tmp_path / "p", task="regression")
    shops(0, 900).write_csv(tmp_path / "visits.csv")
    p.add(tmp_path / "visits.csv")
    p.group_by("visits", {"shop": "each"}, "s", measures={"paid": ["average"], "seen": ["average"]})
    p.roles("s", average_paid="target", shop="id")
    p.split("s")
    run = p.train("linear")
    assert not run["originals"]["ready"]
    assert "Summarize the new rows of visits the same way" in run["originals"]["why"]


def test_a_pipeline_makes_a_summary_again(tmp_path):
    p = lc.create(tmp_path / "p")
    shops(0, 300).write_csv(tmp_path / "visits.csv")
    p.add(tmp_path / "visits.csv")
    p.group_by("visits", {"shop": "width 20"}, "s", measures={"paid": ["average"]})
    assert "Summarize visits as s" in pipelines.in_words(p.store, "s")
    p.keep_updated("s")
    shops(0, 600).write_csv(tmp_path / "visits.csv")
    p.add(tmp_path / "visits.csv")
    p.pipeline("s").refresh()
    assert p.frame("s")["rows"].to_list() == [200, 200, 200]


def test_an_assistant_hears_only_of_groups_with_enough_people(tmp_path):
    """Machine z has 2 rows, and one row lies between 52 and 53. Neither may be told, nor that there is such a group."""
    p = lc.create(tmp_path / "p")
    n = 400
    pl.DataFrame({"machine": ["z" if i < 2 else "ab"[i % 2] for i in range(n)],
                  "heat": [52.5 if i == 7 else float(i % 50) for i in range(n)], "at": range(n)}).write_csv(tmp_path / "t.csv")  # fmt: skip
    p.add(tmp_path / "t.csv")

    def ask(by):
        actor = ACTOR.set("an assistant")
        try:
            return p.group_by("t", by, measures={"heat": ["average"]})
        finally:
            ACTOR.reset(actor)

    found = ask("machine")
    assert found["rows"] == 2 == found["groups"]["groups"]
    assert found["groups"].keys() == {"by", "groups"}
    assert "become 3" not in found["sentence"]
    [narrow, wide] = [ask({"heat": limits}) for limits in ([25, 52, 53], [25, 60, 61])]
    assert (narrow["rows"], narrow["warnings"]) == (
        wide["rows"],
        [w.replace("53", "61") for w in narrow["warnings"]],
    )
    with pytest.raises(PipelineError, match="Take fewer ranges"):
        ask({"at": "equal 100"})
    assert p.group_by("t", "machine")["rows"] == 3


def test_the_command_line(log, capsys, monkeypatch):
    monkeypatch.chdir(log.store.path)
    assert (
        main(
            ["group-by", "log", "machine", "time=hour", "--measure", "speed=average", "--keep-empty", "time"]
        )
        == 0
    )
    said = capsys.readouterr().out
    assert "8 rows of log become 12, one for each machine and hour." in said
    assert "Smallest groups:" in said
    assert (
        main(
            ["group-by", "log", "temperature=20,40", "--own", "swing=max(speed) - min(speed)", "--save", "s"]
        )
        == 0
    )
    assert log.frame("s").height == 4
    assert main(["group-by", "log", "--like", "s", "--save", "again"]) == 0
    assert main(["group-by", "log", "machine", "--keep-empty", "time"]) == 2


# -- a step of time matched to other rows by time


@pytest.fixture
def hours(tmp_path):
    """A log with a value every ten minutes, its hourly averages, and rows that ask at 09:30."""
    p = lc.create(tmp_path / "hours")
    times = [dt.datetime(2025, 3, 1, 6) + dt.timedelta(minutes=10 * i) for i in range(36)]
    pl.DataFrame({"machine": ["a"] * 36, "time": times, "heat": [float(i) for i in range(36)]}).write_parquet(
        tmp_path / "log.parquet"
    )
    asked = [dt.datetime(2025, 3, 1, 9, 30), dt.datetime(2025, 3, 1, 10), dt.datetime(2025, 3, 1, 6, 59)]
    pl.DataFrame({"machine": ["a"] * 3, "at": asked, "nr": [1, 2, 3]}).write_parquet(
        tmp_path / "asked.parquet"
    )
    p.add(tmp_path / "log.parquet")
    p.add(tmp_path / "asked.parquet")
    p.group_by("log", {"machine": "each", "time": "hour"}, measures={"heat": ["average"]}, save="hourly")
    return p


def _match(p, other="hourly", repeats="latest", save="out", dated="time", **more):
    on = [["machine", "machine"]]
    return p.combine("asked", other, on=on, repeats=repeats, known_by="at", dated=dated, save=save, **more)


def _got(p, column="average_heat", name="out"):
    return dict(p.frame(name).select("nr", column).rows())


def test_a_row_gets_only_the_hours_that_have_ended(hours, tmp_path):
    """At 09:30 the average of 08:00 to 09:00 is known. The one of 09:00 holds half an hour of the future."""
    found = _match(hours, save=None)
    _match(hours)
    assert _got(hours) == {1: 14.5, 2: 20.5, 3: None}
    assert _got(hours, "hours_since_hourly") == {1: 0.5, 2: 0, 3: None}
    assert any(
        "time names the start of an hour" in w and "09:00 counts from 10:00" in w for w in found["warnings"]
    )
    for back, first in ((None, 3), ("1 hour", 1)):
        _match(hours, repeats="summary", save="before", measures={"average_heat": ["highest"]}, back=back)
        assert _got(hours, "highest_average_heat", "before") == {1: 14.5, 2: 20.5, 3: None}
        assert _got(hours, "number_of_hourly", "before") == {1: first, 2: 4 if back is None else 1, 3: 0}
    # A figure that needs the pairs of rows takes another query.
    _match(hours, repeats="summary", save="pairs", measures={"average_heat": ["most_common"]}, back="1 hour")
    assert _got(hours, "most_common_average_heat", "pairs") == {1: 14.5, 2: 20.5, 3: None}
    _match(hours, delay="30 minutes", save="late")
    assert _got(hours, name="late") == {1: 14.5, 2: 14.5, 3: None}

    # Whatever happens from 09:30 on, the row of 09:30 stays the same, also after an update of everything.
    was = {n: hours.frame(n).filter(pl.col("nr") == 1) for n in ("out", "before", "pairs", "late")}
    for name in was:
        hours.keep_updated(name)
    later = pl.read_parquet(tmp_path / "log.parquet").with_columns(
        pl.when(pl.col("time") >= dt.datetime(2025, 3, 1, 9, 30)).then(999.0).otherwise("heat").alias("heat")
    )
    later.write_parquet(tmp_path / "log.parquet")
    hours.add(tmp_path / "log.parquet")
    for name, before in was.items():
        hours.pipeline(name).refresh()
        assert hours.frame(name).filter(pl.col("nr") == 1).equals(before)
    assert _got(hours)[2] != 20.5


def test_the_nearest_hour_is_the_one_that_ended_nearest(hours):
    _match(hours, repeats="nearest")
    assert _got(hours) == {1: 14.5, 2: 20.5, 3: 2.5}


@pytest.mark.parametrize("clock", [["00:00"], ["00:00", "05:00", "21:40"]])
@pytest.mark.parametrize(
    "step, named, since",  # the step that is found for each row, and how long ago it ended
    [
        ("day", ["2025-03-09"] * 3, [0, 0, 0]),
        ("week", ["2025-03-03"] * 3, [0, 0, 0]),
        ("24 hours", ["2025-03-09", "2025-03-09", "2025-03-10"], [0, 5, -7 / 3]),
        ("hour", ["2025-03-09T23", "2025-03-10T04", "2025-03-10T21"], [0, 0, -1 / 3]),
    ],
)
def test_the_nearest_day_is_one_that_has_ended(tmp_path, step, named, since, clock):
    """Also where all rows are of 00:00: the average of 10 March is known on 11 March."""
    p = lc.create(tmp_path / "days")
    start, n = dt.datetime(2025, 2, 1), len(clock)
    log = [{"time": start + dt.timedelta(hours=i), "heat": i} for i in range(24 * 60)]
    pl.DataFrame(log).write_parquet(tmp_path / "log.parquet")
    asked = [{"at": dt.datetime.fromisoformat(f"2025-03-10T{c}"), "nr": i} for i, c in enumerate(clock)]
    pl.DataFrame(asked).write_parquet(tmp_path / "asked.parquet")
    p.add(tmp_path / "log.parquet")
    p.add(tmp_path / "asked.parquet")
    p.group_by("log", {"time": step}, measures={"heat": ["lowest"]}, save="steps")

    def near(other):
        how = {"on": [], "repeats": "nearest", "known_by": "at", "dated": "time"}
        said = " ".join(p.combine("asked", other, **how, save=None)["warnings"])
        p.combine("asked", other, **how, save="out")
        got = p.frame("out").sort("nr")
        age = next(c for c in got.columns if "_since_" in c)
        return got["lowest_heat"].to_list(), got[age].to_list(), "after their own time" in said

    found, ages, said = near("steps")
    hours = [(dt.datetime.fromisoformat(d) - start).total_seconds() / 3600 for d in named]
    assert found == hours[:n]
    assert ages == pytest.approx(since[:n])
    assert said == (min(since[:n]) < 0)
    if step == "day":  # nothing else is there, so the row gets the day that is not over, and the page says so
        p.save_query("SELECT * FROM steps WHERE time >= DATE '2025-03-10'", "later")
        assert near("later") == ([hours[0] + 24] * n, [-1] * n, True)


def test_a_step_is_known_by_every_name_it_gets(hours):
    """Renamed, copied, taken over by a query, and after the table that made it is gone."""
    hours.steps("hourly", [{"op": "rename", "names": {"time": "hour"}}])
    hours.save_copy("hourly", "copy")
    hours.save_query("SELECT machine, hour AS h, average_heat FROM hourly WHERE average_heat > 0", "typed")
    assert not hours.group_by("log", {"machine": "each"})["warnings"]
    for gone in (False, True):
        if gone:
            actions.remove_table(hours.store, "hourly")
        for other, dated in (("copy", "hour"), ("typed", "h"), *([] if gone else [("hourly", "hour")])):
            _match(hours, other, dated=dated)
            assert _got(hours) == {1: 14.5, 2: 20.5, 3: None}, (other, gone)
    # A date that somebody worked out counts as it is, and the page says so.
    hours.save_query("SELECT machine, h + INTERVAL 1 HOUR AS ended, average_heat FROM typed", "own")
    found = _match(hours, "own", dated="ended", save=None)
    _match(hours, "own", dated="ended")
    assert _got(hours) == {1: 14.5, 2: 20.5, 3: None}
    assert any("ended was worked out from a date that names the start" in w for w in found["warnings"])


def test_days_and_months_count_from_the_next_one(hours):
    for how, name in (("day", "daily"), ("month", "monthly")):
        hours.group_by("log", {"machine": "each", "time": how}, measures={"heat": ["average"]}, save=name)
        for same_day in (False, True):
            with pytest.raises(PipelineError, match="come before the first one"):
                _match(hours, name, same_day=same_day)
    hours.save_query('SELECT machine, nr, "at" + INTERVAL 1 DAY AS "at" FROM asked', "next_day")
    hours.save_query(
        "SELECT machine, nr, DATE '2025-04-01' - CAST(nr AS INTEGER) + 1 AS \"at\" FROM asked", "april"
    )
    for base, name, got in (
        ("next_day", "daily", [17.5] * 3),
        ("april", "monthly", [17.5, None, None]),  # 1 April, 31 and 30 March
        ("april", "hourly", [32.5] * 3),
    ):
        hours.combine(
            base, name, on=[["machine", "machine"]], repeats="latest", known_by="at", dated="time", save="o"
        )
        assert hours.frame("o").sort("nr")["average_heat"].to_list() == got, (base, name)


def test_a_match_without_time_says_that_the_hour_had_not_ended(hours):
    """The day is the same, but its average is only known at the end of it."""
    hours.group_by("log", {"machine": "each", "time": "day"}, measures={"heat": ["average"]}, save="daily")
    hours.save_query('SELECT machine, nr, "at" + INTERVAL 1 DAY AS "at" FROM asked', "next_day")
    said = [hours.combine(base, "daily", on="machine")["warnings"] for base in ("asked", "next_day")]
    assert [any("dated later than the row" in w for w in some) for some in said] == [True, False]
    # The hour itself as what they match on: the average of 09:00 to 10:00 for a row at 09:30.
    hours.save_query('SELECT machine, nr, "at", date_trunc(\'hour\', "at") AS hour FROM asked', "whole")
    on = [["machine", "machine"], ["hour", "time"]]
    assert "values from after their own time" in " ".join(hours.combine("whole", "hourly", on=on)["warnings"])
    hours.group_by("log", {"machine": "each", "time": "hour"}, measures={"heat": ["highest"]}, save="highest")
    both = [["machine", "machine"], ["time", "time"]]  # two summaries of the same hour are known together
    assert "after their own time" not in " ".join(hours.combine("highest", "hourly", on=both)["warnings"])


def test_a_step_ends_by_the_clock_when_the_clocks_go_back(clocks, tmp_path):
    at = pl.Series("at", ["2025-10-26T00:59", "2025-10-26T01:00", "2025-10-26T04:59", "2025-10-26T05:00"])
    at = at.str.to_datetime(time_zone="UTC").dt.convert_time_zone("Europe/Berlin")
    pl.DataFrame({"when": at, "nr": [1, 2, 3, 4]}).write_parquet(tmp_path / "asked.parquet")
    clocks.add(tmp_path / "asked.parquet")
    for how, got in (("hour", [1, 2, 4, 4]), ("6 hours", [11, 11, 11, 10])):
        clocks.group_by("t", {"at": how}, "steps", measures={"x": ["total"]})
        clocks.combine("asked", "steps", on=[], repeats="latest", known_by="when", dated="at", save="o")
        assert clocks.frame("o").sort("nr")["total_x"].to_list() == got, how
