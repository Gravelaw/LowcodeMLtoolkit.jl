"""A live model learns again, from the rows whose outcome has become known since."""

import shlex
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import polars as pl
import pytest
from test_against import people

import lowcodeml as lc
from lowcodeml import collected, data, store_files, training, watch
from lowcodeml.portable import PipelineError


@pytest.fixture
def shop(tmp_path):
    p = lc.create(tmp_path / "shop", task="classification")
    people(600, 0, 1).with_columns(note=pl.lit("old")).write_csv(tmp_path / "customers.csv")
    p.add(tmp_path / "customers.csv")
    p.roles("customers", id="id", y="target", note="ignore")
    p.split("customers", seed=7)
    p.register(p.train("logistic", params={"C": 0.3}), "churn", meant_for="calls", contact="Ada")
    p.promote("churn", 1, by="Ada", reason="first", waive=True)
    return p


@pytest.fixture
def march(shop, tmp_path):
    """300 rows that the live version answered. For 250 of them somebody told what happened."""
    rows = people(300, 1000, 5)
    rows.drop("y").write_csv(tmp_path / "march.csv")
    shop.add(tmp_path / "march.csv")
    _ask(shop, "march")
    rows.select("id", "y").head(250).write_csv(tmp_path / "told.csv")
    shop.add_outcomes("churn", tmp_path / "told.csv")
    return rows


def _ask(p, table, model="churn"):
    from lowcodeml.actions import run_action

    run_action(
        p.store,
        "score",
        {
            "model": model,
            "source": table,
            "name": f"{table}.csv",
            "live": True,
        },
    )


def test_the_new_version_learns_from_the_old_rows_and_the_new_ones(shop, march, tmp_path):
    before = shop.store.manifest()["tables"]["customers"]
    out = shop.renew("churn", str(tmp_path / "march.csv"), by="Ada")
    assert (out["model"], out["like"], out["added"], out["rows"]) == ("churn@2", "churn@1", 250, 850)
    assert out["left_out"] == {"without a known outcome": 50}
    assert "learned from 250 new rows" in out["words"] and "not in production" in out["words"]

    table = store_files.read(data.view_path(shop.store, out["table"]))
    assert out["table"] == "customers_with_outcomes" and table.height == 850
    new = table.filter(pl.col("id") >= 1000).sort("id")
    assert new["y"].to_list() == (march["y"].head(250) == "yes").to_list()
    assert np.allclose(new["x"], march["x"].head(250)) and new["note"].null_count() == 250

    run, live = training.get_run(shop.store, out["run"]), training.get_run(shop.store, 1)
    assert run["spec"]["params"] == live["spec"]["params"] and run["split"] != live["split"]
    model = shop.models()[0]
    assert model["production"] == 1 and shop.model_card("churn@2")["uses"]["meant_for"] == "calls"
    after = shop.store.manifest()["tables"]["customers"]
    assert {k: v for k, v in after.items() if k != "locked"} == before  # only the new test rows are held back
    assert after["locked"]["from"].keys() == {out["table"]}
    beside = shop.compare_versions("churn@2")
    assert beside["left_out"]["churn@1"] > 0 and beside["rows"] + beside["left_out"]["churn@1"] == 170


def test_rows_are_never_added_twice(shop, march, tmp_path):
    first = shop.renew("churn", str(tmp_path / "march.csv"))
    shop.promote("churn", 2, by="Ada", reason="newer", waive=True)
    with pytest.raises(PipelineError, match="250 that the model has learned from"):
        shop.renew("churn", str(tmp_path / "march.csv"))
    april = pl.concat([people(100, 5000, 6), march.tail(60)])  # these rows say themselves what happened
    april.write_csv(tmp_path / "april.csv")
    again = shop.renew("churn", str(tmp_path / "april.csv"))
    assert again["added"] == 150 and again["rows"] == first["rows"] + 150
    assert again["table"] == "customers_with_outcomes_2" and again["like"] == "churn@2"


def test_values_that_do_not_fit_and_unknown_outcomes_are_counted(shop, tmp_path):
    rows = people(60, 3000, 8).with_columns(pl.col("x").cast(pl.String))
    rows = rows.with_columns(
        x=pl.when(pl.col("id") == 3000).then(pl.lit("many")).otherwise("x"),
        y=pl.when(pl.col("id") == 3001).then(pl.lit("perhaps")).otherwise("y"),
    )
    pl.concat([rows, rows.tail(1)]).write_csv(tmp_path / "odd.csv")
    out = shop.renew("churn", str(tmp_path / "odd.csv"))
    assert out["added"] == 58 and out["left_out"] == {
        "with an outcome the model does not know": 1,
        "without a known outcome": 1,
        "with an id that comes again later": 1,
        "with a value that does not fit its column": 1,
    }


def test_outcomes_known_mostly_for_one_answer_are_named(shop, tmp_path):
    rows = people(300, 1000, 5)
    rows.drop("y").write_csv(tmp_path / "march.csv")
    shop.add(tmp_path / "march.csv")
    _ask(shop, "march")
    said = pl.read_csv(shop.store.path / "exports" / "march.csv")
    [answer] = [c for c in said.columns if said[c].dtype == pl.String]
    yes = said.filter(pl.col(answer) == "yes")["id"]
    rows.filter(pl.col("id").is_in(yes.implode())).select("id", "y").write_csv(tmp_path / "told.csv")
    shop.add_outcomes("churn", tmp_path / "told.csv")
    out = shop.renew("churn", str(tmp_path / "march.csv"))
    assert "known for 100% of the rows where the model said yes" in out["notes"][0]
    assert "for 0% where it said no" in out["notes"][0]


