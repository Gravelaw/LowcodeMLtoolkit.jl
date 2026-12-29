"""Forecasting from the file to production. The smoothing model is compared with statsmodels."""

import json
import subprocess
import sys
from datetime import date, datetime, timedelta

import numpy as np
import polars as pl
import pytest
from conftest import PATIENCE
from fastapi.testclient import TestClient

import lowcodeml as lc
from lowcodeml import forecasting, registry, store_files
from lowcodeml import portable_forecast as pf
from lowcodeml.actions import set_task
from lowcodeml.cli import main, show_split
from lowcodeml.forecasting import _panel, forecast_view
from lowcodeml.portable import PipelineError
from lowcodeml.serve import create_app
from lowcodeml.training import get_split

SAID = {"meant_for": "planning", "not_meant_for": "single people", "contact": "Ada"}  # for the card


def shops(months: int = 72, seed: int = 0) -> pl.DataFrame:
    """Monthly sales of three shops of very different size, with a trend and a yearly season."""
    rng = np.random.default_rng(seed)
    when = pl.date_range(date(2018, 1, 1), interval="1mo", eager=True, end=date(2019 + months // 12, 1, 1))
    t = np.arange(months)
    parts = []
    for shop, size in (("Lima", 50), ("Oslo", 100), ("Rome", 4000)):
        wave = 1 + 0.01 * t + 0.25 * np.sin(2 * np.pi * t / 12)
        values = size * wave + rng.normal(0, 0.03 * size, months)
        parts.append(pl.DataFrame({"month": when[:months], "shop": shop, "sales": values.round(3)}))
    return pl.concat(parts)


def start(folder, df: pl.DataFrame, name: str = "sales", **roles):
    df.write_csv(folder / f"{name}.csv")
    p = lc.create(folder / "p", task="forecasting")
    p.add(folder / f"{name}.csv")
    p.roles(name, **(roles or {"sales": "target", "month": "time", "shop": "group"}))
    return p


@pytest.fixture
def sales(tmp_path):
    p = start(tmp_path, shops())
    p.split("sales", horizon=4, folds=3, step=4)  # windows side by side
    return p


# ---- periods


@pytest.mark.parametrize(
    ("every", "moments"),
    [
        ("month", [date(2023, 11, 1), date(2023, 12, 1), date(2024, 1, 1)]),
        ("month", [date(2023, 12, 31), date(2024, 1, 31), date(2024, 2, 29)]),
        ("quarter", [date(2023, 9, 30), date(2023, 12, 31), date(2024, 3, 31)]),
        ("year", [date(1968, 1, 1), date(1969, 1, 1), date(1970, 1, 1)]),
        ("week", [date(1969, 12, 28), date(1970, 1, 4), date(1970, 1, 11)]),
        ("weekday", [date(2024, 2, 29), date(2024, 3, 1), date(2024, 3, 4)]),
        ("day", [date(2024, 2, 28), date(2024, 2, 29), date(2024, 3, 1)]),
        ("hour", [datetime(2024, 2, 29, 23), datetime(2024, 3, 1, 0), datetime(2024, 3, 1, 1)]),
        ("number", [1999, 2000, 2001]),
    ],
)
def test_periods_are_neighbours_and_keep_the_dates_of_the_file(every, moments):
    column = pl.Series("t", moments)
    settings = pf.period_settings(column, every)
    numbers = pf.period_numbers(column, settings)
    assert np.diff(numbers).tolist() == [1, 1]
    assert pf.period_dates(numbers, settings).to_list() == moments


def test_the_period_is_found_from_the_dates():
    first = datetime(2024, 1, 1)
    days = [first.date() + timedelta(days=i) for i in range(60)]
    assert pf.find_every(pl.Series(days)) == "day"
    assert pf.find_every(pl.Series([d for d in days if d.weekday() < 5])) == "weekday"
    assert pf.find_every(pl.Series(days[::7])) == "week"
    assert pf.find_every(shops()["month"]) == "month"
    assert pf.find_every(pl.Series([first + timedelta(hours=i) for i in range(9)])) == "hour"
    assert pf.find_every(pl.Series([2001, 2002, 2003])) == "number"


REAL_TIMES = [
    (1, "second", "1 second"),
    (5, "second", "5 seconds"),
    (300, "second", "300 seconds (5 minutes)"),
    (3661, "second", "3,661 seconds (1 hour 1 minute 1 second)"),
    (6, "10 seconds", "60 seconds (1 minute)"),
    (1, "15 minutes", "15 minutes"),
    (5, "15 minutes", "75 minutes (1 hour 15 minutes)"),
    (24, "hour", "24 hours (1 day)"),
    (168, "hour", "168 hours (1 week)"),
    (10, "day", "10 days"),
    (14, "day", "14 days (2 weeks)"),
    (7, "weekday", "7 weekdays"),
    (10, "weekday", "10 weekdays (2 weeks)"),
    (8, "week", "8 weeks"),
    (18, "month", "18 months (1 year 6 months)"),
    (6, "quarter", "6 quarters (1 year 2 quarters)"),
    (2, "year", "2 years"),
    (3, "number", "3 steps"),
]


@pytest.mark.parametrize(("count", "every", "said"), REAL_TIMES)
def test_periods_are_told_in_real_time(count, every, said):
    assert forecasting.real_time(count, every) == said


def readings(rows: int = 3000) -> pl.DataFrame:
    """One made-up reading of a machine per second."""
    when = [datetime(2026, 3, 2, 8) + timedelta(seconds=i) for i in range(rows)]
    return pl.DataFrame({"at": when, "power": 20 + np.sin(np.arange(rows) / 9)})


def test_the_length_of_a_period_is_said_before_and_after_the_split(tmp_path):
    p = start(tmp_path, readings(), "machine", power="target", at="time")
    found = forecasting.find_period(p.store, "machine")
    assert found == {"every": "second", "periods": 3000, "usual": 60}
    assert p.split("machine")["settings"]["horizon"] == found["usual"]
    longer = forecasting.find_period(p.store, "machine", every="minute", combine="mean")
    assert longer == {"every": "minute", "periods": 50, "usual": 8}
    assert p.split("machine", every="minute", combine="mean")["settings"]["horizon"] == longer["usual"]
    split = p.split("machine", horizon=5)
    said = "One period is one second. A forecast goes 5 periods = 5 seconds ahead. The locked test is the last 5 seconds."
    assert split["ahead"] == said and said in show_split(split)
    assert "locked" not in p.split("machine", horizon=5, test_size=0)["ahead"]


def test_the_usual_number_of_periods_is_that_of_the_split_with_blanks_at_the_end(tmp_path):
    df = readings(200).with_columns(
        power=pl.when(pl.int_range(pl.len()) < 120).then("power")  # the last rows are a plan
    )
    p = start(tmp_path, df, "machine", power="target", at="time")
    for more in ({}, {"gaps": "zero"}, {"combine": "sum"}):
        found = forecasting.find_period(p.store, "machine", **more)
        assert found["periods"] == 120
        assert p.split("machine", **more)["settings"]["horizon"] == found["usual"] == 20
    with pytest.raises(PipelineError, match="holds dates"):
        forecasting.find_period(p.store, "machine", every="number")


def test_rows_of_one_period_need_a_decision(tmp_path):
    days = [date(2023, 1, 1) + timedelta(days=i) for i in range(500)]
    df = pl.DataFrame({"day": days, "amount": np.ones(500)})
    df = pl.concat([df, df]).filter(pl.col("day") != date(2023, 3, 5))
    p = start(tmp_path, df, "orders", amount="target", day="time")
    with pytest.raises(PipelineError, match="share a period") as error:
        p.split("orders", horizon=2)
    assert error.value.code == "repeated_periods"
    split = p.split("orders", every="month", combine="sum", horizon=2)
    assert "ends early, on 2024-05-14" in " ".join(split["warnings"])
    panel = pf.build_panel(p.frame("orders", "all"), split["settings"], "amount")
    assert panel["y"][0, :3].tolist() == [62, 56, 60]
    daily = p.split("orders", every="day", combine="sum", gaps="zero", horizon=7)["settings"]
    assert (pf.build_panel(p.frame("orders", "all"), daily, "amount")["y"] == 0).sum() == 1
    assert "1 of 500 periods have no value" in " ".join(p.split("orders", combine="sum")["warnings"])


# ---- windows


def test_windows_are_the_last_periods_and_the_test_comes_last(sales):
    split = sales.store.path / "splits" / sales.store.manifest()["active_split"]["id"]
    dev, test = (store_files.read(split / n) for n in ("dev", "test"))
    assert test["month"].unique().sort().to_list() == [date(2023, m, 1) for m in (9, 10, 11, 12)]
    last = dev.filter(pl.col("__fold") == 3)["month"]
    assert (last.min(), last.max()) == (date(2023, 5, 1), date(2023, 8, 1))
    assert dev.filter(pl.col("__fold") == 0)["month"].max() == date(2022, 8, 1)


def test_impossible_windows_are_refused_with_advice(tmp_path):
    p = start(tmp_path, shops(24))
    with pytest.raises(PipelineError, match="at most 4 ahead"):
        p.split("sales", horizon=12, folds=4)
    with pytest.raises(PipelineError, match="Leave the strategy out"):
        p.split("sales", "random")
    p.roles("sales", month=None)
    with pytest.raises(PipelineError, match="needs a date"):
        p.split("sales")


@pytest.mark.parametrize("model", ["baseline", "last_value", "ets", "ridge", "lightgbm", "catboost"])
def test_a_forecast_never_depends_on_later_values(sales, model):
    """Change everything after each origin. What was said at that origin must stay the same."""
    run = sales.train(model, params={"n_estimators": 20} if model == "lightgbm" else None)
    panel, spec = _panel(sales.store, get_split(sales.store)), run["spec"]
    before = pf.backtest(panel, spec)
    for f, origin in enumerate(before["origins"]):
        y = panel["y"].copy()
        y[:, origin - panel["first"] + 1 :] = 1e6
        after = pf.backtest({**panel, "y": y}, spec)
        np.testing.assert_array_equal(after["predicted"][: f + 1], before["predicted"][: f + 1])


def test_training_never_opens_the_test_rows(sales):
    folder = sales.store.path / "splits" / sales.store.manifest()["active_split"]["id"]
    store_files.find(folder / "test").unlink()
    run = sales.train("ridge")
    sales.backtest(run)
    sales.time_pattern("sales", "sales", "month")


# ---- models


def test_simple_forecasts_by_hand():
    y = np.array([[1.0, 2, 3, 4, 5, np.nan, 7]])
    assert pf.repeat_season(y, 3, 4).tolist() == [[5, 3, 7, 5]]  # the gap falls back one season
    assert pf.usual_change(np.array([[1.0, 2, 4, 7]]), 1).tolist() == [2.0]


@pytest.mark.parametrize(("trend", "season", "phi"), [(0, 0, 1.0), (1, 0, 1.0), (1, 1, 1.0), (1, 1, 0.85)])
def test_smoothing_equals_statsmodels(trend, season, phi):
    from statsmodels.tsa.holtwinters import ExponentialSmoothing

    y = shops()["sales"].to_numpy()[:72]
    alpha, beta, gamma = 0.35, 0.1 if trend else 0.0, 0.2 if season else 0.0
    grid = np.array([[alpha, alpha * beta, phi, gamma, trend, season]])
    errors, ahead = pf.smooth(y[None], grid, 12, 6)
    level, slope, cycle = pf._start(y, bool(trend), 12 if season else 1)
    known = {"initial_level": level}
    fixed = {"smoothing_level": alpha}
    if trend:
        known["initial_trend"], fixed["smoothing_trend"] = slope, beta
        if phi < 1:
            fixed["damping_trend"] = phi
    if season:
        known["initial_seasonal"], fixed["smoothing_seasonal"] = cycle, gamma
    model = ExponentialSmoothing(
        y,
        trend="add" if trend else None,
        damped_trend=phi < 1,
        seasonal="add" if season else None,
        seasonal_periods=12 if season else None,
        initialization_method="known",
        **known,
    )
    theirs = model.fit(optimized=False, **fixed)
    np.testing.assert_allclose(ahead[0, 0], theirs.forecast(6), rtol=1e-9)
    np.testing.assert_allclose(errors[0, 0], theirs.sse, rtol=1e-9)


def test_smoothing_finds_a_line_and_a_season():
    t = np.arange(48.0)
    y = 10 + 2 * t + 5 * np.sin(2 * np.pi * t / 12)
    ahead, forms = pf._smoothing(y[None], {"trend": "auto", "season": "auto"}, 12, 6)
    later = np.arange(48.0, 54)
    np.testing.assert_allclose(ahead[0], 10 + 2 * later + 5 * np.sin(2 * np.pi * later / 12), atol=0.05)
    assert forms[0]["trend"] == "steady" and forms[0]["season"]


def test_learned_models_beat_repeating_the_season(sales):
    for model in ("ridge", "lightgbm"):
        run = sales.train(model)
        assert run["summary"]["mase"]["mean"] < 0.8 * run["baseline"]["mase"]["mean"]
        assert run["explanation"]["permutation"][0]["importance"] > 0
        assert not run["notes"]


def test_one_model_serves_series_of_any_size():
    """The learned models see each series in its own units, so a factor changes nothing but the size."""
    panel = {"names": ["a", "b"], "first": 0, "y": np.vstack([shops()["sales"].to_numpy()[:72]] * 2)}
    panel["y"][1] *= 1000
    settings = {"horizon": 3, "season": 12, "every": "number"}
    spec = {"model": "ridge", "params": {"lags": 0, "alpha": 1.0}, "log_target": False, "split": settings}
    fitted = pf.fit_forecaster(panel, {**spec, "seed": 0, "threads": 1})
    out, _ = pf.forecast(fitted, panel)
    np.testing.assert_allclose(out[1], 1000 * out[0], rtol=1e-9)


def test_a_grid_and_the_logarithm(sales):
    run = sales.tune("ridge", {"alpha": [0.1, 1000.0], "lags": [3, 13]}, log_target=True, metric="mase")
    assert len(run["trials"]) == 4
    assert run["trials"][run["best_trial"] - 1]["mean"] == min(t["mean"] for t in run["trials"])
    assert sales.compare(run, sales.train("ets"))["runs"][1]["comparable"]


def test_wrong_settings_are_named(sales):
    with pytest.raises(PipelineError, match="cannot forecast"):
        sales.train("logistic")
    with pytest.raises(PipelineError, match="no setting depth"):
        sales.train("ets", params={"depth": 3})
    with pytest.raises(PipelineError, match="past values and the calendar"):
        sales.train("ridge", features=["shop"])
    with pytest.raises(PipelineError, match="Unknown metric"):
        sales.train("ets", metric="r2")


def test_sales_are_never_negative_and_ended_series_are_left_out(tmp_path):
    t = np.arange(40)
    when = shops(48)["month"][:40]
    falling = pl.DataFrame({"month": when, "shop": "falls", "sales": np.maximum(100.0 - 3 * t, 0)})
    ended = pl.DataFrame({"month": when[:20], "shop": "ended", "sales": np.arange(20.0)})
    p = start(tmp_path, pl.concat([falling, ended]))
    split = p.split("sales", horizon=3, season=1)
    assert "1 of 2 series have no recent values" in " ".join(split["warnings"])
    out = p.forecast(p.train("ets"), "sales")
    assert out["shop"].unique().to_list() == ["falls"]
    assert out["sales"].min() >= 0 and out["sales_low"].min() >= 0


# ---- ranges


def test_the_range_holds_about_as_often_as_it_says(tmp_path):
    rng = np.random.default_rng(1)
    days = [date(2023, 1, 1) + timedelta(days=i) for i in range(200)]
    parts = [
        pl.DataFrame(
            {"day": days, "shop": f"s{i}", "sales": 100 * (i + 1) + 10 * (i + 1) * rng.normal(size=200)}
        )
        for i in range(20)
    ]
    p = start(tmp_path, pl.concat(parts), sales="target", day="time", shop="group")
    p.split("sales", horizon=7)
    run = p.train("ets")
    assert 0.72 < run["curves"]["in_range"] < 0.88
    assert 0.7 < p.final_evaluation(run)["in_range"] < 0.9


def test_a_range_never_gets_narrower_further_ahead():
    rng = np.random.default_rng(0)
    for rows in (3, 60):
        widths = pf.range_widths(rng.normal(size=(rows, 8)))
        assert len(widths) == 8 and (np.diff(widths) >= 0).all() and widths[0] > 0
    assert pf.range_widths(np.full((3, 2), np.nan)) is None


# ---- after training


def test_scores_can_be_repeated_from_the_stored_forecasts(sales):
    run = sales.train("ets")
    oof = sales.out_of_fold(run)
    by_window = oof.group_by("__fold").agg((pl.col("actual") - pl.col("predicted")).abs().mean().alias("e"))
    assert by_window["e"].mean() == pytest.approx(run["summary"]["mae"]["mean"])
    assert [s["step"] for s in run["curves"]["steps"]] == [1, 2, 3, 4]
    assert {s["series"] for s in run["curves"]["series"]} == {"Lima", "Oslo", "Rome"}


def test_the_final_test_is_recorded_and_shown_afterwards(sales):
    run = sales.train("ridge")
    assert sales.backtest(run, "Oslo")["test"] is None
    look = sales.final_evaluation(run, "Sam")
    assert look["rows"] == 12 and look["scores"]["mase"] < 1
    shown = sales.backtest(run, "Oslo")["test"]
    truth = shops().filter(pl.col("shop") == "Oslo")["sales"][-4:].to_list()
    assert [p["actual"] for p in shown] == truth
    assert "warning" in sales.final_evaluation(sales.train("ets"))


def test_a_forecast_chart_does_not_show_locked_values(sales):
    run = sales.train("ridge")
    before = forecast_view(sales.store, "sales", run=run["id"], series="Rome")
    assert before["history"][-1]["time"] == "2023-08-01"
    assert "test rows" in before["notes"][0]
    assert before["not_shown"] == [
        {"time": f"2023-{m:02d}-01"} for m in (9, 10, 11, 12)
    ]  # a gap in the chart
    assert [p["time"] for p in before["forecast"]] == ["2024-01-01", "2024-02-01", "2024-03-01", "2024-04-01"]
    sales.final_evaluation(run)
    after = forecast_view(sales.store, "sales", run=run["id"], series="Rome")
    assert after["history"][-1]["time"] == "2023-12-01" and not after["notes"]
    assert after["not_shown"] == []


def test_the_forecast_starts_after_the_history_it_is_given(sales, tmp_path):
    run = sales.train("ridge")
    shops(60).write_csv(tmp_path / "older.csv")
    out = sales.forecast(run, tmp_path / "older.csv")
    assert out.columns == ["shop", "month", "sales", "sales_low", "sales_high"]
    assert out["month"].min() == date(2023, 1, 1) and out.height == 12


def test_filters_and_derived_targets_also_apply_to_new_history(tmp_path):
    df = shops().with_columns(price=pl.lit(2.0), kind=pl.lit("sale"))
    noise = df.with_columns(sales=pl.lit(1e6), kind=pl.lit("refund"))
    p = start(tmp_path, pl.concat([df, noise]), sales="ignore")
    p.steps(
        "sales",
        [
            {"op": "filter", "formula": "kind == 'sale'"},
            {"op": "derive", "name": "income", "formula": "sales * price"},
        ],
    )
    p.roles("sales", income="target", month="time", shop="group")
    p.split("sales", horizon=4)
    run = p.train("ets")
    assert set(run["spec"]["inputs"]) == {"month", "shop", "sales", "price", "kind"}
    assert p.forecast(run, "sales")["income"].max() < 30_000
    set_task(p.store, "regression")  # in any other task, what the target is made from gives it away
    p.roles("sales", shop=None)
    warned = p.split("sales")["warnings"]
    assert any("'income' is worked out from price" in w and "answer away" in w for w in warned), warned


def test_a_forecaster_with_a_corrected_value_can_be_registered(tmp_path):
    df = shops().with_row_index("line").with_columns(line=pl.format("L{}", "line"))
    p = start(tmp_path, df)
    row = df.row(10, named=True)
    p.steps(
        "sales",
        [
            {
                "op": "cell",
                "id": "line",
                "is": row["line"],
                "column": "sales",
                "old": row["sales"],
                "new": 77.5,
                "reason": "typing error",
            }
        ],
    )
    p.split("sales", horizon=4)
    run = p.train("ets")
    p.final_evaluation(run)
    assert p.register(run, "demand", **SAID)["version"] == 1


def test_a_registered_forecaster_in_production(sales, tmp_path, capsys):
    run = sales.train("lightgbm", params={"n_estimators": 30})
    sales.final_evaluation(run)
    made = sales.register(run, "demand", **SAID)
    assert made["forecast"] == {"horizon": 4, "every": "month", "time": "month", "group": "shop"}
    sales.promote("demand", 1, by="Sam", reason="first")
    folder = str(sales.store.path)
    assert main(["model", "package", "-p", folder, "demand", "--out", str(tmp_path / "d.lcml")]) == 0
    assert main(["model", "verify", "-p", folder, str(tmp_path / "d.lcml")]) == 0

    client = TestClient(create_app(tmp_path / "d.lcml"))
    rows = shops().filter(pl.col("shop") == "Oslo").with_columns(pl.col("month").cast(pl.String)).to_dicts()
    answer = client.post("/v1/predict", json={"rows": rows}).json()["predictions"]
    assert [a["month"] for a in answer] == ["2024-01-01", "2024-02-01", "2024-03-01", "2024-04-01"]
    own = sales.forecast(run, "sales").filter(pl.col("shop") == "Oslo")["sales"].to_list()
    assert [a["sales"] for a in answer] == pytest.approx(own)
    assert client.get("/v1/schema").json()["forecast"]["horizon"] == 4
    assert "whole history" in client.post("/v1/explain", json={"rows": rows}).text
    with pytest.raises(PipelineError, match="whole history"):
        sales.explain_rows("demand@1")
    with pytest.raises(PipelineError, match="whole history"):
        sales.importance(run)

    (tmp_path / "events.jsonl").write_text("{}\n")
    out = ["--in", str(tmp_path / "events.jsonl"), "--out", str(tmp_path / "s.jsonl"), "--once"]
    capsys.readouterr()
    assert main(["stream", "-p", folder, "--model", "demand", *out]) == 2
    assert "whole history" in capsys.readouterr().err


def test_accuracy_is_checked_on_newer_rows(sales, tmp_path):
    sales.register(sales.train("ridge"), "demand")
    longer = shops(84)
    longer.write_csv(tmp_path / "newer.csv")
    good = sales.drift("demand@1", tmp_path / "newer.csv")
    assert (good["status"], good["from"], good["to"]) == ("ok", "2024-09-01", "2024-12-01")
    assert not good["notes"]
    broken = longer.with_columns(
        pl.when(pl.col("month") >= date(2024, 9, 1))
        .then(pl.col("sales") * 3)
        .otherwise("sales")
        .alias("sales")
    )
    broken.write_csv(tmp_path / "broken.csv")
    arguments = [
        "drift",
        "-p",
        str(sales.store.path),
        "--model",
        "demand@1",
        "--in",
        str(tmp_path / "broken.csv"),
    ]
    assert main(arguments) == 5
    shops(12).filter(pl.col("month") < date(2018, 5, 1)).write_csv(tmp_path / "short.csv")
    assert sales.drift("demand@1", tmp_path / "short.csv")["status"] == "too few rows"
    shops(66).write_csv(tmp_path / "older.csv")
    assert "already known" in sales.drift("demand@1", tmp_path / "older.csv")["notes"][0]


@pytest.mark.parametrize("late", [{}, {"delay": 2, "step": 3, "level": 0.9}])
@pytest.mark.parametrize("model", ["lightgbm", "season_average"])
def test_an_export_repeats_the_run_and_the_forecast(sales, tmp_path, model, late):
    if late:
        sales.split("sales", horizon=4, **late)
    run = sales.train(model, params={"n_estimators": 20} if model == "lightgbm" else {"seasons": 3})
    out = tmp_path / "export"
    made = sales.export(run, out, score_table="sales")
    assert "portable_forecast.py" in made["files"]
    # -I and another folder: nothing of lowcodeml can be picked up by accident
    code = f"import sys, runpy; sys.path[0:0] = [{str(out)!r}]; sys.modules['lowcodeml'] = None; runpy.run_path({str(out / 'run.py')!r}, run_name='__main__')"
    done = subprocess.run(
        [sys.executable, "-I", "-c", code], capture_output=True, text=True, timeout=PATIENCE
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert "identical to the original" in done.stdout
    assert json.loads((out / "pipeline.json").read_text("utf-8"))["spec"]["split"]["horizon"] == 4


def test_what_does_not_fit_a_forecast_says_so(sales):
    run = sales.train("ets")
    for ask in (
        lambda: sales.explain_row(run, row=1),
        lambda: sales.largest_errors(run),
        lambda: sales.partial_dependence(run, "shop"),
        lambda: sales.slices(run, "shop"),
    ):
        with pytest.raises(PipelineError):
            ask()


# ---- looking at a series


def test_trend_season_and_autocorrelation(tmp_path):
    p = start(tmp_path, shops())
    r = p.time_pattern("sales", "sales", "month", group="shop", series="Oslo")
    assert r["every"] == "month" and r["names"] == ["Rome", "Oslo", "Lima"]
    top = max(r["effects"], key=lambda e: e["effect"])
    assert top["place"] == "April" and top["effect"] == pytest.approx(25, abs=4)
    assert r["strength"]["trend"] > 0.9 and r["strength"]["season"] > 0.9 and r["season_shown"]
    assert "rose" in r["sentence"] and "April" in r["sentence"]
    assert r["autocorrelation"][0]["value"] > r["chance_limit"]
    point = r["points"][10]
    assert point["value"] == pytest.approx(point["trend"] + point["season"] + point["rest"])
    assert r["scope"]["note"].endswith("rows, shop Oslo") and r["scope"]["note"].startswith(
        f"{r['scope']['total']:,} of "
    )
    part = p.time_pattern("sales", "sales", "month", group="shop", series="Oslo", where="sales > 0")
    assert "rows where sales > 0, shop Oslo" in part["scope"]["note"]


def test_noise_has_no_pattern(tmp_path):
    noise = np.random.default_rng(3).normal(100, 5, 120)
    df = pl.DataFrame({"year": np.arange(1900, 2020), "level": noise})
    p = start(tmp_path, df, "river", level="target", year="time")
    days = pl.date_range(pl.date(2024, 1, 1), pl.date(2024, 4, 29), eager=True)
    pl.DataFrame({"day": days, "level": noise}).write_parquet(tmp_path / "daily.parquet")
    p.add(tmp_path / "daily.parquet", "daily")
    r = p.time_pattern("daily", "level", "day")
    assert r["effects"] and not r["season_shown"] and "no clear season" in r["sentence"]
    assert all(q["rest"] == pytest.approx(q["value"] - q["trend"]) for q in r["points"])
    r = p.time_pattern("river", "level", "year")
    assert r["every"] == "number" and not r["effects"]
    assert "no clear trend" in r["sentence"]


def test_the_command_line(tmp_path, capsys):
    shops().write_csv(tmp_path / "sales.csv")
    p = ["-p", str(tmp_path / "x")]
    assert main(["create", str(tmp_path / "x"), "--task", "forecasting"]) == 0
    assert main(["add", *p, str(tmp_path / "sales.csv")]) == 0
    assert main(["roles", *p, "sales", "sales=target", "month=time", "shop=group"]) == 0
    assert main(["pattern", *p, "sales", "sales", "month"]) == 0
    assert "highest at April" in capsys.readouterr().out
    assert main(["split", *p, "sales", "--horizon", "4", "--folds", "3"]) == 0
    assert main(["train", *p, "ets"]) == 0
    capsys.readouterr()
    assert main(["backtest", *p, "1", "--series", "Oslo"]) == 0
    assert "window 3" in capsys.readouterr().out


def test_preparation_does_not_apply(sales):
    for ask in (lambda: sales.train("ridge", prep="auto"), lambda: sales.preview_prep("ridge")):
        with pytest.raises(PipelineError, match="past values and the calendar"):
            ask()


def test_groups_and_forecasts_live_in_one_project(sales, tmp_path):
    shops().with_columns(size=pl.col("sales").log()).write_csv(tmp_path / "sizes.csv")
    sales.add(tmp_path / "sizes.csv", "sizes")
    forecast, groups = sales.train("ets"), sales.find_groups("sizes", 2)
    made = sales.register(groups, "kinds")
    assert (made["forecast"], made["task"]) == (None, "clustering")
    sales.predict(groups, "sizes", tmp_path / "kinds.csv")
    assert pl.read_csv(tmp_path / "kinds.csv").height == shops().height
    with pytest.raises(PipelineError):
        sales.backtest(groups)
    assert sales.forecast(forecast, "sales").height == 12


def bursts() -> pl.DataFrame:
    """Games of three hours, three days a week, half a year long, with 40 rows in every quarter of an hour."""
    days = [datetime(2024, 8, 1) + timedelta(days=d) for d in range(190)]
    starts = [d + timedelta(hours=18) for d in days if d.weekday() in (3, 6, 0)]
    times = [s + timedelta(seconds=22.5 * i) for s in starts for i in range(480)]
    return pl.DataFrame({"at": times, "x": np.random.default_rng(5).uniform(0, 120, len(times))})


def test_rows_in_bursts_get_a_period_that_fits_them(tmp_path):
    p = start(tmp_path, bursts(), "games", x="target", at="time")
    r = p.time_pattern("games", "x", "at")
    assert r["every"] == "week" and r["filled"] == 1 and "come in bursts" in r["notes"][0]
    assert all(50 < point["value"] < 70 for point in r["points"])  # the average of positions, not their sum
    assert r["measure"] == "average x" and "average x" in r["sentence"]

    # Whoever asks for the short periods sees the values, and no pattern that only describes the gaps.
    r = p.time_pattern("games", "x", "at", every="15 minutes")
    known = [point for point in r["points"] if point["value"] is not None]
    assert (
        len(r["points"]) == r["periods"] > 17_000
        and len(known) == bursts()["at"].dt.truncate("15m").n_unique()
    )
    assert (r["enough"], r["longer"], r["effects"], r["autocorrelation"]) == (False, "week", [], [])
    assert "too few for a trend or a season" in r["sentence"] and known[0]["trend"] is None
    # No rows can also mean zero. Then nothing is empty.
    assert p.time_pattern("games", "x", "at", every="day", gaps="zero", combine="sum")["enough"]


def test_a_few_gaps_stay_open_and_do_not_count_as_memory(tmp_path):
    rng = np.random.default_rng(2)
    days = [date(2024, 1, 1) + timedelta(days=i) for i in range(300)]
    df = pl.DataFrame({"day": days, "v": rng.normal(10, 1, 300)}).filter(pl.Series(rng.random(300) > 0.4))
    p = start(tmp_path, df, "t", v="target", day="time")
    r = p.time_pattern("t", "v", "day", every="day")
    assert r["enough"] and r["measure"] == "v" and "leave them open" in " ".join(r["notes"])
    empty = [point for point in r["points"] if point["value"] is None]
    assert empty and all(e["rest"] is None and e["trend"] is not None for e in empty)
    assert abs(r["autocorrelation"][0]["value"]) < 0.2  # a straight line through the gaps gives about 0.4


# ---- simple guesses, starts and the verdict


def hours(days: int = 90, seed: int = 0) -> pl.DataFrame:
    """Hourly use of power. Every day has its peak, except at the quiet weekend."""
    rng = np.random.default_rng(seed)
    when = [datetime(2024, 1, 1) + timedelta(hours=i) for i in range(24 * days)]
    busy = np.array([w.weekday() < 5 for w in when])
    peak = np.array([np.exp(-(((w.hour - 13) / 4) ** 2)) for w in when])
    return pl.DataFrame({"at": when, "power": 20 + 12 * peak * busy + rng.normal(0, 1.5, len(when))})


def test_an_average_of_seasons_skips_blanks_and_needs_two_of_them():
    y = np.array([[1.0, 2, 3, 4, 5, 9, 7, np.nan]])  # two places in a season
    assert pf.repeat_season(y, 2, 3, 3).tolist() == [[(3 + 5 + 7) / 3, (4 + 9) / 2, (3 + 5 + 7) / 3]]
    alone = np.array([[np.nan, np.nan, np.nan, 8, 5, np.nan]])
    assert pf.repeat_season(alone, 2, 2, 3).tolist() == [[5, 5]]  # one value is no average: the last one
    settings = pf.check_forecaster("season_average", {"seasons": 2, "periods": 3})
    spec = {"split": {"horizon": 2, "season": 2}, "model": "season_average", "params": settings}
    fitted = {"spec": {**spec, "log_target": False}, "model": {"kind": "history"}}
    out, _ = pf.forecast(fitted, {"names": ["a"], "y": np.arange(6.0)[None]})
    assert out.tolist() == [[1.5, 2.5]]
    for wrong in ({"seasons": 13}, {"seasons": 2.5}, {"periods": -1}):
        with pytest.raises(PipelineError, match="whole number"):
            pf.check_forecaster("season_average", wrong)


def test_the_average_of_four_weeks_is_the_guess_to_beat(tmp_path):
    """Repeating yesterday is wrong on every Saturday and Monday, so it is no honest rival."""
    p = start(tmp_path, hours(), "meter", power="target", at="time")
    settings = p.split("meter", horizon=24)["settings"]
    assert (settings["step"], settings["folds"], settings["delay"]) == (25, 10, 0)
    run = p.train("baseline")
    guess = run["guess"]
    assert guess["label"] == "the average of the last 4 weeks" and not guess["too_short_for"]
    said = {g["label"]: g["score"] for g in guess["all"]}
    assert (
        said["repeating the last day"]
        == run["summary"]["mae"]["mean"]
        == max(v for k, v in said.items() if "day" in k and "average" not in k)
    )
    assert (
        guess["label"] == min(said, key=said.get)
        and said["repeating the last week"] < said["repeating the last day"]
    )
    assert run["baseline"]["mae"]["mean"] == said[guess["label"]]
    assert "not better than the average of the last 4 weeks" in " ".join(run["notes"])
    assert run["tried"]["answer"] != "better" and "worse" in p.summary(run)["text"]
    # The same guess counts on the test rows, and what is worse than it does not go into production unasked.
    p.final_evaluation(run)
    p.register(run, "power")
    failed = {c["gate"] for c in registry.gates(p.store, "power", 1) if not c["passed"]}
    assert "better than the average of the last 4 weeks" in failed
    assert "better than the average of the last 4 weeks on the test rows" in failed
    # As a model of its own it is the guess, which is not compared with itself.
    same = p.train("season_average", params={"periods": 168})
    assert same["summary"]["mae"] == run["baseline"]["mae"] and "answer" not in same["tried"]
    assert "best of the simple guesses" in p.summary(same)["text"]


@pytest.mark.parametrize(
    ("latest", "horizon", "season", "found"),
    [
        (24 * 59 - 24, 24, 24, (10, 25)),  # hours: the starts move through the day
        (96 - 12, 12, 12, (5, 12)),  # 13 would leave four
        (84 - 12, 12, 12, (4, 12)),
        (200, 14, 7, (10, 15)),
        (400, 1, 12, (10, 5)),  # at least a tenth of a season, and no factor in common
        (40, 3, 1, (10, 3)),
    ],
)  # fmt: skip
def test_the_starts_are_found(latest, horizon, season, found):
    assert forecasting._starts(latest, horizon, season, None, None) == found


def test_a_history_too_short_for_a_verdict_says_so_before_training(tmp_path):
    p = start(tmp_path, shops(96), "sales")
    for more in ({}, {"step": 3}):
        split = p.split("sales", horizon=12, **more)
        assert "This history is too short for a verdict" in " ".join(split["warnings"])
    run = p.train("ets")
    assert run["tried"]["answer"] is None and "Too few separate starts" in p.summary(run)["text"]
    assert "too short for a verdict" not in " ".join(p.split("sales", horizon=6)["warnings"])
    assert "Use more windows" in " ".join(p.split("sales", horizon=6, folds=2)["warnings"])
    with pytest.raises(PipelineError, match="at least one period"):
        p.split("sales", horizon=6, step=0)


def test_side_by_side_windows_are_those_of_before():
    settings = {"horizon": 4, "folds": 5, "step": 4, "delay": 0, "last": 99, "test_size": 0.2}
    old = {k: v for k, v in settings.items() if k not in ("step", "delay")}
    assert pf.window_origins(settings) == pf.window_origins(old) == [95 - 4 * (5 - f) for f in range(5)]
    df, period = pl.DataFrame({"t": np.arange(100)}), {"time": "t", "every": "number"}
    folds = pf.assign_windows(df, {**settings, **period})
    assert np.array_equal(folds, pf.assign_windows(df, {**old, **period}))
    assert folds[-4:].tolist() == [-1] * 4 and folds[75:79].tolist() == [0, 1, 1, 1]
    # Overlapping windows are cut by their starts, and share a block.
    close = {**settings, "step": 1}
    assert pf.window_origins(close) == [87, 88, 89, 90, 91] and pf.window_blocks(close) == [1, 0, 0, 0, 0]


@pytest.mark.parametrize("model", ["season_average", "ets", "ridge"])
def test_data_that_arrives_late_is_not_used(sales, model):
    """With a delay of two months, a forecast does not know the two months before its window."""
    settings = sales.split("sales", horizon=4, delay=2)["settings"]
    run = sales.train(model)
    panel, spec = _panel(sales.store, get_split(sales.store)), run["spec"]
    before = pf.backtest(panel, spec)
    origins = np.array(before["origins"])
    assert origins[-1] == settings["last"] - 4 - 4 - 2
    for f, origin in enumerate(origins):
        y = panel["y"].copy()
        y[:, origin - panel["first"] + 1 :] = 1e6
        after = pf.backtest({**panel, "y": y}, spec)
        np.testing.assert_array_equal(after["predicted"][: f + 1], before["predicted"][: f + 1])
    np.testing.assert_array_equal(
        before["actual"][-1], panel["y"][:, -4:]
    )  # compared with the last development periods
    # The final test starts two months earlier too, and new forecasts begin two months after the last value.
    fitted = json.loads((sales.store.path / "runs" / run["id"] / "model.json").read_text("utf-8"))
    looked = forecasting.test_forecast(sales.store, get_split(sales.store), fitted)
    known = pf.cut(panel, pf.last_period(panel) - 2)
    np.testing.assert_array_equal(looked["predicted"], pf.forecast(fitted, known)[0])
    assert sales.forecast(run, "sales")["month"].min() == date(2024, 3, 1)
    view = forecast_view(sales.store, "sales", run=run["id"])
    assert [r["time"] for r in view["not_shown"]][-2:] == ["2024-01-01", "2024-02-01"]


def _errors(rng, repeats, series, periods):
    """Errors of a forecast that carry over from one period to the next."""
    noise, out = rng.normal(size=(repeats, series, periods)), np.empty((repeats, series, periods))
    out[..., 0] = noise[..., 0]
    for t in range(1, periods):
        out[..., t] = 0.5 * out[..., t - 1] + np.sqrt(0.75) * noise[..., t]
    return out


@pytest.mark.parametrize(
    ("latest", "horizon", "season", "folds", "step"),
    [(84, 12, 12, None, None), (24 * 59, 24, 24, None, None), (128, 12, 12, 20, 3)],
)  # fmt: skip
@pytest.mark.parametrize("series", [1, 50])
def test_equally_good_forecasts_are_rarely_called_better(latest, horizon, season, folds, step, series):
    """2,000 made-up histories: two forecasts that are equally good, then one whose error is a fifth lower."""
    rng, repeats = np.random.default_rng(1), 2000 if series == 1 else 1000
    folds, step = forecasting._starts(latest, horizon, season, folds, step)
    split = {"horizon": horizon, "folds": folds, "step": step, "last": latest + horizon, "test_size": 0}
    spec = {"metric": "mae", "split": split}
    at = np.array(pf.window_origins(split))
    at = at - at[0]
    assert len(set(pf.window_blocks(split))) >= 5
    first, second = (np.abs(_errors(rng, repeats, series, at[-1] + horizon)) for _ in range(2))

    def scores(errors, size=1.0):
        return size * np.stack([errors[..., a : a + horizon].mean(axis=(1, 2)) for a in at], axis=1)

    def called(mine, theirs):
        found = [
            forecasting.judge(spec, [{"mae": v} for v in a], [{"mae": v} for v in b])["answer"]
            for a, b in zip(mine, theirs, strict=True)
        ]
        return found.count("better") / len(found)

    assert called(scores(first), scores(second)) <= 0.045  # 2.5% by the rule, and what chance adds here
    better = called(scores(first, 0.8), scores(second))
    assert better == 1 if series == 50 else better > 0.1


@pytest.mark.parametrize("blocks", [5, 10])
def test_an_honest_range_is_rarely_called_wrong(blocks):
    """The share inside one window of 12 values is often far from 80%, although the range is right."""
    rng = np.random.default_rng(2)
    inside = rng.random((1500, blocks, 12))
    side = {"horizon": 12, "step": 12, "last": 500, "test_size": 0}
    right = [
        [forecasting._range_right((r < share).mean(axis=1), {**side, "folds": blocks}, 0.8) for r in inside]
        for share in (0.8, 0.6)
    ]
    assert right[0].count(False) / len(right[0]) <= 0.10
    assert right[1].count(False) / len(right[1]) > 0.3
    assert forecasting._range_right(np.full(4, 0.2), {**side, "folds": 4}, 0.8) is None


def test_a_range_can_hold_more_when_there_is_enough_to_measure_it(tmp_path):
    p = start(tmp_path, hours(), "meter", power="target", at="time")
    with pytest.raises(PipelineError, match="needs 20 separate starts"):
        p.split("meter", horizon=24, level=0.95)
    with pytest.raises(PipelineError, match="from 50% to 95%"):
        p.split("meter", horizon=24, level=0.99)
    usual = p.split("meter", horizon=24) and p.train("season_average", params={"periods": 168})
    p.split("meter", horizon=24, level=0.9)
    wide = p.train("season_average", params={"periods": 168})
    assert wide["curves"]["range_level"] == 0.9 and usual["curves"]["range_level"] == 0.8
    assert usual["curves"]["range_right"] and wide["curves"]["in_range"] > usual["curves"]["in_range"]


def test_a_start_that_decides_is_named(tmp_path):
    df = hours().with_columns(
        power=pl.when(pl.col("at").dt.date() == date(2024, 3, 20)).then(200).otherwise("power")
    )
    p = start(tmp_path, df, "meter", power="target", at="time")
    p.split("meter", horizon=24)
    run = p.train("season_average")
    assert run["tried"]["decides"]["share"] > 0.25
    assert "makes up" in " ".join(run["notes"]) and "2024-03-" in run["tried"]["decides"]["from"]


# ---- a day and a week at once


def test_hours_repeat_with_the_day_and_the_week(tmp_path):
    p, found = start(tmp_path, hours(), "meter", power="target", at="time"), {}
    for season, wanted in ((24, None), (None, 168), ("24, 168", 168)):
        settings = p.split("meter", horizon=24, folds=5, season=season)["settings"]
        assert (settings["season"], settings.get("second_season")) == (24, wanted)
        run = p.train("ridge")
        found[season] = run["summary"]["mase"]["mean"]
    assert found[None] == found["24, 168"] < 0.95 * found[24]
    assert "It does not know the one of 168" in " ".join(p.train("ets")["notes"])

    seen = p.time_pattern("meter", "power", "at")
    days = {e["place"]: e["effect"] for e in seen["second"]["effects"]}
    assert min(days["Saturday"], days["Sunday"]) < max(days["Saturday"], days["Sunday"]) < -1
    assert "It also repeats with the week" in seen["sentence"]
    parts = pl.DataFrame(seen["points"])
    assert (parts["value"] - parts["trend"] - parts["season"] - parts["rest"]).abs().max() < 1e-6


def test_every_day_alike_shows_no_week(tmp_path):
    rng, t = np.random.default_rng(1), np.arange(24 * 60)
    power = 20 + 5 * np.sin(2 * np.pi * t / 24) + rng.normal(0, 1, len(t))
    p = start(tmp_path, hours(60).with_columns(power=pl.Series(power)), "meter", power="target", at="time")
    seen = p.time_pattern("meter", "power", "at")
    assert seen["season_shown"] and seen["second"] is None and "week" not in seen["sentence"]


def test_a_second_season_must_fit(tmp_path):
    p = start(tmp_path, hours(30), "meter", power="target", at="time")
    for season, said in (
        ("24, 100", "whole number of times"),
        ("a day", "Write a season"),
        ("24, 720", "two full ones"),
    ):
        with pytest.raises(PipelineError, match=said):
            p.split("meter", horizon=24, folds=3, season=season)
    # Too short for two weeks before the first window, so only the day counts, as before.
    assert "second_season" not in p.split("meter", horizon=24, folds=16)["settings"]
