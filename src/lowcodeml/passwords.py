"""Passwords of databases: where they are looked for, and how they stay out of everything else.

A password is looked for in this order: a file, a variable, the password store of the system, and what the person typed
since this program started. It never stands in a project, a job, a log, a command line or an answer to an assistant.
The store does not protect against another program that runs as the same user.

A password goes only to the server and the user that it was meant for. What was typed or kept says so itself. For a
variable or a file, `password-servers.json` in the user's folder notes where its password went first. After a change of
the connection it is used again only once somebody typed the same password for the new server.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import importlib
import json
import os
import re
import sys
import urllib.parse
from pathlib import Path

from .extras import how_to_install
from .own_code import home_folder
from .portable import PipelineError
from .project import digest, file_lock, read_json, write_json
from .sources import KINDS

VARIABLE, FILE = "ITHAX_ML_PASSWORD_", "ITHAX_ML_PASSWORD_FILE_"
SECRETS = Path("/run/secrets")  # where Docker puts them
SERVICE = "ithax-ml"
# The stores of the systems themselves. Add-ons for keyring are not used: some write plain files.
_STORES = {
    "win32": [("Windows", "WinVaultKeyring", "Windows")],
    "darwin": [("macOS", "Keyring", "the keychain of this Mac")],
}
_LINUX = [
    ("SecretService", "Keyring", "the password store of this computer"),
    ("kwallet", "DBusKeyring", "KWallet"),
]

_from_environment: dict[str, str] = {}  # what was taken out of the environment, by variable
_files: dict[str, str] = {}  # in a job: the files that variables named, by variable
_typed: dict[str, tuple[str, str]] = {}  # name: (server it was typed for, password), only in memory


def variable(name: str) -> str:
    """How a connection is called in the name of a variable: "my shop" is MY_SHOP."""
    return re.sub(r"[^A-Z0-9]", "_", name.upper())


def place(said: str) -> tuple[str, str]:
    """NAME=PATH from a command line. Only names that say where something lies, never a password itself."""
    name, _, path = said.partition("=")
    if not path or not (name == "ITHAX_ML_HOME" or (name.startswith(FILE) and name != FILE)):
        raise argparse.ArgumentTypeError(f"write ITHAX_ML_HOME=FOLDER or {FILE}NAME=FILE")
    return name, path


def take_environment() -> None:
    """Move passwords out of the environment, so that no job, worker or code of the user's own inherits them."""
    for key in [k for k in os.environ if k.startswith(VARIABLE) and not k.startswith(FILE)]:
        _from_environment[key] = os.environ.pop(key)


def clean_environment() -> dict[str, str]:
    """The environment for another process: without passwords, and without where they are."""
    return {k: v for k, v in os.environ.items() if not k.startswith(VARIABLE)}


def server_of(connection: dict) -> str:
    """What a password was typed for. Another address, port, user or encryption is another server."""
    keys = ("kind", "address", "port", "user", "encryption", "certificate", "certificate_name", "proxy")
    return digest([connection.get(k) or "" for k in keys], 32)


def source_of(connection: dict) -> str:
    """Whose tables these are. Another database on the same server has others, under the same names."""
    return digest(
        [server_of(connection), connection.get("database") or "", connection.get("folder") or ""], 32
    )


# ---- where the password of a variable or a file may go


def _servers_file() -> Path:
    return home_folder() / "password-servers.json"


def _note(name: str, server: str | None) -> None:
    path = _servers_file()
    with contextlib.suppress(OSError):  # a folder that nobody can write to keeps no notes
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with file_lock(path.with_name(".password-servers.lock")):
            known = _servers() or {}
            known.pop(name, None)
            write_json(path, {**known, **({name: server} if server else {})})


def _servers() -> dict[str, str] | None:
    path = _servers_file()
    try:
        return read_json(path) if path.is_file() else {}
    except ValueError:  # damaged: ask for each
        return None


