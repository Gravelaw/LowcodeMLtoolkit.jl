"""Rules: what must be true of the values. They count, warn or stop, and change no row."""

import json
import subprocess
import sys
import time

import polars as pl
import pytest
from starlette.testclient import TestClient

import lowcodeml as lc
from lowcodeml import check, portable, registry, stream
from lowcodeml.cli import main
from lowcodeml.portable import PipelineError
from lowcodeml.scoring import Scorer
from lowcodeml.serve import create_app

STAYS = 210
ORDER = {"formula": "discharged >= admitted"}


def write_stays(path, broken=14, blank=20, state="open"):
    """Stays in a hospital, of which `broken` end before they start and `blank` have not ended."""
    lines = ["stay,admitted,discharged,age,state,code,again"]
    for i in range(STAYS):
        out = "2024-01-05" if i < broken else "" if i < broken + blank else "2024-03-20"
        label = state if i == STAYS - 1 else ("open", "paid")[i % 2]
        lines.append(f"{i},2024-02-{i % 28 + 1:02},{out},{20 + i % 60},{label},NO{i:04},{int(i % 60 > 30)}")
    path.write_text("\n".join(lines) + "\n")
    return path


@pytest.fixture
def stays(tmp_path):
    p = lc.create(tmp_path / "p", task="classification")
    p.add(write_stays(tmp_path / "stays.csv"), "stays")
    p.roles("stays", again="target", stay="id")
    p.types("stays", state="category", code="text")
    return p


def test_an_end_before_a_start_is_listed(stays, tmp_path, capsys):
    [found] = stays.rules("stays", [ORDER])
    assert (found["rows"], found["of"], found["broken"]) == (14, STAYS, True)
    assert [e["row"] for e in found["examples"]] == list(
        range(1, 15)
    )  # those with a blank end are not among them
    assert found["examples"][0]["values"] == {"admitted": "2024-02-01", "discharged": "2024-01-05"}
    assert stays.frame("stays").height == STAYS
    assert stays.store.manifest()["tables"]["stays"]["rules"] == [ORDER]

    assert stays.check("stays")["rules"] == [found]
    assert main(["rules", "stays", "-p", str(stays.store.path), "--json"]) == 0  # it only warns
    assert json.loads(capsys.readouterr().out)["rules"][0]["rows"] == 14
    told = stays.suggest_cleaning("stays")["found"][0]
    assert told["text"] == "14 of 210 rows break the rule discharged >= admitted"

    contract = tmp_path / "stays.toml"
    contract.write_text(check.draft_contract(stays.store, "stays"))
    checked = {c["check"]: c for c in stays.check(tmp_path / "stays.csv", contract=contract)["checks"]}
    assert checked["rule: discharged >= admitted"]["actual"] == "14 of 210 rows break it"
    assert checked["rule: discharged >= admitted"]["status"] == "warn"


def test_stop_ends_with_exit_code_3_and_a_share_may_break(stays, tmp_path, capsys):
    (tmp_path / "rules.json").write_text(json.dumps([ORDER | {"level": "stop"}]))
    words = ["-p", str(stays.store.path)]
    assert main(["rules", "stays", str(tmp_path / "rules.json"), *words]) == 3
    assert "14 of 210 rows break this (row 1, 2, 3, 4, 5)" in capsys.readouterr().out
    stays.rules("stays", [ORDER | {"level": "stop", "share": 7}])
    assert main(["rules", "stays", *words]) == 0
    assert stays.check("stays")["status"] == "pass"
    stays.rules("stays", [ORDER | {"level": "stop", "when": "age >= 30"}])
    assert stays.check("stays")["rules"][0]["rows"] == 4  # ages 30 to 33
    assert stays.check("stays")["rules"][0]["of"] == len([i for i in range(STAYS) if i % 60 >= 10])


