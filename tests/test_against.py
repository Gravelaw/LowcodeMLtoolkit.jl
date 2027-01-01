"""A new version beside the one in use, on rows that neither of them learned from."""

from datetime import datetime, timedelta

import numpy as np
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import against, data, registry, store_files
from lowcodeml.portable import PipelineError
from lowcodeml.project import ACTOR


def people(rows, start=0, seed=0, slope=1.0):
    rng = np.random.default_rng(seed)
    x, z = rng.normal(size=rows), rng.normal(size=rows)
    y = rng.random(rows) < 1 / (1 + np.exp(-(slope * x + 1.5 * z)))
    ids = np.arange(start, start + rows)
    return pl.DataFrame({"id": ids, "x": x, "z": z, "y": np.where(y, "yes", "no")})


@pytest.fixture
def shop(tmp_path):
    """Version 1 is live and reads one of the two columns. Version 2 learned from another month and reads both."""
    p = lc.create(tmp_path / "shop", task="classification")
    for name, start, seed in (("january", 0, 1), ("february", 1000, 2)):
        people(1000, start, seed).write_csv(tmp_path / f"{name}.csv")
        p.add(tmp_path / f"{name}.csv")
        p.roles(name, id="id", y="target")
    p.split("january")
    p.register(p.train("logistic", features=["x"]), "churn")
    p.promote("churn", 1, by="Ada", reason="first", waive=True)
    p.split("february")
    p.register(p.train("logistic"), "churn")
    return p


def gate(p, version=2):
    return next(
        g for g in registry.gates(p.store, "churn", version) if g["gate"] == "not worse than production"
    )


def test_the_new_version_is_compared_on_its_test_rows_and_the_check_follows(shop):
    assert not gate(shop)["passed"] and "Compare this version with the live one" in gate(shop)["detail"]
    found = shop.compare_versions("churn@2", by="Ada")
    assert found["verdict"] == "better" and found["second"] == "churn@1" and found["rows"] == 200
    assert 0 < found["low"] < found["lead"] < found["high"]
    assert found["left_out"] == {"churn@2": 0, "churn@1": 0}
    assert gate(shop) == gate(shop) | {"passed": True, "detail": found["words"]}
    log = [e for e in shop.store.audit_log() if e["event"] in ("test rows opened", "versions compared")]
    assert [e["event"] for e in log] == ["test rows opened", "versions compared"] and log[-1]["test_rows"]
    back = shop.compare_versions("churn@1", "churn@2")
    assert back["verdict"] in ("worse", "unknown")


def test_test_rows_stay_closed_when_too_few_would_remain(shop, tmp_path):
    people(120, 2000, 3).write_csv(tmp_path / "small.csv")
    shop.add(tmp_path / "small.csv")
    shop.roles("small", id="id", y="target")
    shop.split("small")
    shop.register(shop.train("logistic"), "churn")
    found = shop.compare_versions("churn@3")
    assert found["verdict"] == "unknown" and "Only 24 rows remain" in found["words"]
    assert "test rows opened" not in [e["event"] for e in shop.store.audit_log()]


def test_an_assistant_hears_nothing_about_a_few_people(shop, tmp_path):
    """300 rows that neither version knows, of three patients."""
    march = people(300, 5000, 9).with_columns(patient=pl.format("p{}", pl.col("id") % 3))
    march.write_csv(tmp_path / "march.csv")
    shop.add(tmp_path / "march.csv")
    shop.roles("march", id="id", patient="group", y="target")
    assert shop.compare_versions("churn@2", source="march")["verdict"] == "better"
    who = ACTOR.set("an assistant")
    try:
        found = shop.compare_versions("churn@2", source="march")
        assert shop.compare_versions("churn@2")["verdict"] == "better"
    finally:
        ACTOR.reset(who)
    assert found["verdict"] == "unknown" and "too few people" in found["words"] and "lead" not in found


def test_the_same_model_twice_is_no_different(shop):
    found = shop.compare_versions("churn@2", "churn@2")
    assert (found["lead"], found["low"], found["high"], found["verdict"]) == (0, 0, 0, "same")


