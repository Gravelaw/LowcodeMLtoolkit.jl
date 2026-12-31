"""Connections to databases: the user's own list, what was found out about each, and which project may use one.

Address, database and user stand in `connections.toml` in the user's folder, never in a project. A project holds only
the name and the kind. A project that came from somebody else and names "shop" does not get the "shop" of this computer:
it asks once (`require`).
"""

from __future__ import annotations

import contextlib
import ipaddress
import json
import os
import re
import ssl
import tomllib
import urllib.parse
from pathlib import Path

import tomli_w

from . import data, passwords
from .extras import how_to_install
from .own_code import home_folder
from .portable import PipelineError
from .project import Store, check_name, digest, file_lock, now, read_json, write_atomic, write_json
from .sources import KINDS

ENCRYPTION = {
    "checked": "On, and the server proves who it is",
    "unchecked": "On, but anybody could pretend to be the server",
    "off": "Off, only for a server on this computer",
}
KEEP = ("store", "ask")
FIELDS = (
    "kind",
    "address",
    "port",
    "database",
    "folder",
    "user",
    "encryption",
    "certificate",
    "certificate_name",
    "proxy",
    "keep",
)


def folder() -> Path:
    """The user's folder, closed to others when this makes it."""
    home = home_folder()
    if not home.exists():
        home.mkdir(parents=True, mode=0o700)
    return home


def _file() -> Path:
    return home_folder() / "connections.toml"


def load() -> dict[str, dict]:
    """All connections by name, each with its name inside."""
    path = _file()
    if not path.is_file():
        return {}
    try:
        found = tomllib.loads(path.read_text(encoding="utf-8"))
        return {name: _whole(name, entry) for name, entry in found.items()}
    except (tomllib.TOMLDecodeError, UnicodeDecodeError, AttributeError) as error:
        raise PipelineError(
            f"{path} can't be read: {type(error).__name__}. Correct it or delete it.", "unreadable"
        ) from error


def _whole(name: str, entry: dict) -> dict:
    return {
        "name": name,
        "encryption": "checked",
        "keep": "store",
        **{k: v for k, v in entry.items() if k in FIELDS},
    }


def _write(change) -> None:
    path = folder() / "connections.toml"
    with file_lock(path.with_name(".connections.lock")):
        entries = load()
        change(entries)
        kept = {n: {k: e[k] for k in FIELDS if e.get(k) not in (None, "")} for n, e in entries.items()}
        write_atomic(path, tomli_w.dumps(kept))
        if os.name != "nt":
            path.chmod(0o600)


def get(name: str) -> dict:
    known = load()
    if name not in known:
        names = ", ".join(known) or "none yet"
        raise PipelineError(
            f"There is no connection named '{name}' on this computer. Connections: {names}.", "not_found"
        )
    return known[name]


def on_this_computer(address: str) -> bool:
    if address.lower() in ("localhost", ""):
        return True
    try:
        return ipaddress.ip_address(address.strip("[]")).is_loopback
    except ValueError:
        return False


def places(connection: dict, table: dict, found: dict) -> dict:
    """What a table of a server is recognised by, whoever reads it and by whichever way: `own` is the table itself, and
    `all` also those whose rows it shows, see `behind` in `source_helper`. No name of a server or table stands in it."""
    kind, address = connection["kind"], connection.get("address") or ""
    address = "localhost" if on_this_computer(address) else address.lower()
    inside = (
        connection.get("database") if kind != "clickhouse" else None
    )  # there it is the first part of the name
    if kind == "delta":  # one table can lie in the folders of several connections
        key = f"{data.SERVER}{digest([kind, os.path.normcase(os.path.realpath(found['place']))], 16)}/table"
        return {"own": [key], "all": [key]}
    servers = [digest([kind, address, connection.get("port"), inside], 16)]
    servers += [digest([kind, found["whose"]], 16)] if found.get("whose") else []

    def keys(schema: str, name: str) -> list[str]:
        return [f"{data.SERVER}{s}/{digest([schema, name], 16)}" for s in servers]

    own, behind = keys(table["schema"], table["name"]), found.get("behind")
    more = [k for t in behind or [] for k in keys(*t)] + [
        f"{data.SERVER}{s}/*" for s in servers if behind is None
    ]
    parts = {"parts": True} if found.get("parts") else {}
    return {"own": own, "all": list(dict.fromkeys([*own, *more])), **parts}


