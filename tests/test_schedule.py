"""Pipelines at night: the text for each system, the message about trouble, and the answers at the end."""

from __future__ import annotations

import configparser
import json
import os
import re
import shlex
import shutil
import subprocess
import sys

import polars as pl
import pytest
from standin import StandIn
from test_swap import params_of

import lowcodeml as lc
from lowcodeml import connections, data, networks, passwords, pipelines, registry, remote, report, schedule
from lowcodeml.cli import main
from lowcodeml.portable import PipelineError

NAME = 'it\'s 100% "daily" $HOME'


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.setenv("ITHAX_ML_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ITHAX_ML_PASSWORD_FILE_SHOP", str(tmp_path / "pw"))
    (tmp_path / "pw").write_text("pw")
    (tmp_path / "pw").chmod(0o600)
    made = StandIn("pw")
    connections.save(made.connection())
    yield made
    remote.close_all()
    made.close()


@pytest.fixture
def project(server, tmp_path):
    made = lc.create(tmp_path / "my project", task="regression")
    made.add("shop:shop.orders", "orders", columns=["id", "day", "amount", "state"])
    return made


def command_of(project):
    return [
        *schedule._program(),
        "refresh",
        NAME,
        "--project",
        str(project.store.path.resolve()),
        "--scheduled",
    ]


@pytest.fixture
def named(project, monkeypatch):
    monkeypatch.setattr(
        "lowcodeml.pipelines.check_name", lambda name, _: name
    )  # names are tamer than this today
    pipelines.save(project.store, NAME, "orders")
    return project


def test_cron_starts_the_very_same_command(named, tmp_path):
    found = schedule.plan(named.store, NAME, "06:05", "cron")
    line = found["text"].strip()
    assert line.startswith("5 6 * * * ") and "\n" not in line
    # What cron does with it: a percent sign needs its backslash, and the shell reads the rest.
    said = re.sub(r"\\%", "%", line.split(" ", 5)[5])
    assert re.search(r"(?<!\\)%", line) is None
    words = shlex.split(said, comments=True)
    given, words = (
        [w for w in words if w.startswith("ITHAX_ML")],
        [w for w in words if not w.startswith("ITHAX_ML")],
    )
    assert words == command_of(named)
    assert f"ITHAX_ML_PASSWORD_FILE_SHOP={tmp_path / 'pw'}" in given
    assert "not made up for" in found["needs"][0]


def test_systemd_reads_the_units(named, tmp_path):
    found = schedule.plan(named.store, NAME, "06:05", "systemd")
    files = dict(
        re.findall(r"/([\w.-]+\.(?:service|timer)) <<'ITHAX_ML_END'\n(.*?)ITHAX_ML_END", found["text"], re.S)
    )
    service, timer = (next(v for k, v in files.items() if k.endswith(e)) for e in (".service", ".timer"))
    units = configparser.RawConfigParser(strict=False)
    units.read_string(timer)
    assert units["Timer"] == {"oncalendar": "*-*-* 06:05:00", "persistent": "true"}
    words = shlex.split(re.search("ExecStart=(.*)", service)[1])
    assert [w.replace("%%", "%").replace("$$", "$") for w in words] == command_of(named)
    if shutil.which("systemd-analyze"):
        for file, text in files.items():
            (tmp_path / file).write_text(text)
        checked = subprocess.run(
            ["systemd-analyze", "verify", "--user", *(str(tmp_path / f) for f in files)],
            capture_output=True, text=True, env={**os.environ, "XDG_RUNTIME_DIR": str(tmp_path)},
        )  # fmt: skip
        assert not [e for e in checked.stderr.splitlines() if found["task"] in e], checked.stderr


def test_windows_gets_a_task_that_makes_up_for_a_missed_run(named):
    found = schedule.plan(named.store, NAME, "06:05", "windows")
    text = found["text"]
    for part in (
        "-StartWhenAvailable",
        "-AllowStartIfOnBatteries",
        "-DontStopIfGoingOnBatteries",
        "-Daily -At 06:05",
    ):
        assert part in text
    given = re.search(r"-Argument '((?:[^']|'')*)'\n", text)[1].replace("''", "'")
    start = subprocess.list2cmdline(command_of(named)[1:])
    assert given.startswith(start + " --with ")
    # Nothing is set for the whole account, which would stay when the task goes.
    assert "ITHAX_ML_PASSWORD_FILE_SHOP=" in given and "SetEnvironmentVariable" not in text
    assert "signed in at 06:05" in found["needs"][0]


