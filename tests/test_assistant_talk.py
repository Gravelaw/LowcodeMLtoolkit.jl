"""What an assistant met in whole conversations: each answer has to lead on to the next step."""

import datetime as dt
import json
import re
import tomllib

import numpy as np
import polars as pl
import pytest
from conftest import people
from playwright.sync_api import expect
from test_mcp import YES, Assistant, connect, load, server
from test_ui import page, workbench  # noqa: F401

import lowcodeml as lc
from lowcodeml import assistants, counted, report
from lowcodeml.actions import run_action
from lowcodeml.cli import main
from lowcodeml.portable import PipelineError

P = {"project": "demo"}
T = {**P, "table": "people"}


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def home(tmp_path):
    (tmp_path / "work").mkdir()
    (tmp_path / "shared").mkdir()
    people(400).write_csv(tmp_path / "shared" / "people.csv")
    return tmp_path


@pytest.fixture
def shops(tmp_path):
    """Two shops with 60 days each, and a model that forecasts them."""
    days = [dt.date(2024, 1, 1) + dt.timedelta(days=i) for i in range(60)]
    sold = [
        {"day": d, "shop": s, "sold": 100.0 * k + i % 7}
        for k, s in ((1, "North"), (2, "South"))
        for i, d in enumerate(days)
    ]
    pl.DataFrame(sold).write_csv(tmp_path / "sales.csv")
    p = lc.create(tmp_path / "projects" / "shops", task="forecasting")
    p.add(tmp_path / "sales.csv", "sales")
    p.roles("sales", sold="target", day="time", shop="group")
    p.split("sales", horizon=5, folds=2)
    p.train("ridge")
    return p


@pytest.mark.anyio
async def test_a_test_in_the_log_can_be_found_and_run_again(home):
    """Under "Results only" the log gives the number that test_again asks for, and the chances, but no figure of a group."""
    client, asked = connect(server(home).mcp, YES)
    async with client:
        call = Assistant(client, asked)
        await load(call)
        p = lc.open(home / "work" / "demo")
        counted.as_it_looks(p.store)
        await call("compare_groups", **T, value="income", group="left")
        p.compare_groups("people", "age", "left")  # by the person
        mine, theirs = sorted(await call("test_log", **P), key=lambda one: one["number"])
        assert (mine["number"], theirs["number"]) == (1, 2)
        assert 0 <= float(mine["p"]) <= 1 and "p" not in theirs
        assert not {"estimate", "interval", "statistic", "rows"} & (mine.keys() | theirs.keys())
        assert await call("test_again", **P, number=theirs["number"])


@pytest.fixture
def wards(home):
    """Three people are in ward R and earn far more; the other four wards have forty each."""
    rows = [
        {"badge": 1000 + i, "ward": w, "pay": pay + i % 9, "age": 30 + i * 7 % 30}
        for i, (w, pay) in enumerate(
            [("R", 900)] * 3 + [(w, 100) for w in ("North", "South", "East", "West") for _ in range(40)]
        )
    ]
    pl.DataFrame(rows).write_csv(home / "staff.csv")
    p = lc.create(home / "work" / "demo")
    p.add(home / "staff.csv", "staff")
    p.roles("staff", badge="id")
    counted.as_it_looks(p.store)
    return p


PAY = {**P, "table": "staff", "value": "pay", "group": "ward"}


async def the_log(home, *calls) -> list[dict]:
    client, asked = connect(server(home).mcp, YES)
    async with client:
        call = Assistant(client, asked)
        for tool, arguments in calls:
            await call(tool, **arguments)
        return sorted(await call("test_log", **P), key=lambda one: one["number"])


@pytest.mark.anyio
async def test_a_p_value_from_a_looser_rule_stays_here(home, wards):
    """The three people of ward R were a group while rows were allowed."""
    wards.assistants(send="rows")
    [loose] = await the_log(home, ("compare_groups", PAY))
    assert loose["p"] < 1e-6
    wards.assistants(send="results")
    old, new = await the_log(home, ("compare_groups", PAY))
    assert "p" not in old and "p_adjusted" not in old and "p_holm" not in old
    assert float(new["p"]) > 0.01
    wards.report(smallest=10)
    assert all("p" not in one for one in await the_log(home)), "the smallest group is larger now"


