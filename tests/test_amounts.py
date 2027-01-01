"""The numbers behind areas, slopes, dots, leaning answers, bubbles, calendars, treemaps, pies and scatter matrices."""

import datetime

import numpy as np
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import PipelineError


def project(tmp_path, frame, **roles):
    frame.write_parquet(tmp_path / "t.parquet")
    p = lc.create(tmp_path / "p", task="analysis")
    p.add(tmp_path / "t.parquet", "t")
    return p


def days(start, count):
    return [datetime.date.fromisoformat(start) + datetime.timedelta(days=i) for i in range(count)]


def test_an_area_adds_up_and_keeps_months_without_rows(tmp_path):
    day = [d for d in days("2024-01-01", 366) if d.month != 5]
    frame = pl.DataFrame({"day": day, "team": [("a", "b", "c", "d", "e")[i % 5] for i in range(len(day))]})
    p = project(tmp_path, frame.with_columns(cost=pl.int_range(pl.len()) % 7))
    r = p.chart("t", "day:month", colour="team", kind="area")["result"]
    assert len(r["places"]) == 12 and [s["name"] for s in r["series"]] == ["a", "b", "c", "All others"]
    assert sum(sum(s["values"]) for s in r["series"]) == frame.height
    assert all(s["values"][4] == 0 for s in r["series"]) and not r["unfinished"]
    r = p.chart("t", "day:month", "cost", "team", summary="sum", kind="area", options={"parts": "share"})[
        "result"
    ]
    assert r["share"] and sum(sum(s["values"]) for s in r["series"]) == sum(i % 7 for i in range(len(day)))
    with pytest.raises(PipelineError, match="Area chart: this needs"):
        p.chart("t", "day:month", "cost", "team", summary="mean", kind="area")


def test_a_slope_leaves_out_months_that_are_not_complete(tmp_path):
    day = days("2024-01-20", 132) * 2  # to the last day of May
    team = ["a"] * 132 + ["b"] * 132
    value = [float(d.month) for d in day[:132]] + [10.0 - d.month for d in day[132:]]
    p = project(tmp_path, pl.DataFrame({"day": day, "team": team, "v": value}))
    r = p.chart("t", "day:month", "v", "team", kind="slope")["result"]
    assert r["ends"] == ["Feb 2024", "May 2024"]
    assert {one["name"]: one["values"] for one in r["lines"]} == {"a": [2, 5], "b": [8, 5]}
    assert "not complete are left out" in " ".join(r["notes"])
    with pytest.raises(PipelineError, match="two whole periods"):
        p.chart("t", "day:year", "v", "team", kind="slope")


def test_two_dots_are_the_figures_of_the_two_groups_or_numbers(tmp_path):
    frame = pl.DataFrame(
        {
            "site": ["x"] * 20 + ["y"] * 20 + ["z"] * 6,
            "arm": (["new", "old"] * 20) + ["new"] * 6,
            "a": [float(i) for i in range(46)],
            "b": [2.0 * i for i in range(46)],
        }
    )
    p = project(tmp_path, frame)
    r = p.chart("t", "site", "a", "arm", kind="gaps")["result"]
    assert r["ends"] == ["arm = new", "arm = old"]
    found = {g["name"]: g for g in r["groups"]}
    assert found["x"]["values"] == [9, 10] and found["x"]["n"] == [10, 10]
    assert found["z"]["values"] == [42.5, None]  # no rows is not a zero
    drawn = p.chart("t", "site", "a", also="b", kind="gaps")
    assert drawn["settings"]["also"] == "b"
    assert {g["name"]: g["values"] for g in drawn["result"]["groups"]}["x"] == [9.5, 19]
    assert "Largest gap: site = z, 42.5 to 85" in drawn["result"]["sentence"]
    r = p.chart("t", "site", kind="lollipop", options={"order": "name"})["result"]
    assert [(g["name"], g["values"]) for g in r["groups"]] == [("x", [20]), ("y", [20]), ("z", [6])]


