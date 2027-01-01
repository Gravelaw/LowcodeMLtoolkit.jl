"""An assistant can do the whole job through MCP, and cannot do alone what needs the user's yes."""

import json
import sys
import time
from pathlib import Path

import anyio
import polars as pl
import pytest
from conftest import PATIENCE, people
from mcp import Client, StdioServerParameters
from mcp.types import ElicitResult

import lowcodeml as lc
from lowcodeml import assistants, mcp_server, networks, report, report_page, store_files
from lowcodeml.actions import run_action
from lowcodeml.api import Workspace
from lowcodeml.cli import main
from lowcodeml.jobs import JobRunner, get_job
from lowcodeml.mcp_server import LARGEST, Server, answer, brief, prune
from lowcodeml.project import Store

pytestmark = pytest.mark.anyio


SAID = {"meant_for": "planning", "not_meant_for": "single people", "contact": "Ada"}  # for the card


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture(autouse=True)
def rows_allowed(monkeypatch):
    """These projects may send rows. What leaves a project that may not is the subject of test_gate.py."""
    monkeypatch.setattr(assistants, "USUAL", "rows")


@pytest.fixture
def home(tmp_path):
    """A workspace, a second folder that may be read, and a file outside both."""
    (tmp_path / "work").mkdir()
    (tmp_path / "shared").mkdir()
    people(2000).write_csv(tmp_path / "shared" / "people.csv")
    people(50, seed=1).write_csv(tmp_path / "secret.csv")
    return tmp_path


class Assistant:
    """A client that calls tools and answers the user's questions with a fixed reply."""

    def __init__(self, client: Client, asked: list[str]):
        self.client, self.asked = client, asked

    async def __call__(self, tool: str, /, **arguments):
        result = await self.client.call_tool(tool, arguments)
        assert not result.is_error, result.content[0].text
        return json.loads(result.content[0].text)

    async def refused(self, tool: str, /, **arguments) -> str:
        result = await self.client.call_tool(tool, arguments)
        assert result.is_error, result.content[0].text
        return result.content[0].text


def connect(target, reply=None, mode="auto"):
    """`reply` is what the user does with a form. None: this app cannot show forms."""
    asked: list[str] = []

    async def show(_, params) -> ElicitResult:
        asked.append(params.message)
        return reply

    return Client(target, mode=mode, elicitation_callback=show if reply else None), asked


YES = ElicitResult(action="accept", content={"approve": True, "name": "Ada"})
NO = ElicitResult(action="accept", content={"approve": False, "name": "Ada"})
LATER = ElicitResult(action="cancel")


def server(home) -> Server:
    return Server(Workspace(home / "work", [home / "shared"]))


async def load(call: Assistant) -> None:
    await call("create_project", name="demo", task="classification")
    await call("import_file", project="demo", folder="shared", file="people.csv", table="people")
    roles = {"left": "target", "id": "id", "branch": "ignore", "day": "ignore"}
    await call("set_columns", project="demo", table="people", roles=roles)


async def test_an_assistant_cannot_vouch_for_a_column(home):
    """Whether a column is known before the outcome, and whether values may be given up, is for the user to say."""
    at = {"project": "demo", "table": "people"}
    vouch, give_up = {"known_before": ["age"]}, {"types": {"city": "number"}, "accept_blanks": True}
    app = server(home)
    client, asked = connect(app.mcp, NO)
    async with client:
        call = Assistant(client, asked)
        await load(call)
        assert "said no" in await call.refused("set_columns", **at, **vouch)
        assert "Is 'age' always known before the target is?" in asked[-1]  # its name is not told yet
        before = (await call("set_columns", **at))["types"]["city"]
        assert "said no" in await call.refused("set_columns", **at, **give_up)
        assert "values of 'city' into blanks" in asked[-1]
        assert (await call("set_columns", **at))["types"]["city"] == before
    store = app.store("demo")
    assert "known_before" not in store.table_entry("people")
    client, asked = connect(server(home).mcp)
    async with client:
        said = await Assistant(client, asked).refused("set_columns", **at, **vouch)
        assert "ithax-ml roles people --known-before age" in said
    client, asked = connect(server(home).mcp, YES)
    async with client:
        await Assistant(client, asked)("set_columns", **at, **vouch)
    assert store.table_entry("people")["known_before"]["columns"] == ["age"]
    log = [json.loads(line) for line in (store.path / "audit.jsonl").read_text().splitlines()]
    assert log[-1]["by"] == "Ada (asked by an assistant)"


async def test_from_a_file_to_a_live_model_over_stdio(home):
    """The real program, started the way an app starts it."""
    args = ["-P", "-m", "lowcodeml.cli", "mcp", str(home / "work"), "--root", str(home / "shared")]
    client, asked = connect(StdioServerParameters(command=sys.executable, args=args), YES)
    async with client:
        call = Assistant(client, asked)
        assert (await call("list_projects"))["projects"] == []
        assert (await call("list_files", folder="shared"))["entries"][0]["name"] == "people.csv"
        await load(call)
        lc.open(home / "work" / "demo").assistants(
            send="rows"
        )  # the person's choice holds from the next call on
        assert (await call("profile_table", project="demo", table="people"))["target"] == "left"
        found = await call("suggest_cleaning", project="demo", table="people")
        assert [f["columns"] for f in found["found"]] == [["age"]]
        fill = {"op": "fill", "columns": ["age"], "value": 0}
        seen = await call("preview_table_step", project="demo", table="people", step=fill)
        assert seen["changed"][0]["rows"] == found["found"][0]["groups"][0]["rows"]
        kept = await call("set_preparation", project="demo", table="people", prep={"outliers": "iqr"})
        assert kept["prep"] == {"outliers": "iqr"}
        split = await call("split_data", project="demo", table="people")
        assert split["rows"]["test"] == 400
        first = await call("train_model", project="demo", model="logistic")
        assert first["summary"]["roc_auc"]["mean"] > 0.6
        assert first["settings"]["prep"]["outliers"] == "iqr"
        assert "curves" not in first
        grid = {"max_depth": [2, 3]}
        second = await call(
            "train_model", project="demo", model="lightgbm", params={"n_estimators": 20}, grid=grid
        )
        search = {"trials": 24, "space": {"C": {"from": 0.01, "to": 10}}}
        third = await call("train_model", project="demo", model="logistic", search=search)
        assert "usual settings" in third["tuning"]["said"]
        assert third["trials"]["all"] == 24
        assert len(third["trials"]["closest_to_the_best"]) == 10  # to keep the answer short
        compared = await call("compare_runs", project="demo", runs=[first["id"], second["id"]])
        assert len(compared["runs"]) == 2
        why = await call("explain_model", project="demo", run=first["id"])
        assert {f["feature"] for f in why["pushes"]["features"]} == {"age", "income", "city"}
        wrong = (await call("largest_errors", project="demo", run=first["id"]))[0]
        row = await call("explain_prediction", project="demo", run=first["id"], row=wrong["row"])
        pushed = row["start"] + sum(c["contribution"] for c in row["contributions"])
        assert pushed == pytest.approx(row["total"], abs=1e-3)
        assert (await call("column_effect", project="demo", run=first["id"], column="age"))["points"]
        assert await call("score_by_group", project="demo", run=first["id"], column="city")
        assert asked == []  # nothing so far needed the user

        tested = await call("final_evaluation", project="demo", run=first["id"])
        assert tested["by"] == "Ada (asked by an assistant)"
        assert "locked test rows" in asked.pop()
        await call("final_evaluation", project="demo", run=first["id"])  # only shows the stored scores
        assert asked == []

        await call("register_model", project="demo", run=first["id"], name="churn", **SAID)
        assert all(g["passed"] for g in await call("check_model", project="demo", name="churn", version=1))
        await call("promote_model", project="demo", name="churn", version=1, reason="better than guessing")
        assert "version 1 of the model 'churn'" in asked.pop()
        scored = await call(
            "score_table", project="demo", table="people", out="p.csv", model="churn@production"
        )
        assert scored["rows"] == 2000
        assert (home / "work" / "demo" / "exports" / "p.csv").is_file()
        again = {"project": "demo", "table": "people", "out": "p.csv", "run": first["id"]}
        assert "already exists" in await call.refused("score_table", **again)
        drift = await call("check_drift", project="demo", model="churn@1", table="people")
        assert drift["rows"] == 2000
        await call("score_table", project="demo", table="people", out="live.csv", model="churn@1", live=True)
        added = await call("add_outcomes", project="demo", model="churn@1", table="people")
        assert added["added"] == 2000
        assert (await call("model_in_use", project="demo", model="churn@1"))["accuracy"]["known"] == 2000
        told = await call("outcomes_arrive", project="demo", model="churn", silence="no", after=14)
        assert told == {"arrive": "all", "silence": "no", "after": 14}
        assert "no news means that it did not happen" in asked.pop()
        until = {"project": "demo", "model": "churn", "complete": "2025-01-31"}
        assert "until something happens" in await call.refused("outcomes_arrive", **until)
        assert "everything that happened until 2025-01-31 is in the outcomes" in asked.pop()
        seen = await call("describe_project", project="demo")
        assert seen["models"][0]["production"] == 1
        assert len(seen["runs"]) == 3
        used = seen["tables"]["people"]["used_by"]
        assert used["live_models"] == ["churn"] and used["runs"] == 3
        assert "test rows are set aside" in used["split"]
        assert "made_from" not in seen["tables"]["people"]
        project = lc.open(home / "work" / "demo")
        project.save_copy("people", "copy")
        project.save_query("SELECT * FROM copy", "picked")
        run_action(project.store, "remove_table", {"table": "copy"})
        tables = (await call("describe_project", project="demo"))["tables"]
        assert tables["picked"]["made_from"] == tables["picked"]["removed_sources"] == ["copy"]
    log = lc.open(home / "work" / "demo").store.audit_log()
    asked = "Ada (asked by an assistant)"
    assert [e["by"] for e in log if e.get("by") != "an assistant" and "by" in e] == [asked] * 2
    assert {"table imported", "model trained"} & {e["event"] for e in log if e.get("by") == "an assistant"}


