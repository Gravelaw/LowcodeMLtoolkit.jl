"""Small things that stood in the way: words that were not understood, files and names that got lost, and promises that
no test held."""

import json
import socket

import polars as pl
import pytest
from conftest import people
from fastapi.testclient import TestClient
from mcp import Client
from test_collected import march, shop  # noqa: F401
from test_command_repairs import demo, say  # noqa: F401
from test_deployment_repairs import WHO, model  # noqa: F401
from test_described import SHOP, made, series
from test_mcp import YES, Assistant, anyio_backend, connect, server  # noqa: F401
from test_watch import folder

import lowcodeml as lc
from lowcodeml import cli, counted, keep_running, mcp_server, project, registry, training, watch
from lowcodeml.cli import main
from lowcodeml.keep_running import text_for
from lowcodeml.portable import PipelineError
from lowcodeml.scoring import Scorer
from lowcodeml.serve import create_app
from lowcodeml.stream import FileSource, JsonlSink, Record, run_stream, score_batch

# ---- tables


def test_tables_are_listed_and_removed(demo, say, tmp_path):  # noqa: F811
    demo.split("people")
    demo.train("logistic")
    demo.query("select * from people where age > 40", 5)
    people(50).write_csv(tmp_path / "more.csv")
    demo.add(tmp_path / "more.csv", "more")
    _, found, _ = say("tables", json_=True)
    assert [(t["table"], t["rows"]) for t in found] == [("people", 600), ("more", 50)]
    assert found[0]["used_by"]["runs"] == 1 and "used by 1 run" in say("tables")[1]
    code, found, _ = say("tables", "--remove", "people", json_=True)
    assert (
        code == 2 and "Training needs a new split" in found["error"] and "--accept-losses" in found["error"]
    )
    with pytest.raises(PipelineError, match="1 run used it") as refused:
        demo.remove_table("people")
    assert refused.value.code == "needed"
    assert say("tables", "--remove", "more", "--accept-losses")[0] == 0
    assert say("tables", "--remove", "more", "--accept-losses")[0] == 3
    assert [t["table"] for t in demo.tables()] == ["people"]


def test_a_person_is_asked_before_a_table_goes(demo, say, monkeypatch):  # noqa: F811
    monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
    for answer, left in (("\n", ["people"]), ("y\n", [])):
        monkeypatch.setattr("sys.stdin.readline", lambda a=answer: a, raising=False)
        code, _, beside = say("tables", "--remove", "people")
        assert code == 0 and "600 rows leave the project" in beside
        assert [t["table"] for t in demo.tables()] == left


# ---- words


def test_words_that_the_app_shows_are_understood(say):  # noqa: F811
    bars = say("chart", "people", "--across", "branch", "--kind", "Bar chart", json_=True)
    assert bars[0] == 0 and bars[1]["kind"] == "bars"
    means = [
        say("chart", "people", "--across", "branch", "--up", "age", "--summary", s, json_=True)[1]
        for s in ("mean", "average")
    ]
    assert means[0]["settings"] == means[1]["settings"]
    assert cli._measures([("age", "mean,sum,last")]) == {"age": ["average", "total", "last"]}
    assert "Closest: age" in say("about", "people", "agee", json_=True)[1]["error"]


def test_a_project_before_the_command_says_where_it_goes(capsys):
    with pytest.raises(SystemExit) as ended:
        main(["-p", "shop", "runs", "--json"])
    assert ended.value.code == 2 and "behind the command" in json.loads(capsys.readouterr().out)["error"]


def test_a_folder_without_a_project_names_those_below(demo, capsys):  # noqa: F811
    assert main(["runs", "-p", str(demo.store.path.parent)]) == 3
    assert "Below it: demo" in capsys.readouterr().err


def test_a_password_is_not_waited_for_when_nobody_is_there(capsys, user_folder, monkeypatch):
    from lowcodeml import connections

    monkeypatch.setattr(connections, "get", lambda _: {"kind": "postgresql", "name": "shop", "user": "ada"})
    monkeypatch.setattr("getpass.getpass", lambda *_: pytest.fail("asked"))
    assert main(["connect", "password", "shop", "--json"]) == 9
    assert json.loads(capsys.readouterr().out)["code"] == "password_needed"


