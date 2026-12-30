"""The local API answers only its own page, opens only approved folders and never runs browser input as code."""

import os
import socket

import pytest
from conftest import until
from fastapi.testclient import TestClient

import lowcodeml as lc
from lowcodeml import PipelineError
from lowcodeml.api import Workspace, create_app, free_port

TOKEN = "t0ken"


@pytest.fixture
def home(tmp_path):
    """A workspace with one project, and a second approved folder with data."""
    (tmp_path / "work").mkdir()
    (tmp_path / "shared" / "deep").mkdir(parents=True)
    (tmp_path / "shared" / "a.csv").write_text("x,y\n1,2\n3,4\n5,6\n")
    (tmp_path / "shared" / "notes.docx").write_text("x")
    (tmp_path / "secret.csv").write_text("x\n1\n")
    lc.create(tmp_path / "work" / "demo", task="classification")
    return tmp_path


@pytest.fixture
def client(home):
    app = create_app(Workspace(home / "work", [home / "shared"]), TOKEN, 8765)
    with TestClient(app, base_url="http://127.0.0.1:8765", headers={"Authorization": f"Bearer {TOKEN}"}) as c:
        yield c


def finish(client, response) -> dict:
    assert response.status_code == 202, response.text
    url = f"/api/projects/demo/jobs/{response.json()['id']}"

    def done():
        job = client.get(url).json()
        return job if job["state"] not in ("queued", "running") else None

    return until(done, f"the end of {response.json()['kind']}")


def start(client, kind, **params):
    return client.post("/api/projects/demo/jobs", json={"kind": kind, "params": params})


@pytest.mark.parametrize(
    ("headers", "status"),
    [
        ({}, 200),
        ({"Authorization": "Bearer wrong"}, 401),
        ({"Authorization": ""}, 401),
        ({"Host": "evil.example:8765"}, 403),
        ({"Host": "127.0.0.1:9999"}, 403),
        ({"Origin": "https://evil.example"}, 403),
        ({"Origin": "null"}, 403),
        ({"Origin": "http://127.0.0.1:8765"}, 200),
    ],
)
def test_only_the_workbench_itself_is_answered(client, headers, status):
    response = client.get("/api/app", headers=headers)
    assert response.status_code == status
    assert "access-control-allow-origin" not in response.headers


def test_every_api_route_needs_the_token(client):
    for route in client.app.routes:
        for method in getattr(route, "methods", None) or []:
            response = client.request(method, route.path, headers={"Authorization": ""})
            assert response.status_code == 401, route.path


def test_pages_cannot_be_framed_or_load_foreign_scripts(client):
    policy = client.get("/api/app").headers["content-security-policy"]
    assert "default-src 'self'" in policy
    assert "frame-ancestors 'none'" in policy


def test_files_stay_inside_the_approved_folders(client, home):
    listed = client.get("/api/files", params={"root": "shared"}).json()["entries"]
    assert [e["name"] for e in listed] == ["deep", "a.csv"]
    (home / "shared" / "link").symlink_to(home)
    (home / "shared" / "link.csv").symlink_to(home / "secret.csv")
    for root, path in [("shared", ".."), ("shared", "link"), ("shared", str(home)), ("other", "")]:
        assert client.get("/api/files", params={"root": root, "path": path}).status_code == 403
    for file in ("../secret.csv", "link.csv", "link/secret.csv", str(home / "secret.csv")):
        assert start(client, "import", root="shared", file=file).status_code == 403
    for file in ("li*/secret.csv", "*.csv", ".", "deep", "[a].csv", "missing.csv"):
        assert start(client, "import", root="shared", file=file).status_code == 404


def test_folders_say_whether_they_hold_data(client, home):
    """A count, or a hint that it is deeper, or that there is none. What cannot be known stays open, never "none"."""
    shared = home / "shared"
    for folder in ("above/below/lowest", "node_modules", "linked", "holds project/demo"):
        (shared / folder).mkdir(parents=True)
    (shared / "above" / "below" / "lowest" / "b.csv").write_text("x\n1\n")
    (shared / "node_modules" / "c.csv").write_text("x\n1\n")
    (shared / "deep" / "notes.txt").write_text("x\n1\n")
    (shared / "holds project" / "demo" / "project.toml").write_text("")
    (shared / "holds project" / "demo" / "t.csv").write_text("x\n1\n")
    (shared / "linked" / "out").symlink_to(home)
    (shared / "away").symlink_to(home)
    listed = client.get("/api/files", params={"root": "shared"}).json()
    found = {e["name"]: (e["files"], e["data"]) for e in listed["entries"] if e["folder"]}
    assert found == {
        "above": (0, True),
        "deep": (1, True),
        "holds project": (0, False),
        "linked": (0, None),
        "node_modules": (0, False),
    }
    assert listed["total"] == 6
    assert listed["entries"][-1]["changed"].endswith("+00:00")