@pytest.mark.parametrize("mode", ["auto", "legacy"])
@pytest.mark.parametrize(
    ("reply", "words"), [(NO, "said no"), (LATER, "did not answer"), (None, "cannot ask them")]
)
async def test_nothing_risky_happens_without_a_yes(home, mode, reply, words):
    p = lc.create(home / "work" / "demo", task="classification")
    p.add(home / "shared" / "people.csv", "people")
    p.roles("people", left="target", id="id", branch="ignore", day="ignore")
    p.split("people")
    run = p.train("logistic")["id"]
    p.final_evaluation(run)
    p.register(run, "churn", **SAID)
    p.promote("churn", 1, by="Ada", reason="first")
    p.register(run, "churn")
    p.promote("churn", 2, by="Ada", reason="second")
    p.register(run, "churn")
    p.withdraw("churn@3", by="Ada", reason="broken")
    other = p.train("baseline")["id"]
    p.add(home / "shared" / "people.csv", "copy", header_row=2)
    run_action(p.store, "remove_table", {"table": "copy"})
    unused = p.disk_space()["items"]
    before = p.store.audit_log()
    client, asked = connect(server(home).mcp, reply, mode)
    async with client:
        call = Assistant(client, asked)
        risky = {
            "final_evaluation": {"run": other},
            "promote_model": {"name": "churn", "version": 1, "reason": "I like it"},
            "rollback_model": {"name": "churn", "reason": "I like it"},
            "withdraw_model": {"name": "churn", "version": 2, "reason": "I dislike it"},
            "put_back_model": {"name": "churn", "version": 3, "reason": "I like it"},
            "remove_table": {"table": "people"},
            "free_disk_space": {"items": [i["id"] for i in unused]},
            "change_storage": {"form": "duckdb"},
            "import_file": {"folder": "shared", "file": "people.csv", "table": "people", "replace": True},
            "set_project_task": {"task": "analysis"},
            "split_data": {"table": "people", "seed": 7},
            "save_query": {"sql": "SELECT 1 AS x", "table": "people", "replace": True},
            "save_combine": {
                "recipe": {"how": "rows", "tables": ["people", "people"]},
                "table": "people",
                "replace": True,
            },
        }
        for tool, arguments in risky.items():
            assert words in await call.refused(tool, project="demo", **arguments), tool
        assert len(asked) == (len(risky) if reply else 0)
    assert p.store.audit_log() == before
    assert p.disk_space()["items"] == unused
    assert p.models()[0]["production"] == 2
    assert p.frame("people").width == 8  # with the row number


async def test_the_question_says_which_test_rows_come(home):
    p = lc.create(home / "work" / "demo", task="classification")
    for name in ("people", "copy"):
        p.add(home / "shared" / "people.csv", name)
        p.roles(name, left="target", id="id", branch="ignore", day="ignore")
    p.split("people")
    client, asked = connect(server(home).mcp, YES)
    async with client:
        call = Assistant(client, asked)
        made = await call("split_data", project="demo", table="copy", keep="people")
        assert (
            "They stay locked, and the test rows of 'people' become the test rows of 'copy' too." in asked[0]
        )
        assert made["settings"]["keep"] == "people"
        await call("split_data", project="demo", table="copy", seed=7)
        assert "They are unlocked, and new ones are chosen in 'copy'" in asked[1]
    client, _ = connect(server(home).mcp)
    async with client:
        said = await Assistant(client, []).refused("split_data", project="demo", table="copy", keep="people")
        assert "ithax-ml split copy --keep people -p" in said


async def test_a_refusal_names_the_command_and_failed_gates_come_first(home):
    p = lc.create(home / "work" / "demo", task="classification")
    p.add(home / "shared" / "people.csv", "people")
    p.roles("people", left="target", id="id")
    p.independent("people", ["day"])
    p.split("people")
    run = p.train("logistic")["id"]
    p.register(run, "churn")
    client, asked = connect(server(home).mcp)
    async with client:
        call = Assistant(client, asked)
        assert f"ithax-ml evaluate {run}" in await call.refused("final_evaluation", project="demo", run=run)
        go = {"project": "demo", "name": "churn", "version": 1, "reason": "because"}
        assert "Not ready to go live" in await call.refused("promote_model", **go)
        text = await call.refused("promote_model", **go, waive=True)
        assert "WARNING" in text
        assert "--waive" in text
    client, asked = connect(server(home).mcp, YES)
    async with client:
        call = Assistant(client, asked)
        assert (await call("promote_model", **go, waive=True))["waived"] == [
            "says what it is for",
            "final evaluation",
        ]
        assert "WARNING" in asked[0]


async def test_an_assistant_moves_models_in_and_stops_them_after_a_yes(home):
    p = lc.create(home / "work" / "demo", task="classification")
    p.add(home / "shared" / "people.csv", "people")
    p.roles("people", left="target", id="id", branch="ignore", day="ignore")
    p.split("people")
    p.register(p.train("logistic"), "churn")
    p.package("churn@1", home / "shared" / "churn.lcml")
    p.promote("churn", 1, by="Ada", reason="first", waive=True)
    client, asked = connect(server(home).mcp, YES)
    async with client:
        call = Assistant(client, asked)
        file = {"project": "demo", "folder": "shared", "file": "churn.lcml"}
        assert (await call("add_model", **file))["already_here"]
        assert (await call("add_model", **file, name="leavers"))["version"] == 1
        assert asked == []  # nothing goes live by it
        gone = {"project": "demo", "name": "churn", "version": 1, "reason": "wrong answers"}
        assert (await call("withdraw_model", **gone))["was_live"]
        assert "It is live now" in asked.pop()
        seen = (await call("describe_project", project="demo"))["models"][0]
        assert (seen["production"], seen["versions"][0]["taken_out_of_use"]) == (None, True)
        assert (await call("put_back_model", **gone))["production"] == 1
        assert "wrong answers" in asked.pop()