def checked(connection: dict) -> dict:
    """A connection with every field in order, or what is wrong with it."""
    out = {k: v.strip() if isinstance(v := connection.get(k), str) else v for k in FIELDS}
    out["name"] = check_name(str(connection.get("name") or ""), "name for a connection")
    if out["kind"] not in KINDS:
        raise PipelineError(f"Choose the kind of database: {', '.join(k['label'] for k in KINDS.values())}.")
    kind = KINDS[out["kind"]]
    if "folder" in kind["fields"]:
        return _checked_folder(out)
    out["folder"] = None
    address = str(out["address"] or "")
    if not address:
        raise PipelineError("Type the address of the server.", "field", [{"field": "address"}])
    if re.search(r"[\s/@?#'\"\\]", address):
        raise PipelineError(
            "The address is only the name or number of the server, such as db.example.org.",
            "field",
            [{"field": "address"}],
        )
    out["address"] = address.strip("[]")
    try:
        out["port"] = int(out["port"] or kind["port"])
        if not 0 < out["port"] < 65536:
            raise ValueError
    except (TypeError, ValueError):
        raise PipelineError("The port is a number from 1 to 65535.", "field", [{"field": "port"}]) from None
    for field, called in (("database", "database"), ("user", "user")):
        if field in kind["fields"] and not out[field]:
            called = (
                "service (Oracle has no other name for a database)"
                if out["kind"] == "oracle" and field == "database"
                else called
            )
            raise PipelineError(f"Type the name of the {called}.", "field", [{"field": field}])
        if any(ord(c) < 32 for c in out[field] or ""):
            raise PipelineError(
                f"The name of the {called} has a character that can't be used.", "field", [{"field": field}]
            )
    out["encryption"] = out["encryption"] or "checked"
    out["keep"] = out["keep"] or "store"
    if out["encryption"] not in ENCRYPTION or out["keep"] not in KEEP:
        raise PipelineError(
            f"Encryption is one of {', '.join(ENCRYPTION)}, and keep one of {', '.join(KEEP)}."
        )
    if out["encryption"] == "off" and (out["proxy"] or not on_this_computer(out["address"])):
        raise PipelineError(
            "Without encryption, everybody on the way could read the password and the data. It can only be off for a "
            "server on this computer.",
            "field",
            [{"field": "encryption"}],
        )
    if out["certificate"] and not Path(out["certificate"]).is_file():
        raise PipelineError("There is no such file with a certificate.", "field", [{"field": "certificate"}])
    if out["proxy"]:
        if not kind.get("web"):
            raise PipelineError(
                f"{kind['label'].split(' or ')[0]} can't be reached through a web proxy.",
                "field",
                [{"field": "proxy"}],
            )
        proxy = urllib.parse.urlsplit(out["proxy"])
        if proxy.scheme != "http" or not proxy.hostname or proxy.username:
            raise PipelineError(
                "Write the proxy as http://name:port, without a password.", "field", [{"field": "proxy"}]
            )
    return out


def _checked_folder(out: dict) -> dict:
    folder = Path(str(out["folder"] or "")).expanduser()
    if not out["folder"] or not folder.is_absolute():
        raise PipelineError("Type the whole path of the folder.", "field", [{"field": "folder"}])
    if not folder.is_dir():
        raise PipelineError(f"There is no folder {folder}.", "field", [{"field": "folder"}])
    kept = {"kind": out["kind"], "name": out["name"], "folder": str(folder.resolve())}
    return {**dict.fromkeys(FIELDS), **kept, "keep": "ask", "encryption": "checked"}


