"""Charts of shapes: against SciPy, published numbers of the Motor Trend cars, and what the lines promise to hold."""

import math

import numpy as np
import polars as pl
import pytest
import scipy
from test_describe import MPG
from test_stats import table

from lowcodeml import shapes
from lowcodeml.portable import PipelineError

WT = "2.62 2.875 2.32 3.215 3.44 3.46 3.57 3.19 3.15 3.44 3.44 4.07 3.73 3.78 5.25 5.424 5.345 2.2 1.615 1.835 2.465 3.52 3.435 3.84 3.845 1.935 2.14 1.513 3.17 2.77 3.57 2.78"
CARS = pl.DataFrame({"mpg": [float(v) for v in MPG.split()], "wt": [float(v) for v in WT.split()]})


@pytest.mark.parametrize("rows", [32, 5000])
def test_the_curve_is_that_of_scipy(rows):
    values = np.random.default_rng(2).gamma(3, 2, rows)
    low, high = values.min(), values.max()
    mine = shapes.density_of(values, low, high, mirrored=False)
    width = shapes._width(values, 1) / values.std(ddof=1)
    theirs = scipy.stats.gaussian_kde(values, width)(np.linspace(low, high, shapes.PLACES))
    assert np.abs(mine - theirs).max() < 0.003 * theirs.max()
    whole = shapes.density_of(values, low, high)
    assert np.trapezoid(whole, np.linspace(low, high, shapes.PLACES)) == pytest.approx(1, abs=0.01)


def test_the_trend_of_cars_is_the_published_one(tmp_path):
    p = table(tmp_path, CARS)
    r = p.chart("t", "wt", "mpg", kind="trend")["result"]
    assert (r["intercept"], r["slope"]) == pytest.approx((37.2851, -5.3445), abs=1e-4)
    line = {
        k: np.interp(3, [q["x"] for q in r["trend"]], [q[k] for q in r["trend"]])
        for k in ("y", "low", "high")
    }
    assert [line[k] for k in ("y", "low", "high")] == pytest.approx([21.25, 20.12, 22.38], abs=0.02)
    assert (r["trend"][0]["x"], r["trend"][-1]["x"]) == pytest.approx((CARS["wt"].min(), CARS["wt"].max()))
    assert "falls by 5.344" in r["sentence"]
    smooth = p.chart("t", "wt", "mpg", kind="smooth")["result"]
    assert "low" not in smooth["trend"][0] and smooth["trend"][0]["y"] > smooth["trend"][-1]["y"]


def test_the_distances_from_the_line_are_the_published_ones(tmp_path):
    p = table(tmp_path, CARS)
    r = p.chart("t", "wt", "mpg", kind="distance")["result"]
    line = np.polyfit(CARS["wt"], CARS["mpg"], 1)
    away = CARS["mpg"].to_numpy() - np.polyval(line, CARS["wt"])
    assert sorted(q["distance"] for q in r["points"]) == pytest.approx(sorted(away))
    # The Fiat 128 lies farthest from the line.
    assert max(q["distance"] for q in r["points"]) == pytest.approx(6.8727, abs=1e-3)
    assert "The farthest is 6.873 above it" in r["sentence"]
    # The heavy and the light cars lie above the line and the others below, so the relation is bent.
    assert r["trend"][0]["y"] > 0 and r["trend"][-1]["y"] > 0 and min(q["y"] for q in r["trend"]) < 0
    exact = pl.DataFrame({"a": range(50), "b": [3.1 * i + 7 for i in range(50)]})
    said = table(tmp_path / "exact", exact).chart("t", "a", "b", kind="distance")["result"]["sentence"]
    assert said == "Every row lies on the straight line."


def test_more_than_half_of_the_cars_reach_twenty_at_most(tmp_path):
    r = table(tmp_path, CARS).chart("t", "mpg", kind="cumulative")["result"]
    assert r["at"] == 20 and r["sentence"] == "At 20 or less: 56% of the values."
    shares = {x: s for x, s, _, _ in r["groups"][0]["points"]}
    assert shares[19.7] == 0.5625 and shares[33.9] == 1
    reach = math.sqrt(math.log(40) / 64)
    assert all(high - s == pytest.approx(min(reach, 1 - s)) for _, s, _, high in r["groups"][0]["points"])


def test_violins_have_quartiles_and_small_groups_show_their_rows(tmp_path):
    rng = np.random.default_rng(1)
    frame = pl.DataFrame({"g": ["big"] * 400 + ["small"] * 9, "v": [*rng.normal(5, 1, 400), *range(9)]})
    p = table(tmp_path, frame)
    r = p.chart("t", "g", "v", kind="violin")["result"]
    big, small = (next(g for g in r["groups"] if g["name"] == n) for n in ("big", "small"))
    assert big["shape"] and not big["points"] and small["points"] == list(range(9)) and not small["shape"]
    assert max(h for _, h, _ in big["shape"]) == pytest.approx(1, abs=0.01)
    assert [big["q1"], big["median"]] == pytest.approx(np.quantile(frame["v"][:400], (0.25, 0.5)))
    strip = p.chart("t", "g", "v", kind="strip")["result"]
    assert [len(g["points"]) for g in strip["groups"] if g["name"] == "big"] == [200]
    assert any("chosen at random" in n for n in strip["notes"])


def within(line, points) -> np.ndarray:
    """Whether a ray to the right of each point crosses the line an odd number of times."""
    a, b = np.array(line[:-1]), np.array(line[1:])
    x, y = points[:, :1], points[:, 1:]
    spans = (a[:, 1] > y) != (b[:, 1] > y)
    with np.errstate(divide="ignore", invalid="ignore"):
        at = a[:, 0] + (y - a[:, 1]) / (b[:, 1] - a[:, 1]) * (b[:, 0] - a[:, 0])
    return (spans & (at > x)).sum(1) % 2


def test_contour_lines_hold_the_rows_they_promise(tmp_path):
    rng = np.random.default_rng(4)
    xy = np.concatenate([rng.normal((0, 0), 1, (3000, 2)), rng.normal((8, 5), 1, (3000, 2))])
    r = table(tmp_path, pl.DataFrame({"a": xy[:, 0], "b": xy[:, 1]})).chart("t", "a", "b", kind="contours")[
        "result"
    ]
    assert "2 parts" in r["sentence"]
    for ring in r["rings"]:
        assert all(line[0] == line[-1] for line in ring["lines"])  # closed
        inside = np.zeros(len(xy), int)
        for line in ring["lines"]:
            inside += within(line, xy)
        assert (inside % 2).mean() == pytest.approx(ring["share"], abs=0.03)


def test_density_curves_of_groups_and_what_has_no_curve(tmp_path):
    rng = np.random.default_rng(1)
    frame = pl.DataFrame({"g": ["a", "b"] * 300, "v": rng.normal(size=600), "yes": [0.5, 1.5] * 300})
    p = table(tmp_path, frame)
    r = p.chart("t", "v", colour="g", kind="curve", options={"smoothing": 0.5})
    assert [g["name"] for g in r["result"]["groups"]] == ["a", "b"] and r["settings"]["options"] == {
        "smoothing": 0.5
    }
    with pytest.raises(PipelineError, match="different values"):
        p.chart("t", "yes", kind="curve")
    with pytest.raises(PipelineError, match="Smoothing"):
        p.chart("t", "v", kind="curve", options={"smoothing": 0})