def test_a_lost_race_for_a_name_can_be_tried_again():
    assert cli.EXIT["taken"] == 8


def test_python_names_are_translated_in_json_too(say, tmp_path):  # noqa: F811
    people(50).with_columns(age=pl.lit("old")).write_csv(tmp_path / "people.csv")
    code, found, _ = say("refresh", "people", str(tmp_path / "people.csv"), json_=True)
    assert code == 3 and "--own-type" in found["error"] and "own_types" not in found["error"]


def test_a_changed_log_is_said(say, demo):  # noqa: F811
    assert "changed by hand" not in say("log")[2]
    log = demo.store.path / "audit.jsonl"
    log.write_text(log.read_text().replace("project created", "project found"))
    code, _, beside = say("log")
    assert code == 0 and "changed by hand" in beside


def test_a_contract_needs_a_table_to_check(demo, tmp_path):  # noqa: F811
    demo.split("people")
    demo.train("logistic")
    with pytest.raises(PipelineError, match="needs a table"):
        demo.export(1, tmp_path / "out", contract="none.toml")


# ---- files


def test_a_file_of_somebody_else_is_not_replaced(demo, say, tmp_path):  # noqa: F811
    demo.split("people")
    demo.register(demo.train("logistic"), "churn")
    notes = tmp_path / "notes.csv"
    notes.write_text("mine")
    score = ("score", "--run", "1", "--in", str(tmp_path / "people.csv"), "--out", str(tmp_path / "s.csv"))
    assert say(*score, "--rejects", str(notes))[0] == 3 and notes.read_text() == "mine"
    assert [say(*score, "--rejects", str(tmp_path / "r.csv"))[0] for _ in range(2)] == [0, 0]
    (tmp_path / "d.csv").mkdir()
    assert "part" not in say(*score[:-1], str(tmp_path / "d.csv"), json_=True)[1]["error"]
    demo.add_to_report("", "describe_groups", table="people", columns=["age"])
    source = str(tmp_path / "people.csv")
    for words, out in (
        (("score", "--run", "1", "--in", source), "scored.csv"),
        (("explain", "1"), "why.csv"),
        (("model", "package", "churn@1"), "churn.lcml"),
        (("report", "--single-rows", "hide", "--small-groups", "hide"), "report.html"),
    ):
        file = tmp_path / out
        file.write_text("my own notes")
        code, found, _ = say(*words, "--out", str(file), json_=True)
        assert (code, found["code"]) == (3, "exists"), words
        assert file.read_text() == "my own notes"
        assert say(*words, "--out", str(file), "--replace")[0] == 0, words
        assert say(*words, "--out", str(file))[0] == 0, words  # its own file, as every month


def test_the_secret_of_the_record_stays_out_of_git(model):  # noqa: F811
    path = model.store.path / ".gitignore"
    older = [line for line in project.IGNORED if "live" not in line]
    path.write_text("\n".join(older) + "\n")
    row = people(1).drop("left", "day").to_dicts()
    with TestClient(create_app(folder(model), watch=True)) as client:
        client.post("/v1/predict", json={"rows": row})
    assert sorted(path.read_text().split()) == sorted(project.IGNORED)
    path.write_text("mine/\n!runs/\n")
    for _ in range(2):  # lines of a person stay, and what they say about a folder holds
        project.keep_out_of_git(model.store.path)
        assert path.read_text().split() == ["mine/", "!runs/", *(x for x in project.IGNORED if x != "runs/")]


# ---- services


def test_a_port_in_use_is_said_in_words(model, capsys):  # noqa: F811
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        at = ["-p", str(model.store.path), "--model", "churn", "--port", str(busy.getsockname()[1])]
        assert main(["serve", *at, "--json"]) == 9
    found = json.loads(capsys.readouterr().out)
    assert found["code"] == "port" and "--port" in found["error"]


def test_the_key_is_described_and_its_scheme_has_no_case(model):  # noqa: F811
    client = TestClient(create_app(folder(model), api_key="k" * 32))
    assert client.get("/v1/schema", headers={"authorization": f"bearer {'k' * 32}"}).status_code == 200
    for wrong in ("k" * 32, f"Basic {'k' * 32}", "Bearer", "Bearer x"):
        assert client.get("/v1/schema", headers={"authorization": wrong}).status_code == 401
    said = client.get("/openapi.json", headers={"authorization": f"Bearer {'k' * 32}"}).json()
    assert said["components"]["securitySchemes"]["key"]["scheme"] == "bearer"
    assert (
        said["paths"]["/v1/predict"]["post"]["security"] and "security" not in said["paths"]["/health"]["get"]
    )
    assert (
        "securitySchemes"
        not in TestClient(create_app(folder(model))).get("/openapi.json").json()["components"]
    )


