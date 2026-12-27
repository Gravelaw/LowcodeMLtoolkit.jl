"""Series that are forecast together, each from the past of all."""

import datetime as dt

import numpy as np
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import portable_forecast as pf
from lowcodeml.portable import PipelineError


def pair(periods: int = 300, drifts: bool = False, seed: int = 0) -> np.ndarray:
    """The first series follows the second by one period."""
    rng = np.random.default_rng(seed)
    out = np.zeros((2, periods))
    for t in range(1, periods):
        out[1, t] = 0.7 * out[1, t - 1] + rng.normal()
        out[0, t] = 0.2 * out[0, t - 1] + 0.9 * out[1, t - 1] + rng.normal(0, 0.3)
    return np.cumsum(out, axis=1) if drifts else out


def ask(y: np.ndarray, horizon: int = 4, **params):
    spec = {
        "model": "related",
        "params": pf.check_forecaster("related", params),
        "split": {"every": "number", "season": 1, "horizon": horizon, "group": "name"},
        "target": "v",
        "log_target": False,
    }
    panel = {"names": [f"s{i}" for i in range(len(y))], "first": 0, "y": y}
    fitted = pf.fit_forecaster(panel, spec)
    return fitted, panel, pf.forecast(fitted, panel)[0]


@pytest.mark.parametrize("drifts", [False, True])
@pytest.mark.parametrize("lags", [1, 3])
def test_it_equals_statsmodels(drifts, lags):
    from statsmodels.tsa.api import VAR

    y = pair(drifts=drifts)
    fitted, _, said = ask(y, lags=lags)
    assert fitted["model"]["changes"] == drifts
    work = np.diff(y).T if drifts else y.T
    wanted = VAR(work).fit(lags).forecast(work[-lags:], 4)
    wanted = np.cumsum(wanted, axis=0) + y[:, -1] if drifts else wanted
    assert np.abs(said - wanted.T).max() < 1e-6


def test_economic_quarters_reach_the_error_of_the_trial():
    """GDP, spending, investment, unemployment and interest in the USA: 28 starts, four quarters ahead."""
    from statsmodels.datasets import macrodata

    m = macrodata.load_pandas().data
    y = np.stack([*(100 * np.log(m[c]) for c in ("realgdp", "realcons", "realinv")), m.unemp, m.tbilrate])
    errors = []
    for end in range(y.shape[1] - 4 * 28, y.shape[1] - 3, 4):
        _, _, said = ask(y[:, :end])
        errors.append(np.abs(said - y[:, end : end + 4]).mean(axis=1) / pf.usual_change(y[:, :end], 4))
    assert np.mean(errors) < 0.46


def test_newer_values_teach_it_again_and_a_short_history_uses_what_it_knew():
    y = pair()
    fitted, panel, _ = ask(y[:, :250])
    newer = pf.forecast(fitted, {**panel, "y": y})[0]
    assert np.abs(newer - ask(y, lags=fitted["model"]["lags"])[2]).max() < 1e-9
    short = pf.forecast(fitted, {**panel, "y": y[:, :20]})[0]
    weights, last = np.array(fitted["model"]["weights"]), y[:, 19::-1][:, : fitted["model"]["lags"]]
    assert short[:, 0] == pytest.approx(weights[0] + last.T.ravel() @ weights[1:])


def test_what_does_not_fit_is_said():
    y = pair()
    for broken, words in (
        (np.where(np.arange(300) == 100, np.nan, y), "1 of 300 periods have a value missing"),
        (np.vstack([y[0], np.where(np.arange(300) > 290, np.nan, y[1])]), "s1 has no value for the last"),
        (np.tile(y, (6, 1)), "Here are 12"),
        (y[:1], "one series without such a column"),
        (y[:, :14], "too short for 2 related series"),
    ):
        with pytest.raises(PipelineError, match=words):
            ask(broken)
    with pytest.raises(PipelineError, match="with 6 past values"):
        ask(y[:, :60], lags=6)
    with pytest.raises(PipelineError, match="to 6"):
        pf.check_forecaster("related", {"lags": 7})
    fitted, panel, _ = ask(y)
    with pytest.raises(PipelineError, match="s9 new; s1 missing"):
        pf.forecast(fitted, {**panel, "names": ["s0", "s9"]})


def table(folder, y: np.ndarray, wide: bool):
    days = [dt.date(2023, 1, 1) + dt.timedelta(days=d) for d in range(y.shape[1])]
    if wide:
        df = pl.DataFrame({"day": days, "sold": 50 + y[0], "visits": 80 + y[1]})
    else:
        parts = [
            pl.DataFrame({"day": days, "shop": name, "sold": 50 + v}) for name, v in zip("ab", y, strict=True)
        ]
        df = pl.concat(parts)
    df.write_csv(folder / "t.csv")
    p = lc.create(folder / "p", task="forecasting")
    p.add(folder / "t.csv")
    p.roles("t", sold="target", day="time", **({"visits": "until_now"} if wide else {"shop": "group"}))
    p.split("t", horizon=3, folds=5, season=1)
    return p


@pytest.mark.parametrize("wide", [True, False])
def test_a_project_with_series_in_rows_or_in_columns(tmp_path, wide):
    p = table(tmp_path, pair(), wide)
    run, alone = p.train("related"), p.train("arima")
    if wide:  # the first follows the second, so knowing both must help
        assert run["summary"]["rmse"]["mean"] < 0.95 * alone["summary"]["rmse"]["mean"]
    assert run["explanation"]["related"]["names"] == (["sold", "visits"] if wide else ["a", "b"])
    assert not any("does not use" in note for note in run["notes"])
    said = p.forecast(run, tmp_path / "t.csv")
    assert said.height == (3 if wide else 6)
    p.register(run, "sold")
    p.export(run, tmp_path / "ex", score_table="t")
    together = p.train("average", params={"models": ["ridge", "related"]})
    assert together["label"].endswith("ridge regression and related series")


def test_two_series_leave_further_columns_out_and_say_so(tmp_path):
    p = table(tmp_path, pair(), False)
    df = pl.read_csv(tmp_path / "t.csv").with_columns(visits=pl.col("sold") * 2)
    df.write_csv(tmp_path / "u.csv")
    p.add(tmp_path / "u.csv")
    p.roles("u", sold="target", day="time", shop="group", visits="until_now")
    p.split("u", horizon=3, folds=3, season=1)
    assert any("does not use visits" in note for note in p.train("related")["notes"])
