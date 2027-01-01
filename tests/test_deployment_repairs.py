"""What people and programs see of a model in use: what they decide on, places in lists, and who takes a connection."""

import asyncio
import json
import os
import socket

import numpy as np
import polars as pl
import pytest
from conftest import people
from fastapi.testclient import TestClient
from test_against import people as shoppers
from test_against import shop  # noqa: F401
from test_described import made, series
from test_mcp import anyio_backend, home, server  # noqa: F401
from test_order_in_lists import races  # noqa: F401
from test_watch import folder

import lowcodeml as lc
from lowcodeml import counted, keep_running, registry, serve
from lowcodeml.cli import main
from lowcodeml.portable import PipelineError
from lowcodeml.scoring import Scorer
from lowcodeml.serve import create_app
from lowcodeml.stream import JsonlSink, Record, run_stream, score_batch

WHO = {"by": "dana", "reason": "test"}


@pytest.fixture
def model(split):
    for _ in range(2):
        split.register(split.train("logistic"), "churn")
    split.promote("churn", 1, waive=True, **WHO)
    return split


# ---- deciding about what is live


def test_taking_out_of_use_is_about_what_was_live_then(model):
    model.promote("churn", 2, waive=True, **WHO)
    with pytest.raises(PipelineError, match="Production is now version 2, not 1") as refused:
        model.withdraw("churn@2", expected=1, **WHO)
    assert refused.value.code == "changed" and model.models()[0]["production"] == 2
    model.withdraw("churn@2", expected=2, **WHO)


def test_the_command_line_has_the_same_guard(model, capsys):
    at, who = ["-p", str(model.store.path)], ["--by", "dana", "--reason", "test"]
    assert main(["model", "promote", *at, "churn@2", "--waive", "--from", "2", *who]) == 8
    assert main(["model", "withdraw", *at, "churn@1", "--from", "2", *who]) == 8
    assert model.models()[0]["production"] == 1
    assert main(["model", "withdraw", *at, "churn@2", "--from", "1", *who]) == 0
    assert main(["model", "promote", *at, "churn@2", "--waive", *who]) == 4


def test_a_version_withdrawn_during_the_checks_does_not_go_live(model, monkeypatch):
    gates = registry.gates

    def meanwhile(store, name, version):
        found = gates(store, name, version)
        registry.withdraw(store, "churn@2", **WHO)
        return found

    monkeypatch.setattr(registry, "gates", meanwhile)
    with pytest.raises(PipelineError, match="taken out of use"):
        model.promote("churn", 2, waive=True, **WHO)
    assert model.models()[0]["production"] == 1


def test_one_check_can_be_waived_by_name(model):
    failed = [c["gate"] for c in registry.gates(model.store, "churn", 2) if not c["passed"]]
    assert "final evaluation" in failed and len(failed) > 1
    with pytest.raises(PipelineError) as refused:
        model.promote("churn", 2, waive=["final evaluation"], **WHO)
    assert [c["gate"] for c in refused.value.details] == [g for g in failed if g != "final evaluation"]
    with pytest.raises(PipelineError, match="There is no check 'finl'"):
        model.promote("churn", 2, waive=["finl"], **WHO)
    assert model.promote("churn", 2, waive=failed, **WHO)["production"] == 2


@pytest.mark.anyio
async def test_an_assistant_asks_again_when_another_version_went_live(home):  # noqa: F811
    from mcp.client import Client
    from mcp.types import ElicitResult

    p = lc.create(home / "work" / "demo", task="classification")
    p.add(home / "shared" / "people.csv", "people")
    p.roles("people", left="target", id="id", branch="ignore", day="ignore")
    p.split("people")
    p.register(p.train("logistic"), "churn")
    p.register(1, "churn")
    p.promote("churn", 1, waive=True, **WHO)
    counted.as_it_looks(p.store)

    async def show(_, question):
        assert "It is not live" in question.message
        p.promote("churn", 2, waive=True, **WHO)  # while the form is open
        return ElicitResult(action="accept", content={"approve": True, "name": "Ada"})

    async with Client(server(home).mcp, mode="legacy", elicitation_callback=show) as client:
        asked = {"project": "demo", "name": "churn", "version": 2, "reason": "I dislike it"}
        done = await client.call_tool("withdraw_model", asked)
    assert done.is_error and "Production is now version 2" in done.content[0].text
    assert p.models()[0]["production"] == 2


# ---- answers


@pytest.fixture
def ranked(races):  # noqa: F811
    p = races("speed")
    p.register(p.train("ridge", within="race"), "order")
    return Scorer(folder(p, "order")), pl.read_csv(p.store.path.parents[1] / "races.csv")[:16]


