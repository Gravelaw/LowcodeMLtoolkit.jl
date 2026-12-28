"""Our own calculations beside those of other packages. Numbers of packages that the app doesn't use are kept in a file;
tests/assets/references/make.py says how they were made."""

import importlib.util
import json
from pathlib import Path

import numpy as np
import polars as pl
import pytest

from lowcodeml import insight
from lowcodeml import portable as core
from lowcodeml import portable_forecast as pf

FOLDER = Path(__file__).parent / "assets" / "references"
KEPT = json.loads((FOLDER / "references.json").read_text(encoding="utf-8"))
_spec = importlib.util.spec_from_file_location("make_references", FOLDER / "make.py")
make = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(make)


# ---- Cox regression, beside statsmodels


def lasting(seed: int, rows: int = 600) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Whole days, so that many rows end on the same one."""
    rng = np.random.default_rng(seed)
    x = rng.normal(size=(rows, 4)) * [1, 5, 0.2, 1]
    x[:, 3] = x[:, 3] > 0
    days = np.ceil(8 * rng.exponential(np.exp(-x @ [0.5, 0.1, 1, -0.6])))
    stop = rng.integers(1, 25, rows)
    return x, np.minimum(days, stop), (days <= stop).astype(float)


def cox(x, time, event, alpha):
    return np.array(core._fit_cox({"alpha": alpha}, x, np.column_stack([time, event]))["coef"])


@pytest.mark.parametrize("seed", range(3))
def test_cox_without_a_penalty_equals_statsmodels(seed):
    from statsmodels.duration.hazard_regression import PHReg

    x, time, event = lasting(seed)
    assert len(np.unique(time)) < 30 and event.sum() > 300
    theirs = PHReg(time, x, status=event, ties="efron").fit().params
    np.testing.assert_allclose(cox(x, time, event, 0.0), theirs, atol=1e-6)


def test_cox_with_a_penalty_is_the_best_for_the_likelihood_of_statsmodels():
    """At the best weights, the slope of their log-likelihood is as large as that of the penalty."""
    from statsmodels.duration.hazard_regression import PHReg

    x, time, event = lasting(5)
    weights = cox(x, time, event, 20.0)
    assert np.abs(weights - cox(x, time, event, 0.0)).max() > 0.05
    slope = PHReg(time, x, status=event, ties="efron").score(weights)
    np.testing.assert_allclose(slope, 20.0 * weights, atol=1e-3)


# ---- estimated SHAP values, beside the exact ones of shap


def estimated(monkeypatch, kind: str) -> tuple[np.ndarray, dict]:
    """The values that the app estimates for a model that is this formula."""
    kept, names = KEPT["reasons"], [f"x{i}" for i in range(make.COLUMNS)]
    monkeypatch.setattr(
        core, "predict_pipeline", lambda _, df: (getattr(make, kind)(df.select(names).to_numpy()), {})
    )
    monkeypatch.setattr(insight, "_unseen_notes", lambda *_: [])
    spec = {"features": names, "classes": None, "task": "regression", "log_target": False, "params": {}}
    fitted = {"spec": spec, "model": {"kind": "network"}}
    typical = pl.DataFrame(kept["typical"], schema=names, orient="row")
    rows = pl.DataFrame(kept["rows"], schema=names, orient="row")
    found = insight._estimate(fitted, rows, {"rows": typical.to_dict(as_series=False)})
    assert found.start[0] == pytest.approx(kept[kind]["start"])
    return found.pushes[:, 0], np.array(kept[kind]["values"])


def test_reasons_are_exact_where_columns_work_in_pairs(monkeypatch):
    """An order and its reverse then give the exact share, so any other number is a mistake and no noise."""
    ours, theirs = estimated(monkeypatch, "in_pairs")
    np.testing.assert_allclose(ours, theirs, atol=1e-9)


def test_other_orders_only_change_the_noise_where_all_columns_work_together(monkeypatch):
    """24 orders and their reverse are few for such a formula, so a value can be off. It is off by chance alone: the
    average over other draws of the orders comes closer and closer to the values of shap."""
    draw, off, together = np.random.default_rng, [], []
    for seed in range(100):
        with monkeypatch.context() as patch:
            patch.setattr(np.random, "default_rng", lambda _, seed=seed: draw(seed))
            ours, theirs = estimated(patch, "all_together")
        off.append(np.abs(ours - theirs).mean() / np.abs(theirs).mean())
        together.append(ours)
    assert 0 < off[0] < 0.25  # the draw that the app uses
    assert np.abs(np.mean(together, axis=0) - theirs).mean() < 0.15 * np.mean(off) * np.abs(theirs).mean()


# ---- made-up rows, beside imbalanced-learn


@pytest.mark.parametrize("which", ["of_numbers", "with_labels"])
def test_made_up_rows_lie_towards_the_neighbours_of_imbalanced_learn(which):
    kept = KEPT["neighbours"]
    near, rare = np.array(kept[which]), kept["rare"]
    numbers = {f"n{i}": np.array(v) for i, v in enumerate(kept["numbers"])}
    labels = {}
    for i, column in enumerate(kept["labels"] if which == "with_labels" else []):
        _, first, code = np.unique(column, return_index=True, return_inverse=True)
        labels[f"l{i}"] = first, code, -1
    codes = (np.arange(len(numbers["n0"])) < rare).astype(int)
    first, other, shown = core._pairs(numbers, labels, codes, np.array([0, 60_000]), 5, 1, None)
    pairs, times = np.unique(np.column_stack([first, other]), axis=0, return_counts=True)
    assert {tuple(p) for p in pairs.tolist()} == {(i, j) for i in range(rare) for j in near[i].tolist()}
    # 200 each on average: no row and no neighbour is preferred
    assert times.min() > 100 and times.max() < 320
    for name, (
        _,
        code,
        _,
    ) in labels.items():  # where two labels are as frequent, each package takes one of them
        often = np.array([[np.sum(code[near[i]] == c) for c in range(code.max() + 1)] for i in range(rare)])
        assert (often[first, shown[name]] == often[first].max(axis=1)).all()


# ---- the orders that ARIMA finds by itself, beside AutoARIMA of statsforecast


@pytest.mark.parametrize("name", list(KEPT["orders"]))
def test_arima_finds_orders_as_good_as_those_of_statsforecast(name):
    """The orders may differ, because many are about as good. The differences are the same, and so is the error."""
    kept, (y, season, ahead) = KEPT["orders"][name], make.series()[name]
    spec = {
        "model": "arima",
        "params": pf.check_forecaster("arima", {}),
        "split": {"every": "number", "season": season, "horizon": ahead},
        "seed": 1,
        "threads": 1,
        "log_target": False,
    }
    panel = {"names": ["s0"], "first": 0, "y": y[None, :-ahead]}
    fitted = pf.fit_forecaster(panel, spec)
    ours, theirs = fitted["model"]["series"]["s0"]["orders"], kept["orders"]
    assert (ours[1], ours[4]) == (theirs[1], theirs[4])
    said = pf.forecast(fitted, panel)[0][0]
    error, other = (np.abs(np.array(v) - y[-ahead:]).mean() for v in (said, kept["forecast"]))
    assert error < 1.06 * other
