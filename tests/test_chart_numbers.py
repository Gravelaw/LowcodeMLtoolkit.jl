"""The numbers behind the everyday charts, against values worked out elsewhere, and that no row gets lost."""

from datetime import datetime

import numpy as np
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import PipelineError, store_files
from lowcodeml.charts import averages, boxes, class_edges, crossing, density, grouped_bars, histogram
from lowcodeml.stats import compare_groups

# Miles per gallon, cylinders and gears of the 32 cars of the magazine Motor Trend, 1974 (`mtcars` in R).
MPG = [21, 21, 22.8, 21.4, 18.7, 18.1, 14.3, 24.4, 22.8, 19.2, 17.8, 16.4, 17.3, 15.2, 10.4, 10.4, 14.7, 32.4, 30.4,
       33.9, 21.5, 15.5, 15.2, 13.3, 19.2, 27.3, 26, 30.4, 15.8, 19.7, 15, 21.4]  # fmt: skip
CYL = [6, 6, 4, 6, 8, 6, 8, 4, 4, 6, 6, 8, 8, 8, 8, 8, 8, 4, 4, 4, 4, 8, 8, 8, 8, 4, 4, 4, 8, 6, 8, 4]
GEAR = [4, 4, 4, 3, 3, 3, 3, 4, 4, 4, 4, 3, 3, 3, 3, 3, 3, 4, 4, 4, 3, 3, 3, 3, 3, 4, 5, 5, 5, 5, 5, 4]
CARS = pl.DataFrame({"mpg": [float(v) for v in MPG], "cyl": CYL, "gear": GEAR})


def store(tmp_path, frame: pl.DataFrame):
    p = lc.create(tmp_path / "charts")
    frame.write_parquet(tmp_path / "t.parquet")
    p.add(tmp_path / "t.parquet", "t")
    return p.store


@pytest.fixture
def cars(tmp_path):
    return store(tmp_path, CARS)


@pytest.fixture
def mixed(tmp_path):
    """Blanks, a value that is no number, labels of every kind and five regions."""
    rng = np.random.default_rng(5)
    n = 3000
    amount = pl.Series(rng.normal(50, 12, n)).to_frame("a").with_row_index()
    amount = amount.select(
        pl.when(pl.col("index") % 10 == 0)
        .then(None)
        .when(pl.col("index") == 7)
        .then(float("inf"))
        .otherwise("a")
    )
    region = rng.choice(["north", "south", "east", "west", "far"], n, p=[0.4, 0.25, 0.15, 0.15, 0.05])
    return store(
        tmp_path,
        pl.DataFrame(
            {
                "amount": amount.to_series(),
                "region": pl.Series(region)
                .to_frame("r")
                .select(pl.when(pl.col("r") != "far").then("r"))
                .to_series(),
                "member": rng.random(n) < 0.3,
                "visits": rng.poisson(2, n),
                "town": rng.integers(0, 60, n),
                "day": pl.Series(np.datetime64("2024-01-01") + rng.integers(0, 90, n)).cast(pl.Date),
            }
        ),
    )


def test_the_box_of_the_cars(cars):
    [box] = boxes(cars, "t", "mpg")["groups"]
    assert [box["q1"], box["median"], box["q3"]] == pytest.approx([15.425, 19.2, 22.8])
    assert (box["low"], box["high"], box["beyond"]) == (10.4, 32.4, 1)
    assert [v for v, unusual in box["points"] if unusual] == [33.9]
    r = boxes(cars, "t", "mpg", "cyl")
    assert [(g["name"], g["rows"], g["median"]) for g in r["groups"]] == [
        ("4", 11, 26), ("6", 7, pytest.approx(19.7)), ("8", 14, pytest.approx(15.2)),
    ]  # fmt: skip
    assert "highest for cyl = 4 (26) and lowest for cyl = 8 (15.2)" in r["sentence"]