def test_places_of_yes_and_no_when_a_row_is_left_out(races):  # noqa: F811
    p = races("won")
    p.register(p.train("logistic", within="race"), "first")
    scorer = Scorer(folder(p, "first"))
    sent = pl.read_csv(p.store.path.parents[1] / "races.csv")[:16].drop("speed", "won").to_dicts()
    key = next(k for k, v in sent[3].items() if isinstance(v, float))
    sent[3][key] = "fast"
    for output in ("both", "probability", "label"):
        each = scorer.each_record(sent, output)
        assert len(each.answers) == 15
        by = "won" if output == "probability" else "won_probability"
        if output == "label":
            assert all("won_place" not in a for a in each.answers) and "is not told" in each.notes[-1]
            continue
        for race in {a["race"] for a in each.answers}:
            rows = sorted((a for a in each.answers if a["race"] == race), key=lambda a: a["won_place"])
            assert [a["won_place"] for a in rows] == [*range(1, len(rows) + 1)]
            assert [a[by] for a in rows] == sorted((a[by] for a in rows), reverse=True)


def test_places_in_lists_are_only_told_for_whole_lists(ranked, tmp_path, capsys):
    scorer, rows = ranked
    sent = rows.drop("speed", "won").to_dicts()
    whole = {r["horse"]: r["speed_place"] for r in scorer.records(sent)[0]}
    lines = [Record(i, i + 1, json.dumps(r).encode()) for i, r in enumerate(sent)]
    good, _ = score_batch(scorer, "here", lines[:5])
    assert len(good) == 5 and all("speed_place" not in r and "speed" in r for r in good)

    class Nothing:
        name, ended = "here", True

        def poll(self, *_):
            return []

    sinks = JsonlSink(tmp_path / "a"), JsonlSink(tmp_path / "b")
    run_stream(scorer, Nothing(), *sinks, follow=False)
    assert "speed_place is left out" in capsys.readouterr().err

    with TestClient(create_app(scorer.folder)) as client:
        answer = client.get("/openapi.json").json()["components"]["schemas"]["Answer"]["properties"]
        assert "same race" in answer["speed_place"]["description"]
        # One bad row makes the others go through in parts. Their places still hold for the whole list.
        bad = [*sent[:3], {**sent[3], "form": "much"}, *sent[4:]]
        reply = client.post("/v1/predict", json={"rows": bad, "on_error": "skip"}).json()
        assert any("Rows were left out" in w for w in reply["warnings"])
        gone = whole[sent[3]["horse"]]
        for one in reply["predictions"]:
            first = one["race"] == sent[3]["race"]
            assert one["speed_place"] == whole[one["horse"]] - (first and whole[one["horse"]] > gone)


@pytest.mark.parametrize("large", [True, False])
def test_an_id_has_one_type_whatever_comes_with_it(tmp_path, large):
    rows = people().with_columns(pl.col("id") + (2**53 if large else 0))
    model = made(tmp_path, "classification", rows, {"left": "target", "id": "id"}, "logistic")
    row = rows.drop("left").with_columns(pl.col("day").cast(pl.String)).to_dicts()[0]
    with TestClient(create_app(model)) as client:
        answer = client.get("/openapi.json").json()["components"]["schemas"]["Answer"]["properties"]["id"]
        assert answer["type"] == ["string" if large else "integer", "null"]
        for sent in ([5], [5, *([2**53 + 9] if large else [7])]):
            reply = client.post("/v1/predict", json={"rows": [{**row, "id": i} for i in sent]}).json()
            assert [r["id"] for r in reply["predictions"]] == [str(i) if large else i for i in sent]


