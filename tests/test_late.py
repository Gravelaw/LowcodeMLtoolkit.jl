"""Whether the chances of a model of the time until something happens were right, once outcomes come in."""

import numpy as np
import polars as pl
import pytest
from fastapi.testclient import TestClient

import lowcodeml as lc
from lowcodeml import alerts, late, record_keys, watch
from lowcodeml.cli import main
from lowcodeml.portable import PipelineError
from lowcodeml.scoring import Scorer, score_file
from lowcodeml.serve import create_app

DAY = 86_400
SPEC = {"times": [365.0], "target": "days", "event": {"column": "left", "value": "yes"}, "steps": []}
TOLD = {"arrive": "all", "complete": "2025-07-01", "unit": None}
END = 1_751_414_399.999999  # the end of that day


def record(seed: int, rows: int = 12_000, late_by: float = 0, sent: float = 1.0, off: float = 0.0):
    """Answers of a perfect model over 18 months, and the file with outcomes. Failures reach it `late_by` days later,
    and only a share `sent` of them does. `off` moves the answers."""
    rng = np.random.default_rng(seed)
    pace = np.exp(rng.normal(-6.7, 0.6, rows))
    asked = END - rng.uniform(0, 548, rows) * DAY
    lasts = rng.exponential(1 / pace)
    known = (asked + (lasts + late_by) * DAY <= END) & (rng.random(rows) < sent)
    return pl.DataFrame(
        {
            "a": (1 - np.exp(-365 * pace) + off).astype(str),
            "t": asked,
            "h": pl.Series([None] * rows, dtype=pl.Float64),
            "s": pl.Series([None] * rows, dtype=pl.Float64),
            "real": pl.Series(np.where(known, lasts, np.nan)).fill_nan(None).cast(pl.String),
            "ended": pl.Series(np.where(known, 1.0, np.nan)).fill_nan(None),
        }
    )


def wrong(trials: int, told: dict = TOLD, **options) -> float:
    return np.mean([late.judge(record(i, **options), told, SPEC)["verdict"] != "ok" for i in range(trials)])


def test_a_perfect_model_is_seldom_called_wrong():
    assert wrong(200) <= 0.08
    found = late.judge(record(0), TOLD, SPEC)
    assert len(found["groups"]) == 3 and found["counted"] == 12_000
    for one in (found["all"], *found["groups"]):
        assert abs(one["said"] - one["happened"]) < 0.03 and one["low"] < one["happened"] < one["high"]
    assert late.words(found).startswith("Said 38%, happened 38% (3") or "happened" in late.words(found)


def test_late_failures_need_the_day_until_which_they_are_all_there():
    """Silence read as "still there" until today makes a perfect model look wrong. Until the right day it does not."""
    assert wrong(20, late_by=30) == 1
    assert wrong(100, TOLD | {"complete": "2025-06-01"}, late_by=30) <= 0.08
    assert (
        wrong(5, sent=0.6) == 1
    )  # with this file nobody could say it, so it must be said how outcomes arrive
    told = TOLD | {"arrive": "some"}
    found = [late.judge(record(i, sent=0.6), told, SPEC) for i in range(20)]
    assert {f["verdict"] for f in found} == {None} and all(f["all"] and f["why"] == "some" for f in found)


def test_wrong_chances_are_found():
    assert wrong(20, off=0.06) == 1
    assert late.judge(record(0, off=0.1), TOLD, SPEC)["verdict"] == "alert"
    assert wrong(40, off=0.01) <= 0.2  # a point is nothing to worry about


def test_without_enough_there_is_no_verdict():
    few = late.judge(record(0, rows=100), TOLD, SPEC)
    assert few["verdict"] is None and few["why"] == "few" and "50 rows" in late.waiting(few, SPEC)
    assert late.judge(record(0), TOLD | {"complete": None}, SPEC)["why"] == "day"
    nameless = {**SPEC, "target": "lasted"}
    assert late.judge(record(0), TOLD, nameless)["why"] == "unit"
    assert late.judge(record(0), TOLD | {"unit": "days"}, nameless)["verdict"] == "ok"
    soon = late.judge(
        record(0), TOLD | {"complete": "2024-12-01"}, SPEC
    )  # nobody was watched for a year then
    assert soon["why"] in ("still", "few") and soon["verdict"] is None
    for target, unit in (("months_watched", "months"), ("Years", "years"), ("T", None), ("day", "days")):
        assert late.unit_of({**SPEC, "target": target}, {}) == unit


