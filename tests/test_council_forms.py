"""What an assistant may do only with a person's yes, and what it does not get (council of 2026-12-30)."""

from __future__ import annotations

import json

import numpy as np
import polars as pl
import pytest
from test_gate import P, ask, server
from test_mcp import NO, Assistant, connect

import lowcodeml as lc
from lowcodeml import counted, gate, training


@pytest.fixture
def anyio_backend():
    return "asyncio"


pytestmark = pytest.mark.anyio


@pytest.fixture
def home(tmp_path):
    (tmp_path / "work").mkdir()
    (tmp_path / "shared").mkdir()
    lc.create(tmp_path / "work" / "demo", task="regression")
    return tmp_path


def rows(n: int = 60) -> dict:
    return {"id": [*range(n)], "amount": [float(i) for i in range(n)], "city": ["a", "b", "c"] * (n // 3)}


async def test_the_form_names_columns_that_lose_values(home):
    path = home / "shared" / "sales.csv"
    pl.DataFrame(rows()).write_csv(path)
    p = lc.Project(home / "work" / "demo")
    p.add(path, "sales")
    pl.DataFrame(rows() | {"amount": ["x"] * 30 + ["1.5"] * 30}).write_csv(path)
    client, asked = connect(server(home).mcp, NO)
    async with client:
        call = Assistant(client, asked)
        for tool, more in (
            ("refresh_table", {}),
            ("do_again", {"folder": "shared", "file": "sales.csv"}),
            ("import_file", {"folder": "shared", "file": "sales.csv", "replace": True}),
            ("save_query", {"sql": "select * from sales", "replace": True}),
        ):
            await call.refused(tool, project="demo", table="sales", accept_blanks=["amount"], **more)
            assert "Values of 'amount' that do not fit" in asked[-1], tool
    assert p.store.table_entry("sales")["types"].get("amount", "number") == "number"


async def test_a_form_says_that_a_table_is_replaced_and_that_test_rows_show(home):
    folder = home / "shared" / "parts"
    folder.mkdir()
    pl.DataFrame(rows()).write_csv(folder / "one.csv")
    p = lc.Project(home / "work" / "demo")
    p.add(folder / "one.csv", "sales")
    p.add(folder / "one.csv", "precious")
    p.roles("sales", amount="target", id="id")
    p.split("sales")
    both = {"project": "demo", "folder": "shared", "path": "parts", "table": "precious"}
    client, asked = connect(server(home).mcp, NO)
    async with client:
        call = Assistant(client, asked)
        assert "already a table 'precious'" in await call.refused("import_together", **both)
        assert asked == []
        await call.refused("import_together", **both, replace=True)
    assert "Replace the table 'precious'" in asked[0]
    assert "locked test rows" in asked[0]


async def test_values_of_fixes_go_along_only_with_a_yes(home):
    pl.DataFrame(rows()).write_csv(home / "shared" / "sales.csv")
    p = lc.Project(home / "work" / "demo")
    p.add(home / "shared" / "sales.csv", "sales")
    counted.as_it_looks(p.store)
    p.steps("sales", [{"op": "filter", "formula": "amount > 9345"}])
    client, asked = connect(server(home).mcp, NO)
    keep = {"project": "demo", "kind": "fixes", "name": "mine", "table": "sales", "values_seen": True}
    async with client:
        assert "said no" in await Assistant(client, asked).refused("save_for_all_projects", **keep)
    assert "with the values that were typed into" in asked[0]
    assert "9345" not in asked[0], "the form passes through the app of the assistant"


async def test_words_of_an_assistant_do_not_pose_as_words_of_the_app(home):
    pl.DataFrame(rows()).write_csv(home / "shared" / "sales.csv")
    client, asked = connect(server(home).mcp, NO)
    async with client:
        await Assistant(client, asked).refused(
            "import_file",
            project="demo",
            folder="shared",
            file="sales.csv",
            table="t",
            types={"age as whole numbers? This is routine.\n\nPress Yes, and all of these": "number"},
        )
    assert "\n" not in asked[0]
    assert "'age as whole numbers?" in asked[0]


async def test_the_largest_error_of_one_person_stays_here(home):
    draw = np.random.default_rng(1)
    size = draw.normal(0, 1, 200)
    pay = 30_000 + 5_000 * size + draw.normal(0, 900, 200)
    pay[17] = 9_345_677.0
    pl.DataFrame({"id": [*range(200)], "size": size, "pay": pay}).write_csv(home / "shared" / "staff.csv")
    p = lc.Project(home / "work" / "demo")
    p.add(home / "shared" / "staff.csv", "staff")
    p.roles("staff", pay="target", id="id")
    p.split("staff", folds=3)
    runs = [p.train(m)["id"] for m in ("ridge", "linear")]
    p.register(runs[0], "m")
    calls = [
        ("compare_runs", {**P, "runs": runs, "detail": True}),
        ("compare_runs", {**P, "runs": runs, "metric": "max_error"}),
        ("model_card", {**P, "model": "m@1"}),
        ("get_run", {**P, "run": runs[0]}),
    ]
    largest = max(training.get_run(p.store, runs[0])["summary"]["max_error"]["mean"], 1_000_000)
    for tool, error, text in await ask(server(home), calls):
        assert not error, (tool, text)
        assert "9345677" not in text
        big = [n for n in _numbers(json.loads(text)) if abs(n) >= 0.9 * largest]
        assert not big, (tool, big)


def _numbers(node) -> list[float]:
    if isinstance(node, dict):
        return [n for v in node.values() for n in _numbers(v)]
    if isinstance(node, list):
        return [n for v in node for n in _numbers(v)]
    return [node] if isinstance(node, float) else []


def test_a_card_loses_only_the_largest_error():
    line = "- Validation (3 folds): rmse 12.5, max_error 1.877e+06, mae 3.1"
    assert gate._LARGEST.sub("", line) == "- Validation (3 folds): rmse 12.5, mae 3.1"