def save(connection: dict, password: str | None = None, before: str | None = None) -> dict:
    """Add a connection or change one. `before` is its name until now, and None for a new one.

    Without a password the one that is kept stays, unless the server or the user is another one now: then it is asked
    again."""
    new = checked(connection)
    known = load()
    if before is not None and before not in known:
        raise PipelineError(f"There is no connection named '{before}' any more.", "not_found")
    if before is not None and before != new["name"]:
        raise PipelineError(
            "A connection keeps its name, because projects know it by that name.",
            "field",
            [{"field": "name"}],
        )
    others = {n for n in known if n != before}
    if new["name"] in others:
        raise PipelineError(
            f"You have a connection named '{new['name']}' already.", "exists", [{"field": "name"}]
        )
    if twin := next((n for n in others if passwords.variable(n) == passwords.variable(new["name"])), None):
        raise PipelineError(
            f"'{new['name']}' is too close to '{twin}': the variable with its password would have the same name.",
            "exists",
            [{"field": "name"}],
        )
    if password is not None:
        if any(c in password for c in "\0\r\n"):
            raise PipelineError("A password can't have line breaks.", "field", [{"field": "password"}])
        passwords.forget(new["name"])
        if new["keep"] == "store":
            passwords.keep(new, password)
        else:
            passwords.typed(new, password)
        passwords.allow(new, password)
    elif before is not None and new["keep"] != known[before]["keep"]:
        with contextlib.suppress(PipelineError):
            held = passwords.find(new)[0]
            passwords.forget(new["name"])
            passwords.keep(new, held) if new["keep"] == "store" else passwords.typed(new, held)
    _write(lambda entries: entries.update({new["name"]: new}))
    return shown(new)


def remove(name: str) -> dict:
    get(name)
    _write(lambda entries: entries.pop(name, None))
    passwords.forget(name, server=True)
    return {"removed": name}


def shown(connection: dict) -> dict:
    """What a page may see: everything but the password, and whether there is one."""
    try:
        where = passwords.find(connection)[1]
    except PipelineError as error:
        where = None if error.code == "password_needed" else "file"
    label = (
        KINDS[connection["kind"]]["label"] if connection.get("kind") in KINDS else str(connection.get("kind"))
    )
    return {**connection, "label": label, "password": where}


def listed() -> list[dict]:
    return [shown(c) for c in load().values()]


def brief() -> list[dict]:
    """What a page needs to list the connections of this user."""
    return [
        {"name": n, "label": KINDS[c["kind"]]["label"], "database": c.get("database") or c.get("folder")}
        for n, c in load().items()
    ]


def names() -> list[dict]:
    """Names and kinds only, for assistants."""
    return [{"name": n, "kind": c["kind"]} for n, c in load().items()]


def give_password(name: str, password: str) -> dict:
    """A password that was asked for, or a new one after the old was refused."""
    connection = get(name)
    if not password or any(c in password for c in "\0\r\n"):
        raise PipelineError("Type the password.", "field", [{"field": "password"}])
    passwords.forget(name)
    (passwords.keep if connection["keep"] == "store" else passwords.typed)(connection, password)
    passwords.allow(connection, password)
    return shown(connection)


def needed(store: Store, kind: str, params: dict) -> list[str]:
    """The connections whose passwords a background job of this kind needs."""
    if kind == "copy_table" and params.get("connection"):
        return [params["connection"]]
    if kind in ("query", "save_query"):
        from . import across

        return across.connections_in(str(params.get("sql") or ""))
    if kind == "refresh_pipeline":
        from . import pipelines

        with contextlib.suppress(PipelineError):
            return pipelines.connections_of(store, params["name"])
    if kind == "update_copy":
        from .data import table_meta

        with contextlib.suppress(PipelineError):  # the job itself says what is wrong
            return [table_meta(store, params["table"])["options"]["remote"]["connection"]]
    return []


def keep_certificate(text: str) -> str:
    """Keep the certificate file of a server in the user's folder, and return its path. Only certificates are taken."""
    try:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.load_verify_locations(cadata=text)
    except (ssl.SSLError, ValueError, UnicodeEncodeError):
        context = None
    if context is None or not context.get_ca_certs() or "PRIVATE KEY" in text:
        raise PipelineError(
            "This file holds no certificate that can check a server. It begins with BEGIN CERTIFICATE.",
            "field",
            [{"field": "certificate"}],
        )
    place = folder() / "certificates" / f"{digest(text, 16)}.pem"
    place.parent.mkdir(exist_ok=True)
    write_atomic(place, text)
    return str(place)


def from_page(connection: dict) -> dict:
    """A connection as a page sends it. A page can hand over the text of a certificate, but can't name a file."""
    out = {k: v for k, v in connection.items() if k in (*FIELDS, "name")}
    known = {c.get("certificate") for c in load().values()}
    text = connection.get("certificate_text")
    if text:
        out["certificate"] = keep_certificate(str(text))
    elif out.get("certificate") and out["certificate"] not in known:
        raise PipelineError("A page can't name a file with a certificate. Choose the file.", "forbidden")
    return out


