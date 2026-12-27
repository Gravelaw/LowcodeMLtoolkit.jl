"""Corrections of a forecast by hand: kept beside it, and compared with what happened by numbers worked out by hand."""

import datetime as dt
import json

import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import cli
from lowcodeml.portable import PipelineError

FIRST = dt.date(2024, 1, 1)


def day(n):
    return FIRST + dt.timedelta(days=n)


def history(days, shops=("s1", "s2"), change=None):
    """Each shop sells the same on each weekday, so the forecast is known: 100 to 160, and twice that."""
    rows = [
        {"day": day(d), "shop": s, "sales": (100 + 10 * (d % 7)) * (i + 1) * (1 + 0.001 * (d % 3))}
        for i, s in enumerate(shops)
        for d in range(days)
    ]
    for row in rows:
        if (new := (change or {}).get((row["shop"], (row["day"] - FIRST).days))) is not None:
            row["sales"] = new
    return pl.DataFrame(rows)


@pytest.fixture
def shops(tmp_path):
    history(70).write_csv(tmp_path / "sales.csv")
    p = lc.create(tmp_path / "p", task="forecasting")
    p.add(tmp_path / "sales.csv")
    p.roles("sales", sales="target", day="time", shop="group")
    p.split("sales", horizon=7, folds=3)
    p.train("baseline")
    return p


def test_both_errors_equal_a_calculation_by_hand(shops, tmp_path):
    kept = shops.keep_forecast("0001", "sales")
    assert (kept["from"], kept["to"]) == (str(day(70)), str(day(76))) and kept["names"] == ["s1", "s2"]
    before = (shops.store.path / "forecasts" / "0001" / "forecast.parquet").read_bytes()
    said = [r["forecast"] for r in kept["rows"]]
    changes = [
        {"time": str(day(70)), "series": "s1", "value": 150, "reason": "a fair"},
        {"time": str(day(71)), "series": "s1", "value": 100, "reason": "rain"},
        {"time": str(day(72)), "series": "s2", "value": 0, "reason": "closed"},
    ]
    done = shops.correct_forecast(kept, changes, by="Ann")
    assert (done["changed"], done["result"]) == (3, {"corrections": 3, "known": 0})

    # What happened: the fair and the closed day were real, the rain was not.
    real = {("s1", 70): 160.0, ("s1", 71): 110.0, ("s2", 72): 10.0}
    history(77, change=real).write_csv(tmp_path / "later.csv")
    seen = shops.compare_forecast(kept, tmp_path / "later.csv")
    other = shops.kept_forecast(1, "s2")["rows"][2]["forecast"]
    gaps = abs(said[0] - 160) + abs(said[1] - 110) + abs(other - 10), 10 + 10 + 10
    found = seen["result"]
    assert found["before"] == pytest.approx(gaps[0] / 280) and found["after"] == pytest.approx(gaps[1] / 280)
    assert (found["known"], found["closer"], found["away"]) == (3, 2, 1)
    assert found["words"].startswith(
        f"Your 3 corrections lowered the error from {100 * gaps[0] / 280:.3g}% to 10.7%."
    )
    assert found["words"].endswith("This can still be chance.")
    assert [r["happened"] for r in seen["rows"]][:2] == [160, 110]
    assert {g["reason"]: g["closer"] for g in seen["by_reason"]} == {"a fair": 1, "rain": 0, "closed": 1}
    # The forecast itself stays as it was.
    assert (shops.store.path / "forecasts" / "0001" / "forecast.parquet").read_bytes() == before
    assert shops.store.audit_intact()


