"""The chart builder: which kind fits, the names of other programs, and that a saved chart shows the table of today."""

import json
import time

import numpy as np
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import PipelineError
from lowcodeml.chartkinds import KINDS, LATER, LEFT_OUT, find_kind
from lowcodeml.chartmaker import delete_chart, save_chart, saved_charts
from lowcodeml.explore import WEEKDAYS

N = 3000


@pytest.fixture
def frame():
    rng = np.random.default_rng(0)
    start = np.datetime64("2024-01-04T00:00:00")  # a Thursday
    return pl.DataFrame(
        {
            "at": pl.Series(
                (start + rng.integers(0, 300 * 24, N).astype("timedelta64[h]")).astype("datetime64[ms]")
            ),
            "day": pl.Series(np.datetime64("2024-01-04") + rng.integers(0, 90, N)).cast(pl.Date),
            "amount": rng.normal(50, 10, N),
            "size": rng.normal(5, 1, N),
            "region": rng.choice(["north", "south", "east"], N),
            "shop": [f"shop {i}" for i in rng.integers(0, 9, N)],
            "brand": [f"brand {i}" for i in rng.integers(0, 8, N)],
            "phase": rng.integers(1, 5, N),
            "bought": rng.random(N) < 0.4,
            "customer_id": range(N),
        }
    )


@pytest.fixture
def project(tmp_path, frame):
    frame.write_parquet(tmp_path / "t.parquet")
    p = lc.create(tmp_path / "p")
    p.add(tmp_path / "t.parquet", "t")
    return p


@pytest.mark.parametrize(
    "columns, kind",
    [
        ({"across": "at"}, "line"),
        ({"across": "amount"}, "histogram"),
        ({"across": "region"}, "bars"),
        ({"across": "phase"}, "bars"),
        ({"across": "at", "up": "amount"}, "line"),
        ({"across": "at:month", "up": "amount", "colour": "region"}, "line"),
        ({"across": "region", "up": "amount"}, "box"),
        ({"across": "region", "up": "amount", "summary": "mean"}, "bars"),
        ({"across": "region", "up": "bought"}, "bars"),
        ({"across": "amount", "up": "size"}, "scatter"),
        ({"across": "region", "colour": "bought"}, "beside"),
        ({"across": "shop", "colour": "brand"}, "heatmap"),
        ({"across": "at:weekday", "colour": "at:hour"}, "heatmap"),
        ({"up": "amount"}, "histogram"),
        ({"across": "amount", "up": "size", "also": "phase"}, "bubbles"),
        ({"across": "region", "up": "amount", "also": "size"}, "gaps"),
    ],
)
def test_the_kind_that_is_suggested(project, columns, kind):
    drawn = project.chart("t", **columns)
    assert drawn["kind"] == drawn["suggested"] == kind and kind in drawn["kinds"]
    assert drawn["result"]["sentence"].endswith(".")
    # Every kind that is offered can be drawn, and its settings draw the same again.
    for other in drawn["kinds"]:
        first = project.chart("t", **columns, kind=other)
        settings = {k: v for k, v in first["settings"].items() if k != "rules"}
        again = project.chart("t", **settings)
        assert (
            again["settings"] == first["settings"]
            and again["result"]["sentence"] == first["result"]["sentence"]
        )


def test_many_points_become_a_grid(tmp_path):
    x = np.random.default_rng(1).normal(size=(20_000, 2))
    pl.DataFrame(x, schema=["a", "b"]).write_parquet(tmp_path / "t.parquet")
    p = lc.create(tmp_path / "p")
    p.add(tmp_path / "t.parquet", "t")
    assert p.chart("t", "a", "b")["kind"] == "density"
    assert p.chart("t", "a", "b", where="a > 0")["kind"] == "scatter"


