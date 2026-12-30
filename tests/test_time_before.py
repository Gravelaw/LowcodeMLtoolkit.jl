"""Summaries of only what was known by then (module FE-15 of the specs)."""

import datetime as dt
import random
import statistics
import time

import numpy as np
import pytest
from sklearn.metrics import roc_auc_score
from test_known_by_then import project, read

from lowcodeml import data, in_time
from lowcodeml.portable import PipelineError

START = dt.datetime(2024, 3, 1)
DAY, HOUR = dt.timedelta(days=1), dt.timedelta(hours=1)
WAYS = ["average", "total", "lowest", "highest", "median", "spread", "different", "most_common", "last"]


def made_up(folder, days, n=1000, m=1500):
    """Many rows at the same moment, and blanks in every column. `days`: the tables that have no time of day."""
    rng = random.Random(3)
    pick = lambda n, f, blank: [None if rng.random() < blank else f() for _ in range(n)]  # noqa: E731

    def when(table):
        if table in days:
            return lambda: START.date() + rng.randrange(60) * DAY
        return lambda: START + rng.randrange(240) * 6 * HOUR

    ask = {"at": pick(n, when("ask"), 0.05), "who": pick(n, lambda: rng.randrange(25), 0.03)}
    visits = {"seen": pick(m, when("visits"), 0.05), "who": pick(m, lambda: rng.randrange(1, 26), 0.03)}
    visits["x"] = pick(m, lambda: rng.randrange(9), 0.2)
    visits["word"] = pick(m, lambda: rng.choice("abc"), 0.2)
    return project(folder, ask=ask, visits=visits), ask, visits


def moment(value):
    return value if isinstance(value, dt.datetime) else dt.datetime.combine(value, dt.time())


def counts(now, then, by_day, back, delay, same_day):
    """The rule in words: known by then, and not too long ago."""
    known = moment(then) + delay
    if by_day:
        now, known, then = moment(now).date(), known.date(), moment(then).date()
        ready = known <= now if same_day else known < now
        near = back is None or (now < then + back if same_day else now <= then + back)
        return ready and near
    if delay or same_day:
        return known <= now and (back is None or now - then < back)
    return then < now and (back is None or now - then <= back)


@pytest.mark.parametrize(
    "settings",
    [
        {},
        {"back": "10 days"},
        {"back": "10 days", "delay": "2 days"},
        {"back": "9 days", "delay": "30 hours"},
        {"delay": "30 hours", "same_day": True},
        {"same_day": True},
        {"back": "3 days", "same_day": True},
    ],
    ids=str,
)
@pytest.mark.parametrize("days", [(), ("ask",), ("visits",), ("ask", "visits")], ids=str)
def test_every_cell_equals_a_plain_loop(tmp_path, days, settings):
    p, ask, visits = made_up(tmp_path, days)
    spans = {"10 days": 10 * DAY, "9 days": 9 * DAY, "3 days": 3 * DAY, "2 days": 2 * DAY}
    spans |= {"30 hours": 30 * HOUR, None: None}
    back, delay = spans[settings.get("back")], spans[settings.get("delay")] or 0 * DAY
    recipe = {"on": "who", "repeats": "summary", "known_by": "at", "dated": "seen", **settings}
    recipe["measures"] = {"x": WAYS, "word": ["last", "different"]}
    warnings = p.combine("ask", "visits", **recipe)["warnings"]
    p.combine("ask", "visits", save="t", **recipe)
    by_who, used = {}, set()
    for j, (then, who) in enumerate(zip(visits["seen"], visits["who"], strict=True)):
        if None not in (then, who):
            by_who.setdefault(who, []).append((moment(then), j))
    got = (
        read(p, "t")
        .select(["number_of_visits", *(f"{w}_x" for w in WAYS), "last_word", "different_word"])
        .rows()
    )
    assert len(got) == len(ask["at"])
    for row, now, who in zip(got, ask["at"], ask["who"], strict=True):
        there = [
            (then, j)
            for then, j in by_who.get(who, [])
            if now is not None
            and counts(now, visits["seen"][j], bool(days), back, delay, settings.get("same_day", False))
        ]
        used |= {j for _, j in there}
        there.sort()  # of equal moments the lower row is the later one
        x = [visits["x"][j] for _, j in there if visits["x"][j] is not None]
        word = [visits["word"][j] for _, j in there if visits["word"][j] is not None]
        assert row[0] == (None if now is None else len(there))  # nobody can say what was known at no moment
        most = min(set(x), key=lambda v: (-x.count(v), v)) if x else None
        wanted = [statistics.fmean(x), sum(x), min(x), max(x), statistics.median(x)] if x else [None] * 5
        wanted += [statistics.stdev(x) if len(x) > 1 else None, len(set(x)) if there else None, most]
        wanted += [x[-1] if x else None, word[-1] if word else None, len(set(word)) if there else None]
        assert row[1:] == pytest.approx(tuple(wanted))
    asked = {w for w, now in zip(ask["who"], ask["at"], strict=True) if now is not None}
    left_out = sum(who in asked and j not in used for who, rows in by_who.items() for _, j in rows)
    said = f"{left_out:,} row{'' if left_out == 1 else 's'} of visits come"
    assert any(said in w for w in warnings) == (left_out > 0), (left_out, warnings)


