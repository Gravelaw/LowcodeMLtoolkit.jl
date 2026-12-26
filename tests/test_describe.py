"""The first table of a study: figures against published ones, people who count once, and tests only on request."""

import math

import polars as pl
import pytest
from test_stats import table

import lowcodeml as lc
from lowcodeml.portable import PipelineError

# Motor Trend, 1974: miles per gallon, cylinders, weight and gearbox (1 = manual) of 32 cars.
MPG = "21 21 22.8 21.4 18.7 18.1 14.3 24.4 22.8 19.2 17.8 16.4 17.3 15.2 10.4 10.4 14.7 32.4 30.4 33.9 21.5 15.5 15.2 13.3 19.2 27.3 26 30.4 15.8 19.7 15 21.4"
CYL = "6 6 4 6 8 6 8 4 4 6 6 8 8 8 8 8 8 4 4 4 4 8 8 8 8 4 4 4 8 6 8 4"
AM = "1 1 1 0 0 0 0 0 0 0 0 0 0 0 0 0 0 1 1 1 0 0 0 0 0 1 1 1 1 1 1 1"
CARS = pl.DataFrame(
    {
        "mpg": [float(v) for v in MPG.split()],
        "cyl": CYL.split(),
        "am": [int(v) for v in AM.split()],
    }
)


def cars(tmp_path, frame: pl.DataFrame) -> lc.Project:
    p = table(tmp_path, frame)
    p.types("t", cyl="category")
    return p


def part(result: dict, column: str) -> dict:
    return next(p for p in result["parts"] if p["column"] == column)


def test_cars_have_the_published_quartiles(tmp_path):
    r = table(tmp_path, CARS).describe_groups("t")
    cell = part(r, "mpg")["cells"][0]
    assert (cell["low"], cell["median"], cell["high"]) == pytest.approx((15.425, 19.2, 22.8))
    assert r["rows"][0] == {
        "name": "mpg, median (quartiles)",
        "g0": "19.2 (15.43 to 22.8)",
        "difference": "",
        "p": "",
    }
    assert [c["key"] for c in r["columns"]] == ["name", "g0"]


def test_differences_follow_their_formulas(tmp_path):
    frame = CARS.with_columns(
        pl.when(pl.col("am") == 1).then(pl.lit("manual")).otherwise(pl.lit("auto")).alias("box")
    )
    r = cars(tmp_path, frame.with_columns(four=(pl.col("cyl") == "4").cast(int))).describe_groups(
        "t", ["mpg", "four", "cyl"], "box", figures="mean"
    )
    a, b = (frame.filter(pl.col("box") == g)["mpg"] for g in ("auto", "manual"))
    assert part(r, "mpg")["difference"] == pytest.approx(
        (a.mean() - b.mean()) / math.sqrt((a.var() + b.var()) / 2)
    )
    p, q = 3 / 19, 8 / 13
    wanted = (p - q) / math.sqrt((p * (1 - p) + q * (1 - q)) / 2)
    four = part(r, "four")
    assert four["labels"][0]["counts"] == [3, 8]
    assert four["labels"][0]["difference"] == pytest.approx(wanted)
    assert [i["label"] for i in part(r, "cyl")["labels"]] == ["4", "6", "8"]
    assert "17.15 (3.834)" in r["rows"][0].values()


def test_counts_and_blanks_make_the_size_of_the_group(tmp_path):
    frame = pl.DataFrame(
        {
            "arm": ["a", "b", "b", None, "a", "b"],
            "x": [1.5, None, 3.0, 4.0, None, 7.0],
            "sex": ["f", None, "m", "m", "m", "f"],
        }
    )
    r = table(tmp_path, frame).describe_groups("t", group="arm")
    assert r["groups"] == [{"group": "a", "n": 2}, {"group": "b", "n": 3}]
    for p in r["parts"]:
        assert [c["count"] + c["blank"] for c in p["cells"]] == [2, 3]
    assert any(line["name"] == "x, blank" and line["g1"] == "1" for line in r["rows"])
    looks = {c["check"] for c in r["checks"] if not c["ok"]}
    assert {"rows without a group", "small numbers"} <= looks


@pytest.fixture
def visits(tmp_path):
    rows = [
        {"patient": f"p{i}", "week": w, "arm": "ab"[i % 2], "score": float(i % 17 + 3 * w * (i % 2) + w)}
        for i in range(120)
        for w in range(5)
    ]
    p = table(tmp_path, pl.DataFrame(rows))
    p.roles("t", patient="group")
    return p


