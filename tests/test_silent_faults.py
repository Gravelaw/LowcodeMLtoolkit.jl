"""Faults that gave a wrong answer without a word: each test is the example with which the fault was found."""

import datetime as dt
import json
import os
import re
import signal
import socket
import sqlite3
import subprocess
import sys
from collections import Counter

import numpy as np
import openpyxl
import polars as pl
import pytest
from conftest import PATIENCE, until

import lowcodeml as lc
from lowcodeml import PipelineError, combine, data, forecasting, registry, store_files, stream, survival
from lowcodeml import portable as core
from lowcodeml import portable_forecast as pf
from lowcodeml.scoring import Scorer


def write(folder, name, text):
    (folder / name).write_text(text, encoding="utf-8")
    return folder / name


def table(folder, name, columns):
    pl.DataFrame(columns).write_csv(folder / f"{name}.csv")
    return folder / f"{name}.csv"


# ---- 1. survival: who is still there counts


@pytest.fixture(scope="module")
def customers(tmp_path_factory):
    folder, rng = tmp_path_factory.mktemp("customers"), np.random.default_rng(0)
    start = [dt.date(2022, 1, 1) + dt.timedelta(int(d)) for d in rng.integers(0, 1000, 800)]
    end = [s + dt.timedelta(int(d) + 1) for s, d in zip(start, rng.exponential(480, 800), strict=True)]
    end = [e if e < dt.date(2025, 1, 1) else None for e in end]
    p = lc.create(folder / "p", task="survival")
    p.add(table(folder, "c", {"start": start, "end": end, "left": ["yes" if e else "no" for e in end]}))
    return p


def with_days(p, formula, name):
    p.steps("c", [{"op": "derive", "name": "days", "formula": formula}])
    p.save_copy("c", name)
    p.roles(name, days="target", left="event")
    return name


def test_rows_without_a_time_that_are_still_there_stop_every_door(customers):
    name = with_days(customers, "days_between(start, end)", "open")
    for door in (lambda: customers.survival_curves(name, "days", "left"), lambda: customers.split(name)):
        with pytest.raises(PipelineError, match="in all of them it has not happened yet") as found:
            door()
        assert "if_missing(end" in str(found.value)


def test_the_formula_of_the_message_gives_the_true_curve(customers):
    formula = 'days_between(start, if_missing(end, date("2025-01-01")))'
    name = with_days(customers, formula, "closed")
    left = 1 - customers.survival_curves(name, "days", "left", at=365)["curves"][0]["at"]["share"]
    assert abs(left - (1 - np.exp(-365 / 480))) < 0.05
    assert customers.split(name)["rows"]["test"]


def test_times_that_are_missing_by_chance_do_not_stop(tmp_path):
    rng = np.random.default_rng(0)
    p = lc.create(tmp_path / "p", task="survival")
    days = [
        None if r < 0.1 else float(v) for r, v in zip(rng.random(600), rng.exponential(50, 600), strict=True)
    ]
    p.add(table(tmp_path, "t", {"days": days, "died": np.where(rng.random(600) < 0.2, "yes", "no")}))
    assert p.survival_curves("t", "days", "died")["n"]["used"] < 600


@pytest.mark.parametrize(
    "pair", [("failed", "working"), ("churned", "stayed"), ("left", "still here"), ("Y", "N"), ("1", "0")]
)
def test_the_event_is_never_the_word_for_not_yet(pair):
    assert data.likely_event(sorted(pair)) == pair[0]


def test_two_unknown_words_are_a_question(tmp_path):
    rng = np.random.default_rng(0)
    p = lc.create(tmp_path / "p", task="survival")
    state = np.where(rng.random(200) < 0.5, "red", "blue")
    p.add(table(tmp_path, "t", {"days": rng.exponential(50, 200), "state": state}))
    p.roles("t", days="target", state="event")
    for door in (lambda: p.survival_curves("t", "days", "state"), lambda: p.split("t")):
        with pytest.raises(PipelineError, match="Say which one means that it happened"):
            door()
    assert p.survival_curves("t", "days", "state", happened="red")["happened"] == "red"


def test_ten_steady_factors_seldom_raise_an_alarm():
    alarms = 0
    for seed in range(40):
        rng = np.random.default_rng(seed)
        when, x = rng.exponential(1, 300), rng.normal(size=(300, 10))
        found = survival._cox(when, np.ones(300), x, None, [f"x{i}" for i in range(10)])
        alarms += not found["checks"][0]["ok"]
    assert alarms <= 4  # 18 of 40 before


# ---- 2. forecasts


def rare_sales(folder, items=12, days=300):
    rng, rows = np.random.default_rng(0), []
    for item in range(items):
        share = rng.uniform(0.05, 0.4)
        for day in range(days):
            sold = float(rng.poisson(3) + 1) if rng.random() < share else 0.0
            rows.append((dt.date(2024, 1, 1) + dt.timedelta(day), f"s{item}", sold))
    return table(folder, "sales", dict(zip(("day", "item", "sold"), zip(*rows, strict=True), strict=True)))


