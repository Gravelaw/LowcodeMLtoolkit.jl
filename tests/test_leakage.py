"""Proofs that test rows and validation rows cannot influence a model."""

import json
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import data, registry, store_files, training
from lowcodeml import portable as core
from lowcodeml.portable import PipelineError
from lowcodeml.project import read_json


def split_folder(project):
    return project.store.path / "splits" / project.store.manifest()["active_split"]["id"]


def test_everything_before_the_final_evaluation_works_without_the_test_rows(split):
    store_files.find(split_folder(split) / "test").unlink()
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
    test_ids = set(store_files.read(split_folder(split) / "test")["id"])
    assert not test_ids & set(split.frame("people")["id"])
    assert split.profile("people")["total"] == 320
    assert split.summarize("people", "city")["overall"] == 320


@pytest.mark.parametrize("model", ["logistic", "lightgbm"])
def test_validation_rows_cannot_change_what_a_fold_learns(split, model):
    run = split.train(model)
    spec = run["spec"]
    df = store_files.read(split_folder(split) / "dev")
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

    monkeypatch.setattr(training.store_files, "read", crash)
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


@pytest.fixture
def trial(tmp_path):
    """A reason that is only written down after the outcome: everybody who died did not respond."""
    rng = np.random.default_rng(0)
    responds = rng.random(400) < 0.6
    reason = np.where(~responds & (rng.random(400) < 0.5), "Death", rng.choice(["Completed", "Moved"], 400))
    frame = pl.DataFrame(
        {
            "SUBJID": [f"S{i % 390}" for i in range(400)],
            "visit_id": np.arange(400),
            "dose": rng.normal(size=400) + responds,
            "reason": reason,
            "response": np.where(responds, "yes", "no"),
        }
    )
    frame.write_csv(tmp_path / "trial.csv")
    p = lc.create(tmp_path / "trial", task="classification")
    p.add(tmp_path / "trial.csv")
    p.roles("trial", response="target")
    return p


def test_a_single_value_that_gives_the_answer_away_is_asked_about_once(trial):
    def asked():
        return [w["column"] for w in trial.profile("trial")["warnings"] if w["kind"] == "answer"]

    assert asked() == ["reason"]
    trial.split("trial")
    run = trial.train("logistic")
    assert [s["column"] for s in run["suspects"]] == ["reason"]
    assert '"Death"' in run["suspects"][0]["evidence"]
    data.set_known_before(trial.store, "trial", ["reason"])
    assert asked() == []
    assert "Death" not in json.dumps(trial.store.audit_log())  # the log holds no values of the data


def test_columns_that_name_the_rows_are_left_out_unless_somebody_chooses_them(trial):
    trial.split("trial")
    run = trial.train("logistic")
    assert run["spec"]["features"] == ["dose", "reason"]
    assert any("visit_id" in n for n in run["notes"])
    trial.roles("trial", visit_id="feature")
    assert "visit_id" in trial.train("logistic")["spec"]["features"]


def test_values_summarised_from_the_rows_of_the_target_are_left_out(tmp_path):
    p = lc.create(tmp_path / "shop", task="regression")
    pl.DataFrame({"customer": range(60), "region": ["N", "S"] * 30}).write_csv(tmp_path / "customers.csv")
    pl.DataFrame({"customer": [i % 60 for i in range(300)], "total": range(300)}).write_csv(
        tmp_path / "orders.csv"
    )
    p.add(tmp_path / "customers.csv")
    p.add(tmp_path / "orders.csv")
    recipe = p.combine("customers", "orders", on="customer", save="both")
    assert recipe
    names = list(data.table_types(p.store, "both"))
    goal = next(n for n in names if n.startswith("average"))
    out = data.left_out(p.store, "both", goal)
    assert {c for c, why in out.items() if why == "same rows"} == set(names) - {"customer", "region", goal}


def test_values_from_the_rows_of_the_target_are_left_out_over_more_tables(tmp_path):
    p = lc.create(tmp_path / "shop", task="regression")
    tables = {
        "customers": {"customer": range(60), "region": ["N", "S"] * 30},
        "orders": {"order": range(300), "customer": [i % 60 for i in range(300)], "fee": range(300)},
        "lines": {"line": range(900), "order": [i % 300 for i in range(900)], "sales": range(900)},
    }
    for name, columns in tables.items():
        pl.DataFrame(columns).write_csv(tmp_path / f"{name}.csv")
        p.add(tmp_path / f"{name}.csv")
    links = p.combine("customers", ["orders", "lines"])["recipe"]["links"]
    orders, lines = (next(x for x in links if x["tables"] == [t]) for t in ("orders", "lines"))
    lines = lines | {"measures": {"sales": ["total", "average"]}}
    p.combine("customers", [], links=[orders | {"renew": True}, lines], save="wide")
    names = set(data.table_types(p.store, "wide"))
    assert {"total_sales", "number_of_lines", "number_of_orders"} <= names
    for goal in ("total_sales", "number_of_lines", "average_fee"):
        out = data.left_out(p.store, "wide", goal)
        assert {c for c, why in out.items() if why == "same rows"} == names - {"customer", "region", goal}
    # Orders are one row each here, so what they got from the lines belongs together, and their own fee does not go with it.
    p.combine("orders", ["lines"], links=None, save="per_order")
    out = data.left_out(p.store, "per_order", "average_sales")
    assert [c for c, why in out.items() if why == "same rows"] == ["number_of_lines", "average_line"]


def test_the_answer_known_before_can_be_taken_back_and_is_in_the_log(trial):
    def asked():
        return [w["column"] for w in trial.profile("trial")["warnings"] if w["kind"] == "answer"]

    def logged():
        return [(e["event"], e["columns"]) for e in trial.store.audit_log() if "known before" in e["event"]]

    data.set_known_before(trial.store, "trial", ["reason"])
    data.set_known_before(trial.store, "trial", ["reason"])  # nothing new, so no second line
    assert asked() == []
    assert [w["column"] for w in trial.profile("trial")["answered"]] == ["reason"]
    data.set_known_before(trial.store, "trial", ["reason"], known=False)
    assert asked() == ["reason"]
    data.set_known_before(trial.store, "trial", ["reason"])
    trial.split("trial")
    run = trial.train("logistic")
    assert training.open_suspects(trial.store, run) == []
    # Leaving the column out says that it is not known before, so the run that has it is in doubt again.
    trial.roles("trial", reason="ignore")
    assert data.known_before(trial.store, "trial", "response") == []
    assert [s["out"] for s in training.open_suspects(trial.store, run)] == [True]
    yes, no = "known before the outcome", "no longer known before the outcome"
    assert logged() == [(yes, ["reason"]), (no, ["reason"])] * 2
    assert "Death" not in json.dumps(trial.store.audit_log())


def test_a_model_that_may_know_the_answer_needs_a_reason_to_go_live(trial):
    trial.split("trial")
    trial.train("logistic")
    made = trial.register(1, "trial")
    assert "learned from reason, which may give response away" in made["notes"][0]
    assert "Death" not in json.dumps(made["notes"])
    trial.final_evaluation(1)

    def gate():
        name = "does not know the answer beforehand"
        return next(g for g in registry.gates(trial.store, "trial", 1) if g["gate"] == name)

    assert not gate()["passed"]
    assert gate()["waivable"]
    assert "reason" in gate()["detail"]
    data.set_known_before(trial.store, "trial", ["reason"])
    assert gate()["passed"]
