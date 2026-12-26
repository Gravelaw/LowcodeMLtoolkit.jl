"""Dashboards: the numbers are those of each chart alone, they follow the table, and no locked row appears."""

import datetime
import json
import time

import numpy as np
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import PipelineError, dashboards
from lowcodeml.cli import main

N = 4000


@pytest.fixture
def frame():
    rng = np.random.default_rng(0)
    days = np.datetime64("2024-01-01") + rng.integers(0, 156, N)  # to 4 June
    return pl.DataFrame(
        {
            "day": pl.Series(days).cast(pl.Date),
            "amount": rng.normal(50, 10, N).round(2),
            "size": rng.normal(5, 1, N).round(2),
            "region": rng.choice(["north", "south", "east", "o'west"], N, p=[0.5, 0.3, 0.199, 0.001]),
            "phase": rng.integers(1, 4, N),
            "class": rng.choice(["a", None], N),
            "bought": rng.random(N) < 0.4,
        }
    )


@pytest.fixture
def sales(tmp_path, frame):
    p = lc.create(tmp_path / "p")
    frame.write_parquet(tmp_path / "t.parquet")
    p.add(tmp_path / "t.parquet", "t")
    frame.select("region", "size", phase=pl.lit("phase ") + pl.col("phase").cast(pl.String)).head(
        300
    ).write_parquet(tmp_path / "u.parquet")
    p.add(tmp_path / "u.parquet", "u")
    return p


def of(shown, i=0):
    return shown["charts"][i]["drawn"]["result"]


@pytest.mark.parametrize(
    "chosen, formula",
    [
        ({"column": "region", "values": ["north", "o'west"]}, "region in ['north', \"o'west\"]"),
        ({"column": "phase", "values": ["2"]}, "phase == 2"),
        ({"column": "bought", "values": ["yes"]}, "bought == True"),
        ({"column": "class", "values": ["(blank)"]}, "is_missing(col('class'))"),
        ({"column": "amount", "from": "40", "to": 55.5}, "amount >= 40 and amount <= 55.5"),
        ({"column": "day", "from": "2024-02-01", "to": "2024-02-29"}, "month(day) == 2"),
    ],
)
def test_a_filter_gives_the_numbers_of_each_chart_alone(sales, chosen, formula):
    p = sales
    charts = [
        p.chart("t", "region", "amount"),
        p.chart("t", "phase", colour="region", kind="stacked"),
        p.chart("t", "day:month", "amount"),
        p.chart("t", "amount", "size"),
        p.one_number("t", "amount"),
    ]
    p.save_dashboard("Sales", charts)
    shown = p.dashboard("Sales", [chosen])
    assert not [c for c in shown["charts"] if "drawn" not in c]
    for i, c in enumerate(charts):
        one = c["settings"] | {"where": formula}
        alone = dashboards._drawing(p.store, "t", one)["result"]
        assert of(shown, i)["sentence"] == alone["sentence"]
        assert of(shown, i)["scope"]["total"] == alone["scope"]["total"] < N
    assert p.dashboard("Sales")["filters"] == []  # they were for this once


def test_a_chart_of_another_table_or_type_says_that_it_is_not_filtered(sales):
    p = sales
    p.save_dashboard("Two", [p.chart("t", "region"), p.chart("u", "size")])
    shown = p.dashboard(
        "Two", [{"column": "bought", "values": ["yes"]}, {"column": "phase", "values": ["1"]}]
    )
    assert shown["charts"][0]["not_filtered"] == []
    assert shown["charts"][1]["not_filtered"] == ["bought", "phase"]  # phase is text over there
    assert shown["rows"][1] == "u: 300 of 300 rows"
    region = p.dashboard("Two", [{"column": "region", "values": ["south"]}])
    assert all(c["rows"] < c["rows_of"] for c in region["charts"])