@pytest.mark.parametrize("several", [False, True])
def test_the_share_is_the_one_of_other_software(several):
    import statsmodels.duration.api as duration

    rng = np.random.default_rng(2)
    time = np.ceil(rng.exponential(10, 400))
    codes = rng.choice([0, 1, 2] if several else [0, 1], 400)
    share, low, high, error = late.happened_by(time, codes, 8)
    if several:
        found = duration.CumIncidenceRight(time, codes)
        i = np.searchsorted(found.times, 8, side="right") - 1
        want = found.cinc[0][i], found.cinc_se[0][i]
    else:
        found = duration.SurvfuncRight(time, codes)
        i = np.searchsorted(found.surv_times, 8, side="right") - 1
        want = 1 - found.surv_prob[i], found.surv_prob_se[i]
    assert share == pytest.approx(want[0]) and error == pytest.approx(want[1], rel=0.03)
    assert low < share < high


# ---- with a real model


def customers(rows: int, seed: int) -> pl.DataFrame:
    rng = np.random.default_rng(seed)
    age = rng.normal(size=rows)
    lasts, lost = rng.exponential(300 * np.exp(-0.6 * age)), rng.uniform(100, 900, rows)
    return pl.DataFrame(
        {
            "customer": [f"C{seed}-{i}" for i in range(rows)],
            "age": age.round(3),
            "days": np.minimum(lasts, lost).round(1),
            "gone": np.where(lasts <= lost, "yes", "no"),
            "truth": lasts,
        }
    )


@pytest.fixture(scope="module", params=["cox", "step_trees"])
def shop(request, tmp_path_factory):
    folder = tmp_path_factory.mktemp(request.param)
    customers(4000, 0).drop("truth").write_csv(folder / "old.csv")
    p = lc.create(folder / "p", task="survival")
    p.add(folder / "old.csv", "old")
    p.roles("old", customer="id", days="target", gone="event")
    p.split("old")
    run = p.train(request.param, at=180)
    p.final_evaluation(run)
    p.register(run, "leavers", meant_for="calls", not_meant_for="prices", contact="Ada")
    p.promote("leavers", 1, by="Test", reason="first")
    return p


def in_use(p, folder, monkeypatch, name: str, ahead: bool = False):
    """3,000 customers over a year, asked about on 12 days, and the file with those who left until 1 July 2025."""
    new = customers(3000, 5).with_columns(pl.col("customer") + name)
    known = []
    for month in range(12):
        rows, asked = new[month * 250 : (month + 1) * 250], END - (360 - 30 * month) * DAY
        monkeypatch.setattr(watch, "clock", lambda asked=asked: asked)
        rows = rows.with_columns(pl.lit(float(10 * month)).alias("so_far")) if ahead else rows
        rows.drop("days", "gone", "truth").write_csv(folder / "rows.csv")
        path = p.store.path / "models" / "leavers" / "0001"
        scorer, out = Scorer(path, "leavers"), folder / f"{name}{month}.csv"
        options = {"since": "so_far", "ahead": 90} if ahead else {}
        with watch.recorder_for(path) as recorder:
            recorder.scorer = scorer
            score_file(scorer, folder / "rows.csv", out, recorder=recorder, **options)
        left = rows.filter(asked + pl.col("truth") * DAY <= END)
        known.append(left.select("customer", days=pl.col("truth"), gone=pl.lit("yes")))
    monkeypatch.setattr(watch, "clock", lambda: END + 3 * DAY)
    pl.concat(known).write_csv(folder / "left.csv")
    return folder / "left.csv"


