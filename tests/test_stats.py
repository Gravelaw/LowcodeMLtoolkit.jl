"""Statistics against published reference values (R's built-in datasets) and against hand-checkable cases."""

import numpy as np
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import PipelineError


def table(tmp_path, frame: pl.DataFrame, name: str = "t") -> lc.Project:
    p = lc.create(tmp_path / "stats")
    frame.write_parquet(tmp_path / f"{name}.parquet")
    p.add(tmp_path / f"{name}.parquet", name)
    return p


SLEEP = pl.DataFrame(
    {
        "extra": [
            0.7,
            -1.6,
            -0.2,
            -1.2,
            -0.1,
            3.4,
            3.7,
            0.8,
            0.0,
            2.0,
            1.9,
            0.8,
            1.1,
            0.1,
            -0.1,
            4.4,
            5.5,
            1.6,
            4.6,
            3.4,
        ],
        "group": ["1"] * 10 + ["2"] * 10,
        "person": [*range(10), *range(10)],
    }
)
PLANTS = pl.DataFrame({
    "weight": [
        4.17, 5.58, 5.18, 6.11, 4.50, 4.61, 5.17, 4.53, 5.33, 5.14,
        4.81, 4.17, 4.41, 3.59, 5.87, 3.83, 6.03, 4.89, 4.32, 4.69,
        6.31, 5.12, 5.54, 5.50, 5.37, 5.29, 4.92, 6.15, 5.80, 5.26,
    ],
    "group": ["ctrl"] * 10 + ["trt1"] * 10 + ["trt2"] * 10,
})  # fmt: skip
CARS = pl.DataFrame({
    "mpg": [21.0, 21, 22.8, 21.4, 18.7, 18.1, 14.3, 24.4, 22.8, 19.2, 17.8, 16.4, 17.3, 15.2, 10.4, 10.4, 14.7, 32.4, 30.4, 33.9, 21.5, 15.5, 15.2, 13.3, 19.2, 27.3, 26, 30.4, 15.8, 19.7, 15, 21.4],
    "wt": [2.62, 2.875, 2.32, 3.215, 3.44, 3.46, 3.57, 3.19, 3.15, 3.44, 3.44, 4.07, 3.73, 3.78, 5.25, 5.424, 5.345, 2.2, 1.615, 1.835, 2.465, 3.52, 3.435, 3.84, 3.845, 1.935, 2.14, 1.513, 3.17, 2.77, 3.57, 2.78],
})  # fmt: skip


def test_welch_matches_r(tmp_path):
    r = table(tmp_path, SLEEP).compare_groups("t", "extra", "group")
    assert r["statistic"] == pytest.approx(-1.8608, abs=5e-5)
    assert r["df"] == pytest.approx(17.776, abs=5e-4)
    assert r["p"] == pytest.approx(0.07939, abs=5e-6)
    assert r["interval"] == pytest.approx([-3.3655, 0.2055], abs=5e-5)


def test_paired_matches_r(tmp_path):
    r = table(tmp_path, SLEEP).compare_groups("t", "extra", "group", pair="person")
    assert r["statistic"] == pytest.approx(-4.0621, abs=5e-5)
    assert r["p"] == pytest.approx(0.002833, abs=5e-7)


def test_welch_anova_matches_r(tmp_path):
    r = table(tmp_path, PLANTS).compare_groups("t", "weight", "group")
    assert r["statistic"] == pytest.approx(5.1810, abs=5e-5)
    assert r["p"] == pytest.approx(0.01739, abs=5e-6)
    assert len(r["pairs"]) == 3


def test_regression_matches_r(tmp_path):
    r = table(tmp_path, CARS).regression("t", "mpg", ["wt"])
    slope = r["terms"][1]
    assert slope["estimate"] == pytest.approx(-5.34447, abs=5e-6)
    assert r["r_squared"] == pytest.approx(0.75283, abs=5e-6)
    # HC3 by its definition, computed here without statsmodels.
    x = np.column_stack([np.ones(32), CARS["wt"].to_numpy()])
    y = CARS["mpg"].to_numpy()
    bread = np.linalg.inv(x.T @ x)
    hat = np.einsum("ij,jk,ik->i", x, bread, x)
    e = (y - x @ bread @ x.T @ y) / (1 - hat)
    assert slope["se"] == pytest.approx(np.sqrt((bread @ (x.T * e**2) @ x @ bread)[1, 1]))