@pytest.mark.parametrize("model", ["ridge", "lightgbm"])
def test_forecasts_of_rare_sales_do_not_explode(tmp_path, model):
    p = lc.create(tmp_path / "p", task="forecasting")
    p.add(rare_sales(tmp_path))
    p.roles("sales", day="time", item="group", sold="target")
    p.split("sales", horizon=14, folds=3)
    assert p.train(model)["summary"]["mae"]["mean"] < 3  # hundreds of thousands before


def test_a_quiet_first_day_does_not_make_forecasts_explode(tmp_path):
    """A meter reads about 3 for a day, then a machine starts. Learned as 80 units, that made forecasts of 400."""
    rng = np.random.default_rng(1)
    hours = np.arange(500)
    load = np.where((hours > 30) & (rng.random(500) < 0.6), 20 + 15 * rng.random(500), 3.0) + rng.normal(
        0, 0.1, 500
    )
    p = lc.create(tmp_path / "p", task="forecasting")
    when = [dt.datetime(2024, 1, 1) + dt.timedelta(hours=int(h)) for h in hours]
    p.add(table(tmp_path, "meter", {"when": when, "kwh": load}))
    p.roles("meter", when="time", kwh="target")
    panel = forecasting._panel(p.store, p.split("meter", horizon=24, folds=3))
    spec = p.train("lightgbm")["spec"]
    for start in range(200, 460, 20):
        part = {**panel, "y": panel["y"][:, :start]}
        assert pf.forecast(pf.fit_forecaster(part, spec), part)[0].max() < 2 * load.max()


def test_later_values_change_nothing_about_earlier_rows():
    y = np.r_[np.zeros(20), [4.0, 0, 0, 5, 0, 1], np.zeros(20), [900.0, 0, 800.0]][None]
    settings, at = {"season": 7, "horizon": 2, "every": "number"}, (np.zeros(30, int), np.arange(10, 40))
    whole, early = (
        pf.past_features({"names": ["a"], "first": 0, "y": part}, settings, 6, *at) for part in (y, y[:, :40])
    )
    for a, b in ((whole[0], early[0]), (whole[2], early[2]), (whole[3], early[3])):
        assert np.allclose(a, b, equal_nan=True, atol=1e-9)


def test_a_series_that_never_changed_gets_its_last_value(tmp_path):
    p = lc.create(tmp_path / "p", task="forecasting")
    days = [dt.date(2024, 1, 1) + dt.timedelta(i) for i in range(100)]
    varied = {
        "day": days * 2,
        "item": ["a"] * 100 + ["b"] * 100,
        "n": [5.0 + i % 7 for i in range(100)] + [3.0] * 100,
    }
    p.add(table(tmp_path, "t", varied))
    p.roles("t", day="time", item="group", n="target")
    split = p.split("t", horizon=5)
    run = p.train("ridge")
    panel = forecasting._panel(p.store, split)
    made, _ = pf.forecast(pf.fit_forecaster(panel, run["spec"]), panel)
    assert made[1].tolist() == [3.0] * 5
    p.add(table(tmp_path, "still", {"day": days, "n": [3.0] * 100}))
    p.roles("still", day="time", n="target")
    p.split("still", horizon=5)  # it is now the table that a training takes
    with pytest.raises(PipelineError, match="changed less than 6 times"):
        p.train("ridge")


def test_a_model_from_before_keeps_its_own_units():
    panel = {"names": ["a"], "first": 0, "y": np.array([[0.0, 9.0, 0, 9, 0, 9, 0, 0, 0, 0, 0, 0, 0, 0.1, 0]])}
    settings, at = {"season": 1, "horizon": 1, "every": "number"}, (np.array([0]), np.array([14]))
    new, old = (pf.past_features(panel, settings, 3, *at, calm)[3][0] for calm in (True, False))
    assert old < 0.1 < 1 < new


def test_a_forecast_far_above_everything_is_named():
    panel = {"names": ["a", "b"], "y": np.array([[1.0, 2.0], [1.0, 2.0]])}
    notes = pf.far_values(panel, np.array([[3.0], [30.0]]))
    assert len(notes) == 1 and "largest known value: b" in notes[0]