@pytest.mark.anyio
async def test_an_adjusted_p_value_tells_nothing_about_the_tests_of_a_person(home, wards):
    [alone] = await the_log(home, ("compare_groups", PAY))
    assert float(alone["p_adjusted"]) == float(alone["p_holm"]) == float(alone["p"])
    wards.compare_groups("staff", "age", "ward")
    mine, theirs = await the_log(home)
    assert float(mine["p"]) == float(alone["p"])
    assert not {"p_holm", "p_adjusted"} & mine.keys() and not {"p", "p_holm", "p_adjusted"} & theirs.keys()
    assert "counts 2 tests" in mine["note"]
    # Inside a question of its own, the tests of a person don't count.
    named = (await the_log(home, ("compare_groups", {**PAY, "value": "age", "family": "ages"})))[-1]
    assert "p_adjusted" in named and "p_holm" not in named


@pytest.mark.anyio
async def test_the_log_says_no_label_of_a_few(home, wards):
    wards.compare_groups("staff", "pay", "ward", groups=["R", "North"])
    wards.compare_groups("staff", "pay", "ward", control="R")
    wards.compare_groups("staff", "pay", "ward", where='ward != "R"')
    few, control, rows = (one["variables"] for one in await the_log(home))
    assert few["groups"] in (["North"], ["(not sent)", "North"]) and control["control"] == "(not sent)"
    assert few["value"] == "pay" and few["group"] == "ward" and '"R"' not in rows["where"]


@pytest.mark.anyio
async def test_what_a_person_wrote_into_a_rule_stays_here(home):
    """A limit or a label in a rule can be that of one person, wherever the rule is told."""
    p = lc.create(home / "work" / "demo", task="classification")
    p.add(home / "shared" / "people.csv", "people")
    p.roles("people", left="target", id="id", day="ignore", branch="ignore")
    counted.as_it_looks(p.store)
    p.split("people")
    p.register(p.train("logistic"), "churn")
    run_action(
        p.store,
        "rules",
        {"table": "people", "rules": [{"column": "age", "max": 99, "when": "income > 34567.25"}]},
    )
    run_action(
        p.store,
        "answer_rules",
        {"table": "people", "rules": [{"when": "income > 34567.25", "answer": "yes"}]},
    )
    client, asked = connect(server(home).mcp, YES)
    async with client:
        for tool, more in (
            ("describe_project", {}),
            ("check_model", {"name": "churn", "version": 1}),
            ("promote_model", {"name": "churn", "version": 1, "reason": "to try it"}),
        ):
            result = await client.call_tool(tool, {**P, **more})
            text = result.content[0].text
            assert "34567" not in text, (tool, text)
            # Whether the answers meet the rules of a person is for that person alone.
            assert tool != "describe_project" or "income > …" in text, text
        # What the assistant says itself is no news to it.
        rule = {"when": "income > 45678.5", "answer": "yes"}
        assert "45678.5" in json.dumps(await Assistant(client, asked)("set_answer_rules", **T, rules=[rule]))


# Typed by a person. Each has a value of its own to look for: 98765.3, 41234.5, 23456.5, a ward and a pattern.
TYPED = [
    {"column": "age", "max": 99, "when": "income > 98765.3"},
    {"formula": "income < 41234.5"},
    {"formula": "twice < 23456.5"},
    {"column": "age", "min": 3.21, "when": "ward == 'Quillburg'"},
    {"column": "ward", "allowed": ["North", "Quillburg"], "level": "stop"},
    {"column": "ward", "pattern": "North|Quillburg"},
]
PLAIN = [
    {"column": "age", "max": 61.123, "level": "stop"},
    {"column": "ward", "allowed": ["North"], "level": "warn"},
    {"unique": ["id"], "level": "warn"},
]


@pytest.fixture
def ruled(home):
    """A project whose rules hold what a person typed, among them the ward of a single row."""
    ward = pl.when(pl.int_range(pl.len()) == 7).then(pl.lit("Quillburg")).otherwise(pl.lit("North"))
    people(400).with_columns(ward=ward).write_csv(home / "shared" / "people.csv")
    p = lc.create(home / "work" / "demo", task="classification")
    p.add(home / "shared" / "people.csv", "people")
    p.roles("people", left="target", id="id", day="ignore", branch="ignore")
    counted.as_it_looks(p.store)
    p.steps("people", [{"op": "derive", "name": "twice", "formula": "income * 2"}])
    run_action(p.store, "rules", {"table": "people", "rules": [*TYPED, *PLAIN]})
    return p


