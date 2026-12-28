"""Pipelines at a fixed time, by the scheduler that the computer already has. The app has none of its own.

It writes the finished text for Windows, systemd or cron. The page shows it, to be copied. Only the command line can also
hand it to the system, for the user's own account, after showing it and asking.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from . import passwords, pipelines
from .portable import PipelineError
from .project import Store, digest

SYSTEMS = {
    "windows": "Windows Task Scheduler",
    "systemd": "Linux with systemd",
    "cron": "cron, on Linux or macOS",
}


def this_system() -> str:
    if os.name == "nt":
        return "windows"
    return "systemd" if shutil.which("systemctl") else "cron"


def _program() -> list[str]:
    """How to start the app, with full paths, because a schedule does not know the user's own."""
    found = Path(sys.executable).with_name("ithax-ml.exe" if os.name == "nt" else "ithax-ml")
    return [str(found)] if found.is_file() else [sys.executable, "-m", "lowcodeml.cli"]


def plan(
    store: Store, name: str, at: str = "09:00", system: str | None = None, tell: str | None = None
) -> dict:
    """The text that runs a pipeline every day at a time, how to use it, and what has to be so at that time.

    `tell` is a command that hears of the first failure, and when all is well again. It runs a program, so it can be
    given on the command line only."""
    name, system = pipelines.find(store, name), system or this_system()
    if system not in SYSTEMS:
        raise PipelineError(f"Unknown system '{system}'. Use one of: {', '.join(SYSTEMS)}.", "usage")
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", at):
        raise PipelineError("Give the time as hours and minutes, such as 09:00.", "usage")
    command = [*_program(), "refresh", name, "--project", str(store.path.resolve()), "--scheduled"]
    if tell:
        command += ["--on-alert", tell]
    if any(c in part for part in command for c in "\n\r\0"):
        raise PipelineError("A line break can't be part of a schedule.", "usage")
    task = _task(store, name)
    about = f"Ithax-ML updates {name} in the project {store.manifest()['name']}"
    files = _password_files(store, name)
    text, how, off = {"windows": _windows, "systemd": _systemd, "cron": _cron}[system](
        task, about, command, at, files
    )
    needs = [f"This computer must be on, awake and signed in at {at}."]
    if system == "windows":
        needs.append(
            "If it was off or asleep, the run starts as soon as you are signed in again. It also runs on battery."
        )
    elif system == "systemd":
        needs[0] = f"This computer must be on and awake at {at}. If it was off, the run is made up for later."
        needs.append("To run while you are not signed in, too, allow it once with: loginctl enable-linger")
    else:
        needs[0] = f"This computer must be on and awake at {at}. A run that was missed is not made up for."
    if at[:2] == "02":
        needs.append("When the clocks change, the time between 02:00 and 03:00 is skipped or comes twice.")
    if missing := [c for c in pipelines.connections_of(store, name) if not _found_alone(c, files)]:
        listed = ", ".join(f"{passwords.FILE}{passwords.variable(c)}" for c in missing)
        needs.append(
            f"The run must find the password of {', '.join(missing)} by itself. Keep it in the password store of this "
            f"computer, or write it into a file that only you can read, and name the file in the variable {listed}."
        )
    return {
        "name": name,
        "at": at,
        "system": system,
        "systems": SYSTEMS,
        "this": this_system(),
        "task": task,
        "text": text,
        "how": how,
        "off": off,
        "needs": needs,
        "command": command,
    }


def _task(store: Store, name: str) -> str:
    return f"ithax-ml-{digest([str(store.path.resolve()), name])[:12]}"


def standing(store: Store, name: str) -> dict:
    """Whether this computer has a schedule for a pipeline, for which time, and when a scheduled run last began.

    `exists` is None when the system could not be asked. The answer is the system's own, not what was once created."""
    name = pipelines.find(store, name)
    task, asked = _task(store, name), []
    for system in ("windows",) if os.name == "nt" else ("systemd", "cron"):
        try:
            at = {"windows": _on_windows, "systemd": _on_systemd, "cron": _on_cron}[system](task)
        except (OSError, subprocess.TimeoutExpired):  # no such system here, or it does not answer
            continue
        asked.append((system, at))
    system, at = next(((s, a) for s, a in asked if a is not None), (None, None))
    ran = next((r for r in pipelines.history(store, name, pipelines.RUNS) if r["who"] == "schedule"), None)
    return {
        "exists": at is not None if asked else None,
        "at": at or None,
        "system": system,
        "last": {k: ran[k] for k in ("started", "result")} if ran else None,
    }