@pytest.mark.parametrize(("hours", "said"), [(60 * 24 + 9, True), (60 * 24, False)])
def test_an_unfinished_last_day_is_named(tmp_path, hours, said):
    p = lc.create(tmp_path / "p", task="forecasting")
    when = [dt.datetime(2024, 1, 1) + dt.timedelta(hours=i) for i in range(hours)]
    p.add(table(tmp_path, "t", {"when": when, "n": [10.0] * hours}))
    p.roles("t", when="time", n="target")
    notes = [w for w in p.split("t", every="day", combine="sum", horizon=5)["warnings"] if "last day" in w]
    assert bool(notes) == said
    if said:  # the step of the note does what it says
        p.steps("t", [{"op": "filter", "formula": 'when < date("2024-03-01")'}])
        assert not any(
            "last day" in w for w in p.split("t", every="day", combine="sum", horizon=5)["warnings"]
        )


def blanks(folder, **options):
    p = lc.create(folder / "p", task="forecasting")
    days = [dt.date(2024, 1, 1) + dt.timedelta(i) for i in range(100) if i not in (30, 31)]
    values = [None if d == dt.date(2024, 2, 20) else 5.0 + d.day % 7 for d in days]
    if "combine" in options:
        days, values = [*days, dt.date(2024, 1, 10)], [*values, None]
    p.add(table(folder, "t", {"day": days, "n": values}))
    p.roles("t", day="time", n="target")
    split = p.split("t", horizon=5, **options)
    return p, split, forecasting._panel(p.store, split)["y"][0]


def test_a_blank_is_not_zero(tmp_path):
    p, split, y = blanks(tmp_path, gaps="zero")
    assert np.flatnonzero(np.isnan(y)).tolist() == [50] and np.flatnonzero(y == 0).tolist() == [30, 31]
    assert any("1 period has a row without a value" in w for w in split["warnings"])
    assert split["rows"]["test"] == 5 and p.train("ridge")["summary"]


def test_a_sum_with_a_blank_in_it_is_unknown(tmp_path):
    _, split, y = blanks(tmp_path, combine="sum")
    assert np.flatnonzero(np.isnan(y)).tolist() == [9, 30, 31, 50]
    assert any("2 periods have rows without a value" in w for w in split["warnings"])


def test_blanks_after_the_last_value_are_not_the_test(tmp_path):
    p = lc.create(tmp_path / "p", task="forecasting")
    days = [dt.date(2024, 1, 1) + dt.timedelta(i) for i in range(70)]
    p.add(table(tmp_path, "t", {"day": days, "n": [5.0 + i % 7 for i in range(60)] + [None] * 10}))
    p.roles("t", day="time", n="target")
    split = p.split("t", horizon=5, gaps="zero")
    assert split["rows"]["test"] == 5 and split["excluded"] == 10
    test = store_files.read(data.split_file(p.store, split["id"], "test"))
    assert test["n"].null_count() == 0


# ---- 3. import


def test_many_short_lines_are_a_question(tmp_path):
    lines = [f"{i},s{i % 4},{i / 7:.2f}" if i % 10 else f"{i},{i / 7:.2f}" for i in range(1000)]
    csv, p = write(tmp_path, "t.csv", "id,site,w\n" + "\n".join(lines) + "\n"), lc.create(tmp_path / "p")
    said = "100 of 1,000 lines have fewer values than names, first in line 2"
    with pytest.raises(PipelineError, match=said) as found:
        p.add(csv)
    assert found.value.code == "short_lines" and "t" not in p.store.manifest()["tables"]
    assert any(said in n for n in p.add(csv, short_lines="keep")["notes"])
    meta = p.add(csv, "even", short_lines="leave_out")
    assert meta["rows"] == 900 and meta["left_out_lines"] == 100 and any(said in n for n in meta["notes"])
    left = (p.store.path / "data" / meta["id"] / data.LEFT_OUT).read_text().splitlines()
    assert len(left) == 100 and left[1] == "10,1.43"


def test_a_line_with_too_many_values_is_shown_and_can_be_left_out(tmp_path):
    lines = [f"{i},s,{i}" for i in range(1000)]
    lines[5] += ",9"
    lines[100] = "1,2"  # one in a thousand is a note
    lines[7] = '7,"two\nlines, and a comma",7,8'
    csv, p = write(tmp_path, "t.csv", "id,site,w\n" + "\n".join(lines) + "\n"), lc.create(tmp_path / "p")
    with pytest.raises(PipelineError, match="2 of 1,000 lines have more values") as found:
        p.add(csv)
    assert "Line 7: 5,s,5,9" in str(found.value) and "Line 9: 7," in str(found.value)
    meta = p.add(csv, long_lines="leave_out")
    assert meta["rows"] == 998 and any(
        "1 line has fewer values than names, in line 103" in n for n in meta["notes"]
    )


def test_a_last_separator_is_no_missing_value(tmp_path):
    p = lc.create(tmp_path / "p")
    rows = "\n".join(f"{i},{i + 1}" for i in range(50))
    meta = p.add(write(tmp_path, "t.csv", f"a,b,\n{rows}\n"))
    assert meta["rows"] == 50 and not any("fewer values" in n for n in meta["notes"])