@pytest.mark.anyio
async def test_no_tool_tells_what_a_person_typed_into_a_rule(home, ruled):
    """Every tool that only reads and takes simple inputs."""
    ruled.split("people")
    ruled.register(ruled.train("logistic"), "churn")
    simple = {**T, "column": "income", "run": "0001", "name": "churn", "version": 1, "model": "churn@1"}
    client, _ = connect(server(home).mcp, YES)
    called = set()
    async with client:
        for tool in (await client.list_tools()).tools:
            needs = set(tool.input_schema.get("required", ()))
            if not tool.annotations.read_only_hint or not needs <= set(simple):
                continue
            result = await client.call_tool(tool.name, {k: simple[k] for k in needs})
            text = " ".join(c.text for c in result.content if hasattr(c, "text"))
            assert not re.search(r"98,?765|41,?234|23,?456|\b3\.21\b|Quillburg", text), (tool.name, text)
            called.add(tool.name)
    assert len(called) > 20 and {"check_rules", "draft_contract", "describe_project"} <= called


@pytest.mark.anyio
async def test_check_rules_says_the_rule_but_not_its_values(home, ruled):
    client, asked = connect(server(home).mcp, YES)
    async with client:
        call = Assistant(client, asked)
        found = (await call("check_rules", **T))["rules"]
        assert found[0]["rule"] == "age: at most …, only when income > …"
        assert found[1]["rule"] == "income < …"
        assert found[0]["of"] == found[3]["of"] == "fewer than 5"  # nobody, and one row, meet the condition
        assert found[6]["rule"] == "age: at most 61.123"
        own = (await call("check_rules", **T, rules=[{"formula": "income < 777.5"}]))["rules"]
        assert own[0]["rule"] == "income < 777.5"
        own = [{"column": "age", "max": 88.5, "when": "income > 20.5"}]
        said = (await call("check_rules", **T, rules=own))["rules"][0]["rule"]
        assert said == "age: at most 88.5, only when income > 20.5"


@pytest.mark.anyio
async def test_a_contract_leaves_rules_out_whole(home, ruled):
    """Without its condition a rule would hold for every row, and a shorter list would refuse a good file."""
    client, asked = connect(server(home).mcp, YES)
    async with client:
        call = Assistant(client, asked)
        text = (await call("draft_contract", **T))["contract"]
        contract = tomllib.loads(text)
        assert contract["rules"] == PLAIN[1:]
        assert contract["columns"]["age"]["max"] == 61.123 and "min" not in contract["columns"]["age"]
        assert not {"labels", "allowed", "pattern"} & set(contract["columns"]["ward"])
        assert contract["columns"]["city"]["labels"] == ["Lima", "Oslo", "Rome"]
        assert "Rules left out, because they hold values that are not sent: 6" in text
        assert "ithax-ml contract people" in text and "These rules use columns" not in text
        checked = await call("check_file", **P, folder="shared", file="people.csv", contract=text)
        assert not [c for c in checked["checks"] if c.get("status") == "fail" and "age" not in c["check"]]


@pytest.mark.anyio
async def test_a_contract_stays_one_without_a_closed_column(home, ruled):
    """Also where rows may be sent: the lines about the column went, and what was left could not be read."""
    ruled.assistants(send="rows", never=["income"])
    client, asked = connect(server(home).mcp, YES)
    async with client:
        text = (await Assistant(client, asked)("draft_contract", **T))["contract"]
    contract = tomllib.loads(text)
    assert "income" not in text and "income" not in contract["columns"]
    assert contract["columns"]["ward"]["allowed"] == ["North", "Quillburg"]  # rows may be sent
    assert len(contract["rules"]) == 4 and "closed to assistants: 1" in text