async def test_disk_space_is_freed_after_a_yes(home):
    p = lc.create(home / "work" / "demo")
    p.add(home / "shared" / "people.csv", "people")
    run_action(p.store, "remove_table", {"table": "people"})
    client, asked = connect(server(home).mcp, YES)
    async with client:
        call = Assistant(client, asked)
        [item] = (await call("disk_space", project="demo"))["items"]
        await call.refused("free_disk_space", project="demo", items=["data:nothing"])
        assert asked == []
        assert (await call("free_disk_space", project="demo", items=[item["id"]]))["freed"] > 0
        assert "for good? people (" in asked[0]
    assert p.disk_space()["items"] == []


async def test_tables_are_moved_to_the_other_form_after_a_yes(home):
    p = lc.create(home / "work" / "demo")
    p.add(home / "shared" / "people.csv", "people")
    rows, other = p.frame("people"), {"parquet": "duckdb", "duckdb": "parquet"}[p.storage()["form"]]
    client, asked = connect(server(home).mcp, YES)
    async with client:
        call = Assistant(client, asked)
        done = await call("change_storage", project="demo", form=other)
        assert done["converted"] == 1 and "Keep the tables of the project 'demo' as" in asked[0]
        assert ("can never open the project again" in asked[0]) == (other == "duckdb")
        assert (await call("storage", project="demo"))["other_form"] == 0
    assert p.frame("people").equals(rows)


async def test_the_user_reads_what_they_accept_with_a_new_file(home):
    at = {"project": "demo", "table": "people"}
    client, asked = connect(server(home).mcp, NO)
    async with client:
        call = Assistant(client, asked)
        await load(call)
        await call.refused("do_again", **at)
        assert "repeat rows" not in asked[-1] and "visit_4" not in asked[-1]
        await call.refused("do_again", **at, accept_repeats=True, new_columns="fold")
        assert (
            "let combinations repeat rows, so that totals can count the same row more than once" in asked[-1]
        )
        assert "make rows of new numbered columns" in asked[-1]
        await call.refused("do_again", **at, new_columns="leave")
        assert "leave new numbered columns" in asked[-1] and "repeat rows" not in asked[-1]
    client, asked = connect(server(home).mcp)  # an app that cannot ask names the whole command
    async with client:
        said = await Assistant(client, asked).refused(
            "do_again", **at, accept_repeats=True, new_columns="fold"
        )
        assert "again people --accept-repeats --new-columns fold -p" in said


async def test_the_model_cannot_answer_for_the_user(home):
    """The answer is not an argument, so sending one along changes nothing."""
    p = lc.create(home / "work" / "demo")
    p.add(home / "shared" / "people.csv", "people")
    client, asked = connect(server(home).mcp)
    async with client:
        for tool in (await client.list_tools()).tools:
            assert not {"answer", "ctx", "approve"} & set(tool.input_schema["properties"]), tool.name
        call = Assistant(client, asked)
        fake = {"action": "accept", "data": {"approve": True, "name": "Ada"}}
        await call.refused("remove_table", project="demo", table="people", answer=fake)
    assert "people" in p.store.manifest()["tables"]


async def test_the_practice_project_is_made_once(home):
    client, asked = connect(server(home).mcp)
    async with client:
        call = Assistant(client, asked)
        for made in (True, False):
            seen = await call("practice_project")
            assert seen == {"project": "practice", "made": made, "tables": ["customers", "orders"]}
        assert "customers" in (await call("describe_project", project="practice"))["tables"]
    assert asked == []


async def test_only_approved_folders_and_read_only_sql(home):
    client, asked = connect(server(home).mcp)
    async with client:
        call = Assistant(client, asked)
        await call("create_project", name="demo")
        take = {"project": "demo", "table": "x"}
        for folder, file in (("shared", "../secret.csv"), ("shared", str(home / "secret.csv")), ("/", "x")):
            text = await call.refused("import_file", **take, folder=folder, file=file)
            assert "approved folder" in text
        await call.refused("list_files", folder="shared", path="..")
        await call.refused("create_project", name="../outside")
        await call.refused("list_files", folder="shared", path="missing")
        await call("import_file", project="demo", folder="shared", file="people.csv", table="people")
        text = await call.refused(
            "import_file", project="demo", folder="shared", file="people.csv", table="people"
        )
        assert "already a table" in text
        for sql in (f"SELECT * FROM '{home / 'secret.csv'}'", "DROP TABLE people", "COPY people TO 'x.csv'"):
            await call.refused("query", project="demo", sql=sql)
        for out in ("../x.csv", str(home / "x.csv")):
            await call.refused("score_table", project="demo", table="people", out=out, run="1")
        await call.refused("describe_project", project="../shared")


async def test_locked_test_rows_cannot_be_reached_by_a_detour(home, split):
    """`split` made a project beside the workspace of `home`; its folder is the workspace here."""
    app = Server(Workspace(split.store.path.parent))
    root = next(iter(app.workspace.roots))
    active = split.store.manifest()["active_split"]["id"]
    client, asked = connect(app.mcp, NO)
    async with client:
        call = Assistant(client, asked)
        take = {"project": "demo", "table": "again", "folder": root}
        locked = store_files.find(split.store.path / "splits" / active / "test").name
        for inside in (f"demo/splits/{active}/{locked}", "demo/data"):
            await call.refused("import_file", **take, file=inside)
        assert asked == []
        assert "said no" in await call.refused("import_file", **take, file="people.csv")
        assert "80 locked test rows" in asked[0]
        await call("import_file", **take, file="secret.csv")  # another file needs no question
        seen = await call("query", project="demo", sql="SELECT count(*) AS n FROM people")
        assert seen["rows"] == [[320]]
    assert split.store.manifest()["active_split"]["id"] == active


