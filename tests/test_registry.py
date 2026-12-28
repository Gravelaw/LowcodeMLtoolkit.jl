"""Versions, gates, rollback, bundles, drift and lineage."""

import json
import re
import zipfile

import numpy as np
import polars as pl
import pytest
from conftest import people

from lowcodeml import PipelineError
from lowcodeml import registry as reg

SAID = {"meant_for": "planning", "not_meant_for": "single people", "contact": "Ada"}  # for the card

WHO = {"by": "dana", "reason": "test"}


@pytest.fixture
def how_many():
    return 2000


@pytest.fixture
def model(split):
    split.register(split.train("logistic"), "churn", **SAID)
    return split


def folder(project, version=1):
    return reg.version_folder(project.store, "churn", version)


def test_promotion_needs_a_final_evaluation(model):
    with pytest.raises(PipelineError, match="final evaluation") as refused:
        model.promote("churn", 1, **WHO)
    assert refused.value.code == "gate"
    model.final_evaluation(1)
    assert model.promote("churn", 1, **WHO)["waived"] == []
    assert model.models()[0]["production"] == 1


def test_a_worse_version_is_stopped_and_can_be_waived_and_rolled_back(model):
    model.final_evaluation(1)
    model.promote("churn", 1, **WHO)
    model.register(model.train("baseline"), "churn")
    failed = {g["gate"] for g in reg.gates(model.store, "churn", 2) if not g["passed"]}
    assert failed == {
        *("final evaluation", "better than the average", "not worse than production"),
        "the answers are not nearly all the same",
    }
    model.promote("churn", 2, waive=True, **WHO)
    assert model.models()[0]["production"] == 2
    assert set(model.store.audit_log()[-1]["waived"]) == failed
    model.rollback("churn", **WHO)
    assert model.models()[0]["production"] == 1


def test_a_version_that_comes_back_still_says_what_was_set_aside(model):
    model.promote("churn", 1, waive=True, **WHO)
    model.register(model.train("baseline"), "churn")
    detail = next(
        g["detail"] for g in reg.gates(model.store, "churn", 2) if g["gate"].startswith("not worse")
    )
    said = r"churn@2 is clearly worse than churn@1: log loss higher by 0\.\d+, between 0\.\d+ and 0\.\d+, on 1,600 rows\."
    assert re.fullmatch(said, detail)
    model.promote("churn", 2, waive=True, **WHO)
    model.rollback("churn", **WHO)
    live = model.models()[0]["live_since"]
    assert (live["event"], live["version"], live["waived"]) == (reg.ROLLED_BACK, 1, ["final evaluation"])


def test_a_changed_file_cannot_be_promoted_even_with_a_waiver(model):
    path = folder(model) / "model.json"
    path.write_text(path.read_text().replace('"intercept": ', '"intercept": 1'))
    with pytest.raises(PipelineError, match=r"model\.json is missing or was changed"):
        model.promote("churn", 1, waive=True, **WHO)


def test_bundle_moves_as_one_file(model, tmp_path):
    out = reg.package(model.store, "churn@1", tmp_path / "churn.lcml")
    bundle = reg.OpenBundle(out)
    row = {"id": 1, "age": 50, "income": 40, "city": "Rome"}
    there = reg.Scorer(folder(model)).records([row])
    assert bundle.scorer.records([row]) == there


def test_a_tampered_or_strange_bundle_is_refused(model, tmp_path):
    out = reg.package(model.store, "churn@1", tmp_path / "churn.lcml")
    with zipfile.ZipFile(out, "a") as archive:
        archive.writestr("../escape.txt", "x")
    with pytest.raises(PipelineError, match="unexpected file"):
        reg.OpenBundle(out)
    assert not (tmp_path / "escape.txt").exists()
    (tmp_path / "text.lcml").write_text("hello")
    with pytest.raises(PipelineError, match="not a model bundle"):
        reg.OpenBundle(tmp_path / "text.lcml")


def test_author_code_in_a_bundle_only_runs_when_allowed(split, tmp_path):
    split.store.path.joinpath("steps.py").write_text(
        f"open({str(tmp_path / 'ran')!r}, 'w').close()\ndef same(df):\n    return df\n"
    )
    split.allow_code()
    split.steps("people", [{"op": "python", "function": "same"}])
    split.split("people")
    split.register(split.train("logistic"), "churn")
    (tmp_path / "ran").unlink()
    with pytest.raises(PipelineError) as refused:
        reg.OpenBundle(folder(split))
    assert refused.value.code == "code"
    assert not (tmp_path / "ran").exists()
    reg.OpenBundle(folder(split), allow_code=True)
    assert (tmp_path / "ran").exists()


def test_known_rows_are_not_real_people(model):
    golden = json.loads((folder(model) / "golden.json").read_text())["rows"]
    real = set(people().select("age", "income", "city").rows())
    assert not real & {(r["age"], r["income"], r["city"]) for r in golden}