def test_every_kind_of_rule(stays):
    kinds = [
        ({"column": "age", "min": 21, "max": 78.5}, 7),
        ({"column": "admitted", "max": "2024-02-27"}, 7),
        ({"column": "state", "allowed": ["open"]}, 104),
        ({"column": "code", "pattern": "NO[0-9]{4}"}, 0),
        ({"column": "code", "pattern": "NO"}, STAYS),  # the whole text, not a part of it
        ({"unique": ["code"]}, 0),
        ({"unique": ["admitted", "state"]}, STAYS - 29),
        ({"unique": ["discharged"], "when": "age < 40"}, 78),
    ]
    found = stays.rules("stays", [rule for rule, _ in kinds])
    assert [f["rows"] for f in found[:7]] == [n for _, n in kinds[:7]]
    young = stays.frame("stays").filter((pl.col("age") < 40) & pl.col("discharged").is_not_null())
    assert found[7]["rows"] == young.height - young["discharged"].n_unique()


@pytest.mark.parametrize(
    ("rule", "says"),
    [
        ({}, "exactly one of these"),
        ({"column": "age", "min": 1, "allowed": [1]}, "exactly one of these"),
        ({"min": 1}, "needs a column"),
        ({"column": "age", "lowest": 1}, "Unknown setting in a rule: lowest"),
        ({"column": "nobody", "min": 1}, "No column named nobody"),
        ({"column": "state", "min": 1}, "no lowest or highest value"),
        ({"column": "age", "pattern": "x"}, "does not hold text"),
        ({"column": "code", "pattern": "("}, "pattern cannot be read"),
        ({"formula": "age + 1"}, "true or false"),
        ({"formula": "again == 1", "level": "stop"}, "it can only warn"),
        ({"column": "age", "min": 1, "share": 101}, "from 0 to 100"),
        ({"column": "age", "min": 1, "level": "maybe"}, "warn or stop"),
    ],
)
def test_a_rule_that_cannot_work_is_refused(stays, rule, says):
    with pytest.raises(PipelineError, match="Rule 1: .*" + says):
        stays.rules("stays", [rule])
    assert "rules" not in stays.store.table_entry("stays")


def test_a_rule_whose_column_went_away_says_so(stays):
    stays.steps("stays", [{"op": "derive", "name": "days", "formula": "days_between(admitted, discharged)"}])
    stays.rules("stays", [{"column": "days", "min": 0, "level": "stop"}])
    assert "days" in check.draft_contract(stays.store, "stays").split("[table]")[0]  # only in the project
    stays.steps("stays", [])
    found = stays.check("stays")
    assert found["status"] == "fail" and found["rules"][0]["not_checked"] == "No column named days."
    stays.rules("stays", [{"column": "days", "min": 0, "level": "stop"}, ORDER])  # others can still be added


def test_locked_rows_are_not_counted(stays):
    stays.rules("stays", [ORDER])
    stays.split("stays")
    seen = stays.check("stays")["rules"][0]
    dev = stays.frame("stays")
    assert seen["of"] == dev.height < STAYS
    assert seen["rows"] == dev.filter(pl.col("discharged") < pl.col("admitted")).height


def test_a_contract_warns_about_new_labels(stays, tmp_path):
    stays.rules(
        "stays",
        [
            {"column": "age", "min": 0, "max": 79, "level": "stop"},
            {"column": "code", "pattern": "NO[0-9]{4}", "level": "stop"},
        ],
    )
    text = check.draft_contract(stays.store, "stays")
    contract = tmp_path / "stays.toml"
    contract.write_text(text)
    assert "rules" not in text and "max = 79" in text
    assert check.check_file(tmp_path / "stays.csv", contract)["status"] == "pass"
    night = check.check_file(write_stays(tmp_path / "night.csv", state="cancelled"), contract)
    [new] = [c for c in night["checks"] if c["status"] != "pass"]
    assert night["status"] == "warn" and new["check"] == "state.labels"
    assert new["actual"] == "1 new: cancelled"

    old = (tmp_path / "stays.csv").read_text()
    (tmp_path / "old.csv").write_text(old.replace(",79,", ",179,"))
    bad = check.check_file(tmp_path / "old.csv", contract)
    assert bad["status"] == "fail"
    assert [c["check"] for c in bad["checks"] if c["status"] == "fail"] == ["age.range"]
    contract.write_text(text + '[[rules]]\ncolumn = "age"\nlowest = 3\n')
    with pytest.raises(PipelineError, match="number 1: Unknown setting in a rule: lowest"):
        check.check_file(tmp_path / "stays.csv", contract)