def test_a_histogram_has_classes_that_people_count_in(cars):
    r = histogram(cars, "t", "mpg")
    assert r["edges"] == [10, 15, 20, 25, 30, 35]
    assert r["counts"] == np.histogram(MPG, r["edges"])[0].tolist()
    # Without rounding, the rule of Freedman and Diaconis gives the six bars of NumPy.
    six = histogram(cars, "t", "mpg", bars=6)
    assert six["counts"] == np.histogram(MPG, bins="fd")[0].tolist()
    assert "between 15.43 and 22.8, with 19.2 in the middle" in r["sentence"]


@pytest.mark.parametrize("seed", range(40))
def test_the_rule_for_the_bars(seed):
    rng = np.random.default_rng(seed)
    n = int(rng.integers(2, 20_000))
    kind, scale = seed % 5, 10.0 ** rng.integers(-6, 7)
    values = [rng.normal(3, 1, n), rng.exponential(1, n), rng.standard_cauchy(n), rng.uniform(-1, 1, n),
              np.where(rng.random(n) < 0.9, 0.0, rng.random(n))][kind] * scale  # fmt: skip
    whole = bool(seed % 2)
    if whole:
        values = np.round(values * 50 / scale)
    edges = class_edges(values, whole)
    assert np.histogram(values, edges)[0].sum() == n
    assert np.allclose(np.diff(edges), edges[1] - edges[0])
    if values.min() < values.max():
        assert len(edges) - 1 <= 101
        assert len(edges) - 1 >= 4 or (whole and edges[1] - edges[0] == 1)
    if whole:
        assert (edges % 1 == 0.5).all()


@pytest.mark.parametrize("values", [[3.0], [0.0, 0.0], [-2.0, -2.0], [0.1, 0.2, 0.3], [1e15, 1e15 + 2]])
def test_very_few_values_get_a_histogram_too(values):
    edges = class_edges(np.array(values), False)
    assert np.histogram(values, edges)[0].sum() == len(values)


def test_every_row_is_counted_once(mixed):
    r = histogram(mixed, "t", "amount")
    assert sum(r["counts"]) == r["used"] == 3000 - 300 - 1 and r["blank"] == 301
    split = histogram(mixed, "t", "amount", by="region")
    assert [g["name"] for g in split["groups"]] == ["north", "south", "west"]
    assert sum(g["rows"] for g in split["groups"]) + split["left_out_rows"] == split["used"]
    assert all(sum(g["counts"]) == g["rows"] for g in split["groups"])
    assert "(blank)" in split["left_out"]

    r = boxes(mixed, "t", "amount", "town")
    assert len(r["groups"]) == 30 and r["left_out_count"] == 30
    assert sum(g["rows"] for g in r["groups"]) + r["left_out_rows"] + r["blank"] == 3000
    for g in r["groups"]:
        assert len(g["points"]) == (g["rows"] if g["all_points"] else g["beyond"])
        assert g["beyond"] == sum(unusual for _, unusual in g["points"])
    blank = next(g for g in boxes(mixed, "t", "amount", "region")["groups"] if g["name"] == "(blank)")
    assert blank["rows"] > 100

    r = density(mixed, "t", "amount", "visits")
    assert sum(n for _, _, n in r["cells"]) == r["used"] == 2699 and r["blank"] == 301
    assert all(0 <= i < len(r["x_edges"]) - 1 and 0 <= j < len(r["y_edges"]) - 1 for i, j, _ in r["cells"])