def test_drift(model, tmp_path):
    def check(frame: pl.DataFrame) -> dict:
        frame.write_parquet(tmp_path / "new.parquet")
        return model.drift("churn@1", tmp_path / "new.parquet")

    assert check(people(200, 5))["status"] == "too few rows"
    same = check(people(4000, 5))
    assert same["status"] in ("ok", "warning")
    assert same["prediction"]["psi"] < 0.1
    moved = check(people(4000, 5).with_columns(pl.col("income") * 2, city=pl.lit("Paris")))
    status = {c["column"]: c["status"] for c in moved["columns"]}
    assert moved["status"] == "alert"
    assert status["income"] == status["city"] == "alert"
    assert status["age"] != "alert"


def test_psi_matches_its_definition():
    e, a = np.array([0.5, 0.3, 0.2]), np.array([0.4, 0.4, 0.2])
    assert reg._psi(e, a) == pytest.approx(0.1 * np.log(0.5 / 0.4) + 0.1 * np.log(0.4 / 0.3))


def test_lineage_from_predictions_to_source(model, csv, tmp_path):
    from lowcodeml.portable import sha256_file

    model.predict(1, csv, tmp_path / "out.csv")
    found = reg.lineage(model.store, tmp_path / "out.csv")
    assert found["run"]["id"] == "0001"
    assert found["training_data"]["sha256"] == sha256_file(csv)
    assert found["registered"] == [{"model": "churn", "version": 1, "production": False}]
    (tmp_path / "out.csv").write_text("id,left\n1,yes\n")
    with pytest.raises(PipelineError, match="changed after it was written"):
        reg.lineage(model.store, tmp_path / "out.csv")


def test_a_bundle_cannot_lie_about_its_code(model, tmp_path):
    path = folder(model)
    ran = tmp_path / "ran"
    (path / "steps.py").write_text(f"open({str(ran)!r}, 'w').close()\ndef f(df):\n    return df\n")
    with pytest.raises(PipelineError) as unlisted:
        reg.verify(path)
    assert unlisted.value.code == "integrity"
    fitted, manifest = (json.loads((path / n).read_text()) for n in ("model.json", "manifest.json"))
    fitted["spec"]["steps"] = [{"op": "python", "function": "f"}]
    (path / "model.json").write_text(json.dumps(fitted))
    for name in ("model.json", "steps.py"):
        manifest["files"][name] = reg.core.sha256_file(path / name)
    manifest["runs_project_code"] = False
    (path / "manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(PipelineError) as refused:
        reg.OpenBundle(path)
    assert refused.value.code == "code"
    assert not ran.exists()


def test_rolling_back_twice_goes_further_back(model):
    for _ in range(3):
        model.register(1, "churn")
    for version in (1, 2, 3):
        model.promote("churn", version, waive=True, **WHO)
    assert model.rollback("churn", **WHO)["production"] == 2
    assert model.rollback("churn", **WHO)["production"] == 1
    with pytest.raises(PipelineError, match="no earlier"):
        model.rollback("churn", **WHO)
    with pytest.raises(PipelineError, match="never in production"):
        model.rollback("churn", to=4, **WHO)
    assert model.rollback("churn", to=3, **WHO)["production"] == 3


def test_a_model_with_day_first_dates_can_be_registered(project):
    project.store.path.parent.joinpath("d.csv").write_text(
        people().with_columns(pl.col("day").dt.strftime("%d/%m/%Y")).write_csv()
    )
    project.add(project.store.path.parent / "d.csv")
    project.types("d", day="date_dmy")
    project.roles("d", left="target", id="id")
    project.split("d")
    assert project.register(project.train("logistic"), "m")["version"] == 1


def test_lineage_uses_the_recorded_run(split, csv, tmp_path):
    split.train("logistic")
    split.predict(split.train("logistic"), csv, tmp_path / "out.csv")
    sidecar = tmp_path / "out.csv.manifest.json"
    sidecar.write_text(json.dumps({**json.loads(sidecar.read_text()), "run_id": "0002", "model_version": 1}))
    found = reg.lineage(split.store, tmp_path / "out.csv")
    assert (found["run"]["id"], found["model_version"]) == ("0002", 1)


def test_a_decision_about_another_version_changes_nothing(model):
    """Two people look at version 3. The second one must not roll back what the first one just put there."""
    with pytest.raises(PipelineError, match="Nothing is live, not 1"):
        model.promote("churn", 1, waive=True, expected=1, **WHO)
    model.promote("churn", 1, waive=True, expected=0, **WHO)
    assert model.models()[0]["back_to"] is None  # so the workbench offers no way back
    model.register(1, "churn")
    model.promote("churn", 2, waive=True, expected=1, **WHO)
    shown = model.models()[0]
    assert (shown["back_to"], shown["live_since"]["version"], shown["live_since"]["by"]) == (1, 2, "dana")
    assert "change to it by themselves" in model.rollback("churn", expected=2, **WHO)["note"]
    with pytest.raises(PipelineError, match="Production is now version 1, not 2") as refused:
        model.rollback("churn", expected=2, **WHO)
    assert refused.value.code == "changed"
    assert model.models()[0]["production"] == 1