def _ask(command: list[str]) -> str | None:
    """What the system says, or None when it says no."""
    done = subprocess.run(command, capture_output=True, text=True, errors="replace", timeout=10, check=False)
    return done.stdout if done.returncode == 0 else None


def _on_windows(task: str) -> str | None:
    """The time of a task, "" when it has another trigger, and None when there is no such task or it is off."""
    said = _ask(["schtasks", "/query", "/tn", task, "/xml", "ONE"])
    if said is None or re.search(r"<Settings>.*<Enabled>false</Enabled>", said, re.S):
        return None
    found = re.search(r"<StartBoundary>[^<T]*T(\d\d:\d\d)", said)
    return found[1] if found else ""


def _on_systemd(task: str) -> str | None:
    """Read from the user's own units, because systemd itself can only be asked while somebody is signed in."""
    if not shutil.which("systemctl"):
        raise FileNotFoundError("systemctl")
    units = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "systemd" / "user"
    timer = units / "timers.target.wants" / f"{task}.timer"  # there while the timer is switched on
    if not timer.is_file():
        return None
    found = re.search(r"^OnCalendar=\*-\*-\* (\d\d:\d\d)", timer.read_text(encoding="utf-8"), re.M)
    return found[1] if found else ""


def _on_cron(task: str) -> str | None:
    lines = (_ask(["crontab", "-l"]) or "").splitlines()
    line = next(
        (one for one in lines if one.endswith(f"# {task}") and not one.lstrip().startswith("#")), None
    )
    if line is None:
        return None
    found = re.match(r"(\d+) (\d+) \* \* \* ", line)
    return f"{int(found[2]):02}:{int(found[1]):02}" if found else ""


def in_words(found: dict) -> str:
    """The same sentence for the command line, the page and screen readers."""
    if found["exists"] is None:
        return "This computer could not say whether there is a schedule."
    if not found["exists"]:
        return "This computer has no schedule for this pipeline."
    at = f" at {found['at']}" if found["at"] else ""
    return f"This computer runs it every day{at}, by {SYSTEMS[found['system']]}."


def _password_files(store: Store, name: str) -> dict[str, str]:
    """Variables that name files with passwords. They say where one is, and never what it is."""
    known = {passwords.FILE + passwords.variable(c) for c in pipelines.connections_of(store, name)}
    out = {k: str(Path(v).resolve()) for k in sorted(known) if (v := os.environ.get(k))}
    if home := os.environ.get("ITHAX_ML_HOME"):
        out["ITHAX_ML_HOME"] = str(Path(home).resolve())
    return out


def _found_alone(connection: str, files: dict[str, str]) -> bool:
    from . import connections

    if passwords.FILE + passwords.variable(connection) in files:
        return True
    try:
        return connections.get(connection).get("keep") == "store"
    except PipelineError:
        return False


# ---- one text per system


def _ps(text: str) -> str:
    """Text for PowerShell. It also takes the curly quotes for the end of a text."""
    return "'" + re.sub("(['‘’‚‛])", r"\1\1", text) + "'"


def _windows(task: str, about: str, command: list[str], at: str, files: dict) -> tuple[str, str, str]:
    # A task has no variables of its own there, and one for the whole account would stay when the task goes.
    more = [part for k, v in files.items() for part in ("--with", f"{k}={v}")]
    program, arguments = command[0], subprocess.list2cmdline([*command[1:], *more])
    lines = [
        f"$action = New-ScheduledTaskAction -Execute {_ps(program)} -Argument {_ps(arguments)}",
        f"$trigger = New-ScheduledTaskTrigger -Daily -At {at}",
        "$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries "
        "-DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 12)",
        f"Register-ScheduledTask -TaskName {_ps(task)} -Description {_ps(about)} -Action $action -Trigger $trigger "
        "-Settings $settings -Force",
    ]
    return (
        "\n".join(lines) + "\n",
        "Open PowerShell from the Start menu, paste this text and press Enter.",
        f"Unregister-ScheduledTask -TaskName {_ps(task)} -Confirm:$false",
    )


