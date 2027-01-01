"""The command line, mostly its exit codes, because schedulers act on them."""

import json
import os
import subprocess
import sys
from importlib import metadata

import polars as pl
import psutil
import pytest
from conftest import people
from test_visits import trial

import lowcodeml as lc
from lowcodeml.cli import main
from lowcodeml.folds import MEMORY_LIMIT, usable_cores
from lowcodeml.project import Store

SAID = ("--meant-for", "planning", "--not-meant-for", "single people", "--contact", "Ada")  # for the card


@pytest.fixture
def cli(split, monkeypatch, capsys):
    """Run a command in the project folder; returns the exit code and what was printed as JSON."""
    monkeypatch.chdir(split.store.path)
    monkeypatch.setenv("USER", "dana")

    def run(*words: str):
        code = main([*words, "--json"])
        text = capsys.readouterr().out
        return code, json.loads(text) if text else None

    return run


def test_a_whole_project_from_the_command_line(tmp_path, csv, monkeypatch, capsys):
    assert main(["create", str(tmp_path / "p"), "--task", "classification"]) == 0
    monkeypatch.chdir(tmp_path / "p")
    for words in (
        ["add", str(csv), "--name", "t"],
        ["roles", "t", "left=target", "id=id", "branch=ignore", "day=ignore"],
        ["types", "t", "age=number"],
        ["profile", "t"],
        ["split", "t", "--folds", "3"],
        ["train", "logistic", "--grid", "C=0.1,1", "--prep", "numeric_missing=mean"],
        ["train", "baseline"],
        ["runs"],
        ["compare", "1", "2"],
        ["evaluate", "1", "--by", "dana"],
        ["score", "--run", "1", "--in", str(csv), "--out", "exports/out.csv"],
        ["lineage", "exports/out.csv"],
    ):
        assert main(words) == 0, capsys.readouterr().err
    printed = capsys.readouterr().out
    assert "0001  Ithax-ML - Logistic regression" in printed
    assert "better in" in printed


def test_usage_and_data_errors(cli, tmp_path, capsys):
    with pytest.raises(SystemExit) as wrong:
        cli("train", "no-such-model")
    assert wrong.value.code == 2
    assert json.loads(capsys.readouterr().out)["code"] == "usage"
    assert cli("add", "missing.csv")[0] == 3
    (tmp_path / "bad.csv").write_text("id,age,income,city\n1,old,40,Rome\n")
    cli("train", "logistic")
    code, said = cli("score", "--run", "1", "--in", str(tmp_path / "bad.csv"), "--out", "x.csv")
    assert (code, said["code"], said["details"][0]["row"]) == (3, "type_mismatch", 1)


@pytest.mark.parametrize("how_many", [2000])
def test_gate_integrity_and_busy(cli, split, monkeypatch):
    cli("train", "logistic")
    cli("model", "register", "1", "m", *SAID)
    assert cli("model", "check", "m@1")[0] == 4
    promote = ("model", "promote", "m@1", "--by", "dana", "--reason", "test")
    assert cli(*promote)[0] == 4
    assert cli("evaluate", "1")[0] == 0
    assert cli(*promote)[0] == 0
    bundle = split.store.path / "models" / "m" / "0001"
    (bundle / "golden.json").write_text("{}")
    assert cli("model", "verify", "m@1")[0] == 6

    monkeypatch.setattr("lowcodeml.project.file_lock.__wrapped__.__defaults__", (0.2,))
    (split.store.path / ".lock").touch()
    assert cli("roles", "people", "city=ignore")[0] == 8


def test_contract_and_drift(cli, split, csv, tmp_path, capsys):
    main(["contract", "people"])
    (tmp_path / "c.toml").write_text(capsys.readouterr().out)
    assert cli("check", str(csv), "--contract", str(tmp_path / "c.toml"))[0] == 0
    pl.read_csv(csv).drop("city").write_csv(csv)
    assert cli("check", str(csv), "--contract", str(tmp_path / "c.toml"))[0] == 3
    cli("train", "logistic")
    out = ("--in", str(csv), "--out", "never.csv", "--data-contract", str(tmp_path / "c.toml"))
    assert cli("score", "--run", "1", *out)[0] == 3
    assert not (split.store.path / "never.csv").exists()

    cli("model", "register", "1", "m")
    people(2000, 4).with_columns(pl.col("income") * 3).write_csv(tmp_path / "moved.csv")
    assert cli("drift", "--model", "m@1", "--in", str(tmp_path / "moved.csv"))[0] == 5
    people(2000, 4).write_csv(tmp_path / "same.csv")
    assert cli("drift", "--model", "m@1", "--in", str(tmp_path / "same.csv"))[0] == 0


def test_out_of_memory(cli, monkeypatch):
    def full(*_, **__):
        raise MemoryError

    monkeypatch.setattr("lowcodeml.training.train", full)
    assert main(["train", "logistic"]) == 7