def test_it_follows_the_table_and_names_a_column_that_is_gone(sales):
    p = sales
    p.steps("t", [{"op": "derive", "name": "double", "formula": "size * 2"}])
    p.save_dashboard("Sales", [p.chart("t", "region", "amount", summary="mean"), p.chart("t", "double")])
    held = json.loads(next((p.store.path / "dashboards").glob("*.json")).read_text())
    assert set(held["charts"][0]) == {"id", "table", "settings", "width"}  # choices, no numbers
    before = p.dashboard("Sales")
    p.steps("t", [{"op": "filter", "formula": "amount > 50"}])
    after = p.dashboard("Sales")
    assert after["charts"][0]["rows"] < before["charts"][0]["rows"]
    assert of(after)["overall"] > of(before)["overall"]
    assert after["charts"][1]["gone"] == "The column double is no longer in this table."
    assert "drawn" in after["charts"][0]


def test_a_slow_chart_keeps_its_picture_until_it_is_asked_for(sales, monkeypatch):
    p = sales
    p.save_dashboard("Slow", [p.chart("t", "region")])
    monkeypatch.setattr(dashboards, "SLOW", 0.0)
    before = p.dashboard("Slow")
    p.steps("t", [{"op": "filter", "formula": "amount > 50"}])
    shown = p.dashboard("Slow")
    assert shown["charts"][0]["before"] == "Drawn before 1 change to t."
    assert of(shown) == of(before)
    drawn = dashboards.dashboard(p.store, "Slow", again=[shown["charts"][0]["id"]])
    assert "before" not in drawn["charts"][0] and of(drawn)["scope"]["total"] < N


def test_one_failing_chart_leaves_the_others_and_few_rows_are_named(sales, frame):
    p = sales
    p.save_dashboard("Sales", [p.chart("t", "region"), p.chart("u", "region")])
    none = p.dashboard("Sales", [{"column": "size", "from": 1000}])
    assert [c["problem"] for c in none["charts"]] == ["No rows match."] * 2
    few = p.dashboard("Sales", [{"column": "size", "from": frame["size"].sort()[-3]}])
    assert few["charts"][0]["very_few"] and "drawn" in few["charts"][0]
    only_u = p.dashboard("Sales", [{"column": "day", "from": "2030-01-01"}])
    assert "problem" in only_u["charts"][0] and "drawn" in only_u["charts"][1]


def test_the_last_complete_period_stands_beside_the_one_before(sales, frame):
    p = sales
    months = frame.group_by(pl.col("day").dt.month()).agg(n=pl.len(), m=pl.col("amount").mean()).sort("day")
    may, april = months["n"][4], months["n"][3]
    r = p.one_number("t", across="day:month")["result"]  # June has only four days
    assert (r["value"], r["before"], r["period"]) == (may, april, "May 2024")
    assert r["change"] == pytest.approx(may / april - 1)
    assert r["notes"] == ["Jun 2024 is left out: its rows end on 2024-06-04."]
    assert p.one_number("t", "amount", across="day:month")["result"]["value"] == pytest.approx(months["m"][4])
    share = p.one_number("t", "bought", across="day:month")["result"]
    assert "percentage points" in share["sentence"] and share["text"].endswith("%")
    # A rare group has no row in some months. That is a zero, and does not make a month unfinished.
    rare = p.one_number("t", across="day:month", where='region == "o\'west"')["result"]
    assert rare["period"] == "May 2024" and rare["value"] is not None
    assert p.one_number("t")["result"]["sentence"] == "Rows: 4,000."


def test_what_is_refused(sales):
    p = sales
    one = p.chart("t", "region")
    p.save_dashboard("Full", [one] * 8)
    with pytest.raises(PipelineError, match="second dashboard"):
        p.add_to_dashboard("Full", one)
    with pytest.raises(PipelineError, match="at most 5 filters"):
        p.save_dashboard("Full", filters=[{"column": c} for c in "abcdef"])
    with pytest.raises(PipelineError, match="No dashboard named 'Fall'"):
        p.dashboard("Fall")
    revision = dashboards.saved_dashboard(p.store, "Full")["revision"]
    dashboards.save_dashboard(p.store, "Full", filters=[{"column": "region"}], revision=revision)
    with pytest.raises(PipelineError, match="changed since"):
        dashboards.save_dashboard(p.store, "Full", filters=[], revision=revision)