def test_the_two_dots_are_the_groups_that_somebody_chose(tmp_path):
    frame = pl.DataFrame(
        {
            "site": ["x", "y"] * 30,
            "arm": ["new"] * 20 + ["old"] * 20 + ["mid"] * 16 + ["rare"] * 4,
            "code": [1] * 20 + [2] * 20 + [3] * 20,
            "a": [float(i) for i in range(60)],
        }
    )
    p = project(tmp_path, frame)
    dots = {"dots": ["rare", "new"]}
    drawn = p.chart("t", "site", "a", "arm", kind="gaps", options=dots)
    assert drawn["result"]["ends"] == ["arm = rare", "arm = new"]  # in the order that was asked for
    assert {g["name"]: g["values"] for g in drawn["result"]["groups"]} == {"x": [57, 9], "y": [58, 10]}
    assert drawn["settings"]["options"] == dots and not any("largest" in n for n in drawn["result"]["notes"])

    # A filter that takes one of them away leaves its dot without a value. A name that nobody has is refused.
    r = p.chart("t", "site", "a", "arm", kind="gaps", options=dots, where="a < 30")["result"]
    assert r["groups"][0]["values"][0] is None and "No row has arm = rare here." in r["notes"]
    with pytest.raises(PipelineError, match=r"arm has no value 'nwe'.*mid, new, old, rare"):
        p.chart("t", "site", "a", "arm", kind="gaps", options={"dots": ["nwe", "old"]})
    for wrong in (["new"], ["new", "new"], "ab"):
        with pytest.raises(PipelineError, match="two different values"):
            p.chart("t", "site", "a", "arm", kind="gaps", options={"dots": wrong})

    # What was saved under a code still holds after the code got a name.
    looks = {"3": {"colour": "#aa3355"}}
    chosen = p.chart("t", "site", "a", "code", kind="gaps", options={"dots": [3, 1], "legend": looks})
    p.save_chart("codes", chosen)
    p.names("t", code={1: "one", 2: "two", 3: "three"})
    again = p.open_chart("codes")
    assert again["result"]["ends"] == ["code = three", "code = one"]
    assert again["settings"]["options"]["legend"] == {"three": {"colour": "#aa3355"}}


def test_colours_and_names_of_a_legend_are_kept_with_the_chart(tmp_path):
    p = project(tmp_path, pl.DataFrame({"site": ["x", "y"] * 9, "a": range(18), "b": range(18)}))
    looks = {"a": {"colour": "#aa3355", "name": "Before"}, "b": {"name": "After"}}
    drawn = p.chart("t", "site", "a", also="b", kind="gaps", options={"legend": looks})
    assert drawn["settings"]["options"]["legend"] == looks
    p.save_chart("both", drawn)
    from lowcodeml.chartmaker import renamed

    settings = renamed(p.open_chart("both")["settings"], {"a": "first"})
    assert settings["options"]["legend"] == {"first": looks["a"], "b": looks["b"]}
    assert p.chart("t", "site", options={"legend": {"Bars": {"colour": "#aa3355"}}})["settings"]["options"]
    for wrong in (
        {"a": {"colour": "red;x"}},
        {"a": {"name": "n" * 81}},
        {"a": {"size": 3}},
        {"a": "red"},
        [1],
    ):
        with pytest.raises(PipelineError, match=r"legend|colour of|name of"):
            p.chart("t", "site", options={"legend": wrong})


@pytest.mark.parametrize(
    "answers",
    [
        ["strongly disagree", "disagree", "neutral", "agree", "strongly agree"],
        ["Very unhappy", "unhappy", "undecided", "satisfied", "Very satisfied"],
        ["never", "rarely", "sometimes", "often", "always"],
        ["1", "2", "3", "4", "5"],
    ],
)
def test_answers_stand_in_the_order_of_their_scale(tmp_path, answers):
    counts = [1, 2, 4, 5, 8]
    said = [a for a, n in zip(answers, counts, strict=True) for _ in range(n)]
    p = project(tmp_path, pl.DataFrame({"team": ["a"] * 20, "said": said[::-1]}))
    r = p.chart("t", "team", colour="said", kind="lean")["result"]
    assert r["answers"] == answers and r["middle"] == answers[2]
    [group] = r["groups"]
    assert group["shares"] == pytest.approx([n / 20 for n in counts])
    assert (group["left"], group["right"]) == pytest.approx((0.15, 0.65))
    # The order of names is said when the words do not tell, and one end of a scale is no middle.
    with pytest.raises(PipelineError, match="on each side"):
        p.chart("t", "team", colour="said", kind="lean", options={"middle": answers[0]})


def test_words_that_are_no_scale_are_said(tmp_path):
    p = project(
        tmp_path, pl.DataFrame({"team": ["a", "b"] * 10, "said": ["tea", "milk", "juice", "water"] * 5})
    )
    r = p.chart("t", "team", colour="said", kind="lean")["result"]
    assert r["middle"] is None and "order of their names" in " ".join(r["notes"])
    assert all(g["left"] + g["right"] == pytest.approx(1) for g in r["groups"])


def test_bubbles_refuse_what_has_no_area(tmp_path):
    rng = np.random.default_rng(0)
    frame = pl.DataFrame({"name": [f"n{i}" for i in range(25)], **{c: rng.normal(9, 1, 25) for c in "abc"}})
    p = project(tmp_path, frame.with_columns(d=pl.col("c") - 9))
    r = p.chart("t", "a", "b", "name", also="c", kind="bubbles")["result"]
    assert r["named"] and len(r["points"]) == 25
    sizes = [q["c"] for q in r["points"]]
    assert sizes == sorted(sizes, reverse=True)  # small ones are drawn last
    assert p.chart("t", "a", "b", kind="bubbles")["settings"]["also"] == "c"  # the first other number
    with pytest.raises(PipelineError, match="below zero"):
        p.chart("t", "a", "b", also="d", kind="bubbles")