def test_rows_that_a_version_learned_from_are_left_out_by_id_or_date(shop, tmp_path):
    seen = pl.concat([people(1000, 0, 1).head(300), people(1000, 1000, 2).head(200), people(500, 5000, 9)])
    seen.write_csv(tmp_path / "march.csv")
    found = shop.compare_versions("churn@2", source=str(tmp_path / "march.csv"))
    parts = {}
    for run, at, n in ((1, 0, 300), (2, 1000, 200)):
        folder = shop.store.path / "splits" / registry.get_run(shop.store, run)["split"]
        for part in ("dev", "test"):
            parts[run, part] = len({*range(at, at + n)} & {*store_files.read(folder / part)["id"].to_list()})
    assert found["left_out"] == {"churn@2": parts[2, "dev"], "churn@1": parts[1, "dev"]}
    # The test rows of both are no longer scored by way of a file, which nobody would see.
    assert found["locked"] == {"churn@2": parts[2, "test"], "churn@1": parts[1, "test"]}
    assert found["rows"] == 500 and found["verdict"] == "better"
    assert f"{parts[2, 'test']} rows are locked test rows of churn@2" in found["words"]
    assert "compare without a table; that is recorded" in found["words"]

    seen.drop("id").write_csv(tmp_path / "nameless.csv")
    unknown = shop.compare_versions("churn@2", source=str(tmp_path / "nameless.csv"))
    assert unknown["verdict"] == "unknown" and "Nobody can tell" in unknown["words"]
    people(20, 9000, 5).write_csv(tmp_path / "few.csv")
    assert (
        "Only 20 rows remain" in shop.compare_versions("churn@2", source=str(tmp_path / "few.csv"))["words"]
    )


def test_a_customer_who_comes_back_with_new_values_is_scored(shop, tmp_path):
    test = store_files.read(data.split_file(shop.store, registry.get_run(shop.store, 2)["split"], "test"))
    test = test.select("id", "x", "z", "y")
    again = test.with_columns(people(test.height, 0, 77).select("x", "z", "y"))
    again.write_csv(tmp_path / "again.csv")
    found = shop.compare_versions("churn@2", source=str(tmp_path / "again.csv"))
    assert found["rows"] == test.height and "locked" not in found
    test.write_csv(tmp_path / "same.csv")
    found = shop.compare_versions("churn@2", source=str(tmp_path / "same.csv"))
    assert found["rows"] == 0 and found["locked"] == {"churn@2": test.height}
    assert found["verdict"] == "unknown" and "Only 0 rows remain" in found["words"]


def test_without_an_id_test_rows_are_known_by_their_date(tmp_path):
    days = pl.datetime_range(
        datetime(2024, 1, 1), datetime(2024, 1, 1) + timedelta(hours=999), "1h", eager=True
    )
    rows = people(1000, 0, 1).drop("id").with_columns(day=days)
    p = lc.create(tmp_path / "p", task="classification")
    rows.write_csv(tmp_path / "t.csv")
    p.add(tmp_path / "t.csv", "t")
    p.roles("t", day="time", y="target")
    split = p.split("t", "time")
    p.register(p.train("logistic", features=["x"]), "churn")
    p.promote("churn", 1, by="Ada", reason="first", waive=True)
    p.register(p.train("logistic"), "churn")
    later = people(300, 0, 5).drop("id").with_columns(day=pl.lit(datetime(2024, 6, 1)))
    pl.concat([rows, later]).write_csv(tmp_path / "all.csv")
    found = p.compare_versions("churn@2", source=str(tmp_path / "all.csv"))
    assert found["rows"] == 300 and found["locked"] == {"churn@2": split["rows"]["test"]}


def test_a_table_of_the_project_keeps_its_test_rows_locked(shop):
    # Both months are known to the versions but for their test rows, and those stay locked.
    found = shop.compare_versions("churn@2", source="february")
    assert found["rows"] == 0 and found["verdict"] == "unknown"


def test_test_rows_that_came_back_as_another_table_stay_locked(shop, tmp_path):
    """They have other numbers there, and those of the split were left out: most test rows were scored."""
    split = registry.get_run(shop.store, 2)["split"]
    test = store_files.read(data.split_file(shop.store, split, "test")).sort("id", descending=True)
    later = people(200, 7000, 4)
    pl.concat([later, test.select(later.columns)], how="vertical_relaxed").write_csv(tmp_path / "back.csv")
    shop.add(tmp_path / "back.csv", "back")
    found = shop.compare_versions("churn@2", source="back")
    assert found["rows"] == 200
    test.select(later.columns).write_csv(tmp_path / "only.csv")
    shop.add(tmp_path / "only.csv", "only")
    with pytest.raises(
        PipelineError, match="Every row of 'only' that says what happened is a locked test row"
    ):
        shop.compare_versions("churn@2", source="only")


