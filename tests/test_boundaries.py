"""What comes from somebody else stays in its place: folders to repeat a report, links, code, workbooks, first pages."""

import http.client
import io
import json
import os
import ssl
import subprocess
import sys
import threading
import zipfile
from pathlib import Path
from types import SimpleNamespace

import polars as pl
import pytest
from conftest import people
from openpyxl import Workbook, load_workbook

import lowcodeml as lc
from lowcodeml import (
    PipelineError,
    api,
    codes,
    data,
    own_code,
    pack,
    parts,
    portable,
    prepared,
    scoring,
    serve,
)
from lowcodeml.cli import main

STEP = {"op": "python", "function": "half"}


def link(place: Path, target: Path) -> None:
    try:
        place.symlink_to(target, target_is_directory=target.is_dir())
    except OSError:
        pytest.skip("this account may not make links")


# ---- the folder that repeats a report


@pytest.fixture
def packed(split, tmp_path):
    run = split.train("logistic")
    split.add_to_report("Result", "summary", run=run["id"])
    split.report().pack(tmp_path / "pack")
    return tmp_path / "pack"


def rewritten(folder: Path, change) -> None:
    file = folder / "pack.json"
    content = json.loads(file.read_text("utf-8"))
    change(content)
    file.write_text(json.dumps(content), "utf-8")


def _file(name):
    def change(content):
        table = content["tables"][0]
        table["files"] = {name: next(iter(table["files"].values()))}

    return change


def _catalog(content):
    content["tables"][0]["options"]["catalog"] = "/etc/hostname"


def _run(key):
    def change(content):
        content["runs"] = {key: next(iter(content["runs"].values()))}

    return change


def _pattern(content):
    content["tables"][0]["pattern"] = "../*.parquet"


def _table(content):
    content["tables"][0]["name"] = "../people"


@pytest.mark.parametrize(
    "change",
    [
        _file("../people.csv"),
        _file("sub/people.csv"),
        _file(".."),
        _catalog,
        _pattern,
        _table,
        _run("../../out"),
        _run("/tmp/out"),
    ],
)
def test_a_folder_that_names_other_places_is_refused_before_anything_is_made(packed, csv, tmp_path, change):
    rewritten(packed, change)
    before = sorted(tmp_path.rglob("*"))
    with pytest.raises(PipelineError, match=r"outside of the folders|not a usable table name"):
        pack.repeat(packed, csv.parent, keep=tmp_path / "kept" / "project")
    assert sorted(tmp_path.rglob("*")) == before


def test_a_link_in_the_folder_is_refused(packed, csv, tmp_path):
    (tmp_path / "private").mkdir()
    link(packed / "networks", tmp_path / "private")
    with pytest.raises(PipelineError, match="outside of the folders"):
        pack.repeat(packed, csv.parent)


def test_the_folder_does_not_say_which_rows_and_places_a_table_has(packed, csv, tmp_path):
    def change(content):
        content["project"]["tables"] = {"other": {"snapshot": "../../x"}}
        content["tables"][0]["settings"] |= {"snapshot": "../../x", "place": {"kind": "file", "path": "/x"}}

    rewritten(packed, change)
    found = pack.repeat(packed, csv.parent, keep=tmp_path / "kept")
    assert found["ok"]
    [(_, entry)] = lc.open(tmp_path / "kept").store.manifest()["tables"].items()
    assert entry["place"]["path"] == str(csv.absolute()) and "/" not in entry["snapshot"]


# ---- code runs as it was allowed


def code(ran: Path, factor: float = 0.5) -> str:
    return (
        f"import polars as pl\nopen({str(ran)!r}, 'a').close()\n"
        f"def half(df):\n    return df.with_columns(half=pl.col('income') * {factor})\n"
    )


def test_a_file_that_changes_after_the_check_does_not_run(project, tmp_path, monkeypatch):
    file, ran, other = project.store.path / "steps.py", tmp_path / "ran", tmp_path / "other"
    file.write_text(code(ran))
    project.allow_code()
    read = own_code.approved

    def then_changed(path):
        source = read(path)
        file.write_text(code(other))
        return source

    monkeypatch.setattr(own_code, "approved", then_changed)
    project.steps("people", [STEP])
    assert ran.exists() and not other.exists()


def test_every_step_in_python_is_checked_where_it_is_read(project, tmp_path):
    file, ran = tmp_path / "steps.py", tmp_path / "ran"
    file.write_text(code(ran))
    df = project.frame("people")
    with pytest.raises(PipelineError) as refused:
        portable.apply_steps(df, [STEP], code=file)
    assert refused.value.code == "code" and not ran.exists()


def test_a_list_and_the_prepared_rows_ask_too(project, tmp_path, monkeypatch):
    ran = tmp_path / "ran"
    project.store.path.joinpath("steps.py").write_text(code(ran))
    project.allow_code()
    project.steps("people", [STEP])
    run = project.find_unusual("people")
    assert prepared._rows(project.store, run, run["spec"]).height
    ran.unlink()
    monkeypatch.setenv("ITHAX_ML_HOME", str(tmp_path / "another-computer"))
    for work in (
        lambda: project.make_list(run),
        lambda: prepared._rows(project.store, run, run["spec"]),
    ):
        with pytest.raises(PipelineError) as refused:
            work()
        assert refused.value.code == "code"
    assert not ran.exists()