def patients(n=1200, later=0.0):
    """Each patient has an admission in the middle of ten visits. Whoever gets ill has high values only afterwards."""
    rng = np.random.default_rng(5)
    ill = rng.random(n) < 0.4
    admitted = [START.date() + int(d) * DAY for d in rng.integers(100, 200, n)]
    who = np.repeat(np.arange(n), 10)
    gap = np.tile([-50, -40, -30, -20, -10, 0, 10, 20, 30, 40], n)
    lab = rng.normal(size=len(who)) + np.where((gap >= 0) & ill[who], 2 + later, 0)
    seen = [admitted[w] + int(g) * DAY for w, g in zip(who, gap, strict=True)]
    return (
        {"patient": [f"p{i}" for i in range(n)], "admitted": admitted, "ill": ["yes" if i else "no" for i in ill]},
        {"patient": [f"p{i}" for i in who], "visited": seen, "lab": lab.tolist()},
    )  # fmt: skip


RULE = {"on": "patient", "repeats": "summary", "known_by": "admitted", "dated": "visited"}


def test_visits_after_the_admission_give_nothing_away(tmp_path):
    first, visits = patients()
    p = project(tmp_path / "a", first=first, visits=visits)
    p.combine("first", "visits", on="patient", repeats="summary", measures={"lab": ["average"]}, save="all")
    wanted = {"measures": {"lab": ["average", "last"]}, "save": "before", **RULE}
    p.combine("first", "visits", **wanted)
    ill = [i == "yes" for i in first["ill"]]
    assert roc_auc_score(ill, read(p, "all")["average_lab"]) > 0.8
    assert 0.45 < roc_auc_score(ill, read(p, "before")["average_lab"]) < 0.55
    assert read(p, "before")["number_of_visits"].unique().to_list() == [5]
    # Other values from the day of the admission on change no cell.
    q = project(tmp_path / "b", first=first, visits=patients(later=100.0)[1])
    q.combine("first", "visits", **wanted)
    assert read(q, "before").equals(read(p, "before"))


def test_the_last_value_needs_a_moment(tmp_path):
    first, visits = patients(20)
    recipe = {"on": "patient", "repeats": "summary", "measures": {"lab": ["last"]}, "save": "t"}
    p = project(tmp_path / "dated", first=first, visits=visits)
    p.combine("first", "visits", **recipe)
    [dates] = [c for c in visits if c not in ("patient", "lab")]
    newest = {}
    for who, at, lab in zip(visits["patient"], visits[dates], visits["lab"], strict=True):
        newest[who] = max(newest.get(who, (at, lab)), (at, lab))
    rows = p.frame("t").select("patient", "last_lab").rows()
    assert rows == [(who, newest[who][1] if who in newest else None) for who in first["patient"]]
    assert f"in the order of {dates}" in data.table_meta(p.store, "t")["options"]["rules"]["last_lab"]
    del visits[dates]
    p = project(tmp_path / "undated", first=first, visits=visits)
    with pytest.raises(PipelineError, match="known_by and dated"):
        p.combine("first", "visits", **recipe)


def test_a_table_remembers_where_its_columns_came_from(tmp_path):
    p = project(tmp_path, **dict(zip(("first", "visits"), patients(20), strict=True)))
    p.combine("first", "visits", measures={"lab": ["average", "last"]}, back=90, save="t", **RULE)
    meta = data.table_meta(p.store, "t")
    made, rules = meta["source"]["made"], meta["options"]["rules"]
    assert made["average_lab"] == {"from": [["visits", "lab"]], "how": ["average"], "earlier": "before"}
    assert made["last_lab"]["how"] == ["last"]
    assert made["number_of_visits"] == {"from": [["visits", None]], "how": ["rows"], "earlier": "before"}
    assert made["ill"] == {"from": [["first", "ill"]], "how": []}
    assert "last of lab in visits" in rules["last_lab"]
    assert "in the 90 days before admitted" in rules["last_lab"]
    p.combine(None, ["t", "first"], how="rows", save="u")
    assert data.table_meta(p.store, "u")["source"]["made"]["ill"]["from"] == [["t", "ill"], ["first", "ill"]]


@pytest.mark.parametrize("back", [None, "90 days"])
def test_a_million_rows_and_a_million_visits_take_seconds(tmp_path, back):
    rng, n = np.random.default_rng(0), 1_000_000
    table = lambda name, **more: {  # noqa: E731
        "who": rng.integers(0, 1000, n),
        name: np.datetime64("2024-01-01", "us") + rng.integers(0, 3 * 10**7, n).astype("timedelta64[s]"),
        **more,
    }
    p = project(tmp_path, first=table("at"), log=table("seen", x=rng.random(n)))
    query = p.combine(
        "first", "log", on="who", repeats="summary", known_by="at", dated="seen", back=back,
        measures={"x": ["average", "total", "last"]},
    )["sql"]  # fmt: skip
    started = time.perf_counter()
    p.query(f"SELECT count(*), avg(average_x), sum(total_x), max(last_x) FROM ({query})")
    assert time.perf_counter() - started < 5