def test_the_browser_cannot_name_places_on_disk(client, home):
    assert start(client, "import", path=str(home / "secret.csv")).status_code == 403
    assert start(client, "export", run_id=1, out="/tmp/x").status_code == 403
    assert start(client, "export", run_id=1, contract=str(home / "secret.csv")).status_code == 403
    assert start(client, "drift", model="m@1", source=str(home / "secret.csv")).status_code == 404
    assert start(client, "score", model="m@1", source=[str(home / "secret.csv")]).status_code == 422
    for kind in ("compare_versions", "train_again", "score", "add_outcomes"):
        assert start(client, kind, model="m@1", source=str(home / "secret.csv")).status_code == 404, kind
    assert start(client, "nope").status_code == 404
    assert client.get("/api/projects/demo/exports/..%2Fproject.toml").status_code == 404
    assert client.get("/api/projects/..").status_code == 404
    job = finish(client, start(client, "import", root="shared", file="a.csv", name="t"))
    assert job["state"] == "succeeded", job
    job = finish(client, start(client, "score", source="t", run=1, name="../../x.csv"))
    assert job["state"] == "failed"


def test_import_from_an_approved_folder_and_change_types(client):
    job = finish(client, start(client, "import", root="shared", file="a.csv", name="t"))
    assert job["state"] == "succeeded", job
    assert job["result"]["rows"] == 3
    rows = client.get("/api/projects/demo/tables/t/rows", params={"limit": 2}).json()
    assert [r["x"] for r in rows["rows"]] == [1, 3]
    revision = client.get("/api/projects/demo").json()["revision"]
    body = {"table": "t", "types": {"x": "number"}, "revision": revision}
    act = "/api/projects/demo/actions/types"
    assert client.post(act, json=body).status_code == 200
    late = client.post(act, json={**body, "types": {"x": "text"}})
    assert late.status_code == 409
    assert late.json()["code"] == "stale"
    assert client.get("/api/projects/demo").json()["tables"]["t"]["types"]["x"] == "number"


def test_upload_then_import(client, home):
    url = "/api/projects/demo/uploads"
    for name in ("x.exe", "../x.csv", "a\\x.csv"):
        assert client.post(url, params={"name": name}, content=b"a\n1\n").status_code == 422
    sent = client.post(url, params={"name": "mine.csv"}, content=b"a,b\n1,2\n3,4\n")
    assert sent.status_code == 201
    job = finish(client, start(client, "import", upload=sent.json()["upload"]))
    assert job["result"]["table"] == "mine"
    assert list((home / "work" / "demo" / ".tmp").iterdir()) == []
    assert start(client, "import", upload="../../demo").status_code == 404


def test_errors_say_what_to_do_and_hide_the_code(client, monkeypatch):
    refused = client.post("/api/projects/demo/actions/summarize", json={"table": "none", "by": ["x"]})
    assert refused.status_code == 404
    assert refused.headers["content-type"] == "application/problem+json"
    assert "Tables: none yet" in refused.json()["title"]
    wrong = client.post("/api/projects/demo/actions/summarize", json={"tabel": "t"})
    assert wrong.status_code == 422
    assert client.post("/api/projects/demo/actions/export", json={}).status_code == 404

    def broken(*_):
        raise RuntimeError("secret detail")

    monkeypatch.setattr("lowcodeml.api.registry.list_models", broken)
    with TestClient(client.app, base_url="http://127.0.0.1:8765", raise_server_exceptions=False) as quiet:
        response = quiet.get("/api/projects/demo/models", headers={"Authorization": f"Bearer {TOKEN}"})
    assert response.status_code == 500
    assert "secret detail" not in response.text


def test_findings_are_kept_replaced_and_removed(client):
    url = "/api/projects/demo/findings"
    client.put(f"{url}/a", json={"title": "One"})
    client.put(f"{url}/b", json={"title": "Two"})
    client.put(f"{url}/a", json={"title": "Changed"})
    assert [f["title"] for f in client.get(url).json()] == ["Changed", "Two"]
    client.delete(f"{url}/a")
    assert [f["id"] for f in client.get(url).json()] == ["b"]


