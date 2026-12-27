"""The text that keeps a model running on a computer. Whether it survives a restart is tried on real machines."""

import getpass
import shutil
import subprocess
import xml.etree.ElementTree as xml

import pytest

import lowcodeml as lc
from lowcodeml import PipelineError, keep_running
from lowcodeml.cli import build_parser, main

WHO = {"by": "dana", "reason": "test"}
SPACE = "{http://schemas.microsoft.com/windows/2004/02/mit/task}"


@pytest.fixture
def store(split, tmp_path):
    """In a folder with every character that has a meaning in one of the files."""
    split.register(split.train("logistic"), "churn")
    split.promote("churn", 1, waive=True, **WHO)
    odd = tmp_path / "R&D 100% $HOME"
    shutil.copytree(split.store.path, odd)
    return lc.open(odd).store


@pytest.mark.parametrize("job", keep_running.JOBS)
def test_systemd_understands_the_unit(store, job, tmp_path):
    made = keep_running.text_for(store, "churn", job, "systemd", user="root")
    assert "Restart=always" in made["text"] and "enable --now" in made["commands"]
    assert (
        "enable" not in keep_running.text_for(store, "churn", job, "systemd", with_computer=False)["commands"]
    )
    # Nothing stays behind: neither the file nor what systemd knows of it.
    assert made["remove"].splitlines()[1:] == [
        f"sudo rm /etc/systemd/system/{made['file']}",
        "sudo systemctl daemon-reload",
    ]
    if not shutil.which("systemd-analyze"):
        return
    file = tmp_path / made["file"]
    file.write_text(made["text"])
    done = subprocess.run(
        ["systemd-analyze", "verify", str(file)], capture_output=True, text=True, check=False
    )
    assert file.name not in done.stderr, done.stderr
    assert done.returncode == 0, done.stderr


@pytest.mark.parametrize("system", ["task", "winsw"])
def test_the_files_for_windows_hold_the_whole_command(store, system):
    made = keep_running.text_for(store, "churn@1", "stream", system, user="R&D\\dana")
    root = xml.fromstring(made["text"])
    order, folder = (
        (f".//{SPACE}Arguments", f".//{SPACE}WorkingDirectory")
        if system == "task"
        else ("arguments", "workingdirectory")
    )
    words = root.find(order).text
    assert root.find(folder).text == str(store.path)
    assert f'-p "{store.path}" --model churn@1 --in ' in words and words.endswith("--watch")
    assert "events-*.jsonl" in words
    if system == "task":
        assert root.find(f".//{SPACE}UserId").text == "R&D\\dana"
        assert (
            root.find(f".//{SPACE}ExecutionTimeLimit").text == "PT0S"
        )  # otherwise Windows ends it after three days
        assert root.find(f".//{SPACE}BootTrigger") is not None
        assert "/RP *" in made["commands"] and "runs as another user" in made["note"]
        by_hand = keep_running.text_for(store, "churn", system="task", with_computer=False)["text"]
        assert "BootTrigger" not in by_hand


def test_the_command_that_is_printed_can_be_read_and_wrong_settings_are_refused(store, capsys):
    assert (
        main(["model", "autostart", "churn", "-p", str(store.path), "--system", "winsw", "--user", "dana"])
        == 0
    )
    shown = capsys.readouterr().out
    assert "ithax-ml-churn.xml" in shown and "services.msc" in shown and "password stands" in shown
    for job in keep_running.JOBS:
        parts = ["stream", "--in", "a", "--out", "b"] if job == "stream" else ["serve", "--port", "80"]
        assert build_parser().parse_args([*parts, "-p", "x", "--model", "churn", "--watch"]).watch is True
    for wrong in ({"system": "mac"}, {"job": "x"}, {"port": 0}, {"user": "a\nExecStart=evil"}):
        with pytest.raises(PipelineError):
            keep_running.text_for(store, "churn", **wrong)


@pytest.mark.parametrize("on_windows", [True, False])
def test_a_text_for_another_system_says_that_it_has_the_wrong_paths(store, monkeypatch, on_windows):
    monkeypatch.setattr(keep_running, "ON_WINDOWS", on_windows)
    notes = {
        s: keep_running.text_for(store, "churn", system=s, user="dana")["note"] for s in keep_running.SYSTEMS
    }
    wrong = {s for s, note in notes.items() if "does not work on" in note}
    assert wrong == ({"systemd"} if on_windows else {"task", "winsw"})
    assert "inside WSL" in notes["systemd"] if on_windows else "administrator" in notes["task"]


def test_the_windows_task_asks_for_a_password_only_where_it_must(store, monkeypatch):
    def task(**more):
        made = keep_running.text_for(store, "churn", system="task", **more)
        kind = xml.fromstring(made["text"]).find(f".//{SPACE}LogonType").text
        assert (kind == "Password") == ("/RP *" in made["commands"]) == ("A PIN is not" in made["note"])
        return kind

    me = getpass.getuser()
    assert {task(), task(user=f"HOME\\{me.upper()}"), task(job="stream")} == {"S4U"}
    assert task(user="somebody else") == "Password"
    assert task(job="stream", source="//server/share/events-*.jsonl") == "Password"
    monkeypatch.setattr(keep_running, "_on_network", lambda path: path == str(store.path))
    assert task() == "Password"