def test_every_name_finds_a_kind():
    for key, kind in KINDS.items():
        for name in kind.names.split():
            assert key in [f["kind"] for f in find_kind(name)] or len(find_kind(name)) == 6, name
    for title, entry in [*LATER.items(), *LEFT_OUT.items()]:
        for name in entry[0].split():
            assert title in [f["title"] for f in find_kind(name)] or len(name) < 5, name
        assert entry[-1] in KINDS
    # What the libraries write, with and without their own beginning.
    for name, kind in {
        "sns.boxenplot": "steps",
        "px.strip": "strip",
        "violinplot": "violin",
        "go.Histogram2d": "density",
        "mark_circle": "scatter",
        "hexbin": "hexagons",
        "clustermap": "together",
        "px.pie": "pie",
        "doughnut": "donut",
        "sunburst": "treemap",
        "ecdfplot": "cumulative",
        "regplot": "trend",
        "residplot": "distance",
        "px.density_contour": "contours",
        "px.density_heatmap": "density",
        "pointplot": "averages",
        "countplot": "bars",
        "px.area": "area",
        "px.treemap": "treemap",
        "choropleth": "map",
        "mark_geoshape": "map",
        "pairplot": "matrix",
        "splom": "matrix",
        "likert": "lean",
        "dumbbell": "gaps",
        "lollipop": "lollipop",
        # The way people write them: another word for a chart, and more than one.
        "bar graph": "bars",
        "Bar charts": "bars",
        "pie graph": "pie",
        "pie charts": "pie",
        "error bars": "averages",
        "forest plot": "averages",
        "bubble plot": "bubbles",
        "box plots": "box",
        "line graph": "line",
        "heat map": "heatmap",
        "mark_point": "scatter",
        "horizontal bar chart": "bars",
        "Kernel nonsense": None,
        "": None,
    }.items():
        found = find_kind(name)
        assert (found[0]["kind"] if found else None) == kind, name
    assert find_kind("qq plot")[0]["title"] == "Quantile plot"
    assert [f["whole"] for f in find_kind("missing values")] == [False] and find_kind("pie graph")[0]["whole"]
    assert "Left out, because" in find_kind("radar")[0]["why"]


def test_what_does_not_fit_is_said(project):
    for asked, words in [
        ({"across": "region", "kind": "scatter"}, "this needs two numbers"),
        ({"across": "region", "kind": "radar"}, "Instead: Group clustermap"),
        ({"across": "region", "colour": "region"}, "another column for the colours"),
        ({"across": "day:hour"}, "no time of day"),
        ({"across": "region", "up": "shop"}, "not a number"),
        ({"across": "nothing"}, "No column named"),
        ({}, "Choose a column"),
        ({"across": "shop", "options": {"groups": 31}}, "1 to 30 groups"),
    ]:
        with pytest.raises(PipelineError, match=words):
            project.chart("t", **asked)
    assert project.chart("t", "region", kind="scatter", loose=True)["kind"] == "bars"
    said = project.chart("t", "region", "customer_id", summary="sum")["result"]["notes"]
    assert "customer_id seems to name the rows" in said[0]


def test_hours_and_weekdays_equal_a_plain_loop(project, frame):
    hours, days = {}, {}
    for at, amount in frame.select("at", "amount").iter_rows():
        hours.setdefault(at.hour, []).append(amount)
        days.setdefault(WEEKDAYS[at.weekday()], []).append(amount)
    drawn = project.chart("t", "at:hour", "amount", summary="mean")["result"]
    assert [r["at:hour"] for r in drawn["rows"]] == list(range(24))
    for row in drawn["rows"]:
        assert row["mean of amount"] == pytest.approx(np.mean(hours[row["at:hour"]]))
    week = project.chart("t", "at:weekday")["result"]
    assert [r["at:weekday"] for r in week["rows"]] == list(WEEKDAYS)
    assert [r["rows"] for r in week["rows"]] == [len(days[d]) for d in WEEKDAYS]
    assert "not a whole number of weeks" in " ".join(week["notes"])
    # An hour without rows keeps its place.
    morning = project.chart("t", "at:hour", where="hour(at) < 12")["result"]["rows"]
    assert len(morning) == 24 and all(r["rows"] == 0 for r in morning[12:])


def test_a_heatmap_counts_every_pair_and_puts_like_ones_together(tmp_path):
    rows = [(f"g{i}", f"k{j}") for i in range(8) for j in range(8) for _ in range(9 if i % 2 == j % 2 else 1)]
    pl.DataFrame(rows, schema=["g", "k"], orient="row").write_parquet(tmp_path / "t.parquet")
    p = lc.create(tmp_path / "p")
    p.add(tmp_path / "t.parquet", "t")
    r = p.chart("t", "g", colour="k")["result"]
    found = {
        (a, b): v
        for a, line in zip(r["row_names"], r["values"], strict=True)
        for b, v in zip(r["column_names"], line, strict=True)
    }
    assert found == {(a, b): rows.count((a, b)) for a, b in set(rows)}
    even = [int(name[1:]) % 2 for name in r["row_names"]]
    assert even in ([0] * 4 + [1] * 4, [1] * 4 + [0] * 4) and r["row_tree"]


def test_order_and_number_of_groups(project):
    few = project.chart("t", "shop", options={"order": "name", "groups": 4})["result"]
    first = [r["shop"] for r in few["rows"][:4]]
    whole = project.chart("t", "shop")["result"]["rows"]
    assert first == sorted(r["shop"] for r in whole[:4]) and few["most"] == 4 and len(few["rows"]) == 9
    boxes = project.chart("t", "shop", "amount", options={"groups": 4})["result"]
    assert len(boxes["groups"]) == 4 and "4 largest of 9 groups" in " ".join(boxes["notes"])