async def test_questions_and_the_report(home):
    client, asked = connect(server(home).mcp)
    async with client:
        call = Assistant(client, asked)
        await load(call)
        at = {"project": "demo", "table": "people"}
        found = await call("query", project="demo", sql="SELECT city, count(*) AS n FROM people GROUP BY ALL")
        assert sum(row[1] for row in found["rows"]) == 2000
        months = await call("month_filters", **at)
        change = {
            "value": "income",
            "before": months["before"]["formula"],
            "after": months["after"]["formula"],
        }
        assert (await call("explain_change", **at, **change, segments=["city"]))["sentence"]
        test = {"value": "income", "group": "left"}
        said = (await call("compare_groups", **at, **test))["sentence"]
        assert (await call("relate_columns", **at, first="age", second="income"))["estimate"]
        table = await call("describe_groups", **at, columns=["income", "city"], group="left")
        # These people were seen once, so the tool says what it needs instead of an answer.
        seen = {"outcome": "income", "patient": "id", "arm": "left", "visit": "city"}
        assert await call.refused("compare_visits", **at, **seen)
        assert "parts" not in table and table["rows"][0]["name"] == "income, median (quartiles)"
        assert (await call("relate_columns", **at, first="city", second="left", method="pearson"))["p"]
        assert (await call("regression", **at, outcome="income", factors=["age"]))["terms"]
        against = await call(
            "regression", **at, outcome="income", factors=["city"], references={"city": "Rome"}
        )
        assert against["references"] == {"city": "Rome"}
        assert (await call("clustermap", **at))["pairs"]
        drawn = await call("chart", **at, across="city", up="income")
        assert drawn["kind"] == "box" and drawn["result"]["sentence"]
        await call("save_chart", **at, name="Incomes", settings=drawn["settings"])
        assert (await call("chart", project=at["project"], saved="Incomes"))["kind"] == "box"
        assert [c["name"] for c in (await call("saved_charts", project=at["project"]))["charts"]] == [
            "Incomes"
        ]
        await call("add_to_dashboard", **at, name="Overview", settings=drawn["settings"])
        number = {"kind": "number", "across": "day:month"}
        assert (await call("add_to_dashboard", **at, name="Overview", settings=number))["charts"] == 2
        only = [{"column": "city", "values": ["Rome"]}]
        board = await call("read_dashboard", project=at["project"], name="Overview", filters=only)
        assert [n["name"] for n in board["charts"][0]["numbers"]] == ["Rome"]
        assert board["charts"][1]["sentence"].startswith("Rows in ")
        averages = await call("averages", **at, value="income", by="city")
        assert averages["groups"][0]["low"] < averages["groups"][0]["mean"]
        spread = await call("value_spread", **at, column="income", by="city", kind="boxes")
        assert len(spread["groups"]) == 3 and "points" not in spread["groups"][0]
        assert (await call("value_spread", **at, column="income"))["counts"]
        assert (await call("grouped_bars", **at, by="city", split="left", form="share"))["sentence"]
        assert (await call("time_pattern", **at, value="income", time="day", every="week"))["sentence"]
        assert len(await call("test_log", project="demo")) == 6
        groups = await call("find_groups", **at, groups=3)
        assert len(groups["result"]["groups"]) == 3
        assert "map" not in groups["result"]
        await call("save_result", project="demo", run=groups["id"], table="grouped")
        odd = await call("find_unusual", **at, share=0.02)
        assert odd["result"]["top"][0]["reasons"]
        assert await call("get_run", project="demo", run=odd["id"]) == odd
        made = await call("make_check_list", project="demo", run=odd["id"], rows=3)
        assert made["file"].endswith(".xlsx")
        sheet, back = pl.read_excel(made["path"]), Path(made["path"]).with_name("checked.csv")
        sheet.with_columns(verdict=pl.Series(["yes", *["no"] * (sheet.height - 1)])).write_csv(back)
        where = {"folder": "work", "file": "demo/exports/checked.csv"}
        back = await call("read_check_list", project="demo", number=made["list"], **where)
        assert back["words"].endswith("real.") and back["table"] == "people checked" and "judge" not in back
        assert (await call("check_lists", project="demo"))[0]["checked"][0]["words"] == back["words"]

        report = {"project": "demo", "title": "Income rises 900%", "comment": "People who left earn more."}
        arguments = {"table": "people", **test}
        await call("add_to_report", **report, tool="compare_groups", arguments=arguments)
        await call("add_to_report", **report, tool="summarize", arguments={"table": "people", "by": ["city"]})
        await call("add_to_report", **report, tool="query", arguments={"sql": "SELECT 1 AS one"})
        both = {"table": "people", "first": "city", "second": "left"}
        assert (await call("add_to_report", **report, tool="relate_columns", arguments=both))["count"] == 4
        first = {"table": "people", "group": "left"}
        assert (await call("add_to_report", **report, tool="describe_groups", arguments=first))["count"] == 5
        for wrong in ({"tabel": "people"}, {**both, "x": 1}, {**both, "project": "demo"}):
            await call.refused("add_to_report", **report, tool="relate_columns", arguments=wrong)
    kept = json.loads((home / "work" / "demo" / "findings.json").read_text(encoding="utf-8"))
    assert kept[0]["text"] == said
    # An invented title must not stand as a heading: the program writes that from the question.
    assert [f["title"] for f in kept] == [
        "income by left in people",
        "Rows by city in people",
        "SQL on no table",
        "city and left in people",
        "Overview of people by left",
    ]
    own = (
        "“Income rises 900%” (Title by an assistant.)\nPeople who left earn more. (Comment by an assistant.)"
    )
    assert kept[0]["comment"] == own
    assert [c["num"] for c in kept[1]["columns"]] == [False, True]


async def test_similar_spellings_are_only_proposed(home):
    (home / "shared" / "c.csv").write_text("city\n" + "Trondheim\n" * 20 + "Trondhiem\n")
    p = lc.create(home / "work" / "demo")
    p.add(home / "shared" / "c.csv", "c")
    client, asked = connect(server(home).mcp)
    async with client:
        found = await Assistant(client, asked)("similar_spellings", project="demo", table="c", column="city")
    assert found["groups"][0]["replace"] == {"Trondhiem": "Trondheim"}
    assert not asked and not p.store.table_entry("c")["steps"]


async def test_rules_are_tried_saved_and_checked_on_a_file(home):
    (home / "shared" / "s.csv").write_text("start,end\n1,2\n5,4\n3,\n")
    lc.create(home / "work" / "demo").add(home / "shared" / "s.csv", "s")
    client, asked = connect(server(home).mcp)
    rules = [{"formula": "end >= start", "level": "stop"}]
    async with client:
        call = Assistant(client, asked)
        tried = await call("check_rules", project="demo", table="s", rules=rules)
        assert (tried["rules"][0]["rows"], tried["status"]) == (1, "fail")
        assert (await call("check_rules", project="demo", table="s"))["rules"] == []
        await call("set_table_rules", project="demo", table="s", rules=rules)
        assert (await call("describe_project", project="demo"))["tables"]["s"]["rules"] == rules
        contract = (await call("draft_contract", project="demo", table="s"))["contract"]
        where = {"folder": "shared", "file": "s.csv"}
        found = await call("check_file", project="demo", contract=contract, **where)
        assert found["status"] == "fail" and found["checks"][-1]["rows"] == [2]


async def test_columns_get_new_names(home):
    client, asked = connect(server(home).mcp)
    async with client:
        call = Assistant(client, asked)
        await load(call)
        names = {"left": "gone", "income": "pay"}
        seen = await call("rename_columns", project="demo", table="people", names=names, save=False)
        assert seen["names"] == names and "left keeps its use, target" in seen["follows"]
        assert (await call("describe_project", project="demo"))["tables"]["people"]["roles"][
            "left"
        ] == "target"
        await call("rename_columns", project="demo", table="people", names=names)
        assert (await call("describe_project", project="demo"))["tables"]["people"]["roles"][
            "gone"
        ] == "target"


async def test_a_formula_is_tried(home):
    (home / "shared" / "s.csv").write_text("born,seen\n2004-02-29,2022-03-01\n")
    lc.create(home / "work" / "demo").add(home / "shared" / "s.csv", "s")
    client, asked = connect(server(home).mcp)
    async with client:
        call = Assistant(client, asked)
        found = await call("check_formula", project="demo", table="s", formula="years_between(born, seen)")
        assert found["examples"][0]["result"] == 18
        listed = await call("check_formula", project="demo", table="s")
        assert listed["functions"]["years_between"]["example"] == "years_between(born, seen)"


async def test_columns_become_rows(home):
    (home / "shared" / "study.csv").write_text("id,pain_1,pain_2\n1,3,4\n2,,5\n")
    p = lc.create(home / "work" / "demo")
    p.add(home / "shared" / "study.csv", "study")
    client, asked = connect(server(home).mcp, YES)
    async with client:
        call = Assistant(client, asked)
        found = await call("try_reshape", project="demo", shape={"table": "study"})
        assert [f["name"] for f in found["found"]] == ["pain"]
        shape = {"table": "study", "families": ["pain"], "counter": "visit"}
        found = await call("try_reshape", project="demo", shape=shape)
        assert found["after"]["rows"][2] == [2, 1, None]
        await call("save_reshape", project="demo", shape=found["recipe"], table="long")
    assert p.frame("long").height == 4