def alone(store, *words: str, limit: int) -> subprocess.CompletedProcess:
    """A command as a program of its own, which may use so many MB."""
    return subprocess.run(
        [sys.executable, "-c", "import sys; from lowcodeml.cli import main; sys.exit(main())", *words],
        cwd=store.path,
        env={**os.environ, MEMORY_LIMIT: str(limit << 20)},
        capture_output=True,
        encoding="utf-8",
        timeout=120,
    )


LONG = ("train", "lightgbm", "--grid", "n_estimators=" + ",".join(str(2000 + i) for i in range(100)))


def test_a_run_ends_before_the_memory_is_full(split):
    ended = alone(split.store, *LONG, limit=40)
    assert ended.returncode == 7, ended.stderr
    assert "needed more than the 0.0 GB memory limit" in ended.stderr
    assert ended.stdout == ""
    ended = alone(split.store, *LONG, "--json", limit=40)
    assert (ended.returncode, json.loads(ended.stdout)["code"]) == (7, "memory")
    assert split.runs() == []
    split.train("logistic")  # the project is not left busy


def test_the_memory_of_the_workers_counts(split):
    """The first process stays small. Its workers together need too much, and end with it."""
    if usable_cores() < 2:
        pytest.skip("one core: there are no workers")
    code = (
        "import subprocess, sys\n"
        "from lowcodeml.jobs import limited\n"
        "with limited(lambda why: print(why, flush=True), 7):\n"
        "    worker = subprocess.Popen([sys.executable, '-c', 'x = bytearray(900 << 20); input()'],"
        " stdin=subprocess.PIPE)\n"
        "    print(worker.pid, flush=True)\n"
        "    worker.wait()\n"
        "print('went on')\n"
    )
    limit = {**os.environ, MEMORY_LIMIT: str(800 << 20)}
    ended = subprocess.run(
        [sys.executable, "-c", code], env=limit, capture_output=True, text=True, timeout=60
    )
    pid, why = ended.stdout.splitlines()
    assert (ended.returncode, "0.8 GB memory limit" in why) == (7, True)
    assert not psutil.pid_exists(int(pid)) or psutil.Process(int(pid)).status() == psutil.STATUS_ZOMBIE


def test_a_run_within_the_limit_is_left_alone(split, monkeypatch):
    ended = alone(split.store, "train", "logistic", "--json", limit=8000)
    assert (ended.returncode, json.loads(ended.stdout)["id"]) == (0, "0001"), ended.stderr
    # Called from Python, such as in a notebook, it must never end the process.
    monkeypatch.setenv(MEMORY_LIMIT, "1")
    monkeypatch.chdir(split.store.path)
    assert main(["train", "logistic"]) == 0


def test_stream_from_standard_input(cli, monkeypatch, tmp_path):
    import io
    import sys
    from types import SimpleNamespace

    cli("train", "logistic")
    cli("model", "register", "1", "m")
    line = b'{"id": 1, "age": 40, "income": 50, "city": "Rome"}\n'
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(line + b"oops\n")))
    code, totals = cli("stream", "--model", "m@1", "--out", str(tmp_path / "s.jsonl"))
    assert (code, totals["scored"], totals["rejected"]) == (0, 1, 1)


def test_files_with_title_rows(cli, csv, tmp_path):
    cli("train", "logistic")
    titled = tmp_path / "titled.csv"
    titled.write_text("My report\n" + csv.read_text())
    score = ("score", "--run", "1", "--in", str(titled), "--out", "out.csv")
    assert cli(*score)[0] == 3
    assert cli(*score, "--header-row", "2")[0] == 0


def test_several_files_are_added_in_one_go(tmp_path, monkeypatch, capsys):
    for year in (2023, 2024):
        (tmp_path / f"game_{year}.csv").write_text(f"id,year\n1,{year}\n2,{year}\n")
    (tmp_path / "bad.csv").write_text("id\n")
    files = [str(tmp_path / f"game_{year}.csv") for year in (2023, 2024)]
    assert main(["create", str(tmp_path / "p")]) == 0
    monkeypatch.chdir(tmp_path / "p")
    capsys.readouterr()
    assert main(["add", *files]) == 0
    assert "game_2024: 2 rows, 2 columns" in capsys.readouterr().out
    assert main(["add", files[0], str(tmp_path / "bad.csv"), files[1]]) == 3
    assert "bad.csv: The file has no data rows. Added before it: game_2023." in capsys.readouterr().err
    assert main(["add", *files, "--name", "x"]) == 3
    assert main(["add", files[0], files[0]]) == 3
    assert "both become the table 'game_2023'" in capsys.readouterr().err


def test_a_stream_may_not_write_into_its_input(cli, tmp_path):
    cli("train", "logistic")
    cli("model", "register", "1", "m")
    (tmp_path / "in.jsonl").write_text("half a line")
    same = str(tmp_path / "in.jsonl")
    assert cli("stream", "--model", "m@1", "--in", same, "--out", same, "--once")[0] == 2
    assert (tmp_path / "in.jsonl").read_text() == "half a line"


