"""Matching by ID and time: each row gets the last result of its own ID that was known by then."""

import datetime as dt
import random

import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import PipelineError, data, origin, originals, portable_sources
from lowcodeml.cli import main

START = dt.datetime(2026, 3, 1, 6)


def at(hours: float) -> dt.datetime:
    return START + dt.timedelta(hours=hours)


def read(p, table):
    return data.scoped_scan(p.store, table)[0].collect()


def project(folder, task="analysis", **tables):
    p = lc.create(folder / "line", task=task)
    for name, columns in tables.items():
        pl.DataFrame(columns).write_parquet(folder / f"{name}.parquet")
        p.add(folder / f"{name}.parquet")
    return p


@pytest.fixture
def line(tmp_path):
    """A log every hour for three products. A was sampled twice, B once and late, C never."""
    return project(
        tmp_path,
        log={
            "time": [at(h) for h in range(5)] * 3,
            "sku": ["A"] * 5 + ["B"] * 5 + ["C"] * 5,
            "speed": [float(i) for i in range(15)],
            "speed2": [float(i % 4) for i in range(15)],
        },
        lab={
            "sku": ["A", "B", "A"],
            "sampled_at": [at(-1), at(1.5), at(2)],
            "result_at": [at(1), at(3.5), at(2.5)],
            "moisture": [10.0, 20.0, 11.0],
        },
    )


def test_each_row_gets_the_last_result_known_by_then(line):
    found = line.combine("log", "lab")
    recipe = found["recipe"]
    assert (recipe["repeats"], recipe["known_by"], recipe["dated"]) == ("latest", "time", "result_at")
    left = found["left"]
    assert [left[k] for k in ("matched", "early", "old", "alone", "undated")] == [5, 5, 0, 5, 0]
    assert "5 of the 15 rows of log get the last row of lab with the same sku" in found["sentence"]
    assert not found["warnings"]
    asked = line.combine("log", "lab", dated="sampled_at")["warnings"]
    assert "Choose the date on which the value was there" in " ".join(asked)
    line.combine("log", "lab", save="t")
    rows = line.query("SELECT sku, moisture, hours_since_lab FROM t").rows()
    assert rows[:5] == [("A", None, None), ("A", 10, 0), ("A", 10, 1), ("A", 11, 0.5), ("A", 11, 1.5)]
    assert rows[5:10] == [("B", None, None)] * 4 + [("B", 20, 0.5)]
    assert rows[10:] == [("C", None, None)] * 5  # never the value of another product


def test_no_later_result_changes_a_row(line, tmp_path):
    line.combine("log", "lab", save="t")
    before = line.query("SELECT * FROM t WHERE time <= TIMESTAMP '2026-03-01 08:00'").rows()
    later = pl.read_parquet(tmp_path / "lab.parquet").with_columns(
        moisture=pl.when(pl.col("result_at") > at(2)).then(999.0).otherwise(pl.col("moisture"))
    )
    later.write_parquet(tmp_path / "lab2.parquet")
    line.add(tmp_path / "lab2.parquet")
    line.combine("log", "lab2", save="t2")
    assert line.query("SELECT * FROM t2 WHERE time <= TIMESTAMP '2026-03-01 08:00'").rows() == before