async def test_the_words_of_an_assistant_are_marked_in_the_report(home):
    client, asked = connect(server(home).mcp)
    async with client:
        call = Assistant(client, asked)
        await load(call)
        ask = {"tool": "summarize", "arguments": {"table": "people", "by": ["city"]}}
        await call("add_to_report", project="demo", title="", **ask)
        await call("save_report", project="demo", title="Income up 900%", summary="All is well")
        store = Store(home / "work" / "demo")
        page = report_page.write_page(store)
        assert "Title by an assistant." in page and "All is well (Summary by an assistant.)" in page
        # A person writes another summary: no mark any more, and no assistant takes it away without a yes.
        report.save_words(store, summary="Mine")
        assert "Summary by an assistant" not in report_page.write_page(store)
    client, asked = connect(server(home).mcp, NO)
    async with client:
        await Assistant(client, asked).refused("save_report", project="demo", summary="Theirs", replace=True)
        assert "Replace the summary “Mine” with “Theirs” and the file report.html" in asked[-1]
        assert report.words(store)["summary"] == "Mine"
    client, asked = connect(server(home).mcp, YES)
    async with client:
        await Assistant(client, asked)("save_report", project="demo", summary="Theirs", replace=True)
        assert report.words(store)["by_assistant"] == ["summary", "title"]


def test_every_kind_of_result_gets_a_title_from_its_question():
    asked = {
        "table": "t",
        "value": "pay",
        "group": "city",
        "by": ["city"],
        "first": "a",
        "second": "b",
        "runs": [1, 2],
    }
    asked |= {"outcome": "pay", "factors": ["a", "b"], "time": "days", "event": "left", "segments": ["city"]}
    asked |= {"version": "city", "steps": "grade", "columns": ["a", "b"]}
    titles = {tool: report.title_of(tool, asked, {"run": "0001"}) for tool in report.REPORTED}
    assert titles["survival_factors"] == "Time until left, explained by a and b in t"
    assert titles["compare_runs"] == "Scores of the runs 1 and 2" and all(titles.values())


async def test_one_table_is_summarized_by_groups(home):
    client, asked = connect(server(home).mcp)
    async with client:
        call = Assistant(client, asked)
        await load(call)
        recipe = {"how": "groups", "base": "people", "by": [{"column": "city"}]}
        found = await call("try_combine", project="demo", recipe=recipe)
        assert found["recipe"]["by"] == [{"column": "city", "way": "each"}]
        assert found["groups"]["by"][0]["name"] == "city" and "rows" in found["preview"]["columns"]
        ranges = recipe | {"by": [{"column": "age", "way": "equal", "parts": 3, "name": "ages"}]}
        first = await call("try_combine", project="demo", recipe=ranges)
        again = await call("try_combine", project="demo", recipe=first["recipe"])
        assert again["recipe"] == first["recipe"] and again["rows"] == first["rows"]
        wrong = recipe | {"by": [{"column": "age", "widht": 10}]}
        said = await call.refused("try_combine", project="demo", recipe=wrong)
        assert "has no setting widht" in said
        own = await call("try_own_summary", project="demo", recipe=recipe, sql="count(DISTINCT city)")
        assert own.get("kind") == "number", own
        saved = await call("save_combine", project="demo", recipe=found["recipe"], table="cities")
        assert saved["rows"] == found["rows"]


async def test_tables_are_combined_without_sql(home):
    client, asked = connect(server(home).mcp)
    async with client:
        call = Assistant(client, asked)
        await load(call)
        await call("query", project="demo", sql="SELECT 1")
        cities = "SELECT DISTINCT city, length(city) AS letters FROM people"
        await call("save_query", project="demo", sql=cities, table="cities")
        recipe = {"base": "people", "tables": ["cities"]}
        found = await call("try_combine", project="demo", recipe=recipe)
        assert found["recipe"]["on"] == [["city", "city"]] and found["rows"] == found["left"]["matched"]
        assert "letters" in found["preview"]["columns"]
        rome = {"how": "chosen", "column": "city", "values": ["Rome"]}
        some = await call("try_combine", project="demo", recipe=recipe, sample=rome)
        assert "with Rome in city" in some["preview"]["about"]
        saved = await call("save_combine", project="demo", recipe=found["recipe"], table="wide")
        assert saved["rows"] == found["rows"]
        away = 'SELECT DISTINCT "left", 1 AS gone FROM people'
        await call("save_query", project="demo", sql=away, table="reasons")
        both = {"base": "people", "tables": ["cities", "reasons"]}
        found = await call("try_combine", project="demo", recipe=both)
        assert [x["tables"] for x in found["recipe"]["links"]] == [["cities"], ["reasons"]]
        again = await call("try_combine", project="demo", recipe=found["recipe"])
        assert again["recipe"] == found["recipe"] and again["preview"] == found["preview"]
        assert "no column named" in await call.refused(
            "try_combine", project="demo", recipe={**recipe, "on": [["town", "city"]]}
        )


async def test_tables_are_matched_by_time(home):
    client, asked = connect(server(home).mcp)
    async with client:
        call = Assistant(client, asked)
        await load(call)
        log = "SELECT city, TIMESTAMP '2026-03-01' + to_hours(row_number() OVER ()) AS time FROM people"
        lab = "SELECT DISTINCT city, TIMESTAMP '2026-03-02' AS result_at, length(city) AS letters FROM people"
        await call("save_query", project="demo", sql=log, table="log")
        await call("save_query", project="demo", sql=lab, table="lab")
        recipe = {"base": "log", "tables": ["lab"], "repeats": "latest", "back": "2 days"}
        found = await call("try_combine", project="demo", recipe=recipe)
        assert found["recipe"]["on"] == [["city", "city"]] and found["left"]["early"]
        assert "that was known by then" in found["sentence"] and found["recipe"]["back"] == "2 days"
        again = await call("save_combine", project="demo", recipe=found["recipe"], table="wide")
        assert again["rows"] == found["rows"]
        assert "length of time" in await call.refused(
            "try_combine", project="demo", recipe={**recipe, "back": "a while"}
        )


async def test_forecasting(home):
    import datetime

    import polars as pl

    start = datetime.date(2024, 1, 1)
    rows = [{"day": start + datetime.timedelta(i), "units": 50 + i % 7 + i * 0.1} for i in range(140)]
    pl.DataFrame(rows).write_csv(home / "shared" / "sales.csv")
    client, asked = connect(server(home).mcp)
    async with client:
        call = Assistant(client, asked)
        await call("create_project", name="demand")
        assert "set_project_task" in await call.refused("model_options", project="demand")
        await call("set_project_task", project="demand", task="forecasting")
        await call("import_file", project="demand", folder="shared", file="sales.csv", table="sales")
        await call("set_columns", project="demand", table="sales", roles={"units": "target", "day": "time"})
        await call("split_data", project="demand", table="sales", horizon=7)
        assert "ets" in (await call("model_options", project="demand"))["models"]
        run = await call("train_model", project="demand", model="ets")
        assert (await call("backtest", project="demand", run=run["id"]))["windows"]
        ahead = await call("forecast", project="demand", table="sales", run=run["id"])
        assert ahead["forecast"][0]["time"] == "2024-05-20"
        assert len(ahead["forecast"]) == 7
        kept = await call("keep_forecast", project="demand", table="sales", run=run["id"])
        change = {"time": kept["rows"][0]["time"], "value": 70, "reason": "a fair"}
        await call("correct_forecast", project="demand", forecast="0001", changes=[change], by="Ann")
        for days, name in ((147, "later.csv"), (147, "../secret_sales.csv")):
            rows = [
                {"day": start + datetime.timedelta(i), "units": 50 + i % 7 + i * 0.1} for i in range(days)
            ]
            pl.DataFrame(rows).write_csv(home / "shared" / name)
        await call("import_file", project="demand", folder="shared", file="later.csv", table="later")
        judged = await call("compare_forecast", project="demand", forecast="0001", table="later")
        assert "raised the error" in judged["result"]["words"]
        assert len((await call("kept_forecasts", project="demand"))["forecasts"]) == 1
        # A path is no table: files outside the approved folders stay closed.
        secret = str(home / "secret_sales.csv")
        assert "No table named" in await call.refused(
            "compare_forecast", project="demand", forecast="0001", table=secret
        )
        print(
            "SCORE",
            await call.refused("score_table", project="demand", table=secret, out="x.csv", run=run["id"]),
        )


