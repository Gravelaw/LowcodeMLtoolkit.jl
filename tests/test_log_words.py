"""The audit log in the words of the pages. What is stored stays as it was written."""

import ast
import re
from pathlib import Path

import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import log_words
from lowcodeml.cli import main

SOURCE = Path(log_words.__file__).parent


def last(p) -> str:
    return p.log()[-1]["said"]


@pytest.fixture
def shop(tmp_path):
    rows = {"customer_id": [i % 20 for i in range(60)], "city": ["Oslo", "Quito", "Lisbon"] * 20}
    pl.DataFrame(rows).write_csv(tmp_path / "orders.csv")
    p = lc.create(tmp_path / "shop")
    p.add(tmp_path / "orders.csv", "orders")
    return p


def test_ticking_and_unticking_say_the_opposite(shop):
    shop.assistants(send="rows", people=["orders.customer_id", "orders.city"])
    said = last(shop)
    assert said == (
        "Assistant settings changed. May receive: Results and rows; "
        "Identify people: orders.city, orders.customer_id"
    )
    shop.assistants(things=["orders.customer_id", "orders.city"])
    assert (
        last(shop) == "Assistant settings changed. No longer identify people: orders.city, orders.customer_id"
    )
    shop.assistants(people=["orders.customer_id"])
    assert last(shop) == "Assistant settings changed. Identify people: orders.customer_id"


def test_each_setting_for_assistants_tells_only_its_change(shop):
    shop.assistants(send="results")
    assert last(shop).endswith("May receive: Results only, as before")
    shop.assistants(never=["city"])
    assert last(shop) == "Assistant settings changed. Never sent: city"
    shop.assistants(keep_days=30)
    assert last(shop).endswith("changed. List of what assistants did is kept for: 30 days")
    shop.assistants(never=[])
    assert last(shop) == "Assistant settings changed. May be sent again: city"
    shop.assistants(things=["orders.city"])
    assert last(shop) == "Assistant settings changed. Do not identify people: orders.city"


def test_an_old_log_reads_well_and_stays_as_it_is(shop, capsys):
    """Lines of versions before, with details and events that this one may not know."""
    shop.store.audit("choice for assistants changed", send="rows", never=[], keep=90)
    shop.store.audit("assistant asked", tool="query", some_detail=3)
    stored = (shop.store.path / "audit.jsonl").read_bytes()
    told = [e["said"] for e in shop.log()]
    assert told[-2:] == [
        "Assistant settings changed. May receive: Results and rows",
        "Assistant asked. Tool: query; Some detail: 3",
    ]
    assert main(["log", "-p", str(shop.store.path)]) == 0
    out = capsys.readouterr().out
    assert all(t in out for t in told)
    assert re.search(r"Table imported\. Table: orders; File: orders\.csv; Check sum: \w{64}; 60 rows", out)
    assert (shop.store.path / "audit.jsonl").read_bytes() == stored and shop.store.audit_intact()


def test_numbers_say_what_they_were_before(shop):
    shop.steps("orders", [{"op": "filter", "formula": "customer_id > 9"}])
    assert "30 rows, 60 before" in last(shop)


def test_every_detail_has_a_name():
    """A new event brings its words along."""
    there = {"rows", "rows_before", "rows_after"}
    missing = set()
    for file in SOURCE.glob("*.py"):
        for call in ast.walk(ast.parse(file.read_text(encoding="utf-8"))):
            if isinstance(call, ast.Call) and getattr(call.func, "attr", "") == "audit":
                event = call.args[0].value if call.args and isinstance(call.args[0], ast.Constant) else None
                if event != log_words.ASSISTANTS:
                    missing |= {k.arg for k in call.keywords if k.arg} - there - {*log_words.LABELS}
    assert not missing


def test_the_purposes_are_those_of_the_page():
    page = (SOURCE / "ui" / "app.js").read_text(encoding="utf-8")
    found = re.search(r"const TASK_WORDS = \{(.*?)\};", page)[1]
    assert dict(re.findall(r'(\w+): "([^"]+)"', found)) == log_words.TASKS
