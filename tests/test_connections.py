"""Connections, passwords and copies without a real database: a stand-in answers. Real ones: test_databases.py."""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import os
import shutil
import socket
import ssl
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from conftest import PATIENCE, until
from standin import StandIn

import lowcodeml as lc
from lowcodeml import connections, data, passwords, remote, source_helper
from lowcodeml.actions import run_action
from lowcodeml.cli import main
from lowcodeml.jobs import FINISHED, JobRunner, get_job
from lowcodeml.portable import PipelineError
from lowcodeml.sources import Rule, checked, looks_personal, period

PASSWORD = "rd 'q\"%@é/pw"  # as awkward as people make them


class Store:
    """A password store of the system."""

    def __init__(self):
        self.held: dict = {}

    def set_password(self, service, name, value):
        self.held[service, name] = value

    def get_password(self, service, name):
        return self.held.get((service, name))

    def delete_password(self, service, name):
        del self.held[service, name]


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("ITHAX_ML_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(passwords, "_typed", {})
    monkeypatch.setattr(passwords, "_files", {})
    monkeypatch.setattr(passwords, "_from_environment", {})
    monkeypatch.setattr(passwords, "SECRETS", tmp_path / "secrets")
    monkeypatch.setattr(
        passwords, "_store", lambda: (None, "This computer has no password store that is open.")
    )
    yield tmp_path / "home"
    remote.close_all()


@pytest.fixture
def store(monkeypatch):
    held = Store()
    monkeypatch.setattr(passwords, "_store", lambda: (held, "Windows"))
    return held


@pytest.fixture
def server():
    made = StandIn(PASSWORD)
    yield made
    made.close()


@pytest.fixture
def shop(server):
    connections.save(server.connection(), PASSWORD)
    return server


@pytest.fixture
def project(tmp_path):
    return lc.create(tmp_path / "project")


def refusal(code: str):
    return pytest.raises(PipelineError, check=lambda e: e.code == code)


# ---- the list of connections


def test_a_connection_is_kept_without_its_password(shop, home):
    text = (home / "connections.toml").read_text(encoding="utf-8")
    assert "127.0.0.1" in text and PASSWORD not in text and "password" not in text
    assert connections.names() == lc.databases() == [{"name": "shop", "kind": "clickhouse"}]
    if os.name != "nt":
        assert stat.S_IMODE((home / "connections.toml").stat().st_mode) == 0o600
        assert stat.S_IMODE(home.stat().st_mode) == 0o700


@pytest.mark.parametrize(
    ("change", "field"),
    [
        ({"address": ""}, "address"),
        ({"address": "db.example.org/sales"}, "address"),
        ({"port": "70000"}, "port"),
        ({"kind": "postgresql", "user": None, "database": "d"}, "user"),
        ({"kind": "postgresql", "database": None}, "database"),
        ({"address": "db.example.org"}, "encryption"),  # it is off, and this is another computer
        ({"encryption": "checked", "certificate": "/nowhere.pem"}, "certificate"),
        ({"encryption": "checked", "proxy": "http://me:pw@proxy:80"}, "proxy"),
    ],
)  # fmt: skip
def test_what_is_wrong_is_said_at_its_field(server, change, field):
    with refusal("field") as error:
        connections.save(server.connection(**change), "x")
    assert error.value.details == [{"field": field}]


def test_names_that_share_a_variable_are_refused(shop, server):
    with refusal("exists"):
        connections.save(server.connection(), "x")
    connections.save(server.connection(name="my shop"), "x")
    with refusal("exists"):
        connections.save(server.connection(name="my-shop"), "x")


def test_addresses_are_read(server):
    found = connections.parse_address("postgresql://re%40der:p%2Fw@db.example.org/sales?sslmode=require")
    assert found == {
        "kind": "postgresql", "address": "db.example.org", "port": 5432, "database": "sales", "user": "re@der",
        "password": "p/w",
    }  # fmt: skip
    assert connections.parse_address("clickhouse://db:9440")["port"] == 8443
    for wrong in ("db.example.org", "mysql://db/x", "postgresql://db:port/x", ""):
        with refusal("field"):
            connections.parse_address(wrong)
    for kind in ("postgresql", "clickhouse"):
        assert "may only read" in connections.message(kind)


# ---- passwords


def test_the_order_in_which_a_password_is_looked_for(shop, store, tmp_path, monkeypatch):
    connection = connections.get("shop")
    passwords.forget("shop")
    with refusal("password_needed"):
        passwords.find(connection)
    passwords.keep(connection, "from the store")
    assert passwords.find(connection)[:2] == ("from the store", "store")
    monkeypatch.setenv("ITHAX_ML_PASSWORD_SHOP", "from a variable")
    assert passwords.find(connection)[:2] == ("from a variable", "variable")
    assert "ITHAX_ML_PASSWORD_SHOP" not in os.environ, "nothing that starts later inherits it"
    file = tmp_path / "pw.txt"
    file.write_text("from a file\n", encoding="utf-8", newline="")
    file.chmod(0o644)
    monkeypatch.setenv("ITHAX_ML_PASSWORD_FILE_SHOP", str(file))
    text, where, warnings = passwords.find(connection)
    assert (text, where) == ("from a file", "file")
    assert bool(warnings) == (os.name != "nt")
    assert not [k for k in passwords.clean_environment() if "ITHAX_ML_PASSWORD" in k]


def test_a_password_goes_only_to_the_server_it_was_typed_for(shop, store, server):
    connections.save(server.connection(keep="store"), PASSWORD, before="shop")
    assert connections.shown(connections.get("shop"))["password"] == "store"
    moved = connections.save(server.connection(keep="store", port=server.port + 1), before="shop")
    assert moved["password"] is None
    with refusal("password_needed") as error:
        remote.list_tables("shop")
    assert "changed" in str(error.value)


@pytest.mark.parametrize("change", ["port", "user"])
@pytest.mark.parametrize("place", ["variable", "file"])
def test_a_password_from_outside_goes_to_another_server_only_when_typed(
    server, home, tmp_path, monkeypatch, place, change
):
    if place == "variable":
        monkeypatch.setenv("ITHAX_ML_PASSWORD_SHOP", PASSWORD)
    else:
        file = tmp_path / "pw.txt"
        file.write_text(PASSWORD, encoding="utf-8")
        file.chmod(0o600)
        monkeypatch.setenv("ITHAX_ML_PASSWORD_FILE_SHOP", str(file))
    remote.test(server.connection())
    assert not (home / "password-servers.json").exists(), "one that is only tried leaves no note"
    connections.save(server.connection())
    assert connections.shown(connections.get("shop"))["password"] == place
    server.asked.clear()
    path = home / "connections.toml"  # by hand, as somebody else could
    if change == "port":
        path.write_text(path.read_text().replace(f"port = {server.port}", "port = 1"))
    else:
        path.write_text(path.read_text().replace('user = "reader"', 'user = "writer"'))
    assert connections.get("shop")[change] != server.connection()[change]
    with refusal("password_needed") as error:
        remote.list_tables("shop")
    assert f"The one in the {place} was meant for another server" in str(error.value)
    assert server.asked == [], "no server heard of it"
    connections.give_password("shop", "another one")
    assert passwords.find(connections.get("shop"))[:2] == ("another one", "asked")
    connections.give_password("shop", PASSWORD)
    assert passwords.find(connections.get("shop"))[:2] == (PASSWORD, place)
    assert PASSWORD not in (home / "password-servers.json").read_text()
    (home / "password-servers.json").write_text("{")
    passwords.forget("shop")
    with refusal("password_needed"):
        passwords.find(connections.get("shop"))


def test_a_removed_connection_takes_its_password_along(shop, store):
    connections.give_password("shop", "x")
    passwords.keep(connections.get("shop"), "x")
    run_action(None, "remove_connection", {"connection": "shop"})
    assert store.held == {} and connections.load() == {} and passwords._typed == {}


def test_a_computer_without_a_store_says_what_to_do(server):
    with refusal("no_store") as error:
        connections.save(server.connection(keep="store"), "x")
    assert "ITHAX_ML_PASSWORD_FILE_SHOP" in str(error.value) and connections.load() == {}


def test_only_the_stores_of_the_systems_are_used(monkeypatch):
    """An add-on for keyring may write plain files."""
    monkeypatch.undo()
    keyring = pytest.importorskip("keyring")
    from keyring.backends import null

    keyring.set_keyring(null.Keyring())
    found, called = passwords._store()
    assert not isinstance(found, null.Keyring), called


def test_a_missing_package_keeps_the_parts_that_are_there(monkeypatch, tmp_path):
    monkeypatch.undo()
    (tmp_path / "uv-receipt.toml").write_text(
        '[tool]\nrequirements = [{ name = "ithax-ml", extras = ["mcp"] }]\n', encoding="utf-8"
    )
    monkeypatch.setattr(sys, "prefix", str(tmp_path))
    monkeypatch.setitem(sys.modules, "keyring", None)
    assert 'uv tool install "ithax-ml[databases,mcp]"' in passwords._store()[1]
    assert 'uv tool install "ithax-ml[mcp,postgres]"' in str(connections.problem("shop", "missing_extra"))
    assert 'uv tool install --reinstall "ithax-ml[mcp]"' in str(connections.problem("shop", "extra_version"))


# ---- what goes wrong


def test_faults_are_told_apart(shop, server, monkeypatch):
    def said(password=PASSWORD, **change) -> str:
        with pytest.raises(PipelineError) as error:
            remote.test(server.connection(**change), password)
        assert PASSWORD not in str(error.value) and "127.0.0.1" not in str(error.value)
        return str(error.value)

    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        closed = free.getsockname()[1]
        assert "nothing answers on the port" in said(port=closed) or sys.platform != "linux"
    assert "refused the password" in said("wrong")
    assert "no server" in said(address="db.invalid", encryption="checked").lower() or "VPN" in said(
        address="db.invalid", encryption="checked"
    )
    assert "encryption" in said(encryption="unchecked")
    server.said = f"Code: 999. DB::Exception: {PASSWORD} for reader at 127.0.0.1 is odd"
    assert "[password] for [user] at [address] is odd" in said()
    server.said, server.moved = None, "http://127.0.0.1:1/"
    assert "another address" in said()


def test_a_right_to_change_is_a_warning(server):
    server.grants = "GRANT SELECT, INSERT ON shop.* TO reader"
    found = remote.test(server.connection(), PASSWORD)
    assert found["tables"] == 4 and "Nothing found" in found["says"], "an account that may only read"
    server.readonly = "0"
    found = remote.test(server.connection(), PASSWORD)
    assert "could change 1 table: shop.*" in found["warns"][0] and "Nothing found" not in found["says"]
    server.grants = "GRANT ALL ON *.* TO reader WITH GRANT OPTION"
    assert remote.test(server.connection(), PASSWORD)["admin"]


@contextlib.contextmanager
def web_proxy():
    """A web proxy that only passes bytes on. Gives its address and the first line of each connection."""
    seen, listening = [], socket.create_server(("127.0.0.1", 0))

    def pump(a, b):
        with contextlib.suppress(OSError):
            while data := a.recv(65536):
                b.sendall(data)
            b.shutdown(socket.SHUT_WR)

    def serve():
        with contextlib.suppress(OSError):
            while True:
                near, _ = listening.accept()
                head = b""
                while b"\r\n\r\n" not in head:
                    head += near.recv(4096)
                seen.append(head.split(b"\r\n")[0].decode())
                host, port = seen[-1].split()[1].split(":")
                far = socket.create_connection((host, int(port)))
                near.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
                for pair in ((near, far), (far, near)):
                    threading.Thread(target=pump, args=pair, daemon=True).start()

    threading.Thread(target=serve, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{listening.getsockname()[1]}", seen
    finally:
        listening.close()


def test_a_test_that_still_connects_can_be_stopped(home):
    with socket.create_server(("127.0.0.1", 0)) as silent:
        asked = {
            "name": "shop",
            "kind": "clickhouse",
            "address": "127.0.0.1",
            "port": silent.getsockname()[1],
        }
        asked |= {"database": None, "user": "reader", "encryption": "off", "keep": "ask"}
        caught = []

        def ask():
            try:
                remote.test(asked, PASSWORD)
            except PipelineError as error:
                caught.append(error)

        asking = threading.Thread(target=ask)
        asking.start()
        silent.accept()
        started = time.monotonic()
        remote.stop("shop")
        asking.join(PATIENCE)
    assert caught[0].code == "stopped" and time.monotonic() - started < 10


def certificates(folder: Path) -> ssl.SSLContext:
    """An authority of our own, and a server's certificate for db.test, made with openssl."""
    if not (openssl := shutil.which("openssl")):
        pytest.skip("no openssl")
    new = ["-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes"]
    (folder / "names").write_text("subjectAltName=DNS:db.test\nextendedKeyUsage=serverAuth\n")
    for line in (
        ["req", "-x509", *new, "-keyout", "ca.key", "-out", "ca.pem", "-days", "2", "-subj", "/CN=Our own",
         "-addext", "keyUsage=critical,keyCertSign"],
        ["req", *new, "-keyout", "key.pem", "-out", "ask.pem", "-subj", "/CN=db.test"],
        ["x509", "-req", "-in", "ask.pem", "-CA", "ca.pem", "-CAkey", "ca.key", "-CAcreateserial", "-days", "2",
         "-extfile", "names", "-out", "cert.pem"],
    ):  # fmt: skip
        subprocess.run([openssl, *line], cwd=folder, check=True, capture_output=True)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(folder / "cert.pem", folder / "key.pem")
    return context


def test_the_server_has_to_prove_who_it_is(tmp_path):
    server = StandIn(PASSWORD, context=certificates(tmp_path))
    try:
        ours = {"encryption": "checked"}
        with refusal("source") as error:
            remote.test(server.connection(**ours), PASSWORD)
        assert "certificate is not known" in str(error.value)
        assert server.asked == [], "the password was not sent"
        text = (tmp_path / "ca.pem").read_text()
        ours = connections.from_page(server.connection(**ours) | {"certificate_text": text})
        with refusal("source") as error:
            remote.test(ours, PASSWORD)
        assert "another address" in str(error.value) and server.asked == []
        assert remote.test({**ours, "certificate_name": "db.test"}, PASSWORD)["tables"] == 4
        assert remote.test(server.connection(encryption="unchecked"), PASSWORD)["tables"] == 4
        with web_proxy() as (address, seen):
            assert (
                remote.test({**ours, "certificate_name": "db.test", "proxy": address}, PASSWORD)["tables"]
                == 4
            )
            # Python 3.11 asks in the older version of the protocol
            assert {line.rsplit("/", 1)[0] for line in seen} == {f"CONNECT 127.0.0.1:{server.port} HTTP"}
        with refusal("source") as error:
            remote.test({**ours, "certificate_name": "db.test", "proxy": address}, PASSWORD)
        assert PASSWORD not in str(error.value)
    finally:
        server.close()


def test_certificates_that_a_system_keeps_in_a_folder_count(tmp_path, monkeypatch):
    """As on Ubuntu and Debian: no file with all of them, but a folder with a file for each."""
    server = StandIn(PASSWORD, context=certificates(tmp_path))
    trusted = tmp_path / "trusted"
    trusted.mkdir()
    monkeypatch.setenv("SSL_CERT_FILE", str(tmp_path / "none.pem"))
    monkeypatch.setenv("SSL_CERT_DIR", str(trusted))
    ours = server.connection(encryption="checked", certificate_name="db.test")
    try:
        if sys.platform == "linux":  # the others bring their own store as well
            with refusal("source") as error:
                remote.test(ours, PASSWORD)
            assert "certificate is not known" in str(error.value) and server.asked == []
        (trusted / "0a1b2c3d.0").write_bytes((tmp_path / "ca.pem").read_bytes())
        (trusted / "0a1b2c3e.0").write_text("no certificate")
        assert remote.test(ours, PASSWORD)["tables"] == 4
    finally:
        server.close()


def test_a_page_names_no_files(server, tmp_path):
    file = tmp_path / "x.pem"
    file.write_text("x")
    with refusal("forbidden"):
        run_action(None, "test_connection", {"connection": server.connection(certificate=str(file))})
    for text in ("x", "-----BEGIN PRIVATE KEY-----\nAAAA\n-----END PRIVATE KEY-----"):
        with refusal("field"):
            connections.from_page(server.connection() | {"certificate_text": text})


# ---- looking round and copying


def test_looking_round_reads_no_rows(shop):
    tables = remote.list_tables("shop")["tables"]
    assert {t["name"] for t in tables} == {"orders", "customers", "slow", "events"}
    columns = {c["name"]: c for c in remote.list_columns("shop", "shop.orders")["columns"]}
    assert [c for c in columns if columns[c]["personal"]] == ["email"]
    assert "400 rows" in remote.estimate("shop", "shop.orders", ["id"])["says"]
    assert not [q for q in shop.asked if "from `shop`" in q and not q.startswith("explain")]


def test_a_copy_has_the_chosen_rows_and_columns(shop, project):
    since = {"column": "day", "from": "2024-02-01", "to": "2024-02-29"}
    where = [{"column": "state", "op": "in", "value": "open, paid"}]
    made = project.add("shop:shop.orders", since=since, where=where)
    assert made["table"] == "orders" and made["columns"] == ["id", "day", "amount", "state"]
    assert any("personal by name: email" in n for n in made["notes"])
    rows = project.query("select min(day) a, max(day) b, count(*) n, count(distinct state) s from orders")
    assert rows.row(0) == (dt.date(2024, 2, 1), dt.date(2024, 2, 28), 19, 2)
    source = made["source"]["remote"]
    assert source["connection"] == "shop" and "is one of open, paid" in source["where"]
    assert "127.0.0.1" not in json.dumps(made, default=str)
    again = project.add("shop:shop.orders", since=since, where=where)
    assert again["id"] == made["id"], "the same rows are the same version"
    assert project.add("shop:shop.orders", "all", columns="all")["columns"][-1] == "email"


def test_another_database_of_the_same_server_needs_its_own_yes(shop, project):
    connections.allow(project.store, "shop", ["shop.orders"])
    connections.require(project.store, "shop", ["shop.orders"])
    connections.save({**connections.get("shop"), "database": "payroll"}, None, before="shop")
    with refusal("connection_consent"):
        connections.require(project.store, "shop", ["shop.orders"])


def test_a_copied_project_reads_nothing_before_the_yes(shop, project, tmp_path):
    project.add("shop:shop.orders")
    remote.copy_table(project.store, "shop", "shop.orders", consent=False)
    shutil.copytree(project.store.path, tmp_path / "copy")
    asked = len(shop.asked)
    with refusal("connection_consent") as error:
        remote.copy_table(lc.open(tmp_path / "copy").store, "shop", "shop.orders", consent=False)
    assert error.value.details == [{"connection": "shop", "table": "shop.orders"}]
    assert len(shop.asked) == asked


def test_a_copy_is_made_once_more(shop, project, tmp_path):
    since = {"column": "day", "from": "2024-02-01"}
    first = project.add("shop:shop.orders", "o", since=since, columns=["id", "day", "email"])
    project.roles("o", id="id")
    shop.changed = lambda df: df.filter(df["id"] > 100)
    then = project.update("o")
    assert (first["rows"], then["rows"], then["replaced"]) == (369, 299, 369)
    assert then["columns"] == ["id", "day", "email"] and project.store.table_entry("o")["roles"]["id"] == "id"
    shutil.copytree(project.store.path, tmp_path / "copy")
    given = ["refresh", "o", "-p", str(tmp_path / "copy")]
    assert main(given) == 3
    assert main([*given, "--allow"]) == main(given) == 0
    project.query("select 1")
    with pytest.raises(PipelineError, match="does not come from a database"):
        project.save_query("select 1 as a", "typed")
        project.update("typed")


def test_a_job_gets_the_password_and_leaves_it_nowhere(shop, project, home):
    runner = JobRunner()
    params = {"connection": "shop", "table": "shop.orders", "name": "orders"}
    job = runner.submit(project.store, "copy_table", params)["id"]
    until(lambda: get_job(project.store, job)["state"] in FINISHED)
    done = get_job(project.store, job)
    assert done["state"] == "succeeded", done
    passwords.forget("shop")
    passwords.typed(connections.get("shop"), f"{PASSWORD}x")
    job = runner.submit(project.store, "copy_table", params)["id"]
    until(lambda: get_job(project.store, job)["state"] in FINISHED)
    assert get_job(project.store, job)["error"]["code"] == "password_refused"
    pieces = [PASSWORD.encode(), json.dumps(PASSWORD).encode()[1:-1], PASSWORD.encode().hex().encode()]
    for folder in (project.store.path, home):
        for path in folder.rglob("*"):
            assert not (path.is_file() and any(p in path.read_bytes() for p in pieces)), path


def test_a_cancelled_copy_ends_the_query_there(shop, project):
    runner = JobRunner()
    job = runner.submit(project.store, "copy_table", {"connection": "shop", "table": "ops.slow"})["id"]
    until(lambda: any("`slow`" in q and "Parquet" in q for q in shop.asked))
    runner.cancel(project.store, job)
    until(shop.ended.is_set)
    until(lambda: any(q.startswith("kill") for q in shop.asked))
    assert get_job(project.store, job)["state"] == "cancelled"


# ---- values


def test_periods_and_conditions():
    day, today = Rule("day", "date", "date", ""), dt.date(2024, 3, 31)
    assert period(day, {"column": "day", "last": 1, "unit": "months"}, today)[0]["value"] == "2024-02-29"
    assert period(day, {"column": "day", "last": 2, "unit": "weeks"}, today)[0]["value"] == "2024-03-17"
    assert [c["value"] for c in period(day, {"from": "2024-01-01", "to": "2024-01-31"}, today)] == [
        "2024-01-01",
        "2024-02-01",
    ]
    for wrong in ({"last": 0}, {"last": 3, "unit": "moons"}, {}, {"from": "2024-02-01", "to": "2024-01-01"}):
        with pytest.raises(PipelineError):
            period(day, wrong, today)
    rules = {"n": Rule("n", "int", "integer", ""), "b": Rule("b", "bool", "boolean", "")}
    for wrong in (("n", "=", "1; drop table x"), ("n", "like", "1"), ("x", "=", "1"), ("b", "<", "true")):
        with pytest.raises(PipelineError):
            checked(rules, [dict(zip(("column", "op", "value"), wrong, strict=True))])


def test_columns_that_look_personal():
    for name in ("email", "customerEmail", "PHONE_1", "street", "date_of_birth", "lastName", "home_address"):
        assert looks_personal(name), name
    for name in ("amount", "emails_sent_share", "state", "cellular", "birthrate", "id"):
        assert not looks_personal(name), name


# ---- the command line


def test_the_command_line(server, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("ITHAX_ML_PASSWORD_SHOP", PASSWORD)
    where = ["--kind", "clickhouse", "--address", "127.0.0.1", "--port", str(server.port), "--user", "reader"]
    assert main(["connect", "add", "shop", *where, "--encryption", "off", "--ask"]) == 0
    assert "Connected. 4 tables" in capsys.readouterr().out
    assert main(["connect", "tables", "shop", "--find", "buys"]) == 0
    assert capsys.readouterr().out.split() == ["shop:shop.customers", "about", "50", "rows", "Who", "buys"]
    assert main(["connect", "columns", "shop:shop.orders"]) == 0
    assert "email: String, looks personal" in capsys.readouterr().out
    project = ["-p", str(tmp_path / "p")]
    main(["create", str(tmp_path / "p")])
    add = ["add", "shop:shop.orders", "--where", "amount >= 8", "--where", "state is not blank", *project]
    assert main([*add, "--since", "day=2024-01-01..2024-12-31", "--columns", "id,amount"]) == 0
    assert "40 rows, 2 columns" in capsys.readouterr().out
    server.password = "changed"
    assert main(["connect", "test", "shop"]) == 9
    assert "refused the password" in capsys.readouterr().err
    assert main(["connect", "remove", "shop"]) == 0
    assert main(["add", "shop:shop.orders", "--columns", "id", *project]) == 2
    with pytest.raises(SystemExit):
        main(["add", "x", "--where", "amount about 8"])


def test_a_stop_between_two_questions_names_no_other_query():
    """It is said again until the request has ended, and must then name what runs now, not the stop before it."""
    server = StandIn("pw")
    try:
        source = source_helper.ClickHouse(server.connection(), "pw", "")
        last = source.id
        source.stop()
        source.stop()
        kills = [sql for sql in server.asked if sql.startswith("kill")]
        assert len(kills) == 2 and all(last in sql for sql in kills)
        before = len(server.asked)
        with pytest.raises(source_helper.Problem) as error:
            source.ask("select version()")
        assert error.value.code == "stopped" and len(server.asked) == before
        source.stopped = False
        assert source.ask("select version()")
    finally:
        server.close()


@pytest.mark.parametrize("own", ["0", "1", "2"])
def test_every_reading_mode_of_an_account_can_copy(server, tmp_path, own):
    """The mode is set for each question, but an account that has one already may not set it again."""
    server.readonly = own
    connections.save(server.connection(), PASSWORD)
    made = lc.create(tmp_path / "modes", task="regression")
    done = remote.copy_table(made.store, "shop", "shop.customers")
    assert done["rows"] == 50
    source = data.table_meta(made.store, "customers")["source"]
    assert source["rows_sha256"] == source["sha256"], "a checksum of rows, and of no file that was given"
