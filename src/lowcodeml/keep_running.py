"""Text that keeps a service or stream running: a systemd unit for Linux, and for Windows a task or a WinSW service.

The app only writes the text. To install it needs the rights of an administrator, so a person does that.
"""

from __future__ import annotations

import getpass
import os
import subprocess
import sys
from pathlib import Path
from xml.sax.saxutils import escape

from . import registry
from .portable import PipelineError
from .project import Store, read_json

SYSTEMS = {
    "systemd": "Linux (systemd)",
    "task": "Windows, as a scheduled task",
    "winsw": "Windows, as a service (WinSW)",
}
ON_WINDOWS = os.name == "nt"
JOBS = ("service", "stream")
WAIT = 10  # seconds before it is started again


def text_for(
    store: Store,
    model: str,
    job: str = "service",
    system: str | None = None,
    user: str | None = None,
    with_computer: bool = True,
    port: int = 8080,
    source: str | None = None,
    out: str | None = None,
) -> dict:
    """The file to save, where to put it, and the commands that install it, start it and take it away again."""
    system = system or ("task" if ON_WINDOWS else "systemd")
    for word, value, known in (("system", system, SYSTEMS), ("job", job, JOBS)):
        if value not in known:
            raise PipelineError(f"{word} must be one of: {', '.join(known)}.", "usage")
    if not isinstance(port, int) or not 1 <= port <= 65535:
        raise PipelineError("The port must be a number from 1 to 65535.", "usage")
    folder = registry.to_serve(store, model)
    manifest = read_json(folder / "manifest.json")
    if job == "stream" and manifest.get("forecast"):
        raise PipelineError("A forecast needs a whole history, so it cannot answer on a stream.", "usage")
    user = (user or getpass.getuser()).strip()
    order = [*program(), "stream" if job == "stream" else "serve", "-p", str(store.path), "--model", model]
    if job == "stream":
        beside = store.path.parent
        order += [
            "--in",
            source or str(beside / "events-*.jsonl"),
            "--out",
            out or str(beside / "scored.jsonl"),
        ]
    else:
        order += ["--port", str(port)]
    order += ["--watch", *(["--allow-code"] if manifest.get("runs_project_code") else [])]
    if any(not c.isprintable() for part in (user, *order) for c in part):
        raise PipelineError("A name or path has characters that cannot stand in such a file.", "usage")
    name = f"ithax-ml-{folder.parent.name}{'-stream' if job == 'stream' else ''}".replace(" ", "-")
    write = {"systemd": _systemd, "task": _task, "winsw": _winsw}[system]
    about = f"Ithax-ML {'scores a stream' if job == 'stream' else 'answers over HTTP'} with {model}"
    found = write(name, about, order, user, store.path, with_computer)
    here, there = ("Windows", "Linux") if ON_WINDOWS else ("Linux", "Windows")
    if (system == "systemd") == ON_WINDOWS:  # paths and the user are those of this computer
        inside = " In WSL, that is inside WSL, with Ithax-ML installed there." if there == "Linux" else ""
        found["note"] = (
            f"This text has the paths of {here}, so it does not work on {there}. Make it on the {there} computer that "
            f"is to run the model.{inside} {found['note']}"
        ).strip()
    return {"system": system, "name": name, **found}


def program() -> list[str]:
    """How this very installation is started, because the path of a person is not that of the system."""
    here = Path(sys.executable).parent
    found = next((p for n in ("ithax-ml", "ithax-ml.exe") if (p := here / n).is_file()), None)
    return [str(found)] if found else [sys.executable, "-m", "lowcodeml.cli"]


def _systemd(name: str, about: str, order: list[str], user: str, folder: Path, with_computer: bool) -> dict:
    def quoted(part: str) -> str:
        part = part.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%").replace("$", "$$")
        return f'"{part}"'

    text = f"""\
[Unit]
Description={about.replace("%", "%%")}
Wants=network-online.target
After=network-online.target
StartLimitIntervalSec=0

[Service]
User={user.replace("%", "%%")}
WorkingDirectory={str(folder).replace("%", "%%")}
ExecStart={" ".join(map(quoted, order))}
Restart=always
RestartSec={WAIT}

[Install]
WantedBy=multi-user.target
"""
    file = f"{name}.service"
    start = "enable --now" if with_computer else "start"
    return {
        "file": file,
        "text": text,
        "commands": f"sudo cp {file} /etc/systemd/system/\nsudo systemctl daemon-reload\nsudo systemctl {start} {name}",
        "look": f"systemctl status {name}\njournalctl -u {name}",
        "remove": f"sudo systemctl disable --now {name}\nsudo rm /etc/systemd/system/{file}\nsudo systemctl daemon-reload",
        "note": "",
    }


def _task(name: str, about: str, order: list[str], user: str, folder: Path, with_computer: bool) -> dict:
    # Without these settings, Windows ends a task after three days, and does not start it on battery power. It gives up
    # after 255 faults, so the trigger looks every five minutes as well. A task that runs is not started twice.
    again = "<Repetition><Interval>PT5M</Interval><StopAtDurationEnd>false</StopAtDurationEnd></Repetition>"
    trigger = f"<BootTrigger>{again}<Enabled>true</Enabled></BootTrigger>" if with_computer else ""
    text = f"""\
<?xml version="1.0"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>{escape(about)}</Description></RegistrationInfo>
  <Triggers>{trigger}</Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>{escape(user)}</UserId>
      <LogonType>Password</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <RestartOnFailure><Interval>PT1M</Interval><Count>255</Count></RestartOnFailure>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{escape(order[0])}</Command>
      <Arguments>{escape(subprocess.list2cmdline(order[1:]))}</Arguments>
      <WorkingDirectory>{escape(str(folder))}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""
    return {
        "file": f"{name}.xml",
        "text": text,
        "commands": f'schtasks /Create /TN "{name}" /XML "{name}.xml" /RU "{user}" /RP *\nschtasks /Run /TN "{name}"',
        "look": f'schtasks /Query /TN "{name}" /V /FO LIST',
        "remove": f'schtasks /End /TN "{name}"\nschtasks /Delete /TN "{name}"',
        "note": "Use a terminal that was opened as administrator. Windows asks for the password of the user, so that it "
        "also runs when nobody is signed in.",
    }


def _winsw(name: str, about: str, order: list[str], user: str, folder: Path, with_computer: bool) -> dict:
    text = f"""\
<service>
  <id>{escape(name)}</id>
  <name>{escape(name)}</name>
  <description>{escape(about)}</description>
  <executable>{escape(order[0])}</executable>
  <arguments>{escape(subprocess.list2cmdline(order[1:]))}</arguments>
  <workingdirectory>{escape(str(folder))}</workingdirectory>
  <startmode>{"Automatic" if with_computer else "Manual"}</startmode>
  <onfailure action="restart" delay="{WAIT} sec"/>
  <stoptimeout>30 sec</stoptimeout>
</service>
"""
    return {
        "file": f"{name}.xml",
        "text": text,
        "commands": f"{name}.exe install\n{name}.exe start",
        "look": f"{name}.exe status",
        "remove": f"{name}.exe stop\n{name}.exe uninstall",
        "note": f"Download WinSW (free, MIT licence) from https://github.com/winsw/winsw/releases, put it beside this file "
        f"and name it {name}.exe. Use a terminal that was opened as administrator. After install, open "
        f'services.msc, choose {name}, and enter the user {user} under "Log On". So no password stands in a file.',
    }