@pytest.mark.parametrize("model", ["lightgbm", "neural_network"])
def test_new_rows_that_break_a_rule(stays, tmp_path, model):
    """The rule is about the values, so it holds for every kind of model."""
    stays.rules(
        "stays",
        [
            {"column": "age", "max": 100, "level": "stop"},
            {"formula": 'state == "open"', "when": "age > 90"},
            {"unique": ["code"], "level": "stop"},
            {"formula": "again < 2"},
        ],
    )
    stays.split("stays")
    run = stays.train(model, features=["age", "state"])
    scorer = Scorer(stays.store.path / "runs" / run["id"])
    assert [r["why"] for r in scorer.spec["rules_not_checked"]] == [
        "it compares rows with each other",
        "new rows have no again",
    ]

    def row(age, state="paid"):
        return {"stay": 1, "age": age, "state": state}

    _, notes = scorer.records([row(95), row(30)])
    assert notes == ['1 of 1 rows break the rule state == "open", only when age > 90.']
    stays.register(run, "again")
    client = TestClient(create_app(registry.resolve(stays.store, "again@1")))
    assert client.post("/v1/predict", json={"rows": [row(95, "open")]}).json()["warnings"] == []
    refused = client.post("/v1/predict", json={"rows": [row(30), row(500)]})
    assert refused.status_code == 422 and "age: at most 100 (1 of 2 rows)" in refused.text
    assert client.get("/v1/schema").json()["rules_not_checked"][0]["rule"] == "code: not repeated"

    batch = [stream.Record(i, i + 1, json.dumps(row(a)).encode()) for i, a in enumerate([30, 500, 40])]
    good, bad = stream.score_batch(scorer, "in", batch)
    assert [g["offset"] for g in good] == [0, 2]
    assert [b["offset"] for b in bad] == [1] and "at most 100" in bad[0]["reason"]


def test_an_export_keeps_the_rules(stays, tmp_path):
    stays.rules("stays", [{"column": "age", "max": 30}, {"unique": ["code"]}])
    stays.split("stays")
    run = stays.train("logistic", features=["age", "state"])
    out = tmp_path / "out"
    stays.export(run, out, score_table="stays")
    done = subprocess.run([sys.executable, "run.py"], cwd=out, capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "warning: 166 of 210 rows break the rule age: at most 30." in done.stdout
    assert "not checked: code: not repeated, because it compares rows with each other" in done.stdout


def test_twenty_rules_on_a_million_rows(tmp_path):
    n = 1_000_000
    frame = pl.DataFrame({"a": pl.int_range(0, n, eager=True), "b": pl.int_range(0, n, eager=True) % 97})
    frame = frame.with_columns(c=pl.col("b").cast(pl.String))
    rules = [{"formula": f"a + {i} >= b"} for i in range(12)]
    rules += [{"column": "b", "max": 90 + i} for i in range(6)]
    rules += [{"column": "c", "pattern": "[0-9]+"}, {"unique": ["a"]}]
    started = time.perf_counter()
    found = portable.check_rules(frame.lazy(), rules)
    assert time.perf_counter() - started < 6  # 2 seconds on a computer that does nothing else
    assert found[12]["rows"] == sum(1 for i in range(n) if i % 97 > 90)
