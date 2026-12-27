"""Totals that add up: parts are forecast, and each total has a range of its own."""

import datetime as dt

import numpy as np
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import portable_forecast as pf
from lowcodeml.portable import PipelineError


def shops(count=20, days=200, seed=0, drift=1.0):
    """Made-up sales of shops in regions. A common drift makes the errors of all shops go the same way."""
    rng, first = np.random.default_rng(seed), dt.date(2024, 1, 1)
    common, rows = np.cumsum(rng.normal(0, drift, days)), []
    for i in range(count):
        own = 100 + 5 * i + common + rng.normal(0, 4, days)
        rows += [
            {
                "day": first + dt.timedelta(days=d),
                "shop": f"s{i:02}",
                "region": "North" if i % 2 else "South",
                "kind": "big" if i % 3 else "small",
                "sales": round(float(own[d]), 3),
            }
            for d in range(days)
        ]
    return pl.DataFrame(rows)


def project(folder, df, levels=("region",), **options):
    df.write_csv(folder / "sold.csv")
    p = lc.create(folder / "shop", task="forecasting")
    p.add(folder / "sold.csv")
    p.roles("sold", sales="target", day="time", shop="group")
    p.split("sold", horizon=7, levels=list(levels), **options)
    return p


def test_parts_and_totals_agree_and_each_level_has_its_own_range(tmp_path):
    p = project(tmp_path, shops(6), ["region", "kind"], folds=8)
    run = p.train("ets")
    out = p.forecast(run, tmp_path / "sold.csv")
    assert out.columns == ["shop", "sales_level", "day", "sales", "sales_low", "sales_high"]
    parts = out.filter(pl.col("sales_level") == "shop")
    assert out["sales_level"].unique(maintain_order=True).to_list() == ["shop", "all", "region", "kind"]
    whole = parts.group_by("day").agg(pl.col("sales").sum()).sort("day")["sales"].to_numpy()
    for level, names in (("all", ["all"]), ("region", ["North", "South"]), ("kind", ["big", "small"])):
        rows = out.filter(pl.col("sales_level") == level)
        assert rows["shop"].unique().sort().to_list() == names
        said = rows.group_by("day").agg(pl.col("sales").sum()).sort("day")["sales"].to_numpy()
        np.testing.assert_allclose(said, whole, atol=1e-6)
    # Adding up the ends would be far too wide.
    top = out.filter(pl.col("sales_level") == "all").row(0, named=True)
    ends = parts.filter(pl.col("day") == top["day"])
    assert top["sales_high"] - top["sales_low"] < ends["sales_high"].sum() - ends["sales_low"].sum()

    curves = run["curves"]
    assert [r["level"] for r in curves["levels"]] == [None, "all", "region", "kind"]
    assert [r["count"] for r in curves["levels"]] == [6, 1, 2, 2]
    assert {r["series"] for r in curves["totals"]} >= {"All together", "region: North", "kind: big"}


def test_the_error_of_a_total_equals_one_by_hand(tmp_path):
    p = project(tmp_path, shops(4, 80), folds=3)
    run = p.train("last_value")
    oof = p.out_of_fold(run)
    north = oof.filter(pl.col("series").is_in(["s01", "s03"]))
    by_hand = north.group_by("__fold", "step").agg(pl.col("actual", "predicted").sum())
    error = (by_hand["predicted"] - by_hand["actual"]).abs().mean()
    said = next(r for r in run["curves"]["totals"] if r["series"] == "region: North")
    assert said["mae"] == pytest.approx(error)
    seen = p.backtest(run, "region: North")
    assert seen["series"] == "region: North" and seen["names"][0] == "All together" and seen["totals"] == 3
    point = seen["windows"][0]["points"][0]
    first = by_hand.filter((pl.col("__fold") == 1) & (pl.col("step") == 1)).row(0, named=True)
    assert point["predicted"] == pytest.approx(first["predicted"])
    # The test counts too, by level.
    tested = p.final_evaluation(run)
    assert [r["level"] for r in tested["levels"]] == ["all", "region"]
    assert p.backtest(run, "All together")["test"][0]["actual"] is not None


def test_the_ranges_hold_what_they_promise():
    """Over many made-up tables, 75 to 85% of the totals lie inside the 80% range, at every level."""
    settings = {
        "time": "day", "group": "shop", "every": "day", "combine": None, "gaps": "missing", "season": 7,
        "strategy": "horizon", "horizon": 1, "folds": 40, "step": 3, "delay": 0, "test_size": 0, "seed": 0,
        "levels": ["region"],
    }  # fmt: skip
    held = {"all": [], "region": []}
    for seed in range(40):
        df = shops(20, 260, seed)
        settings |= pf.period_settings(df["day"], "day")
        panel = pf.build_panel(df, settings, "sales")
        settings["last"] = pf.last_period(panel) - 1  # one more day to compare with
        spec = {
            "task": "forecasting",
            "model": "last_value",
            "params": {},
            "split": settings,
            "log_target": False,
        }
        spec |= {"target": "sales", "metrics": {}, "seed": 0, "threads": 1}
        known = pf.cut(panel, settings["last"])
        fitted = pf.fit_final(known, spec, pf.backtest(known, spec))
        made = pf.total_forecast(fitted, known, pf.forecast(fitted, known)[0])
        real = pf.add_up(panel["y"][:, -1:], made["groups"])[:, 0]
        inside = (real >= made["low"][:, 0]) & (real <= made["high"][:, 0])
        for (level, _, _), ok in zip(made["groups"], inside, strict=True):
            held[level].append(ok)
    assert 0.7 <= np.mean(held["all"]) <= 0.9 and 0.75 <= np.mean(held["region"]) <= 0.88