@pytest.mark.anyio
async def test_an_order_within_lists(home):
    """The run says which lists, the answer names the new columns, and few answers with yes are no fault."""
    r = np.random.default_rng(5)
    form = r.normal(size=(120, 8))
    first = (form + r.normal(size=form.shape)).argmax(axis=1)
    rows = [
        {"race": f"R{i:03d}", "form": round(form[i, k], 3), "won": "yes" if k == first[i] else "no"}
        for i in range(120)
        for k in range(8)
    ]
    pl.DataFrame(rows).write_csv(home / "shared" / "races.csv")
    p = lc.create(home / "work" / "demo", task="classification")
    p.add(home / "shared" / "races.csv", "races")
    p.roles("races", won="target", race="group")
    counted.as_it_looks(p.store)
    p.split("races", strategy="group")
    client, asked = connect(server(home).mcp, YES)
    async with client:
        call = Assistant(client, asked)
        run = await call("train_model", **P, model="logistic", within="race", top=3)
        assert run["settings"]["within"] == "race" and run["settings"]["top"] == 3
        ask = {"run": run["id"], "table": "races", "out": "new.csv", "output": "both", "reasons": 1}
        found = await call("score_table", **P, **ask)
        assert found["columns"] == ["won", "won_probability", "race", "won_place", "reason_1"]
        await call("register_model", **P, run=run["id"], name="winner")
        gates = json.dumps(await call("check_model", **P, name="winner", version=1))
        assert "nearly all the same" not in gates


@pytest.mark.anyio
async def test_several_models_and_the_cheapest_answer(home):
    """A run of several models fits in an answer, and the most common class is not called what it is not."""
    r = np.random.default_rng(3)
    speed = r.normal(size=600)
    said = speed + r.normal(size=600) * 0.8
    medal = ["gold" if s > 1.5 else "silver" if s > 0.6 else "other" for s in said]
    pl.DataFrame({"speed": speed.round(3), "medal": medal}).write_csv(home / "shared" / "medals.csv")
    p = lc.create(home / "work" / "demo", task="classification")
    p.add(home / "shared" / "medals.csv", "medals")
    p.roles("medals", medal="target")
    counted.as_it_looks(p.store)
    p.split("medals", folds=3)
    pairs = {"gold": {"other": 10, "silver": 2}, "silver": {"other": 4, "gold": 1}}
    client, asked = connect(server(home).mcp, YES)
    async with client:
        call = Assistant(client, asked)
        await call("add_metric", **P, name="cost", costs={"pairs": pairs})
        run = await call("train_model", **P, model="logistic", metric="cost", threshold="cheapest")
        share = max(c["rows"] for c in run["classes"]) / run["rows"]
        assert "should cost least" in run["in_words"]
        assert f"most common one would be right for {share:.0%}" in run["in_words"]
        mixed = p.train("stack", params={"models": ["logistic", "random_forest"]})
        found = await call("get_run", **P, run=mixed["id"])
        assert len(found["members"]) == 2 and set(found["members"][0]) == {"model", "label", "share", "score"}


@pytest.mark.anyio
async def test_advice_leads_on(home):
    client, asked = connect(server(home).mcp, YES)
    async with client:
        call = Assistant(client, asked)
        await load(call)
        p = lc.open(home / "work" / "demo")
        counted.as_it_looks(p.store)
        found = await call("query", **P, sql="SELECT city, avg(age) AS age FROM people GROUP BY city")
        assert "summarize" in found["next"] and "save_combine" in found["next"]
        for name, column in (("one", "age"), ("two", "income")):
            await call("save_query", **P, sql=f"SELECT city, {column} FROM people", table=name)
        p.assistants(allow=["one"])
        said = await call.refused("summarize", **P, table="two", by=["city"])
        command = re.search(r"ithax-ml assistants (--allow one two) -p", said)
        assert command, said
        # The command that is told takes nothing back.
        assert main(["assistants", "-p", str(p.store.path), *command[1].split()]) == 0
        assert set(assistants.allowed(p.store)) == {"one", "two"}
        assert "get_run" in await call.refused("backtest", **P, run="1")


@pytest.mark.anyio
async def test_a_report_file_that_exists_and_a_recipe_with_a_mistake(home, monkeypatch):
    monkeypatch.setattr(assistants, "USUAL", "rows")
    client, asked = connect(server(home).mcp)
    async with client:
        call = Assistant(client, asked)
        await load(call)
        chart = {"table": "people", "across": "city", "up": "income", "summary": "mean"}
        await call("add_to_report", **P, title="", tool="chart", arguments=chart)
        await call("save_report", **P, out="r.html")
        said = await call.refused("save_report", **P, out="r.html")
        assert "`out`" in said and "`replace`" in said
        said = await call.refused(
            "add_to_report", **P, title="", tool="chart", arguments={**chart, "colr": "left"}
        )
        assert "Closest: colour" in said and "Traceback" not in said
        # The recipe is told briefly in most tools, and still checked in full.
        said = await call.refused(
            "save_combine", **P, table="x", recipe={"how": "sideways", "tables": ["people"]}
        )
        assert "must be one of: columns, rows" in said


