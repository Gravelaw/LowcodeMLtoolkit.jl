"""What an assistant hears under "Results only", what it is asked about, and the commands that it hands to a person."""

import argparse
import datetime as dt
import json
import os
import random
import re
import shlex

import polars as pl
import pytest
from conftest import people
from test_mcp import NO, YES, Assistant, anyio_backend, connect, server  # noqa: F401

import lowcodeml as lc
from lowcodeml import answer_rules, cluster, counted, figures, mcp_server, net, places, registry, typed
from lowcodeml.cli import main

pytestmark = pytest.mark.anyio
P = {"project": "demo"}
T = {**P, "table": "people"}


@pytest.fixture
def home(tmp_path):
    (tmp_path / "work").mkdir()
    (tmp_path / "shared").mkdir()
    people(600).write_csv(tmp_path / "shared" / "people.csv")
    return tmp_path


@pytest.fixture
def demo(home):
    p = lc.create(home / "work" / "demo", task="classification")
    p.add(home / "shared" / "people.csv", "people")
    p.roles("people", left="target", id="id", branch="ignore", day="ignore")
    counted.as_it_looks(p.store)
    return p


def asking(home, reply=YES):
    client, asked = connect(server(home).mcp, reply)
    return client, asked, Assistant(client, asked)


# ---- numbers that came back empty


async def test_a_year_is_no_person_with_that_number(home):
    """Customers 1001 to 4000, and sales in 2021 and 2022."""
    chance = random.Random(1)
    rows = [
        {
            "customer_id": chance.randint(1001, 4000),
            "day": dt.date(2021, 1, 1) + dt.timedelta(chance.randrange(730)),
            "amount": round(chance.gauss(50, 9), 2),
        }
        for _ in range(4000)
    ]
    pl.DataFrame(rows).write_csv(home / "sales.csv")
    p = lc.create(home / "work" / "demo")
    p.add(home / "sales.csv", "sales")
    p.roles("sales", customer_id="group")
    counted.as_it_looks(p.store)
    client, _, call = asking(home)
    async with client:
        at = {**P, "table": "sales"}
        found = json.dumps(await call("month_filters", **at))
        assert "2021" in found and "(not sent)" not in found
        found = json.dumps(await call("averages", **at, value="amount", by="day:year"))
        assert '"2021"' in found
        assert "(not sent)" not in found


async def test_columns_that_move_together_are_sent_where_enough_people_have_both(home, demo):
    client, _, call = asking(home)
    async with client:
        found = await call("clustermap", **T)
        assert found["pairs"] and all("value" in one for one in found["pairs"]) and found["values"]
        found = await call("clustermap", **T, method="strength")
        assert found["pairs"][0]["rows"] > 5


def test_a_pair_of_columns_that_three_people_have_is_left_out(home):
    """Forty rows have both values, but they are about three people."""
    rows = [{"who": f"P{i}", "a": i * 1.5, "b": (i * 7) % 50, "c": None, "d": None} for i in range(200)]
    rows += [{"who": f"P{i % 3}", "a": None, "b": None, "c": i * 1.0, "d": i % 9} for i in range(40)]
    rows += [{"who": f"P{i}", "a": None, "b": None, "c": i * 2.0, "d": None} for i in range(200)]
    rows += [{"who": f"P{i}", "a": None, "b": None, "c": None, "d": i % 7} for i in range(200)]
    pl.DataFrame(rows, infer_schema_length=None).write_csv(home / "few.csv")
    p = lc.create(home / "work" / "few")
    p.add(home / "few.csv", "few")
    p.roles("few", who="group")
    counted.as_it_looks(p.store)

    def pair():
        return next(
            one
            for one in cluster.clustermap(p.store, "few")["pairs"]
            if {one["first"], one["second"]} == {"c", "d"}
        )

    assert pair()["rows"] == 40
    token = counted.ACTOR.set("an assistant")
    try:
        assert pair()["value"] is None and pair()["rows"] == 0
    finally:
        counted.ACTOR.reset(token)


async def test_a_regression_gives_its_ratios_and_effects(home, demo):
    client, _, call = asking(home)
    async with client:
        demo.steps("people", [{"op": "derive", "name": "visits", "formula": "round(age / 10)"}])
        found = await call("regression", **T, outcome="visits", factors=["age"], model="poisson")
        assert all({"rate_ratio", "rate_interval"} <= one.keys() for one in found["terms"])
        found = await call("regression", **T, outcome="left", factors=["age"])
        assert found["marginal_effects"] and found["pseudo_r_squared"] is not None


def test_a_difference_of_shares_is_offered_in_points():
    answer = {
        "estimand": "Share of 'yes' in 'a' minus the share in 'b'",
        "estimate": 0.1645,
        "interval": [0.1391, 0.19],
    }
    said = {n["name"]: n["said"] for n in figures.of_result({"answer": answer})}
    assert said["difference in points"] == "16.4" or said["difference in points"] == "16.5"
    assert said["lower end of the 95% range in points"] == "13.9"
    assert "difference in points" not in {
        n["name"]
        for n in figures.of_result({"answer": {**answer, "estimand": "Mean of 'a' minus mean of 'b'"}})
    }