def test_a_file_without_names_keeps_its_first_row(tmp_path):
    p = lc.create(tmp_path / "p")
    csv = write(tmp_path, "t.csv", "\n".join(f"{i},P{i:03d},{70 + i / 10}" for i in range(300)) + "\n")
    with pytest.raises(PipelineError, match="Are these the names of the columns: 0, P000, 70") as found:
        p.add(csv)
    assert found.value.code == "names_or_data"
    meta = p.add(csv, header_row=0)
    assert meta["rows"] == 300 and meta["columns"] == ["column 1", "column 2", "column 3"]
    assert p.frame("t")["column 2"][0] == "P000"
    assert p.add(csv, "named", header_row=1)["columns"] == ["0", "P000", "70.0"]


@pytest.mark.parametrize("names", ["country,2021,2022", "0,1,2", "id,x1,2024-01-01"])
def test_years_and_numbers_of_columns_are_names(tmp_path, names):
    rows = "\n".join(f"{i},{i},{i + 1}" for i in range(50))
    assert lc.create(tmp_path / "p").add(write(tmp_path, "t.csv", f"{names}\n{rows}\n"))["rows"] == 50


def test_a_sqlite_file_in_use_gives_its_newest_rows(tmp_path):
    file, p = tmp_path / "d.sqlite", lc.create(tmp_path / "p")
    base = sqlite3.connect(file)
    base.execute("PRAGMA journal_mode=wal")
    base.execute("CREATE TABLE t (a, b)")
    base.execute("INSERT INTO t VALUES (1, 2)")
    base.commit()
    base.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    assert p.add(file)["rows"] == 1
    base.executemany("INSERT INTO t VALUES (?, ?)", [(i, i) for i in range(48)])
    base.commit()
    assert p.add(file)["rows"] == 49 and p.frame("d").height == 49
    base.close()


@pytest.mark.parametrize(
    ("text", "rows", "said"),
    [
        ("id,x\n1,2\n\n3,4\n\n\n", [(1, 2), (3, 4)], "3 empty lines were passed over, first line 3."),
        ('id,x\n1,"a\n\nb"\n  \n3,4\n', [(1, "a\n\nb"), (3, "4")], "1 empty line was passed over, line 5."),
        (
            'id,x\r\n1,"a\r\n\r\nb"\r\n\r\n3,4\r\n',
            [(1, "a\r\n\r\nb"), (3, "4")],
            "1 empty line was passed over, line 5.",
        ),
        ("x\n1\n\n3\n", [(1,), (None,), (3,)], None),  # with one column it is a value that is missing
        ("a\tb\n1\t2\n\t\n3\t4\n", [(1, 2), (None, None), (3, 4)], None),
    ],
)
def test_an_empty_line_is_no_row(tmp_path, text, rows, said):
    p = lc.create(tmp_path / "p")
    (tmp_path / "t.csv").write_text(
        text, encoding="utf-8", newline=""
    )  # the same ends of lines on every system
    meta = p.add(tmp_path / "t.csv")
    assert p.frame("t").drop("__row").rows() == rows and meta["notes"] == ([said] if said else [])
    assert "left_out_lines" not in meta


def test_numbers_from_excel_keep_all_their_digits(tmp_path):
    import openpyxl

    small = [6.369616873214543e-08, 1e-12, -3.3e-300, 0.1234567890123456, 1 / 3, 1e22, 5.0000000001, 0.0]
    book = openpyxl.Workbook()
    book.active.append(["small", "mixed", "text", "code", "whole"])
    for i, value in enumerate(small):
        text = f"0.{i}23456789012340"
        book.active.append([value, "n/a" if i == 0 else value, text, f"00{i}", 12345678901234 + i])
    book.active.append([None, None, None, None, None])
    book.active.append([2.5e-10, 7e-11, "x", "a", 1])
    book.save(tmp_path / "b.xlsx")
    p = lc.create(tmp_path / "p")
    p.add(tmp_path / "b.xlsx", "t")
    rows = p.frame("t")
    assert rows["small"].drop_nulls().to_list() == [*small, 2.5e-10]
    kept = p.store.path / "data" / p.store.table_entry("t")["snapshot"] / "source.csv"
    raw = pl.read_csv(kept, infer_schema=False).drop_nulls()
    raw.columns = ["small", "mixed", "text", "code", "whole"]
    assert [float(v) for v in raw["mixed"][1:]] == [*small[1:], 7e-11]
    assert raw["text"].to_list() == [f"0.{i}23456789012340" for i in range(len(small))] + ["x"]
    assert raw["code"].to_list()[:3] == ["000", "001", "002"] and raw["whole"][0] == "12345678901234"


