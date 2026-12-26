"""Two runs side by side: what differs, the scores per fold and the errors in common."""

import numpy as np
import polars as pl
import pytest
from test_forecasting import sales  # noqa: F401
from test_multiclass import games  # noqa: F401
from test_survival import trial  # noqa: F401

import lowcodeml as lc
from lowcodeml import PipelineError
from lowcodeml.cli import main
from lowcodeml.report import finding_of


def differs(found):
    return {s["setting"]: (s["first"], s["second"]) for s in found["settings"] if not s["same"]}


def adds_up(project, found):
    same = found["agreement"]
    counts = [same[k] for k in ("both_right", "both_wrong", "only_first", "only_second")]
    assert sum(counts) == same["rows"]
    assert same["rows"] + same["not_judged"] == project.out_of_fold(found["runs"][0]["id"]).height
    return same


def test_a_changed_fill_rule_for_one_column_is_named(split):
    split.train("logistic")
    split.train("logistic", prep={"columns": {"age": {"numeric_missing": "mean"}}})
    found = split.side_by_side(2, 1)
    assert differs(found) == {"Fill missing numbers with: age": ("average", "middle value (median)")}
    assert found["comparable"] and found["sentence"].startswith("By log loss, run 0002 is ")
    adds_up(split, found)


def test_the_counts_are_those_of_the_stored_answers(split):
    one, two = split.train("logistic", threshold=0.4), split.train("lightgbm", params={"n_estimators": 20})
    found = split.side_by_side(one)  # the best other run stands beside it
    assert [r["id"] for r in found["runs"]] == [one["id"], two["id"]]
    a, b = (split.out_of_fold(r).sort("__row") for r in (one, two))
    right = (a["predicted"] >= 0.4) == (a["actual"] == 1)
    other = (b["predicted"] >= 0.5) == (b["actual"] == 1)
    same = adds_up(split, found)
    assert same["only_first"] == (right & ~other).sum() and same["only_second"] == (~right & other).sum()
    changed = differs(found)
    assert changed["Settings of the model"] == ("Other kind of model",) * 2
    assert changed["Yes from a chance of"] == ("40.0%", "50.0%") and "C" not in changed
    first = found["scores"][0]
    assert first["metric"] == "log_loss" and first["first"]["folds"] == [f["log_loss"] for f in one["folds"]]
    before = {p: p.stat().st_mtime_ns for p in split.store.path.rglob("*") if p.is_file()}
    split.side_by_side(1, 2)
    assert before == {p: p.stat().st_mtime_ns for p in split.store.path.rglob("*") if p.is_file()}


def test_other_rows_show_settings_only(split):
    split.train("logistic")
    split.steps("people", [{"op": "filter", "formula": "income > 5"}])
    split.split("people", folds=4)
    split.train("logistic", features=["age", "income"])
    found = split.side_by_side(1, 2)
    assert not found["comparable"] and found["agreement"] is None and found["scores"] == []
    changed = differs(found)
    assert changed["Steps of the table"] == ("none", "keep rows where income > 5")
    assert changed["Inputs"] == ("with city", "without these") and changed["Folds"] == ("5", "4")
    assert "only their settings" in found["sentence"]
    with pytest.raises(PipelineError, match="No other run was validated on the same rows"):
        split.side_by_side(2)
    with pytest.raises(PipelineError, match="two different runs"):
        split.side_by_side(1, 1)


def test_numbers_are_right_when_they_are_close(tmp_path):
    rng = np.random.default_rng(0)
    x = rng.normal(size=300)
    pl.DataFrame({"x": x, "z": rng.normal(size=300), "y": 3 * x + rng.normal(size=300)}).write_csv(
        tmp_path / "n.csv"
    )
    p = lc.create(tmp_path / "n", task="regression")
    p.add(tmp_path / "n.csv")
    p.roles("n", y="target")
    p.split("n")
    p.train("ridge")
    p.train("ridge", features=["z"], params={"alpha": 5})
    same = adds_up(p, found := p.side_by_side(1, 2))
    assert same["only_first"] > same["only_second"] and same["close"] > 0
    assert differs(found)["alpha"] == ("1", "5") and "clearly better" in found["sentence"]


def test_other_kinds_of_questions(games, sales, trial):  # noqa: F811
    for project, models in (
        (games, ("logistic", "baseline")),
        (sales, ("last_value", "ridge")),
        (trial, ("cox", "baseline")),
    ):
        one, two = (project.train(m) for m in models)
        found = project.side_by_side(one, two)
        adds_up(project, found)
        assert found["scores"] and differs(found)["Model"]


def test_every_door(split, capsys):
    split.train("logistic")
    split.train("logistic", params={"C": 0.01})
    main(["compare", "1", "2", "--detail", "-p", str(split.store.path)])
    said = capsys.readouterr().out
    assert "C: 1 | 0.01" in said and "Right in both" in said
    kept = finding_of(split.store, "compare_runs", {"runs": ["1", "2"], "detail": True})
    assert kept["title"] == "Runs 0001 and 0002 side by side"
    assert [m["title"] for m in kept["more"]] == ["What differs", "Errors in common"]
    with pytest.raises(PipelineError, match="Two runs can stand"):
        finding_of(split.store, "compare_runs", {"runs": ["1", "2", "1"], "detail": True})


def test_survival_runs_for_other_times_get_no_verdict(trial):  # noqa: F811
    one, two = trial.train("cox", at=600), trial.train("cox", at=300)
    found = trial.side_by_side(one, two, metric="brier_by_time")
    assert not found["comparable"] and "one time" in found["sentence"] and found["agreement"] is None
    [line] = [s for s in found["settings"] if s["setting"] == "Chances for the time"]
    assert (line["first"], line["second"], line["same"]) == ("600", "300", False)
    with pytest.raises(PipelineError, match="one time"):
        trial.compare(one, two, metric="auc_by_time")
    found = trial.side_by_side(one, two, metric="concordance")
    assert found["comparable"] and "auc_by_time" not in {s["metric"] for s in found["scores"]}
