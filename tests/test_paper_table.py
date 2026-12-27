"""The table for a paper: every cell is the answer that Explore gives to the question behind it."""

import numpy as np
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import codes, testlog
from lowcodeml.cli import main
from lowcodeml.portable import PipelineError


@pytest.fixture
def trial(tmp_path):
    rng = np.random.default_rng(0)
    arm, stage = rng.integers(0, 3, 600), rng.integers(0, 2, 600)
    age = rng.normal(60, 8, 600).round()
    lasts = rng.weibull(1.2, 600) * 20 * np.exp(0.3 * arm - 0.5 * stage)
    stop, other = rng.uniform(10, 40, 600), rng.exponential(60, 600)
    seen = np.minimum(lasts, stop)
    rows = {
        "arm": np.array(["a", "b", "c"])[arm],
        "stage": np.array(["I", "II"])[stage],
        "age": [None if i % 50 == 0 else a for i, a in enumerate(age.tolist())],
        "months": seen.round(2),
        "worse": np.where(lasts <= stop, "yes", "no"),
        "end": np.where(other < seen, "died", np.where(lasts <= stop, "relapse", "going")),
    }
    pl.DataFrame(rows).write_csv(tmp_path / "patients.csv")
    p = lc.create(tmp_path / "p", task="analysis")
    p.add(tmp_path / "patients.csv")
    return p


def test_each_cell_is_the_answer_on_explore(trial):
    asked = ("patients", "months", "worse")
    r = trial.survival_table(*asked, "arm", moments=[24, 6, 12], adjust=["stage"])
    assert r["moments"] == [6, 12, 24] and len(trial.test_log()) == 1
    for i, moment in enumerate(r["moments"]):
        curves = trial.survival_curves(*asked, group="arm", at=moment)
        for row, curve in zip(r["rows"], curves["curves"], strict=True):
            for key in ("group", "rows", "events", "median", "median_interval"):
                assert row[key] == curve[key]
            assert row["by"][i]["share"] == 1 - curve["at"]["share"]
            assert (row["by"][i]["low"], row["by"][i]["high"]) == (
                1 - curve["at"]["high"],
                1 - curve["at"]["low"],
            )
    assert r["p"] == curves["p"]
    for key, factors in (("ratio", ["arm"]), ("adjusted", ["arm", "stage"])):
        found = trial.survival_factors(*asked, factors, references={"arm": "a"})["terms"]
        assert r["rows"][0][key] is None
        named = {t["term"]: t for t in found}
        for row in r["rows"][1:]:
            term = named[f"arm = {row['group']}"]
            assert row[key]["value"] == pytest.approx(term["hazard_ratio"], rel=1e-9)
            assert row[key]["interval"] == pytest.approx(term["hazard_interval"], rel=1e-9)
    two = trial.survival_table(*asked, "arm", groups=["a", "c"])
    pair = trial.survival_curves(*asked, group="arm", groups=["a", "c"])
    assert two["estimate"] == pytest.approx(pair["estimate"]) and len(two["rows"]) == 2


def test_other_outcomes_blanks_and_refusals(trial):
    asked = {"happened": "relapse", "ended_by": "died", "moments": [12]}
    r = trial.survival_table("patients", "months", "end", "arm", **asked)
    curves = trial.survival_curves("patients", "months", "end", happened="relapse", group="arm", at=12)
    assert [g["by"][0]["share"] for g in r["rows"]] == [
        pytest.approx(c["outcomes"][0]["at"]["share"]) for c in curves["curves"]
    ]
    r = trial.survival_table("patients", "months", "worse", "arm", adjust=["age"])
    assert r["complete"] == 588 and any("588 rows without blanks" in c["detail"] for c in r["checks"])
    assert r["n"]["used"] == 600 and len(r["moments"]) == 1
    with pytest.raises(PipelineError, match="at most 3 moments"):
        trial.survival_table("patients", "months", "worse", "arm", moments=[1, 2, 3, 4])
    with pytest.raises(PipelineError, match="has another part in this table"):
        trial.survival_table("patients", "months", "worse", "arm", adjust=["arm"])


def test_the_code_and_the_command_line(trial, monkeypatch, capsys):
    monkeypatch.chdir(trial.store.path.parent)
    r = trial.survival_table("patients", "months", "worse", "arm", adjust=["stage"], moments=[12])
    exec(compile(r["code"], "code", "exec"), {})
    assert f"{r['rows'][1]['adjusted']['value']}" in capsys.readouterr().out
    line = [
        "survival",
        "patients",
        "months",
        "worse",
        "-p",
        "p",
        "--by",
        "arm",
        "--table",
        "--factors",
        "stage",
        "--moments",
        "12,24",
    ]
    assert main(line) == 0
    said = capsys.readouterr().out
    assert (
        "| Group | Rows | Events |" in said and "By 24 (95% range)" in said and "Adjusted for stage" in said
    )
    assert main(["survival", "patients", "months", "worse", "-p", "p", "--table"]) == 2


def test_codes_have_their_names_and_it_can_be_done_again(tmp_path):
    """Outcomes and groups kept as numbers: the answer says their names, the work is done with the codes."""
    rng = np.random.default_rng(4)
    arm, months = rng.integers(1, 4, 900), rng.exponential(10, 900).round(1) + 0.1
    df = pl.DataFrame({"arm": arm, "months": months, "end": rng.integers(0, 3, 900)})
    df.write_csv(tmp_path / "coded.csv")
    p = lc.create(tmp_path / "p")
    p.add(tmp_path / "coded.csv", "coded")
    asked = ("coded", "months", "end")
    plain = p.survival_table(*asked, "arm", happened="1", ended_by="2", moments=[5])
    names = {
        "arm": {"names": {"1": "dose A", "2": "dose B", "3": "placebo"}, "kind": "labels"},
        "end": {"names": {"0": "open", "1": "relapse", "2": "died"}, "kind": "labels"},
    }
    codes.set_names(p.store, "coded", names)
    named = p.survival_table(*asked, "arm", happened="relapse", ended_by=["died"], moments=[5])
    assert [r["group"] for r in named["rows"]] == ["dose A", "dose B", "placebo"]
    assert named["happened"] == "relapse" and named["reference"] == "dose A"
    for old, new in zip(plain["rows"], named["rows"], strict=True):
        assert {k: v for k, v in old.items() if k != "group"} == {
            k: v for k, v in new.items() if k != "group"
        }
    alone = p.survival_table(
        *asked, "arm", happened="relapse", ended_by=["died"], groups=["placebo", "dose B"]
    )
    assert {r["group"] for r in alone["rows"]} == {"placebo", "dose B"}
    curves = p.survival_curves(*asked, happened="relapse", ended_by="died")
    assert curves["outcomes"] == ["relapse", "died"]
    again = testlog.test_again(p.store, named["number"])
    assert again["rows"] == named["rows"] and again["earlier"]["same"]
    assert (
        len(testlog.entries(p.store)) == 5
    )  # the curves and ratios inside a table are no tests of their own
