"""Cells with several answers, and the parts of dates: what is learned, and that it is the same at every door."""

import calendar
import datetime as dt
import json
from collections import Counter

import numpy as np
import polars as pl
import pytest
from fastapi.testclient import TestClient
from test_trust import project

from lowcodeml import cli
from lowcodeml import portable as core
from lowcodeml.portable import PipelineError
from lowcodeml.scoring import Scorer
from lowcodeml.serve import create_app

ILL = ["asthma", "diabetes", "heart failure", "gout", "flu", "migraine", "anemia", "eczema", "copd", "angina"]
WORTH = np.array([1.6, -1.4, 1.2, -1.0, 0.9, -0.8, 0.7, -0.6, 0.5, -0.4])


def patients(rows=2000, seed=0, between="; "):
    """Each patient has any of ten conditions, in any order. Half of the answer follows from them."""
    rng = np.random.default_rng(seed)
    has = rng.random((rows, len(ILL))) < 0.35
    chance = 1 / (1 + np.exp(-(has @ WORTH - 0.3)))
    cells = [between.join(rng.permutation([n for n, h in zip(ILL, row, strict=True) if h])) for row in has]
    return pl.DataFrame(
        {
            "id": np.arange(rows) + 10_000 * seed,
            "conditions": pl.Series([c or None for c in cells]),
            "luck": rng.normal(size=rows),
            "y": np.where(rng.random(rows) < chance, "yes", "no"),
        }
    )


def flights(rows=2000, seed=0, days=420):
    """Late in the evening and on Fridays, from a start in January on."""
    rng = np.random.default_rng(seed)
    at = [
        dt.datetime(2024, 1, 1) + dt.timedelta(minutes=int(m))
        for m in np.sort(rng.integers(0, days * 1440, rows))
    ]
    late = np.array([(t.hour > 16) * 2.2 + (t.weekday() == 4) * 1.6 + (t.month in (6, 7)) * 1.2 for t in at])
    return pl.DataFrame(
        {
            "id": np.arange(rows),
            "departure": at,
            "luck": rng.normal(size=rows),
            "y": np.where(rng.random(rows) < 1 / (1 + np.exp(1.5 - late)), "yes", "no"),
        }
    )


def start(folder, frame, **options):
    return project(folder, frame, uses={"id": "id"}, **options)


def auc(run):
    return run["summary"]["roc_auc"]["mean"]


# ---- several answers in one cell


@pytest.mark.parametrize("model", ["logistic", "lightgbm", "neural_network"])
def test_answers_of_their_own_tell_what_combinations_hide(tmp_path, model):
    p = start(tmp_path, patients())
    before = p.train(model, prep={"text": "labels"}, features=["conditions", "luck"])
    after = p.train(model, prep={"columns": {"conditions": {"text": "answers"}}})
    assert auc(before) < 0.62 and auc(after) > 0.7
    if model == "logistic":
        terms = {c["term"]: c["coefficient"] for c in after["explanation"]["coefficients"]}
        assert terms["conditions has asthma"] > 0 > terms["conditions has diabetes"]
        assert "conditions has heart failure" in terms  # its two words stay together


def test_the_answers_of_a_cell_equal_a_plain_loop():
    column = patients(10_000, 3)["conditions"]
    s = core._fit_answers(column, {"max_answers": 7}, ";")
    seen = Counter(a for c in column.drop_nulls() for a in set(c.split("; ")))
    order = sorted(seen, key=lambda a: (-seen[a], a))
    assert s["answers"] == order[:7] and s["other"] and s["missing"] and s["rest"] == sorted(order[7:])
    want = [
        [a in (c or "").split("; ") for a in order[:7]]
        + [any(a in order[7:] for a in (c or "").split("; ")), c is None]
        for c in column
    ]
    found, new = core._answer_matrix(column, s)
    assert new == 0 and np.array_equal(found, np.array(want, float))


def test_order_repeats_and_spaces_change_nothing_and_new_answers_are_counted(tmp_path):
    p = start(tmp_path, patients())
    run = p.train("logistic", prep={"columns": {"conditions": {"text": "answers"}}})
    p.register(run, "ill")
    scorer = Scorer(p.store.path / "runs" / run["id"], "ill")
    rows = [
        {"id": 1, "luck": 0.1, "conditions": c}
        for c in ("gout; flu", "flu;gout", " flu ;  gout; flu;", "flu; gout; scurvy", None)
    ]
    said, notes = scorer.records(rows)
    chances = [{k: v for k, v in one.items() if k != "id"} for one in said]
    assert chances[0] == chances[1] == chances[2] == chances[3] != chances[4]
    assert any("conditions: 1 value(s) never seen" in n for n in notes)
    served = TestClient(create_app(p.store.path / "models" / "ill" / "0001")).post(
        "/v1/predict", json={"rows": rows}
    )
    assert served.json()["predictions"] == said


@pytest.mark.parametrize(
    ("cells", "found"),
    [
        (["a; b", "b; c", "c; a", "a"], ";"),
        (["a|b", "b|c", "c|a", "a"], "|"),
        (["a\nb", "b\nc", "c\na", "a"], "\n"),
        (["red, blue", "blue, green", "green, red", "red"], ","),
        (["Oslo, Norway", "Bergen, Norway", "Paris, France", "Lyon, France"], None),
        ([f"word{i}; other{i}" for i in range(200)], None),
        (["a", "b", "c"] * 9 + ["a; b", "b; a"], None),
    ],
)
def test_only_cells_that_clearly_hold_several_answers_are_named(cells, found):
    assert core.find_separator(pl.Series("x", cells * 10)) == found