def test_a_model_runs_the_code_that_it_was_opened_with(split, tmp_path):
    ran, other = tmp_path / "ran", tmp_path / "other"
    split.store.path.joinpath("steps.py").write_text(code(ran))
    split.allow_code()
    split.steps("people", [STEP])
    split.split("people")
    run = split.train("logistic")
    folder = split.store.path / "runs" / run["id"]
    scorer = scoring.Scorer(folder, allow_code=True)
    (folder / "steps.py").write_text(code(other))
    ran.unlink()
    portable.apply_steps(split.frame("people").drop("half"), [STEP], code=scorer.code)
    assert ran.exists() and not other.exists()


# ---- links in the folder with the projects


def test_a_link_to_a_project_elsewhere_is_not_opened(tmp_path):
    lc.create(tmp_path / "work" / "mine")
    lc.create(tmp_path / "private" / "theirs")
    link(tmp_path / "work" / "linked", tmp_path / "private" / "theirs")
    link(tmp_path / "work" / "twin", tmp_path / "work" / "mine")
    link(tmp_path / "work" / "circle", tmp_path / "work" / "circle")
    space = api.Workspace(tmp_path / "work")
    assert set(space.stores()) == {"mine", "twin"}
    assert [p.name for p in space.left_out()] == ["linked"]
    with pytest.raises(PipelineError, match="No project named 'linked'"):
        space.store("linked")
    allowed = api.Workspace(tmp_path / "work", [tmp_path / "private"])
    assert "linked" in allowed.stores() and not allowed.left_out()


def test_the_start_does_not_go_on_with_a_deletion_elsewhere(tmp_path, monkeypatch):
    (tmp_path / "work" / "here").mkdir(parents=True)
    (tmp_path / "elsewhere").mkdir()
    link(tmp_path / "work" / "linked", tmp_path / "elsewhere")
    seen = []
    monkeypatch.setattr(api.removal, "finish", lambda path, keep_folder: seen.append(path.name))
    api.create_app(api.Workspace(tmp_path / "work"), "key", 8765)
    assert seen == ["work", "here"]


# ---- workbooks that are larger than they look


def workbook(path: Path, part: str, size: int, lie: bool = False) -> Path:
    book = Workbook()
    book.active.append(["column", "code", "name"])
    book.active.append(["who", "a", "Anna"])
    raw = io.BytesIO()
    book.save(raw)
    with zipfile.ZipFile(raw) as old, zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as new:
        for one in old.infolist():
            text = old.read(one)
            new.writestr(one.filename, text + b" " * size if one.filename == part else text)
        if part and part not in old.namelist():
            new.writestr(part, b"<sst>" + b" " * size + b"</sst>")
    if lie:  # the size that is written down, in both places
        real = zipfile.ZipFile(path).getinfo(part).file_size.to_bytes(4, "little")
        path.write_bytes(path.read_bytes().replace(real, (900).to_bytes(4, "little")))
    return path


@pytest.mark.parametrize("part", ["xl/workbook.xml", "xl/_rels/workbook.xml.rels"])
def test_a_list_of_sheets_that_is_far_too_large_is_refused(project, tmp_path, part, monkeypatch):
    import fastexcel

    file = workbook(tmp_path / "big.xlsx", part, 30 << 20)
    assert file.stat().st_size < 100_000
    monkeypatch.setattr(fastexcel, "read_excel", lambda *_: pytest.fail("it was opened"))
    for read in (parts.contents, codes.read_names, lambda f: project.add(f, "big")):
        with pytest.raises(PipelineError, match="too much to read"):
            read(file)


def test_the_texts_of_a_workbook_count_too(tmp_path, monkeypatch):
    file = workbook(tmp_path / "big.xlsx", "xl/sharedStrings.xml", 9 << 20)
    data.check_book(file.read_bytes())
    monkeypatch.setattr(data, "free_memory", lambda: 5 << 20)
    with pytest.raises(PipelineError, match="too much to read"):
        data.check_book(file.read_bytes())


@pytest.mark.parametrize("part", ["xl/sharedStrings.xml", "xl/worksheets/sheet1.xml"])
def test_a_wrong_size_in_a_workbook_is_refused(project, tmp_path, part):
    file = workbook(tmp_path / "false.xlsx", part, 5 << 20, lie=True)
    with pytest.raises(PipelineError, match="is damaged"):
        project.add(file, "false")


def test_usual_workbooks_are_read(project, tmp_path):
    file = workbook(tmp_path / "small.xlsx", "", 0)
    assert project.add(file, "small")["rows"] == 1
    assert codes.read_names(file)


# ---- a list to check