def test_lengths_of_time_in_excel_are_hours(tmp_path):
    book = openpyxl.Workbook()
    book.active.append(["id", "worked", "at"])
    for i in range(30):
        book.active.append([i, None if i == 3 else dt.timedelta(hours=20 + i, minutes=30), dt.time(8, i)])
        book.active.cell(i + 2, 2).number_format = "[h]:mm"
    book.save(tmp_path / "b.xlsx")
    p = lc.create(tmp_path / "p")
    notes = p.add(tmp_path / "b.xlsx")["notes"]
    found = p.frame("b")
    assert found["worked"][:7].to_list() == [20.5, 21.5, 22.5, None, 24.5, 25.5, 26.5]
    assert (
        found["at"][0] == 8
        and p.types("b")["at"] == "time"
        and any(n.startswith("worked: lengths of time") for n in notes)
    )


def test_excel_times_errors_and_formulas(tmp_path):
    book = openpyxl.Workbook()
    book.active.append(["at", "ratio", "sum", "day"])
    for i in range(20):
        day = dt.datetime(2024, 1, 1 + i)
        book.active.append([dt.time(8, i), "#DIV/0!" if i % 2 else 0.5, "=A1" if i < 8 else 3, day])
    book.save(tmp_path / "b.xlsx")
    p = lc.create(tmp_path / "p")
    notes = " ".join(p.add(tmp_path / "b.xlsx")["notes"])
    assert "ratio: 10 cells hold an Excel error" in notes and "sum: 8 cells hold a formula" in notes
    assert p.types("b") | {"ratio": "", "sum": ""} == {"at": "time", "day": "date", "ratio": "", "sum": ""}
    assert p.frame("b", exact=True)["at"][:2].to_list() == [dt.time(8), dt.time(8, 1)]
    p.steps("b", [{"op": "derive", "name": "when", "formula": "with_time(day, at)"}])
    assert p.frame("b")["when"][1] == dt.datetime(2024, 1, 2, 8, 1)


def test_times_in_parquet_stay_times(tmp_path):
    pl.DataFrame({"at": [dt.time(8, 1), dt.time(9)], "x": [1, 2]}).write_parquet(tmp_path / "t.parquet")
    p = lc.create(tmp_path / "p")
    assert p.add(tmp_path / "t.parquet")["types"]["at"] == "time"
    assert p.frame("t")["at"].to_list() == [8 + 1 / 60, 9.0]  # in hours, to calculate with
    exact = store_files.read(data.view_path(p.store, "t"), exact=True)["at"]
    assert exact.to_list() == [dt.time(8, 1), dt.time(9)]


# ---- 4. combining: rows that disagree


def warned(folder, left, right, on):
    p = lc.create(folder / "p")
    p.add(write(folder, "log.csv", left))
    p.add(write(folder, "lab.csv", right))
    return " ".join(combine.check(p.store, ["lab"], "log", on=[[on, on]])["warnings"])


def test_the_one_product_with_two_results_is_named(tmp_path):
    log = "sku,t\n" + "".join(f"A{i % 3},{i}\n" for i in range(30))
    said = warned(tmp_path, log, "sku,ph,operator\nA0,7.1,Ann\nA0,9.9,Bo\nA1,7.0,Ann\nA2,6.9,Ann\n", "sku")
    assert "1 of 3 values of sku has two rows in lab, with different ph and operator: A0." in said
    (tmp_path / "one").mkdir()
    assert not warned(tmp_path / "one", log, "sku,ph\nA0,7.1\nA1,7.0\nA2,6.9\n", "sku")


def test_a_column_that_differs_in_one_row_is_named(tmp_path):
    said = warned(tmp_path, "id,sex\n1,f\n2,m\n3,f\n", "id,sex\n1,f\n2,x\n3,f\n", "id")
    assert "sex differs in 1 of 3 matched rows" in said


def test_several_rows_on_both_sides_are_named(tmp_path):
    many = "id,{}\n" + "".join(f"{i % 5},{i}\n" for i in range(20))
    assert "5 of 5 matches have several rows in log and in lab" in warned(
        tmp_path, many.format("a"), many.format("b"), "id"
    )


# ---- 5. streams and deployment


@pytest.fixture(scope="module")
def model(tmp_path_factory):
    folder, rng = tmp_path_factory.mktemp("model"), np.random.default_rng(0)
    p = lc.create(folder / "p", task="regression")
    x = rng.normal(size=200)
    p.add(table(folder, "t", {"x": x, "y": 2 * x}))
    p.roles("t", y="target")
    p.split("t")
    p.train("ridge")
    p.register(1, "m")
    return p


def lines(values):
    return "".join(json.dumps({"x": float(v)}) + "\n" for v in values)