# ---- the first five minutes


def parse_address(address: str) -> dict:
    """The fields of an address such as postgresql://reader:pw@db.example.org:5432/sales?sslmode=require."""
    refusal = PipelineError(
        "This is not a connection address. It looks like postgresql://user:password@db.example.org:5432/sales.",
        "field",
    )
    try:
        parts = urllib.parse.urlsplit(address.strip())
        port = parts.port
    except ValueError:
        raise refusal from None
    kinds = {"postgresql": "postgresql", "postgres": "postgresql", "timescaledb": "postgresql"}
    kinds |= {"oracle": "oracle", "influxdb": "influxdb", "influxdb3": "influxdb"}
    kinds |= dict.fromkeys(("clickhouse", "clickhouses", "clickhousedb", "https", "http"), "clickhouse")
    kind = kinds.get(parts.scheme.lower())
    if not kind or not parts.hostname:
        raise refusal
    asked = dict(urllib.parse.parse_qsl(parts.query))
    if kind == "clickhouse" and port in (9000, 9440):  # the ports of ClickHouse's own protocol
        port = 8443 if port == 9440 else 8123
    out = {
        "kind": kind,
        "address": parts.hostname,
        "port": port or KINDS[kind]["port"],
        "database": urllib.parse.unquote(parts.path.strip("/"))
        or asked.get("dbname")
        or asked.get("database"),
        "user": urllib.parse.unquote(parts.username or "") or asked.get("user"),
        "password": urllib.parse.unquote(parts.password or "") or asked.get("password"),
    }
    return {k: v for k, v in out.items() if v}


def message(kind: str = "postgresql") -> str:
    """A text for the person who runs the database, that asks for all that is needed."""
    known = KINDS[kind]
    if kind == "delta":
        return (
            "Hello,\n\nI would like to read your Delta Lake tables with Ithax-ML, a program on my computer. It only reads, and "
            "copies the tables that I choose.\n\nPlease tell me the folder on the network drive where they lie, and give my "
            "account the right to read it. The right to write is not needed.\n\nThank you!"
        )
    label = known["label"].split(" or ")[0]
    how = _HOW[kind]
    if kind == "influxdb":
        wanted = "four things: address, port, name of the database and a token"
    else:
        named = "service name" if kind == "oracle" else "name of the database"
        wanted = f"five things: address, port, {named}, user and password"
    port = _PORTS.get(kind, "")
    secret, account = known["secret"].lower(), "A token" if kind == "influxdb" else "An account"
    return (
        f"Hello,\n\nI would like to read tables from our {label} database with Ithax-ML, a program on my computer. It only "
        f"reads, and copies the tables that I choose.\n\nPlease send me {wanted}.{port} Please send the "
        f"{secret} by another way than the rest.\n\n{account} that may only read is best. For example:\n\n"
        f"{how}\n\nIf the server has a certificate of your own, please send me its certificate file, too.\n\nThank you!"
    )


_PORTS = {
    "clickhouse": " Please send the port for HTTPS, usually 8443.",
    "oracle": " Please send the port with TLS (TCPS), often 2484. Oracle's own network encryption is not enough.",
}
_HOW = {
    "postgresql": (
        "  CREATE ROLE ithax_reader LOGIN PASSWORD '...';\n"
        "  GRANT pg_read_all_data TO ithax_reader;   -- version 14 or later; or GRANT SELECT on single tables\n"
        "  ALTER ROLE ithax_reader SET default_transaction_read_only = on;"
    ),
    "clickhouse": (
        "  CREATE USER ithax_reader IDENTIFIED BY '...' SETTINGS readonly = 1;\n"
        "  GRANT SELECT ON sales.* TO ithax_reader;   -- the database that I need"
    ),
    "oracle": (
        '  CREATE USER ithax_reader IDENTIFIED BY "...";\n'
        "  GRANT CREATE SESSION TO ithax_reader;\n"
        "  GRANT READ ON sales.orders TO ithax_reader;   -- each table that I need; READ can't lock rows, SELECT can"
    ),
    "influxdb": (
        '  influxdb3 create token --permission "db:sales:read" --name ithax-reader   # InfluxDB 3 Enterprise\n'
        "  InfluxDB 3 Core has only tokens that may do everything."
    ),
}


# ---- which project may use a connection


def _allowed_file() -> Path:
    return home_folder() / "allowed-connections.json"


