"""ARIMA with a season and columns known in advance, and the average of several models."""

import json
from datetime import date, timedelta

import numpy as np
import polars as pl
import pytest
from test_known_ahead import promotions, start

import lowcodeml as lc
from lowcodeml import portable_forecast as pf
from lowcodeml.forecasting import _panel
from lowcodeml.portable import PipelineError
from lowcodeml.training import get_split


def months(periods: int = 120, seed: int = 0, slope: float = 0.3) -> np.ndarray:
    """A series with a slope, a year, and errors that remember the last ones."""
    rng = np.random.default_rng(seed)
    noise = rng.normal(0, 4, periods + 1)
    t = np.arange(periods)
    return 200 + slope * t + 25 * np.sin(2 * np.pi * t / 12) + noise[1:] + 0.6 * noise[:-1]


def spec(model="arima", season=12, horizon=12, **params) -> dict:
    split = {"every": "number", "season": season, "horizon": horizon}
    if isinstance(season, tuple):
        split |= {"season": season[0], "second_season": season[1]}
    given = {k.replace("__", "."): v for k, v in params.items()}
    return {
        "model": model,
        "params": pf.check_forecaster(model, given),
        "split": split,
        "seed": 1,
        "threads": 1,
        "log_target": False,
    }


def panel(*series: np.ndarray, first: int = 0) -> dict:
    return {"names": [f"s{i}" for i in range(len(series))], "first": first, "y": np.stack(series)}


def ahead(one: dict, known: dict) -> np.ndarray:
    return pf.forecast(json.loads(json.dumps(pf.fit_forecaster(known, one))), known)[0]


# ---- the calculation


@pytest.mark.parametrize(
    "orders", [(1, 1, 1, 0, 1, 1), (2, 0, 0, 1, 1, 0), (0, 1, 2, 0, 0, 0), (1, 0, 1, 0, 0, 0)]
)
def test_forecasts_lie_close_to_those_of_statsmodels(orders):
    from statsmodels.tsa.statespace.sarimax import SARIMAX

    y = months(slope=0.0)
    p, d, q, *long = orders
    trend = "c" if d + long[1] == 0 else None
    other = SARIMAX(
        y - y.mean() if trend is None else y,
        order=(p, d, q),
        seasonal_order=(*long, 12 if any(long) else 0),
        # With one difference, ours always has a slope.
        exog=np.arange(len(y)) / len(y) if d + long[1] == 1 else None,
        trend=trend,
    ).fit(disp=0, maxiter=200)
    future = np.arange(len(y), len(y) + 12)[:, None] / len(y) if d + long[1] == 1 else None
    theirs = other.forecast(12, exog=future) + (0 if trend else y.mean())
    mine = ahead(spec(orders=list(orders)), panel(y))[0]
    assert np.abs(mine - theirs).max() < 0.01 * np.abs(theirs).mean()


def test_any_numbers_give_weights_that_do_not_explode():
    rng = np.random.default_rng(0)
    for _ in range(1000):
        orders = [
            int(v)
            for v in (rng.integers(0, 4), 0, rng.integers(0, 4), rng.integers(0, 3), 0, rng.integers(0, 3))
        ]
        raw = rng.normal(0, 5, sum(orders))
        for side in pf._filters(raw, orders, 4):
            if len(side) > 1:
                assert np.abs(np.roots(side)).max() < 1 + 1e-6


def test_the_orders_follow_the_series():
    season = pf.fit_forecaster(panel(months()), spec())["model"]["series"]["s0"]
    assert season["orders"][4] == 1 and season["season"] == 12
    walk = np.cumsum(np.random.default_rng(1).normal(0, 1, 200))
    assert pf.fit_forecaster(panel(walk), spec(season=1))["model"]["series"]["s0"]["orders"][1] == 1
    plain = np.random.default_rng(2).normal(50, 3, 150)
    assert pf.fit_forecaster(panel(plain), spec(season=1))["model"]["series"]["s0"]["orders"][:3] == [0, 0, 0]
    short = pf.fit_forecaster(panel(months(30)), spec())["model"]["series"]["s0"]
    assert short["season"] == 1  # two and a half years do not show a year


def test_a_season_and_a_slope_go_on():
    y = months(132)
    found = ahead(spec(), panel(y[:120]))[0]
    assert np.abs(found - y[120:]).mean() < 0.6 * pf.usual_change(y[None, :120], 1)[0]


