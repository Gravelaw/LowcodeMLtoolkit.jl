"""Explaining a change, and the filters that define its two periods."""

import datetime as dt

import numpy as np
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import PipelineError, explore, store_files
from lowcodeml.explore import explain_change, last_periods, scatter, summarize


def store(tmp_path, frame: pl.DataFrame):
    p = lc.create(tmp_path / "explore")
    frame.write_parquet(tmp_path / "t.parquet")
    p.add(tmp_path / "t.parquet", "t")
    return p.store


@pytest.fixture
def sales(tmp_path):
    rng = np.random.default_rng(2)
    new = rng.random(2000) < 0.6
    region = np.where(rng.random(2000) < np.where(new, 0.6, 0.3), "north", "south")
    value = np.where(region == "north", 5.0, 2.0) + new + rng.normal(size=2000)
    month = np.where(new, "new", "old")
    # A segment that exists in one period only.
    region = np.where(new & (rng.random(2000) < 0.1), "east", region)
    return store(tmp_path, pl.DataFrame({"month": month, "region": region, "value": value}))


OLD, NEW = 'month == "old"', 'month == "new"'


def test_parts_of_an_average_add_up(sales):
    r = explain_change(sales, "t", "value", OLD, NEW, ["region"])
    assert sum(s["contribution"] for s in r["segments"]) == pytest.approx(r["estimate"])
    assert OLD in r["scope"]["note"]
    assert r["before"]["rows"] + r["after"]["rows"] == r["n"]["used"] == 2000


def test_parts_of_a_total_add_up(sales):
    r = explain_change(sales, "t", "value", OLD, NEW, ["region"], how="sum")
    df = store_files.read(next(sales.path.glob("data/*/view-*[!n]")))
    totals = dict(df.group_by("month").agg(pl.col("value").sum()).iter_rows())
    assert r["estimate"] == pytest.approx(totals["new"] - totals["old"])
    assert sum(r["parts"].values()) == pytest.approx(r["estimate"])
    assert sum(s["contribution"] for s in r["segments"]) == pytest.approx(r["estimate"])
    east = next(s for s in r["segments"] if s["value"] == "east")
    assert east["from_average"] == 0
    assert "The total of value rose" in r["sentence"]


def test_a_change_is_in_the_test_log_once(sales):
    explain_change(sales, "t", "value", OLD, NEW, ["region"])
    again = explain_change(sales, "t", "value", OLD, NEW, [], how="sum")
    log = lc.open(sales.path).test_log()
    assert (len(log), again["repeat_of"]) == (2, 1)
    assert log[0]["p"] is not None


def test_months_of_several_years_are_flagged(tmp_path):
    days = [dt.date(y, m, d) for y in (2023, 2024) for m in (1, 2) for d in (3, 9, 20, 28)]
    s = store(tmp_path, pl.DataFrame({"Order day": days, "v": [float(i) for i in range(16)]}))
    r = explain_change(s, "t", "v", "month([Order day]) == 1", "month([Order day]) == 2", [])
    assert "2 years (2023, 2024)" in r["warnings"][0]
    assert "year([Order day]) == 2024" in r["warnings"][0]
    r = explain_change(s, "t", "v", '[Order day] < "2024-01-01"', '[Order day] >= "2024-01-01"', [])
    assert not [w for w in r["warnings"] if "years" in w]


def test_last_periods_are_ready_to_use(tmp_path):
    days = [dt.date(2024, m, d) for m in (1, 2, 3, 4) for d in range(1, 29) if (m, d) < (4, 10)]
    s = store(tmp_path, pl.DataFrame({"Order day": days, "v": [float(i) for i in range(len(days))]}))
    found = last_periods(s, "t")
    assert (found["before"]["label"], found["after"]["label"]) == ("Feb 2024", "Mar 2024")
    assert [m["full"] for m in found["months"]] == [True, True, True, False]
    r = explain_change(s, "t", "v", found["before"]["formula"], found["after"]["formula"], [])
    assert (r["before"]["rows"], r["after"]["rows"]) == (28, 28)


def test_filters_are_named_and_mistakes_are_explained(sales):
    assert scatter(sales, "t", "value", "value", where="value > 5")["scope"]["note"].endswith(
        "rows, where value > 5"
    )
    for wrong in ('value > "x"', "region > 3", "region"):
        with pytest.raises(PipelineError, match="filter"):
            summarize(sales, "t", ["region"], where=wrong)


