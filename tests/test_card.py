"""The card of a model, completed by people, and the way back from a prediction file."""

import json

import pytest

from lowcodeml import card as card_module
from lowcodeml import registry
from lowcodeml.cli import main
from lowcodeml.portable import PipelineError

USES = {"meant_for": "calling customers", "not_meant_for": "prices", "contact": "the churn team"}


def gate(p, version=1):
    return next((g for g in registry.gates(p.store, "churn", version) if g["gate"] == card_module.GATE), None)


def test_an_empty_answer_is_a_failed_check_until_somebody_gives_it(split):
    made = split.register(split.train("logistic"), "churn", meant_for="calling customers")
    failed = gate(split)
    assert not failed["passed"] and failed["waivable"]
    assert failed["detail"] == "No answer in the model card yet: not meant for and whom to ask."
    card = split.model_card("churn@1")
    assert "- Meant for: calling customers" in card["text"] and "- Whom to ask: not said" in card["text"]
    folder = registry.version_folder(split.store, "churn", 1)
    before = (folder / "CARD.md").read_bytes()

    card = split.model_card("churn@1", not_meant_for="prices", contact="the churn\n## team")
    assert gate(split)["passed"]
    assert card["uses"]["contact"] == "the churn ## team"  # on one line, so it cannot look like a heading
    assert card["text"].count("## What it is for") == 1 and "## Known limits" in card["text"]
    assert (folder / "CARD.md").read_bytes() == before and registry.verify(folder)["files"] == len(
        made["files"]
    )
    assert split.store.audit_log()[-1]["answers"] == ["not meant for", "whom to ask"]

    split.register(1, "churn")  # the next version starts with the answers of the last one
    assert split.model_card("churn@2")["uses"] == card["uses"] and gate(split, 2)["passed"]
    assert split.register(1, "churn", contact="")["uses"]["contact"] == ""
    with pytest.raises(PipelineError, match="not_meant_for"):
        split.model_card("churn@1", colour="red")


def test_versions_from_before_the_questions_stay_usable(split):
    split.register(split.train("logistic"), "churn")
    path = registry.version_folder(split.store, "churn", 1) / "manifest.json"
    old = json.loads(path.read_text(encoding="utf-8"))
    del old["uses"]
    path.write_text(json.dumps(old), encoding="utf-8")
    assert gate(split) is None
    assert split.model_card("churn@1")["uses"]["contact"] == ""
    split.model_card("churn@1", **USES)
    assert gate(split)["passed"]


def test_a_prediction_file_leads_back_to_its_run(split, capsys):
    from lowcodeml.actions import run_action

    split.register(split.train("logistic"), "churn", **USES)
    run_action(split.store, "score", {"model": "churn@1", "source": "people", "name": "out.csv"})
    assert [f["file"] for f in run_action(split.store, "prediction_files", {})] == ["out.csv"]
    found = split.lineage("out.csv")
    assert (
        found["run"]["id"] == "0001"
        and "churn@1" in found["sentence"]
        and "400 predictions for people," in found["sentence"]
    )
    kept = run_action(
        split.store, "as_finding", {"tool": "origin_of_predictions", "arguments": {"file": "out.csv"}}
    )
    assert kept["rows"][0]["what"] == "Made on" and kept["request"]["params"] == {"file": "out.csv"}
    json.dumps(kept)
    where = str(split.store.path)
    assert main(["lineage", "-p", where, "out.csv"]) == 0
    assert "made by run 0001" in capsys.readouterr().out
    assert main(["model", "card", "-p", where, "churn@1", "--contact", "Ada"]) == 0
    assert "Whom to ask: Ada" in capsys.readouterr().out
    out = split.store.path / "exports" / "out.csv"
    out.write_text(out.read_text(encoding="utf-8") + "1,1\n", encoding="utf-8")
    with pytest.raises(PipelineError, match="was changed"):
        split.lineage("out.csv")
    with pytest.raises(PipelineError, match="There is no file"):
        split.lineage("gone.csv")