def test_a_package_knows_its_version(model, tmp_path):  # noqa: F811
    file = registry.package(model.store, "churn@2", tmp_path / "churn.lcml")
    client = TestClient(create_app(file))
    assert client.get("/health").json()["version"] == 2 and 'version="2"' in client.get("/metrics").text
    assert model.add_model(file)["already_here"]
    other = lc.create(tmp_path / "other", task="classification")
    assert other.add_model(file)["version"] == 1 and other.add_model(file)["already_here"]
    assert Scorer(folder(other)).version == 1


def test_an_hourly_forecast_has_the_same_times_as_its_file(tmp_path):
    rows = series("hour", 200)
    path = made(tmp_path, "forecasting", rows, SHOP, "ridge", split={"every": "hour", "horizon": 3})
    sent = json.loads(rows.write_json())
    client = TestClient(create_app(path))
    answers = client.post("/v1/predict", json={"rows": sent}).json()["predictions"]
    rows.write_csv(tmp_path / "again.csv")
    made_at = pl.read_csv(
        lc.open(tmp_path / "made").predict("it@1", tmp_path / "again.csv", tmp_path / "out.csv")["path"]
    )
    assert sorted(a["when"] for a in answers) == sorted(made_at["when"].to_list())
    refused = client.post("/v1/predict", json={"rows": sent, "strict": True}).json()
    assert "strict" in refused["title"]


def test_two_projects_with_a_model_of_one_name_have_two_services(model, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(keep_running, "UNITS", tmp_path)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "none"))
    first = text_for(model.store, "churn", system="systemd")
    assert first["name"] == f"ithax-ml-{model.store.path.name}-churn"
    assert text_for(model.store, "churn@1", system="systemd")["name"].endswith("-churn-v1")
    if keep_running.ON_WINDOWS:
        return
    (tmp_path / "ithax-ml-churn.service").write_text(first["text"])  # as an earlier version called it
    assert text_for(model.store, "churn", system="systemd")["name"] == "ithax-ml-churn"
    elsewhere = first["text"].replace(str(model.store.path), "/srv/other")
    (tmp_path / "ithax-ml-churn.service").unlink()
    (tmp_path / first["file"]).write_text(elsewhere)
    assert text_for(model.store, "churn", system="systemd")["name"] == f"{first['name']}-2"


@pytest.mark.parametrize(
    ("folder_", "plain"),
    [("Köln Umsatz", "Koln-Umsatz"), ("客户", "[0-9a-f]{8}"), ("a" * 200, "a" * 60), ("-x.", "x")],
)
def test_a_service_has_a_name_that_linux_allows(folder_, plain):
    import re
    from pathlib import Path

    assert re.fullmatch(plain, keep_running._plain(Path("/srv") / folder_))


def test_a_second_installation_keeps_the_key(model):  # noqa: F811
    found = text_for(model.store, "churn", system="systemd", host="0.0.0.0")
    assert "test -s /etc/" in found["commands"].splitlines()[0] and "unless there is one" in found["note"]


def test_the_record_can_be_kept_for_some_days(model, capsys):  # noqa: F811
    row = people(1).drop("left", "day").to_dicts()
    TestClient(create_app(folder(model), watch=True)).post("/v1/predict", json={"rows": row})
    at = ["live", "-p", str(model.store.path), "--model", "churn@1"]
    for said, kept in (("90", 90), ("always", None)):
        main([*at, "--keep", said])
        assert watch.arrival(model.store, "churn")["keep"] == kept
    assert "for ever" in capsys.readouterr().err


# ---- streams


def test_an_empty_line_is_no_rejected_row(split):
    scorer = Scorer(split.store.path / "runs" / split.train("logistic")["id"])
    row = json.dumps(people(1).to_dicts()[0], default=str).encode()
    good, bad = score_batch(scorer, "s", [Record(0, 1, row), Record(1, 2, b""), Record(2, 3, b"  ")])
    assert len(good) == 1 and not bad