def test_the_tools_are_described_once(home):
    import anyio

    async def size() -> dict:
        client, _ = connect(server(home).mcp)
        async with client:
            return {t.name: len(json.dumps(t.input_schema)) for t in (await client.list_tools()).tools}

    long = anyio.run(size)
    assert long["save_combine"] < long["try_combine"] / 2
    assert long["save_reshape"] < long["try_reshape"] / 2


def test_setup_names_a_folder_that_is_missing(home, capsys):
    assert main(["mcp", str(home / "wrok"), "--setup"]) == 3
    assert main(["mcp", str(home / "work"), "--root", str(home / "nowhere"), "--setup"]) == 3
    out = capsys.readouterr()
    assert "mcpServers" not in out.out and "wrok" in out.err and "nowhere" in out.err


def test_an_input_of_a_tool_is_no_column(home):
    p = lc.create(home / "work" / "demo")
    p.add(home / "shared" / "people.csv", "people")
    p.rename("people", {"city": "name"})
    calls = [{**P, "name": "churn", "run": "1"}, {**T, "by": ["name"]}]
    assert [assistants.names_in(p.store, a)["columns"] for a in calls] == [[], ["name"]]


def test_charts_and_forecasts_have_titles_and_numbers(shops):
    shops.add_to_report("", "chart", table="sales", across="day:month", up="sold", summary="mean")
    shops.add_to_report("", "forecast", table="sales", run="0001", series="North")
    chart, ahead = report.findings(shops.store)
    assert chart["title"] == "Average sold by month of day in sales" and len(chart["rows"]) >= 2
    assert ahead["title"] == "Forecast of sold, North" and ahead["text"] == "The next 5 days."
    assert [c["label"] for c in ahead["columns"]][:2] == ["Period", "Forecast"] and len(ahead["rows"]) == 5
    with pytest.raises(PipelineError, match="needs a table"):
        shops.add_to_report("", "forecast", run="0001")
    with pytest.raises(PipelineError, match="Name a table"):
        shops.add_to_report("", "chart", across="shop")


def test_the_page_draws_what_an_assistant_added(page, workbench, shops):  # noqa: F811
    shops.add_to_report("", "chart", table="sales", across="day", up="sold", colour="shop")
    shops.add_to_report("", "forecast", table="sales", run="0001", series="North")
    page.goto(workbench)
    page.wait_for_url(lambda now: "token=" not in now)
    page.goto(f"{page.url.split('#')[0]}#/shops/report")
    for title in ("Average sold by week of day and shop in sales", "Forecast of sold, North"):
        part = page.locator("section").filter(has=page.get_by_role("heading", name=title))
        expect(part.locator("svg path").first).to_be_attached()
    expect(page.get_by_text("Undo")).to_have_count(0)


@pytest.mark.anyio
async def test_a_recipe_says_what_it_does_not_know_and_which_columns_come(home):
    """A setting with a wrong name was passed over without a word, and equations need the names of the new columns."""
    client, asked = connect(server(home).mcp, YES)
    async with client:
        call = Assistant(client, asked)
        await load(call)
        p = lc.open(home / "work" / "demo")
        visits = [
            {"id": i, "day": dt.date(2024, 1, 1 + k), "weight": 60.0 + i % 9 + k}
            for i in range(100)
            for k in range(1 + i % 4)
        ]
        pl.DataFrame(visits).write_csv(home / "shared" / "visits.csv")
        p.add(home / "shared" / "visits.csv", "visits")
        counted.as_it_looks(p.store)
        recipe = {"base": "people", "tables": ["visits"], "on": [["id", "id"]]}
        said = await call.refused("try_combine", **P, recipe=recipe | {"measure": {"weight": ["last"]}})
        assert "has no setting measure. Closest: measures." in said
        link = {"tables": ["visits"], "match": [["id", "id"]]}
        assert "no setting match" in await call.refused(
            "try_combine", **P, recipe={"base": "people", "links": [link]}
        )
        own = [{"name": "early", "sql": "max(weight) FILTER (WHERE id < 50)"}]
        found = await call("try_combine", **P, recipe=recipe | {"measures": {"weight": ["last"]}, "own": own})
        assert found["new_columns"] == ["number_of_visits", "last_weight", "early"]
        assert not any("max of id" in w for w in found["warnings"])  # id only chooses the rows
        saved = await call("save_combine", **P, table="wide", recipe=found["recipe"])
        assert "early is blank for some that have a match." in saved["notes"]
        turned = {"base": "visits", "tables": ["people"], "own": [{"name": "top", "sql": "max(age)"}]}
        found = await call("try_combine", **P, recipe=turned)
        assert any(w.startswith("top is left out") for w in found["warnings"])
        bad = {"kind": "summary", "name": "bad", "table": "visits", "sql": "max(random())"}
        before = len(asked)
        assert "random()" in await call.refused("save_for_all_projects", **P, **bad)
        assert len(asked) == before