def _meant_for(connection: dict, note: bool) -> bool:
    known, name, server = _servers(), connection["name"], server_of(connection)
    if known is None:
        return False
    if name not in known and note:
        _note(name, server)
    return known.get(name, server) == server


def allow(connection: dict, password: str) -> None:
    """Somebody typed this password for this server. If a variable or a file holds the same one, it may go there, too."""
    with contextlib.suppress(PipelineError):
        if (outside := _outside(connection["name"])) and outside[0] == password:
            _note(connection["name"], server_of(connection))


# ---- the store of the system


def _store():
    """The store of this system and what to call it, or the reason why there is none."""
    try:
        importlib.import_module("keyring")
    except ImportError:
        return None, f"The package for it is missing. {how_to_install('keyring', 'databases')}"
    for module, cls, called in _STORES.get(sys.platform, _LINUX):
        with contextlib.suppress(Exception):  # each has errors of its own when it is not there
            backend = getattr(importlib.import_module(f"keyring.backends.{module}"), cls)
            if backend.priority > 0:
                return backend(), called
    return None, "This computer has no password store that is open."


def store_name() -> str | None:
    """What the page calls the store, or None when a password can't be kept here."""
    found, called = _store()
    return called if found else None


def keep(connection: dict, password: str) -> None:
    """Keep a password in the store of the system, together with the server that it was typed for."""
    backend, called = _store()
    if backend is None:
        raise PipelineError(
            "The password can't be kept. Choose to be asked each time, or put it into a file and name the file in the "
            f"variable {FILE}{variable(connection['name'])}. {called}",  # it can end with a command to copy
            "no_store",
        )
    try:
        backend.set_password(
            SERVICE, connection["name"], json.dumps({"for": server_of(connection), "password": password})
        )
    except Exception as error:
        raise PipelineError(
            f"{called[0].upper()}{called[1:]} refused to keep the password ({type(error).__name__}). Choose to be "
            "asked each time.",
            "no_store",
        ) from None  # its message could hold what was to be kept


def _kept(connection: dict) -> tuple[str, str] | None:
    backend, _ = _store()
    if backend is None:
        return None
    try:
        held = json.loads(backend.get_password(SERVICE, connection["name"]) or "null")
        return (held["for"], held["password"]) if held else None
    except Exception:  # locked, or not ours
        return None


def typed(connection: dict, password: str) -> None:
    """Remember a password for as long as this program runs."""
    _typed[connection["name"]] = (server_of(connection), password)


def forget(name: str, server: bool = False) -> None:
    """Forget what was typed and kept. Where the password of a variable may go stays known, unless `server` is true."""
    _typed.pop(name, None)
    if server:
        _note(name, None)
    backend, _ = _store()
    if backend is not None:
        with contextlib.suppress(Exception):  # there was none
            backend.delete_password(SERVICE, name)


# ---- finding one


def _file(name: str) -> tuple[Path, bool] | None:
    """The file with the password, and whether to look at who can read it."""
    key = FILE + variable(name)
    if named := os.environ.get(key) or _files.get(key):
        return Path(named), True
    called = f"ithax_ml_password_{variable(name).lower()}"
    places = (
        [SECRETS, Path(os.environ["CREDENTIALS_DIRECTORY"])]
        if "CREDENTIALS_DIRECTORY" in os.environ
        else [SECRETS]
    )
    return next(((p / called, False) for p in places if (p / called).is_file()), None)


def _outside(name: str) -> tuple[str, str, list[str]] | None:
    """The password that a file or a variable holds, which of the two, and warnings."""
    take_environment()
    if found := _file(name):
        path, look = found
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as error:
            raise PipelineError(
                f"The file with the password of {name} can't be read: {path} ({type(error).__name__}).",
                "password_file",
            ) from None
        open_to_all = look and os.name != "nt" and path.stat().st_mode & 0o044
        said = f"Others on this computer can read {path}, which holds the password of {name}. Close it with: chmod 600"
        return text.removesuffix("\n").removesuffix("\r"), "file", [said] if open_to_all else []
    held = _from_environment.get(VARIABLE + variable(name))
    return None if held is None else (held, "variable", [])