def test_two_seasons_are_drawn_with_waves():
    t = np.arange(24 * 7 * 8)
    y = (
        100
        + 20 * np.sin(2 * np.pi * t / 24)
        + 15 * (t // 24 % 7 >= 5)
        + np.random.default_rng(0).normal(0, 2, len(t))
    )
    known = panel(y[:-48], first=17)
    fitted = pf.fit_forecaster(known, spec(season=(24, 168), horizon=48))
    mine = fitted["model"]["series"]["s0"]
    assert mine["season"] == 1 and {s for s, _ in mine["waves"]} == {24, 168}
    assert np.abs(pf.forecast(fitted, known)[0][0] - y[-48:]).mean() < 4


def test_an_unknown_period_and_a_flat_series_are_no_problem():
    y = months()
    holes = y.copy()
    holes[[20, 50, 51, 90]] = np.nan
    whole, less = (
        ahead(spec(orders="0,1,1,0,1,1"), panel(y))[0],
        ahead(spec(orders="0,1,1,0,1,1"), panel(holes))[0],
    )
    assert np.abs(whole - less).mean() < 4
    assert np.allclose(ahead(spec(season=1), panel(np.full(60, 7.0)))[0], 7.0)
    late = np.r_[np.full(40, np.nan), months(80)]
    assert np.isfinite(ahead(spec(), panel(late))).all()


def test_series_that_cannot_have_a_model_are_named():
    holes = months()
    holes[::5] = np.nan
    fitted = pf.fit_forecaster(panel(months(), holes), spec())
    assert "1 of 2 series have no ARIMA model" in fitted["model"]["notes"][0]
    assert "more than 10% of its periods are unknown" in fitted["model"]["notes"][0]
    assert np.isfinite(pf.forecast(fitted, panel(months(), holes))[0]).all()
    with pytest.raises(PipelineError, match="more than 10%"):
        pf.fit_forecaster(panel(holes), spec())


def test_a_shortened_history_is_told(monkeypatch):
    monkeypatch.setattr(pf, "MOST_HISTORY", 100)
    begins_late = np.r_[np.full(60, np.nan), months(60)]  # nothing of it is left out
    notes = pf.fit_forecaster(panel(months(), begins_late), spec())["model"]["notes"]
    assert notes[0].startswith(
        "1 of 2 series learned from the latest part of the history only: at most 100 periods"
    )
    assert not pf.fit_forecaster(panel(begins_late), spec())["model"]["notes"]


def test_orders_can_be_given():
    assert pf.check_forecaster("arima", {"orders": "(1, 1, 1)"})["orders"] == "1,1,1,0,0,0"
    assert pf.check_forecaster("arima", {"orders": [1, 0, 1, 0, 1, 1]})["orders"] == "1,0,1,0,1,1"
    assert pf.check_forecaster("arima", {})["orders"] == "auto"
    for wrong, why in (
        ("1,1", "six whole numbers"),
        ("a,b,c", "six whole"),
        ("9,1,1", "too large"),
        ("4,1,4", "too large"),
    ):
        with pytest.raises(PipelineError, match=why):
            pf.check_forecaster("arima", {"orders": wrong})
    with pytest.raises(PipelineError, match="season can't be no"):
        pf.check_forecaster("arima", {"orders": "1,1,1,0,1,1", "season": "no"})


def test_a_newer_file_keeps_the_orders_and_learns_the_numbers_again():
    y = months(140)
    fitted = pf.fit_forecaster(panel(y[:120]), spec())
    saved = fitted["model"]["series"]["s0"]
    _, forms = pf.forecast(fitted, panel(y))
    assert (
        forms[0]["how"] == "again"
        and forms[0]["orders"] == saved["orders"]
        and forms[0]["raw"] != saved["raw"]
    )
    _, forms = pf.forecast(fitted, panel(y[60:120], first=60))
    assert forms[0]["how"] == "shorter" and forms[0]["raw"] == saved["raw"]
    _, forms = pf.forecast(fitted, panel(y[:120]))
    assert forms[0]["how"] == "saved"
    newer = {**panel(y, months(140, 5)), "names": ["s0", "other"]}
    _, forms = pf.forecast(fitted, newer)
    assert forms[1]["how"] == "new"
    said = pf._used_notes(forms, True)
    assert said == ["other was not in training, so ARIMA looked for its orders now, untested."]


# ---- columns known in advance


@pytest.fixture
def one(tmp_path):
    p = start(tmp_path, promotions(2, 200, 7), promo="ahead", visitors="until_now", kind="fixed")
    p.split("sales", horizon=7, folds=3, events={"2023-04-09": "Easter", "2023-05-28": "Fair"})
    return p


def test_a_column_known_in_advance_gets_a_weight_in_words(one):
    run = one.train("arima", log_target=True)
    effects = {(e["series"], e["name"]): e for e in run["explanation"]["effects"]}
    promo = effects["shop 1", "promo"]
    assert 0.35 < promo["low"] < 0.5 < promo["high"] < 0.65 or abs(promo["effect"] - 0.5) < 0.1
    assert promo["said"].startswith("Each day with promo raises sales by ")
    assert "% (" in promo["said"]
    assert any("does not use visitors, kind. It learns each series alone" in n for n in run["notes"])
    plain = one.train("ets")
    assert run["summary"]["mae"]["mean"] < 0.8 * plain["summary"]["mae"]["mean"]


def test_later_values_change_no_forecast(one):
    split = get_split(one.store, one.train("arima")["split"])
    whole = _panel(one.store, split)
    start_ = pf.window_origins(split["settings"])[0]
    changed = {**whole, "y": whole["y"].copy()}
    changed["y"][:, start_ - whole["first"] + 1 :] *= 7
    made = {**spec(), "split": split["settings"]}
    found = [
        pf.forecast(pf.fit_forecaster(pf.cut(p, start_), made), pf.cut(p, start_))[0]
        for p in (whole, changed)
    ]
    assert np.array_equal(*found)


def test_too_many_columns_are_refused_and_holidays_share_a_weight():
    days = [[str(date(1970, 1, 5) + timedelta(days=9 * i)), f"day {i}"] for i in range(9)]
    made = spec(season=7, horizon=7)
    made["split"] |= {"every": "day", "anchor": 0, "events": {"days": days, "before": 0, "after": 0}}
    y = months(80)
    fitted = pf.fit_forecaster(panel(y), made)
    assert [w["name"] for w in fitted["model"]["series"]["s0"]["weights"]] == ["any listed day"]
    assert "all listed days share one" in fitted["model"]["notes"][0]
    rng = np.random.default_rng(0)
    known = {f"c{i}": {"use": "ahead", "labels": None, "x": rng.normal(size=(1, 92))} for i in range(9)}
    with pytest.raises(PipelineError, match="too few for 9 columns"):
        pf.fit_forecaster({**panel(y), "known": known}, spec())


# ---- the average


def test_an_average_is_the_average(one):
    split = get_split(one.store, one.train("ets")["split"])
    known = _panel(one.store, split)
    made = {**spec("average"), "split": split["settings"]}
    whole = pf.fit_forecaster(known, made)
    parts = [pf.forecast(pf.fit_forecaster(known, m), known)[0] for m in pf.members_of(made)]
    assert np.allclose(pf.forecast(whole, known)[0], (parts[0] + parts[1]) / 2)
    assert [m["share"] for m in whole["model"]["members"]] == [0.5, 0.5]
    tests = [pf.backtest(known, m) for m in pf.members_of(made)]
    straight, put = pf.backtest(known, made), pf.average_tests(tests, made)
    assert np.allclose(straight["predicted"], put["predicted"]) and np.allclose(
        straight["errors"], put["errors"]
    )
    for a, b in zip(straight["scores"], put["scores"], strict=True):
        assert a == pytest.approx(b)


def test_a_member_worse_than_the_simple_guess_is_left_out(tmp_path):
    t = np.arange(300)
    y = 100 + 40 * np.sin(2 * np.pi * t / 7) + 0.5 * t + np.random.default_rng(0).normal(0, 1, 300)
    df = pl.DataFrame({"day": [date(2023, 1, 1) + timedelta(days=int(d)) for d in t], "sales": y})
    df.write_csv(tmp_path / "sales.csv")
    p = lc.create(tmp_path / "p", task="forecasting")
    p.add(tmp_path / "sales.csv")
    p.roles("sales", sales="target", day="time")
    p.split("sales", horizon=7, folds=4)
    run = p.train("average", params={"models": ["ets", "arima", "last_value"]})
    assert run["spec"]["params"]["models"] == ["ets", "arima"]
    assert run["label"] == "Average of smoothing and ARIMA"
    assert any(
        n.startswith("Left out of the average: Repeat the last value is worse than") for n in run["notes"]
    )
    with pytest.raises(PipelineError, match=r"nothing to average.*Train Ithax-ML - ARIMA alone"):
        p.train("average", params={"models": "arima+last_value"})
    with pytest.raises(PipelineError, match="two or three"):
        p.train("average", params={"models": ["arima"]})
    found = p.tune(trials=6, models=["ets", "arima", "last_value"], stack=True)
    assert found["trials"][-1]["model"] == "average"
    assert found["tuning"]["said"]


def test_a_second_start_finds_better_numbers():
    """From one start the search can stop too early. The better of two is never worse than either."""
    rng, gained = np.random.default_rng(4), 0
    for _ in range(12):
        e = rng.normal(size=152)
        y = 50 + np.cumsum(e[2:] - 0.9 * e[1:-1] + 0.5 * e[:-2])
        none = np.zeros((len(y), 0))
        first = pf._fit_orders(y, none, [2, 1, 2, 0, 0, 0], 1, True)["cost"]
        best = pf._best_fit(y, none, [2, 1, 2, 0, 0, 0], 1)["cost"]
        assert best <= first
        gained += best < first - 1
    assert gained