def key_of(store: Store) -> str:
    """This project in this place. A copy of it is another one, because it may come from somebody else."""
    return f"{store.path}|{store.manifest().get('created', '')}"


def _allowed() -> dict:
    try:
        return read_json(_allowed_file()) if _allowed_file().is_file() else {}
    except ValueError:  # damaged: nothing is allowed
        return {}


def allow(store: Store, name: str, tables: list[str]) -> None:
    """The user's own yes: this project may read these tables."""
    server = passwords.source_of(get(name))
    folder()
    with file_lock(_allowed_file().with_name(".allowed-connections.lock")):
        known = _allowed()
        mine = known.setdefault(key_of(store), {}).get(name) or {}
        before = mine.get("tables", []) if mine.get("server") == server else []
        known[key_of(store)][name] = {"tables": sorted({*before, *tables}), "server": server, "time": now()}
        write_json(_allowed_file(), known)


def forget_project(key: str) -> None:
    """The project is deleted, so nobody has to know which tables it read."""
    if key not in _allowed():
        return
    with file_lock(_allowed_file().with_name(".allowed-connections.lock")):
        write_json(_allowed_file(), {k: v for k, v in _allowed().items() if k != key})


def move_project(key: str, new: str) -> None:
    """The project has another folder now, and may read the same tables as before."""
    if key not in _allowed():
        return
    with file_lock(_allowed_file().with_name(".allowed-connections.lock")):
        write_json(_allowed_file(), {new if k == key else k: v for k, v in _allowed().items()})


def consent(store: Store, wanted: list[dict]) -> None:
    """The yes to what `require` asked, as its details name it."""
    for name in dict.fromkeys(w["connection"] for w in wanted):
        allow(store, name, [w["table"] for w in wanted if w["connection"] == name])


def require(store: Store, name: str, tables: list[str]) -> None:
    """Refuse with a question when this project was not allowed to read these tables on this computer."""
    held = _allowed().get(key_of(store), {}).get(name) or {}
    server = passwords.source_of(get(name))
    missing = [t for t in tables if t not in held.get("tables", []) or held.get("server") != server]
    if missing:
        what = f"{len(missing)} tables" if len(missing) > 1 else "a table"
        raise PipelineError(
            f"This project wants to read {what} from {name}: {', '.join(missing[:10])}. Is that all right?",
            "connection_consent",
            [{"connection": name, "table": t} for t in missing],
        )


# ---- what went wrong, in words

_WORDS = {
    "password": "{name} refused the password. It may have been changed.",
    "certificate": "{name} could not prove who it is: its certificate is not known here. Ask for the certificate file, and "
    "name it under Encryption.",
    "certificate_name": "The certificate of {name} is made out to another address. Check the address, or type the name on "
    "the certificate under Encryption.",
    "certificate_file": "The certificate file of {name} is gone. Choose it again under Encryption.",
    "no_encryption": "{name} does not answer with encryption on this port. Ask for the port that is encrypted.",
    "not_let_in": "{name} does not let this user in from this computer. Ask the person who runs it to allow it.",
    "unknown_host": "No server with the address of {name} was found. Check the address. Is the VPN on?",
    "refused": "The server is there, but nothing answers on the port of {name}. Check the port, or ask whether the database "
    "runs.",
    "no_answer": "{name} did not answer. Is the VPN on? If so, a firewall may be in the way.",
    "too_many": "{name} has no free place for another connection. Try again in a few minutes.",
    "no_database": "{name} has no database of this name. Check the name of the database.",
    "slow": "{name} took too long and was stopped. Choose fewer rows, or try again later.",
    "stopped": "Stopped. Nothing was copied.",
    "replica": "{name} is a copy that had to go on with its own work and stopped this. Try again.",
    "rights": "This account of {name} may not read this. Ask the person who runs the database for the right to read it.",
    "no_table": "{name} has no such table any more, or this account may not see it.",
    "no_column": "{name} no longer has a column that is used here: {text}.",
    "no_columns": "Tick at least one column.",
    "lost": "The connection to {name} broke. Nothing was changed here. Try again.",
    "disk": "There is not enough free space on this disk. Free some space, or choose fewer rows.",
    "disk_there": "{name} ran out of space for this on its side. Choose fewer rows, or tell the person who runs it.",
    "memory": "Copying from {name} needed more than 1 GB of memory. Choose fewer columns.",
    "memory_there": "{name} ran out of memory for this. Choose fewer columns or rows.",
    "proxy": "The web proxy for {name} did not let the connection through. Check the proxy.",
    "redirect": "{name} sent us on to another address. This is not followed, because the password was typed for this one.",
    "not_this_kind": "What answers there is not the kind of database that you chose. For ClickHouse, use its port for HTTP, "
    "usually 8443, and for InfluxDB 3 usually 8181.",
    "missing_extra": "Reading this kind of database needs one more package. {install}",
    "extra_version": "A package for {name} does not fit the DuckDB that is installed. {install}",
    "own_encryption": "{name} asks for Oracle's own network encryption, or is older than version 12.1. Neither can be used "
    "here. Ask for a port with TLS (TCPS), often 2484.",
    "no_folder": "The folder of {name} is not there. Is the drive connected?",
    "no_version": "This version of the table is no longer there. Older versions are deleted at the source after a while. "
    "Choose another one.",
    "outside_folder": "The list of this table names files outside of its own folder. They are not read, because a table from "
    "somebody else could bring in any file that way.",
    "files_gone": "Files of this version of the table are gone. They are deleted at the source after a while. Choose a newer "
    "version.",
    "shorter": "{name} does not read such a long time in one go. Choose a shorter period.",
    "helper": "The part that talks to {name} ended without a word. Try again.",
    "large": "{name} sent more than 2 GB, so this was stopped. Nothing was kept. Choose fewer rows or columns, or read all of "
    "it on purpose.",
    "moment": "Somebody is changing the tables of {name} just now. Try again in a few seconds.",
    "nan": "{name} sent a number that can't be read.",
}


