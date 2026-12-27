"""Series with many zeros: by the usual scores a forecast of 0 wins, and that has to be said."""

from datetime import date, timedelta

import numpy as np
import polars as pl
import pytest
from test_forecasting import shops, start

from lowcodeml import registry, store_files
from lowcodeml.forecasting import _totals, off_in_total


@pytest.fixture(scope="module")
def items() -> pl.DataFrame:
    """Forty items that sell on 5 to 45 of 100 days."""
    rng, count, days = np.random.default_rng(0), 40, 300
    rate = rng.uniform(0.05, 0.45, count)[:, None] * (1 + 0.3 * np.sin(2 * np.pi * np.arange(days) / 7))
    sold = np.where(rng.random((count, days)) < rate, rng.geometric(0.45, (count, days)), 0)
    when = [date(2023, 1, 2) + timedelta(days=i) for i in range(days)]
    return pl.concat(
        [pl.DataFrame({"day": when, "item": f"item {i}", "sold": line}) for i, line in enumerate(sold)]
    )


ROLES = {"sold": "target", "day": "time", "item": "group"}


def test_the_middle_of_rare_sales_is_nothing(tmp_path, items):
    p = start(tmp_path, items, "items", **ROLES)
    split = p.split("items", horizon=14, folds=5)
    assert split["settings"]["rare"] == [40, 40]
    middle = p.train("lightgbm", params={"objective": "absolute", "n_estimators": 100})
    level = p.train("ets", metric="rmse")
    oof = store_files.read(p.store.path / "runs" / middle["id"] / "oof")
    nothing = oof["actual"].abs().mean()
    assert nothing < level["summary"]["mae"]["mean"]  # by MAE a forecast of 0 wins
    assert (oof["actual"] ** 2).mean() ** 0.5 > level["summary"]["rmse"]["mean"]  # by RMSE it does not

    said = " ".join(middle["notes"])
    assert "40 of 40 series are 0 in more than half of their periods." in said and "Do not plan stock" in said
    assert middle["totals"]["forecast"] < 0.25 * middle["totals"]["real"]
    assert middle["totals"]["real"] == oof["actual"].sum()
    assert "series are 0" not in " ".join(level["notes"])
    assert level["totals"]["forecast"] == pytest.approx(level["totals"]["real"], rel=0.15)

    for run, fits in ((middle, False), (level, True)):
        assert (
            p.final_evaluation(run)["totals"]["real"]
            == items.filter(pl.col("day") > pl.col("day").max() - timedelta(days=14))["sold"].sum()
        )
        version = p.register(run, "sales")["version"]
        found = {g["gate"]: g for g in registry.gates(p.store, "sales", version)}
        assert found["adds up to about what came"]["passed"] is fits


def test_a_table_without_zeros_shows_no_notice(tmp_path):
    p = start(tmp_path, shops())
    assert "rare" not in p.split("sales", horizon=4, folds=3)["settings"]
    run = p.train("ets")
    assert " are 0" not in " ".join(run["notes"]) and "in all" not in " ".join(run["notes"])


def test_always_nothing_is_off_and_averages_do_not_add_up():
    real = np.array([[1.0, 0.0, np.nan, 3.0]])
    found = _totals(real, np.zeros((1, 4)), {"combine": None})
    assert found == {"forecast": 0.0, "real": 4.0} and off_in_total(found)
    assert not off_in_total(_totals(real, np.ones((1, 4)), {"combine": "sum"}))
    assert _totals(real, real, {"combine": "mean"}) is None
    assert _totals(-real, real, {"combine": None}) is None