def test_rename_copy_delete_and_bring_back(sales):
    p, store = sales, sales.store
    p.save_dashboard("a b", [p.chart("t", "region")])
    p.save_dashboard("a-b", [])
    assert [d["name"] for d in p.dashboards()] == ["a b", "a-b"]
    dashboards.copy_dashboard(store, "a b", "copy")
    dashboards.rename_dashboard(store, "copy", "Copy")
    dashboards.rename_dashboard(store, "Copy", "other")
    with pytest.raises(PipelineError, match="already"):
        dashboards.rename_dashboard(store, "other", "A-B")
    was = p.delete_dashboard("other")["was"]
    assert len(p.dashboards()) == 2
    dashboards.save_dashboard(store, "other", was["charts"], was["filters"])
    assert "drawn" in p.dashboard("other")["charts"][0]


def test_long_lists_of_labels_are_searched(tmp_path):
    names = [f"shop {i:03d}" for i in range(200)]
    pl.DataFrame({"shop": names * 2 + ["shop 000"], "x": range(401)}).write_parquet(tmp_path / "s.parquet")
    p = lc.create(tmp_path / "p")
    p.add(tmp_path / "s.parquet", "s")
    p.save_dashboard("Shops", [p.chart("s", "x")])
    [offer] = p.dashboard("Shops", [{"column": "shop"}])["filters"]
    assert offer["choices"][0] == {"name": "shop 000", "rows": 3}
    assert (len(offer["choices"]), offer["more"]) == (50, 150)
    found = dashboards.filter_values(p.store, "Shops", "shop", "SHOP 19")
    assert len(found) == 10


def test_locked_test_rows_never_appear(split):  # the project of conftest, with rows set aside
    p, left = (
        split,
        pl.scan_parquet(next((split.store.path / "splits").glob("*/dev.parquet"))).collect().height,
    )
    p.save_dashboard(
        "People", [p.chart("people", "city"), p.chart("people", "age", "income"), p.one_number("people")]
    )
    shown = p.dashboard("People", [{"column": "city"}])
    assert [c["rows"] for c in shown["charts"]] == [left] * 3
    assert sum(c["rows"] for c in shown["filters"][0]["choices"]) == left


def test_the_command_line_reads_a_dashboard(sales, capsys):
    p = sales
    p.save_chart("Regions", p.chart("t", "region", "amount"))
    at = ["-p", str(p.store.path)]
    assert main(["dashboard", *at, "Sales", "--add", "Regions"]) == 0
    capsys.readouterr()
    assert main(["dashboard", *at, "Sales", "--filter", "region=north,south", "--filter", "amount=40.."]) == 0
    said = capsys.readouterr().out
    assert "filter: region = north, south" in said and "of 4,000 rows" in said
    assert main(["dashboard", *at]) == 0
    assert "Sales" in capsys.readouterr().out


def test_eight_charts_of_a_million_rows_follow_a_filter_in_time(tmp_path):
    rng = np.random.default_rng(1)
    n = 1_000_000
    start = datetime.date(2022, 1, 1)
    frame = pl.DataFrame(
        {
            "day": pl.Series(np.datetime64(start) + rng.integers(0, 700, n)).cast(pl.Date),
            "x": rng.normal(size=n),
            "y": rng.normal(size=n),
            "group": rng.choice(["a", "b", "c", "rare"], n, p=[0.5, 0.3, 0.197, 0.003]),
            "kind": rng.choice(["k", "l"], n),
        }
    )
    frame.write_parquet(tmp_path / "big.parquet")
    p = lc.create(tmp_path / "p")
    p.add(tmp_path / "big.parquet", "big")
    asked = [("day",), ("x",), ("group",), ("group", "x"), ("x", "y"), ("group", None, "kind"), ("day", "y")]
    charts = [p.chart("big", *a) for a in asked]
    p.save_dashboard("Big", [*charts, p.chart("big", "x", "y", kind="scatter")])
    dashboards._answers.clear()
    begin = time.perf_counter()
    p.dashboard("Big")
    opened = time.perf_counter() - begin
    begin = time.perf_counter()
    shown = p.dashboard("Big", [{"column": "group", "values": ["rare"]}])
    filtered = time.perf_counter() - begin
    # 3 s and 1 s are the aims; a shared test machine gets twice that.
    assert opened < 6 and filtered < 2, (opened, filtered)
    assert len(of(shown, 7)["points"]) == 2000  # the sample is drawn from the filtered rows