def test_bars_of_two_labels_add_up(mixed):
    beside = grouped_bars(mixed, "t", "member", "region")
    assert beside["series"] == ["north", "south", "west"]
    assert [g["name"] for g in beside["groups"]] == ["no", "yes"]
    drawn = sum(sum(g["rows"]) for g in beside["groups"])
    assert drawn + beside["left_out_rows"] == 3000 and beside["left_out_count"] == 2
    assert "Not drawn" in beside["notes"][0]

    stacked = grouped_bars(mixed, "t", "member", "region", form="share")
    assert stacked["series"][-1] == "All others" and stacked["left_out_rows"] == 0
    assert sum(g["total"] for g in stacked["groups"]) == 3000
    assert all(sum(g["values"]) == g["total"] for g in stacked["groups"])

    total = grouped_bars(mixed, "t", "town", "region", how="sum", value="visits", form="stacked")
    frame = store_files.read(next(mixed.path.glob("data/*/view-*[!n]")))
    want = dict(frame.group_by("town").agg(pl.col("visits").sum()).iter_rows())
    assert {int(g["name"]): g["total"] for g in total["groups"]} == {int(g["name"]): want[int(g["name"])] for g in total["groups"]}  # fmt: skip
    mean = grouped_bars(mixed, "t", "member", "region", how="mean", value="visits")
    i = mean["series"].index("north")
    north = frame.filter((pl.col("region") == "north") & pl.col("member"))["visits"].mean()
    assert mean["groups"][1]["values"][i] == pytest.approx(north)


def test_numbers_as_labels_keep_their_order(cars):
    r = grouped_bars(cars, "t", "gear", "cyl")
    assert r["series"] == ["4", "6", "8"] and [g["name"] for g in r["groups"]] == ["3", "4", "5"]
    assert r["groups"][0]["values"] == [1, 2, 12]
    assert r["sentence"] == "The largest bar is gear = 3 with cyl = 8: 12."


def test_a_part_of_a_chart_gets_finer_classes(mixed):
    whole = histogram(mixed, "t", "amount")
    part = histogram(mixed, "t", "amount", within={"x": [48, 52]})
    assert part["edges"][1] - part["edges"][0] < whole["edges"][1] - whole["edges"][0]
    assert part["edges"][0] <= 48 and part["edges"][-1] >= 52
    grid = density(mixed, "t", "amount", "visits", within={"x": [48, 52], "y": None})
    assert grid["x_edges"][1] - grid["x_edges"][0] < 0.11
    assert grid["usable"] == 2699 > grid["used"] == sum(n for _, _, n in grid["cells"])