def test_rounding_in_a_steady_series_is_no_change(tmp_path):
    """A fee of 0.1 + 0.2 + 0.3 a day is 0.6 or 0.6000000000000001, by the order in which it is added up."""
    rng = np.random.default_rng(5)
    fee = np.where(rng.random(200) < 0.5, 0.1 + 0.2 + 0.3, 0.3 + 0.2 + 0.1)[None]
    assert len(np.unique(fee)) == 2
    assert pf.usual_change(fee, 7)[0] == pytest.approx(0.6) and not pf._changes(fee).any()
    small = 1e6 + np.arange(20.0)[None]  # a real change of one in a million counts
    assert pf.usual_change(small, 7)[0] == 7 and pf._changes(small)[0, -1] == 19

    sold = shops(3)
    days = sold.filter(pl.col("shop") == "s00").with_columns(shop=pl.lit("fee"), sales=pl.Series(fee[0]))
    p = project(tmp_path, pl.concat([sold, days]), folds=6)
    for model in ("ridge", "ets", "arima"):
        run = p.train(model)
        out = p.forecast(run, tmp_path / "sold.csv").filter(pl.col("sales_level") == "shop")
        steady = pl.col("shop") == "fee"
        wide = out.filter(~steady).select(pl.col("sales_high") - pl.col("sales_low")).to_series()
        assert wide.min() > 5 and wide.max() < 40 and run["summary"]["mase"]["mean"] < 3, model
        assert out.filter(steady)["sales"].to_list() == pytest.approx([0.6] * 7, abs=1e-6), model


def test_a_gap_in_a_part_does_not_look_like_a_fall(tmp_path):
    df = shops(4, 80, drift=0).with_columns(
        pl.when((pl.col("shop") == "s01") & (pl.col("day") == dt.date(2024, 2, 1)))
        .then(None).otherwise("sales").alias("sales")
    )  # fmt: skip
    p = project(tmp_path, df, folds=3)
    seen = p.backtest(p.train("last_value"), "region: North")
    values = [r["value"] for r in seen["history"] if r["value"] is not None]
    assert min(values) > 0.8 * np.mean(values)


@pytest.mark.parametrize(
    ("change", "levels", "options", "words"),
    [
        (lambda d: d, ["region"], {"combine": "mean"}, "Averages do not add up"),
        (lambda d: d, ["shop"], {}, "names the series"),
        (lambda d: d, ["sales"], {}, "what you forecast"),
        (lambda d: d, ["town"], {}, "no column 'town'"),
        (
            lambda d: d.with_columns(
                pl.when((pl.col("shop") == "s01") & (pl.col("day") > dt.date(2024, 2, 1)))
                .then(pl.lit("South")).otherwise("region").alias("region")
            ),
            ["region"], {}, "'s01' lies in more than one region: North, South",
        ),
    ],
)  # fmt: skip
def test_what_cannot_be_added_up(tmp_path, change, levels, options, words):
    with pytest.raises(PipelineError) as said:
        project(tmp_path, change(shops(4, 80)), levels, folds=3, **options)
    assert words in str(said.value)


def test_rates_are_named_and_one_series_has_no_totals(tmp_path):
    rates = shops(4, 80).with_columns(pl.col("sales") / 200)
    p = project(tmp_path, rates, folds=3)
    assert any(
        "shares or rates" in w for w in p.split("sold", horizon=7, folds=3, levels=["region"])["warnings"]
    )
    p.roles("sold", shop="feature")
    with pytest.raises(PipelineError, match="this table has one"):
        p.split("sold", horizon=7, levels=["region"])


def test_an_export_and_a_registered_version_say_the_same_totals(tmp_path):
    p = project(tmp_path, shops(4, 80), folds=3)
    run = p.train("ets")
    here = p.forecast(run, tmp_path / "sold.csv")
    p.register(run, "demand")
    p.predict(run, tmp_path / "sold.csv", tmp_path / "said.csv")
    said = pl.read_csv(tmp_path / "said.csv")
    np.testing.assert_allclose(said["sales"], here["sales"])
    assert said["sales_level"].to_list() == here["sales_level"].to_list()
    p.export(run, tmp_path / "exported", score_table="sold")
    from test_export import execute

    done = execute(tmp_path / "exported")
    assert done.returncode == 0, done.stdout + done.stderr
    again = pl.read_csv(tmp_path / "exported" / "predictions.csv")
    np.testing.assert_allclose(again["sales"], here["sales"])