def _unit(text: str) -> str:
    """One word in a systemd file."""
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%") + '"'


def _units(task: str, about: str, command: list[str], at: str, files: dict) -> dict[str, str]:
    about = about.replace("%", "%%")
    given = "".join(f"Environment={_unit(f'{k}={v}')}\n" for k, v in files.items())
    # A dollar sign would be a variable in the command, but not in its first word.
    first, *rest = map(_unit, command)
    started = " ".join([first, *(r.replace("$", "$$") for r in rest)])
    return {
        f"{task}.service": f"[Unit]\nDescription={about}\n\n[Service]\nType=oneshot\n{given}ExecStart={started}\n",
        f"{task}.timer": f"[Unit]\nDescription={about}\n\n[Timer]\nOnCalendar=*-*-* {at}:00\nPersistent=true\n\n"
        "[Install]\nWantedBy=timers.target\n",
    }


def _systemd(task: str, about: str, command: list[str], at: str, files: dict) -> tuple[str, str, str]:
    folder = '"${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"'
    parts = [f"mkdir -p {folder}"]
    for file, text in _units(task, about, command, at, files).items():
        parts.append(f"cat > {folder}/{file} <<'ITHAX_ML_END'\n{text}ITHAX_ML_END")
    parts.append(f"systemctl --user daemon-reload\nsystemctl --user enable --now {task}.timer")
    return (
        "\n".join(parts) + "\n",
        "Open a terminal, paste this text and press Enter.",
        f"systemctl --user disable --now {task}.timer &&\n"
        f"rm -f {folder}/{task}.service {folder}/{task}.timer &&\n"
        "systemctl --user daemon-reload",
    )


def _cron(task: str, about: str, command: list[str], at: str, files: dict) -> tuple[str, str, str]:
    hour, minute = (int(n) for n in at.split(":"))
    given = [f"{k}={shlex.quote(v)}" for k, v in files.items()]
    line = " ".join([*given, *map(shlex.quote, command)]).replace(
        "%", "\\%"
    )  # cron ends a line at a percent sign
    return (
        f"{minute} {hour} * * * {line} # {task}\n",
        "Open a terminal, type crontab -e and press Enter. Paste this line at the end and save.",
        f"crontab -l | grep -v {task} | crontab -",
    )


# ---- handing it to the system, from the command line only


def create(found: dict) -> None:
    """Hand a plan to the system of this computer, for the user's own account. The caller has shown it and asked."""
    if found["system"] != found["this"]:
        raise PipelineError(f"This computer does not use {SYSTEMS[found['system']]}.", "usage")
    if found["system"] == "windows":
        _run(
            [
                "powershell",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                "$ErrorActionPreference = 'Stop'\n" + found["text"],
            ]
        )
    elif found["system"] == "systemd":
        _run(["sh", "-e", "-c", found["text"]])
    else:
        _run(["crontab", "-"], _without(found["task"]) + found["text"])


def remove(found: dict) -> None:
    """Take a schedule out of the system again."""
    if found["system"] == "windows":
        _run(["powershell", "-NoProfile", "-NonInteractive", "-Command", found["off"]])
    elif found["system"] == "systemd":
        _run(["sh", "-c", found["off"]])
    else:
        _run(["crontab", "-"], _without(found["task"]))


def _without(task: str) -> str:
    """The user's own table of cron without our line."""
    done = subprocess.run(["crontab", "-l"], capture_output=True, text=True, check=False)
    lines = done.stdout.splitlines(keepends=True) if done.returncode == 0 else []
    return "".join(one if one.endswith("\n") else one + "\n" for one in lines if f"# {task}" not in one)


def _run(command: list[str], given: str | None = None) -> None:
    try:
        done = subprocess.run(command, input=given, capture_output=True, text=True, timeout=60, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise PipelineError(f"The system did not take the schedule: {error}.", "schedule") from error
    if done.returncode:
        said = (done.stderr or done.stdout).strip().splitlines()
        raise PipelineError(
            f"The system did not take the schedule: {said[0] if said else 'no reason given'}", "schedule"
        )