def test_automatic_never_splits_at_a_comma_and_asking_does():
    for between, splits in (("; ", True), (", ", False)):
        df = patients(400, between=between)
        own = {**core.AUTO_PREP, "categories": "labels", "select": "all", "interactions": 0}
        [state] = core.fit_prep(df, ["conditions"], own, "logistic")
        assert (state["kind"] == "answers") == splits
        [state] = core.fit_prep(df, ["conditions"], {"text": "answers"}, "logistic")
        assert state["kind"] == "answers" and len(state["answers"]) == 10
    with pytest.raises(PipelineError, match="cannot also be replaced by one average"):
        core.check_prep({"columns": {"conditions": {"text": "answers", "categories": "target"}}})


# ---- parts of dates


@pytest.mark.parametrize("model", ["logistic", "lightgbm", "neural_network"])
def test_parts_of_a_date_tell_morning_from_evening(tmp_path, model):
    p = start(tmp_path, flights())
    before, after = p.train(model), p.train(model, prep={"dates": "parts"})
    assert auc(after) > auc(before) + 0.03 and auc(after) > 0.66
    [did] = [c["did"] for c in after["preparation"]["columns"] if c["column"] == "departure"]
    assert did == "its hour, weekday and month, beside the date itself"
    assert not any("decides the scale" in n for n in after["notes"])
    [shown] = after["preparation"]["dates"]
    assert [q["part"] for q in shown["parts"]] == ["hour", "weekday", "month"]
    assert shown["parts"][1]["groups"][0]["group"] == "Mon" and len(shown["parts"][0]["groups"]) == 24


def test_every_part_equals_the_calendar_of_python():
    rng = np.random.default_rng(1)
    at = [
        dt.datetime(1890, 1, 1) + dt.timedelta(seconds=int(s)) for s in rng.integers(0, 8_000_000_000, 10_000)
    ]
    column = pl.Series("d", at)
    assert core._date_part(column, "hour").tolist() == [t.hour for t in at]
    assert core._date_part(column, "weekday").tolist() == [
        calendar.weekday(t.year, t.month, t.day) + 1 for t in at
    ]
    assert core._date_part(column, "month").tolist() == [t.month for t in at]
    state = core.fit_prep(pl.DataFrame({"d": column}), ["d"], {"dates": "parts", "scale": "off"}, "logistic")
    x = core.apply_prep(pl.DataFrame({"d": column}), state)[0]
    turn = np.array([2 * np.pi * t.month / 12 for t in at])
    assert np.allclose(x[:, -2:], np.column_stack([np.sin(turn), np.cos(turn)]))


def test_eight_months_give_no_month_and_validation_dates_teach_nothing():
    df = flights(600, days=240)
    prep = {"dates": "parts"}
    [state] = core.fit_prep(df, ["departure"], prep, "ridge")
    assert [p["part"] for p in state["periods"]] == ["hour", "weekday"]
    mask = np.arange(600) < 400
    moved = df.with_columns(
        departure=pl.when(pl.Series(mask)).then("departure").otherwise(pl.lit(dt.datetime(2050, 5, 5, 5)))
    )
    assert core.fit_prep(df, ["departure"], prep, "ridge", mask) == core.fit_prep(
        moved, ["departure"], prep, "ridge", mask
    )


def test_a_split_by_time_leaves_the_date_itself_out(tmp_path):
    p = project(tmp_path, flights(), uses={"id": "id", "departure": "time"}, how="time")
    assert [s["column"] for s in p.suggest_prep()] == ["departure"]
    run = p.train("logistic", prep={"columns": {"departure": {"dates": "parts"}}})
    [did] = [c["did"] for c in run["preparation"]["columns"] if c["column"] == "departure"]
    assert did.endswith("without the date itself, because the split is by time")
    assert "departure" not in {c["term"] for c in run["explanation"]["coefficients"]}
    assert auc(run) > 0.6


def test_blank_and_far_dates_are_told_and_the_format_is_new(tmp_path):
    p = start(tmp_path, flights())
    run = p.train("logistic", prep={"dates": "parts"})
    folder = p.store.path / "runs" / run["id"]
    model = json.loads((folder / "model.json").read_text())
    assert model["format"] == core.CORRECTED  # an app that does not know these parts refuses the model
    scorer = Scorer(folder, "late")
    _, notes = scorer.records([{"id": 1, "luck": 0, "departure": d} for d in ("2031-01-01T10:00:00", None)])
    assert any("1 date(s) lie outside" in n for n in notes) and any("never blank" in n for n in notes)
    plain = p.train("logistic")
    model = json.loads((p.store.path / "runs" / plain["id"] / "model.json").read_text())
    assert model["format"] == core.FORMAT and "dates" not in model["spec"]["prep"]


def test_both_are_asked_about(tmp_path, capsys):
    df = patients().with_columns(departure=flights()["departure"])
    p = start(tmp_path, df)
    found = {s["column"]: s["prep"] for s in p.suggest_prep()}
    assert found == {"conditions": {"text": "answers"}, "departure": {"dates": "parts"}}
    assert cli.main(["prepare", "logistic", "--project", str(p.store.path)]) == 0
    assert "--prep 'conditions:text=answers'" in capsys.readouterr().out
    seen = p.preview_prep("logistic", "auto")
    assert not seen["suggested"] and seen["answers"][0]["count"] == 10
    run = p.tune("logistic", {"prep.dates": ["number", "parts"]}, prep="auto")
    assert any("one column per answer" in n for n in run["notes"])
    assert {t["prep"]["dates"] for t in run["trials"]} == {"number", "parts"}
    row = p.explain_row(run, row=2)
    assert {"conditions", "departure"} <= {c["feature"] for c in row["contributions"]}
    p.partial_dependence(run, "departure")
    p.partial_dependence(run, "conditions")