def test_numbers_and_steps_come_back_as_they_were(tmp_path):
    p = lc.create(tmp_path / "homes", task="regression")
    rows = people(300).with_columns(price=pl.col("x") * 3 + pl.col("z")).drop("y")
    rows.write_csv(tmp_path / "homes.csv")
    p.add(tmp_path / "homes.csv")
    p.steps("homes", [{"op": "derive", "name": "both", "formula": "x + z"}])
    p.roles("homes", id="id", price="target")
    p.split("homes")
    p.register(p.train("ridge"), "price")
    fresh = people(50, 900, 4).with_columns(price=pl.col("x") * 3 + pl.col("z")).drop("y")
    fresh.write_csv(tmp_path / "new.csv")
    out = p.renew("price@1", str(tmp_path / "new.csv"), save="all_homes")
    table = store_files.read(data.view_path(p.store, "all_homes"))
    assert out["rows"] == table.height == 350
    assert np.allclose(table.tail(50)["price"], fresh["price"]) and "both" in table.columns


def _with_step(tmp_path, step, split=None, **roles):
    """A live model of a table with a step, and new rows with their outcome."""
    days = pl.Series("stamp", [datetime(2020, 1, 1, 10) + timedelta(days=i) for i in range(900)])
    days = days.dt.strftime("%d/%m/%Y %H:%M:%S")
    p = lc.create(tmp_path / "stamps", task="classification")
    people(600, 0, 1).with_columns(days[:600]).write_csv(tmp_path / "old.csv")
    people(300, 1000, 5).with_columns(days[600:]).write_csv(tmp_path / "new.csv")
    p.add(tmp_path / "old.csv")
    p.steps("old", [step])
    p.roles("old", y="target", **roles)
    p.split("old", split)
    p.register(p.train("logistic"), "churn", meant_for="calls", contact="Ada")
    p.promote("churn", 1, by="Ada", reason="first", waive=True)
    return p


def test_a_model_split_by_a_date_that_a_step_made_learns_again(tmp_path):
    step = {"op": "derive", "name": "at", "formula": 'read_date(stamp, "dd/mm/yyyy hh:mi:ss")'}
    p = _with_step(tmp_path, step, "time", id="id", at="time")
    out = p.renew("churn", tmp_path / "new.csv", by="Ada", actual="y")
    assert (out["added"], out["rows"]) == (300, 900)
    rows = p.frame(out["table"], scope="all")
    assert rows["at"].null_count() == 0 and rows["at"].max() == datetime(2022, 6, 18, 10)
    pl.read_csv(tmp_path / "new.csv").drop("stamp").write_csv(tmp_path / "less.csv")
    with pytest.raises(PipelineError, match="have no column stamp"):
        p.renew("churn", tmp_path / "less.csv", by="Ada", actual="y")


def test_an_id_that_a_step_made_is_refused_in_words(tmp_path):
    step = {"op": "derive", "name": "key", "formula": 'concat("k", text(id))'}
    p = _with_step(tmp_path, step, key="id", id="ignore")
    with pytest.raises(PipelineError, match="key is worked out by a step of the table"):
        p.renew("churn", tmp_path / "new.csv", by="Ada", actual="y", key="id")


def test_what_cannot_be_trained_again_says_why(shop, tmp_path):
    people(30, 2000).drop("y").write_csv(tmp_path / "bare.csv")
    with pytest.raises(PipelineError, match="record of churn holds no outcomes yet"):
        shop.renew("churn", str(tmp_path / "bare.csv"))
    people(30, 2000).drop("x").write_csv(tmp_path / "less.csv")
    with pytest.raises(PipelineError, match="no column x"):
        shop.renew("churn", str(tmp_path / "less.csv"))
    assert collected.known_outcomes(shop.store, "churn").height == 0
    assert list(shop.store.manifest()["tables"]) == ["customers"]


def test_the_lines_of_the_guide_for_every_month_run(shop, tmp_path, monkeypatch, capsys):
    """As a schedule starts them, on Linux and on Windows."""
    from lowcodeml.cli import main

    rows = people(300, 1000, 5)
    rows.drop("y").write_csv(tmp_path / "january.csv")
    rows.select("id", "y").write_csv(tmp_path / "january_outcomes.csv")
    people(300, 1000, 6).drop("y").write_csv(tmp_path / "february.csv")  # the same people, a month later
    shop.register(1, "titanic")
    shop.promote("titanic", 1, by="Ada", reason="first", waive=True)
    guide = (Path(__file__).parents[1] / "docs" / "use" / "watch.md").read_text(encoding="utf-8")
    block = guide.partition("## Every month, by itself")[2].split("```")[1]
    monkeypatch.chdir(tmp_path)
    lines = [shlex.split(line) for line in block.strip().splitlines()]
    on = lambda month, day: datetime(2025, month, day, 12, tzinfo=UTC).timestamp()  # noqa: E731
    monkeypatch.setattr(watch, "clock", lambda: on(1, 30))
    shop.add(tmp_path / "january.csv")
    _ask(shop, "january", "titanic")
    monkeypatch.setattr(watch, "clock", lambda: on(2, 27))
    assert [line[0] for line in lines] == ["ithax-ml"] * 4
    codes = [main(line[1:]) for line in lines]
    assert codes[:3] == [0, 0, 0] and codes[3] in (0, 4)
    said, words = capsys.readouterr()
    assert "300 outcomes matched, 0 belong to no answer." in words
    assert "titanic@2 learned from 300 new rows" in said and "titanic@1" in said.splitlines()[-1]
    assert shop.models()[-1]["production"] == 1