@pytest.mark.anyio
async def test_old_test_rows_of_a_removed_table_are_told_when_models_learn_from_them(home):
    """With the same settings the same rows are set aside again. With others, a note says what became of the old ones."""
    client, asked = connect(server(home).mcp, YES)
    async with client:
        call = Assistant(client, asked)
        await load(call)
        p = lc.open(home / "work" / "demo")

        def roles():
            p.roles("people", left="target", id="id")
            counted.as_it_looks(p.store)

        roles()
        first = p.split("people")
        p.train("logistic")
        old = "test rows set aside in people are now among the rows to learn from"
        for seed in (42, 7):
            await call("remove_table", **T)
            await call("import_file", **T, folder="shared", file="people.csv")
            roles()
            made = await call("split_data", **T, seed=seed)
            assert (made["id"] == first["id"]) == (seed == 42)
            assert any(old in w for w in made["warnings"]) == (seed == 7)
        run_action(p.store, "remove_table", {"table": "people"})
        people(400).sample(fraction=1, shuffle=True, seed=3).write_csv(home / "people.csv")
        assert "until you set test rows aside again" in str(p.add(home / "people.csv", "people")["notes"])
        p.roles("people", left="target", id="id")
        assert any(old in w for w in p.split("people")["warnings"])  # the same settings, but another order


@pytest.mark.parametrize("shuffled", [False, True])
def test_old_test_rows_are_told_after_a_newer_file_replaced_the_table(home, shuffled):
    p = lc.create(home / "work" / "demo", task="classification")
    rows = people(400)
    rows.write_csv(home / "people.csv")
    p.add(home / "people.csv", "staff")
    p.roles("staff", left="target", id="id")
    first = p.split("staff")
    newer = pl.concat([rows, rows.head(40).with_columns(pl.col("id") + 100_000)])
    newer = newer.sample(fraction=1, shuffle=True, seed=3) if shuffled else newer
    newer.write_csv(home / "people.csv")
    p.add(home / "people.csv", "staff")
    made = p.split("staff", seed=9)
    told = [w for w in made["warnings"] if "are now among the rows to learn from" in w]
    assert len(told) == 1 and f"of the {first['rows']['test']} test rows set aside in staff" in told[0], made[
        "warnings"
    ]


@pytest.mark.anyio
async def test_a_category_that_no_row_has_is_added_beside_the_others(home):
    """The names from before went without a word, and a rule that cannot hold was kept or ended in an unclear error."""
    client, asked = connect(server(home).mcp, YES)
    async with client:
        call = Assistant(client, asked)
        await load(call)
        p = lc.open(home / "work" / "demo")
        counted.as_it_looks(p.store)
        cities = p.frame("people")["city"].drop_nulls().unique().sort().to_list()
        await call("name_codes", **T, names={"city": {c: f"Town {c}" for c in cities}}, kind="labels")
        new = {"names": {"city": {"Bergen": "Town Bergen"}}}
        before = len(asked)
        said = await call.refused("name_codes", **T, **new, without_rows={"Bergen": {"do": "refused"}})
        assert "must be one of: between, average, refuse, same" in said and len(asked) == before
        lost = {"Bergen": {"do": "same", "like": "Turin"}}
        assert "cannot be answered like Turin" in await call.refused(
            "name_codes", **T, **new, without_rows=lost
        )
        found = await call(
            "name_codes", **T, **new, without_rows={"Bergen": {"do": "same", "like": cities[0]}}
        )
        assert found["codes"]["city"]["without_rows"] == 1
        assert p.names("people")["codes"]["city"]["names"].keys() == {*cities, "Bergen"}