def test_the_way_through_a_file(shops, tmp_path):
    shops.keep_forecast("0001", "sales")
    shops.correct_forecast(1, [{"time": str(day(70)), "series": "s1", "value": 5, "reason": "old"}], by="Ann")
    path = shops.write_forecast(1, tmp_path / "plan.csv")["path"]
    sheet = pl.read_csv(path)
    assert sheet.columns[:4] == ["shop", "day", "sales", "forecast"] and sheet["sales"][0] == 5
    # Filled in with Excel: another number, a reason for one, and dates that Excel wrote with a time.
    sheet = sheet.with_columns(
        day=pl.col("day") + " 00:00:00",
        your_number=pl.when(pl.col("day") == str(day(71))).then(pl.lit(42.0)).otherwise("your_number"),
        reason=pl.when((pl.col("day") == str(day(71))) & (pl.col("shop") == "s2"))
        .then(pl.lit("moved"))
        .otherwise("reason"),
    )
    sheet.write_csv(tmp_path / "filled.csv")
    assert shops.correct_forecast(1, tmp_path / "filled.csv", by="Bo", reason="as agreed")["changed"] == 2
    rows = shops.kept_forecast(1, "s1")["rows"], shops.kept_forecast(1, "s2")["rows"]
    assert (rows[0][0]["yours"], rows[0][0]["by"]) == (5, "Ann")
    assert (rows[0][1]["yours"], rows[0][1]["reason"], rows[0][1]["by"]) == (42, "as agreed", "Bo")
    assert (rows[1][1]["yours"], rows[1][1]["reason"]) == (42, "moved")

    sheet.with_columns(your_number=pl.lit("many")).write_csv(tmp_path / "wrong.csv")
    with pytest.raises(PipelineError, match="'many' in your_number is not a number"):
        shops.correct_forecast(1, tmp_path / "wrong.csv", by="Bo")
    with pytest.raises(PipelineError, match="no column 'your_number'"):
        shops.correct_forecast(1, tmp_path / "sales.csv", by="Bo")
    pl.concat([sheet.head(1).with_columns(day=pl.lit("2030-01-01"))]).write_csv(tmp_path / "wrong.csv")
    with pytest.raises(PipelineError, match="no value for s1, 2030-01-01"):
        shops.correct_forecast(1, tmp_path / "wrong.csv", by="Bo")


def test_a_correction_needs_a_name_and_a_reason_and_can_be_taken_back(shops):
    shops.keep_forecast("0001", "sales")
    one = {"time": str(day(70)), "series": "s1", "value": 5}
    for change, by, said in (
        (one, "Ann", "Give a reason"),
        ({**one, "reason": "x"}, " ", "Say who"),
        ({**one, "series": "s9", "reason": "x"}, "Ann", "no value for s9"),
        ({**one, "value": "five", "reason": "x"}, "Ann", "not a number"),
        ({"time": str(day(70)), "value": 5, "reason": "x"}, "Ann", "several series"),
    ):
        with pytest.raises(PipelineError, match=said):
            shops.correct_forecast(1, [change], by=by)
    shops.correct_forecast(1, [one], by="Ann", reason="a guess")
    assert shops.correct_forecast(1, [one], by="Bo", reason="a guess")["changed"] == 0  # nothing new
    assert shops.kept_forecast(1)["corrected"] == {"s1": 1}
    assert shops.correct_forecast(1, [{**one, "value": None}], by="Bo")["taken_back"] == 1
    assert shops.kept_forecast(1)["corrected"] == {}
    # Every step stays on record.
    lines = (shops.store.path / "forecasts" / "0001" / "corrections.jsonl").read_text().splitlines()
    assert [(json.loads(x)["by"], json.loads(x)["yours"]) for x in lines] == [("Ann", 5), ("Bo", None)]


def test_locked_test_rows_stay_out_of_the_comparison(shops, tmp_path):
    """A forecast from a shorter history could be used to look at the locked periods."""
    history(63).write_csv(tmp_path / "short.csv")
    kept = shops.keep_forecast("0001", tmp_path / "short.csv")
    with pytest.raises(PipelineError, match="locked test rows"):
        shops.compare_forecast(kept, "sales")
    shops.final_evaluation("0001")
    assert shops.compare_forecast(kept, "sales")["compared"]["values"] == 14
    with pytest.raises(PipelineError, match="no value yet"):
        shops.compare_forecast(shops.keep_forecast("0001", "sales"), "sales")


