"""Versions, gates, rollback, bundles, drift and lineage."""

import json
import zipfile

import numpy as np
import polars as pl
import pytest
from conftest import people

from lowcodeml import PipelineError
from lowcodeml import registry as reg

WHO = {"by": "dana", "reason": "test"}


@pytest.fixture
def model(split):
    split.register(split.train("logistic"), "churn")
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
    assert failed == {"final evaluation", "better than the average", "not worse than production"}
    model.promote("churn", 2, waive=True, **WHO)
    assert model.models()[0]["production"] == 2
    assert set(model.store.audit_log()[-1]["waived"]) == failed
    model.rollback("churn", **WHO)
    assert model.models()[0]["production"] == 1


def test_a_changed_file_cannot_be_promoted_even_with_a_waiver(model):
    path = folder(model) / "model.json"
    path.write_text(path.read_text().replace('"intercept": ', '"intercept": 1'))
    with pytest.raises(PipelineError, match=r"model\.json is missing or was changed"):
        model.promote("churn", 1, waive=True, **WHO)


def test_bundle_moves_as_one_file(model, tmp_path):
    out = reg.package(folder(model), tmp_path / "churn.lcml")
    bundle = reg.OpenBundle(out)
    row = {"id": 1, "age": 50, "income": 40, "city": "Rome"}
    there = reg.Scorer(folder(model)).records([row])
    assert bundle.scorer.records([row]) == there


def test_a_tampered_or_strange_bundle_is_refused(model, tmp_path):
    out = reg.package(folder(model), tmp_path / "churn.lcml")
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
