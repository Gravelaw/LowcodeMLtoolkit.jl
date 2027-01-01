"""Text that keeps a service or stream running: a systemd unit for Linux, and for Windows a task or a WinSW service.

The app only writes the text. To install it needs the rights of an administrator, so a person does that. Afterwards the
app can find it again, and whatever else answers with a model of a project.
"""

from __future__ import annotations

import contextlib
import getpass
import json
import ntpath
import os
import re
import shlex
import stat
import subprocess
import sys
import unicodedata
from functools import partial
from pathlib import Path
from xml.etree import ElementTree
from xml.sax.saxutils import escape

import psutil

from . import registry
from .portable import PipelineError
from .project import LOOPBACK, Store, digest, read_json

SYSTEMS = {
    "systemd": "Linux (systemd)",
    "task": "Windows, as a scheduled task",
    "winsw": "Windows, as a service (WinSW)",
}
ON_WINDOWS = os.name == "nt"
JOBS = ("service", "stream")
UNITS = Path("/etc/systemd/system")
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
    host: str = "127.0.0.1",
    certificate: str | None = None,
    certificate_key: str | None = None,
) -> dict:
    """The file to save, where to put it, and the commands that install it, start it and take it away again. With a
    `host` for other computers, they also make the key, which never stands in the text."""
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
            _whole(source or str(beside / "events-*.jsonl")),
            "--out",
            _whole(out or str(beside / "scored.jsonl")),
        ]
    else:
        order += ["--port", str(port), *(["--host", host] if host not in LOOPBACK else [])]
        if certificate_key and not certificate:
            raise PipelineError("A --certificate-key needs its --certificate.", "usage")
        for word, file in (("--certificate", certificate), ("--certificate-key", certificate_key)):
            order += [word, _whole(file)] if file else []
    order += ["--watch", *(["--allow-code"] if manifest.get("runs_project_code") else [])]
    if any(not c.isprintable() for part in (user, *order) for c in part):
        raise PipelineError("A name or path has characters that cannot stand in such a file.", "usage")
    name = _name(store, folder.parent.name, model, job, system)
    files = [order[order.index(word) + 1] for word in ("--in", "--out") if word in order]
    why = _why_password(user, [order[0], str(store.path), *(str(Path(f).parent) for f in files)])
    write = {"systemd": _systemd, "task": partial(_task, why=why), "winsw": _winsw}[system]
    about = f"Ithax-ML {'scores a stream' if job == 'stream' else 'answers over HTTP'} with {model}"
    found = write(name, about, order, user, store.path, with_computer)
    if job == "service":
        _tell_of_key(found, name, system, host not in LOOPBACK)
    here, there = ("Windows", "Linux") if ON_WINDOWS else ("Linux", "Windows")
    if (system == "systemd") == ON_WINDOWS:  # paths and the user are those of this computer
        inside = " In WSL, that is inside WSL, with Ithax-ML installed there." if there == "Linux" else ""
        found["note"] = (
            f"This text has the paths of {here}, so it does not work on {there}. Make it on the {there} computer that "
            f"is to run the model.{inside} {found['note']}"
        ).strip()
    return {"system": system, "name": name, **found}


def _name(store: Store, model: str, reference: str, job: str, system: str) -> str:
    """What the computer calls it: two projects can have a model of the same name. One that is installed here already
    keeps its name, so that it is replaced and does not run twice."""
    fixed = reference.partition("@")[2]
    parts = ["ithax-ml", _plain(store.path.resolve()), model]
    parts += [f"v{fixed}"] if fixed.isdigit() else []
    parts += ["stream"] if job == "stream" else []
    name = re.sub(r"[^\w.-]+", "-", "-".join(parts))
    if system != "systemd" or ON_WINDOWS:
        return name
    taken, home = set(), store.path.resolve()
    for one in _units():
        used = _use(one["order"], one["at"], home)
        if used and (used["job"], used["model"]) == (job, reference):
            return one["name"]
        taken.add(one["name"])
    return next(n for i in range(1, len(taken) + 2) if (n := name if i == 1 else f"{name}-{i}") not in taken)