def test_people_count_once_and_p_values_wait_for_an_answer(visits):
    log = visits.store.path / "tests.jsonl"
    r = visits.describe_groups("t", ["score"], "arm", p_values=True)
    assert sum(g["n"] for g in r["groups"]) == 120 and r["choose_one_row"] == "patient"
    assert "p" not in [c["key"] for c in r["columns"]] and not log.exists()
    assert any(c["check"] == "p-values" for c in r["checks"])

    last = visits.describe_groups("t", ["score"], "arm", p_values=True, one_row="last", figures="mean")
    week = visits.describe_groups(
        "t", ["score"], "arm", one_row="visit", visit_column="week", visit="4", figures="mean"
    )
    assert last["choose_one_row"] is None and last["rows"][0]["p"]
    assert last["rows"][0]["g1"] == week["rows"][0]["g1"] != r["rows"][0]["g1"]
    every = visits.describe_groups("t", ["score"], "arm", one_row="all")
    assert sum(g["n"] for g in every["groups"]) == 600
    with pytest.raises(PipelineError, match="visit"):
        visits.describe_groups("t", ["score"], "arm", one_row="visit")


def test_only_p_values_reach_the_log_and_they_are_those_of_the_tests(tmp_path):
    frame = CARS.with_columns(box=pl.col("am").replace_strict({0: "auto", 1: "manual"}))
    p = cars(tmp_path, frame)
    p.describe_groups("t", ["mpg", "cyl"], "box")
    assert p.test_log() == []
    r = p.describe_groups("t", ["mpg", "cyl"], "box", p_values=True)
    log = p.test_log()
    assert len(log) == 2 and len({e["family"] for e in log}) == 1
    assert part(r, "mpg")["p"] == p.compare_groups("t", "mpg", "box", method="rank")["p"]
    assert part(r, "cyl")["p"] == p.relate("t", "box", "cyl")["p"]


def test_locked_test_rows_and_filters_stay_out(tmp_path):
    frame = pl.DataFrame({"x": range(200), "arm": ["a", "b"] * 100, "y": [0, 1] * 100})
    frame.write_parquet(tmp_path / "t.parquet")
    p = lc.create(tmp_path / "locked", task="classification")
    p.add(tmp_path / "t.parquet", "t")
    p.types("t", y="category")
    p.roles("t", y="target")
    p.split("t")
    r = p.describe_groups("t", ["x"], "arm", where="x < 100")
    assert sum(g["n"] for g in r["groups"]) == p.frame("t").filter(pl.col("x") < 100).height < 100


def test_groups_that_do_not_overlap_say_why_there_is_no_p_value(tmp_path):
    p = table(tmp_path, pl.DataFrame({"x": [1.5, 2, 3, 4, 11, 12, 13, 14], "arm": ["a"] * 4 + ["b"] * 4}))
    r = p.describe_groups("t", ["x"], "arm", p_values=True)
    assert r["rows"][0]["p"] == "" and any("do not overlap" in c["detail"] for c in r["checks"])


def test_what_does_not_fit_is_refused_or_counted(tmp_path):
    frame = pl.DataFrame(
        {
            "many": [f"n{i}" for i in range(60)],
            "seven": [str(i % 7) for i in range(60)],
            "same": [1.0] * 60,
            "arm": ["a", "b", "c"] * 20,
        }
    )
    p = table(tmp_path, frame)
    with pytest.raises(PipelineError, match="at most 6"):
        p.describe_groups("t", ["same"], "seven")
    with pytest.raises(PipelineError, match="exactly two"):
        p.describe_groups("t", ["same"], "arm", difference=True)
    r = p.describe_groups("t", ["many", "same", "seven"], "arm", p_values=True)
    assert part(r, "many")["kind"] == "many" and r["rows"][0]["g0"] == "20"
    assert part(r, "same").get("p") is None and part(r, "seven")["p"] is not None


@pytest.mark.parametrize("name", ["patient", "customer", "Player", "person_id"])
def test_several_rows_of_one_person_are_warned_about_by_name(tmp_path, name):
    """Nobody gave the column a use, so the p-values are given, but not without a word."""
    rows = [(i, "AB"[i % 2], 50 + 7 * math.sin(i) + k / 10) for i in range(40) for k in range(5)]
    p = table(tmp_path, pl.DataFrame(rows, [name, "arm", "score"], orient="row"))
    r = p.describe_groups("t", group="arm", p_values=True)
    (said,) = [c for c in r["checks"] if c["check"].startswith("repeated")]
    assert not said["ok"] and f"only 40 different values of {name}" in said["detail"]
    assert "use Group" in said["detail"]
    assert any(c["check"].startswith("repeated") for c in p.compare_groups("t", "score", "arm")["checks"])

    p.roles("t", **{name: "group"})
    r = p.describe_groups("t", group="arm", p_values=True, one_row="first")
    assert not any(c["check"].startswith("repeated") for c in r["checks"])