async def test_time_until_something_happens(home):
    from test_survival import patients

    patients(300).write_csv(home / "shared" / "trial.csv")
    client, asked = connect(server(home).mcp)
    async with client:
        call = Assistant(client, asked)
        await call("create_project", name="trial")
        await call("import_file", project="trial", folder="shared", file="trial.csv", table="trial")
        at = {"project": "trial", "table": "trial"}
        columns = {"time": "days", "event": "progressed"}
        curves = await call("survival_curves", **at, **columns, group="arm")
        assert "times as often for standard" in curves["sentence"]
        assert "share" not in curves["curves"][0]  # the points of a curve are for the chart
        assert (await call("survival_factors", **at, **columns, factors=["age", "grade"]))["terms"]
        await call("set_project_task", project="trial", task="survival")
        await call("set_columns", **at, roles={"days": "target", "progressed": "event", "patient": "id"})
        assert (await call("split_data", **at, positive="yes"))["event"]["column"] == "progressed"
        assert "cox" in (await call("model_options", project="trial"))["models"]
        run = await call("train_model", project="trial", model="cox", at=300, within="study")
        assert run["metric"] == "concordance_within"


async def test_slow_work_is_handed_over_and_can_be_stopped(home, split, monkeypatch):
    monkeypatch.setattr(mcp_server, "WAIT", 0)
    app = Server(Workspace(split.store.path.parent))
    slow = {"project": "demo", "model": "lightgbm", "grid": {"n_estimators": [3000 + i for i in range(100)]}}
    client, asked = connect(app.mcp)
    async with client:
        call = Assistant(client, asked)
        job = await call("train_model", **slow)
        assert "wait_for_job" in job["next"]
        assert (await call("wait_for_job", project="demo", job=job["job"]))["job"] == job["job"]
        assert (await call("cancel_job", project="demo", job=job["job"]))["state"] == "cancelled"
        assert "cancelled" in await call.refused("wait_for_job", project="demo", job=job["job"])

        quick = await call("train_model", project="demo", model="baseline")
        monkeypatch.setattr(mcp_server, "WAIT", 45)
        assert (await call("wait_for_job", project="demo", job=quick["job"]))["model"] == "baseline"

        # A call that the user stops takes its work along.
        with anyio.move_on_after(2):
            await call("train_model", **slow)
        await reached(split.store, app.started[-1][1])
        monkeypatch.setattr(mcp_server, "WAIT", 0)
        last = await call("train_model", **slow)
    await reached(split.store, last["job"])  # and so does closing the app
    assert len(split.runs()) == 1


async def reached(store, job: str, state: str = "cancelled") -> None:
    """Like `until`, but the server in the same process goes on working."""
    deadline = time.monotonic() + PATIENCE
    while get_job(store, job)["state"] != state:
        assert time.monotonic() < deadline, get_job(store, job)
        await anyio.sleep(0.05)


async def test_a_second_app_leaves_waiting_jobs_alone(split):
    """The workbench and an assistant may be open together."""
    first, second = JobRunner(), JobRunner()
    grid = {"n_estimators": [3000 + i for i in range(100)]}
    busy = first.submit(split.store, "train", {"model": "lightgbm", "grid": grid})
    waiting = first.submit(split.store, "train", {"model": "baseline"})
    second.recover(split.store)
    assert get_job(split.store, waiting["id"])["state"] == "queued"
    second.cancel(split.store, waiting["id"])
    first.cancel(split.store, busy["id"])
    last = first.submit(split.store, "train", {"model": "logistic"})
    await reached(split.store, last["id"], "succeeded")
    assert get_job(split.store, waiting["id"])["state"] == "cancelled"
    assert len(split.runs()) == 1


async def test_a_table_of_a_database_needs_a_yes(home, monkeypatch):
    from standin import StandIn

    from lowcodeml import connections, remote

    monkeypatch.setenv("ITHAX_ML_HOME", str(home / "own"))
    shop = StandIn("a-secret")
    connections.save(shop.connection(), "a-secret")
    lc.create(home / "work" / "demo")
    take = {"project": "demo", "connection": "shop", "source": "shop.orders", "table": "orders"}
    take |= {"where": [{"column": "amount", "op": ">", "value": 8}]}
    try:
        for reply in (None, NO, YES):
            client, asked = connect(server(home).mcp, reply)
            async with client:
                call = Assistant(client, asked)
                known = await call("list_databases")
                assert known == [{"name": "shop", "kind": "clickhouse"}]
                assert (await call("list_database_tables", connection="shop", search="buys"))["tables"] == [
                    {"table": "shop.customers", "rows": "about 50", "about": "Who buys"}
                ]
                columns = (await call("describe_database_table", connection="shop", table="shop.orders"))[
                    "columns"
                ]
                assert [c["name"] for c in columns if c.get("looks_personal")] == ["email"]
                if reply is not YES:
                    await call.refused("copy_database_table", **take)
                    assert lc.open(home / "work" / "demo").store.manifest()["tables"] == {}
                    continue
                made = await call("copy_database_table", **take)
                assert made["rows"] == 44 and "email" not in made["types"]
                assert "Copy shop.orders from shop" in asked[0] and "amount is above 8" in asked[0]
                assert "Columns: id, day, amount, state." in asked[0]
                assert not any(s in json.dumps([made, known]) for s in ("a-secret", "127.0.0.1", "reader"))
                await call.refused("copy_database_table", **take)  # the table exists now
                asked.clear()
                name = take["table"]
                made = await call("make_pipeline", project="demo", table=name, expected="1 day")
                assert made["late"] and "Copy shop.orders from shop" in asked[0]
                shop.changed = lambda df: df.head(90)
                await call.refused("refresh_pipeline", project="demo", name=name)
                found = (await call("list_pipelines", project="demo"))["pipelines"][0]
                shop.changed = lambda df: df.with_columns(id=pl.lit("a private word"))
                said = await call.refused("refresh_pipeline", project="demo", name=name)
                assert "column id" in said and "a private word" not in said
                assert found["stopped"]["unmet"][0]["rule"] == "At least half of the last rows"
                assert found["runs"][0]["who"] == "assistant" and "a-secret" not in json.dumps(found)
    finally:
        remote.close_all()
        connections.remove("shop")
        shop.close()


async def test_what_the_assistant_reads_is_short(home):
    client, _ = connect(server(home).mcp)
    async with client:
        tools = (await client.list_tools()).tools
        assert len(client.instructions) < 2000  # Claude Code cuts longer ones
    for tool in tools:
        assert tool.description, tool.name
        assert len(tool.description) < 500, tool.name
        assert tool.annotations.title or tool.title
    risky = {t.name for t in tools if t.annotations.destructive_hint}
    assert risky >= {"promote_model", "rollback_model", "final_evaluation", "remove_table", "import_file"}

    long = answer({"rows": [{"text": "x" * 900, "n": i} for i in range(5000)]})
    assert len(long) <= LARGEST
    assert "more" in long
    assert brief([1 / 3, 123456.789, True, None], 10) == [0.33333, 123456.8, True, None]
    assert brief([1, 2, 3], 2) == [1, 2, "… 1 more"]
    assert prune({"a": [{"b": 1, "c": 2}], "d": 3}, "a.*.b", "d", "x.y") == {"a": [{"c": 2}]}


async def test_setup_shows_full_paths(home, capsys):
    folder = home / "work"
    assert main(["mcp", str(folder), "--root", str(home / "shared"), "--setup"]) == 0
    text = capsys.readouterr().out
    config = json.loads(text[text.index("{\n") : text.rindex("}") + 1])["mcpServers"]["ithax-ml"]
    assert config["command"] == sys.executable
    assert config["args"][-3:] == [str(folder), "--root", str(home / "shared")]
    assert "claude mcp add" in text
    assert "goes to the company" in text