def test_a_registered_model_and_several_forecasts_together(shops, tmp_path):
    shops.register("0001", "demand")
    for start, value in ((70, 190), (77, 105)):
        history(start).write_csv(tmp_path / f"h{start}.csv")
        kept = shops.keep_forecast("demand@1", tmp_path / f"h{start}.csv")
        change = {"time": str(day(start)), "series": "s1", "value": value, "reason": "a fair"}
        shops.correct_forecast(kept, [change], by="Ann")
        history(84, change={("s1", 70): 200.0, ("s1", 77): 100.0}).write_csv(tmp_path / "later.csv")
        shops.compare_forecast(kept, tmp_path / "later.csv")
    found = shops.kept_forecasts(model="demand")
    assert [f["forecast"] for f in found["forecasts"]] == ["0002", "0001"]
    assert found["together"]["known"] == 2 and found["together"]["after"] == pytest.approx(15 / 300)
    assert (
        not shops.kept_forecasts(model="other")["forecasts"]
        and not shops.kept_forecasts(run="0001")["forecasts"]
    )
    shops.delete_forecast(1)
    assert len(shops.kept_forecasts()["forecasts"]) == 1
    with pytest.raises(PipelineError, match="no kept forecast"):
        shops.kept_forecast(1)


def test_one_series_of_numbers_without_a_range(tmp_path):
    pl.DataFrame({"step": range(60), "load": [10.0 + d % 4 for d in range(60)]}).write_csv(tmp_path / "t.csv")
    p = lc.create(tmp_path / "p", task="forecasting")
    p.add(tmp_path / "t.csv")
    p.roles("t", load="target", step="time")
    p.split("t", horizon=4, folds=2, season=4)
    kept = p.keep_forecast(p.train("baseline"), "t")
    assert kept["names"] == [] and [r["time"] for r in kept["rows"]] == [60, 61, 62, 63]
    p.correct_forecast(kept, [{"time": 61, "value": 12, "reason": "x"}], by="Ann")
    pl.DataFrame({"step": range(64), "load": [0.0] * 64}).write_csv(tmp_path / "zero.csv")
    found = p.compare_forecast(kept, tmp_path / "zero.csv")["result"]
    assert (found["metric"], found["before"], found["after"]) == (
        "mae",
        11,
        12,
    )  # a share of nothing is no error
    assert found["words"].startswith("Your 1 correction raised the error from 11 to 12.")


def test_on_the_command_line(shops, tmp_path, capsys):
    def say(*words):
        code = cli.main(["corrections", *map(str, words), "--project", str(shops.store.path)])
        told = capsys.readouterr()
        return code, told.out + told.err

    assert "No forecast was kept" in say("list")[1]
    assert "Forecast 0001 of sales, s1 (one of 2 series)" in say("keep", "sales", "--run", "1")[1]
    code, text = say("set", "1", day(70), "150", "--series", "s1", "--reason", "a fair", "--by", "Ann")
    assert code == 0 and "1 correction saved" in text
    assert "a fair (Ann)" in say("show", "1")[1]
    assert "Fill in your_number" in say("write", "1", "--out", tmp_path / "plan.csv")[1]
    history(77).write_csv(tmp_path / "later.csv")
    assert "Your 1 correction raised the error" in say("compare", "1", tmp_path / "later.csv")[1]
    assert "raised the error" in say("list")[1]
    assert say("delete", "1")[0] != 0 and say("delete", "1", "--yes")[0] == 0


def test_the_chance_of_so_uneven_a_result():
    from lowcodeml.corrections import _chance

    assert _chance(9, 1) == pytest.approx(22 / 1024) and _chance(3, 3) == 1 and _chance(0, 0) == 1


def test_a_project_without_forecasts_has_none(tmp_path):
    p = lc.create(tmp_path / "p", task="regression")
    assert p.kept_forecasts() == {"forecasts": [], "together": None}
