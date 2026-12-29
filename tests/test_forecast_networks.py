"""Neural networks that forecast: ready-made ones, and those that a user draws."""

import datetime as dt
import re

import numpy as np
import polars as pl
import pytest
from test_known_ahead import promotions, start

import lowcodeml as lc
from lowcodeml import portable_forecast as pf
from lowcodeml.portable import PipelineError


@pytest.fixture
def shops(tmp_path):
    p = start(tmp_path, promotions(6, 200), promo="ahead", visitors="until_now", kind="fixed")
    p.split("sales", horizon=7, folds=3)
    return p


def table(rows: int = 3000, seed: int = 0) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """A curve that a straight line cannot follow, in columns of very different size, with blanks."""
    rng = np.random.default_rng(seed)
    x = rng.normal(size=(rows, 3)) * [1, 1000, 0.01] + [0, 5000, 0]
    y = np.abs(x[:, 0]) + 0.5 * (x[:, 1] - 5000) / 1000 + rng.normal(0, 0.05, rows)
    lost = rng.random(rows) < 0.2
    y[lost] += 2
    x[lost, 2] = np.nan
    return x, y, np.sort(rng.integers(0, 200, rows))


def learned(x, y, starts, **params):
    wash = pf._learn_wash(x)
    params = pf.check_forecaster("neural_network", params)
    parts = pf.latest_starts(starts, 7)
    model = pf._fit_network(params, pf._washed(x, wash), y, parts, 1) | {"wash": wash}
    return model, pf._answer({"model": model, "spec": {"model": "neural_network"}}, x)


def test_it_learns_a_curve_and_what_a_blank_means():
    x, y, starts = table()
    model, said = learned(x, y, starts)
    assert np.abs(said - y).mean() < 0.12  # a straight line is off by 0.45
    assert model["wash"]["blanks"] == [2]
    assert learned(x, y, starts)[0] == model  # the same seed, the same numbers


def test_it_aims_for_the_average_the_middle_or_a_level():
    rng = np.random.default_rng(0)
    x, y, starts = rng.normal(size=(6000, 2)), rng.exponential(1.0, 6000), np.sort(rng.integers(0, 200, 6000))
    for params, wanted in (
        ({"objective": "squared"}, 1.0),
        ({"objective": "absolute"}, np.log(2)),
        ({"objective": "quantile", "quantile": 0.9}, np.log(10)),
    ):
        assert np.median(learned(x, y, starts, **params)[1]) == pytest.approx(wanted, rel=0.1)


def test_it_stops_by_the_latest_starts_and_never_by_later_values():
    starts = np.repeat(np.arange(100), 10)
    learn, check = pf.latest_starts(starts, 7)
    assert starts[check].min() > starts[learn].max() + 6  # what the first ones ask for was known by then
    assert len(check) == pytest.approx(len(starts) / 8, rel=0.1)
    few = np.repeat(np.arange(4), 8)  # no room for a gap
    learn, check = pf.latest_starts(few, 7)
    assert few[check].min() > few[learn].max()


def test_far_values_are_held_and_a_column_that_never_changes_does_no_harm():
    x = np.column_stack([np.arange(100.0), np.full(100, 3.0)])
    wash = pf._learn_wash(x)
    assert np.abs(pf._washed(np.array([[1e9, 3.0], [np.nan, 1e9]]), wash)).max() <= pf.FAR
    assert (pf._washed(x, wash)[:, 1] == 0).all()


def test_it_uses_every_kind_of_column_and_is_better_than_the_guess(shops):
    run = shops.train("neural_network")
    assert run["summary"]["mae"]["mean"] < 0.8 * run["baseline"]["mae"]["mean"]
    relied = [p["feature"] for p in run["explanation"]["permutation"][:3]]
    assert "promo" in relied
    assert not any("does not use" in note for note in run["notes"])
    assert run["learning"]["best"] <= len(run["learning"]["validation"])
    logs = shops.train("neural_network", log_target=True)
    assert logs["summary"]["mae"]["mean"] < 0.8 * run["baseline"]["mae"]["mean"]


def test_a_drawing_reads_the_table_of_the_forecast(shops, torch):
    shops.save_network("mine", shops.network("careful"))
    seen = shops.check_network("mine")
    names = [c["name"] for c in seen["columns"]]
    assert seen["ready"] and "value 1 back" in names and "promo in the forecast period" in names
    run = shops.train("custom_network", params={"network": "mine", "max_epochs": 40})
    assert run["label"] == "PyTorch - Network mine, version 1"
    assert run["summary"]["mae"]["mean"] < 0.8 * run["baseline"]["mae"]["mean"]
    assert list(run["spec"]["networks"]) == ["mine@1"] and run["network"]["weights"] > 100
    found = shops.tune("custom_network", trials=3, params={"network": "mine", "max_epochs": 5})
    assert len(found["trials"]) == 3
    both = shops.train("custom_network", grid={"network": ["mine", "mine@1"]}, params={"max_epochs": 2})
    assert len(both["trials"]) == 1  # the same version twice counts once


def test_a_drawing_answers_without_pytorch_as_with_it(shops, torch):
    """The network from the generated code, with the weights of the run, against the answers of the app."""
    shops.save_network("mine", shops.network("simple"))
    run = shops.train("custom_network", params={"network": "mine", "max_epochs": 3})
    scorer = shops.store.path / "runs" / run["id"] / "model.json"
    model = lc.project.read_json(scorer)["model"]
    from lowcodeml import portable_network as pn

    x = np.random.default_rng(0).normal(size=(50, model["width"]))
    weights = [
        {k: torch.as_tensor(v.astype(np.float32)) for k, v in own.items()} for own in pn._weights(model)
    ]
    steps = pn._filled(model["steps"])
    with torch.no_grad():
        said = pn._forward(torch, steps, weights, torch.as_tensor(x.astype(np.float32)), False)
    spread = np.abs(pn.predict(model, x)).max()
    assert np.abs(said.numpy()[:, 0] - pn.predict(model, x)).max() < 1e-5 * spread


@pytest.mark.parametrize(
    ("model", "params", "words"),
    [
        ("average", {"models": ["ets", "custom_network"]}, "cannot use custom_network"),
        ("custom_network", {}, "Choose the network"),
        ("neural_network", {"units": 0}, "units must be a whole number"),
        ("neural_network", {"objective": "poisson"}, "objective must be one of"),
        ("neural_network", {"objective": "quantile", "quantile": 1.5}, "quantile must be"),
    ],
)
def test_what_does_not_fit_is_said(shops, torch, model, params, words):
    with pytest.raises(PipelineError, match=words):
        shops.train(model, params=params)


def test_a_network_can_be_part_of_an_average_and_of_a_search(shops):
    run = shops.train("average", params={"models": ["ridge", "neural_network"], "neural_network.units": 16})
    assert run["label"] == "Average of ridge regression and neural network"
    assert shops.tune("neural_network", trials=2)["tuning"]["said"]


def test_a_single_short_series_still_works(tmp_path):
    days = [dt.date(2024, 1, 1) + dt.timedelta(days=d) for d in range(60)]
    values = [100 + 10 * (d % 7) + d for d in range(60)]
    p = lc.create(tmp_path / "p", task="forecasting")
    pl.DataFrame({"day": days, "sold": values}).write_csv(tmp_path / "t.csv")
    p.add(tmp_path / "t.csv")
    p.roles("t", sold="target", day="time")
    p.split("t", horizon=7, folds=2)
    run = p.train("neural_network")
    assert np.isfinite(run["summary"]["mae"]["mean"])
    assert re.search("neural network", run["label"], re.IGNORECASE)