async def test_a_text_comes_back_with_its_numbers_in_it(home, demo):
    client, _, call = asking(home)
    async with client:
        asked = {"table": "people", "first": "city", "second": "left"}
        await call("add_to_report", **P, title="", tool="relate_columns", arguments=asked)
        made = await call("write_report", **P, text="It rests on {1: rows used} rows.")
        assert re.fullmatch(r"It rests on \d+ rows\.", made["reads"])


# ---- what is asked first


async def test_rules_of_a_person_only_go_with_a_yes(home, demo):
    demo.rules("people", [{"column": "age", "min": 0}, {"column": "income", "min": 0}])
    answer_rules.set_rules(demo.store, "people", [{"when": "age < 30", "answer": "no", "share": 5}])
    mine = {"column": "age", "max": 150}
    client, asked, call = asking(home, NO)
    async with client:
        assert "said no" in await call.refused("set_table_rules", **T, rules=[])
        assert "Take away or change 2 rules of 'people'?" in asked[-1]
        assert "said no" in await call.refused("set_table_rules", **T, rules=[{"column": "age", "min": -5}])
        assert "said no" in await call.refused("set_answer_rules", **T, rules=[])
        assert "30" not in asked[-1]  # the form passes through the assistant's app
        before = len(asked)
        kept = demo.store.table_entry("people")["rules"]
        await call("set_table_rules", **T, rules=[*kept, mine])
        await call("set_table_rules", **T, rules=[*kept, {**mine, "max": 140}])  # one that it made itself
        assert len(asked) == before
    assert len(demo.store.table_entry("people")["rules"]) == 3 and answer_rules.of(demo.store, "people")


async def test_steps_of_a_person_only_go_with_a_yes(home, demo):
    first, second = {"op": "filter", "formula": "age > 1"}, {"op": "drop_missing", "columns": ["income"]}
    demo.steps("people", [first, second])
    client, asked, call = asking(home, NO)
    async with client:
        assert "said no" in await call.refused("set_table_steps", **T, steps=[{"step": 1}])
        assert "1 cleaning step of 'people'" in asked[-1]
        more = {"op": "filter", "formula": "age > 2"}
        await call("set_table_steps", **T, steps=[{"step": 1}, {"step": 2}, more])
        await call("set_table_steps", **T, steps=[{"step": 1}, {"step": 2}])
        assert len(asked) == 1


async def test_a_formula_for_a_score_is_saved_by_a_person(home, demo):
    client, asked, call = asking(home, NO)
    async with client:
        formula = "sum(actual ** 9) ** (1/9)"
        assert "said no" in await call.refused("add_metric", **P, name="mine", formula=formula)
        assert formula in asked[-1] and "one person" in asked[-1]


async def test_whether_answers_meet_a_rule_is_for_a_person(home, demo):
    demo.split("people", folds=2)
    demo.register(demo.train("logistic"), "churn")
    answer_rules.set_rules(demo.store, "people", [{"when": "age > 20", "answer": "yes"}])
    client, asked, call = asking(home)
    async with client:
        at = {**P, "name": "churn", "version": 1}
        found = next(g for g in await call("check_model", **at) if g["gate"] == answer_rules.GATE)
        assert "passed" not in found and "person" in found["detail"]
    heard = []
    demo.promote("churn", 1, by="ann", reason="a first one", waive=True)
    for share, seen in ((100, "WARNING, for you alone"), (1, "For you alone")):
        answer_rules.set_rules(demo.store, "people", [{"when": "age > 20", "answer": "yes", "share": share}])
        met = next(g for g in registry.gates(demo.store, "churn", 1) if g["gate"] == answer_rules.GATE)
        said = []
        client, asked, call = asking(home, None)
        async with client:
            said.append(await call.refused("promote_model", **at, reason="a first one", waive=True))
        client, asked, call = asking(home)
        async with client:
            made = await call("promote_model", **at, reason="a first one", waive=True)
            assert seen in asked[-1] and answer_rules.GATE not in json.dumps(made)
            said.append(made["waived"])
        heard.append((met["passed"], said))
    assert [passed for passed, _ in heard] == [False, True]
    assert heard[0][1] == heard[1][1]


async def test_only_a_person_sets_what_answers_must_meet(home, demo):
    client, asked, call = asking(home, NO)
    async with client:
        rules = [{"when": "income > 90000", "answer": "yes"}]
        assert "said no" in await call.refused("set_answer_rules", **T, rules=rules)
        assert "income > 90000" in asked[-1]
    client, asked, call = asking(home)
    async with client:
        await call("set_answer_rules", **T, rules=rules)
        await call("set_answer_rules", **T, rules=rules)
        assert len(asked) == 1  # nothing new
        await call("set_answer_rules", **T, rules=[{"when": "income > 80000", "answer": "yes"}])
        assert len(asked) == 2  # its own, too