@pytest.mark.parametrize("keep", ["all", "matching"])
@pytest.mark.parametrize(
    "options",
    [
        {},
        {"back": "90 minutes"},
        {"delay": "2 hours"},
        {"delay": 0.25, "back": "3 days"},
        {"known_by": "day"},
        {"known_by": "day", "same_day": True, "back": "2 days"},
        {"dated": "lab_day"},
        {"dated": "lab_day", "same_day": True, "back": 1},
        {"known_by": "tick", "dated": "lab_tick", "back": 5, "delay": 2},
    ],
)
def test_it_equals_a_plain_loop(tmp_path, options, keep):
    rng = random.Random(4)
    pick = lambda n, f, blank: [None if rng.random() < blank else f() for _ in range(n)]  # noqa: E731
    log = {
        "time": pick(400, lambda: at(rng.randrange(400) / 4), 0.05),
        "id": pick(400, lambda: rng.randrange(8), 0.05),
    }
    lab = {
        "taken": pick(60, lambda: at(rng.randrange(400) / 4), 0.1),
        "id": pick(60, lambda: rng.randrange(2, 9), 0.05),
    }
    for table, name in ((log, "day"), (lab, "lab_day")):
        source = table["time" if name == "day" else "taken"]
        table[name] = [t and t.date() for t in source]
        table["tick" if name == "day" else "lab_tick"] = [
            t and int((t - START).total_seconds() // 3600) for t in source
        ]
    lab |= {"a": pick(60, rng.random, 0.4), "b": pick(60, lambda: rng.choice("xyz"), 0)}
    p = project(tmp_path, log=log, lab=lab)
    settings = {
        "on": "id",
        "repeats": "latest",
        "known_by": "time",
        "dated": "taken",
        "columns": ["a", "b"],
    } | options
    found = p.combine("log", "lab", keep=keep, save=None, **settings)
    meta = p.combine("log", "lab", keep=keep, save="t", **settings)
    assert meta["rows"] == found["rows"]

    known_by, dated = settings["known_by"], settings["dated"]
    numbers = known_by == "tick"
    days = known_by == "day" or dated == "lab_day"
    unit = dt.timedelta(days=1)
    lengths = {
        "90 minutes": unit / 16,
        "2 hours": unit / 12,
        "3 days": 3 * unit,
        "2 days": 2 * unit,
        None: None,
    }
    length = lambda v: v if numbers or v is None else lengths[v] if isinstance(v, str) else v * unit  # noqa: E731
    back, delay = length(options.get("back")), length(options.get("delay")) or (0 if numbers else 0 * unit)
    whole = lambda t: dt.datetime(t.year, t.month, t.day)  # noqa: E731

    def moment(t):
        return t if numbers or isinstance(t, dt.datetime) else whole(t)

    expected = []
    for i in range(400):
        now, best = log[known_by][i], {}
        for j in range(60):
            then = lab[dated][j]
            if None in (now, then, log["id"][i]) or lab["id"][j] != log["id"][i]:
                continue
            known = moment(then) + delay
            here, there = moment(now), moment(then)
            if days:
                known, here = whole(known) + (0 if options.get("same_day") else 1) * unit, whole(here)
            if known > here:
                continue
            old = here - (whole(there) if days else there)
            for name in ("row", "a", "b"):
                if name == "row" or lab[name][j] is not None:
                    order = (there, j)
                    if name not in best or order > best[name][0]:
                        best[name] = (order, old, lab.get(name, lab["b"])[j])
        young = {k: v for k, (_, old, v) in best.items() if back is None or old <= back}
        if keep == "all" or "row" in young:
            expected.append((log["id"][i], young.get("a"), young.get("b")))
    assert read(p, "t").select("id", "a", "b").rows() == expected
    assert 0 < sum(e[2] is not None for e in expected) < 400


def test_blanks_of_a_column_that_is_there_are_filled(tmp_path):
    log = {"time": [at(h) for h in range(4)] * 2, "sku": ["A"] * 4 + ["B"] * 4, "note": [None] * 8}
    log["moisture"] = [None, 10.0, None, None, None, None, 7.0, None]
    lab = {"sku": ["A", "B"], "moisture": [10.0, 8.0], "note": ["fine", "wet"]}
    p = project(tmp_path, log=log, lab=lab)
    found = p.combine("log", "lab")  # 7.0 differs, so moisture is not filled by itself
    assert found["recipe"]["repeats"] == "each"
    assert (found["recipe"]["fill"], found["recipe"]["columns"]) == (["note"], ["moisture"])
    found = p.combine("log", "lab", fill="moisture")
    assert (
        "6 blanks of moisture are filled from lab. 1 value that lab has otherwise stays as it is."
        in found["warnings"]
    )
    p.combine("log", "lab", fill=["moisture", "note"], save="t")
    rows = p.query("SELECT moisture, note FROM t").rows()
    assert rows == [(10.0, "fine")] * 4 + [(8.0, "wet")] * 2 + [(7.0, "wet"), (8.0, "wet")]
    with pytest.raises(PipelineError, match="cannot be filled"):
        p.combine("log", "lab", fill="sku")
    with pytest.raises(PipelineError, match="summary cannot fill"):
        p.combine("log", "lab", fill="note", repeats="summary")


def test_filling_also_waits_until_a_result_is_known(line, tmp_path):
    log = pl.read_parquet(tmp_path / "log.parquet").with_columns(moisture=pl.lit(None, pl.Float64))
    log.write_parquet(tmp_path / "log2.parquet")
    line.add(tmp_path / "log2.parquet")
    found = line.combine("log2", "lab")
    assert found["recipe"]["fill"] == ["moisture"]
    line.combine("log2", "lab", save="t")
    assert line.query("SELECT moisture FROM t LIMIT 5").rows() == [(None,), (10,), (10,), (11,), (11,)]


def test_a_sample_shows_the_rows_of_the_result(line):
    for keep in ("all", "matching"):
        line.combine("log", "lab", keep=keep, save="t")
        whole = line.query("SELECT sku, moisture FROM t").rows()
        found = line.combine("log", "lab", keep=keep, sample={"rows": 4})
        assert [(r["sku"], r["moisture"]) for r in found["preview"]["rows"]] == whole[:4]
        found = line.combine("log", "lab", keep=keep, sample={"column": "sku", "values": ["B"], "rows": 5})
        assert len(found["preview"]["rows"]) == (5 if keep == "all" else 1)


def test_what_cannot_be_matched_by_time_is_refused(line):
    for options, words in (
        ({"known_by": "speed"}, "To say what came first"),
        ({"known_by": "nope"}, "no column named"),
        ({"back": "soon"}, "no length of time"),
        ({"back": -1}, "below 0"),
        ({"repeats": "each", "back": "1 day"}, "cannot be used"),
    ):
        with pytest.raises(PipelineError, match=words):
            line.combine("log", "lab", **options)


def test_it_works_between_added_tables(tmp_path):
    p = project(
        tmp_path,
        products={"sku": ["A", "B"], "line": ["x", "y"]},
        log={"time": [at(0), at(2), at(4)] * 2, "sku": ["A"] * 3 + ["B"] * 3, "speed": [1.0, 2, 3, 4, 5, 6]},
        lab={"sku": ["A", "A", "B"], "result_at": [at(1), at(3), at(9)], "moisture": [10.0, 20.0, 30.0]},
    )
    links = [
        {"tables": ["log"], "on": [["sku", "sku"]], "repeats": "each"},
        {"tables": ["lab"], "to": "log", "on": [["sku", "sku"]], "repeats": "latest"},
    ]
    p.combine("products", [], links=links, save="t")
    assert (
        p.query("SELECT sku, moisture FROM t").rows()
        == [("A", None), ("A", 10), ("A", 20)] + [("B", None)] * 3
    )


def made_up(folder, seed):
    """Two tables recorded at no fixed interval, with blanks in every column."""
    rng = random.Random(seed)
    pick = lambda n, f, blank: [None if rng.random() < blank else f() for _ in range(n)]  # noqa: E731
    log = {
        "time": pick(300, lambda: at(rng.randrange(800) / 8), 0.05),
        "id": pick(300, lambda: rng.randrange(6), 0.05),
    }
    lab = {
        "taken": pick(80, lambda: at(rng.randrange(800) / 8), 0.1),
        "id": pick(80, lambda: rng.randrange(1, 7), 0.05),
    }
    lab["ended"] = [
        t and (None if rng.random() < 0.2 else t + dt.timedelta(hours=rng.randrange(20)))
        for t in lab["taken"]
    ]
    lab |= {"a": pick(80, rng.random, 0.3)}
    return project(folder, log=log, lab=lab), log, lab


HOUR = dt.timedelta(hours=1)


@pytest.mark.parametrize("keep", ["all", "matching"])
@pytest.mark.parametrize("on", ["id", []])
@pytest.mark.parametrize("how", ["nearest", "near 3", "period", "8 before", "all before"])
def test_the_other_ways_equal_a_plain_loop(tmp_path, how, on, keep):
    p, log, lab = made_up(tmp_path, 7)
    options = {
        "nearest": {"repeats": "nearest"},
        "near 3": {"repeats": "nearest", "back": "3 hours"},
        "period": {"until": "ended"},
        "8 before": {"repeats": "summary", "back": "8 hours"},
        "all before": {"repeats": "summary"},
    }[how]
    if "before" in how:
        options["measures"] = {"a": ["average", "highest", "median"]}
    else:
        options["columns"] = ["a"]
    settings = {"on": on, "known_by": "time", "dated": "taken", "keep": keep} | options
    assert (
        p.combine("log", "lab", **settings)["rows"] == p.combine("log", "lab", save="t", **settings)["rows"]
    )
    expected = []
    for now, own in zip(log["time"], log["id"], strict=True):
        there = [
            (then, j)
            for j, then in enumerate(lab["taken"])
            if None not in (now, then)
            and (on == [] or (None not in (own, lab["id"][j]) and own == lab["id"][j]))
        ]
        if "before" in how:
            rows = [j for t, j in there if t < now and (how == "all before" or now - t <= 8 * HOUR)]
            values = sorted(lab["a"][j] for j in rows if lab["a"][j] is not None)
            half = len(values) // 2
            middle = values and (values[half] if len(values) % 2 else (values[half - 1] + values[half]) / 2)
            count = None if now is None else len(rows)
            line = (sum(values) / len(values), values[-1], middle) if values else (None,) * 3
            line, found = (count, *line), bool(rows)
        else:
            if how == "period":
                there = [max((t, j) for t, j in there if t <= now)] if any(t <= now for t, _ in there) else []
                there = [(t, j) for t, j in there if lab["ended"][j] is None or now <= lab["ended"][j]]
            elif how == "near 3":
                there = [(t, j) for t, j in there if abs(now - t) <= 3 * HOUR]
            best = min(there, key=lambda x: (abs(now - x[0]), x[0], -x[1]), default=None)
            line, found = (lab["a"][best[1]] if best else None,), best is not None
        if found or keep == "all":
            expected.append(line)
    new = ["number_of_lab", "average_a", "highest_a", "median_a"] if "before" in how else ["a"]
    rows = read(p, "t").select(new).rows()
    assert len(rows) == len(expected)
    for got, line in zip(rows, expected, strict=True):
        assert got == pytest.approx(line)
    assert any(line[-1] is not None for line in expected)


def test_a_log_beside_results_is_summarized_up_to_each_result(tmp_path):
    p = project(
        tmp_path,
        lab={"sampled": [at(8), at(16), at(24), at(41)], "sku": ["A"] * 4, "strength": [1.0, 2, 3, 4]},
        log={
            "time": [at(h / 4) for h in range(200)],
            "sku": ["A"] * 200,
            "speed": [float(i) for i in range(200)],
        },
    )
    found = p.combine("lab", "log")
    recipe = found["recipe"]
    assert [recipe[k] for k in ("repeats", "known_by", "dated", "back")] == [
        "summary",
        "sampled",
        "time",
        "8 hours",
    ]
    assert "in the 8 hours before" in found["sentence"]
    p.combine("lab", "log", save="t")
    rows = p.query("SELECT number_of_log, average_speed FROM t").rows()
    assert rows == [(32, 15.5), (32, 47.5), (32, 79.5), (32, 147.5)]
    p.combine(
        "lab", "log", known_by="sampled", dated="time", repeats="summary", save="all"
    )  # everything before
    assert p.query('SELECT number_of_log FROM "all"').rows() == [(32,), (64,), (96,), (164,)]


def test_a_limit_is_suggested_from_the_gaps_and_can_differ_by_column(tmp_path):
    lab = {
        "id": ["P"] * 9,
        "day": [dt.date(2026, 1, 1) + dt.timedelta(days=7 * i) for i in range(8)] + [None],
    }
    lab |= {
        "weight": [70.0 + i for i in range(9)],
        "scan": [1.0, None, None, None, 2.0, None, None, None, None],
    }
    visits = {"id": ["P"] * 60, "date": [dt.date(2026, 1, 2) + dt.timedelta(days=2 * i) for i in range(60)]}
    p = project(tmp_path, visits=visits, lab=lab)
    found = p.combine("visits", "lab", repeats="latest")
    facts = found["links"][0]["time"]
    assert (facts["gaps"]["words"], facts["gaps"]["suggest"]) == (["7 days", "7 days"], "7 days")
    assert facts["gaps_of"]["scan"]["suggest"] == "4 weeks"
    assert "usually come 7 days apart" in " ".join(found["warnings"])
    p.combine("visits", "lab", repeats="latest", back="7 days", back_of={"scan": "4 weeks"}, save="t")
    rows = p.query("SELECT date, weight, scan FROM t").rows()
    for day, weight, scan in rows:
        passed = (day - dt.date(2026, 1, 1)).days
        assert (weight is None) == (passed > 49 + 7)
        assert scan == (1.0 if passed <= 28 else 2.0 if passed <= 56 else None)


def test_nearest_says_that_it_looks_ahead(line):
    found = line.combine("log", "lab", repeats="nearest", dated="result_at")
    assert "from after their own time" in " ".join(found["warnings"])


def test_a_split_says_what_was_copied(tmp_path):
    """One result on many rows is still one result: for the split, for the target and for tables matched by time."""
    log = {
        "time": [at(h) for h in range(40)],
        "sku": [f"S{h // 8}" for h in range(40)],
        "y": [h % 5 for h in range(40)],
    }
    lab = {"sku": [f"S{i // 2}" for i in range(10)], "result_at": [at(4 * i + 1) for i in range(10)]}
    p = project(tmp_path, "regression", log=log, lab=lab | {"moisture": [float(i) for i in range(10)]})
    p.combine("log", "lab", save="t")
    p.roles("t", y="target")
    assert "'sku' has 5 values in 40 rows" in " ".join(p.split("t")["warnings"])
    p.roles("t", y="target", sku="group")
    assert not p.split("t", folds=2)["warnings"]
    p.roles("t", y=None, moisture="target")
    assert "'moisture' was copied from lab to many rows" in p.split("t", folds=2)["warnings"][0]
    p.combine("log", "lab", on=[], repeats="latest", save="u")
    p.roles("u", y="target")
    assert "Give 'time' the use Time" in " ".join(p.split("u")["warnings"])


def test_new_rows_are_combined_like_the_old_ones_and_the_model_says_how(tmp_path):
    rng = random.Random(1)
    parts = {}
    for name, first in (("", 0), ("_may", 500)):
        hours = range(first, first + 200)
        parts[f"log{name}"] = {"time": [at(h) for h in hours], "sku": [f"S{h // 10}" for h in hours]}
        parts[f"log{name}"]["y"] = [rng.random() for _ in hours]
        parts[f"lab{name}"] = {
            "sku": [f"S{h // 10}" for h in hours if h % 4 == 1],
            "result_at": [at(h) for h in hours if h % 4 == 1],
        }
        parts[f"lab{name}"]["moisture"] = [rng.random() for h in hours if h % 4 == 1]
    p = project(tmp_path, "regression", **parts)
    p.combine("log", "lab", back="2 hours", save="t")
    p.combine("log_may", "lab_may", like="t", save="t_may")
    assert read(p, "t").columns == read(p, "t_may").columns  # hours_since_lab, not hours_since_lab_may
    p.roles("t", y="target", sku="group")
    p.split("t")
    run = p.train("linear")
    said = p.register(run, "m")["made_by"]["moisture"]
    assert said == (
        "moisture, from lab with the same sku, the last one by result_at that was known at time, at most 2 hours old"
    )
    with pytest.raises(PipelineError, match="settings come from the saved table"):
        p.combine("log_may", "lab_may", like="t", keep="matching")
    with pytest.raises(PipelineError, match="Name as many tables"):
        p.combine("log_may", ["lab_may", "lab"], like="t")


def test_a_time_setting_alone_does_not_give_up_the_match(line):
    """Without `on`, the columns are suggested. Only an empty list matches by time alone."""
    assert line.combine("log", "lab", back="1 day")["recipe"]["on"] == [["sku", "sku"]]
    assert line.combine("log", "lab", repeats="latest")["recipe"]["on"] == [["sku", "sku"]]
    assert line.combine("log", "lab", on=[], repeats="latest")["recipe"]["on"] == []


def test_the_command_line_matches_by_time(line, monkeypatch, capsys):
    monkeypatch.chdir(line.store.path)
    assert main(["combine", "log", "lab", "--in-time", "latest", "--back", "2 hours"]) == 0
    assert "that was known by then" in capsys.readouterr().out
    assert main(["combine", "log", "lab", "--back", "2 hours", "--save", "wide"]) == 0
    line.combine("log", "lab", back="2 hours", save="same")
    assert read(line, "wide").equals(read(line, "same"))
    assert main(["combine", "log", "lab", "--like", "wide", "--save", "next"]) == 0
    assert read(line, "next").equals(read(line, "wide"))
    assert main(["combine", "lab", "log", "--in-time", "before", "--back", "a while"]) == 3
    capsys.readouterr()
    assert main(["combine", "log", "lab", "--time-only"]) == 0
    assert "with the same sku" not in capsys.readouterr().out
    assert main(["combine", "log", "lab", "--like", "wide", "--back", "1 day"]) == 2
    assert main(["combine", "log", "lab", "--stack", "--back", "1 day"]) == 2


def test_a_test_does_not_count_a_copied_result_as_many(line):
    line.combine("log", "lab", save="wide")
    found = line.relate("wide", "speed", "moisture")
    said = [c["detail"] for c in found["checks"] if "copied from lab" in c["detail"]]
    assert said and "5 rows hold about 3 different results" in said[0]
    assert "copied from lab" not in str(line.relate("log", "speed", "speed2")["checks"])


def test_one_result_per_product_is_not_given_to_the_time_before_it(tmp_path):
    log = {
        "time": [at(h) for h in range(12)],
        "sku": [f"S{h // 4}" for h in range(12)],
        "y": [h % 5 for h in range(12)],
    }
    lab = {"sku": ["S0", "S1"], "result_at": [at(2), at(5)], "moisture": [1.0, 2.0]}
    facts = {"sku": ["S0", "S1", "S2"], "designed_at": [at(-90)] * 3, "width": [1, 2, 3]}
    p = project(tmp_path, "regression", log=log, lab=lab, facts=facts)
    assert p.combine("log", "lab")["recipe"]["repeats"] == "latest"
    assert p.combine("log", "facts")["recipe"]["repeats"] == "each"  # known all along
    found = p.combine("log", "lab", repeats="each", save="t") and p.combine("log", "lab", repeats="each")
    text = "3 rows of log get values of lab that are dated later than the row (result_at is after time)"
    assert text in " ".join(found["warnings"])
    p.roles("t", y="target", sku="group")
    assert text in " ".join(p.split("t", folds=2)["warnings"])


@pytest.mark.parametrize(
    "options", [{}, {"delay": "2 hours", "back": "3 days"}, {"by": "day"}, {"by": "tick"}]
)
def test_the_last_rows_stand_side_by_side(tmp_path, options):
    """Against a slow version in Python: nothing that came later, the last one first, and blanks at their place."""
    rng, by = random.Random(5), options.get("by", "time")
    options = {k: v for k, v in options.items() if k != "by"}
    orders = {
        "id": [rng.randrange(6) for _ in range(60)],
        "time": [at(rng.randrange(400) / 4) for _ in range(60)],
    }
    log = {
        "id": [rng.randrange(1, 7) for _ in range(300)],
        "read_at": [at(rng.randrange(400) / 4) for _ in range(300)],
        "speed": [rng.random() if rng.random() > 0.2 else None for _ in range(300)],
        "open": [rng.random() > 0.5 for _ in range(300)],
        "note": ["x"] * 300,
    }
    hour = lambda t: int((t - START).total_seconds() // 3600)  # noqa: E731
    orders |= {"day": [t.date() for t in orders["time"]], "tick": [hour(t) for t in orders["time"]]}
    log |= {"day": [t.date() for t in log["read_at"]], "tick": [hour(t) for t in log["read_at"]]}
    p = project(tmp_path, orders=orders, log=log)
    dated = {"time": "read_at"}.get(by, by)
    settings = {
        "on": "id",
        "known_by": by,
        "dated": dated,
        "rows_back": 4,
        "measures": {"speed": ["rows_back", "average"], "open": ["rows_back"]},
    }
    made = p.combine("orders", "log", save="t", **settings, **options)["options"]
    kept = made["combine"]
    assert made["rules"]["speed_back_2"].startswith(
        "speed in row 2 counted back in log with the same id, by "
    )
    assert (kept["repeats"], kept["rows_back"]) == ("summary", 4)
    unit, expected = dt.timedelta(hours=1), []
    delay, back = (2 * unit, 72 * unit) if options else (0 * unit, None)
    for i in range(60):
        now, found = orders[by][i], []
        for j in range(300):
            then = log[dated][j]
            if by == "time":
                fits = (then + delay <= now if options else then < now) and (
                    back is None or now - then < back
                )
            else:  # neither the day itself nor the same number counts
                fits = then < now
            if log["id"][j] == orders["id"][i] and fits:
                old = (
                    (now - then) / unit if by == "time" else (now - then).days if by == "day" else now - then
                )
                found.append((then, j, log["speed"][j], log["open"][j], old))
        last = sorted(found, reverse=True)[:4]
        last += [(None,) * 5] * (4 - len(last))
        expected.append((len(found), *(x for k in (2, 3, 4) for x in (row[k] for row in last))))
    said = p.query("SELECT * FROM t")
    age = {"time": "hours_since_log", "day": "days_since_log", "tick": "tick_since_log"}[by]
    names = [f"{c}_back_{k}" for c in ("speed", "open", age) for k in range(1, 5)]
    assert [n for n in said.columns if "_back_" in n] == names
    assert said.select("number_of_log", *names).rows() == expected
    assert any(row[4] is None for row in expected) and any(row[4] is not None for row in expected)


def test_the_last_rows_need_to_know_what_came_last(line):
    found = line.combine("lab", "log", known_by="sampled_at", rows_back=2)
    assert found["recipe"]["measures"] == {"speed": ["rows_back"], "speed2": ["rows_back"]}
    assert found["recipe"]["repeats"] == "summary"
    for options, words in (
        ({"rows_back": 0, "known_by": "sampled_at"}, "whole number from 1 to 100"),
        ({"rows_back": 101, "known_by": "sampled_at"}, "whole number from 1 to 100"),
        ({"rows_back": 3, "repeats": "latest"}, "belongs to repeats='summary'"),
        ({"rows_back": 3, "repeats": "summary"}, "known_by and dated"),
        ({"repeats": "summary", "measures": {"speed": ["rows_back"]}}, "Say known_by and dated"),
    ):
        with pytest.raises(PipelineError, match=words):
            line.combine("lab", "log", **options)
    assert line.combine("lab", "log", known_by="sampled_at", rows_back=2, age=False)["recipe"]["age"] is False


def fits(then, now, how, back):
    """Whether a row at `now` can use what was known `then`. A summary does not count the same moment."""
    if then > now or (how == "summary" and then == now) or back is None:
        return then < now or (how == "latest" and then == now)
    return now - then <= back


def test_rows_that_no_row_can_use_are_counted(tmp_path):
    """Against plain loops, for the last one known by then and for the time before, with and without a limit."""
    rng = random.Random(4)
    visits = [(f"P{rng.randrange(7)}", rng.randrange(60)) for _ in range(150)] + [("P0", None)]
    rows = [(f"P{rng.randrange(6)}", rng.randrange(40)) for _ in range(12)]
    vis = {"patient": [k for k, _ in visits], "seen_at": [None if t is None else at(t) for _, t in visits]}
    vis["pulse"] = [float(i) for i in range(len(visits))]
    pat = {
        "patient": [k for k, _ in rows],
        "admitted_at": [at(t) for _, t in rows],
        "row": list(range(len(rows))),
    }
    p = project(tmp_path, pat=pat, vis=vis)
    own = {k for k, _ in rows}
    for how, back in (("summary", None), ("summary", 6), ("latest", None), ("latest", 6)):
        found = p.combine(
            "pat", "vis", repeats=how, on=["patient"], known_by="admitted_at", dated="seen_at",
            back=back and f"{back} hours",
        )  # fmt: skip
        lost = sum(
            k in own and t is not None and not any(k == a and fits(t, now, how, back) for a, now in rows)
            for k, t in visits
        )
        right = found["right"]
        assert (right["early"], right["undated"]) == (lost, 1), (how, back)
        assert sum(right[k] for k in ("matched", "early", "undated", "alone", "blank")) == right["rows"]
        assert f"{lost} of the {len(visits)} rows of vis are not used" in found["sentence"]
    saved = p.combine("pat", "vis", repeats="summary", known_by="admitted_at", dated="seen_at", save="wide")
    assert "are not used, because they come after the rows of pat with the same patient" in saved["sentence"]
    assert data.table_meta(p.store, "wide")["options"]["in_time"] == saved["sentence"]


@pytest.mark.parametrize("how", ["latest", "nearest"])
@pytest.mark.parametrize("days", [False, True])
def test_the_answer_never_comes_from_the_same_moment(tmp_path, how, days):
    """The other table holds the target too. Its value of the same moment is the answer itself."""
    chance, rows = random.Random(5), []
    for who in range(12):
        moment = 0.0
        for _ in range(20):
            moment += chance.choice([1, 5, 26, 60])
            rows.append((who, at(moment), chance.random(), chance.randint(0, 1)))
    visits = pl.DataFrame(rows, schema=["who", "at", "x", "y"], orient="row")
    if days:
        visits = visits.with_columns(pl.col("at").dt.date())
    p = project(tmp_path, task="classification", v=visits, w=visits)
    asked = {"on": "who", "repeats": how, "known_by": "at", "dated": "at", "columns": ["x", "y"]}
    if days and how == "latest":
        asked["same_day"] = True
    # Without a target in v, y may be fetched to become the target, so its own moment is right.
    p.combine("v", "w", **asked, save="before")
    assert (read(p, "before")["y_w"] == read(p, "before")["y"]).any()
    p.roles("v", y="target")
    p.combine("v", "w", **asked, save="t")
    found, t = p.combine("v", "w", **asked), read(p, "t")

    def when(row):
        return row[1].date() if days else row[1]

    wanted = []
    for row in rows:
        others = [r for r in rows if r[0] == row[0] and when(r) != when(row)]
        before = [r for r in others if when(r) < when(row)][-1:]
        after = [r for r in others if when(r) > when(row)]
        after = [r for r in after if when(r) == when(after[0])][-1:] if how == "nearest" else []
        near = sorted(before + after, key=lambda r: abs(when(r) - when(row)))
        wanted.append(near[0][3] if near else None)
    assert t["y_w"].to_list() == wanted
    assert t["x_w"].equals(read(p, "before")["x_w"])  # the other columns stay as they are
    unit = "day" if days else "moment"
    assert f"a value of the same {unit} is not used" in " ".join(found["warnings"])
    assert found["rules"]["y_w"].endswith(f"never from the same {unit}")
    if how == "latest":
        assert "is not used" not in " ".join(p.combine("v", "w", **asked | {"columns": ["x"]})["warnings"])


@pytest.mark.parametrize("days", [False, True])
def test_a_period_that_starts_at_the_same_moment_does_not_give_the_answer(tmp_path, days):
    chance, rows = random.Random(7), []
    for who in range(12):
        moment = 0.0
        for _ in range(20):
            moment += chance.choice([1, 5, 26, 60])
            until = None if chance.random() < 0.2 else at(moment + chance.choice([2, 30, 90]))
            rows.append((who, at(moment), until, chance.random(), chance.randint(0, 1)))
    stays = pl.DataFrame(
        rows,
        schema={"who": pl.Int64, "at": pl.Datetime, "until": pl.Datetime, "x": pl.Float64, "y": pl.Int64},
        orient="row",
    )
    if days:
        stays = stays.with_columns(pl.col("at", "until").dt.date())
    p = project(tmp_path, task="classification", v=stays.drop("until"), w=stays)
    p.roles("v", y="target")
    asked = {"on": "who", "repeats": "period", "known_by": "at", "dated": "at", "until": "until"}
    p.combine("v", "w", **asked, columns=["x", "y"], save="t")

    def day(moment):
        return moment.date() if days and moment else moment

    def last(row, same):
        """The period that started last, if it has not ended."""
        begun = [
            r
            for r in rows
            if r[0] == row[0] and (day(r[1]) < day(row[1]) or (same and day(r[1]) == day(row[1])))
        ][-1:]
        return begun[0] if begun and (begun[0][2] is None or day(row[1]) <= day(begun[0][2])) else None

    t = read(p, "t")
    assert t["x_w"].to_list() == [(r := last(row, True)) and r[3] for row in rows]
    assert t["y_w"].to_list() == [(r := last(row, False)) and r[4] for row in rows]


@pytest.mark.parametrize("how", ["latest", "nearest"])
def test_the_answer_under_another_name_is_found(tmp_path, how):
    chance = random.Random(3)
    rows = [(w, at(26 * i), chance.random(), chance.randint(0, 1)) for w in range(20) for i in range(10)]
    v = pl.DataFrame(rows, schema=["who", "at", "x", "y"], orient="row")
    w = v.select(
        "who",
        "at",
        "x",
        pl.when(pl.col("y") == 1).then(pl.lit("ill")).otherwise(pl.lit("well")).alias("state"),
    )
    p = project(tmp_path, task="classification", v=v, w=w)
    p.roles("v", y="target")
    asked = {"on": "who", "repeats": how, "known_by": "at", "dated": "at", "columns": ["x", "state"]}
    p.combine("v", "w", **asked, save="t")
    t = read(p, "t")
    assert t["x_w"].equals(t["x"])
    assert t["state"][0] == (None if how == "latest" else w["state"][1])
    assert t["state"][1] == w["state"][0]
    assert p.combine("v", "w", **asked)["rules"]["state"].endswith("never from the same moment")


FROM_THE_TARGET = {
    "rounded": 'SELECT who, "at", round(y / 10) AS band FROM v',
    "above": 'SELECT who, "at", y > 55 AS band FROM v',
    "mixed": 'SELECT who, "at", y + x AS band FROM v',
    "by its new name": 'SELECT who, "at", y / 10 AS part, floor(part) AS band FROM v',
    "by which rows are there": 'SELECT who, "at", 1 AS band FROM v WHERE y > 55',
    "in two steps": 'WITH s AS (SELECT *, y - 3 AS less FROM v) SELECT who, "at", round(less / 9) AS band FROM s',
    "under the name of another": 'WITH s AS (SELECT who, "at", round(y / 10) AS x FROM v) SELECT * FROM s',
    "in a query inside": 'SELECT * FROM (SELECT who, "at", round(y / 10) AS x FROM v)',
    "with union": 'SELECT who, "at", round(y / 10) AS x FROM v UNION ALL SELECT who, "at", x FROM v WHERE false',
    "with replace": "SELECT * EXCLUDE (y) REPLACE (round(y / 10) AS x) FROM v",
    "by a join on a range": 'SELECT v.who, v."at", b.name AS band FROM v JOIN bands b ON v.y >= b.low AND v.y < b.high',
    "by which rows have noise": 'SELECT who, "at", x AS band FROM v WHERE y > 55',
    "by the best rows": 'SELECT who, "at", x AS band FROM v ORDER BY y DESC LIMIT 200',
    "by a rank": 'SELECT who, "at", x AS band FROM v QUALIFY row_number() OVER (PARTITION BY who ORDER BY y) < 9',
    "by the names in common": 'SELECT who, "at", name AS band FROM v NATURAL JOIN names',
    "without a name": 'SELECT who, "at", round(y / 10) FROM v',
}


@pytest.fixture
def noisy(tmp_path):
    chance = random.Random(8)
    rows = [(w, at(2 * i), chance.random() * 9, chance.gauss(50, 10)) for w in range(20) for i in range(20)]
    v = pl.DataFrame(rows, schema=["who", "at", "x", "y"], orient="row")
    bands = {
        "low": [10 * i for i in range(10)],
        "high": [10 * i + 10 for i in range(10)],
        "name": list(range(10)),
    }
    p = project(tmp_path, task="regression", v=v, bands=bands)
    v.select("y", name=pl.col("y").rank()).write_parquet(tmp_path / "names.parquet")
    p.add(tmp_path / "names.parquet")
    p.roles("v", y="target")
    return p, v


@pytest.mark.parametrize("way", FROM_THE_TARGET)
def test_what_a_query_computes_from_the_target_waits_too(noisy, way):
    p, v = noisy
    p.save_query(FROM_THE_TARGET[way], "q")
    band = read(p, "q").columns[-1]
    asked = {"on": "who", "known_by": "at", "dated": "at"}
    p.combine("v", "q", **asked, repeats="latest", columns=[band], save="t")
    p.combine("v", "q", **asked, repeats="summary", same_day=True, measures={band: ["last"]}, save="s")
    q = read(p, "q").select("who", known="at", band=band).sort("known")
    wanted = v.sort("at").join_asof(
        q, left_on="at", right_on="known", by="who", allow_exact_matches=False, check_sortedness=False
    ).sort("who", "at")["band"]  # fmt: skip
    for table, column in (("t", f"{band}_q" if band in v.columns else band), ("s", None)):
        found = read(p, table).sort("who", "at")
        column = column if column in found.columns else found.columns[-1]
        assert found[column].to_list() == wanted.to_list(), table


def test_a_query_leaves_the_other_columns_as_they_are(noisy):
    p, _ = noisy
    p.save_query('SELECT who, "at", x, x * 2 AS twice, round(y / 10) AS band, 7 AS seven FROM v', "q")
    asked = {"on": "who", "repeats": "latest", "known_by": "at", "dated": "at"}
    rules = p.combine("v", "q", **asked, columns=["x", "twice", "band", "seven"])["rules"]
    assert [c for c, rule in rules.items() if "never from the same" in rule] == ["band"]


@pytest.mark.parametrize("how", ["latest", "summary"])
def test_almost_the_target_is_named_and_kept(noisy, tmp_path, how):
    p, v = noisy
    chance = random.Random(4)
    near = v.select(
        "who", "at", level=pl.col("y").round(0), other=pl.col("x"),
        half=pl.col("y") + pl.Series([chance.gauss(0, 10) for _ in range(v.height)]),
    )  # fmt: skip
    near.write_parquet(tmp_path / "near.parquet")
    p.add(tmp_path / "near.parquet")
    asked = {"on": "who", "repeats": how, "known_by": "at", "dated": "at"}
    columns = ["level", "other", "half"]
    asked |= (
        {"columns": columns}
        if how == "latest"
        else {"measures": {c: ["last"] for c in columns}, "same_day": True}
    )
    said = [w for w in p.combine("v", "near", **asked)["warnings"] if "almost the same" in w]
    assert len(said) == 1 and said[0].startswith("level of near says almost the same as y at the same moment")
    assert "half" not in said[0] and "other" not in said[0]
    p.combine("v", "near", **asked, save="t")
    t = read(p, "t")
    level = "level" if how == "latest" else "last_level"
    assert t[level].to_list() == near["level"].to_list()  # a warning, and the choice stays with the user
    assert any("almost the same" in n for n in data.table_meta(p.store, "t")["notes"])
    if how == "summary":
        assert not any(
            "almost" in w for w in p.combine("v", "near", **asked | {"same_day": False})["warnings"]
        )


def test_almost_the_same_labels(tmp_path):
    chance = random.Random(6)
    v = pl.DataFrame({
        "who": [i // 20 for i in range(600)], "at": [at(i % 20) for i in range(600)],
        "y": ["yes" if chance.random() < 0.1 else "no" for _ in range(600)],
    })  # fmt: skip
    w = v.select(
        "who", "at", state=pl.when(pl.int_range(600).is_in([5, 90]))
        .then(pl.lit("ill")).when(y="yes").then(pl.lit("ill")).otherwise(pl.lit("well")),
        always=pl.when(pl.int_range(600) % 50 == 0).then(pl.lit("b")).otherwise(pl.lit("a")),
    )  # fmt: skip
    p = project(tmp_path, task="classification", v=v, w=w)
    p.roles("v", y="target")
    found = p.combine(
        "v", "w", on="who", repeats="latest", known_by="at", dated="at", columns=["state", "always"]
    )
    said = [w for w in found["warnings"] if "almost the same" in w]
    assert len(said) == 1 and "state of w" in said[0] and "always" not in said[0]


@pytest.mark.parametrize(
    "names",
    [
        ("v", "l"),
        ("r", "w"),
        ("a", "l"),
        ("l", "r"),
        ("first", "found"),
        ("b", "theirs"),
        ("o", "other"),
        ("n", "a_of"),
    ],
)
def test_no_name_of_a_table_gets_in_the_way(tmp_path, names):
    first, other = names
    log = {"id": [1, 1, 2, 3], "at": [at(0), at(3), at(1), at(1)], "y": [1.0, 2.0, 3.0, 4.0]}
    lab = {"id": [1, 2, 9], "when": [at(1), at(0), at(0)], "size": [5.0, 6.0, 7.0]}
    p = project(tmp_path, task="regression", **{first: log, other: lab})
    p.roles(first, y="target")
    asked = {"on": [["id", "id"]], "known_by": "at", "dated": "when"}
    for how, column, wanted in (
        ("latest", "size", [None, 5, 6, None]),
        ("summary", "last_size", [None, 5, 6, None]),
        ("nearest", "size", [5, 5, 6, None]),
    ):
        more = {"measures": {"size": ["last"]}} if how == "summary" else {}
        found = p.combine(first, other, repeats=how, **asked, **more)
        assert found["left"]["matched"] == sum(x is not None for x in wanted), how
        p.combine(first, other, repeats=how, **asked, **more, save=f"t_{how}")
        assert read(p, f"t_{how}")[column].to_list() == wanted
    assert p.combine(first, other)["ready"]


@pytest.mark.parametrize("back", [None, "5 hours", "3 hours"])
def test_the_sentence_counts_unused_rows_of_a_summary(tmp_path, back):
    chance, hours = random.Random(2), "0 hours" if back is None else back
    mine = [(chance.randint(1, 5), chance.randint(0, 40)) for _ in range(30)]
    theirs = [(chance.randint(1, 6), chance.randint(0, 45)) for _ in range(80)]
    p = project(
        tmp_path,
        l={"id": [i for i, _ in mine], "at": [at(h) for _, h in mine]},
        r={"id": [i for i, _ in theirs], "at": [at(h) for _, h in theirs], "x": [1.0] * len(theirs)},
    )
    found = p.combine(
        "l", "r", on="id", repeats="summary", known_by="at", dated="at", back=back, measures={"x": ["last"]}
    )
    most, there = int(hours.split()[0]) or 99, {i for i, _ in mine}
    unused = sum(i in there and not any(i == j and 0 < h - g <= most for j, h in mine) for i, g in theirs)
    assert unused and f"{unused} of the 80 rows of r are not used" in found["sentence"]
    assert any(w.startswith(f"{unused} rows of r come") for w in found["warnings"])


def test_a_query_that_does_not_read_the_target_gives_all(noisy):
    p, _ = noisy
    asked = {"on": "who", "repeats": "latest", "known_by": "at", "dated": "at"}
    for query in (
        'WITH s AS (SELECT who, "at", x * 2 AS twice FROM v) SELECT who, "at", twice FROM s',
        'SELECT who, "at", twice FROM (SELECT who, "at", x * 2 AS twice FROM v)',
        'SELECT v.who, v."at", b.name FROM v JOIN bands b ON v.x >= b.low AND v.x < b.high',
        'SELECT who, "at", count(*) AS n FROM v GROUP BY who, "at"',
        'SELECT who, "at", x AS noise FROM v WHERE y IS NOT NULL AND x > 3 ORDER BY y',
    ):
        p.save_query(query, "q")
        found = p.combine("v", "q", **asked)
        assert not any("never from the same" in rule for rule in found["rules"].values()), query


CHOSEN = {
    "condition": 'SELECT who, "at", x AS noise FROM v WHERE y > 55',
    "limit": 'SELECT who, "at", x AS noise FROM v ORDER BY y DESC LIMIT 150',
    "one per day": 'SELECT DISTINCT ON (who, date_trunc(\'day\', "at")) who, "at", x AS noise FROM v '
    "ORDER BY who, date_trunc('day', \"at\"), y DESC",
    "a query on a query": 'SELECT who, "at", noise FROM first WHERE high IS NOT NULL',
    "fix": None,
    "copy": None,
    "combined": None,
}


@pytest.mark.parametrize("way", CHOSEN)
def test_rows_chosen_by_the_target_do_not_tell_it(noisy, tmp_path, way):
    """Noise that is only there where the target is high. No value comes from the same moment,
    and neither an age nor a number of rows is there to tell."""
    p, v = noisy
    p.save_query('SELECT who, "at", CASE WHEN y > 55 THEN 1 END AS high, x AS noise FROM v', "first")
    if query := CHOSEN[way]:
        p.save_query(query, "q")
    else:
        v.write_parquet(tmp_path / "w.parquet")
        p.add(tmp_path / "w.parquet", "q" if way == "fix" else "w")
        p.steps("q" if way == "fix" else "w", [{"op": "filter", "formula": "y > 55"}])
        if way == "copy":
            p.save_copy("w", "q")
        if way == "combined":
            p.save_query(CHOSEN["condition"], "high")
            v.select("who", "at", free="x").write_parquet(tmp_path / "plain.parquet")
            p.add(tmp_path / "plain.parquet")
            on = [["who", "who"], ["at", "at"]]
            p.combine("plain", "high", on=on, keep="matching", repeats="each", save="q")
    column = next(c for c in ("free", "noise", "x") if c in read(p, "q").columns)
    q = [(r["who"], r["at"], r[column]) for r in read(p, "q").iter_rows(named=True)]
    asked = {"on": "who", "known_by": "at", "dated": "at"}
    rows = v.select("who", "at").rows()

    own = {"__row", *v.columns}

    def hours(a, b):
        return (a - b).total_seconds() / 3600

    for how in ("latest", "nearest"):
        p.combine("v", "q", **asked, repeats=how, columns=[column], age=True, save=f"t_{how}")
        t = read(p, f"t_{how}")
        wanted = []
        for who, now in rows:
            there = [r for r in q if r[0] == who and (r[1] < now if how == "latest" else r[1] != now)]
            best = min(there, key=lambda r: (abs(hours(now, r[1])), r[1]), default=None)
            wanted.append(None if best is None else best[2])
        assert [c for c in t.columns if c not in own] == t.columns[-1:]  # one new column, and it is no age
        assert t[t.columns[-1]].to_list() == [w if w is None else pytest.approx(w) for w in wanted], how
    summary = {"repeats": "summary", "measures": {column: ["average"]}}
    p.combine("v", "q", **asked, **summary, same_day=True, save="s")
    s = read(p, "s")
    assert [c for c in s.columns if c not in own] == [f"average_{column}"]
    for row, (who, now) in zip(s[f"average_{column}"], rows, strict=True):
        before = [r[2] for r in q if r[0] == who and r[1] < now]
        assert row == (pytest.approx(sum(before) / len(before)) if before else None)
    beside = {"repeats": "summary", "measures": {column: ["rows_back"]}, "rows_back": 2, "age": True}
    p.combine("v", "q", **asked, **beside, save="b")
    assert [c for c in read(p, "b").columns if c not in own] == [f"{column}_back_1", f"{column}_back_2"]
    p.combine("v", "q", on="who", **summary, save="n")  # without time
    assert [c for c in read(p, "n").columns if c not in own] == [f"average_{column}"]
    p.combine("v", "q", on="who", repeats="summary", measures={})  # nothing to add is no failure
    for more in ({"repeats": "latest"}, {"repeats": "summary", "same_day": True}, {"repeats": "summary"}):
        found = p.combine("v", "q", **asked, **more)
        assert any("no age and no number of rows is added" in w for w in found["warnings"]), more
        assert found["links"][0]["picked"]
    p.roles("v", y=None)  # nothing to find out, so nothing to hide
    p.combine("v", "q", **asked, repeats="latest", columns=[column], age=True, save="free")
    assert "hours_since_q" in read(p, "free").columns


def test_a_period_chosen_by_the_target_does_not_tell_it(noisy):
    p, _ = noisy
    p.save_query(
        'SELECT who, "at" AS starts, "at" + INTERVAL 1 HOUR AS ends, x AS noise FROM v WHERE y > 55', "q"
    )
    asked = {"on": "who", "repeats": "period", "known_by": "at", "dated": "starts", "until": "ends"}
    found = p.combine("v", "q", **asked)
    assert found["left"]["matched"] == 0 and not found["ready"]  # the rows are two hours apart


def test_a_match_without_time_warns_of_the_answer(noisy, tmp_path):
    p, v = noisy
    near = v.select("who", "at", level=pl.col("y").round(0), other="x", again=pl.col("y") * 2)
    near.write_parquet(tmp_path / "near.parquet")
    p.add(tmp_path / "near.parquet")
    p.save_query('SELECT who, "at", round(y / 10) AS band, x * 2 AS twice FROM v', "q")
    p.save_query('SELECT who, "at", x * 2 AS twice FROM v WHERE y > 55', "high")
    p.save_query('SELECT who, "at", x * 2 AS twice FROM v', "plain")
    on = [["who", "who"], ["at", "at"]]

    def said(other, **more):
        found = p.combine("v", other, on=on, repeats="each", **more)
        return " ".join(w for w in found["warnings"] if "the answer" in w), found

    words, found = said("q")
    assert words.startswith("band of q is what the project wants to find out, or can be made from it.")
    assert (
        "twice" not in words and "band" in found["recipe"]["columns"] if found["recipe"]["columns"] else True
    )
    words, _ = said("near")
    assert (
        "again of near is what" in words
        and "level of near says almost the same as y for the same who and at" in words
    )
    assert "other" not in words
    assert "Which rows high has depends on" in said("high")[0]
    assert not said("plain")[0]
    p.combine("v", "near", on=on, repeats="each", save="t")
    assert read(p, "t")["level"].to_list() == near["level"].to_list()  # the choice stays with the user
    assert any("almost the same" in n for n in data.table_meta(p.store, "t")["notes"])
    p.roles("v", y=None)
    assert not said("near")[0]


@pytest.mark.parametrize("target", [True, False])
def test_a_blank_from_rows_chosen_by_the_target_is_named(tmp_path, target):
    """One row per person is kept: the one with the highest target. Pure noise from it is blank where that row is."""
    chance = random.Random(3)
    rows = [
        (w, at(5 * i + chance.random()), chance.random(), chance.gauss(0, 1), chance.random())
        for w in range(150)
        for i in range(chance.choice((2, 3)))
    ]
    v = pl.DataFrame(rows, schema=["who", "at", "x", "y", "z"], orient="row")
    p = project(tmp_path, task="regression", v=v)
    p.roles("v", y="target", who="group", at="ignore")
    first = "y" if target else "z"
    p.save_query(
        f'SELECT DISTINCT ON (who) who, "at" AS seen, x AS noise, x * 2 AS more FROM v ORDER BY who, {first} DESC',
        "best",
    )
    asked = {"on": "who", "known_by": "at", "dated": "seen"}
    ways = {
        "nearest": {**asked, "repeats": "nearest"},
        "latest": {**asked, "repeats": "latest"},
        "average": {**asked, "repeats": "summary"},
        "beside": {**asked, "repeats": "summary", "measures": {"noise": ["rows_back"]}, "rows_back": 2},
        "untimed": {"on": "who", "repeats": "each"},
    }
    for name, way in ways.items():
        found = p.combine("v", "best", **way)
        said = [w for w in found["warnings"] if "tell a model the answer, also by a blank" in w]
        assert len(said) == target, (name, found["warnings"])
        p.combine("v", "best", **way, save=name)
        noted = [w for w in data.table_meta(p.store, name)["notes"] if "also by a blank" in w]
        assert len(noted) == target, name
        new = [c for c in read(p, name).columns if "noise" in c or "more" in c]
        assert new, name
        for column in new:  # still added, and named where the model learns
            assert p.origin(name, column)["rows_chosen_by"] == ("y of v" if target else None)
        assert not p.origin(name, "x")["rows_chosen_by"]
        p.roles(name, y="target", who="group", at="ignore")
        warned = [w for w in p.split(name)["warnings"] if "chosen by the target" in w]
        assert len(warned) == target, name
        assert all(f"'{c}'" in w for w in warned for c in new)
    if not target:
        return
    near = read(p, "nearest").join(v.select("who", "at", "y"), on=["who", "at"], suffix="_own")
    blank = near["noise"].is_null()
    assert (
        near.filter(blank)["y"].mean() > near.filter(~blank)["y"].mean() + 0.5
    )  # this is what a model would find
    p.split("nearest")
    run = p.train("linear")
    assert {s["column"] for s in run["suspects"]} == {"noise", "more"}
    assert "chosen by the target (y of v)" in run["suspects"][0]["evidence"]
    data.set_known_before(p.store, "nearest", ["noise", "more"])
    assert not any("chosen by the target" in w for w in p.split("nearest")["warnings"])
    # The trail goes on: through a new name, a fix, a copy, and a second table.
    p.steps(
        "latest",
        [
            {"op": "derive", "name": "again", "formula": "noise + 1"},
            {"op": "rename", "names": {"more": "extra"}},
        ],
    )
    p.save_copy("latest", "kept")
    assert all(p.origin("kept", c)["rows_chosen_by"] for c in ("noise", "again", "extra"))
    p.steps("best", [{"op": "rename", "names": {"who": "person", "seen": "day"}}])
    assert p.origin("average", "average_noise")["rows_chosen_by"]


@pytest.mark.parametrize("way", ["file again", "file again, new name", "arg_max", "arg_max of file again"])
def test_training_names_what_another_file_or_a_figure_tells(noisy, tmp_path, way):
    """The page knows the target also by its name, and what a query worked out with it. So does the training."""
    p, v = noisy
    v.write_parquet(tmp_path / "again.parquet")
    p.add(tmp_path / "again.parquet")
    base, target, source = "v", "y", "again" if "again" in way else "v"
    if way == "file again, new name":
        p.steps("v", [{"op": "rename", "names": {"y": "result"}}])
        target = "result"
    p.roles("v", **{target: "target"})
    figure = "arg_max" in way
    p.save_query(
        f"SELECT who, arg_max(x, y) AS noise, max(x) AS most FROM {source} GROUP BY who"
        if figure
        else f"SELECT DISTINCT ON (who) who, x AS noise FROM {source} ORDER BY who, y DESC",
        "best",
    )
    found = p.combine(base, "best", on="who", repeats="each")
    assert any("noise" in w or "Each of its columns" in w for w in found["warnings"])
    p.combine(base, "best", on="who", repeats="each", save="t")
    p.roles("t", **{target: "target", "who": "ignore", "at": "ignore"})
    warned = [w for w in p.split("t")["warnings"] if "'noise'" in w and f"target (y of {source})" in w]
    assert len(warned) == 1
    told = p.origin("t", "noise")
    assert told["reads_target" if figure else "rows_chosen_by"] == f"y of {source}"
    named = {s["column"] for s in p.train("linear")["suspects"]}
    assert named == {"noise"}  # not `most`, which has nothing to do with the target, nor `x`
    data.set_known_before(p.store, "t", ["noise"])
    assert not any("'noise'" in w for w in p.split("t")["warnings"])


def test_a_value_from_before_the_row_is_not_named(noisy):
    p, _ = noisy
    p.save_query('SELECT who, "at", round(y / 10) AS band FROM v', "q")
    p.combine("v", "q", on="who", known_by="at", dated="at", repeats="latest", columns=["band"], save="t")
    p.roles("t", y="target", who="ignore", at="ignore")
    assert not any("'band'" in w for w in p.split("t")["warnings"])
    assert not p.train("linear")["suspects"]


BEST = 'SELECT DISTINCT ON (who) who, "at" AS seen, x AS noise FROM {} ORDER BY who, {} DESC'
ASKED = {"on": "who", "known_by": "at", "dated": "seen", "repeats": "latest"}


def warned(p, table, target):
    """What the split, the run and the origin say about the noise, after the target is chosen."""
    p.roles(table, **{target: "target", "who": "ignore", "at": "ignore"})
    split = any("'noise'" in w and "the target" in w for w in p.split(table)["warnings"])
    run = {s["column"] for s in p.train("linear")["suspects"]}
    return split, run, bool(p.origin(table, "noise")["rows_chosen_by"])


def test_a_query_on_a_combined_table_keeps_the_mark(noisy):
    p, _ = noisy
    p.save_query(BEST.format("v", "y"), "best")
    p.combine("v", "best", **ASKED, save="t")
    p.save_query("SELECT * FROM t WHERE x < 8", "again")
    p.save_query("SELECT * FROM v WHERE x < 8", "plain")
    assert warned(p, "again", "y") == (True, {"noise"}, True)
    assert not p.origin("again", "x")["rows_chosen_by"]


@pytest.mark.parametrize("way", ["query", "formula", "two columns"])
def test_rows_chosen_by_what_the_target_was_worked_out_from(noisy, way):
    p, _ = noisy
    p.roles("v", y="ignore")
    goal = "y - x" if way == "two columns" else "y * 2"
    if way == "query":
        p.save_query(f"SELECT *, {goal} AS goal FROM v", "g")
    else:
        p.steps("v", [{"op": "derive", "name": "goal", "formula": goal}])
        p.save_copy("v", "g")
    p.roles("g", goal="target", y="ignore")
    p.save_query(BEST.format("v", "y"), "best")
    p.save_query(
        BEST.format("v", '"at"'), "last"
    )  # the last row of each one has nothing to do with the target
    found = p.combine("g", "best", **ASKED, save="t")
    assert "hours_since_best" not in read(p, "t").columns, found
    p.roles("t", y="ignore")
    assert warned(p, "t", "goal") == (True, {"noise"}, True)
    p.combine("g", "last", **ASKED, save="u")
    assert "hours_since_last" in read(p, "u").columns
    p.roles("u", y="ignore")
    assert warned(p, "u", "goal") == (False, set(), False)


@pytest.mark.parametrize("order", ["same", "other"])
def test_the_same_file_with_another_name_for_the_target(noisy, tmp_path, order):
    p, v = noisy
    other = v.rename({"y": "outcome"}).with_columns(rank=pl.int_range(1, v.height + 1))
    (other if order == "same" else other.sample(fraction=1, shuffle=True, seed=1)).write_parquet(
        tmp_path / "other.parquet"
    )
    p.add(tmp_path / "other.parquet")
    p.save_query(BEST.format("other", "outcome"), "best")
    p.save_query(BEST.format("other", "x"), "most")
    p.save_query("SELECT who, arg_max(x, outcome) AS noise FROM other GROUP BY who", "figure")
    p.combine("v", "best", **ASKED, save="t")
    said = [w for w in p.combine("v", "best", **ASKED)["warnings"] if "has the same values as y of v" in w]
    assert len(said) == 1 and "outcome of other" in said[0]
    assert said[0] in data.table_meta(p.store, "t")["notes"]
    assert "hours_since_best" in read(p, "t").columns  # equal values can be chance, so nothing is left out
    assert warned(p, "t", "y") == (True, {"noise", "hours_since_best"}, True)
    p.combine("v", "most", **ASKED, save="u")
    assert "hours_since_most" in read(p, "u").columns
    assert warned(p, "u", "y") == (False, set(), False)
    p.combine("v", "figure", on="who", repeats="each", save="f")
    said = p.combine("v", "figure", on="who", repeats="each")["warnings"]
    assert any("So noise of figure may tell a model the answer" in w for w in said)
    assert warned(p, "f", "y") == (True, {"noise"}, False)


def test_equal_columns_of_small_tables_or_counts_are_chance():
    a, whole = pl.Series([0.5, 1.5] * 100), pl.Series(range(200))
    assert origin._equal(a, a) and not origin._equal(a, a.reverse())  # two values can be equal by chance
    assert origin._equal(whole, whole) and not origin._equal(whole, whole.reverse())  # row numbers
    broken = whole / 7
    assert origin._equal(broken, broken.shuffle(1)) and not origin._equal(broken, broken + 1)
    assert not origin._equal(broken, broken.head(150))


def test_a_forecast_names_what_the_target_chose(tmp_path):
    chance = random.Random(5)
    days = [START + dt.timedelta(days=i) for i in range(120)]
    v = {
        "day": days,
        "month": [d.month for d in days],
        "y": [chance.gauss(50, 9) for _ in days],
        "x": [chance.random() for _ in days],
    }
    p = project(tmp_path, task="forecasting", v=v)
    p.roles("v", y="target", day="time")
    p.save_query("SELECT day, x AS noise FROM v WHERE y > 50", "best")
    p.combine("v", "best", on="day", repeats="each", save="t")
    p.roles("t", y="target", day="time", noise="ahead", x="ignore", month="ignore")
    p.split("t", horizon=7)
    assert any(
        n.startswith("'noise': It comes from a table whose rows") for n in p.train("last_value")["notes"]
    )


@pytest.mark.parametrize("source", ["v", "again", "other"])
@pytest.mark.parametrize("goal", ["y * 2", "y - x"])
def test_a_worked_out_target_behind_a_query_on_the_combined_table(noisy, tmp_path, goal, source):
    p, v = noisy
    p.roles("v", y="ignore")
    if source != "v":
        v.rename({"y": "outcome"} if source == "other" else {}).write_parquet(tmp_path / f"{source}.parquet")
        p.add(tmp_path / f"{source}.parquet")
    y = "outcome" if source == "other" else "y"
    p.save_query(f'SELECT who, "at", x, {goal} AS goal FROM v', "g")
    p.roles("g", goal="target")
    p.save_query(BEST.format(source, y), "best")
    p.save_query(f"SELECT who, arg_max(x, {y}) AS noise FROM {source} GROUP BY who", "figure")
    p.combine("g", "best", **ASKED, save="t")
    p.combine("g", "figure", on="who", repeats="each", save="f")
    for table, inside in (("t", "best"), ("f", "figure")):
        p.save_query(f"SELECT * FROM {table}", f"{table}_all")
        p.save_query(f"SELECT * FROM {table}_all WHERE x < 8", f"{table}_some")
        for name in (table, f"{table}_all", f"{table}_some"):
            # Of two columns that made the target, one alone need not tell it, unless it chose the rows.
            told = inside == "best" or goal == "y * 2"
            if name.endswith("some"):
                split, run, _ = warned(p, name, "goal")
                assert (split, "noise" in run, "x" in run) == (told, told, False), name
                continue
            p.roles(name, goal="target")
            found = p.origin(name, "noise")
            assert bool(found["rows_chosen_by"] or found["reads_target"]) == told, name


def test_many_columns_are_compared_and_an_equal_one_changes_nothing(tmp_path):
    chance = random.Random(4)
    who = [w for w in range(100) for _ in range(3)]
    v = {"who": who, "at": [at(i) for i in range(300)], "y": [chance.gauss(0, 1) for _ in who]}
    wide = {**v, **{f"c{i}": [chance.random() for _ in who] for i in range(70)}, "zz": v["y"]}
    del wide["y"]
    p = project(tmp_path, task="regression", v=v, wide=wide)
    p.save_query(
        'WITH a AS (SELECT * FROM wide) SELECT who, "at" AS seen, c1 AS noise FROM a WHERE zz > 0', "best"
    )
    p.combine("v", "best", **ASKED, save="before")
    p.roles("v", y="target")
    found = p.combine("v", "best", **ASKED)
    assert any("zz of wide has the same values as y of v" in w for w in found["warnings"])
    p.combine("v", "best", **ASKED, save="t")
    assert read(p, "t").equals(read(p, "before"))
    assert warned(p, "t", "y")[1] >= {"noise"}


@pytest.mark.parametrize("how", ["latest", "nearest", "rows_back", "summary"])
def test_several_rows_at_the_same_moment_are_named(tmp_path, how):
    p = project(
        tmp_path,
        log={"who": [1, 2, 3, 4], "at": [at(5)] * 4},
        lab={
            "who": [1, 1, 2, 2, 3, 3, 9, 9],
            "seen": [at(1), at(1), at(1), at(2), at(3), at(3), at(1), at(1)],
            "x": [1.0, 2.0, 3.0, 4.0, 5.0, 5.0, 6.0, 7.0],  # 3 has the same twice, and nobody asks for 9
        },
    )
    more = {"measures": {"x": ["rows_back"]}} if how == "rows_back" else {}
    more = {"measures": {"x": ["average"]}} if how == "summary" else more
    way = {
        "on": "who",
        "known_by": "at",
        "dated": "seen",
        "repeats": "latest" if how == "latest" else "summary",
    }
    way["repeats"] = how if how == "nearest" else way["repeats"]
    found = p.combine("log", "lab", **way, **more)
    p.combine("log", "lab", save="t", **way, **more)
    said = [w for w in found["warnings"] if "at the same moment" in w]
    kept = [n for n in data.table_meta(p.store, "t")["notes"] if "at the same moment" in n]
    if how == "summary":  # an average does not ask which one came last
        assert not said and not kept
        return
    assert said == kept and said[0].startswith(
        "1 value of who has several rows in lab at the same moment (seen)"
    )
    if how != "rows_back":
        assert read(p, "t").sort("who")["x"].to_list() == [2.0, 4.0, 5.0, None]


WRONG_DATE = {
    "first": 'SELECT who, min("at") AS seen, arg_max(x, y) AS noise FROM v GROUP BY who',
    "window": 'SELECT who, min("at") OVER (PARTITION BY who) AS seen, round(y + x) AS noise FROM v',
    "best of all": 'SELECT who, "at" AS seen, max(y) OVER (PARTITION BY who) + x AS noise FROM v',
    "next row": """SELECT a.who, a."at" AS seen, b.y + b.x AS noise FROM v a JOIN v b
                   ON a.who = b.who AND b."at" > a."at" AND b."at" < a."at" + INTERVAL 7 HOUR""",
    "whole row": """SELECT a.who, a."at" AS seen, struct_extract(b, 'y') + 0 AS noise FROM v a JOIN v b
             ON a.who = b.who AND b."at" > a."at" AND b."at" < a."at" + INTERVAL 7 HOUR""",
    "field of a row": """SELECT a.who, a."at" AS seen, b['y'] / 4 + b.x AS noise FROM v a JOIN v b
             ON a.who = b.who AND b."at" > a."at" AND b."at" < a."at" + INTERVAL 7 HOUR""",
    "row as text": """SELECT a.who, a."at" AS seen, length(CAST(to_json(b) AS VARCHAR)) AS noise FROM v a JOIN v b
             ON a.who = b.who AND b."at" > a."at" AND b."at" < a."at" + INTERVAL 7 HOUR""",
    "row after": """SELECT who, "at" AS seen, struct_extract(lead(v) OVER (PARTITION BY who ORDER BY "at"), 'y') AS noise
                    FROM v""",
    "method of a row": """SELECT a.who, a."at" AS seen, length(b.to_json()::VARCHAR) AS noise FROM v a JOIN v b
             ON a.who = b.who AND b."at" > a."at" AND b."at" < a."at" + INTERVAL 7 HOUR""",
    "list": """SELECT a.who, a."at" AS seen, list_sum([z * 2 FOR z IN list(b.y)]) AS noise
               FROM v a JOIN v b USING (who) GROUP BY ALL""",
    "best of the others": 'SELECT a.who, a."at" AS seen, max(b.y) AS noise FROM v a JOIN v b USING (who) GROUP BY ALL',
    "month": """SELECT who, date_trunc('hour', "at") AS seen, avg(y) AS noise FROM v GROUP BY ALL""",
}


@pytest.mark.parametrize("how", ["latest", "summary", "nearest"])
@pytest.mark.parametrize("way", WRONG_DATE)
def test_a_figure_made_with_the_target_is_named_whatever_its_date(noisy, way, how):
    p, _ = noisy
    p.save_query(WRONG_DATE[way], "q")
    more = {"measures": {"noise": ["average"]}} if how == "summary" else {}
    asked = ASKED | {"repeats": how} | more
    found = p.combine("v", "q", save=None, **asked)
    p.combine("v", "q", save="t", **asked)
    words = "noise of q was worked out with what the project wants to find out"
    assert any(words in w for w in found["warnings"])
    assert not any("comes from an earlier row instead" in w for w in found["warnings"])
    assert any(words in n for n in data.table_meta(p.store, "t")["notes"])
    column = "average_noise" if how == "summary" else "noise"
    p.roles("t", y="target", who="ignore", at="ignore")
    assert any(f"'{column}'" in w for w in p.split("t")["warnings"])
    assert column in {s["column"] for s in p.train("linear")["suspects"]}
    assert p.origin("t", column)["reads_target"]


@pytest.mark.parametrize(
    "query",
    [
        'SELECT who, "at" AS seen, avg(y) AS noise FROM v GROUP BY who, "at"',
        'SELECT who, CAST("at" AS DATE) AS seen, avg(y) AS noise FROM v GROUP BY 1, 2',
        'SELECT who, "at" AS seen, sum(y) AS noise FROM v GROUP BY ALL',
        'SELECT who, "at" AS seen, y + x AS noise FROM v',
        """SELECT who, date_trunc('day', "at") AS seen, avg(y) AS noise FROM v GROUP BY ALL""",
        'SELECT a.who, a."at" AS seen, b.y + a.x AS noise FROM v a JOIN v b ON a.who = b.who AND a."at" = b."at"',
        'SELECT a.who, b."at" AS seen, b.y + a.x AS noise FROM v a JOIN v b USING (who, "at")',
        'SELECT a.who, b."at" AS seen, b.y AS noise FROM v a JOIN v b ON a.who = b.who AND b."at" > a."at"',
        'SELECT who, min("at") AS seen, avg(x) AS noise FROM v GROUP BY who',
        """SELECT who, "at" AS seen, struct_extract(v, 'y') AS noise FROM v""",
        'SELECT who, "at" AS seen, count(*) AS noise FROM v GROUP BY ALL',
    ],
)
def test_a_figure_of_its_own_moment_is_not_named(noisy, query):
    p, _ = noisy
    p.save_query(query, "q")
    p.steps("q", [{"op": "rename", "names": {"seen": "day"}}])
    found = p.combine("v", "q", save=None, **ASKED | {"dated": "day"})
    p.combine("v", "q", save="t", **ASKED | {"dated": "day"})
    assert not any("worked out with" in w for w in found["warnings"])
    p.roles("t", y="target", who="ignore", at="ignore")
    assert not any("'noise'" in w and "the target" in w for w in p.split("t")["warnings"])


@pytest.mark.parametrize(
    "first, second, named",
    [
        (
            'SELECT who, "at", avg(y) AS noise FROM v GROUP BY ALL',
            "SELECT s.who, s.at AS seen, s.noise FROM s",
            False,
        ),
        (
            'SELECT who, "at", avg(y) AS noise FROM v GROUP BY ALL',
            "SELECT s.who, s.at AS seen, s.noise, v.x FROM s JOIN v ON s.who = v.who AND s.at = v.at",
            False,
        ),
        (
            "SELECT who, avg(y) AS noise FROM v GROUP BY who",
            'SELECT v.who, v."at" AS seen, s.noise FROM v JOIN s USING (who)',
            True,
        ),
        ('SELECT who, min("at") AS seen, avg(y) AS noise FROM v GROUP BY who', "SELECT * FROM s", True),
    ],
)
def test_a_date_is_followed_through_two_queries(noisy, first, second, named):
    p, _ = noisy
    p.save_query(first, "s")
    p.save_query(second, "q")
    p.combine("v", "q", save="t", **ASKED)
    found = p.combine("v", "q", **ASKED)
    assert any("worked out with" in w for w in found["warnings"]) == named
    p.roles("t", y="target", who="ignore", at="ignore")
    assert any("'noise'" in w and "the target" in w for w in p.split("t")["warnings"]) == named


@pytest.mark.parametrize("measure", ["last", "rows_back"])
def test_the_last_value_skips_a_blank_of_the_same_moment(tmp_path, measure):
    p = project(
        tmp_path,
        log={"who": [1], "at": [at(5)]},
        lab={"who": [1, 1, 1], "seen": [at(0), at(1), at(1)], "x": [3.0, 1.0, None]},
    )
    way = {"on": "who", "known_by": "at", "dated": "seen", "repeats": "summary", "measures": {"x": [measure]}}
    said = any("at the same moment" in w for w in p.combine("log", "lab", **way)["warnings"])
    assert said == (measure == "rows_back")
    p.combine("log", "lab", save="t", **way)
    recipe, _ = originals._recipe(p.store, data.table_meta(p.store, "t"))
    files = {t: tmp_path / f"{t}.parquet" for t in ("log", "lab")}
    assert bool(portable_sources.moment_words(recipe, files)) == said


SELF = 'FROM v a JOIN v b ON a.who = b.who AND b."at" > a."at"'


@pytest.mark.parametrize("how", ["latest", "nearest"])
@pytest.mark.parametrize(
    "query",
    [
        'SELECT who, "at" AS seen, x * (SELECT beds FROM sites WHERE sites.site = v.who) AS noise FROM v',
        """SELECT who, "at" AS seen, x * EXISTS (SELECT * FROM sites s WHERE s.site = v.who)::INT AS noise FROM v""",
        'SELECT who, "at" AS seen, x * (who IN (SELECT site FROM sites))::INT AS noise FROM v',
        f'SELECT a.who, a."at" AS seen, list_sum([z * 2 FOR z IN list(b.x)]) AS noise {SELF} GROUP BY ALL',
        f'SELECT a.who, a."at" AS seen, list_sum(list_transform(list(b.x), lambda e, i: e * i)) AS noise {SELF} GROUP BY ALL',
        f'SELECT a.who, a."at" AS seen, count(b) AS noise {SELF} GROUP BY ALL',
        'SELECT who, "at" AS seen, x.round(1) AS noise FROM v',
    ],
)
def test_a_query_that_does_not_read_the_target_is_not_accused(noisy, tmp_path, query, how):
    p, _ = noisy
    pl.DataFrame({"site": range(400), "beds": [i % 7 for i in range(400)]}).write_csv(tmp_path / "sites.csv")
    p.add(tmp_path / "sites.csv")
    p.save_query(query, "q")
    found = p.combine("v", "q", **ASKED | {"repeats": how})
    p.combine("v", "q", save="t", **ASKED | {"repeats": how})
    assert not any("wants to find out" in w for w in found["warnings"])
    p.roles("t", y="target", who="ignore", at="ignore")
    assert not any("'noise'" in w and "the target" in w for w in p.split("t")["warnings"])
    assert not p.train("linear")["suspects"]


@pytest.mark.parametrize("what", ["max(b.y)", "max(struct_extract(b, 'y'))", "max(b.y) FILTER (b.x > 1)"])
def test_a_subquery_that_reads_the_target_is_named(noisy, what):
    p, _ = noisy
    p.save_query(
        f'SELECT who, "at" AS seen, (SELECT {what} FROM v b WHERE b.who = a.who) + x AS noise FROM v a', "q"
    )
    assert any("wants to find out" in w for w in p.combine("v", "q", **ASKED)["warnings"])
    p.combine("v", "q", save="t", **ASKED)
    p.roles("t", y="target", who="ignore", at="ignore")
    assert any("'noise'" in w and "the target" in w for w in p.split("t")["warnings"])