def test_a_column_called_like_a_field_of_the_stream_is_refused(tmp_path):
    rows = people(400).rename({"id": "offset"})
    path = made(tmp_path, "classification", rows, {"left": "target", "offset": "id"}, "logistic")
    with pytest.raises(PipelineError, match="offset"):
        run_stream(Scorer(path), None, None, None)


def test_rows_are_written_before_their_place_is_saved(split, tmp_path):
    """After a crash the last rows may come twice, but never not at all."""
    scorer = Scorer(split.store.path / "runs" / split.train("logistic")["id"])
    lines = [json.dumps(r, default=str) for r in people(5).to_dicts()]
    (tmp_path / "in.jsonl").write_text("\n".join(lines) + "\n")

    class Full(JsonlSink):
        def write(self, rows):
            raise OSError("no space")

    at, out = tmp_path / "at.json", tmp_path / "out.jsonl"
    with pytest.raises(OSError, match="no space"):
        run_stream(
            scorer,
            FileSource(tmp_path / "in.jsonl", at),
            Full(out),
            JsonlSink(tmp_path / "bad"),
            follow=False,
        )
    again = FileSource(tmp_path / "in.jsonl", at)
    done = run_stream(scorer, again, JsonlSink(out), JsonlSink(tmp_path / "bad"), follow=False)
    assert done["scored"] == 5 and len(out.read_text().splitlines()) == 5


# ---- learning again


def test_the_same_renewal_twice_makes_nothing_twice(shop, march, tmp_path):  # noqa: F811
    source = str(tmp_path / "march.csv")
    first, before = shop.renew("churn", source), set(shop.store.manifest()["tables"])
    second = shop.renew("churn", source)
    assert second["unchanged"] and (second["model"], second["table"]) == (first["model"], first["table"])
    assert (second["rows"], second["added"]) == (first["rows"], first["added"])
    assert set(shop.store.manifest()["tables"]) == before and len(shop.models()[0]["versions"]) == 2
    assert shop.renew("churn", source, save="own")["version"] == 3  # with a name of its own it is wanted
    shop.withdraw("churn@3", **WHO)
    shop.withdraw("churn@2", **WHO)
    assert shop.renew("churn", source)["version"] == 4


def test_a_renewal_is_the_same_only_with_the_same_kind_of_model_and_rows(shop, march, tmp_path):  # noqa: F811
    source, april = str(tmp_path / "march.csv"), str(tmp_path / "april.csv")
    first = shop.renew("churn", source)
    learned = shop.store.manifest()["active_split"]
    other = shop.register(shop.train("random_forest"), "churn")["version"]
    shop.promote("churn", other, waive=True, **WHO)
    forest = shop.renew("churn", source)
    assert "unchanged" not in forest and forest["table"] == first["table"]
    assert training.get_run(shop.store, forest["run"])["model"] == "random_forest"
    assert shop.renew("churn", source)["model"] == forest["model"]
    assert shop.store.manifest()["active_split"] == learned

    # other rows in a table that has the name of one that is gone
    shop.remove_table(first["table"], accept_losses=True)
    pl.read_csv(source)[10:].write_csv(april)
    later = shop.renew("churn", april)
    assert later["table"] == first["table"] and "unchanged" not in later
    shop.withdraw(later["model"], **WHO)
    again = shop.renew("churn", april)
    assert "unchanged" not in again and again["version"] > later["version"]


def test_a_renewal_takes_the_next_name_when_another_program_was_faster(shop, march, tmp_path, monkeypatch):  # noqa: F811
    from lowcodeml import collected

    keep, tried = collected._keep_table, []

    def raced(store, table, *about):
        tried.append(table)
        if len(tried) == 1:
            store.update(lambda m: m["tables"].update({table: m["tables"]["customers"]}))
            raise PipelineError("taken", "taken")
        keep(store, table, *about)

    monkeypatch.setattr(collected, "_keep_table", raced)
    assert (
        shop.renew("churn", str(tmp_path / "march.csv"))["table"] == "customers_with_outcomes_2" == tried[1]
    )


# ---- assistants


@pytest.fixture
def home(tmp_path):
    (tmp_path / "work").mkdir()
    (tmp_path / "shared").mkdir()
    return tmp_path


