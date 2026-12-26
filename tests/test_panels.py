"""Small multiples: the same chart for each group, where the same place means the same in every panel."""

import numpy as np
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import PipelineError
from lowcodeml.chartmaker import IN_PANELS, PANELS

N = 2400


@pytest.fixture
def project(tmp_path):
    rng = np.random.default_rng(3)
    region = rng.choice(["north", "south", "east", None], N, p=[0.5, 0.3, 0.15, 0.05])
    plan = rng.choice(["basic", "plus", "team", "trial"], N, p=[0.4, 0.3, 0.2, 0.1])
    plan = np.where((region == "east") & (plan == "plus"), "basic", plan)  # nobody in the east has "plus"
    age = rng.normal(40, 9, N)
    pl.DataFrame(
        {
            "day": pl.Series(np.datetime64("2024-01-01") + rng.integers(0, 300, N)).cast(pl.Date),
            "region": region.tolist(),
            "plan": plan.tolist(),
            "channel": rng.choice(["web", "shop"], N).tolist(),
            "shop": [f"shop {i:02}" for i in np.minimum(rng.geometric(0.12, N), 20)],
            "phase": rng.integers(1, 4, N),
            "age": age,
            "spent": age * 2 + rng.normal(0, 10, N),
        }
    ).write_parquet(tmp_path / "t.parquet")
    p = lc.create(tmp_path / "p")
    p.add(tmp_path / "t.parquet", "t")
    return p


ASKED = {
    "line": {"across": "day:month", "colour": "plan"},
    "bars": {"across": "plan"},
    "beside": {"across": "plan", "colour": "channel"},
    "stacked": {"across": "plan", "colour": "channel"},
    "share": {"across": "plan", "colour": "channel"},
    "histogram": {"across": "age", "colour": "plan"},
    "curve": {"across": "age", "colour": "plan"},
    "cumulative": {"across": "age"},
    "box": {"across": "plan", "up": "spent"},
    "averages": {"across": "plan", "up": "spent"},
    "scatter": {"across": "age", "up": "spent"},
    "trend": {"across": "age", "up": "spent"},
    "smooth": {"across": "age", "up": "spent"},
    "distance": {"across": "age", "up": "spent"},
    "density": {"across": "age", "up": "spent"},
    "hexagons": {"across": "age", "up": "spent"},
    "contours": {"across": "age", "up": "spent"},
}


def rounded(value):
    """Threads add numbers up in any order, so the last digits differ."""
    if isinstance(value, dict):
        return {k: rounded(v) for k, v in value.items()}
    if isinstance(value, list):
        return [rounded(v) for v in value]
    return float(f"{value:.9g}") if isinstance(value, float) else value


@pytest.mark.parametrize("kind", IN_PANELS)
def test_every_kind_can_be_drawn_for_each_group(project, kind):
    drawn = project.chart("t", **ASKED[kind], kind=kind, panels="region")
    panels = drawn["result"]["panels"]
    assert [p["name"] for p in panels] == ["north", "south", "east", "(blank)"]
    assert sum(p["rows"] for p in panels) == N
    assert all(p["sentence"] for p in panels)
    assert drawn["settings"]["panels"] == "region"
    # The settings draw the same again.
    again = {k: v for k, v in drawn["settings"].items() if k != "rules"}
    assert rounded(project.chart("t", **again)["result"]) == rounded(drawn["result"])


@pytest.mark.parametrize("kind", ["beside", "stacked", "box", "averages"])
def test_a_label_without_rows_keeps_its_place(project, kind):
    drawn = project.chart("t", **ASKED[kind], kind=kind, panels="region")["result"]
    places = [g["name"] for g in drawn["groups"]]
    for panel in drawn["panels"]:
        assert [g["name"] for g in panel["result"]["groups"]] == places
        if kind in ("beside", "stacked"):
            assert panel["result"]["series"] == drawn["series"]
    east = drawn["panels"][2]["result"]["groups"][places.index("plus")]
    assert not (east.get("total") or any(np.atleast_1d(east["rows"])))


def test_bars_count_the_rows_of_their_group(project):
    drawn = project.chart("t", "plan", panels="region")["result"]
    order = [r["plan"] for r in drawn["rows"]]
    for panel in drawn["panels"]:
        assert [r["plan"] for r in panel["result"]["rows"]] == order
        assert sum(r["rows"] for r in panel["result"]["rows"]) == panel["rows"]
    assert drawn["panels"][2]["result"]["rows"][order.index("plus")]["rows"] == 0