def problem(name: str, code: str, text: str = "") -> PipelineError:
    if code == "server":
        return PipelineError(f"{name} answered: {text.strip()[:500]}", "source")
    install = ""
    if "extra" in code:  # `text` names the one that is missing. Without one, all is installed again
        packages = {"oracle": "oracledb", "delta": "duckdb-core-ext-delta"}
        extra = (text or "postgres") if code == "missing_extra" else None
        install = how_to_install(packages.get(text, "duckdb-core-ext-postgres"), extra)
    words = _WORDS.get(code, _WORDS["lost"]).format(name=name, text=text[:200].strip(), install=install)
    codes = {
        "password": "password_refused",
        "memory": "memory",
        "no_column": "column_missing",
        "stopped": "stopped",
        "large": "large",
    }
    return PipelineError(words, codes.get(code, "source"), [{"connection": name, "reason": code}])


def tested(name: str, found: dict) -> dict:
    """What the test of a connection says. It never says "safe": what functions on the server do stays hidden."""
    count = found["tables"]
    says, warns = [f"Connected. {count:,} {'table' if count == 1 else 'tables'}."], []
    if found.get("unknown_rights"):
        warns.append(
            "InfluxDB does not say what this token may do. Ithax-ML only reads, but a token that may only read is better."
        )
    elif found["admin"]:
        warns.append(
            "This token can do anything on the server: InfluxDB 3 Core has no others. Ithax-ML only reads. Keep the token "
            "as safe as the password of an administrator."
            if found.get("token")
            else "This account can do anything on the server. Ithax-ML only reads, but ask for a smaller account."
        )
    elif found["changes"]:
        names, many = found["changes"], len(found["changes"])
        more = f" and {many - 5:,} more" if many > 5 else ""
        warns.append(
            f"This account could change {many:,} {'table' if many == 1 else 'tables'}: {', '.join(names[:5])}{more}. "
            "Ithax-ML only reads, but an account that may only read is better."
        )
    if found["creates_in"] and not found["admin"]:
        warns.append(f"This account could make new tables in {', '.join(found['creates_in'][:5])}.")
    if not warns:
        says.append("Nothing found that this account could change.")
    if not count:
        warns.append("This account sees no tables. Ask for the right to read them.")
    return {
        "connection": name,
        "version": found["version"],
        "tables": count,
        "admin": found["admin"],
        "changes": found["changes"][:200],
        "says": " ".join(says),
        "warns": warns,
    }


def rights(found: dict) -> str:
    """The rights of an account in one text, to see whether they changed since the last run."""
    return json.dumps([found["admin"], sorted(found["changes"]), sorted(found["creates_in"])])