def _plain(folder: Path) -> str:
    """The name of a folder in the letters that systemd allows, and short enough for the name of a file."""
    plain = unicodedata.normalize("NFKD", folder.name).encode("ascii", "ignore").decode()
    plain = re.sub(r"[^A-Za-z0-9_.]+", "-", plain).strip("-.")[:60].rstrip("-.")
    return plain or digest(str(folder))[:8]


def _tell_of_key(found: dict, name: str, system: str, needed: bool) -> None:
    """Where the key of a service goes. It is needed for other computers, and behind a proxy that hands on its name."""
    if system == "systemd":
        file = f"/etc/{name}.env"
        found["text"] = found["text"].replace(
            "\nExecStart=",
            f"\n# ITHAX_ML_API_KEY=... in this file, if the service has a key\nEnvironmentFile=-{file}\nExecStart=",
        )
        make = f"""python3 -c 'import secrets; print("ITHAX_ML_API_KEY=" + secrets.token_hex(32))' | sudo sh -c 'umask 077; test -s {file} || cat > {file}'"""
        if needed:
            found["commands"] = f"{make}\n{found['commands']}"
            found["remove"] += f"\nsudo rm {file}"
            found["note"] = (
                f"The first command makes the key, unless there is one already. Programs that ask need it: sudo cat {file}. {found['note']}".strip()
            )
    elif needed:
        found["note"] = (
            'Make a key first, as a variable of this computer: setx /M ITHAX_ML_API_KEY "a long random text". Whoever '
            f"signs in to this computer can read it. {found['note']}"
        )


def _whole(path: str) -> str:
    """The path from the top, because a service starts in another folder. The text can be for another computer."""
    return path if ntpath.isabs(path) and ntpath.splitdrive(path)[0] else os.path.abspath(path)


def program() -> list[str]:
    """How this very installation is started, because the path of a person is not that of the system."""
    here = Path(sys.executable).parent
    found = next((p for n in ("ithax-ml", "ithax-ml.exe") if (p := here / n).is_file()), None)
    return [str(found)] if found else [sys.executable, "-m", "lowcodeml.cli"]


