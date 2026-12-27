"""Forecasts that use other columns: known in advance, only afterwards, or never changing. And days with a name."""

import subprocess
import sys
from datetime import date, timedelta
from importlib.util import find_spec

import numpy as np
import polars as pl
import pytest
from conftest import PATIENCE
from fastapi.testclient import TestClient

import lowcodeml as lc
from lowcodeml import data as tables
from lowcodeml import portable_forecast as pf
from lowcodeml import pretrained
from lowcodeml.actions import set_task
from lowcodeml.cli import main
from lowcodeml.forecasting import _panel, forecast_view, read_events
from lowcodeml.portable import PipelineError
from lowcodeml.serve import create_app
from lowcodeml.training import get_split

FAST = {"n_estimators": 30}
ROLES = {"sales": "target", "day": "time", "shop": "group"}


def promotions(shops: int = 20, days: int = 500, plan: int = 14, seed: int = 0) -> pl.DataFrame:
    """Daily sales with a week, where a promotion adds half. The last days are a plan: their sales are blank."""
    rng, parts, t = np.random.default_rng(seed), [], np.arange(days + plan)
    for i in range(shops):
        promo = np.zeros(len(t), int)
        for _ in range(len(t) // 30):
            first = rng.integers(0, len(t) - 3)
            promo[first : first + rng.integers(2, 6)] = 1
        usual = rng.uniform(50, 300) * (1 + 0.25 * np.sin(2 * np.pi * (t % 7) / 7))
        sold = pl.Series((usual * (1 + 0.5 * promo) * rng.normal(1, 0.1, len(t))).round(1))
        parts.append(
            pl.DataFrame(
                {
                    "day": [date(2023, 1, 2) + timedelta(days=int(d)) for d in t],
                    "shop": f"shop {i + 1}",
                    "promo": promo,
                    "visitors": (usual * rng.normal(3, 0.2, len(t))).round(),
                    "kind": ["large", "small"][i % 2],
                    "sales": pl.select(pl.when(pl.Series(t < days)).then(sold)).to_series(),
                }
            )
        )
    return pl.concat(parts)


def start(folder, df: pl.DataFrame, **uses):
    df.write_csv(folder / "sales.csv")
    p = lc.create(folder / "p", task="forecasting")
    p.add(folder / "sales.csv")
    p.roles("sales", **ROLES, **uses)
    return p


@pytest.fixture
def few(tmp_path):
    p = start(tmp_path, promotions(3, 150, 7), promo="ahead", visitors="until_now", kind="fixed")
    p.split(
        "sales", horizon=7, folds=3, events={"2023-04-09": "Easter", "2023-05-28": "Fair"}, before_events=1
    )
    return p


def test_a_promotion_known_in_advance_halves_the_error(tmp_path):
    """The table in the sheet: 20 shops, 14 days ahead, errors as a share of sales."""
    p, found = start(tmp_path, promotions()), {}
    for use in ("ignore", "ahead"):
        p.roles("sales", promo=use)
        split = p.split("sales", horizon=14, folds=5)
        run = p.train("lightgbm")
        oof = pl.read_parquet(p.store.path / "runs" / run["id"] / "oof.parquet")
        dev = pl.read_parquet(tables.split_file(p.store, split["id"], "dev"))
        oof = oof.join(dev, left_on=["series", "time"], right_on=["shop", "day"])
        for days, part in (("all", oof), ("promotion", oof.filter(pl.col("promo") == 1))):
            gap = (part["predicted"] - part["actual"]).abs().sum()
            found[use, days] = gap / part["actual"].sum()
    assert found["ignore", "all"] == pytest.approx(0.136, abs=0.012)
    assert found["ignore", "promotion"] == pytest.approx(0.282, abs=0.03)
    assert found["ahead", "all"] == pytest.approx(0.09, abs=0.01)
    assert found["ahead", "promotion"] == pytest.approx(0.09, abs=0.015)
    assert run["explanation"]["permutation"][1]["feature"] == "promo"


@pytest.mark.parametrize("delay", [0, 3])
@pytest.mark.parametrize("model", ["ridge", "lightgbm", "neural_network"])
def test_values_from_after_the_start_change_no_forecast(tmp_path, model, delay):
    p = start(tmp_path, promotions(3, 150), promo="ahead", visitors="until_now")
    split = p.split("sales", horizon=7, folds=3, delay=delay)
    run = p.train(model, params=FAST if model == "lightgbm" else {})
    panel, spec = _panel(p.store, get_split(p.store)), run["spec"]
    origin = pf.window_origins(split["settings"])[1]
    at = origin - panel["first"] + 1

    def answers(panel):
        return pf.forecast(pf.fit_forecaster(pf.cut(panel, origin), spec), pf.cut(panel, origin))[0]

    def changed(name, first, last=None):
        known = {c: {**e, "x": e["x"].copy()} for c, e in panel["known"].items()}
        x = known[name]["x"]
        x[:, first:last] = 1 - x[:, first:last] if name == "promo" else x[:, first:last] + 500
        return {**panel, "known": known}

    before = answers(panel)
    later = {**changed("visitors", at), "y": np.where(np.arange(panel["y"].shape[1]) >= at, 9e9, panel["y"])}
    assert np.array_equal(answers(later), before)
    assert np.array_equal(answers(changed("promo", at + delay + 7)), before)  # after the forecast
    assert not np.array_equal(answers(changed("promo", at + delay, at + delay + 7)), before)
    assert not np.array_equal(answers(changed("visitors", at - 1, at)), before)


LEFT_OUT = {"last_value", "custom_network", "pretrained", *([] if find_spec("xgboost") else ["xgboost"])}
KINDS = [k for k in pf.FORECASTERS if k not in LEFT_OUT]


@pytest.mark.parametrize("model", KINDS)
def test_forecasts_from_late_data_belong_to_their_days(tmp_path, model, torch):
    """The values are two days late. A forecast that began right after the last one would miss by a third."""
    p = start(tmp_path, promotions(3, 400), promo="ahead")
    p.split("sales", horizon=7, folds=3, delay=2)
    params = {"average": {"models": ["ridge", "arima"]}, "season_average": {"seasons": 4}, "lightgbm": FAST}
    if "ahead" in pf.READS.get(model, ()) or model == "average":
        most = 0.13
    else:  # it does not know the promotions
        p.roles("sales", promo="ignore")
        p.split("sales", horizon=7, folds=3, delay=2)
        most = 0.23
    run = p.train(model, params=params.get(model, {}))
    oof = pl.read_parquet(p.store.path / "runs" / run["id"] / "oof.parquet")
    usual = pl.read_csv(tmp_path / "sales.csv").group_by("shop").agg(usual=pl.col("sales").median())
    oof = oof.join(usual, left_on="series", right_on="shop")
    # Half of the values, so that a few promotions decide nothing.
    assert ((oof["predicted"] - oof["actual"]).abs() / oof["usual"]).median() < most


@pytest.mark.parametrize(
    "model", ["baseline", "last_value", "season_average", "ets", "arima", "related", "pretrained"]
)
def test_two_days_late_is_the_end_of_a_forecast_two_days_longer(tmp_path, model, made_up_weights):
    pretrained.add_file(made_up_weights)
    p, found = start(tmp_path, promotions(3, 150), promo="ahead"), []
    for horizon, delay in ((9, 0), (7, 2)):
        p.split("sales", horizon=horizon, folds=3, delay=delay)
        run = p.train(model)
        panel = _panel(p.store, get_split(p.store))
        early = pf.cut(panel, panel["first"] + 120)
        found.append(pf.forecast(pf.fit_forecaster(early, run["spec"]), early)[0][:, -7:])
    np.testing.assert_allclose(found[0], found[1], rtol=1e-9)


@pytest.mark.parametrize("model", ["ridge", "arima", "neural_network", "average"])
def test_every_door_gives_the_same_forecast(few, tmp_path, model):
    """Python, command, page, HTTP, a registered model and an export."""
    run, source = (
        few.train(model, **({"params": {"models": ["ridge", "arima"]}} if model == "average" else {})),
        tmp_path / "sales.csv",
    )
    wanted = few.forecast(run, source)
    assert wanted.height == 21 and wanted["day"].min() == date(2023, 6, 1)
    values = pytest.approx(wanted["sales"].to_list(), abs=1e-9)

    out = tmp_path / "out.csv"
    here = ["-p", str(few.store.path)]
    assert main(["score", *here, "--run", run["id"], "--in", str(source), "--out", str(out)]) == 0
    assert pl.read_csv(out)["sales"].to_list() == values
    view = forecast_view(few.store, "sales", run=run["id"], series="shop 2")
    assert [p["predicted"] for p in view["forecast"]] == pytest.approx(
        wanted.filter(shop="shop 2")["sales"].to_list(), abs=1e-9
    )
    planned = pl.read_csv(source).filter(pl.col("sales").is_null(), pl.col("shop") == "shop 2")
    assert view["ahead"] == {"promo": planned["promo"].to_list()}

    few.register(run, "demand")
    assert main(["model", "package", *here, "demand@1", "--out", str(tmp_path / "d.lcml")]) == 0
    assert main(["model", "verify", *here, str(tmp_path / "d.lcml")]) == 0
    client = TestClient(create_app(tmp_path / "d.lcml"))
    known = {"promo": "ahead", "visitors": "until_now", "kind": "fixed"}
    assert client.get("/v1/schema").json()["forecast"]["known"] == (
        {"promo": "ahead"} if model == "arima" else known
    )
    answer = client.post("/v1/predict", json={"rows": pl.read_csv(source).to_dicts()}).json()
    assert [r["sales"] for r in answer["predictions"]] == values
    assert answer["plan_sha256"] == view["plan_sha256"]

    few.export(run, tmp_path / "export", score_table="sales")
    folder = str(tmp_path / "export")
    code = (
        f"import sys, runpy; sys.path[0:0] = [{folder!r}]; "
        "sys.modules['lowcodeml'] = sys.modules['statsmodels'] = None; "
        f"runpy.run_path({folder + '/run.py'!r}, run_name='__main__')"
    )
    done = subprocess.run(
        [sys.executable, "-I", "-c", code], capture_output=True, text=True, timeout=PATIENCE
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert "identical to the original" in done.stdout
    assert "DIFFERS" not in done.stdout


def test_a_hole_in_the_plan_stops_the_forecast(few, tmp_path):
    run, df = few.train("ridge"), pl.read_csv(tmp_path / "sales.csv", try_parse_dates=True)
    gone = (pl.col("shop") == "shop 2") & pl.col("day").is_between(date(2023, 6, 3), date(2023, 6, 5))
    df.with_columns(promo=pl.when(~gone).then("promo")).write_csv(tmp_path / "holes.csv")
    with pytest.raises(
        PipelineError, match="Plan missing for shop 2, 2023-06-03 to 2023-06-05: 'promo'"
    ) as error:
        few.forecast(run, tmp_path / "holes.csv")
    assert error.value.code == "plan_missing"
    # A model that does not use the plan can do without one, and says what it leaves out.
    simple = few.train("ets")
    assert "This model does not use promo, visitors, kind, the holidays and events." in " ".join(
        simple["notes"]
    )
    assert few.forecast(simple, tmp_path / "holes.csv").height == 21


def test_another_plan_is_shown_beside_the_first(few, tmp_path):
    run = few.train("lightgbm", params=FAST)
    view = forecast_view(few.store, "sales", run=run["id"], plan={"promo": "yes"})
    planned = np.array(view["ahead"]["promo"]) == 1
    first, other = np.array([p["predicted"] for p in view["forecast"]]), np.array(view["other"])
    assert np.allclose(first[planned], other[planned], rtol=0.15)
    assert (other[~planned] > first[~planned]).all()
    assert "does not prove" in " ".join(view["notes"])
    assert few.forecast(run, tmp_path / "sales.csv", plan={"promo": 1})["sales"][
        :7
    ].to_list() == pytest.approx(
        forecast_view(few.store, "sales", run=run["id"], plan={"promo": 1}, series="shop 1")["other"]
    )
    with pytest.raises(PipelineError, match="'visitors' is not a column that this model knows in advance"):
        few.forecast(run, tmp_path / "sales.csv", plan={"visitors": 1})
    with pytest.raises(PipelineError, match="'lots' does not fit"):
        few.forecast(run, tmp_path / "sales.csv", plan={"promo": "lots"})


def test_what_the_columns_hold_is_checked(tmp_path):
    p = start(tmp_path, promotions(3, 150, 0).rename({"visitors": "temperature"}), temperature="ahead")
    assert "looks like weather" in " ".join(p.split("sales", horizon=7)["warnings"])
    assert "looks like weather" in " ".join(p.train("ridge")["notes"])
    p.roles("sales", temperature="fixed")
    assert get_split(p.store)["stale"]
    with pytest.raises(PipelineError, match="'temperature' changes over time in shop 1"):
        p.split("sales", horizon=7)
    p.roles("sales", temperature="feature")
    p.split("sales", horizon=7)
    assert "Not used: temperature. To use it, say when" in " ".join(p.train("ridge")["notes"])
    set_task(p.store, "regression")
    with pytest.raises(PipelineError, match="only a forecast needs"):
        p.roles("sales", promo="ahead")


def test_labels_and_blanks_in_a_plan(tmp_path):
    """A blank label often means "nothing planned", so it counts when the history has blanks too."""
    df = promotions(2, 200, 7).with_columns(
        offer=pl.when(pl.col("promo") == 1).then(pl.lit("half price")), promo=None
    )
    p = start(tmp_path, df.drop("promo"), offer="ahead")
    p.split("sales", horizon=7, folds=3)
    run = p.train("lightgbm", params=FAST)
    view = forecast_view(p.store, "sales", run=run["id"], plan={"offer": "half price"})
    assert set(view["ahead"]["offer"]) <= {"", "half price"}
    assert sum(view["other"]) > sum(r["predicted"] for r in view["forecast"])
    changed = df.drop("promo").with_columns(
        offer=pl.when(pl.col("sales").is_null()).then(pl.lit("gift")).otherwise("offer")
    )
    changed.write_csv(tmp_path / "new.csv")
    _, _, notes = pf.forecast_rows(
        tables.read_json(p.store.path / "runs" / run["id"] / "model.json"),
        changed.with_columns(pl.col("sales").cast(pl.Float64)),
    )
    assert "'offer' that the model never met: 'gift'" in " ".join(notes)


# ---- holidays and events


def test_events_are_read_from_pasted_lines():
    text = "day,name\n2024-12-25, Christmas\n\n01.05.2024\tLabour  day\n2023-12-25 Christmas"
    assert read_events(text) == [
        ["2023-12-25", "Christmas"],
        ["2024-05-01", "Labour day"],
        ["2024-12-25", "Christmas"],
    ]
    for wrong, said in (("12/25/2024 Christmas", "is not a date"), ("2024-12-25", "without a name")):
        with pytest.raises(PipelineError, match=said):
            read_events(wrong)
    with pytest.raises(PipelineError, match="without the year in it"):
        read_events({f"{y}-01-01": f"New year {y}" for y in range(1900, 2000)})


@pytest.mark.parametrize("every", ["day", "hour", "week", "month", "weekday"])
def test_a_special_day_is_found_in_every_period(every):
    settings = {"every": every, "anchor": 4, "period_end": False, "moment": False}
    settings["events"] = {"days": [["2024-05-01", "Fair"]], "before": 2, "after": 0}
    found = pf.event_periods(settings)
    assert set(found) == {"Fair", "days before Fair"}
    dates = pf.period_dates(found["Fair"], settings).cast(pl.Date).unique().to_list()
    assert dates == [date(2024, 4, 29) if every == "week" else date(2024, 5, 1)]
    assert len(found["Fair"]) == (24 if every == "hour" else 1)


def test_a_model_learns_what_a_holiday_does(tmp_path):
    """Sales fall to a tenth on five days a year. Only a list of these days makes that known."""
    days = [date(2021, 1, 4) + timedelta(days=i) for i in range(1100)]
    closed = [
        d
        for d in [*days, date(2024, 1, 10)]
        if (d.month, d.day) in ((2, 10), (5, 10), (8, 10), (11, 10), (1, 10))
    ]
    rng = np.random.default_rng(3)
    sold = [(10 if d in closed else 100) + 20 * (d.weekday() == 5) + rng.normal(0, 3) for d in days]
    df = pl.DataFrame({"day": days, "sales": sold})
    df.write_csv(tmp_path / "sales.csv")
    p = lc.create(tmp_path / "p", task="forecasting")
    p.add(tmp_path / "sales.csv")
    p.roles("sales", sales="target", day="time")
    p.split("sales", horizon=14, folds=20, test_size=0)
    before = p.train("ridge")
    p.split("sales", horizon=14, folds=20, test_size=0, events={d.isoformat(): "closed" for d in closed})
    after = p.train("ridge")
    missed = []
    for run in (before, after):
        oof = pl.read_parquet(p.store.path / "runs" / run["id"] / "oof.parquet").filter(
            pl.col("time").is_in(closed)
        )
        missed.append((oof["predicted"] - oof["actual"]).abs().mean())
    assert missed[0] > 60 and missed[1] < 15
    assert "holidays and events" in [r["feature"] for r in after["explanation"]["permutation"]]
    coming = p.forecast(after, tmp_path / "sales.csv").filter(pl.col("day") == date(2024, 1, 10))["sales"]
    assert coming.len() == 1 and coming[0] < 40


def test_events_on_the_command_line(tmp_path):
    p = start(tmp_path, promotions(2, 120, 0))
    (tmp_path / "days.txt").write_text("2023-02-09 Easter\n2029-01-01 New year\n", encoding="utf-8")
    command = [
        "split",
        "-p",
        str(p.store.path),
        "sales",
        "--horizon",
        "7",
        "--folds",
        "3",
        "--after-events",
        "1",
    ]
    assert main([*command, "--events", str(tmp_path / "days.txt")]) == 0
    split = get_split(p.store)
    assert split["settings"]["events"] == {
        "days": [["2023-02-09", "Easter"], ["2029-01-01", "New year"]],
        "before": 0,
        "after": 1,
    }
    assert "do not occur before the first window: New year" in " ".join(split["warnings"])