async def test_scores_of_the_users_own(home):
    """Costs and formulas need no yes. Python does, and the question shows the code."""
    client, asked = connect(server(home).mcp, YES)
    async with client:
        call = Assistant(client, asked)
        await load(call)
        await call("split_data", project="demo", table="people")
        await call("add_metric", project="demo", name="Cost 5:1", costs={"missed": 5, "false_alarm": 1})
        assert asked == []
        run = await call("train_model", project="demo", model="logistic", metric="Cost 5:1", threshold="best")
        assert run["summary"]["Cost 5:1"]["mean"] < 1
        code = home / "work" / "demo" / "metrics.py"
        assert "no " in await call.refused("add_metric", project="demo", name="Wrong", function="wrong")
        code.write_text("def wrong(a, b):\n    return (a != b).mean()\n")
        await call("add_metric", project="demo", name="Wrong", function="wrong")
        assert len(asked) == 1 and "return (a != b).mean()" in asked[0]


@pytest.mark.parametrize("reply", [NO, LATER, None])
async def test_python_scores_do_not_run_without_a_yes(home, reply):
    client, asked = connect(server(home).mcp, reply)
    async with client:
        call = Assistant(client, asked)
        await load(call)
        await call("split_data", project="demo", table="people")
        ran = home / "ran"
        code = f"open({str(ran)!r}, 'w').close()\ndef wrong(a, b):\n    return 1.0\n"
        (home / "work" / "demo" / "metrics.py").write_text(code)
        said = await call.refused("add_metric", project="demo", name="Wrong", function="wrong")
        assert not ran.exists()
        assert reply is not None or "ithax-ml metric allow" in said


async def test_rows_that_belong_together_are_answered_through_the_assistant(home):
    p = lc.create(home / "work" / "demo", task="classification")
    p.add(home / "shared" / "people.csv", "people")
    p.roles("people", left="target")
    client, asked = connect(server(home).mcp, YES)
    async with client:
        call = Assistant(client, asked)
        split = await call("split_data", project="demo", table="people")
        (question,) = split["related"]["questions"]
        assert (question["column"], question["use"]) == ("day", "time")
        await call("set_columns", project="demo", table="people", independent=["day"])
        assert not (await call("split_data", project="demo", table="people"))["related"]["questions"]
        await call("set_columns", project="demo", table="people", not_independent=["day"])
        assert p.store.table_entry("people")["independent"] == []


async def test_a_file_is_looked_at_and_its_parts_become_one_table(home):
    """Names, types and what is in doubt, without a value from the file; then a folder as one table."""
    (home / "shared" / "title.csv").write_text("Zanzibar report\n\nid,town\n1,Quito\n2,Lima\n")
    folder = home / "shared" / "months"
    folder.mkdir()
    (folder / "jan.csv").write_text("id,Qty\n1,2\n")
    (folder / "feb.csv").write_text("id,Quantity\n2,3\n")
    (folder / "mar.csv").write_text("id,Qty\n3,4\n")
    client, asked = connect(server(home).mcp, YES)
    async with client:
        call = Assistant(client, asked)
        await call("create_project", name="demo")
        seen = await call("look_at_file", project="demo", folder="shared", file="title.csv")
        assert seen["questions"][0]["setting"] == {"header_row": 3}
        assert [c["name"] for c in seen["columns"]] == ["id", "town"] and seen["rows_in_file"] == 2
        assert "Quito" not in json.dumps(seen) and "rows" not in seen
        into = {"project": "demo", "folder": "shared", "table": "towns", "file": "title.csv"}
        assert "seem to be in row 3" in await call.refused("import_file", **into)
        added = await call("import_file", **into, header_row=3, types={"id": "text"})
        assert added["types"]["id"] == "text"
        many = {"project": "demo", "folder": "shared", "path": "months", "table": "months"}
        said = await call.refused("import_together", **many)
        assert "feb.csv" in said and "Quantity" in said
        one = await call("import_together", **many, same={"Quantity": "Qty"})
        assert one["rows"] == 3
    assert not list((home / "work" / "demo" / ".tmp").glob("*"))


async def test_a_table_is_read_again_from_its_file(home, monkeypatch):
    """An unchanged file changes nothing; a longer one replaces the rows, and only after the user agreed."""
    path = home / "shared" / "towns.csv"
    path.write_text("id,town\n1,Quito\n2,Lima\n")
    client, asked = connect(server(home).mcp, YES)
    async with client:
        call = Assistant(client, asked)
        await call("create_project", name="demo")
        await call("import_file", project="demo", folder="shared", table="towns", file="towns.csv")
        said = await call("describe_project", project="demo")
        assert said["tables"]["towns"]["can_refresh"] and str(home / "shared") not in json.dumps(said)
        same = await call("refresh_table", project="demo", table="towns")
        assert not same["fresh"]
        path.write_text("id,town\n1,Quito\n2,Lima\n3,Cusco\n")
        more = await call("refresh_table", project="demo", table="towns")
        assert more["fresh"] and "3 rows now, 2 before" in more["said"]
        # The same file as the source of a pipeline. Outside the approved folders nothing is read.
        await call("make_pipeline", project="demo", table="towns", name="nightly")
        path.write_text("id,town\n1,Quito\n2,Lima\n3,Cusco\n4,Piura\n")
        assert (await call("refresh_pipeline", project="demo", name="nightly"))["result"] == "done"
        store = lc.Project(home / "work" / "demo").store
        # What to do about lost test rows is for a person to say.
        with monkeypatch.context() as m:
            m.setattr("lowcodeml.locked.question", lambda store, table: {"says": "Some are lost."})
            assert "until a person" in await call.refused("split_data", project="demo", table="towns")
        store.update(lambda m: m["tables"]["towns"]["place"].update(path=str(home / "elsewhere.csv")))
        assert "outside the folders" in await call.refused("refresh_pipeline", project="demo", name="nightly")


async def test_an_assistant_reuses_work_from_another_project(home, user_folder):
    client, asked = connect(server(home).mcp, YES)
    async with client:
        call = Assistant(client, asked)
        await load(call)
        steps = [
            {"op": "filter", "formula": "age > 20"},
            {"op": "derive", "name": "old", "formula": "age * 2"},
        ]
        await call("set_table_steps", project="demo", table="people", steps=steps)
        what = {"project": "demo", "kind": "fixes", "name": "grown up", "table": "people"}
        first = await call("save_for_all_projects", **what)
        assert first["saved"] is False and first["values"][0]["values"] == [20]
        made = await call("save_for_all_projects", **what, values_seen=True)
        assert made["version"] == 1
        await call("set_table_steps", project="demo", table="people", steps=[])
        use = {"project": "demo", "table": "people", "name": "grown up"}
        tried = await call("use_saved_fixes", **use, save=False)
        assert tried["removed"] > 0 and tried["rows"]
        assert (await call("use_saved_fixes", **use))["added"] == 2
        seen = await call("saved_things", project="demo", table="people")
        assert [s["name"] for s in seen["saved"]] == ["grown up"]
        await call("write_saved_file", project="demo", kind="fixes", name="grown up")
        (file,) = (home / "work" / "demo" / "exports").glob("*.fixes.json")
        (home / "shared" / "sent.json").write_text(file.read_text())
        added = await call("add_saved_file", project="demo", folder="shared", file="sent.json", name="sent")
        assert (added["name"], added["version"]) == ("sent", 1)
        assert "with the values that were typed into 2 steps" in asked.pop(0)
        assert "Take away all 2 cleaning steps of 'people'?" in asked.pop(0)
        assert asked == []
        await call("delete_saved_thing", project="demo", kind="fixes", name="sent")
        assert "Delete all versions of 'sent'" in asked[0]
        await call("set_preparation", project="demo", table="people", prep={"bins": 4})
        await call("save_for_all_projects", project="demo", kind="preparation", name="few", table="people")
        await call("set_preparation", project="demo", table="people", prep=None)
        await call("split_data", project="demo", table="people")
        run = await call("train_model", project="demo", model="logistic", prep="few@1")
        assert any("few, version 1" in n for n in run["notes"])