def test_the_description_has_the_coming_periods_of_a_known_column(tmp_path):
    rows = series("day").with_columns(promo=pl.int_range(pl.len()) % 7 // 6)
    roles = {"sold": "target", "when": "time", "shop": "group", "promo": "ahead"}
    model = made(tmp_path, "forecasting", rows, roles, "ridge", split={"horizon": 4, "folds": 2})
    with TestClient(create_app(model)) as client:
        post = client.get("/openapi.json").json()["paths"]["/v1/predict"]["post"]
        sent = post["requestBody"]["content"]["application/json"]["example"]
        assert [r["sold"] for r in sent["rows"][-4:]] == [None] * 4 and sent["rows"][-5]["sold"] is not None
        assert client.post("/v1/predict", json=sent).status_code == 200


def test_a_model_without_an_example_is_still_described(tmp_path):
    rng = np.random.default_rng(0)
    doses = [f"{d:.3f} mg" for d in rng.uniform(1, 9, 400)]
    rows = people().with_columns(dose=pl.Series(doses))
    rows.write_csv(tmp_path / "rows.csv")
    p = lc.create(tmp_path / "made", task="classification")
    p.add(tmp_path / "rows.csv")
    p.steps("rows", [{"op": "derive", "name": "mg", "formula": 'in_unit(dose, "mg")'}])
    p.roles("rows", left="target", id="id", dose="ignore")
    p.split("rows")
    p.register(p.train("logistic"), "it")
    with TestClient(create_app(folder(p, "it"))) as client:
        reply = client.get("/openapi.json")
        assert reply.status_code == 200
        about = reply.json()
        assert "dose" in about["components"]["schemas"]["Row"]["properties"]
        assert "made up" not in about["info"]["description"]


def test_a_customer_who_came_back_is_new_to_a_version(shop, tmp_path):  # noqa: F811
    rows = shoppers(1000, 0, 1)
    assert "day" not in rows.columns
    p = lc.create(tmp_path / "dated", task="classification")
    target = next(
        c for c in rows.columns if rows[c].dtype in (pl.String, pl.Boolean) and rows[c].n_unique() == 2
    )
    dated = rows.with_columns(day=pl.lit("2025-01-10"))
    dated.write_csv(tmp_path / "january.csv")
    p.add(tmp_path / "january.csv", "visits")
    p.roles("visits", **{target: "target", "id": "id", "day": "time"})
    p.split("visits", strategy="random")
    p.register(p.train("logistic"), "churn")
    p.register(p.train("baseline"), "churn")
    dated.with_columns(day=pl.lit("2025-02-10")).write_csv(tmp_path / "february.csv")
    found = p.compare_versions("churn@1", "churn@2", source=str(tmp_path / "february.csv"))
    assert found["rows"] == 1000 and not any(found["left_out"].values())
    again = p.compare_versions("churn@1", "churn@2", source=str(tmp_path / "january.csv"))
    # The rows it learned from are known by id and day. The 200 test rows are locked, in a file too.
    assert sum(again["left_out"].values()) == 800
    assert again["rows"] == 0 and again["locked"] == {"churn@1": 200}


# ---- the service


def test_a_service_for_other_computers_says_where_its_key_goes(model):
    here = keep_running.text_for(model.store, "churn", system="systemd")
    assert "--host" not in here["text"] and f"EnvironmentFile=-/etc/{here['name']}.env" in here["text"]
    assert "API_KEY" not in here["commands"]
    there = keep_running.text_for(
        model.store, "churn", system="systemd", host="0.0.0.0", certificate="/etc/c.pem"
    )
    where = os.path.abspath("/etc/c.pem").replace("\\", "\\\\")  # with a drive on Windows
    assert f'"--host" "0.0.0.0" "--certificate" "{where}"' in there["text"]
    assert (
        there["commands"].startswith("python3 -c") and f"sudo rm /etc/{here['name']}.env" in there["remove"]
    )
    for system in ("task", "winsw"):
        assert "setx /M" in keep_running.text_for(model.store, "churn", system=system, host="0.0.0.0")["note"]


def test_silent_connections_are_closed(model, monkeypatch):
    """A client that says nothing, and one that never ends its request, lose their place. Others are answered."""
    monkeypatch.setattr(serve, "WHOLE_REQUEST", 1.2)
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]

    async def tries():
        silent = await asyncio.open_connection("127.0.0.1", port)
        slow = await asyncio.open_connection("127.0.0.1", port)
        slow[1].write(b"POST /v1/predict HTTP/1.1\r\nHost: localhost\r\nContent-Length: 50\r\n\r\n{")
        await slow[1].drain()
        for reader, _ in (silent, slow):
            await asyncio.wait_for(reader.read(), 10)
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(b"GET /health HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n")
        return await asyncio.wait_for(reader.read(), 10)

    import threading

    import uvicorn

    began, kept = threading.Event(), []
    start = uvicorn.Server.startup

    async def startup(self, sockets=None):
        kept.append(self)
        await start(self, sockets)

    monkeypatch.setattr(uvicorn.Server, "startup", startup)
    path = folder(model, "churn")
    thread = threading.Thread(target=serve.serve, args=(path, "127.0.0.1", port), kwargs={"ready": began.set})
    thread.start()
    assert began.wait(60)
    try:
        assert b"200 OK" in asyncio.run(tries())
    finally:
        kept[0].should_exit = True
        thread.join(30)