def test_the_names_from_before_the_app_was_renamed_still_work(monkeypatch, tmp_path):
    commands = {c.name: c.value for c in metadata.distribution("ithax-ml").entry_points}
    assert commands["ithax-ml"] == commands["lowcodeml"]
    keys, model = [], tmp_path / "m.lcml"
    model.write_bytes(b"")
    monkeypatch.setattr("lowcodeml.serve.serve", lambda *a, api_key, **k: keys.append(api_key))
    monkeypatch.delenv("ITHAX_ML_API_KEY", raising=False)
    monkeypatch.setenv("LOWCODEML_API_KEY", "old")
    assert main(["serve", "--model", str(model)]) == 0
    monkeypatch.setenv("ITHAX_ML_API_KEY", "new")
    assert main(["serve", "--model", str(model)]) == 0
    assert keys == ["old", "new"]


def test_scores_of_your_own(cli, split, capsys):
    code, listed = cli("metric", "list")
    assert code == 0 and "mcc" in listed["metrics"] and listed["own"] == {}
    assert cli("train", "logistic")[0] == 0
    code, made = cli("metric", "add", "Cost 5:1", "--missed", "5", "--false-alarm", "1")
    assert code == 0, made
    assert "Cost 5:1" in split.runs()[0]["summary"]  # the run from before has it too
    code, run = cli("train", "logistic", "--metric", "Cost 5:1", "--threshold", "best")
    assert code == 0 and run["threshold_rule"] == "best" and run["spec"]["threshold"] < 0.5
    code, compared = cli("compare", "1", "2", "--metric", "Cost 5:1")
    assert code == 0 and compared["runs"][1]["difference"] < 0  # the chosen threshold costs less
    assert cli("metric", "add", "Off", "--formula", "mean(abs(actual - chance))")[0] == 0
    assert main(["metric", "list"]) == 0
    assert "Cost 5:1" in capsys.readouterr().out
    assert cli("metric", "remove", "Off")[0] == 0
    assert list(cli("metric", "list")[1]["own"]) == ["Cost 5:1"]


def test_python_scores_ask_first(cli, split, capsys):
    (split.store.path / "metrics.py").write_text("def wrong(a, b):\n    return (a != b).mean()\n")
    words = ["metric", "add", "Wrong", "--function", "wrong"]
    assert main(words) != 0
    assert "Read the file" in capsys.readouterr().err
    assert split.metrics() == {}
    assert main(["metric", "code"]) == 0
    assert "def wrong" in capsys.readouterr().out
    assert main([*words, "--allow-code"]) == 0
    assert main(["train", "logistic", "--metric", "Wrong"]) == 0
    assert "Wrong" in split.runs()[0]["summary"]


def test_a_stale_way_back_and_a_question_about_a_column(cli, capsys):
    cli("train", "logistic")
    cli("model", "register", "1", "churn", *SAID)
    go = ("--by", "dana", "--reason", "test")
    main(["model", "promote", "churn@1", *go])
    assert "1 check failed" in (said := capsys.readouterr().err)
    assert 'Add --waive-check "' in said and "--waive for all" in said
    cli("model", "promote", "churn@1", *go, "--waive")
    cli("model", "register", "1", "churn")
    cli("model", "promote", "churn@2", *go, "--waive")
    assert cli("model", "rollback", "churn", *go, "--from", "1")[0] == 8
    assert cli("model", "rollback", "churn", *go, "--from", "2")[1]["production"] == 1
    assert cli("roles", "people", "--known-before", "income")[0] == 0
    assert cli("roles", "people", "--not-known-before", "income")[0] == 0
    log = [e["event"] for e in Store(".").audit_log()]
    assert log[-2:] == ["known before the outcome", "no longer known before the outcome"]


def test_groups_side_by_side(cli, capsys):
    code, found = cli("describe", "people", "age", "city", "--by", "left", "--figures", "both")
    assert code == 0 and [r["name"] for r in found["rows"][:2]] == [
        "age, median (quartiles)",
        "age, mean (SD)",
    ]
    assert cli("describe", "people", "--one-row", "last", "--visit", "day=1")[0] == 2
    assert main(["describe", "people", "age", "--by", "left"]) == 0
    printed = capsys.readouterr().out
    assert "age, median (quartiles)" in printed and "standardized difference" in printed


def test_two_arms_over_several_visits(tmp_path, monkeypatch, capsys):
    trial(effect=1.5).write_parquet(tmp_path / "t.parquet")
    lc.create(tmp_path / "study").add(tmp_path / "t.parquet")
    monkeypatch.chdir(tmp_path / "study")
    words = ["test", "visits", "t", "score", "--patient", "patient", "--arm", "arm", "--visit", "week"]
    assert main([*words, "--baseline", "before", "--main", "8"]) == 0
    printed = capsys.readouterr().out
    assert "At week = 8, score averages" in printed and "(main)" in printed
    assert main([*words, "--main", "9"]) != 0