async def test_an_assistant_changes_a_network_and_trains_it(torch, tmp_path):
    """Read, change one block, check, save, train. The first version stays as it was."""
    p = lc.create(tmp_path / "work" / "team", task="classification")
    people(200).write_csv(tmp_path / "people.csv")
    p.add(tmp_path / "people.csv")
    p.roles("people", left="target", id="id")
    p.split("people", folds=3)
    p.save_network("own", networks.template("simple"))
    first = p.network("own@1")
    async with Client(Server(Workspace(tmp_path / "work")).mcp) as client:
        call = Assistant(client, [])
        graph = (await call("get_network", project="team", network="own"))["graph"]
        block = next(b for b in graph["nodes"] if b["kind"] == "dense")
        block["settings"] = {**block.get("settings", {}), "units": 7}
        said = await call("check_network", project="team", graph=graph)
        assert said["ready"] and not [p for p in said["problems"] if p["level"] != "warn"]
        made = await call("save_network", project="team", name="own", graph=graph, note="Seven units")
        assert made["version"] == 2
        run = await call(
            "train_model",
            project="team",
            model="custom_network",
            params={"network": "own", "max_epochs": 3},
        )
        newest = await call("get_network", project="team", network="own")
    assert next(b for b in newest["graph"]["nodes"] if b["id"] == block["id"])["settings"]["units"] == 7
    assert p.network("own@1") == first
    assert "own" in str(p.runs()[0]) and run


@pytest.mark.parametrize("reply", [NO, None])
async def test_an_assistant_cannot_say_by_itself_what_a_column_means(home, reply):
    p = lc.create(home / "work" / "demo", task="classification")
    p.add(home / "shared" / "people.csv", "people")
    p.names("people", branch={"kind": "labels"})
    was, (city, *more) = p.names("people"), p.frame("people")["branch"].unique().sort().to_list()
    cities = ["Rome", "Lima", "Oslo"]
    client, asked = connect(server(home).mcp, reply)
    async with client:
        call = Assistant(client, asked)
        at = {"project": "demo", "table": "people"}
        for change in (
            {"names": {"branch": {}}, "kind": "steps", "order": [str(v) for v in [city, *more]]},
            {"names": {"branch": {}}, "kind": "amounts"},
            {"names": {"branch": {}}, "blank": {str(city): "refused"}},
            {"names": {"branch": None}},
        ):
            words = await call.refused("name_codes", **at, **change)
            assert ("said no" if reply else "cannot ask them") in words, change
        assert p.names("people") == was
        await call("name_codes", **at, names={"branch": {str(city): "The first"}})  # a name changes no model
        p.names("people", city={"kind": "steps", "names": {v: v.upper() for v in cities}})
        await call("name_codes", **at, names={"city": {v: f"Group {v}" for v in reversed(cities)}})
        assert p.names("people")["codes"]["city"]["order"] == cities  # and turns no order round
        p.names("people", city=None)
        p.names("people", city={"names": {}, "reasons": {cities[0]: "refused"}})
        words = await call.refused("name_codes", **at, names={"city": None})  # the blanks would come back
        assert ("said no" if reply else "cannot ask them") in words
    assert len(asked) == (5 if reply else 0)
    client, asked = connect(server(home).mcp, YES)
    async with client:
        await Assistant(client, asked)(
            "name_codes",
            **at,
            names={"branch": {}},
            kind="yes_no" if len(more) == 1 else "steps",
            order=[str(v) for v in [city, *more]],
        )
    assert "New models follow it" in asked[0]
    assert "Ada (asked by an assistant)" in {e.get("by") for e in p.store.audit_log()}


async def test_what_an_assistant_writes_for_a_combination_needs_a_yes(home):
    """Own summaries and equations are proposals. A person sees their text before they are kept."""
    app = server(home)
    days = "SELECT id, unnest([1, 2, 2]) AS day, age + unnest([0, 3, 5]) AS weight FROM people WHERE id < 50"
    recipe = {
        "base": "people",
        "tables": ["visits"],
        "on": [["id", "id"]],
        "repeats": "summary",
        "measures": {"weight": ["last", "percentile=90", "share_above=40"]},
        "own": [{"name": "swing", "sql": "max(weight) - min(weight)"}],
        "equations": [{"name": "part", "formula": "swing / last_weight"}],
    }
    for reply in (None, NO, YES):
        client, asked = connect(app.mcp, reply)
        async with client:
            call = Assistant(client, asked)
            if reply is None:
                await load(call)
                await call("save_query", project="demo", sql=days, table="visits")
                found = await call(
                    "try_own_summary", project="demo", recipe=recipe, sql="max(weight) - min(day)"
                )
                assert found == {"kind": "number", "reads": ["weight", "day"]}
                for sql, says in {
                    "max(wait)": "Did you mean weight?",
                    "max(getenv('HOME'))": "not available",
                }.items():
                    found = await call("try_own_summary", project="demo", recipe=recipe, sql=sql)
                    assert says in found["wrong"] and "kind" not in found
                assert (await call("try_own_summary", project="demo", recipe=recipe, sql="weight * 2"))[
                    "each_row"
                ]
                found = await call("try_combine", project="demo", recipe=recipe)
                assert found["recipe"]["order"] == "day" and found["recipe"]["own"][0]["by"] == "assistant"
                assert {"last_weight", "percentile_90_weight", "swing", "part"} <= set(
                    found["preview"]["columns"]
                )
                assert found["equations"][0]["name"] == "part"
                [ties] = [w for w in found["warnings"] if "two rows with the same day" in w]
                assert ties.startswith("Some values of id have") and not any(c.isdigit() for c in ties)
            keep = {"project": "demo", "recipe": recipe, "table": "wide"}
            before = len(asked)
            for wrong, says in (
                ({"own": [{"name": "swing", "sql": "max(wait)"}]}, "Did you mean weight?"),
                ({"equations": [{"name": "part", "formula": "swing / last_wait"}]}, "last_wait"),
            ):
                assert says in await call.refused("save_combine", **keep | {"recipe": recipe | wrong})
            assert len(asked) == before  # nobody is asked about what cannot work
            if reply is not YES:
                said = await call.refused("save_combine", **keep)
                assert "swing = max(weight) - min(weight) (DuckDB SQL)" in (asked[-1] if asked else said)
                assert "part = swing / last_weight" in (asked[-1] if asked else said)
                assert "wide" not in app.store("demo").manifest()["tables"]
                continue
            made = await call(
                "save_combine", **keep | {"recipe": found["recipe"] | {"equations": found["equations"]}}
            )
            assert made["rows"] == found["rows"] and made["from_equations"] == ["part"]
            done = [c["result"] for c in assistants.log(app.store("demo")) if c["tool"] == "save_combine"]
            assert [d for d in done if d != "error"] == [
                "refused",
                "declined",
                "done",
            ]  # the question is no call of its own
            [event] = [e for e in app.store("demo").audit_log() if e["event"] == "tables combined"]
            assert event["own"][0]["by"] == "assistant" and event["equations"] == [
                "part from last_weight, swing"
            ]
            swing = {"kind": "summary", "name": "swing", "table": "visits", "sql": recipe["own"][0]["sql"]}
            assert (await call("save_for_all_projects", project="demo", **swing))["version"] == 1
            assert "Save the summary 'swing' for all projects?" in asked[-1]
            found = await call("saved_things", project="demo", kind="summary")
            [one] = found["saved"]
            assert one["name"] == "swing"
