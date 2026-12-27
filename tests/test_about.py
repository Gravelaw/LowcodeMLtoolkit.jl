"""One column, and two of them, below the chart that shows them (EX-06)."""

import numpy as np
import polars as pl
import pytest
from test_overview import customers

import lowcodeml as lc
from lowcodeml.portable import PipelineError


@pytest.fixture
def study(tmp_path):
    rng, n = np.random.default_rng(0), 200
    df = pl.DataFrame(
        {
            "patient_id": np.repeat(np.arange(n), 5),
            "visit": np.tile(np.arange(1, 6), n),
            "arm": np.repeat(rng.choice([1, 2], n), 5),
            "noise": rng.normal(size=5 * n),
            "score": rng.normal(size=5 * n),
        }
    ).with_columns(score=pl.col("score") + pl.col("visit") * pl.col("arm"))
    df.write_parquet(tmp_path / "study.parquet")
    p = lc.create(tmp_path / "p")
    p.add(tmp_path / "study.parquet")
    p.names("study", arm={"kind": "labels", "names": {"1": "Placebo", "2": "Drug"}})
    return p


def test_visits_and_treatment_make_two_named_lines(study):
    drawn = study.chart("study", "visit", "score", "arm")
    result = drawn["result"]
    assert drawn["kind"] == "line"
    assert result["places"] == ["1", "2", "3", "4", "5"]
    assert {one["name"] for one in result["lines"]} == {"Placebo", "Drug"}
    assert all(len(one["rows"]) == 5 for one in result["lines"])
    assert "visit = 5, arm = Drug" in result["sentence"]
    # Without a second column the spread comes first, and a line is one of the others.
    alone = study.chart("study", "visit", "score")
    assert alone["kind"] == "box" and "line" in alone["kinds"]
    # A label without an order gets no line.
    assert "line" not in study.chart("study", "arm", "score")["kinds"]


def test_an_unrelated_pair_may_be_chance(study):
    pair = study.about("study", "score", "noise")
    assert pair["word"] == "may be chance"
    assert "by chance too" in pair["text"]
    clear = study.about("study", "score", "arm")
    assert clear["word"] == "clear"
    assert "where arm is Drug" in clear["text"]
    assert clear["test"]["q"] == "groups"
    with pytest.raises(PipelineError, match="two different"):
        study.about("study", "score", "score")


def test_one_column_says_what_is_worth_knowing(tmp_path):
    customers().write_parquet(tmp_path / "customers.parquet")
    p = lc.create(tmp_path / "p")
    p.add(tmp_path / "customers.parquet")
    contract = p.about("customers", "contract")
    assert contract["with"][0]["column"] == "churned"
    assert contract["blanks"] is None
    assert "Not tested" in contract["time"]["text"]
    assert p.about("customers", "note")["blanks"].startswith("Blank in ")
    assert "far from the others" in p.about("customers", "fee")["odd"][0]
    few = p.about("customers", "contract", where='region == "N"')
    assert few["scope"]["total"] < 4000


def test_the_target_waits_for_the_test_rows(tmp_path):
    customers().write_parquet(tmp_path / "customers.parquet")
    p = lc.create(tmp_path / "p", task="classification")
    p.add(tmp_path / "customers.parquet")
    p.roles("customers", churned="target")
    assert p.about("customers", "contract", "churned")["link"] is None
    assert "Set test rows aside" in p.about("customers", "churned")["note"]
    assert all(k["column"] != "churned" for k in p.about("customers", "contract")["with"])