@pytest.fixture
def orders(tmp_path):
    """Two and a half years of orders. The first month starts late, the last one stops early, one month is empty."""
    rng = np.random.default_rng(4)
    days = [dt.date(2023, 1, 20) + dt.timedelta(days=i) for i in range(880)]
    days = [d for d in days if (d.year, d.month) != (2024, 3)]
    frame = pl.DataFrame({"day": [days[i] for i in rng.integers(0, len(days), 6000)]})
    return store(
        tmp_path,
        frame.with_columns(
            pl.Series("channel", rng.choice(["web", "shop", "phone", "fax", "mail"], 6000, p=[0.4, 0.3, 0.2, 0.06, 0.04])),
            pl.Series("age", rng.integers(18, 80, 6000)),
            pl.Series("order_id", np.arange(6000)),
            pl.Series("amount", rng.gamma(2, 20, 6000).round(2)),
        ),
    )  # fmt: skip


def test_a_chart_over_time_is_whole_and_shows_its_gaps(orders):
    r = summarize(orders, "t", ["day:day"], chart=True)
    assert len(r["rows"]) == r["groups"] > 200 and len(r["places"]) == 880  # with the days of the empty month
    r = summarize(orders, "t", ["day:month"], chart=True)
    assert "2024-03-01" in r["places"] and "2024-03-01" not in [row["day:month"] for row in r["rows"]]
    assert r["unfinished"] == ["first", "last"]
    assert r["notes"][0].endswith(
        "begin on 2023-01-20. The last month is not complete: its rows end on 2025-06-17."
    )
    # An assistant gets fewer rows, and is told.
    r = summarize(orders, "t", ["day:day"], limit=100)
    assert len(r["rows"]) == 100 and "These are the 100 first of" in r["notes"][-1]


def test_a_wrong_date_gives_a_longer_period_instead_of_a_cut(tmp_path):
    days = [dt.date(1024, 5, 1), *(dt.date(2024, 1, 1) + dt.timedelta(days=i) for i in range(90))]
    r = summarize(store(tmp_path, pl.DataFrame({"day": days})), "t", ["day:day"], chart=True)
    assert r["by"] == ["day:month"] and len(r["places"]) < 20_000
    assert "Shown by month, because 1024-05-01 to 2024-03-30 is too long" in r["notes"][0]


def test_a_date_and_a_label_become_one_line_per_large_group(orders):
    for by in (["day:month", "channel"], ["channel", "day:month"]):
        r = summarize(orders, "t", by, chart=True)
        assert [line["name"] for line in r["lines"]] == ["web", "shop", "phone"]
        assert (r["left_out"], r["left_out_count"]) == (["fax", "mail"], 2)
        web = {row["day:month"]: row["rows"] for row in r["rows"] if row["channel"] == "web"}
        assert {row["day:month"]: row["rows"] for row in r["lines"][0]["rows"]} == web


def test_sparse_data_and_whole_periods_are_not_called_unfinished(tmp_path):
    firsts = [dt.date(y, m, 1) for y in (2022, 2023, 2024) for m in range(1, 13)]
    s = store(tmp_path, pl.DataFrame({"day": firsts}))
    for period in ("month", "quarter", "year"):
        assert summarize(s, "t", [f"day:{period}"])["unfinished"] == []


def test_a_number_keeps_its_own_order_and_an_id_does_not(orders):
    r = summarize(orders, "t", ["age"], value="amount", how="mean")
    assert r["ordered_by_number"] and [row["age"] for row in r["rows"]] == list(range(18, 80))
    assert not summarize(orders, "t", ["order_id"], value="amount", how="sum")["ordered_by_number"]


def test_steps_called_id_are_a_scale_and_customers_are_not(tmp_path):
    frames = [f for play in range(5) for f in range(1, 61 - play)]
    customers = [1 + i * i % 20 for i in range(len(frames))]
    s = store(
        tmp_path,
        pl.DataFrame({"frameId": frames, "customer_id": customers, "x": [f * 7 % 13 for f in frames]}),
    )
    r = summarize(s, "t", ["frameId"], value="x", how="mean", chart=True)
    assert r["ordered_by_number"] and [row["frameId"] for row in r["rows"]] == list(range(1, 61))
    assert not summarize(s, "t", ["customer_id"], value="x", how="mean")["ordered_by_number"]


