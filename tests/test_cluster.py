"""Clustermaps are compared with SciPy, column pair by column pair."""

import numpy as np
import polars as pl
import pytest
from scipy import stats as st

import lowcodeml as lc
from lowcodeml import PipelineError
from lowcodeml.cli import main
from lowcodeml.cluster import associations, linked


@pytest.fixture
def frame():
    rng = np.random.default_rng(0)
    base = rng.normal(size=300)
    holes = np.where(rng.random(300) < 0.2, np.nan, base + rng.normal(0, 0.3, 300))
    return pl.DataFrame(
        {
            "base": base,
            "curved": np.exp(base),
            "holes": pl.Series(holes, nan_to_null=True),
            "falls": -base + rng.normal(0, 0.1, 300),
            "noise": rng.normal(size=300),
            "size": np.where(base > 0.5, "large", np.where(base > -0.5, "middle", "small")),
            "coin": rng.choice(["heads", "tails"], 300),
        }
    )


@pytest.mark.parametrize(("method", "function"), [("spearman", st.spearmanr), ("pearson", st.pearsonr)])
def test_correlations_match_scipy_also_with_missing_values(frame, method, function):
    numbers = frame.select(pl.selectors.numeric())
    values, rows = associations(numbers, method)
    for i, a in enumerate(numbers.columns):
        for j, b in enumerate(numbers.columns):
            both = numbers.select(pl.col(a).alias("a"), pl.col(b).alias("b")).drop_nulls()
            assert values[i, j] == pytest.approx(function(both["a"], both["b"]).statistic)
            assert rows[i, j] == both.height


def test_strength_of_labels(frame):
    values, _ = associations(frame.select("noise", "size", "coin", "base"), "strength")
    groups = [frame.filter(pl.col("size") == s)["noise"].to_numpy() for s in ("small", "middle", "large")]
    n, k = 300, 3
    # Epsilon squared from the Kruskal-Wallis statistic, corrected for the number of groups.
    epsilon = (st.kruskal(*groups).statistic - k + 1) / (n - k)
    assert values[0, 1] == pytest.approx(np.sqrt(max(0, epsilon)))
    groups = [frame.filter(pl.col("size") == s)["base"].to_numpy() for s in ("small", "middle", "large")]
    epsilon = (st.kruskal(*groups).statistic - k + 1) / (n - k)
    assert values[3, 1] == pytest.approx(np.sqrt(epsilon)) and values[3, 1] > 0.9
    assert values[1, 1] == pytest.approx(1)
    assert 0 <= values[1, 2] < 0.3


def test_columns_that_say_the_same_are_linked(frame):
    assert [set(names) for names in linked(frame)] == [{"base", "curved", "holes", "falls", "size"}]
    assert linked(frame.select("noise", "coin")) == []


def test_alike_columns_sit_together(tmp_path, frame):
    order = ["base", "noise", "falls", "coin", "curved", "size"]
    frame.select(order).with_columns(same=pl.lit(1)).write_csv(tmp_path / "t.csv")
    p = lc.create(tmp_path / "p")
    p.add(tmp_path / "t.csv")
    r = p.clustermap("t")
    assert set(r["columns"]) == {"base", "noise", "falls", "curved"} and r["rows"] == r["columns"]
    assert r["columns"].index("noise") in (0, 3) and r["looked_at"] == r["of_columns"]
    assert "Left out" in r["notes"][0] and "same" in r["notes"][0]
    at = {c: i for i, c in enumerate(r["columns"])}
    assert r["values"][at["base"]][at["curved"]] == pytest.approx(1)
    assert r["values"][at["base"]][at["falls"]] < -0.9
    assert r["pairs"][0]["value"] == pytest.approx(1) and len(r["pairs"]) == 6
    assert len(r["row_tree"]) == 3 and max(max(b["height"]) for b in r["row_tree"]) == 1
    assert "size" in p.clustermap("t", method="strength")["columns"]
    assert p.clustermap("t", ["base", "falls"], where="base > 0")["scope"]["total"] < 300
    assert p.test_log() == []


def test_groups_are_compared_in_standard_deviations(tmp_path, frame):
    frame.write_csv(tmp_path / "t.csv")
    p = lc.create(tmp_path / "p")
    p.add(tmp_path / "t.csv")
    r = p.clustermap("t", ["base", "noise", "holes"], by="size")
    assert sorted(r["rows"]) == ["large", "middle", "small"] and sum(r["sizes"]) == 300
    for i, group in enumerate(r["rows"]):
        for j, c in enumerate(r["columns"]):
            mean = frame.filter(pl.col("size") == group)[c].mean()
            assert r["averages"][i][j] == pytest.approx(mean)
            assert r["values"][i][j] == pytest.approx((mean - frame[c].mean()) / frame[c].std())


def test_test_rows_stay_out_and_mistakes_are_explained(split):
    r = split.clustermap("people", by="city")
    assert sum(r["sizes"]) == 320 and "test rows are left out" in r["scope"]["note"]
    assert "id" not in r["columns"] and "branch" not in r["columns"]
    with pytest.raises(PipelineError, match=r'Not a number: city\. Use the method "strength"'):
        split.clustermap("people", ["age", "city"])
    with pytest.raises(PipelineError, match="No column named 'nope'"):
        split.clustermap("people", ["nope"])
    with pytest.raises(PipelineError, match="at least two columns"):
        split.clustermap("people", ["age"])
    with pytest.raises(PipelineError, match="method must be"):
        split.clustermap("people", method="magic")


def test_command_line(split, capsys):
    folder = str(split.store.path)
    assert main(["clustermap", "people", "-p", folder]) == 0
    assert "Strongest pairs (spearman)" in capsys.readouterr().out
    assert main(["clustermap", "people", "age", "income", "--by", "city", "-p", folder]) == 0
    assert "Rome" in capsys.readouterr().out
