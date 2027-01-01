"""What a script and a person meet on the command line: files that are not there, answers as JSON, results for the
report, and the word that was meant."""

import json
import re
from pathlib import Path

import polars as pl
import pytest
from conftest import people

import lowcodeml as lc
from lowcodeml import cli, report
from lowcodeml.cli import main
from lowcodeml.portable import PipelineError


@pytest.fixture
def demo(tmp_path):
    people(600).write_csv(tmp_path / "people.csv")
    p = lc.create(tmp_path / "demo", task="classification")
    p.add(tmp_path / "people.csv", "people")
    p.roles("people", left="target", id="id", branch="ignore", day="ignore")
    return p


@pytest.fixture
def say(demo, capsys):
    """Run a command in the project. Returns the exit code, the answer and what was said beside it."""

    def run(*words: str, json_: bool = False):
        code = main([*words, "-p", str(demo.store.path), *(["--json"] if json_ else [])])
        out, err = capsys.readouterr()
        return code, json.loads(out) if json_ and out.strip() else out, err

    return run


# ---- files


@pytest.mark.parametrize(
    "words",
    [
        ("steps", "people", "{file}"),
        ("rules", "people", "{file}"),
        ("answer-rules", "--table", "people", "--file", "{file}"),
        ("split", "people", "--events", "{file}"),
        ("near", "people", "--id", "id", "--answers", "{file}"),
    ],
)
def test_a_file_that_is_missing_or_broken_gives_3(say, tmp_path, words):
    code, found, _ = say(*(w.format(file=tmp_path / "none.json") for w in words), json_=True)
    assert code == 3 and "none.json" in found["error"]
    (tmp_path / "broken.json").write_bytes(b"[{\xff")
    code, found, _ = say(*(w.format(file=tmp_path / "broken.json") for w in words), json_=True)
    assert code == 3 and "broken.json" in found["error"]


def test_contracts_that_are_missing_and_a_folder_without_a_name(say, demo, tmp_path, monkeypatch, capsys):
    source = str(tmp_path / "people.csv")
    assert main(["check", source, "--contract", str(tmp_path / "nope")]) == 3
    demo.split("people", folds=2)
    demo.train("logistic")
    out = str(tmp_path / "out.csv")
    code, _, err = say("score", "--run", "1", "--in", source, "--out", out, "--contract", "nope.csv")
    assert code == 3 and "File not found: nope.csv" in err
    monkeypatch.chdir(tmp_path)
    code, _, err = say("add", ".")
    assert code == 3 and "Traceback" not in err


# ---- answers as JSON


def test_every_answer_is_an_object_or_a_list(say, demo, tmp_path):
    demo.split("people", folds=2)
    demo.train("logistic")
    _, made, _ = say("network", "start", "simple", "mine", json_=True)
    assert (made["name"], made["version"], made["unchanged"]) == ("mine", 1, False) and "Saved" in made[
        "said"
    ]
    _, made, _ = say("metric", "score", json_=True)
    assert made["runs"] == []
    _, made, _ = say("explain", "1", "--out", str(tmp_path / "shap.csv"), json_=True)
    assert made["rows"] > 0 and Path(made["path"]).is_file()
    _, made, _ = say("network", "delete", "mine", "--yes", json_=True)
    assert made["deleted"] or made["removed"]
    _, made, _ = say("corrections", "list", json_=True)
    assert made["forecasts"] == []
    code, text, _ = say("network", "start", "simple", "other")
    assert code == 0 and text.startswith("Saved other@1")


def test_no_command_answers_a_script_with_a_sentence():
    """A sentence alone is no answer that a program can use, so it goes out as `Told`, with the facts."""
    text = Path(cli.__file__).read_text("utf-8")
    assert not re.findall(r'^ +return f?"(?:Saved|Wrote|Deleted|Scored|Removed|Added|Models) ', text, re.M)


# ---- words that were meant


def test_a_mistyped_command_names_the_near_one(capsys):
    with pytest.raises(SystemExit) as ended:
        main(["runz"])
    said = capsys.readouterr().err
    assert ended.value.code == 2 and "Did you mean runs?" in said and "choose from" not in said
    with pytest.raises(SystemExit) as ended:
        main(["runz", "--json"])
    found = json.loads(capsys.readouterr().out)
    assert ended.value.code == 2 and found["code"] == "usage" and "runs" in found["error"]


def test_the_help_begins_with_the_table_of_the_guide():
    guide = (Path(__file__).parents[1] / "docs/start/command-line.md").read_text("utf-8")
    there = dict(re.findall(r"^\| ([a-z ]+) \| (`.*`) \|$", guide, re.M))
    assert {k: v.replace("`", "") for k, v in there.items() if k in cli.OFTEN} == cli.OFTEN
    groups = next(a for a in cli.build_parser()._actions if a.dest == "command").choices
    assert {w.split()[0] for names in cli.OFTEN.values() for w in names.split(", ")} <= groups.keys()