def test_a_day_without_rows_is_no_zero(tmp_path):
    day = days("2016-03-01", 3000)
    p = project(tmp_path, pl.DataFrame({"day": day + day[-1:], "v": [0.0] + [1.0] * 2999 + [3.0]}))
    r = p.chart("t", "day", "v", kind="calendar", where='day != date("2024-01-01")')["result"]
    assert "2024-01-01" not in [d for d, *_ in r["days"]] and "1 day has no rows" in " ".join(r["notes"])
    assert r["days"][0][0] == "2017-01-01" and "last 8 years" in " ".join(r["notes"])
    assert r["days"][-1][1:] == [2, 2] and str(day[-1]) in r["sentence"]


def test_a_treemap_keeps_the_whole(tmp_path):
    rng = np.random.default_rng(1)
    n = 5000
    frame = pl.DataFrame(
        {"a": [f"a{i}" for i in rng.zipf(1.5, n) % 7], "b": [f"b{i}" for i in rng.zipf(1.3, n) % 90]}
    )
    p = project(tmp_path, frame.with_columns(v=pl.lit(2.0), low=pl.lit(-1.0)))
    for asked in (
        {"across": "b"},
        {"across": "a", "colour": "b"},
        {"across": "a", "colour": "b", "up": "v", "summary": "sum"},
    ):
        r = p.chart("t", **asked, kind="treemap")["result"]
        assert (
            sum(f["value"] for f in r["fields"])
            == pytest.approx(r["total"])
            == n * (2 if "up" in asked else 1)
        )
        assert len(r["fields"]) <= 60 and sum(f["rows"] for f in r["fields"]) == n
        assert any(f.get("more") for f in r["fields"])
    assert r["groups"][-1] == "All others" and len(r["groups"]) == 4
    with pytest.raises(PipelineError, match="below zero"):
        p.chart("t", "a", "low", summary="sum", kind="treemap")


def test_a_pie_has_five_shares_and_all_others(tmp_path):
    many = [f"city {i}" for i in range(9) for _ in range(9 - i)]
    p = project(tmp_path, pl.DataFrame({"city": many, "few": ["a", "b", "b"] * 15, "low": [-1.0] * 45}))
    r = p.chart("t", "city", kind="pie")["result"]
    assert [(f["name"], f["value"]) for f in r["fields"]] == [
        *((f"city {i}", 9 - i) for i in range(5)),
        ("All others", 10),
    ]
    assert r["fields"][-1]["more"] == 4 and r["total"] == 45
    assert r["notes"][0].endswith("easier to see in a bar chart.") and "4 smaller shares" in r["notes"][1]
    r = p.chart("t", "few", kind="donut")["result"]
    assert [(f["name"], f["value"]) for f in r["fields"]] == [("b", 30), ("a", 15)] and len(r["notes"]) == 1
    # Shares below zero, and averages, are no parts of a whole.
    for asked in ({"up": "low", "summary": "sum"}, {"up": "low", "summary": "mean"}):
        with pytest.raises(PipelineError):
            p.chart("t", "few", **asked, kind="pie")


def test_hundreds_of_tiny_shares_are_no_circle(tmp_path):
    p = project(
        tmp_path, pl.DataFrame({"v": [f"v{i}" for i in range(600)], "w": [f"w{i}" for i in range(150)] * 4})
    )
    for kind in ("pie", "donut", "treemap"):
        with pytest.raises(PipelineError, match=r"No value of v makes up 0\.5% or more, .* bar chart"):
            p.chart("t", "v", kind=kind)
    # Few can be seen, and none of them is said to be 0%.
    assert "makes up 0.7% of all rows" in p.chart("t", "w", kind="pie")["result"]["sentence"]
    assert p.chart("t", "v", kind="bars")["result"]["rows"]


def test_a_matrix_has_every_pair(tmp_path):
    x = np.random.default_rng(2).normal(size=(1000, 4))
    x[:, 1] += 2 * x[:, 0]
    frame = pl.DataFrame(x, schema=["a", "b", "c", "d"]).with_columns(
        a=pl.when(pl.int_range(pl.len()) < 100).then(None).otherwise("a"), label=pl.lit("x")
    )
    p = project(tmp_path, frame)
    r = p.chart("t", kind="matrix")["result"]
    assert r["columns"] == ["a", "b", "c", "d"] and len(r["pairs"]) == 6 and len(r["points"]) == 200
    first = r["pairs"][0]
    both = frame.drop_nulls()
    assert first["value"] == pytest.approx(both.select(pl.corr("a", "b", method="spearman")).item())
    assert first["rows"] == 900 and sum(r["spread"][1]["counts"]) == 1000
    assert r["sentence"].startswith("a and b go together most")
    with pytest.raises(PipelineError, match="3 to 5 numbers"):
        p.chart("t", kind="matrix", columns=["a", "b"])