def test_whole_numbers_get_equal_fields(tmp_path):
    """72 possible values on 50 fields would make stripes, if some fields held two values and others one."""
    s = store(
        tmp_path, pl.DataFrame({"a": [i % 72 for i in range(7200)], "b": [i // 72 for i in range(7200)]})
    )
    r = density(s, "t", "a", "b")
    inner = [n for i, j, n in r["cells"] if i < len(r["x_edges"]) - 2 and j < len(r["y_edges"]) - 2]
    assert set(inner) == {4}


@pytest.mark.parametrize(
    ("call", "words"),
    [
        (lambda s: histogram(s, "t", "region"), "is not a number"),
        (lambda s: histogram(s, "t", "amount", by="day"), "is a date"),
        (lambda s: histogram(s, "t", "amount", bars=0), "from 1 to 100"),
        (lambda s: histogram(s, "t", "amount", within={"x": [3, 3]}), "lowest and a highest"),
        (lambda s: histogram(s, "t", "amount", by="amount"), "another column"),
        (lambda s: boxes(s, "t", "amount", "none"), "No column named"),
        (lambda s: boxes(s, "t", "amount", where="visits > 900"), "No rows match"),
        (lambda s: grouped_bars(s, "t", "region", "region"), "two different"),
        (
            lambda s: grouped_bars(s, "t", "region", "member", how="mean", value="amount", form="stacked"),
            "add up",
        ),
        (lambda s: density(s, "t", "amount", "amount"), "two different"),
    ],
)
def test_what_cannot_be_drawn_says_why(mixed, call, words):
    with pytest.raises(PipelineError, match=words):
        call(mixed)


def test_totals_below_zero_are_not_stacked(tmp_path):
    s = store(
        tmp_path, pl.DataFrame({"a": ["x", "y"] * 5, "b": ["k", "k", "m", "m", "k"] * 2, "v": [-3, 1] * 5})
    )
    with pytest.raises(PipelineError, match="below zero"):
        grouped_bars(s, "t", "a", "b", how="sum", value="v", form="share")
    assert grouped_bars(s, "t", "a", "b", how="sum", value="v")["groups"][0]["values"][0] < 0


def test_a_small_group_shows_its_rows_and_no_box(tmp_path):
    s = store(tmp_path, pl.DataFrame({"v": [1.0, 2, 3, *range(1, 301)], "g": ["few"] * 3 + ["many"] * 300}))
    groups = {g["name"]: g for g in boxes(s, "t", "v", "g")["groups"]}
    assert groups["few"]["few"] and len(groups["few"]["points"]) == 3
    assert not groups["many"]["few"] and groups["many"]["points"] == []


def test_locked_test_rows_are_not_counted(split):
    r = histogram(split.store, "people", "income")
    assert r["used"] == r["scope"]["total"] < 400 and "left out" in r["scope"]["note"]
    assert boxes(split.store, "people", "income", "city")["used"] == r["used"]
    assert density(split.store, "people", "income", "branch")["used"] == r["used"]
    assert sum(g["total"] for g in grouped_bars(split.store, "people", "city", "left")["groups"]) == r["used"]


def test_a_code_among_the_numbers_is_named(tmp_path):
    s = store(tmp_path, pl.DataFrame({"score": [20.0 + i % 9 for i in range(200)] + [999.0] * 8}))
    assert "999" in histogram(s, "t", "score")["doubt"]


def test_averages_with_their_range(tmp_path):
    from test_stats import PLANTS

    s = store(tmp_path, PLANTS)
    r = averages(s, "t", "weight", "group")
    control = next(g for g in r["groups"] if g["name"] == "ctrl")
    assert [control["mean"], control["low"], control["high"]] == pytest.approx(
        [5.032, 4.615, 5.449], abs=5e-4
    )
    assert r["overall"] == pytest.approx(PLANTS["weight"].mean())
    assert "how sure each average is" in " ".join(r["notes"])
    wide = next(
        g for g in averages(s, "t", "weight", "group", shows="spread")["groups"] if g["name"] == "ctrl"
    )
    assert wide["high"] - wide["mean"] == pytest.approx(0.58309, abs=1e-5)


def test_averages_of_shares_and_periods(mixed):
    r = averages(mixed, "t", "member", "region")
    assert r["figure"] == "share of yes" and all(
        0 <= g["low"] < g["mean"] < g["high"] <= 1 for g in r["groups"]
    )
    with pytest.raises(PipelineError, match="a share and no spread"):
        averages(mixed, "t", "member", "region", shows="spread")
    months = averages(mixed, "t", "visits", "day:month")
    assert months["timed"] and [g["name"] for g in months["groups"]] == ["Jan 2024", "Feb 2024", "Mar 2024"]
    assert sum(g["rows"] for g in months["groups"]) == months["used"]


def test_wilson_and_one_row(tmp_path):
    s = store(
        tmp_path, pl.DataFrame({"g": ["a"] * 10 + ["b"], "yes": [True] * 2 + [False] * 9, "v": range(11)})
    )
    a = next(g for g in averages(s, "t", "yes", "g")["groups"] if g["name"] == "a")
    assert [a["low"], a["high"]] == pytest.approx([0.0567, 0.5098], abs=5e-5)  # 2 of 10
    r = averages(s, "t", "v", "g")
    b = next(g for g in r["groups"] if g["name"] == "b")
    assert b["low"] is None and "1 group has one row, so no range." in r["notes"]


def test_many_steps_hold_the_shares_they_promise(tmp_path):
    values = np.random.default_rng(1).normal(size=1000)
    s = store(tmp_path, pl.DataFrame({"v": [*values, *range(20)], "g": ["large"] * 1000 + ["small"] * 20}))
    large, small = sorted(boxes(s, "t", "v", "g", steps=True)["groups"], key=lambda g: -g["rows"])
    assert len(large["steps"]) == 6 and small["steps"] == []  # log2(1000) is 9.97
    for k, (low, high) in enumerate(large["steps"]):
        assert [low, high] == pytest.approx(np.quantile(values, [0.5 ** (k + 2), 1 - 0.5 ** (k + 2)]))
    low, high = large["steps"][-1]
    assert large["beyond"] == ((values < low) | (values > high)).sum() == len(large["points"])


def test_hexagons_count_every_row_once_in_the_nearest_field(tmp_path):
    rng = np.random.default_rng(2)
    x, y = rng.normal(size=3000), rng.exponential(size=3000)
    r = density(store(tmp_path, pl.DataFrame({"x": x, "y": y})), "t", "x", "y", form="hexagons")
    assert sum(n for *_, n in r["cells"]) == r["used"] == 3000
    middles, (wide, tall) = np.array([c[:2] for c in r["cells"]]), r["field"]
    far = ((x[:, None] - middles[:, 0]) / wide) ** 2 + 3 * ((y[:, None] - middles[:, 1]) / tall) ** 2
    nearest = np.bincount(far.argmin(axis=1), minlength=len(middles))
    # Each hexagon has all rows for which it is the nearest. A few rows at the edge are nearer to an empty one.
    assert np.abs(nearest - [n for *_, n in r["cells"]]).sum() == 0
    part = density(
        store(tmp_path / "one", pl.DataFrame({"x": [1, 1], "y": [2, 2]})), "t", "x", "y", form="hexagons"
    )
    assert part["cells"] == [[1, 2, 2]]


def test_an_hour_without_rows_keeps_its_place(tmp_path):
    hours = [h for h in range(24) if h != 3]
    frame = pl.DataFrame(
        {
            "at": [datetime(2024, 5, d, h) for d in range(1, 15) for h in hours],
            "kwh": [float(h + d) for d in range(1, 15) for h in hours],
            "site": [("a", "b")[(h + d) % 2] for d in range(1, 15) for h in hours],
        }
    )
    s = store(tmp_path, frame)
    every = [str(h) for h in range(24)]
    box = boxes(s, "t", "kwh", "at:hour")
    assert [g["name"] for g in box["groups"]] == every and box["groups"][3]["rows"] == 0
    assert "fewer than" not in " ".join(box["notes"])
    mean = averages(s, "t", "kwh", "at:hour")
    assert [g["name"] for g in mean["groups"]] == every and mean["groups"][3]["mean"] is None
    assert not [n for n in mean["notes"] if "no range" in n]
    bars = grouped_bars(s, "t", "at:hour", "site")
    assert [g["name"] for g in bars["groups"]] == every and bars["groups"][3]["values"] == [None, None]
    cells = crossing(s, "t", "at:hour", "site", how="mean", value="kwh")
    assert cells["row_names"] == every and cells["values"][3] == [None, None]
    assert next(g["name"] for g in averages(s, "t", "kwh", "at:weekday")["groups"]) == "Monday"


def test_one_average_has_one_range(cars):
    chart = {g["name"]: (g["low"], g["high"]) for g in averages(cars, "t", "mpg", "cyl")["groups"]}
    test = {str(g["group"]): (g["low"], g["high"]) for g in compare_groups(cars, "t", "mpg", "cyl")["groups"]}
    assert test.keys() == chart.keys()
    for name, ends in chart.items():
        assert test[name] == pytest.approx(ends)


def test_a_range_over_repeated_rows_says_that_it_is_too_short(tmp_path):
    p = lc.create(tmp_path / "demo")
    rows = {
        "video_id": [f"v{i % 100}" for i in range(400)],
        "arm": ["a", "b"] * 200,
        "x": [float(i % 7) for i in range(400)],
    }
    pl.DataFrame(rows).write_parquet(tmp_path / "t.parquet")
    p.add(tmp_path / "t.parquet")
    said = " ".join(p.averages("t", "x", "arm")["notes"])
    assert "400 rows have only 100 different values of video_id" in said
    assert "it can be far too short" in said and "p-value" not in said