# ---- results for the report


@pytest.mark.parametrize(
    "words",
    [
        ("test", "groups", "people", "income", "left"),
        ("test", "columns", "people", "city", "left"),
        ("test", "shares", "people", "left"),
        ("test", "regression", "people", "left", "age", "income"),
        ("test", "trend", "people", "income", "day"),
        ("describe", "people", "age", "income", "--by", "left"),
        ("chart", "people", "--across", "city", "--up", "income"),
        ("importance", "1"),
    ],
)
def test_a_result_goes_into_the_report_and_can_be_asked_again(say, demo, words):
    if words[0] == "importance":
        demo.split("people", folds=2)
        demo.train("logistic")
    code, _, err = say(*words, "--add")
    assert code == 0 and "Added to the report" in err, err
    [kept] = report.findings(demo.store)
    assert kept["title"] and kept["request"]
    asked = kept["request"]
    tool = "chart" if words[0] == "chart" else asked["action"]
    if tool in report.REPORTED:
        assert report.finding_of(demo.store, tool, asked["params"])["text"] == kept["text"]
    assert "already" in say(*words, "--add")[2]


def test_an_empty_report_says_how_to_add(say):
    assert "--add" in say("report")[1]


# ---- scoring


def test_a_table_of_the_project_can_be_scored_by_its_name(say, demo, tmp_path, monkeypatch):
    demo.split("people", folds=2)
    demo.train("logistic")
    out = tmp_path / "out.csv"
    code, _, _ = say("score", "--run", "1", "--in", "people", "--out", str(out))
    assert code == 0 and pl.read_csv(out).height == 600
    code, _, err = say("score", "--run", "1", "--in", "people", "--out", str(out), "--separator", ";")
    assert code == 2 and "is a table of this project" in err
    monkeypatch.chdir(tmp_path)
    people(5, seed=9).write_csv(tmp_path / "people")  # a file of that name comes first
    (tmp_path / "people").rename(tmp_path / "people.tmp")
    assert say("score", "--run", "1", "--in", "nothing", "--out", str(out))[0] == 3


def test_a_run_key_is_about_everything_that_was_asked(demo, tmp_path):
    from lowcodeml.scoring import NOT_ALWAYS

    demo.split("people", folds=2)
    demo.train("logistic")
    source, out = people(50, seed=4), tmp_path / "out.csv"
    source.rename({"income": "Income"}).write_csv(tmp_path / "new.csv")
    asked = {"run_key": "june", "rename": {"Income": "income"}}
    demo.predict(1, tmp_path / "new.csv", out, **asked)
    assert demo.predict(1, tmp_path / "new.csv", out, **asked)["unchanged"]
    kept = out.with_name("out.csv.manifest.json")
    for key in NOT_ALWAYS:  # an earlier request that held more than this one is another request
        if key == "read_as":
            continue
        earlier = json.loads(kept.read_text("utf-8"))
        kept.write_text(json.dumps({**earlier, key: {"x": 1}}), "utf-8")
        assert not demo.predict(1, tmp_path / "new.csv", out, **asked).get("unchanged"), key


def test_python_says_what_the_command_says(demo, tmp_path):
    demo.split("people", folds=2)
    demo.register(demo.train("logistic"), "churn")
    made = demo.predict("churn@1", tmp_path / "people.csv", tmp_path / "a.csv")
    assert made["rows"] == 600 and any("taught the model" in n or "learned" in n for n in made["notes"])
    with pytest.raises(PipelineError):
        demo.predict("churn@7", tmp_path / "people.csv", tmp_path / "b.csv")


def test_training_says_which_table_it_learned_from(say, demo):
    demo.split("people", folds=2)
    assert "learned from: people" in say("train", "logistic")[1]


def test_cleaning_is_said_in_sentences_with_its_steps(say, demo, tmp_path):
    (tmp_path / "messy.csv").write_text("id,city\n" + "".join(f"{i},Oslo\n" for i in range(9)) + "9,OSLO\n")
    demo.add(tmp_path / "messy.csv", "messy")
    text = say("clean", "messy")[1]
    assert "1. city spells the same value in different ways" in text and '[{"kind"' not in text
    step = re.search(r"   step: (.*)", text)[1]
    (tmp_path / "steps.json").write_text(f"[{step}]")
    assert (
        "steps messy FILE --add" in text
        and say("steps", "messy", str(tmp_path / "steps.json"), "--add")[0] == 0
    )
    assert "different ways" not in say("clean", "messy")[1]