def test_the_period_fits_the_span_until_somebody_chooses(tmp_path):
    def fits(days):
        first = dt.date(2022, 9, 8)
        frame = pl.DataFrame({"day": [first + dt.timedelta(days=i) for i in range(days)]})
        return summarize(store(tmp_path / str(days), frame), "t", ["day:fit"], chart=True)

    assert [fits(n)["by"] for n in (4, 70, 400)] == [["day:day"], ["day:week"], ["day:month"]]
    frame = pl.DataFrame({"day": [dt.date(2022, 9, 8 + i) for i in range(4)]})
    r = summarize(store(tmp_path, frame), "t", ["day:month"], chart=True)
    assert r["unfinished"] and r["notes"] == [
        "Sep 2022 is not complete: its rows are from 2022-09-08 to 2022-09-11."
    ]


def test_a_change_to_a_period_that_is_cut_short_says_so_in_the_answer(orders):
    old, whole, cut = (y["formula"] for y in last_periods(orders, "t")["years"])
    r = explain_change(orders, "t", "amount", whole, cut, ["channel"], how="sum")
    assert r["sentence"].endswith("2025 is not complete: its rows end on 2025-06-17.")
    r = explain_change(orders, "t", "amount", old, whole, [], how="mean")
    assert r["sentence"].endswith("2023 is not complete: its rows begin on 2023-01-20.")
    months = last_periods(orders, "t")
    r = explain_change(
        orders, "t", "amount", months["before"]["formula"], months["after"]["formula"], [], how="sum"
    )
    assert "not complete" not in r["sentence"] and any("equally long" in w for w in r["warnings"])


def test_a_summary_names_codes_and_spellings_in_its_columns_only(tmp_path):
    v = [20.0 + i % 9 for i in range(90)] + [999.0] * 4
    s = store(tmp_path, pl.DataFrame({"v": v, "w": v, "g": ["West", "west", "East"] * 31 + ["East"]}))
    r = summarize(s, "t", ["g"], value="v", how="mean")
    assert (
        "v is 999 in 4 rows" in r["doubt"]
        and "spells the same value" in r["doubt"]
        and "w is" not in r["doubt"]
    )
    assert "doubt" not in summarize(s, "t", ["g"], where='v < 900 and g == "East"', value="v", how="mean")


def test_quarters_and_years_are_ready_to_compare(orders):
    found = last_periods(orders, "t")
    assert [q["label"] for q in found["quarters"]][:2] == ["Q1 2023", "Q2 2023"]
    assert [(y["label"], y["full"]) for y in found["years"]] == [
        ("2023", False),
        ("2024", True),
        ("2025", False),
    ]
    r = explain_change(
        orders, "t", "amount", found["years"][1]["formula"], found["years"][2]["formula"], ["channel"]
    )
    assert r["before"]["rows"] == found["years"][1]["rows"]


def test_the_range_of_a_change_has_the_direction_of_the_sentence(tmp_path):
    rng = np.random.default_rng(0)
    s = store(
        tmp_path,
        pl.DataFrame({"p": ["a"] * 50 + ["b"] * 50, "v": np.r_[rng.normal(10, 9, 50), rng.normal(9, 9, 50)]}),
    )
    r = explain_change(s, "t", "v", 'p == "a"', 'p == "b"', [])
    low, high = r["interval"]
    assert low < 0 < high
    assert f"{-low:.4g} lower to {high:.4g} higher" in r["sentence"]


def test_a_spreadsheet_habit_in_a_filter_is_understood_or_explained(sales):
    assert summarize(sales, "t", ["region"], where='= month == "new"')["scope"]["total"] < 2000
    with pytest.raises(PipelineError, match="Use == to compare"):
        summarize(sales, "t", ["region"], where='month = "new"')


def test_a_minus_nine_is_doubted_only_when_its_neighbours_have_it_too():
    rng = np.random.default_rng(0)

    def scale(codes):
        return np.concatenate([rng.integers(0, 5, 300), np.full(codes, -9)])

    frame = pl.DataFrame({"Q_1": scale(20), "Q_2": scale(20), "Q_3": scale(20), "points_1": scale(20)})
    assert explore.doubts(frame.lazy(), ["points_1"]) is None
    assert "Q_1 is -9 in 20 rows, while all others are 0 to 4" in explore.doubts(frame.lazy(), ["Q_1"])