def test_the_colours_mean_the_same_in_every_panel(project):
    drawn = project.chart("t", "day:month", colour="plan", panels="region")["result"]
    whole = {line["name"] for line in drawn["lines"]}
    assert whole == {"basic", "plus", "team"}
    for panel in drawn["panels"]:
        assert [line["name"] for line in panel["result"]["lines"]] == [n["name"] for n in drawn["lines"]]
        assert panel["result"]["places"] == drawn["places"]


def test_only_the_largest_groups_are_drawn_and_it_is_said(project):
    result = project.chart("t", "age", panels="shop")["result"]
    assert len(result["panels"]) == PANELS
    assert any("12 largest of 20 values of shop" in n for n in result["notes"])


def test_numbers_and_periods_keep_their_order(project):
    assert [p["name"] for p in project.chart("t", "age", panels="phase")["result"]["panels"]] == [
        "1",
        "2",
        "3",
    ]


@pytest.mark.parametrize(
    "asked, words",
    [
        ({"across": "plan", "kind": "treemap", "panels": "region"}, "cannot be drawn in panels"),
        ({"across": "plan", "panels": "plan"}, "another column"),
        ({"across": "plan", "panels": "nothing"}, "not a label"),
        ({"across": "day:month", "panels": "day"}, "not a label"),
        ({"across": "plan", "panels": "age"}, "not a label"),
    ],
)
def test_what_cannot_be_panels_says_why(project, asked, words):
    with pytest.raises(PipelineError, match=words):
        project.chart("t", **asked)


@pytest.mark.parametrize("kind", ["histogram", "density", "hexagons"])
def test_the_fields_of_all_panels_are_those_of_the_whole(project, kind):
    asked = {k: v for k, v in ASKED[kind].items() if k != "colour"}
    drawn = project.chart("t", **asked, kind=kind, panels="region")["result"]
    parts = [p["result"] for p in drawn["panels"]]
    if kind == "histogram":
        assert np.sum([p["counts"] for p in parts], axis=0).tolist() == drawn["counts"]
        return
    added = {}
    for x, y, rows in (cell for p in parts for cell in p["cells"]):
        added[round(x, 6), round(y, 6)] = added.get((round(x, 6), round(y, 6)), 0) + rows
    assert added == {(round(x, 6), round(y, 6)): rows for x, y, rows in drawn["cells"]}
    assert len({p["fullest"] for p in parts}) == 1


def test_axes_of_their_own_are_said(project):
    drawn = project.chart("t", "age", panels="region", options={"axes": "own"})
    assert drawn["settings"]["options"] == {"axes": "own"}
    assert "axes of its own" in drawn["result"]["notes"][0]


def test_a_filter_counts_in_every_panel(project):
    result = project.chart("t", "plan", panels="region", where="channel == 'web'")["result"]
    full = project.chart("t", "plan", panels="region")["result"]
    assert 0 < sum(r["rows"] for r in result["panels"][0]["result"]["rows"]) < full["panels"][0]["rows"]


@pytest.mark.parametrize("kind", ["scatter", "distance", "box"])
def test_panels_together_draw_no_more_than_one_chart(tmp_path, kind):
    rng = np.random.default_rng(0)
    long = {"x": rng.standard_t(2, 30_000), "y": rng.normal(size=30_000)}
    groups = {"g": [f"g{i}" for i in rng.integers(0, 12, 30_000)], "h": rng.choice(["a", "b", "c"], 30_000)}
    pl.DataFrame(long | groups).write_parquet(tmp_path / "t.parquet")
    p = lc.create(tmp_path / "p")
    p.add(tmp_path / "t.parquet")
    asked = {"across": "h", "up": "x"} if kind == "box" else {"across": "x", "up": "y"}
    r = p.chart("t", **asked, kind=kind, panels="g")["result"]
    held = [q["result"]["groups"] if kind == "box" else [q["result"]] for q in r["panels"]]
    assert 2000 < sum(len(one["points"]) for panel in held for one in panel) <= 2700
    assert "Each panel draws at most 225 single rows, chosen at random." in r["notes"]
