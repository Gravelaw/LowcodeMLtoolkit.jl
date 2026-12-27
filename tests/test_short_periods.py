"""Forecasts of seconds and minutes, as sensors give them."""

import datetime as dt

import numpy as np
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import portable_forecast as pf
from lowcodeml.portable import PipelineError

START = dt.datetime(2026, 3, 2)


def made(count: int, seconds: float, season: int, longer: int = 0, seed: int = 0) -> pl.DataFrame:
    rng, at = np.random.default_rng(seed), np.arange(count)
    value = 50 + 8 * np.sin(2 * np.pi * at / season) + rng.normal(0, 1, count)
    if longer:
        value += 12 * np.sin(2 * np.pi * at / longer)
    return pl.DataFrame(
        {"at": [START + dt.timedelta(seconds=seconds * int(i)) for i in at], "load": value.round(3)}
    )


def ready(folder, df: pl.DataFrame, **options) -> tuple[lc.Project, dict]:
    df.write_parquet(folder / "log.parquet")
    p = lc.create(folder / "p", task="forecasting")
    p.add(folder / "log.parquet", "log")
    p.roles("log", at="time", load="target")
    return p, p.split("log", **options)


@pytest.mark.parametrize(
    ("seconds", "every", "season"),
    [
        (1, "second", 60),
        (10, "10 seconds", 6),
        (60, "minute", 60),
        (300, "5 minutes", 288),
        (600, "10 minutes", 144),
    ],
)
def test_the_period_is_found_and_its_moments_come_back(seconds, every, season):
    moments = made(100, seconds, 10)["at"]
    assert pf.find_every(moments) == every and pf.EVERY[every][0] == season
    settings = pf.period_settings(moments, None)
    numbers = pf.period_numbers(moments, settings)
    assert (np.diff(numbers) == 1).all()
    assert pf.period_dates(numbers, settings).to_list() == moments.to_list()


def test_a_clock_that_is_a_little_off_and_periods_in_between():
    late = [START + dt.timedelta(seconds=59.6 * i) for i in range(200)]
    assert pf.find_every(pl.Series("t", late)) == "minute"
    assert pf.find_every(made(50, 120, 10)["at"]) == "minute"
    assert pf.find_every(made(50, 0.2, 10)["at"]) == "second"
    assert pf.find_every(made(50, 900, 10)["at"]) == "15 minutes"


def test_the_natural_seasons():
    assert pf.longer_season("minute", 60) == ("day", 1440)
    assert pf.longer_season("second", 60) == ("hour", 3600)
    assert pf.longer_season("5 minutes", 288) == ("week", 2016)
    assert pf.longer_season("hour", 24) == ("week", 168) and pf.longer_season("day", 7) is None


def test_minutes_follow_the_hour_and_the_day(tmp_path):
    p, split = ready(tmp_path, made(1440 * 5, 60, 60, 1440), folds=3)
    settings = split["settings"]
    assert settings["every"] == "minute" and settings["horizon"] == 60
    assert settings["season"] == 60 and settings["second_season"] == 1440
    run = p.train("ridge")
    assert run["summary"]["mase"]["mean"] < 0.5
    guess = p.train("last_value")
    assert run["summary"]["mae"]["mean"] < 0.5 * guess["summary"]["mae"]["mean"]
    out = tmp_path / "next.csv"
    p.predict(run["id"], "log", out)
    ahead = pl.read_csv(out, try_parse_dates=True)
    assert ahead.height == 60 and ahead["at"][0] == START + dt.timedelta(minutes=1440 * 5)
    assert abs(ahead["load"].mean() - 50) < 15


def test_later_values_change_nothing(tmp_path):
    df = made(3600, 1, 60)
    p, _ = ready(tmp_path, df, folds=2, horizon=30, season=60)
    run = p.train("lightgbm", params={"n_estimators": 20})
    settings = run["spec"]["split"]
    assert settings["every"] == "second"
    panel = pf.build_panel(df, settings, "load")
    at = np.array([2000])
    early, _, _, _ = pf.past_features(panel, settings, 12, np.array([0]), at)
    panel["y"][0, 2001:] = 200.0
    late, _, _, _ = pf.past_features(panel, settings, 12, np.array([0]), at)
    np.testing.assert_allclose(early, late, atol=1e-9)


def test_the_pattern_names_the_minute_and_the_hour(tmp_path):
    p, _ = ready(tmp_path, made(1440 * 3, 60, 60, 1440), folds=2, horizon=60)
    found = p.time_pattern("log", "load", "at")
    assert found["season_shown"] and found["effects"][15]["place"] == "minute 15"
    assert found["second"]["name"] == "day" and "repeats with the day: highest at 0" in found["sentence"]


def test_a_whole_week_of_minutes_is_the_longest_season(tmp_path):
    with pytest.raises(PipelineError, match="second season must hold"):
        ready(tmp_path, made(500, 60, 60), season=[60, 10_140])