@pytest.mark.skipif(not (shutil.which("pwsh") or shutil.which("powershell")), reason="needs PowerShell")
def test_powershell_can_read_the_text(named):
    text = schedule.plan(named.store, NAME, "06:05", "windows")["text"]
    code = "$e = $null; [void][Management.Automation.Language.Parser]::ParseInput([Console]::In.ReadToEnd(), [ref]$null, [ref]$e); $e.Count"
    shell = shutil.which("pwsh") or "powershell"
    done = subprocess.run([shell, "-NoProfile", "-Command", code], input=text, capture_output=True, text=True)
    assert done.stdout.strip() == "0", done.stdout


def test_a_schedule_says_what_it_needs(project, monkeypatch):
    pipelines.save(project.store, "daily", "orders")
    assert not any("password" in n for n in schedule.plan(project.store, "daily", system="cron")["needs"])
    monkeypatch.delenv("ITHAX_ML_PASSWORD_FILE_SHOP")
    needs = schedule.plan(project.store, "daily", "02:30", "cron")["needs"]
    assert any("ITHAX_ML_PASSWORD_FILE_SHOP" in n for n in needs) and any(
        "02:00 and 03:00" in n for n in needs
    )
    for wrong in ("6", "25:00", "06:00; rm"):
        with pytest.raises(PipelineError, match="hours and minutes"):
            schedule.plan(project.store, "daily", wrong)


def test_nothing_is_created_without_a_yes(project, monkeypatch, capsys):
    pipelines.save(project.store, "daily", "orders")
    made = []
    monkeypatch.setattr(schedule, "create", made.append)
    where = ["-p", str(project.store.path)]
    assert main(["pipeline", "schedule", "daily", "--create", *where]) == 2  # no terminal, so nobody said yes
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(sys.stdin, "readline", lambda: "\n", raising=False)
    assert main(["pipeline", "schedule", "daily", "--create", *where]) == 0 and not made
    monkeypatch.setattr(sys.stdin, "readline", lambda: "y\n", raising=False)
    assert main(["pipeline", "schedule", "daily", "--at", "07:15", "--create", *where]) == 0
    assert made[0]["at"] == "07:15" and "Hand this to the system" in capsys.readouterr().err


@pytest.mark.skipif(os.name == "nt", reason="cron is not on Windows")
def test_the_other_lines_of_cron_stay(project, tmp_path, monkeypatch):
    """With a stand-in for crontab that keeps its table in a file."""
    table, tool = tmp_path / "table", tmp_path / "bin" / "crontab"
    tool.parent.mkdir()
    tool.write_text(
        f'#!/bin/sh\nif [ "$1" = -l ]; then cat "{table}"; else cat > "{table}.new"; mv "{table}.new" "{table}"; fi\n'
    )
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tool.parent}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(schedule, "this_system", lambda: "cron")
    table.write_text("0 1 * * * mine")  # without an end of line
    pipelines.save(project.store, "daily", "orders")
    found = schedule.plan(project.store, "daily", "06:00")
    schedule.create(found)
    schedule.create(schedule.plan(project.store, "daily", "07:00"))
    standing = schedule.standing(project.store, "daily")
    assert (standing["exists"], standing["at"], standing["system"]) == (True, "07:00", "cron")
    lines = table.read_text().splitlines()
    assert lines[0] == "0 1 * * * mine" and len(lines) == 2 and lines[1].startswith("0 7 ")
    # The line works as it stands, in the bare surroundings that cron gives.
    line = lines[1].split(" ", 5)[5].replace("\\%", "%")
    done = subprocess.run(
        ["/bin/sh", "-c", line], env={"PATH": "/usr/bin:/bin"}, capture_output=True, text=True
    )
    assert done.returncode == 0, done.stderr
    assert pipelines.history(project.store, "daily")[0]["who"] == "schedule"
    assert schedule.standing(project.store, "daily")["last"]["result"] == "nothing new"
    schedule.remove(found)
    assert table.read_text() == "0 1 * * * mine\n"
    assert schedule.standing(project.store, "daily")["exists"] is False


