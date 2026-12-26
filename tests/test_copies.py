"""Columns that say the same: which are found, which are not, and that new rows do without them."""

import json

import numpy as np
import polars as pl
import pytest
from test_trust import project

from lowcodeml import portable as core
from lowcodeml import registry
from lowcodeml.portable import PipelineError
from lowcodeml.scoring import Scorer


def shops(rows=3000, seed=0):
    rng = np.random.default_rng(seed)
    land = rng.integers(0, 30, rows)
    city = land * 4 + rng.integers(0, 4, rows)
    luck = rng.normal(size=rows)
    return pl.DataFrame(
        {
            "code": pl.Series([None if hide else f"C{i * 7 % 30}" for i, hide in zip(land, rng.random(rows) < 0.1, strict=True)]),
            "country": [f"land {i}" for i in land],
            "city": [f"town {i}" for i in city],
            "metres": luck,
            "feet": luck * 3.28 + 1,
            "name": [f"n{i}" for i in range(rows)],
            "other name": [f"m{i}" for i in range(rows)],
            "alarm": np.where(rng.random(rows) < 0.01, "yes", "no"),
            "fault": np.where(rng.random(rows) < 0.01, "yes", "no"),
            "y": land % 5 + luck + rng.normal(size=rows),
        }
    )  # fmt: skip


def dropped(frame, model="lightgbm", **prep):
    state = core.fit_prep(frame, [c for c in frame.columns if c != "y"], prep, model)
    return {s["name"]: s for s in state if s["kind"] == "dropped"}


@pytest.mark.parametrize("model", ["lightgbm", "logistic", "custom_network"])
def test_a_country_and_its_code_are_found_and_a_city_is_not(model):
    frame = shops()
    found = dropped(frame, model, copies="drop")
    assert {n: s["twin"] for n, s in found.items()} == {"code": "country", "feet": "metres"}
    assert found["code"]["why"] == "says the same as country in 100% of the rows"
    # The other way round, and without blanks the first one stays.
    assert dropped(frame.select(reversed(frame.columns)), model, copies="drop").keys() == {"code", "metres"}
    full = frame.drop_nulls("code")
    assert dropped(full, model, copies="drop").keys() == {"country", "feet"}
    assert not dropped(frame, model)


def test_how_alike_can_be_set():
    rng = np.random.default_rng(1)
    frame = shops().select("country", "y")
    typo = rng.random(frame.height) < 0.07
    frame = frame.with_columns(
        written=pl.when(pl.Series(typo))
        .then(pl.lit("land 3"))
        .otherwise(pl.col("country").str.to_uppercase())
    )
    assert not dropped(frame, copies="drop")
    found = dropped(frame, copies="drop", alike=0.9)
    assert 0.92 < found["written"]["alike"] < 0.95
    for wrong in (0.5, 1.2, "much"):
        with pytest.raises(PipelineError, match=r"a share from 0\.8 to 1"):
            core.check_prep({"alike": wrong})
    with pytest.raises(PipelineError, match="Unknown preparation setting"):
        core.check_prep({"columns": {"country": {"copies": "drop"}}})


def test_a_mostly_blank_column_is_no_copy():
    rng = np.random.default_rng(2)
    frame = shops().select("country", "y").with_columns(hint=pl.col("country") + "x")
    frame = frame.with_columns(hint=pl.when(pl.Series(rng.random(frame.height) < 0.4)).then("hint"))
    assert not dropped(frame, copies="drop")  # that it is blank may say something


def test_the_usual_setting_is_not_stored():
    assert core.check_prep({"copies": "keep", "alike": 0.98}) == core.check_prep({})


@pytest.mark.parametrize("model", ["ridge", "stack"])
def test_new_rows_do_not_need_the_column_that_was_left_out(tmp_path, model):
    frame = shops(900).drop("name", "other name")
    p = project(tmp_path, frame, "regression")
    params = {"models": ["ridge", "lightgbm"]} if model == "stack" else None
    run = p.train(model, params=params, prep={"copies": "drop"})
    assert run["spec"]["unread"] == ["code", "feet"]
    assert any("code says the same as country in 100% of the rows" in n for n in run["notes"])
    p.register(run, "sales")
    version = registry.resolve(p.store, "sales@1")
    needed = json.loads((version / "manifest.json").read_text())["inputs"]
    assert not {"code", "feet"} & set(needed)
    new = shops(400, 1).drop("name", "other name", "y")
    whole = new.with_columns(code=pl.lit("no such code"), feet=pl.lit("not a number"))
    said = []
    for name, rows in (("bare", new.drop("code", "feet")), ("whole", whole)):
        rows.write_csv(tmp_path / f"{name}.csv")
        p.predict(run, tmp_path / f"{name}.csv", tmp_path / "said.csv", reasons=2)
        said.append(pl.read_csv(tmp_path / "said.csv"))
        assert p.drift("sales@1", tmp_path / f"{name}.csv", min_rows=300)["status"] in ("ok", "warn")
    assert said[0].equals(said[1])
    scorer = Scorer(version, "sales@1")
    assert len(scorer.records(new.drop("code", "feet").head(3).to_dicts())[0]) == 3


def test_a_step_that_makes_a_copy_is_not_needed_either(tmp_path):
    frame = shops(900).select("country", "metres", "feet", "y")
    p = project(tmp_path, frame, "regression")
    p.steps("t", [{"op": "derive", "name": "yards", "formula": "feet / 3"}])
    p.split("t", folds=3)
    run = p.train("ridge", prep={"copies": "drop"})
    assert run["spec"]["unread"] == ["feet"]
    with pytest.raises(PipelineError, match="metres"):
        frame.drop("metres", "y").write_csv(tmp_path / "less.csv")
        p.predict(run, tmp_path / "less.csv", tmp_path / "said.csv")