def _why_password(user: str, paths: list[str]) -> str:
    """Why a Windows task needs the password of the user, or "". Without one it also runs when nobody is signed in,
    but Windows then keeps it from other computers and from files that the user encrypted."""
    if user.rpartition("\\")[2].casefold() != getpass.getuser().casefold():
        return "the task runs as another user"
    for path in paths:
        if path.startswith(("\\\\", "//")) or _on_network(path):
            return f"{path} is on another computer"
        with contextlib.suppress(OSError):
            if getattr(os.stat(path), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_ENCRYPTED:
                return f"{path} is encrypted by Windows"
    return ""


def _on_network(path: str) -> bool:
    """Whether a drive letter stands for a folder on another computer."""
    if os.name != "nt":
        return False
    import ctypes

    drive = os.path.splitdrive(os.path.abspath(path))[0]
    return ctypes.windll.kernel32.GetDriveTypeW(f"{drive}\\") == 4  # DRIVE_REMOTE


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


def _task(
    name: str, about: str, order: list[str], user: str, folder: Path, with_computer: bool, why: str = ""
) -> dict:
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
      <LogonType>{"Password" if why else "S4U"}</LogonType>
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
    if why:
        ask = f' /RU "{user}" /RP *'
        more = (
            f"Windows asks for the password of {user}, because {why}. A PIN is not that password. A computer where you "
            "only sign in with a PIN, your face or a fingerprint may refuse even the right one. Then sign in to Windows "
            "with the password once and try again, or run the task as yourself with everything in a normal folder of "
            "this computer: that needs no password."
        )
    else:
        ask = ""
        more = (
            "It needs no password and also runs when nobody is signed in. Without a password it cannot reach folders on "
            "other computers."
        )
    return {
        "file": f"{name}.xml",
        "text": text,
        "commands": f'schtasks /Create /TN "{name}" /XML "{name}.xml"{ask}\nschtasks /Run /TN "{name}"',
        "look": f'schtasks /Query /TN "{name}" /V /FO LIST',
        "remove": f'schtasks /End /TN "{name}"\nschtasks /Delete /TN "{name}"',
        "note": f"Use a terminal that was opened as administrator. {more} While the model runs, the last result can be "
        "2147946720 (0x800710E0). That is no fault: Windows looks every five minutes and leaves a running model alone.",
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
        f'services.msc, choose {name}, and enter the user {user} under "Log On". So no password stands in a file. '
        "If Windows refuses the password, for example because you only sign in with a PIN, use the scheduled task.",
    }


# ---- finding again what was installed, and what runs


def of_project(folder: Path, starts: list[dict]) -> list[dict]:
    """What of `installed` starts a model of a project, and what else runs with one right now. A service
    that was installed is named once, with the commands that take it away in `remove`."""
    out = []
    for one in starts:
        if used := _use(one["order"], one["at"], folder):
            out.append({**used, "name": one["name"], "remove": one["remove"], "pid": None})
    known, running = {(o["job"], o["model"]) for o in out}, {}
    for process in psutil.process_iter(["cmdline"]):
        if not _job(order := process.info["cmdline"] or []):
            continue
        at = "/"  # of another user nobody is told the folder, but such a command mostly has whole paths
        with contextlib.suppress(psutil.Error, OSError):
            at = process.cwd()
        used = _use(order, at, folder)
        if used and (used["job"], used["model"]) not in known:
            running[process.pid] = {**used, "name": None, "remove": "", "pid": process.pid}
    for pid, one in running.items():
        with contextlib.suppress(psutil.Error):
            if psutil.Process(pid).ppid() in running:  # on Windows a small program starts the real one
                continue
            out.append(one)
    return out


def user() -> str:
    try:
        return getpass.getuser()
    except (OSError, KeyError, ImportError):
        return ""


def open_in(folder: Path) -> list[tuple[str, int]]:
    """The apps and connections of assistants that were started in a folder or below it, each with its process."""
    from .cli import build_parser

    out: dict[int, str] = {}
    for process in psutil.process_iter(["cmdline"]):
        order = process.info["cmdline"] or []
        if (at := _job(order, ("ui", "mcp"))) is None or process.pid == os.getpid():
            continue
        with contextlib.suppress(psutil.Error, OSError, SystemExit), contextlib.redirect_stderr(None):
            args = build_parser().parse_args(order[at:])
            home = process.cwd()
            if any(Path(home, p).resolve().is_relative_to(folder) for p in (args.workspace, *args.root)):
                out[process.pid] = args.command
    # On Windows a small program starts the real one. Only that one is named.
    return [(word, pid) for pid, word in out.items() if _parent(pid) not in out]


def _parent(pid: int) -> int | None:
    with contextlib.suppress(psutil.Error):
        return psutil.Process(pid).ppid()
    return None


def installed() -> list[dict] | None:
    """Every service and stream that this computer starts by itself, or None when it could not say."""
    if not ON_WINDOWS:
        return _units()
    try:
        return [*_tasks(), *_services()]
    except (OSError, subprocess.SubprocessError, ValueError, psutil.Error):
        return None


def _units() -> list[dict]:
    out, own = [], Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "systemd" / "user"
    for home, sudo, ask in ((UNITS, "sudo ", "systemctl"), (own, "", "systemctl --user")):
        for file in sorted(home.glob("*.service")):
            with contextlib.suppress(OSError, UnicodeDecodeError, ValueError):
                text = file.read_text(encoding="utf-8")
                line = re.search(r"^ExecStart=(.*)$", text, re.M)
                order = (
                    [w.replace("%%", "%").replace("$$", "$") for w in shlex.split(line[1])] if line else []
                )
                if not _job(order):
                    continue
                at = re.search(r"^WorkingDirectory=(.*)$", text, re.M)
                out.append({
                    "name": file.stem,
                    "order": order,
                    "at": at[1].replace("%%", "%") if at else "/",
                    "remove": f"{sudo}{ask} disable --now {shlex.quote(file.stem)}\n{sudo}rm {shlex.quote(str(file))}\n"
                    f"{sudo}{ask} daemon-reload",
                })  # fmt: skip
    return out


def _tasks() -> list[dict]:
    """As JSON in UTF-8, because what schtasks prints loses letters that the terminal does not know."""
    ask = (
        "$ErrorActionPreference = 'Stop'; [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false); "
        "$found = @(Get-ScheduledTask | Where-Object { $_.State -ne 'Disabled' } | ForEach-Object { $t = $_; "
        "$t.Actions | Where-Object { $_.Execute } | ForEach-Object { [pscustomobject]@{ name = $t.TaskPath + $t.TaskName; "
        "program = $_.Execute; words = $_.Arguments; at = $_.WorkingDirectory } } }); "
        "ConvertTo-Json -Compress -InputObject $found"
    )
    done = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", ask],
        capture_output=True,
        timeout=30,
        check=True,
    )
    out = []
    for task in json.loads(done.stdout.decode("utf-8-sig") or "[]"):
        order = [task["program"].strip('"'), *_words(task["words"])]
        if _job(order):
            name = task["name"]
            remove = f'schtasks /End /TN "{name}"\nschtasks /Delete /TN "{name}"'
            out.append({"name": name, "order": order, "at": task["at"] or "", "remove": remove})
    return out