def test_from_the_answers_to_the_verdict(shop, tmp_path, monkeypatch, capsys):
    p = shop
    file = in_use(p, tmp_path, monkeypatch, "a")
    before = p.live_use("leavers")
    assert before["rows"] == 3000 and before["waiting"]["why"] == "few" and before["accuracy"] is None
    added = p.add_outcomes("leavers", file)
    assert added["added"] > 1000 and added["not_answered"] == 0
    assert "Until which day" in p.live_use("leavers")["waiting"]["words"]
    at = ["-p", str(p.store.path), "--model", "leavers@1"]
    assert main(["live", *at]) == 0
    assert "--complete-until 2025-01-31" in capsys.readouterr().out
    main(["live", *at, "--complete-until", "2025-07-01", "--unit", "days"])
    shown = capsys.readouterr().out
    assert "Said " in shown and "highest risk" in shown and "happened" in shown.splitlines()[-13]
    live = p.live_use("leavers")
    found = live["chances"]
    assert found["counted"] == 3000 and found["unit"] == "days" and len(found["groups"]) == 3
    assert abs(found["all"]["said"] - found["all"]["happened"]) < 0.03  # the model has its own small errors
    assert live["accuracy"]["status"] != "alert" and live["waiting"] is None and live["question"] is None
    assert found["words"].startswith("Said ") and found["words"].endswith("by 180 days.")
    assert sum(period["events"] for period in live["periods"]) == added["added"]
    # As if every customer who did not write were still there today, a year later.
    monkeypatch.setattr(watch, "clock", lambda: END + 400 * DAY)
    p.outcomes_arrive("leavers", complete="2026-07-01")
    off = p.live_use("leavers")
    assert off["accuracy"]["status"] == "alert"
    [alert] = [a for a in alerts.found_in(off) if a["kind"] == "accuracy"]
    assert alert["text"].startswith("The chances of the model are off. Said ")
    pl.DataFrame({"customer": ["a"], "gone": ["yes"]}).write_csv(tmp_path / "bare.csv")
    with pytest.raises(PipelineError, match="how long it took"):
        p.add_outcomes("leavers", tmp_path / "bare.csv")
    pl.DataFrame({"customer": ["a"], "days": [None], "gone": ["yes"]}).write_csv(tmp_path / "blank.csv")
    with pytest.raises(PipelineError, match="says no time"):
        p.add_outcomes("leavers", tmp_path / "blank.csv")
    p.outcomes_arrive("leavers", arrive="some")
    assert p.live_use("leavers")["accuracy"] is None


def test_what_cannot_be_said_is_refused(shop, monkeypatch):
    monkeypatch.setattr(watch, "clock", lambda: END)
    for told, words in (
        ({"silence": "no"}, "still going until the day"),
        ({"complete": "1 July"}, "2025-01-31"),
        ({"complete": "2031-01-01"}, "still to come"),
        ({"unit": "moons"}, "unit must be one of"),
    ):
        with pytest.raises(PipelineError, match=words):
            shop.outcomes_arrive("leavers", **told)


def test_outcomes_over_http(shop, tmp_path):
    path = shop.store.path / "models" / "leavers" / "0001"
    client = TestClient(create_app(path, watch=tmp_path / "use"))
    with client:
        client.post(
            "/v1/predict", json={"rows": [{"customer": "x1", "age": 0.1}, {"customer": "x2", "age": 1}]}
        )
        sent = {"outcomes": [{"id": "x1", "actual": "yes", "after": 12.5}, {"id": "x2", "actual": "yes"}]}
        got = client.post("/v1/outcomes", json=sent).json()
    assert got["matched"] == 1 and "no usable after" in got["warnings"][0]


def test_rows_already_under_way(shop, tmp_path, monkeypatch):
    """Their chance is about the time from the answer on, and the file says how long they lasted in all."""
    file = in_use(shop, tmp_path, monkeypatch, "u", ahead=True)
    rows = pl.read_csv(file)
    folder = watch.live_folder(shop.store.path / "models" / "leavers" / "0001")
    lines = watch._lines(folder, "answers").filter(pl.col("h") == 90)
    assert lines.height == 3000 and set(lines["s"].unique()) == {10.0 * i for i in range(12)}
    keys = record_keys.sealed(record_keys.plain(rows["customer"]), record_keys.of(folder)[0])
    keyed = pl.DataFrame({"k": keys, "lasted": rows["days"]})
    answers = lines.join(keyed, on="k", how="left").with_columns(
        real=(pl.col("lasted") + pl.col("s")).cast(pl.String),
        ended=pl.when(pl.col("lasted").is_not_null()).then(1.0),
    )
    found = late.judge(answers, TOLD, {**SPEC, "times": [180.0]})
    assert found["ahead"] and found["by"] == 90 and found["counted"] == 3000
    assert abs(found["all"]["said"] - found["all"]["happened"]) < 0.03 and found["verdict"] != "alert"
    assert "within 90 days" in late.words(found)