def test_a_saved_chart_is_its_settings_and_follows_the_table(project, tmp_path):
    drawn = project.chart("t", "at", "amount", colour="region")
    saved = project.save_chart("Sales over time", drawn)
    text = (project.store.path / "charts.json").read_text(encoding="utf-8")
    held = json.loads(text)
    assert held["revision"] == 1 and held["charts"][0]["settings"]["across"] == "at:month"
    assert held["charts"][0]["settings"]["rules"] == 2 and "places" not in text
    again = project.open_chart("sales over time")
    assert again["name"] == "Sales over time" and again["result"]["sentence"] == drawn["result"]["sentence"]
    for one, two in zip(drawn["result"]["rows"], again["result"]["rows"], strict=True):
        assert one["mean of amount"] == pytest.approx(two["mean of amount"]) and one["rows"] == two["rows"]

    # A cleaning step changes the chart the next time it is opened.
    project.steps("t", [{"op": "filter", "formula": 'region == "north"'}])
    later = project.open_chart("Sales over time")
    assert len(later["result"]["lines"]) == 1 and later["made_from"] != drawn["made_from"]

    store = project.store
    with pytest.raises(PipelineError, match="already"):
        project.save_chart("SALES over time", drawn)
    with pytest.raises(PipelineError, match="changed since"):
        save_chart(store, "Other", "t", {"across": "shop"}, revision=0)
    with pytest.raises(PipelineError, match="holds no numbers"):
        save_chart(store, "Other", "t", {"across": "shop", "result": {}})
    changed = save_chart(store, "By shop", "t", {"across": "shop"}, id=saved["id"], revision=1)
    assert changed["settings"]["kind"] == "bars" and [c["name"] for c in project.saved_charts()] == [
        "By shop"
    ]
    delete_chart(store, "By shop", revision=2)
    assert saved_charts(store) == {"revision": 3, "charts": []}
    with pytest.raises(PipelineError, match="none yet"):
        project.open_chart("By shop")


def test_ten_thousand_rows_draw_within_two_seconds(tmp_path):
    rng = np.random.default_rng(2)
    labels = [f"l{i}" for i in rng.integers(0, 20, 10_000)]
    data = {"x": rng.normal(size=10_000), "y": rng.normal(size=10_000), "a": labels, "b": labels[::-1]}
    pl.DataFrame(data).write_parquet(tmp_path / "t.parquet")
    p = lc.create(tmp_path / "p")
    p.add(tmp_path / "t.parquet", "t")
    p.chart("t", "x")
    for asked in (
        {"across": "x"},
        {"across": "x", "up": "y"},
        {"across": "a", "up": "x"},
        {"across": "a", "colour": "b"},
    ):
        for kind in p.chart("t", **asked)["kinds"]:
            start = time.perf_counter()
            p.chart("t", **asked, kind=kind)
            assert time.perf_counter() - start < 2, kind


def test_the_command(project, capsys):
    from lowcodeml.cli import main

    here = ["-p", str(project.store.path)]
    assert main(["chart", *here, "t", "--across", "region", "--up", "amount", "--save", "Amounts"]) == 0
    out = capsys.readouterr().out
    assert (
        "Box plot: The middle value of amount" in out
        and "saved as Amounts" in out
        and "other kinds: Bar chart" in out
    )
    assert main(["chart", *here, "--list"]) == 0
    assert "Amounts: box of t" in capsys.readouterr().out
    assert main(["chart", *here, "--open", "Amounts", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["kind"] == "box"
    assert main(["chart", *here, "--find", "boxenplot"]) == 0
    assert "Boxen plot (steps)" in capsys.readouterr().out
    assert main(["chart", *here]) != 0


def test_an_unknown_option_is_refused(tmp_path):
    p = lc.create(tmp_path / "p")
    pl.DataFrame({"a": np.arange(90.0), "b": np.arange(90.0) % 7, "third": 1.0}).write_parquet(
        tmp_path / "t.parquet"
    )
    p.add(tmp_path / "t.parquet")
    with pytest.raises(PipelineError, match="Unknown option 'size'"):
        p.chart("t", "a", "b", kind="bubbles", options={"size": "third"})
    drawn = p.chart("t", "a", kind="histogram", options={"smoothing": 2})
    assert (
        drawn["result"]["notes"][-1]
        == "Not used: smoothing. A chart of the kind histogram has no such option."
    )