def test_what_needs_all_pairs_names_the_way_out(tmp_path, monkeypatch):
    p = project(tmp_path, **dict(zip(("first", "visits"), patients(50), strict=True)))
    monkeypatch.setattr(in_time, "MOST_PAIRS", 100)
    with pytest.raises(PipelineError, match="The last value of lab needs no such comparison"):
        p.combine("first", "visits", measures={"lab": ["most_common"]}, **RULE)
    assert p.combine("first", "visits", measures={"lab": ["average", "median"]}, **RULE)["ready"]


def test_a_delay_longer_than_the_time_looked_at_is_refused(tmp_path):
    p = project(tmp_path, **dict(zip(("first", "visits"), patients(20), strict=True)))
    with pytest.raises(PipelineError, match="nothing from the 7 days before"):
        p.combine("first", "visits", back=7, delay="2 weeks", **RULE)


@pytest.mark.parametrize("numbers", [False, True])
def test_the_answer_of_the_same_moment_is_never_known(tmp_path, numbers):
    """One log that was added twice. Its own row is the last one by then, and would hand the answer over."""
    rng = random.Random(1)
    at = [i // 2 if numbers else START + (i // 2) * HOUR for i in range(400)]  # always two rows at once
    log = {"who": [f"p{i % 2}" for i in range(400)], "at": at, "y": [rng.random() for _ in range(400)]}
    log["x"] = [rng.random() for _ in range(400)]
    p = project(tmp_path, v=log, w=log)
    p.roles("v", y="target")
    p.roles("w", y="target")
    ways = {"on": "who", "repeats": "summary", "known_by": "at", "dated": "at"}
    ways["measures"] = {"y": ["last"], "x": ["last"]}
    p.combine("v", "w", save="t", **ways)
    before = [None, None, *log["y"][:-2]]
    assert read(p, "t")["last_y"].to_list() == before
    assert p.origin("t", "last_y")["only_earlier"]
    # Somebody ticks "The same moment counts too": fine for x alone, but not together with the answer.
    found = p.combine("v", "w", same_day=True, **ways)
    assert found["recipe"]["same_day"] is False
    assert any("y is what the project wants to find out" in w for w in found["warnings"])
    p.combine("v", "w", same_day=True, save="u", **ways)
    assert read(p, "u")["last_y"].to_list() == before
    p.combine(
        "v", "w", same_day=True, save="side", **ways | {"measures": {"y": ["rows_back"]}, "rows_back": 2}
    )
    assert read(p, "side")["y_back_1"].to_list() == before
    p.combine("v", "w", same_day=True, save="x", **ways | {"measures": {"x": ["last"]}})
    assert read(p, "x")["last_x"].to_list() == log["x"]
    p.combine("v", "w", save="then", **ways | {"repeats": "latest", "measures": None, "columns": ["y"]})
    name, copied = next((c, o) for c, o in p.origin("then").items() if c.startswith("y_"))
    assert read(p, "then")[name].to_list() == before  # the last one known by then is no way around it
    assert (copied["reads_target"] is None, copied["only_earlier"]) == (False, True)


@pytest.mark.parametrize("twice", [False, True], ids=["one row at once", "two rows at once"])
@pytest.mark.parametrize("way", ["fix", "new name", "query", "label"])
def test_the_answer_is_known_under_any_name(tmp_path, way, twice):
    """Only the first table has the target. The other one is the same log, with the answer under another name."""
    if twice and way == "label":
        pytest.skip("labels are compared as they are")
    rng = random.Random(2)
    at = [START + (i // 4 if twice else i // 2) * HOUR for i in range(400)]
    log = {"who": [f"p{i % 2}" for i in range(400)], "at": at, "x": [rng.random() for _ in range(400)]}
    log["y"] = [rng.choice(["yes", "no"]) if way == "label" else rng.random() for _ in range(400)]
    p = project(tmp_path, v=log, w=log)
    p.roles("v", y="target")
    other = "w"
    if way == "fix":
        p.steps("w", [{"op": "derive", "name": "z", "formula": "y * 2 + 1"}])
    elif way == "new name":
        p.rename("w", {"y": "z"})
    else:
        z = "CASE y WHEN 'yes' THEN 'A' ELSE 'B' END" if way == "label" else "y * 2 + 1"
        p.save_query(f'SELECT who, "at", x, {z} AS z FROM v', "q")
        other = "q"
    how = "most_common" if way == "label" else "average"
    ways = {"on": "who", "repeats": "summary", "known_by": "at", "dated": "at", "same_day": True}
    found = p.combine("v", other, **ways, measures={"z": [how], "x": ["average"]})
    assert found["recipe"]["same_day"] is False
    assert any("z is what the project wants to find out" in w for w in found["warnings"])
    # Without it, the tick stays.
    assert p.combine("v", other, **ways, measures={"x": ["average"]})["recipe"]["same_day"] is True