def _services() -> list[dict]:
    """Those of WinSW, which keeps the command in a file beside its program."""
    out = []
    for service in psutil.win_service_iter():
        with contextlib.suppress(psutil.Error, OSError, ElementTree.ParseError):
            file = Path(_words(service.binpath())[0]).with_suffix(".xml")
            if not file.is_file():
                continue
            root, name = ElementTree.parse(file).getroot(), service.name()
            order = [root.findtext("executable") or "", *_words(root.findtext("arguments"))]
            if _job(order):
                # `sc` alone is another command in PowerShell
                remove = f'sc.exe stop "{name}"\nsc.exe delete "{name}"'
                out.append({"name": name, "order": order, "at": root.findtext("workingdirectory") or "", "remove": remove})  # fmt: skip
    return out


def _words(line: str | None) -> list[str]:
    """The words of a command for Windows, as `subprocess.list2cmdline` writes them."""
    return [quoted or plain for quoted, plain in re.findall(r'"([^"]*)"|(\S+)', line or "")] or [""]


def _job(order: list[str], words: tuple[str, ...] = ("serve", "stream")) -> int | None:
    """Where one of `words` stands in a command that starts Ithax-ML, or None for any other program."""
    for i, word in enumerate(order[1:5], 1):
        if word in words:
            before = order[i - 1].replace("\\", "/").rpartition("/")[2].lower()
            return (
                i
                if re.fullmatch(r"(ithax-ml|lowcodeml)(\.exe|\.cli)?|__main__\.py|cli\.py", before)
                else None
            )
    return None


def _use(order: list[str], at: str, folder: Path) -> dict | None:
    """The job and the model of a command, when it needs this project."""
    from .cli import build_parser

    try:
        with contextlib.redirect_stderr(None):
            args = build_parser().parse_args(order[_job(order) :])
    except SystemExit:  # of another version of the program
        return None
    model, folder = Path(at, args.model), folder.resolve()
    packaged = model.is_file() or (model / "manifest.json").is_file()
    kept = Path(at, args.watch) if isinstance(args.watch, str) else None
    needs = [model if packaged else Path(at, args.project), *([kept] if kept else [])]
    if packaged and args.watch is True:
        needs.append(Path(at, args.project))
    if not any(p.resolve().is_relative_to(folder) for p in needs):
        return None
    return {"job": "stream" if args.command == "stream" else "service", "model": args.model}