def test_a_file_that_is_replaced_stops_the_stream_before_its_first_row(tmp_path):
    file = write(tmp_path, "in.jsonl", lines([1]))
    source = stream.FileSource(file, tmp_path / "at.json")
    source.commit(source.poll(10, 0)[-1].next)
    before = (tmp_path / "at.json").read_text()
    file.rename(tmp_path / "old.jsonl")
    write(tmp_path, "in.jsonl", lines(range(5)))
    with pytest.raises(PipelineError, match="was replaced while it was read"):
        source.poll(10, 0)
    assert (tmp_path / "at.json").read_text() == before


def test_a_file_that_grows_is_not_replaced(tmp_path):
    file = write(tmp_path, "in.jsonl", "")
    source = stream.FileSource(file, tmp_path / "at.json")
    assert source.poll(10, 0) == []
    for n in (1, 2):
        with open(file, "a") as handle:
            handle.write(lines([n]))
        assert len(source.poll(10, 0)) == 1


def started(model, folder, *more, **options):
    order = [
        sys.executable,
        "-m",
        "lowcodeml.cli",
        "stream",
        "--project",
        str(model.store.path),
        "--model",
        "m@1",
    ]
    order += ["--in", str(folder / "in.jsonl"), "--out", str(folder / "out.jsonl"), *more]
    return subprocess.Popen(order, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, **options)


@pytest.mark.skipif(os.name == "nt", reason="Windows has no nohup")
@pytest.mark.parametrize("nohup", [True, False])
def test_a_stream_started_with_nohup_goes_on_when_its_terminal_closes(model, tmp_path, nohup):
    write(tmp_path, "in.jsonl", lines([0.1, 0.2]))
    out = tmp_path / "out.jsonl"
    # What nohup does: the program starts with this signal ignored.
    ignore = (lambda: signal.signal(signal.SIGHUP, signal.SIG_IGN)) if nohup else None
    stream = started(model, tmp_path, preexec_fn=ignore)
    try:
        until(lambda: stream.poll() is not None or (out.exists() and len(out.read_text().splitlines()) == 2))
        stream.send_signal(signal.SIGHUP)
        if not nohup:
            assert stream.wait(PATIENCE) == 0
            return
        with open(tmp_path / "in.jsonl", "ab") as handle:
            handle.write(lines([0.3]).encode() if isinstance(lines([0.3]), str) else lines([0.3]))
        until(lambda: stream.poll() is not None or len(out.read_text().splitlines()) == 3)
        assert stream.poll() is None, stream.stderr.read()
        stream.send_signal(signal.SIGTERM)
        assert stream.wait(PATIENCE) == 0
    finally:
        stream.kill()


@pytest.mark.skipif(os.name == "nt", reason="Windows has no stop signal that a program can answer")
def test_the_stop_signal_keeps_the_record_and_a_second_stream_is_refused(model, tmp_path):
    write(tmp_path, "in.jsonl", lines(np.linspace(-1, 1, 700)))
    first, out = started(model, tmp_path, "--watch", str(tmp_path / "use")), tmp_path / "out.jsonl"
    try:
        until(lambda: first.poll() is not None or (out.exists() and len(out.read_text().splitlines()) >= 700))
        assert first.poll() is None, first.stderr.read()
        second = started(model, tmp_path)
        assert second.wait(PATIENCE) == 8 and "Another stream writes to" in second.stderr.read()
        first.send_signal(signal.SIGTERM)
        assert first.wait(PATIENCE) == 0
    finally:
        first.kill()
    days = [json.loads(p.read_text()) for p in (tmp_path / "use").rglob("*.json") if p.name != "live.json"]
    assert sum(d.get("rows", 0) for d in days) == 700
    assert len(out.read_text().splitlines()) == 700 and not (tmp_path / "out.jsonl.lock").exists()


def test_only_one_program_holds_a_lock(tmp_path):
    from lowcodeml.project import held

    first, second = held(tmp_path / "a.lock", "busy"), held(tmp_path / "a.lock", "busy")
    with first, pytest.raises(PipelineError, match="busy"), second:
        pass
    with held(tmp_path / "a.lock", "busy"):
        pass
    assert not (tmp_path / "a.lock").exists()


def test_a_model_without_its_package_says_what_to_install(monkeypatch):
    monkeypatch.setitem(sys.modules, "xgboost", None)
    with pytest.raises(PipelineError, match="Install the app with its extra gpu") as found:
        core.xgboost()
    assert found.value.code == "usage"


def test_the_dockerfile_installs_what_the_model_needs(model, tmp_path, capsys):
    from lowcodeml.cli import main

    (tmp_path / "model.json").write_text(json.dumps({"model": {"members": [{"model": {"kind": "xgboost"}}]}}))
    assert registry.extra_of(tmp_path) == "gpu"
    place = ["--project", str(model.store.path)]
    assert main(["model", "dockerfile", *place, "--model", "m@1"]) == 0
    assert "[gpu]" not in capsys.readouterr().out