def test_a_list_is_an_excel_file_and_csv_says_what_it_can_do(tmp_path):
    table = people(400).with_columns(
        note=pl.when(pl.int_range(pl.len()) % 2 == 0).then(pl.lit("=1+1")).otherwise(pl.lit("-5")),
        change=pl.lit("-5"),
    )
    table.write_csv(tmp_path / "people.csv")
    p = lc.create(tmp_path / "p", task="analysis")
    p.add(tmp_path / "people.csv")
    p.types("people", change="text")
    run = p.find_unusual("people")
    made = p.make_list(run)
    assert made["file"].endswith(".xlsx") and not any("formula" in n for n in made["notes"])
    cells = [c for row in load_workbook(made["path"]).worksheets[0].iter_rows() for c in row]
    assert any(c.value == "=1+1" for c in cells) and all(c.data_type != "f" for c in cells)
    [said] = [n for n in p.make_list(run, kind="csv")["notes"] if "formula" in n]
    assert said.startswith("note has text")


# ---- the first page


def asks(owner, state="01"):
    line = f"0: 0100007F:C350 0100007F:223D {state} 0:0 0:0 0 {owner} 0 1"
    return "  sl  local_address rem_address st\n" + (line + "\n" if owner is not None else "")


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="only Linux tells who has a connection")
def test_only_the_account_of_the_app_gets_the_key(tmp_path, monkeypatch):
    request = SimpleNamespace(client=SimpleNamespace(port=0xC350), url=SimpleNamespace(port=0x223D))
    table = tmp_path / "tcp"
    monkeypatch.setattr(api.platform, "release", lambda: "6.1")
    for owner, let_in in ((os.getuid(), True), (0, True), (os.getuid() + 1, False), (None, False)):
        table.write_text(asks(owner))
        assert api._is_ours(request, table) is let_in, owner
    assert not api._is_ours(request, tmp_path / "nothing")
    monkeypatch.setattr(api.platform, "release", lambda: "5.15-microsoft-standard-WSL2")
    assert api._is_ours(request, table)  # the Windows browser is not on the list
    table.write_text(asks(os.getuid() + 1))
    assert not api._is_ours(request, table)


# ---- a model for other computers


@pytest.fixture
def certificate(tmp_path):
    files = tmp_path / "cert.pem", tmp_path / "key.pem"
    order = [
        "openssl",
        "req",
        "-x509",
        "-newkey",
        "rsa:2048",
        "-nodes",
        "-days",
        "1",
        "-subj",
        "/CN=localhost",
    ]
    order += ["-addext", "subjectAltName=DNS:localhost", "-out", str(files[0]), "-keyout", str(files[1])]
    try:
        subprocess.run(order, check=True, capture_output=True)
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("openssl is not here")
    return files


def test_the_files_for_https_are_checked_before_the_start(certificate, tmp_path):
    cert, key = certificate
    assert serve._certificate(None, None) == {}
    assert serve._certificate(cert, key) == {"ssl_certfile": str(cert), "ssl_keyfile": str(key)}
    both = tmp_path / "both.pem"
    both.write_text(cert.read_text() + key.read_text())
    assert serve._certificate(both, None) == {"ssl_certfile": str(both)}
    for given, said in (
        ((None, key), "needs its"),
        ((cert, None), "PEM"),
        ((tmp_path / "no", key), "no file"),
    ):
        with pytest.raises(PipelineError, match=said):
            serve._certificate(*given)


def test_a_model_answers_over_https(split, certificate, tmp_path):
    split.register(split.train("logistic")["id"], "churn")
    port = api.free_port(0)
    order = [
        sys.executable,
        "-m",
        "lowcodeml.cli",
        "serve",
        "-p",
        str(split.store.path),
        "--model",
        "churn@1",
    ]
    order += ["--host", "0.0.0.0", "--port", str(port), "--certificate", str(certificate[0])]
    order += ["--certificate-key", str(certificate[1])]
    app = subprocess.Popen(
        order, stderr=subprocess.PIPE, text=True, env={**os.environ, "ITHAX_ML_API_KEY": "k"}
    )
    try:
        line = app.stderr.readline()
        assert line.startswith("Serving on https://"), line
        threading.Thread(target=app.stderr.read, daemon=True).start()
        trust = ssl.create_default_context(cafile=certificate[0])
        there = http.client.HTTPSConnection("localhost", port, context=trust, timeout=30)
        there.request("GET", "/v1/schema", headers={"Authorization": "Bearer k"})
        assert there.getresponse().status == 200
        plain = http.client.HTTPConnection("localhost", port, timeout=30)
        with pytest.raises((http.client.HTTPException, OSError)):
            plain.request("GET", "/health")
            plain.getresponse()
    finally:
        app.terminate()
        app.wait(30)


def test_plain_http_for_other_computers_is_named(monkeypatch, capsys):
    monkeypatch.setattr(
        serve, "create_app", lambda *_, **__: (_ for _ in ()).throw(PipelineError("far enough"))
    )
    for host, warned in (("0.0.0.0", True), ("127.0.0.1", False)):
        with pytest.raises(PipelineError, match="far enough"):
            serve.serve("model", host, api_key="k")
        assert ("Warning: this service answers over HTTP" in capsys.readouterr().err) is warned
    assert main(["serve", "--model", "x", "--certificate-key", "k"])