def test_a_kept_result_remembers_the_table_it_was_made_from(client, home):
    p = lc.open(home / "work" / "demo")
    p.add(home / "shared" / "a.csv", "t")
    p.steps("t", [{"op": "filter", "formula": "x < 5"}])
    url = "/api/projects/demo/findings"
    chart = {"title": "One", "table": "t", "image": '<g clip-path="url(#clip-mabc-1)"/>'}
    assert client.put(f"{url}/a", json=chart).json() == {"count": 1, "again": False}
    twice = client.put(f"{url}/b", json={**chart, "image": '<g clip-path="url(#clip-mabd-7)"/>'})
    assert twice.json() == {"count": 1, "again": True}
    client.put(f"{url}/q", json={"title": "SQL", "code": "SELECT * FROM T", "query": True})

    kept, query = client.get(url).json()
    assert (kept["changed"], kept["made"]["t"]["rows"]) == (None, 2)
    assert kept["made"]["t"]["steps"] == ["keep rows where x < 5"] and "t" in query["made"]
    p.steps("t", [])
    kept = client.get(url).json()[0]
    assert kept["changed"] == "The table t has changed since this was made."
    client.put(f"{url}/a", json={**kept, "comment": "Mine"})  # a comment does not renew the rest
    kept = client.get(url).json()[0]
    assert (kept["made"]["t"]["rows"], kept["comment"], kept["changed"] is None) == (2, "Mine", False)

    client.delete(f"{url}/a")
    client.put(f"{url}/a?at=0", json=kept)
    assert client.get(url).json() == [kept, client.get(url).json()[1]]
    p.steps("t", [{"op": "filter", "formula": "x < 5"}])
    assert client.get(url).json()[0]["changed"] is None

    client.put("/api/projects/demo/report", json={"title": "Findings", "summary": "Short"})
    words = client.get("/api/projects/demo/report").json()
    assert words.pop("summary_at") and words == {
        "title": "Findings",
        "summary": "Short",
        "summary_outdated": False,
    }


def test_a_kept_model_chart_belongs_to_the_rows_of_its_run(client, split):
    from lowcodeml import report

    split.train("logistic")
    split.steps("people", [{"op": "filter", "formula": "age > 30"}])
    finding = {"table": "people", "run": "0001"}
    finding["made"] = report.made_from(split.store, finding)
    assert finding["made"]["people"]["rows"] == 400
    assert report.changed(split.store, finding) == "The table people has changed since this was made."
    split.steps("people", [])
    assert report.changed(split.store, finding) is None


def test_create_project(client, home):
    assert client.post("/api/projects", json={"name": "new one", "task": "analysis"}).status_code == 201
    assert (home / "work" / "new one" / "project.toml").is_file()
    assert client.post("/api/projects", json={"name": "../out"}).status_code == 422
    assert client.post("/api/projects", json={"name": "demo"}).status_code == 409
    assert {p["id"] for p in client.get("/api/app").json()["projects"]} == {"demo", "new one"}


def test_a_quick_restart_keeps_its_port():
    with socket.socket() as server:
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind(("127.0.0.1", 0))
        server.listen()
        port = server.getsockname()[1]
        assert free_port(port) != port  # somebody else is there
        with socket.create_connection(("127.0.0.1", port)) as client:
            server.accept()[0].close()  # the side that closes first keeps the port waiting
            assert client.recv(1) == b""
    assert free_port(port) == port


def test_a_missing_folder_is_refused(tmp_path):
    with pytest.raises(PipelineError):
        Workspace(tmp_path / "nothing")


def test_old_leftovers_are_removed_at_start(home):
    from lowcodeml.space import tidy

    left = home / "work" / "demo" / ".tmp"
    (left / "abc").mkdir()
    (left / "abc" / "source.csv").write_text("a")
    (left / "view.parquet").write_text("a")
    (left / "fresh").mkdir()
    for name in ("abc", "view.parquet"):
        os.utime(left / name, (1, 1))
    tidy(home / "work" / "demo")
    assert [p.name for p in left.iterdir()] == ["fresh"]


def test_sql_runs_as_a_job_and_cannot_leave_the_project(client, home):
    finish(client, start(client, "import", root="shared", file="a.csv", name="t"))
    job = finish(client, start(client, "query", sql="SELECT sum(x) AS s FROM t"))
    assert job["result"]["rows"] == [{"s": 9}]
    secret = (home / "secret.csv").as_posix()
    job = finish(client, start(client, "query", sql=f"SELECT * FROM '{secret}'"))
    assert (job["state"], job["error"]["code"]) == ("failed", "forbidden")
    job = finish(client, start(client, "save_query", sql="SELECT x FROM t WHERE x > 1", name="big"))
    assert job["result"]["rows"] == 2
    table = client.get("/api/projects/demo").json()["tables"]["big"]
    assert (table["options"]["sql"], table["outdated"]) == ("SELECT x FROM t WHERE x > 1", [])


def test_python_scores_need_the_code_the_user_saw(client, home):
    """The browser can allow metrics.py only by naming the exact file it showed. It can never write one."""
    ran, code = home / "ran", home / "work" / "demo" / "metrics.py"
    code.write_text(f"open({str(ran)!r}, 'w').close()\ndef wrong(a, b):\n    return 1.0\n")
    url = "/api/projects/demo/actions/"
    shown = client.post(url + "metric_code", json={}).json()
    assert "def wrong" in shown["text"] and not shown["allowed"] and not ran.exists()
    refused = client.post(url + "allow_code", json={"sha256": "0" * 64})
    assert refused.status_code >= 400
    code.write_text(code.read_text() + "# changed after it was shown\n")
    assert client.post(url + "allow_code", json={"sha256": shown["sha256"]}).status_code >= 400
    assert client.get("/api/projects/demo").json()["own"]["code"]["allowed"] is False
    assert not ran.exists()
