"""Rules that answers must meet: read, kept with the table, checked on left-out rows, and asked before production."""

import numpy as np
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import answer_rules
from lowcodeml.cli import main
from lowcodeml.portable import PipelineError


@pytest.fixture
def loans(tmp_path):
    rng = np.random.default_rng(3)
    age, income = rng.integers(10, 80, 600), rng.normal(50, 12, 600)
    chance = np.where(age < 18, 0.0, 1 / (1 + np.exp(-(income - 50) / 4)))
    table = pl.DataFrame(
        {"age": age, "income": income, "loan": np.where(rng.random(600) < chance, "yes", "no")}
    ).with_columns(amount=pl.col("income") * 3 + rng.normal(0, 2, 600))
    table.write_csv(tmp_path / "loans.csv")
    p = lc.create(tmp_path / "projects" / "one", task="classification")
    p.add(tmp_path / "loans.csv", "loans")
    return p


def outcome(p, model="lightgbm", **options):
    p.roles("loans", loan="target", amount="ignore")
    p.split("loans")
    return p.train(model, **options)


CHILD = {"when": "age < 18", "answer": "no", "share": 95}


def test_a_rule_is_checked_on_the_answers_for_left_out_rows(loans):
    run = outcome(loans)
    set_ = loans.answer_rules("loans", [CHILD, {"answer": "yes", "share": 90}])
    assert set_["words"][0] == "At least 95% of the rows where age < 18 get the answer no"
    found = loans.check_answers(run)
    assert [r["state"] for r in found["rules"]] == ["met", "broken"] and found["met"] == 1
    assert found["rules"][1]["rows"] < 600, "the locked test rows are not counted"
    assert all(e["answer"] == "no" for e in found["rules"][1]["examples"])
    tried = loans.check_answers(run, [{"answer": "maybe"}, {"min": 1}, {"when": "age > 900", "answer": "no"}])
    assert [r["state"] for r in tried["rules"]] == ["unknown"] * 3
    assert len(loans.check_answers(run)["rules"]) == 2, "trying others keeps the saved ones"


def test_a_predicted_number_has_limits_and_other_models_do_too(loans, tmp_path):
    p = lc.create(tmp_path / "projects" / "two", task="regression")
    p.add(tmp_path / "loans.csv", "loans")
    p.roles("loans", amount="target", loan="ignore")
    p.split("loans")
    p.answer_rules("loans", [{"min": 0, "share": 99}, {"when": "income > 60", "max": 100}])
    for model in ("lightgbm", "linear", "neural_network"):
        first, second = p.check_answers(p.train(model))["rules"]
        assert first["state"] == "met" and second["state"] == "broken", model
        assert first["rule"] == "At least 99% of all rows get at least 0"
        assert second["examples"][0]["values"]["income"] > 60


@pytest.mark.parametrize(
    "rule",
    [
        {"when": "age < 18"},
        {"answer": "no", "min": 2},
        {"answer": "no", "share": 0},
        {"answer": "no", "when": "nothing < 2"},
        {"answer": "no", "when": "age + 1"},
        {"min": 3, "max": 1},
        {"max": float("nan")},
        {"answer": "no", "level": "stop"},
        "age",
    ],
)
def test_a_rule_that_says_nothing_or_two_things_is_refused(loans, rule):
    with pytest.raises(PipelineError, match="Rule 1: "):
        loans.answer_rules("loans", [rule])
    assert answer_rules.of(loans.store, "loans") == []


def test_production_asks_and_a_new_name_is_followed(loans):
    run = outcome(loans)
    loans.answer_rules("loans", [{"answer": "yes"}])
    loans.register(run, "credit")
    from lowcodeml.registry import gates

    [gate] = [g for g in gates(loans.store, "credit", 1) if g["gate"] == answer_rules.GATE]
    assert not gate["passed"] and gate["waivable"] and "All rows get the answer yes" in gate["detail"]
    loans.answer_rules("loans", [])
    assert answer_rules.GATE not in [g["gate"] for g in gates(loans.store, "credit", 1)]


def test_on_the_command_line(loans, tmp_path, capsys, monkeypatch):
    outcome(loans)
    file = tmp_path / "rules.json"
    file.write_text('[{"when": "age < 18", "answer": "no", "share": 95}]')
    at = ["-p", str(loans.store.path)]
    assert main(["answer-rules", "--table", "loans", "--file", str(file), *at]) == 0
    assert main(["answer-rules", "1", *at]) == 0
    assert "The answers meet the rule." in capsys.readouterr().out
    file.write_text('[{"answer": "yes"}]')
    assert main(["answer-rules", "1", "--file", str(file), *at]) == 3
    assert "BROKEN" in capsys.readouterr().out


def test_a_new_name_of_a_column_is_followed(loans):
    loans.answer_rules("loans", [CHILD])
    loans.rename("loans", {"age": "years"})
    assert answer_rules.of(loans.store, "loans")[0]["when"] == "years < 18"