def test_versions_of_one_split_are_compared_on_validation_rows(shop):
    shop.register(shop.train("logistic", features=["z"]), "churn")
    shop.promote("churn", 2, by="Ada", reason="second", waive=True)
    worse = gate(shop, 3)
    assert not worse["passed"] and "churn@3 is clearly worse than churn@2" in worse["detail"]
    shop.register(2, "churn")
    assert gate(shop, 4)["passed"]


def test_equal_models_are_seldom_called_better():
    spec = {"task": "regression", "threshold": 0.5, "metrics": {}}
    called = 0
    for seed in range(500):
        rng = np.random.default_rng(seed)
        real = rng.normal(size=400)
        rows = pl.DataFrame({"row": np.arange(400), "real": real})
        said = [real * 0.5 + rng.normal(size=400) for _ in range(2)]
        found = against.difference(
            spec, "rmse", 0.5, rows, np.ones(400, dtype=bool), *said, {"strategy": "random"}
        )
        called += found["verdict"] == "better"
    assert called <= 25


def test_what_cannot_be_compared_says_so(shop, tmp_path):
    with pytest.raises(PipelineError, match="no version"):
        shop.compare_versions("churn@9")
    p = lc.create(tmp_path / "groups", task="analysis")
    p.add(tmp_path / "january.csv")
    p.register(p.find_groups("january", 2), "kinds")
    with pytest.raises(PipelineError, match="no right answer"):
        p.compare_versions("kinds@1", "kinds@1")


def test_every_door_compares(shop, capsys):
    from lowcodeml.actions import run_action
    from lowcodeml.cli import main

    where = str(shop.store.path)
    assert main(["model", "compare", "-p", where, "churn@2", "--by", "Ada"]) == 0
    assert "clearly better than churn@1" in capsys.readouterr().out
    kept = run_action(
        shop.store, "as_finding", {"tool": "compare_versions", "arguments": {"first": "churn@2"}}
    )
    difference = kept["rows"][2]
    assert difference["low"] < difference["score"] < difference["high"] < 0  # log loss is lower
    assert shop.models()[0]["versions"][1]["beside_live"]["verdict"] == "better"


def test_rows_of_one_person_stay_together_without_a_split_by_group(shop, tmp_path):
    """The id says who a row is about, also when nobody asked for a split by person."""
    p = lc.create(tmp_path / "many", task="classification")
    rng = np.random.default_rng(0)
    who = np.repeat(np.arange(200), 5)
    lean = rng.normal(size=200)[who]
    y = np.where(rng.random(1000) < 1 / (1 + np.exp(-lean)), "yes", "no")
    people = pl.DataFrame(
        {"person": who, "x": lean + rng.normal(size=1000), "z": rng.normal(size=1000), "y": y}
    )
    people.write_csv(tmp_path / "many.csv")
    p.add(tmp_path / "many.csv")
    p.roles("many", person="id", y="target")
    p.split("many", "stratified")
    p.register(p.train("logistic", features=["x"]), "m")
    p.promote("m", 1, by="Ada", reason="first", waive=True)
    p.register(p.train("logistic"), "m")
    new = against._version(p.store, "m@2")
    by = {"strategy": "group", "group": "in person", "blank": "apart"}
    assert against._blocks_by(p.store, new, against._test_rows(p.store, new)) == by
    seen, difference = [], against.difference
    against.difference = lambda *a: seen.append(a[-1]) or difference(*a)
    try:
        assert p.compare_versions("m@2")["verdict"] in against.VERDICTS
        against.on_validation(p.store, new, against._version(p.store, "m@1"))
    finally:
        against.difference = difference
    assert seen == [by, by]


def test_the_id_can_have_another_name_in_the_file(shop, tmp_path):
    people(500, 5000, 4).rename({"id": "customer"}).write_csv(tmp_path / "march.csv")
    found = shop.compare_versions("churn@2", source=str(tmp_path / "march.csv"), key="customer")
    assert found["rows"] == 500 and found["verdict"] in ("better", "same")


def test_equal_models_with_several_rows_per_person_are_seldom_called_better():
    spec = {"task": "regression", "threshold": 0.5, "metrics": {}}
    who, called = np.repeat(np.arange(60), 10), 0
    for seed in range(300):
        rng = np.random.default_rng(seed)
        real = rng.normal(size=60)[who]
        rows = pl.DataFrame({"row": np.arange(600), "real": real, "in person": who})
        said = [real * 0.5 + rng.normal(size=60)[who] + rng.normal(size=600) for _ in range(2)]
        how = {"strategy": "group", "group": "in person", "blank": "apart"}
        found = against.difference(spec, "rmse", 0.5, rows, np.ones(600, dtype=bool), *said, how)
        called += found["verdict"] == "better"
    assert called <= 15