@pytest.mark.skipif(os.name == "nt", reason="systemd is not on Windows")
def test_a_timer_of_systemd_is_found_while_it_is_on(project, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(schedule.shutil, "which", lambda name: f"/bin/{name}")
    pipelines.save(project.store, "daily", "orders")
    found = schedule.plan(project.store, "daily", "07:15", "systemd")
    text = found["text"].partition("systemctl")[0]  # what writes the two files
    subprocess.run(["sh", "-e", "-c", text], check=True)
    assert schedule.standing(project.store, "daily")["exists"] is False, "written, but not switched on"
    units = tmp_path / "config" / "systemd" / "user"
    (units / "timers.target.wants").mkdir()
    (units / "timers.target.wants" / f"{found['task']}.timer").symlink_to(units / f"{found['task']}.timer")
    standing = schedule.standing(project.store, "daily")
    assert (standing["exists"], standing["at"], standing["last"]) == (True, "07:15", None)
    assert schedule.in_words(standing) == "This computer runs it every day at 07:15, by Linux with systemd."
    off = f"systemctl() {{ rm -f '{units}/timers.target.wants/{found['task']}.timer'; }}\n{found['off']}"
    subprocess.run(["sh", "-e", "-c", off], check=True)
    assert not [f for f in units.rglob("*") if f.is_file() or f.is_symlink()]


def test_a_task_brings_the_places_of_passwords_with_it(project, monkeypatch, capsys):
    """As the Windows Task Scheduler starts it: without the variables of the person who made the schedule."""
    pipelines.save(project.store, "daily", "orders")
    places = schedule._password_files(project.store, "daily")
    assert {*places} == {"ITHAX_ML_HOME", "ITHAX_ML_PASSWORD_FILE_SHOP"}
    command = ["refresh", "daily", "-p", str(project.store.path), "--scheduled"]
    clean = {k: v for k, v in os.environ.items() if k not in places}
    given = [part for k, v in places.items() for part in ("--with", f"{k}={v}")]
    for more, works in (([], False), (given, True)):
        done = subprocess.run(
            [*schedule._program(), *command, *more], env=clean, capture_output=True, text=True
        )
        assert (done.returncode == 0) is works, done.stderr
    for wrong in ("ITHAX_ML_PASSWORD_SHOP=secret", "PATH=/tmp", "ITHAX_ML_HOME"):
        with pytest.raises(SystemExit):
            main([*command, "--with", wrong])


def test_a_task_of_windows_is_found_while_it_is_on(monkeypatch):
    """With what schtasks prints. The real one is only on Windows."""
    text = (
        "<Task><Triggers><CalendarTrigger><StartBoundary>2026-12-26T07:15:00+01:00</StartBoundary></CalendarTrigger>"
        "</Triggers><Settings><Enabled>{}</Enabled></Settings></Task>"
    )
    for said, at in ((text.format("true"), "07:15"), (text.format("false"), None), (None, None)):
        monkeypatch.setattr(schedule, "_ask", lambda command, said=said: said)
        assert schedule._on_windows("ithax-ml-1") == at


def test_a_computer_that_can_not_say_is_not_a_no(project, monkeypatch):
    def nobody(command):
        raise FileNotFoundError(command[0])

    monkeypatch.setattr(schedule, "_ask", nobody)
    monkeypatch.setattr(schedule.shutil, "which", lambda name: None)
    pipelines.save(project.store, "daily", "orders")
    found = schedule.standing(project.store, "daily")
    assert found["exists"] is None and "could not say" in schedule.in_words(found)


# ---- messages


def test_seven_failed_nights_give_one_message_and_one_when_all_is_well(project, server, tmp_path, capsys):
    pipelines.save(project.store, "daily", "orders", expected="1 day")
    script, told = tmp_path / "tell.py", tmp_path / "told.jsonl"
    script.write_text(f"import sys\nopen({str(told)!r}, 'a').write(sys.stdin.read() + '\\n')\n")
    command = subprocess.list2cmdline([sys.executable, str(script)])
    night = ["refresh", "daily", "--project", str(project.store.path), "--on-alert", command]
    assert main(night) == 0 and not told.exists()
    server.changed = lambda df: df.head(10)
    assert main([*night[:-1], f"{command} && false"]) == 3  # no shell: one word too many does no harm
    told.unlink(missing_ok=True)
    next(project.store.path.glob("pipelines/*/told.json")).unlink()
    assert main([*night[:-1], subprocess.list2cmdline([sys.executable, "-c", "raise SystemExit(4)"])]) == 3
    assert "ended with code 4" in capsys.readouterr().err  # not told, so the next night tells
    for _ in range(7):
        assert main(night) == 3
    server.changed = lambda df: df
    for _ in range(2):
        assert main(night) == 0
    said = [json.loads(line) for line in told.read_text().splitlines()]
    assert [m["state"] for m in said] == ["stopped", "well again"]
    assert said[0]["pipeline"] == "daily" and "At least half" in said[0]["says"]


def test_a_night_without_a_start_is_told_by_status(project, monkeypatch):
    pipelines.save(project.store, "daily", "orders", expected="1 day")
    sent = []
    monkeypatch.setattr("lowcodeml.alerts.run_command", lambda command, message: sent.append(message))
    where = ["-p", str(project.store.path)]
    pipelines.refresh(project.store, "daily")
    file = next(project.store.path.glob("pipelines/*/history.jsonl"))
    file.write_text(re.sub(r'"started": ?"\d{4}', '"started": "2020', file.read_text()))
    for _ in range(2):
        assert main(["pipeline", "status", "daily", "--on-alert", "x", *where]) == 5
    assert [m["state"] for m in sent] == ["late"]
    project.add_to_report("Orders", "summarize", table="orders", by=["state"])
    assert "older than expected" in report.shown(project.store)[0]["changed"]


def test_a_scheduled_run_without_a_password_says_so(project, monkeypatch, capsys):
    pipelines.save(project.store, "daily", "orders")
    monkeypatch.delenv("ITHAX_ML_PASSWORD_FILE_SHOP")
    passwords.forget("shop")
    assert main(["refresh", "daily", "--scheduled", "-p", str(project.store.path)]) == 9
    assert "ITHAX_ML_PASSWORD_FILE_SHOP" in capsys.readouterr().err
    assert pipelines.history(project.store, "daily")[0]["code"] == "password_needed"


# ---- answers at the end


@pytest.fixture
def model(project):
    """Learns on a copy, because the table itself gets new rows."""
    data.save_copy(project.store, "orders", "past")
    data.set_roles(project.store, "past", {"amount": "target", "id": "id"})
    project.split("past")
    for name in ("neural_network", "lightgbm"):
        run = project.train(name)
        registry.register(project.store, run["id"], "prices")
    registry.promote(project.store, "prices", 1, by="t", reason="t", waive=True)
    return "prices"


def test_the_model_in_production_answers_after_each_run(project, server, model):
    made = pipelines.save(project.store, "daily", "orders", answers=model)
    assert (
        made["answers"] == {"model": "prices", "file": None} and "Ask the model prices" in made["steps"][-1]
    )
    file = project.store.path / "exports" / "daily answers.csv"
    assert "answered 400 rows" in pipelines.refresh(project.store, "daily")["says"]
    first = pl.read_csv(file)
    assert first.height == 400 and "id" in first.columns
    assert pipelines.refresh(project.store, "daily")["says"] == "Nothing new."
    registry.promote(
        project.store, "prices", 2, by="t", reason="t", waive=True
    )  # another kind of model takes over
    assert "version 2 answered 400 rows" in pipelines.refresh(project.store, "daily")["says"]
    server.changed = lambda df: df.head(390)
    pipelines.refresh(project.store, "daily")
    assert pl.read_csv(file).height == 390 and not pl.read_csv(file).equals(first.head(390))
    assert pipelines.status(project.store, "daily")["answers"]["file"] == file.name


def test_a_drawn_network_in_the_place_of_a_tree_answers_too(torch, project, server, model):
    """Nothing about the pipeline is changed when another kind of model takes over."""
    project.save_network("own", networks.template("simple"))
    run = project.train("custom_network", params=params_of("custom_network"))
    registry.register(project.store, run["id"], "prices")
    registry.promote(project.store, "prices", 2, by="t", reason="t", waive=True)
    made = pipelines.save(project.store, "daily", "orders", answers=model)
    pipelines.refresh(project.store, "daily")
    file = project.store.path / "exports" / "daily answers.csv"
    tree = pl.read_csv(file)
    registry.promote(project.store, "prices", 3, by="t", reason="t", waive=True)
    assert "version 3 answered 400 rows" in pipelines.refresh(project.store, "daily")["says"]
    drawn = pl.read_csv(file)
    assert drawn.columns == tree.columns and drawn["id"].equals(tree["id"]) and not drawn.equals(tree)
    assert pipelines.status(project.store, "daily")["steps"] == made["steps"]


def test_when_the_answers_fail_the_new_tables_stay(project, server, model, monkeypatch):
    pipelines.save(project.store, "daily", "orders", answers=model)

    def broken(*_, **__):
        raise PipelineError("The disk is full.", "disk")

    monkeypatch.setattr("lowcodeml.actions.score", broken)
    server.changed = lambda df: df.head(390)
    with pytest.raises(
        PipelineError, match="orders is up to date, but prices gave no answers: The disk is full"
    ):
        pipelines.refresh(project.store, "daily")
    assert data.source_scan(project.store, "orders").select(pl.len()).collect().item() == 390
    found = pipelines.status(project.store, "daily")
    assert found["last"]["result"] == "failed" and found["last_good"] and not found["late"]


def test_without_the_package_of_the_model_nothing_is_copied(project, server, model, monkeypatch):
    pipelines.save(project.store, "daily", "orders", answers="prices@2")
    monkeypatch.setattr("importlib.util.find_spec", lambda name: None)
    server.asked.clear()
    with pytest.raises(PipelineError, match="needs the package lightgbm"):
        pipelines.refresh(project.store, "daily")
    assert not server.asked