@pytest.fixture
def used(home):
    people(600).write_csv(home / "people.csv")
    p = lc.create(home / "work" / "demo", task="classification")
    p.add(home / "people.csv", "people")
    p.roles("people", left="target", id="id", branch="ignore", day="ignore")
    p.split("people")
    for _ in range(2):
        p.register(p.train("logistic"), "churn")
    counted.as_it_looks(p.store)
    return p


@pytest.mark.anyio
async def test_a_run_can_be_given_as_a_number(home, used):
    client, asked = connect(server(home).mcp, YES)
    call = Assistant(client, asked)
    async with client:
        named = await call("explain_model", project="demo", run="1")
        assert await call("explain_model", project="demo", run=1) == named
        assert (await call("compare_runs", project="demo", runs=[1, 2]))["runs"]


@pytest.mark.anyio
async def test_a_yes_counts_only_for_what_was_live_when_it_was_asked(home, used):
    used.promote("churn", 1, waive=True, **WHO)

    async def meanwhile(_, params):
        used.withdraw("churn@1", **WHO)
        return YES

    async with Client(server(home).mcp, mode="legacy", elicitation_callback=meanwhile) as client:
        asked = {"project": "demo", "name": "churn", "version": 2, "reason": "better", "waive": True}
        done = await client.call_tool("promote_model", asked)
    assert done.is_error and used.models()[0]["production"] is None


@pytest.mark.anyio
async def test_the_error_about_a_plan_names_the_way(home):
    rows = series("day", 200).with_columns(promo=pl.lit(1.0))
    rows = rows.with_columns(promo=pl.int_range(pl.len()).cast(pl.Float64) % 3)
    rows.write_csv(home / "sales.csv")
    p = lc.create(home / "work" / "demo", task="forecasting")
    p.add(home / "sales.csv", "sales")
    p.roles("sales", **SHOP, promo="ahead")
    p.split("sales", every="day", horizon=7)
    p.train("ridge")
    counted.as_it_looks(p.store)
    p.assistants(things=["sales.shop"])
    client, asked = connect(server(home).mcp, YES)
    async with client:
        said = await Assistant(client, asked).refused("forecast", project="demo", run="1", table="sales")
        assert "Plan missing" in said and "`plan`" in said


def test_numbers_become_text_only_where_text_is_wanted():
    shape = {
        "properties": {
            "run": {"type": "string"},
            "runs": {"anyOf": [{"type": "array", "items": {"type": "string"}}, {"type": "null"}]},
            "rows": {"type": "integer"},
            "either": {"anyOf": [{"type": "string"}, {"type": "number"}]},
        }
    }
    given = {"run": 1, "runs": [1, "2"], "rows": 3, "either": 4, "more": 5}
    assert mcp_server._as_text(given, shape) == {
        "run": "1",
        "runs": ["1", "2"],
        "rows": 3,
        "either": 4,
        "more": 5,
    }
    assert mcp_server._as_text({"run": True, "runs": None}, shape) == {"run": True, "runs": None}


def test_a_model_that_can_never_be_judged_says_why(tmp_path):
    people(600).drop("id").write_csv(tmp_path / "people.csv")
    p = lc.create(tmp_path / "demo", task="classification")
    p.add(tmp_path / "people.csv", "people")
    p.roles("people", left="target", branch="ignore", day="ignore")
    p.split("people")
    p.register(p.train("logistic"), "churn")
    p.promote("churn", 1, waive=True, **WHO)
    order = ["score", "-p", str(p.store.path), "--model", "churn@1", "--in", str(tmp_path / "people.csv")]
    assert main([*order, "--out", str(tmp_path / "out.csv"), "--watch"]) == 0
    assert "no identifier column" in p.live_use("churn@1")["waiting"]["words"]


def test_a_pipeline_shows_later_what_was_new(tmp_path):
    line = {"started": "2027-01-01T00:00:00+00:00", "result": "done", "who": "Ada", "says": "Good."}
    assert "pay is gone" in cli.show_past_run({**line, "news": ["people: pay is gone"]})


def test_setup_says_that_fewer_tools_can_be_given(tmp_path, capsys):
    assert main(["mcp", str(tmp_path), "--setup"]) == 0 and "--tools data,explore" in capsys.readouterr().out