def test_the_last_look_knows_a_month_and_a_year_from_a_person(tmp_path):
    somebody = ["Maria 1950", "Jansen 1951", "Mayer 1953", "Marc 1952", "August 1950"]
    pl.DataFrame({"who": [*somebody, "June"], "cust": [1953, 1954, 2021, 2022, 1955, 1956]}).write_csv(
        tmp_path / "t.csv"
    )
    p = lc.create(tmp_path / "p")
    p.add(tmp_path / "t.csv", "t")

    def look(node, years=()):
        return net.Net(p.store, {"t": {"who", "cust"}}, set(), lambda: set(), {}, years=years).clean(node)

    for one in somebody:
        assert look(f"Highest for {one}") == "Highest for (not sent)"
    assert look("Highest for May 2021 and January 2022") == "Highest for May 2021 and January 2022"
    assert "2021" not in look("cust = 2021")
    assert look("Highest for 2021") == "Highest for (not sent)"
    years = {"2021", "2022"}
    assert look({"label": "2021", "text": "Highest for 2021"}, years) == {
        "label": "2021",
        "text": "Highest for 2021",
    }
    assert look({"label": "1953"}, years) == {"label": "(not sent)"}
    for text in ("cust in [1953, 1954]", "cust in [2021, 2022]", "cust = 1953, 1954"):
        assert not set(re.findall(r"\d{4}", look(text, years)))


async def test_a_column_told_by_place_can_be_set_by_place(home):
    lc.create(home / "work" / "demo", task="classification")
    client, _, call = asking(home)
    async with client:
        await call("import_file", **P, folder="shared", file="people.csv", table="people")
        names = people(1).columns
        place = names.index("age") + 1
        await call(
            "set_columns", **T, types={f"column {place}": "number"}, roles={f"column {place}": "ignore"}
        )
    entry = lc.open(home / "work" / "demo").store.table_entry("people")
    assert entry["types"]["age"] == "number" and entry["roles"]["age"] == "ignore"


# ---- commands for a person


def test_a_name_in_a_command_is_one_word(demo, monkeypatch):
    nasty = "x; touch /tmp/hit `id` $(id) 'q'"
    said = typed.command(demo.store, "roles", "people", "--known-before", nasty)
    if os.name != "nt":
        assert shlex.split(said) == [
            *("ithax-ml", "roles", "people", "--known-before", nasty),
            *("-p", str(demo.store.path)),
        ]
    else:  # cmd and PowerShell have other signs, and no way to write some of them
        written = """ithax-ml roles people --known-before "x; touch /tmp/hit …id… …(id) 'q'" -p """
        assert said == written + typed.word(demo.store.path)
    monkeypatch.setattr(typed.os, "name", "nt")
    assert typed.word('a "b" $(c) %d%') == '"a …b… …(c) …d…"'
    assert typed.word("plain_1") == "plain_1"


def test_every_command_that_an_assistant_hands_on_exists(demo, monkeypatch):
    """Each call of `command` in the program is read, with a word in place of what is only known then."""
    import ast
    from pathlib import Path

    from lowcodeml import assistants, cli, gate

    parser, seen = cli.build_parser(), 0
    groups = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction)).choices
    for module in (mcp_server, gate, counted, assistants):
        for node in ast.walk(ast.parse(Path(module.__file__).read_text("utf-8"))):
            if not (isinstance(node, ast.Call) and ast.unparse(node.func) in ("command", "typed.command")):
                continue
            words = [
                a.value for a in ast.walk(node) if isinstance(a, ast.Constant) and isinstance(a.value, str)
            ]
            name, inside = words[0], groups[words[0]]
            subs = [a for a in inside._actions if isinstance(a, argparse._SubParsersAction)]
            if subs:
                inside = subs[0].choices[words[1]]
            known = {o for a in inside._actions for o in a.option_strings}
            asked = {o for w in words for o in re.findall(r"(?<!\S)--[a-z-]+", w)}
            assert asked <= known, (name, asked - known)
            seen += 1
    assert seen > 15


# ---- files that only a project names


def test_a_file_that_only_a_project_names_is_asked_about(home, demo, monkeypatch, capsys):
    other = home / "other.csv"
    people(50, seed=3).write_csv(other)
    place = demo.store.table_entry("people")["place"]
    assert not places.strange(place)

    def change(manifest):
        manifest["tables"]["people"]["place"] |= {"path": str(other), "mark": ""}

    demo.store.update(change)
    at = ["refresh", "people", "-p", str(demo.store.path)]
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda text: "n")
    assert main(at) != 0 and "Nothing was read" in capsys.readouterr().err
    assert demo.store.table_entry("people")["place"]["path"] == str(other)
    asked = []
    monkeypatch.setattr("builtins.input", lambda text: asked.append(text) or "y")
    assert main(at) == 0 and main(at) == 0
    assert len(asked) == 1 and str(other) in asked[0]
