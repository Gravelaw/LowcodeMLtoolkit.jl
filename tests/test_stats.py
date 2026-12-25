"""Statistics against published reference values (R's built-in datasets) and against hand-checkable cases."""

import numpy as np
import polars as pl
import pytest
import scipy.stats

import lowcodeml as lc
from lowcodeml import PipelineError, stats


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


def test_results_name_the_filter_and_the_rows(tmp_path):
    r = table(tmp_path, SLEEP).compare_groups("t", "extra", "group", where="person < 8")
    assert r["scope"]["note"] == "16 of 20 rows, where person < 8"
    assert r["n"]["supplied"] == 16


def test_groups_left_out_by_choice_are_not_missing(tmp_path):
    frame = PLANTS.with_columns(
        pl.when(pl.col("group") == "ctrl", pl.int_range(30) < 5)
        .then(None)
        .otherwise("weight")
        .alias("weight")
    )
    r = table(tmp_path, frame).compare_groups("t", "weight", "group", groups=["trt1", "trt2"])
    assert (r["n"]["not_chosen"], r["n"]["supplied"], r["n"]["used"], r["n"]["excluded"]) == (10, 20, 20, 0)
    assert "only group: trt1, trt2" in r["scope"]["note"]
    assert not [c for c in r["checks"] if c["check"] == "missing data"]


def test_pairs_are_counted_and_checked_as_differences(tmp_path):
    r = table(tmp_path, SLEEP.head(19)).compare_groups("t", "extra", "group", pair="person")
    assert (r["n"]["pairs"], r["n"]["used"], r["n"]["without_partner"]) == (9, 18, 1)
    assert r["differences"]["n"] == 9
    assert r["differences"]["mean"] == pytest.approx(r["estimate"])
    assert "differences within pairs (9)" in r["checks"][-1]["detail"]
    ranks = table(tmp_path / "b", SLEEP).compare_groups("t", "extra", "group", pair="person", method="rank")
    assert "group = 1 is" in ranks["sentence"]
    assert "lower than group = 2" in ranks["sentence"]


def test_smallest_effect_with_three_groups_and_with_ranks(tmp_path):
    p = table(tmp_path, PLANTS)
    r = p.compare_groups("t", "weight", "group", smallest_effect=5)
    assert r["verdict"].startswith("Of 3 pairs of groups, 0 differ by at least 5, 3 differ by less")
    assert all("smaller than" in pair["verdict"] for pair in r["pairs"])
    ranks = p.compare_groups(
        "t", "weight", "group", groups=["ctrl", "trt2"], method="rank", smallest_effect=5
    )
    assert "does not apply to ranks" in ranks["verdict"]


def test_fisher_says_why_and_gives_its_own_code(tmp_path):
    rows = [("drug", "well")] * 9 + [("drug", "ill")] + [("placebo", "well")] * 4 + [("placebo", "ill")] * 6
    r = table(tmp_path, pl.DataFrame(rows, schema=["arm", "state"], orient="row")).relate("t", "arm", "state")
    assert r["p"] == pytest.approx(0.0573, abs=5e-5)
    assert "50% of cells" in r["checks"][-1]["detail"]
    assert "fisher_exact" in r["code"]
    assert "chi2" not in r["code"]
    assert "50.0 points more common" in r["sentence"]


def test_less_common_has_a_range_of_the_same_sign(tmp_path):
    rows = [("a", "no")] * 90 + [("a", "yes")] * 10 + [("b", "no")] * 40 + [("b", "yes")] * 60
    r = table(tmp_path, pl.DataFrame(rows, schema=["x", "y"], orient="row")).relate("t", "x", "y")
    assert r["interval"][1] < 0
    assert "less common" in r["sentence"]
    assert "range -" not in r["sentence"]


def test_weak_correlation_claims_no_direction(tmp_path):
    rng = np.random.default_rng(0)
    p = table(tmp_path, pl.DataFrame({"x": rng.normal(size=60), "y": rng.normal(size=60)}))
    sentence = p.relate("t", "x", "y")["sentence"]
    assert sentence.startswith("No clear link")
    assert "includes zero" in sentence


def test_repeats_count_once_and_regressions_are_explained(tmp_path):
    p = table(tmp_path, CARS)
    for _ in range(3):
        p.relate("t", "mpg", "wt")
    p.regression("t", "mpg", ["wt"])
    log = p.test_log()
    assert [e["repeat_of"] for e in log] == [None, 1, 1, None]
    assert log[0]["p_holm"] == log[2]["p_holm"] == pytest.approx(log[0]["p"])
    assert "not part of the adjustment" in log[3]["note"]


def test_a_cut_off_log_line_is_skipped(tmp_path):
    p = table(tmp_path, SLEEP)
    p.compare_groups("t", "extra", "group")
    with open(p.store.path / "tests.jsonl", "a", encoding="utf-8") as handle:
        handle.write('{"number": 2, "ti')
    p.compare_groups("t", "extra", "group", pair="person")
    assert [e["number"] for e in p.test_log()] == [1, 2]


def test_pairs_of_groups_are_those_of_scipy():
    rng = np.random.default_rng(0)
    values = [rng.normal(i / 5, 1 + i, 20 + 7 * i) for i in range(4)]
    whole = scipy.stats.tukey_hsd(*values, equal_var=False)
    interval = whole.confidence_interval(0.95)
    pairs = stats._games_howell(values)
    assert [p[:2] for p in pairs] == [(0, 1), (0, 2), (0, 3), (1, 2), (1, 3), (2, 3)]
    for i, j, difference, reach, p in pairs:
        found = [difference, difference - reach, difference + reach, p]
        expected = [m[i, j] for m in (whole.statistic, interval.low, interval.high, whole.pvalue)]
        assert found == pytest.approx(expected, rel=1e-12)