def test_chi_squared_matches_r(tmp_path):
    counts = {
        "Black": [68, 20, 15, 5], "Brown": [119, 84, 54, 29], "Red": [26, 17, 14, 14], "Blond": [7, 94, 10, 16],
    }  # fmt: skip
    rows = [
        (h, e)
        for h, ns in counts.items()
        for e, n in zip(["Brown", "Blue", "Hazel", "Green"], ns, strict=True)
        for _ in range(n)
    ]
    p = table(tmp_path, pl.DataFrame(rows, schema=["hair", "eye"], orient="row"))
    r = p.relate("t", "hair", "eye")
    assert r["statistic"] == pytest.approx(138.29, abs=5e-3)
    assert r["df"] == 9


def test_small_two_by_two_uses_fisher(tmp_path):
    rows = [("milk", "milk")] * 3 + [("milk", "tea")] + [("tea", "milk")] + [("tea", "tea")] * 3
    r = table(tmp_path, pl.DataFrame(rows, schema=["truth", "guess"], orient="row")).relate(
        "t", "truth", "guess"
    )
    assert "Fisher" in r["method"]
    assert r["p"] == pytest.approx(0.4857, abs=5e-5)


def test_holm_adjustment_and_ledger(tmp_path):
    p = table(tmp_path, SLEEP)
    first = p.compare_groups("t", "extra", "group")["p"]
    second = p.compare_groups("t", "extra", "group", pair="person")["p"]
    log = p.test_log()
    assert [e["number"] for e in log] == [1, 2]
    assert log[1]["p_holm"] == pytest.approx(2 * second)
    assert log[0]["p_holm"] == pytest.approx(max(first, 2 * second))


def test_repeated_ids_are_refused(tmp_path):
    p = table(tmp_path, SLEEP)
    p.roles("t", person="id")
    with pytest.raises(PipelineError, match="not independent"):
        p.compare_groups("t", "extra", "group")


def test_missing_values_are_counted(tmp_path):
    frame = SLEEP.with_columns(pl.when(pl.int_range(20) < 4).then(None).otherwise("extra").alias("extra"))
    n = table(tmp_path, frame).compare_groups("t", "extra", "group")["n"]
    assert (n["supplied"], n["used"], n["excluded"], n["missing_by_column"]) == (20, 16, 4, {"extra": 4})


def test_smallest_effect_gives_three_verdicts(tmp_path):
    rng = np.random.default_rng(1)
    frame = pl.DataFrame(
        {"v": np.r_[rng.normal(0, 1, 500), rng.normal(1, 1, 500)], "g": ["a"] * 500 + ["b"] * 500}
    )
    p = table(tmp_path, frame)
    said = [p.compare_groups("t", "v", "g", smallest_effect=s)["verdict"] for s in (5, 0.1, 1.0)]
    assert "smaller than" in said[0]
    assert "at least" in said[1]
    assert "Inconclusive" in said[2]


def test_logistic_regression_recovers_known_effects(tmp_path):
    rng = np.random.default_rng(0)
    x = rng.normal(size=20_000)
    y = rng.random(20_000) < 1 / (1 + np.exp(-(0.5 + 0.8 * x)))
    r = table(tmp_path, pl.DataFrame({"x": x, "y": y})).regression("t", "y", ["x"])
    low, high = r["terms"][1]["interval"]
    assert low < 0.8 < high
    assert high - low < 0.15


def test_change_parts_add_up(tmp_path):
    rng = np.random.default_rng(2)
    month = rng.choice(["old", "new"], 2000)
    region = np.where(rng.random(2000) < np.where(month == "old", 0.3, 0.6), "north", "south")
    value = np.where(region == "north", 5.0, 2.0) + (month == "new") + rng.normal(size=2000)
    p = table(tmp_path, pl.DataFrame({"month": month, "region": region, "value": value}))
    r = p.explain_change("t", "value", 'month == "old"', 'month == "new"', ["region"])
    assert sum(s["contribution"] for s in r["segments"]) == pytest.approx(r["estimate"])