def find(connection: dict, note: bool = True) -> tuple[str, str, list[str]]:
    """The password, where it was found and warnings. Without one, the error `password_needed` asks the person.

    `note` is false for a connection that is only tried and not kept."""
    secret = KINDS.get(connection["kind"], {}).get("secret", "Password")
    if secret is None:
        return "", "none", []
    name, server = connection["name"], server_of(connection)
    outside, moved = _outside(name), False
    if outside and _meant_for(connection, note):
        return outside
    for where, held in (("asked", _typed.get(name)), ("store", _kept(connection))):
        if held and held[0] == server:
            return held[1], where, []
        moved |= bool(held)
    secret, whom = secret.lower(), connection.get("user") or "the user"
    why = (
        f"What is the token for {name}?"
        if secret == "token"
        else f"What is the password of {whom} on {name}?"
    )
    if moved or outside:
        whose = f"The one in the {outside[1]}" if outside else f"Its {secret}"
        why = (
            f"The address, the user or the encryption of {name} changed. {whose} was meant for another server, so type "
            f"the {secret} again."
        )
    raise PipelineError(
        why,
        "password_needed",
        [{"connection": name, "user": connection.get("user") or "", "moved": bool(moved or outside)}],
    )


def for_job(names: list[str], connections: dict[str, dict]) -> dict[str, str]:
    """What a job needs and can't find itself: passwords from variables, those that were typed, and where files are."""
    take_environment()
    out = {k: v for n in names if (v := _from_environment.get(k := VARIABLE + variable(n))) is not None}
    out |= {k: v for n in names if (v := os.environ.get(k := FILE + variable(n)))}
    for name in names:
        held = _typed.get(name)
        if held and name in connections and held[0] == server_of(connections[name]):
            out[f"typed {name}"] = json.dumps(held)
    return out


def given(passed: dict[str, str]) -> None:
    """In a job: take over what `for_job` sent through its input."""
    for key, value in passed.items():
        if key.startswith("typed "):
            _typed[key.removeprefix("typed ")] = tuple(json.loads(value))
        elif key.startswith(FILE):
            _files[key] = value
        else:
            _from_environment[key] = value


# ---- keeping it out of texts


def scrub(text: str, connection: dict, password: str = "") -> str:
    """A message without the password, the user and the address, also not in another spelling."""
    spelled = set()
    if password:
        raw = password.encode()
        spelled = {
            password,
            urllib.parse.quote(password),
            urllib.parse.quote(password, safe=""),
            urllib.parse.quote_plus(password),
            base64.b64encode(raw).decode(),
            base64.b64encode(f"{connection.get('user', '')}:{password}".encode()).decode(),
            json.dumps(password)[1:-1],
            json.dumps(password, ensure_ascii=False)[1:-1],
            repr(password)[1:-1],
            password.replace("'", "''"),
            password.replace("\\", "\\\\").replace("'", "\\'"),
            raw.hex(),
        }
    for secret in sorted(spelled, key=len, reverse=True):
        # A very short one stands inside ordinary words, too. It only counts where it stands alone.
        found = re.escape(secret) if len(secret) > 3 else rf"(?<!\w){re.escape(secret)}(?!\w)"
        text = re.sub(found, "[password]", text)
    for part, called in ((connection.get("address"), "[address]"), (connection.get("user"), "[user]")):
        if part:
            text = re.sub(rf"(?<![\w]){re.escape(str(part))}(?![\w])", called, text)
    # The address behind the name, as the drivers write it.
    return re.sub(r"\((?:\d{1,3}(?:\.\d{1,3}){3}|[0-9a-fA-F:]*:[0-9a-fA-F:]+)\)", "", text)
