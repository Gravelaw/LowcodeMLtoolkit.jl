"""One column, and two of them, below the chart that shows them (EX-06)."""

import numpy as np
import polars as pl
import pytest
from test_overview import customers

import lowcodeml as lc
from lowcodeml import clean, links
from lowcodeml.portable import PipelineError
from lowcodeml.profile import column_facts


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


@pytest.mark.parametrize("roles", [{}, {"price": "target", "other": "ignore", "visit_2": "ignore"}])
def test_a_look_at_one_column_finds_what_the_whole_look_finds(tmp_path, roles):
    """The whole look reads every column. The text below a chart asks for one, and must say the same about it."""
    rng, n = np.random.default_rng(3), 3000
    some, others = rng.random(n) < 0.2, rng.random(n) < 0.1
    code = rng.choice([1, 2, 3, -9], (4, n), p=[0.4, 0.3, 0.29, 0.01])
    amounts = rng.integers(5, 90, n)
    day = pl.date(2024, 1, 1) + pl.duration(days=pl.int_range(n) % 400)
    df = pl.select(day=day).with_columns(
        *(pl.Series(f"sae_{i + 1}", code[i]) for i in range(4)),
        *(
            pl.Series(f"visit_{i + 1}", np.where(rng.random(n) < 0.05 * (i + 1), np.nan, 1.5))
            for i in range(4)
        ),
        clock=pl.format("{}:{}", 10 + pl.int_range(n) % 12, 10 + pl.int_range(n) % 49),
        made=1_700_000_000 + 86_400 * (pl.int_range(n) % 500),
        weight=pl.Series(
            [f"{v} kg" if v % 5 else f"{v} lb" for v in amounts[:-3]] + ["heavy", "light", "5 kg"]
        ),
        price=pl.Series([f"€{v}" if v % 7 else f"${v}" for v in amounts]),
        town=pl.Series(rng.choice(["Oslo", "oslo ", "Bergen", "unknown"], n)),
        height=pl.Series(np.where(rng.random(n) < 0.01, -999, rng.normal(170, 9, n).round(1))),
        same=pl.lit(4),
        nothing=pl.lit(None, dtype=pl.String),
        lab=pl.Series(np.where(some, np.nan, amounts)),
        lab_day=pl.when(pl.Series(~some)).then(day),
        other=pl.Series(np.where(others, np.nan, amounts)),
        sold=pl.Series(amounts),
        twice=pl.Series(np.where(others, amounts + 1, amounts)),
    )
    df = df.fill_nan(None)
    total = {"town": "Total", "sold": int(df["sold"].sum()), "same": 4, "nothing": None}
    df = pl.concat(
        [df, pl.DataFrame([total], schema_overrides={"nothing": pl.String})], how="diagonal_relaxed"
    )
    p = lc.create(tmp_path / "p", task="classification")
    df.write_parquet(tmp_path / "all.parquet")
    p.add(tmp_path / "all.parquet", "t")
    p.roles("t", **roles)
    p.rules("t", [{"column": "sold", "max": 50}])
    seen = set()
    for scope in (
        "before",
        "after",
    ):  # without facts every column is read, with them only what can hold something
        whole = [f for f in clean.suggest(p.store, "t")["found"] if f["columns"]]
        for column in df.columns:
            one = clean.suggest(p.store, "t", about=column)["found"]
            wanted = [f for f in whole if column in f["columns"]]
            assert [_without_blanks(f, column) for f in one] == [
                _without_blanks(f, column) for f in wanted
            ], (
                scope,
                column,
            )
        seen |= {f["kind"] for f in whole}
        column_facts(p.store, "t")
    assert {
        "total row",
        "blanks",
        "constant",
        "empty",
        "units",
        "dates",
        "unknown",
        "rule",
        "no target" if roles else "currencies",
    } <= seen


def _without_blanks(finding: dict, column: str) -> dict:
    """The finding about blanks lists all columns that have some. Only the group of the column counts for it."""
    if finding["kind"] != "blanks":
        return finding
    return {"kind": "blanks", "groups": [g for g in finding["groups"] if column in g["columns"]]}


def test_a_text_with_many_values_is_not_measured_against_the_target(tmp_path, monkeypatch):
    """Its table of a column per value takes gigabytes in a large table, and the result was never shown."""
    n, seen = 3000, []
    df = pl.select(weight=pl.format("{} kg", pl.int_range(n)), x=pl.int_range(n) % 97, y=pl.int_range(n) % 2)
    p = lc.create(tmp_path / "p", task="classification")
    df.write_parquet(tmp_path / "t.parquet")
    p.add(tmp_path / "t.parquet", "t")
    p.roles("t", y="target")
    measured = links.with_target
    monkeypatch.setattr(links, "with_target", lambda t, y: seen.append(len(t.columns)) or measured(t, y))
    assert [r["column"] for r in p.profile("t")["target_relation"]] == ["x"]
    assert seen == [1]
