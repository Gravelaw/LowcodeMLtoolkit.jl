"""The description for programmers: true for every kind of model, and with rows that can be sent as they are."""

import json
from datetime import date, datetime, timedelta

import jsonschema
import numpy as np
import polars as pl
import pytest
from conftest import people
from fastapi.testclient import TestClient
from test_multiclass import medals
from test_survival import patients
from test_watch import folder

import lowcodeml as lc
from lowcodeml import described
from lowcodeml import portable as core
from lowcodeml.cli import main
from lowcodeml.scoring import records_to_frame
from lowcodeml.serve import create_app


def made(tmp_path, task, rows, roles, model=None, find=None, split=None, **params):
    rows.write_csv(tmp_path / "rows.csv")
    p = lc.create(tmp_path / "made", task=task or "classification")
    p.add(tmp_path / "rows.csv")
    if roles:
        p.roles("rows", **roles)
    if find:
        run = getattr(p, find)("rows")
    else:
        p.split("rows", **(split or {}))
        run = p.train(model, **params)
    p.register(run, "it")
    return folder(p, "it")


def series(every, count=90):
    """Two shops with a value per period."""
    steps = {"hour": timedelta(hours=1), "day": timedelta(days=1), "week": timedelta(days=7)}
    if every == "month":
        when = [date(2015 + i // 12, i % 12 + 1, 1) for i in range(count)]
    elif every == "number":
        when = list(range(1900, 1900 + count))
    else:
        when = [datetime(2022, 1, 3) + i * steps[every] for i in range(count)]
        when = when if every == "hour" else [w.date() for w in when]
    noise = np.random.default_rng(0).normal(size=2 * count)
    parts = [
        pl.DataFrame({"when": when, "shop": shop, "sold": [100 + 9 * np.sin(i) + noise[i + k * count] for i in range(count)]})
        for k, shop in enumerate(["Oslo", "Rome"])
    ]  # fmt: skip
    return pl.concat(parts)


SHOP = {"sold": "target", "when": "time", "shop": "group"}
PEOPLE = {"left": "target", "id": "id"}
KINDS = {
    "yes or no": lambda t: made(t, "classification", people(), PEOPLE, "logistic"),
    "trees": lambda t: made(t, "classification", people(), PEOPLE, "lightgbm"),
    "network": lambda t: made(t, "classification", people(), PEOPLE, "neural_network"),
    "three classes": lambda t: made(t, "classification", medals(), {"medal": "target"}, "lightgbm"),
    "a number": lambda t: made(t, "regression", people().drop("left"), {"income": "target"}, "ridge"),
    "survival": lambda t: made(
        t, "survival", patients(300), {"days": "target", "progressed": "event", "patient": "id"}, "cox"
    ),
    "groups": lambda t: made(t, None, people().drop("left", "day"), None, find="find_groups"),
    "unusual rows": lambda t: made(t, None, people().drop("left", "day"), None, find="find_unusual"),
    **{
        f"forecast by {every}": lambda t, every=every, model=model: made(
            t, "forecasting", series(every), SHOP, model, split={"horizon": 4, "folds": 2}
        )
        for every, model in [
            ("hour", "lightgbm"),
            ("day", "ets"),
            ("week", "ridge"),
            ("month", "lightgbm"),
            ("number", "ets"),
        ]
    },
}


def whole(schema, about):
    """A schema with everything that it points to."""
    return {**schema, "components": about["components"]}


@pytest.mark.parametrize("kind", KINDS)
def test_the_example_can_be_sent_and_the_answer_is_as_described(tmp_path, kind):
    model = KINDS[kind](tmp_path)
    with TestClient(create_app(model)) as client:
        about = client.get("/openapi.json").json()
        predict = about["paths"]["/v1/predict"]["post"]
        sent = predict["requestBody"]["content"]["application/json"]
        said = predict["responses"]["200"]["content"]["application/json"]
        jsonschema.validate(sent["example"], whole(sent["schema"], about))
        reply = client.post("/v1/predict", json=sent["example"])
        assert reply.status_code == 200, reply.json()
        jsonschema.validate(reply.json(), whole(said["schema"], about))
        # The same columns as in the description, but not for sure the same choice of output.
        assert set(reply.json()["predictions"][0]) <= set(
            about["components"]["schemas"]["Answer"]["properties"]
        )
        bad = {"rows": [{**sent["example"]["rows"][0], next(iter(sent["example"]["rows"][0])): {"a": 1}}]}
        refused = client.post("/v1/predict", json=bad)
        assert refused.status_code == 422
        problem = predict["responses"]["422"]["content"]["application/problem+json"]["schema"]
        jsonschema.validate(refused.json(), whole(problem, about))
        assert set(about["components"]["schemas"]["Row"]["required"]) == set(
            client.get("/v1/schema").json()["inputs"]
        )


def test_no_value_of_a_single_person_is_shown(tmp_path):
    rows = people(400).with_columns(
        email=pl.format("p{}@example.org", "id"),
        client=pl.Series([f"client {i % 80}" for i in range(400)]),  # five rows each, but one client
        rare=pl.Series(["only me", "me too", None, "me three"] + ["common"] * 396),
    )
    roles = {"left": "target", "id": "id", "client": "group"}
    model = made(tmp_path, "classification", rows, roles, "logistic", split={"strategy": "group"})
    about = create_app(model).openapi()
    sent = about["paths"]["/v1/predict"]["post"]["requestBody"]["content"]["application/json"]["example"]
    row = sent["rows"][0]
    assert (row["id"], row["rare"]) == (1, "common")
    assert row.get("email", "text") == "text"
    assert row.get("client", "text") == "text"
    assert row["city"] in ("Oslo", "Rome", "Lima")
    text = json.dumps(about)
    assert "@" not in text
    assert "only me" not in text
    assert "client 7" not in text
    columns = about["components"]["schemas"]["Row"]["properties"]
    assert columns["age"]["type"] == ["number", "null"]  # it had blanks in training
    assert columns["income"]["type"] == "number"


def test_labels_count_people_and_not_their_rows():
    raw = pl.DataFrame({core.ROW: range(12), "a": ["x"] * 8 + ["y"] * 4, "who": [1] * 6 + [2, 3, 4, 5, 6, 7]})
    assert described.shared_labels(raw, {"a": "category"}) == {"a": "x"}
    assert described.shared_labels(raw, {"a": "category"}, raw["who"]) == {}
    assert described.shared_labels(raw, {"a": "text"}) == {}


def test_a_service_describes_the_version_that_answers(split):
    for model in ("logistic", "lightgbm"):
        split.register(split.train(model), "churn")
    split.promote("churn", 1, by="Ada", reason="first", waive=True)
    app = create_app(folder(split), follow=True)
    first = app.openapi()
    assert "version 1" in first["info"]["description"]
    assert app.openapi() is first  # worked out once per version
    split.promote("churn", 2, by="Ada", reason="better", waive=True)
    app.state.follower.look()
    assert "version 2" in app.openapi()["info"]["description"]


def test_the_command_prints_the_same(tmp_path, capsys):
    model = KINDS["yes or no"](tmp_path)
    assert main(["model", "describe", "-p", str(tmp_path / "made"), "it@1", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == json.loads(json.dumps(create_app(model).openapi()))


def test_a_number_for_a_column_with_decimal_commas_keeps_its_value():
    rows = [{"a": v} for v in (1234.5, 0.125, 7, "1.200,50", 1e-7, None)]
    frame, _ = records_to_frame(rows, {"a": "amount_comma"})
    found = frame.select(core.cast_expr("a", "amount_comma", pl.String))["a"].to_list()
    assert found == [1234.5, 0.125, 7.0, 1200.5, 1e-7, None]


@pytest.mark.parametrize("kind", ["people", "forecast"])
def test_columns_with_a_new_name_are_described_by_the_name_in_the_file(tmp_path, kind):
    """Whoever sends rows knows the names of the file, not those that a table step gave."""
    p = lc.create(tmp_path / "p", task="forecasting" if kind == "forecast" else "classification")
    rows = series("month") if kind == "forecast" else people(300)
    rows.write_csv(tmp_path / "rows.csv")
    p.add(tmp_path / "rows.csv")
    first = list(rows.columns)
    p.rename("rows", {c: f"{c} (new)" for c in first}, save=True)
    if kind == "forecast":
        p.roles("rows", **{f"{c} (new)": role for c, role in SHOP.items()})
        p.split("rows", horizon=4, folds=2)
        p.register(p.train("ridge"), "m")
    else:
        p.roles("rows", **{"id (new)": "id", "left (new)": "target"})
        p.split("rows")
        p.register(p.train("logistic"), "m")
    client = TestClient(create_app(p.store.path / "models" / "m" / "0001"))
    about = client.get("/openapi.json").json()
    row = about["components"]["schemas"]["Row"]["properties"]
    assert set(row) <= set(first)
    sent = about["paths"]["/v1/predict"]["post"]["requestBody"]["content"]["application/json"]["example"]
    assert client.post("/v1/predict", json=sent).status_code == 200
    if kind == "people":
        assert "In training from" in row["income"]["description"]
        assert sent["rows"][0]["id"] == 1  # not the middle one, which is still somebody's
        far = [sent["rows"][0] | {"income": 1e6}]
        assert client.post("/v1/predict", json={"rows": far, "strict": True}).status_code == 422
