"""Proofs that test rows and validation rows cannot influence a model."""

import json
from concurrent.futures import ThreadPoolExecutor

import polars as pl
import pytest

from lowcodeml import portable as core
from lowcodeml import training
from lowcodeml.portable import PipelineError
from lowcodeml.project import read_json


def split_folder(project):
    return project.store.path / "splits" / project.store.manifest()["active_split"]["id"]


def test_everything_before_the_final_evaluation_works_without_the_test_rows(split):
    (split_folder(split) / "test.parquet").unlink()
    first = split.train("logistic")
    second = split.tune("lightgbm", {"num_leaves": [4, 8]}, params={"n_estimators": 10})
    split.compare(first, second)
    split.slices(first, "city")
    split.profile("people")
    split.summarize("people", "city")
    split.register(first, "m")
    with pytest.raises(PipelineError, match="rows of this split were deleted"):
        split.final_evaluation(first)
    assert not (split.store.path / "evaluations.json").exists()  # nobody saw them, so no look is counted


def test_exploring_leaves_the_test_rows_out(split):
    test_ids = set(pl.read_parquet(split_folder(split) / "test.parquet")["id"])
    assert not test_ids & set(split.frame("people")["id"])
    assert split.profile("people")["total"] == 320
    assert split.summarize("people", "city")["overall"] == 320


@pytest.mark.parametrize("model", ["logistic", "lightgbm"])
def test_validation_rows_cannot_change_what_a_fold_learns(split, model):
    run = split.train(model)
    spec = run["spec"]
    df = pl.read_parquet(split_folder(split) / "dev.parquet")
    train, valid = core.fold_masks(df[core.FOLD].to_numpy(), spec["split"])[0]
    outside = pl.Series(valid)
    ruined = df.with_columns(
        pl.when(outside).then(None).otherwise("age").alias("age"),
        pl.when(outside).then(1e9).otherwise("income").alias("income"),
        pl.when(outside).then(pl.lit("Atlantis")).otherwise("city").alias("city"),
        pl.when(outside).then(False).otherwise("left").alias("left"),
    )
    assert core.fit_pipeline(ruined, spec, train) == core.fit_pipeline(df, spec, train)


def test_opening_the_test_rows_is_recorded_first(split, monkeypatch):
    run = split.train("logistic")

    def crash(*_, **__):
        raise RuntimeError("stopped while reading")

    monkeypatch.setattr(training.pl, "read_parquet", crash)
    with pytest.raises(RuntimeError):
        split.final_evaluation(run, by="dana")
    last = split.store.audit_log()[-1]
    assert (last["event"], last["by"], last["run"]) == ("test rows opened", "dana", run["id"])
    assert len(read_json(split.store.path / "evaluations.json")) == 1


def test_a_second_model_on_the_test_rows_is_warned_about(split):
    first, second = split.train("logistic"), split.train("baseline")
    assert "warning" not in split.final_evaluation(first)
    assert split.final_evaluation(first)["repeated"]
    assert "already used 1 time" in split.final_evaluation(second)["warning"]
    assert split.train("baseline")["test_exposed"]


def test_audit_log_shows_later_edits(split):
    path = split.store.path / "audit.jsonl"
    split.final_evaluation(split.train("baseline"))
    assert split.store.audit_intact()
    path.write_text(path.read_text().replace('"test_rows": 80', '"test_rows": 81'))
    assert not split.store.audit_intact()


def test_changing_the_table_makes_the_split_stale(split):
    split.steps("people", [{"op": "derive", "name": "x", "formula": "age * 2"}])
    with pytest.raises(core.PipelineError) as refused:
        split.train("logistic")
    assert refused.value.code == "stale_split"


def test_another_split_of_the_same_file_does_not_reset_the_lock(split):
    split.final_evaluation(split.train("baseline"))
    for change in ({"folds": 4}, {"seed": 7}):
        fresh = split.split("people", **change)
        assert len(fresh["evaluations"]) == 1
        run = split.train("logistic")
        assert run["test_exposed"]
        assert "already used" in split.final_evaluation(run)["warning"]
        split.store.path.joinpath("evaluations.json").write_text(
            json.dumps(read_json(split.store.path / "evaluations.json")[:1])
        )


def test_two_looks_at_the_same_time_are_both_recorded(split):
    runs = [split.train("baseline")["id"] for _ in range(4)]
    with ThreadPoolExecutor(4) as pool:
        numbers = [e["number"] for e in pool.map(split.final_evaluation, runs)]
    assert sorted(numbers) == [1, 2, 3, 4]
    saved = read_json(split.store.path / "evaluations.json")
    assert len(saved) == 4
    assert all("scores" in e for e in saved)


def test_changing_the_code_or_the_target_makes_the_split_stale(project):
    code = project.store.path / "steps.py"
    code.write_text("import polars as pl\ndef f(df):\n    return df.with_columns(pl.col('income') * 2)\n")
    project.allow_code()
    project.steps("people", [{"op": "python", "function": "f"}])
    assert not project.split("people")["stale"]
    code.write_text(code.read_text().replace("* 2", "* -20"))
    project.allow_code()
    with pytest.raises(core.PipelineError) as refused:
        project.train("logistic")
    assert refused.value.code == "stale_split"
    assert not project.split("people")["stale"]
    project.roles("people", left="ignore", city="target")
    assert training.get_split(project.store)["stale"]