@pytest.mark.skipif(os.name == "nt", reason="Windows ends a program without asking it")
def test_the_workbench_stops_although_a_page_still_asks(tmp_path):
    """A browser that connected in the moment of the stop kept the app running for as long as the page was open."""
    lc.create(tmp_path / "p" / "lab")
    order = [sys.executable, "-m", "lowcodeml.cli", "ui", str(tmp_path / "p"), "--port", "0", "--no-browser"]
    app = subprocess.Popen(order, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        port, token = re.search(r":(\d+)/#token=(\S+)", app.stdout.readline()).groups()
        head = f"POST /api/projects/lab/uploads?name=t.csv HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
        head += f"Authorization: Bearer {token}\r\nContent-Length: 100\r\n\r\na,b\n"
        with socket.create_connection(("127.0.0.1", int(port))) as page:
            page.sendall(head.encode())
            unfinished = tmp_path / "p" / "lab" / ".tmp"
            until(lambda: list(unfinished.glob("upload-*")), "the first bytes of the file")
            app.terminate()
            app.wait(PATIENCE)
    finally:
        app.kill()
        app.communicate()


# ---- after the check against the specification


def test_the_latest_date_of_the_table_is_advised_and_its_step_is_ready(tmp_path):
    rng = np.random.default_rng(0)
    begin = [dt.date(2016, 1, 1) + dt.timedelta(int(d)) for d in rng.integers(0, 1000, 800)]
    end = [s + dt.timedelta(int(d) + 1) for s, d in zip(begin, rng.exponential(480, 800), strict=True)]
    end = [e if e <= dt.date(2019, 1, 1) else None for e in end]
    end[0] = dt.date(2019, 1, 1)
    rows = {"start day": begin, "end": end, "left": ["yes" if e else "no" for e in end]}
    p = lc.create(tmp_path / "p", task="survival")
    p.add(table(tmp_path, "c", rows | {"valid until": [dt.date(2999, 12, 31)] * 800}))
    p.steps("c", [{"op": "derive", "name": "years", "formula": "days_between([start day], end) / 365.25"}])
    with pytest.raises(PipelineError, match="2019-01-01 is the latest date in the table") as found:
        p.survival_curves("c", "years", "left")
    fix = found.value.details[0]
    assert fix["until"] == "2019-01-01" and fix["column"] == "years"
    formula = fix["before"] + fix["until"] + fix["after"]
    assert formula == "days_between(col('start day'), if_missing(end, date(\"2019-01-01\"))) / 365.25"
    p.steps("c", [{"op": "derive", "name": "years", "formula": formula}])
    still = p.survival_curves("c", "years", "left", at=700 / 365.25)["curves"][0]["at"]["share"]
    assert abs(still - np.exp(-700 / 480)) < 0.05


@pytest.mark.parametrize("name", ["patient", "player", "Customer", "subject", "participant", "person"])
def test_people_with_several_rows_are_named_beside_every_test(tmp_path, name):
    rng, p = np.random.default_rng(0), lc.create(tmp_path / "p")
    who = np.repeat(np.arange(40), 5)
    score = np.repeat(rng.normal(size=40), 5) + 0.1 * rng.normal(size=200)
    rows = {name: who, "arm": np.where(who % 2, "a", "b"), "score": score, "other": rng.normal(size=200)}
    p.add(table(tmp_path, "t", rows))
    for found in (
        p.compare_groups("t", "score", "arm"),
        p.relate("t", "score", "other"),
        p.regression("t", "score", ["arm"]),
        p.describe_groups("t", ["score", "other"], "arm", p_values=True),
    ):
        said = {c["check"]: c["detail"] for c in found["checks"]}
        assert f"200 rows have only 40 different values of {name}" in said["repeated rows"]
    calm = p.describe_groups("t", ["score"], "arm")
    assert not any(c["check"] == "repeated rows" for c in calm["checks"])
    p.roles("t", **{name: "group"})
    once = p.describe_groups("t", ["score"], "arm", p_values=True, one_row="first")
    assert not any(c["check"] == "repeated rows" for c in once["checks"])


@pytest.mark.parametrize("known", [1, 0])
def test_a_file_that_is_written_over_while_it_is_followed_loses_no_row(tmp_path, monkeypatch, known):
    """`cp new.jsonl in.jsonl` keeps the file and changes what is in it, while the stream waits for the next line."""
    path = write(tmp_path, "in.jsonl", lines([1]))
    source = stream.FileSource(path, tmp_path / "at.json")
    source.commit(source.poll(10, 0)[-1].next)
    if known:  # a row of the old file that was not read yet
        path.write_text(lines([1, 2]))
    waits = []

    def wait(_seconds):
        waits.append(1)
        if len(waits) == 2:
            path.write_text(lines([11, 12, 13, 14, 15]))

    monkeypatch.setattr(stream.time, "sleep", wait)
    if known:
        assert [json.loads(r.value)["x"] for r in source.poll(10, 5)] == [2]
    with pytest.raises(PipelineError, match="was replaced while it was read"):
        source.poll(10, 5)


@pytest.mark.parametrize(
    ("model", "prep"), [("ridge", {}), ("lightgbm", {}), ("ridge", {"max_categories": 1})]
)
def test_a_new_label_is_counted_where_rare_ones_share_a_place(tmp_path, monkeypatch, model, prep):
    rng = np.random.default_rng(0)
    label = [f"L{i}" for i in np.repeat(np.arange(70), np.r_[[30] * 50, [2] * 20])]
    p = lc.create(tmp_path / "p", task="regression")
    p.add(table(tmp_path, "t", {"kind": label, "y": rng.normal(size=len(label))}))
    p.roles("t", y="target")
    p.split("t", test_size=0)
    run = p.train(model, prep={"categories": "labels", **prep})
    p.register(run, "m")
    fitted = Scorer(p.store.path / "models" / "m" / "0001")
    state = fitted.fitted["prep"][0]
    assert state["other"] and "L69" not in json.dumps(state)
    unseen = Counter()
    rows = [{"kind": k} for k in ("L0", "L69", "brandnew", "brandnew", None)]
    _, notes = fitted.records(rows, unseen_total=unseen)
    assert unseen["kind"] == 2 and any("kind: 2 value(s) never seen" in n for n in notes)
    assert not any("labels are rare" in n for n in run["notes"])
    # Too many to keep: then new ones cannot be told apart, and the run says so.
    monkeypatch.setattr(core, "MOST_RARE", 5)
    assert any("More than 5 labels are rare in kind" in n for n in p.train(model, prep=prep)["notes"])


def test_a_column_without_values_is_no_input(tmp_path):
    rng, p = np.random.default_rng(0), lc.create(tmp_path / "p", task="regression")
    rows = pl.DataFrame({"x": rng.normal(size=200), "y": rng.normal(size=200)})
    rows = rows.with_columns(pl.lit("").alias("note"), pl.lit(None, pl.Float64).alias("size"))
    rows = rows.with_columns(pl.when(pl.int_range(200) == 199).then(pl.lit("5")).alias("late"))
    p.add(table(tmp_path, "t", rows.to_dict()))
    assert data.left_out(p.store, "t") == {"note": "empty", "size": "empty"}
    p.roles("t", y="target")
    p.split("t")
    run = p.train("ridge")
    assert set(run["spec"]["features"]) == {"x", "late"}
    assert "'note' was left out: it has no value in any row." in run["notes"]  # and no advice to use it
    p.register(run, "m")
    assert Scorer(p.store.path / "models" / "m" / "0001").records([{"x": 1.0, "late": 5}])[0]
    p.steps(
        "t",
        [{"op": "fill", "columns": ["note"], "value": "none"}, {"op": "rename", "names": {"size": "width"}}],
    )
    assert data.left_out(p.store, "t") == {"width": "empty"}


def test_a_single_series_that_ends_early_is_named(tmp_path):
    hours = [dt.datetime(2024, 1, 1) + dt.timedelta(hours=i) for i in range(24 * 40)]
    opened = [h for h in hours if 9 <= h.hour <= 17]
    short = [h for h in opened if h < dt.datetime(2024, 2, 9, 11)]
    p = lc.create(tmp_path / "p", task="forecasting")
    rows = {"at": opened + short, "shop": ["a"] * len(opened) + ["b"] * len(short)}
    p.add(table(tmp_path, "t", rows | {"n": [1.0] * len(rows["at"])}))
    p.roles("t", at="time", shop="group", n="target")
    said = p.split("t", every="day", combine="sum", horizon=5)["warnings"]
    assert any(
        "On the last day, 2024-02-09, some series end earlier" in w and "b at 10:00." in w for w in said
    )
    p.steps("t", [{"op": "filter", "formula": 'at < date("2024-02-09")'}])
    said = p.split("t", every="day", combine="sum", horizon=5)["warnings"]
    assert not any("some series end earlier" in w for w in said)


def test_gaps_that_are_zero_already_are_not_advised_again(tmp_path):
    _, split, _ = blanks(tmp_path, gaps="zero")
    assert not any("count gaps as zero" in w for w in split["warnings"])


def test_jumps_that_were_not_learned_are_counted(tmp_path):
    day = [dt.date(2023, 1, 1) + dt.timedelta(i) for i in range(200)]
    rng = np.random.default_rng(0)
    y = 10 + rng.normal(size=200)
    y[120] = 5000
    p = lc.create(tmp_path / "p", task="forecasting")
    p.add(table(tmp_path, "t", {"day": day, "y": y}))
    p.roles("t", day="time", y="target")
    p.split("t", horizon=5)
    assert any("times the usual spread" in n for n in p.train("ridge")["notes"])
