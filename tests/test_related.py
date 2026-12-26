"""Rows that belong together are asked about before test rows are set aside, one question at a time."""

import json
import re

import numpy as np
import polars as pl
import pytest
from playwright.sync_api import expect
from test_ui import page, workbench  # noqa: F401

import lowcodeml as lc
from lowcodeml import registry, training
from lowcodeml.cli import main


def project(folder, columns, task="classification", **roles):
    pl.DataFrame({k: list(v) for k, v in columns.items()}).write_csv(folder / "t.csv")
    p = lc.create(folder / "projects" / "shop", task=task)
    p.add(folder / "t.csv")
    if roles:
        p.roles("t", **roles)
    return p


def customers(seed=1, many=300, each=6):
    """Every customer has an age, an income and an answer. A model that saw one of the rows knows the others."""
    rng = np.random.default_rng(seed)
    who = np.repeat(np.arange(many), each)
    order = rng.permutation(len(who))
    age, income, left = rng.normal(50, 9, many), rng.normal(size=many), rng.integers(0, 2, many)
    columns = {
        "customer_id": [f"c{i}" for i in who],
        "age": age[who].round(3),
        "income": income[who].round(3),
        "calls": rng.normal(size=len(who)).round(3),
        "left": np.array(["no", "yes"])[left[who]],
    }
    return {k: np.array(v)[order] for k, v in columns.items()}


def asked(p):
    return [(q["column"], q["use"]) for q in p.related_rows("t")["questions"]]


def test_customers_are_kept_together_after_one_yes(tmp_path):
    p = project(tmp_path, customers(2), left="target")
    (question,) = p.related_rows("t")["questions"]
    assert question["question"] == "Keep the rows of each customer_id together?"
    assert "6 rows each" in question["text"] and set(question["steady"]) == {"age", "income"}
    p.split("t")
    assert p.train("random_forest")["summary"]["roc_auc"]["mean"] > 0.85  # what the question is about
    p.roles("t", customer_id="group")
    assert not asked(p)
    split = p.split("t")
    assert split["settings"]["strategy"] == "group" and not split["related"]["questions"]
    assert 0.4 < p.train("random_forest")["summary"]["roc_auc"]["mean"] < 0.6


def test_a_no_is_remembered_and_can_be_taken_back(tmp_path):
    p = project(tmp_path, customers(), left="target")
    assert p.independent("t", ["customer_id"]) == ["customer_id"]
    assert not asked(p) and p.related_rows("t")["independent"] == ["customer_id"]
    p.add(tmp_path / "t.csv", "next", like="t")
    assert not p.related_rows("next")["questions"]
    assert p.independent("t", ["customer_id"], independent=False) == []
    assert asked(p) == [("customer_id", "group")]
    words = [e["event"] for e in p.store.audit_log()]
    assert "rows called independent" in words and "no longer called independent" in words
    with pytest.raises(lc.PipelineError, match="nobody"):
        p.independent("t", ["nobody"])


@pytest.mark.parametrize(
    ("name", "values", "expected"),
    [
        ("kepid", lambda n: [i if i % 7 else i - 1 for i in range(1, n + 1)], True),  # 1.16 rows per star
        ("video_id", lambda n: [f"v{i // 5}" for i in range(n)], True),
        ("Player", lambda n: [f"p{i % 90}" for i in range(n)], True),
        ("category_id", lambda n: [i % 18 for i in range(n)], False),
        ("kepid", lambda n: [i % 25 for i in range(n)], True),  # few stars with many rows each
        ("order_id", lambda n: list(range(n)), False),
        ("city", lambda n: [f"city {i % 40}" for i in range(n)], False),  # nothing else follows it
    ],
)
def test_names_that_repeat_are_asked_about(tmp_path, name, values, expected):
    rng = np.random.default_rng(3)
    n = 1200
    columns = {name: values(n), "x": rng.normal(size=n), "y": rng.integers(0, 2, n)}
    p = project(tmp_path, columns, y="target")
    assert asked(p) == ([(name, "group")] if expected else [])


def test_a_column_that_others_follow_is_asked_about_whatever_its_name(tmp_path):
    columns = customers()
    columns["account"] = columns.pop("customer_id")
    p = project(tmp_path, columns, left="target")
    assert asked(p) == [("account", "group")]


@pytest.mark.parametrize("kind", ["seconds", "day"])
def test_time_is_asked_about(tmp_path, kind):
    rng = np.random.default_rng(4)
    n = 500
    when = {
        "seconds": np.sort(rng.integers(0, 90_000, n)),
        "day": [
            f"2024-{m:02d}-{d:02d}"
            for m, d in zip(rng.integers(1, 13, n), rng.integers(1, 28, n), strict=True)
        ],
    }[kind]
    born = [f"19{y}-01-05" for y in rng.integers(40, 99, n)]
    p = project(
        tmp_path,
        {"birth_date": born, "x": rng.normal(size=n), kind: when, "y": rng.integers(0, 2, n)},
        y="target",
    )
    assert asked(p) == [(kind, "time")]
    p.roles("t", **{kind: "time"})
    assert not asked(p) and p.split("t")["settings"]["strategy"] == "time"


def test_random_tables_get_no_question(tmp_path):
    wrong = 0
    for seed in range(100):
        rng = np.random.default_rng(seed)
        n = 200
        columns = {
            "town": [f"t{i}" for i in rng.integers(0, 30, n)],
            "code": [f"c{i}" for i in rng.integers(0, 90, n)],
            "a": rng.normal(size=n),
            "b": rng.integers(0, 50, n),
            "c": rng.choice(["x", "y", "z"], n),
            "y": rng.integers(0, 2, n),
        }
        folder = tmp_path / f"{seed}"
        folder.mkdir()
        wrong += bool(asked(project(folder, columns, y="target")))
    assert wrong <= 1


def test_copies_are_counted(tmp_path):
    columns = {k: [*v[:200], *v[:30]] for k, v in customers(each=1).items()}
    assert project(tmp_path, columns, left="target").related_rows("t")["copies"] == 30


def test_an_open_question_stops_a_promotion_until_it_is_answered(tmp_path):
    p = project(tmp_path, customers(), left="target")

    def gate():
        run = p.train("logistic")
        version = registry.register(p.store, run["id"], "m")["version"]
        return version, lambda: next(
            g for g in registry.gates(p.store, "m", version) if g["gate"] == "rows that belong together"
        )

    p.split("t")
    _, first = gate()
    assert not first()["passed"] and first()["waivable"] and "customer_id" in first()["detail"]
    p.roles("t", customer_id="group")
    assert "was checked without it" in first()["detail"]
    p.split("t")
    _, second = gate()
    assert second()["passed"] and not first()["passed"]
    p.roles("t", customer_id=None)
    p.independent("t", ["customer_id"])
    assert first()["passed"]

    split = training.get_split(p.store)
    path = p.store.path / "splits" / split["id"] / "split.json"
    del split["related"]
    del split["outcome_rows"]
    path.write_text(json.dumps(split))
    assert second()["passed"] and "Not known" in second()["detail"]
    p.roles("t", customer_id="group")
    assert p.split("t")["id"] == split["id"]  # the same rows, and now it is known
    assert second()["detail"] == "Nothing is open." and p.split("t")["outcome_rows"]["test"]


def test_on_the_command_line(tmp_path, monkeypatch, capsys):
    p = project(tmp_path, customers(), left="target")
    monkeypatch.chdir(p.store.path)
    assert main(["split", "t"]) == 0
    out = capsys.readouterr().out
    assert (
        "question: Keep the rows of each customer_id together?" in out and "'no' in the test rows" in out
    ) or "'yes'" in out
    assert '--independent "customer_id"' in out
    assert main(["roles", "t", "--independent", "customer_id"]) == 0
    capsys.readouterr()
    assert main(["split", "t"]) == 0
    assert "question" not in capsys.readouterr().out


def test_the_dialog_asks_and_keeps_the_answer(page, workbench, tmp_path):  # noqa: F811
    problems = []
    page.on("pageerror", lambda e: problems.append(str(e)))
    p = project(tmp_path, customers(), left="target")
    page.goto(workbench)
    page.get_by_role("link", name="shop").first.click()
    page.get_by_role("button", name=re.compile("Target and test rows")).click()
    page.get_by_role("button", name="Change target or columns…").or_(
        page.get_by_role("button", name="Set test rows aside…")
    ).first.click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_role("button", name="Columns to learn from").click()
    dialog.get_by_role("button", name="No, these rows are independent").click()
    expect(dialog).to_contain_text("You said that the rows do not belong together by customer_id.")
    assert p.store.table_entry("t")["independent"] == ["customer_id"]
    dialog.get_by_role("button", name="Change the answer about customer_id").click()
    dialog.get_by_role("button", name="Yes, keep them together").click()
    expect(dialog).to_contain_text("customer_id (keeps rows together)")
    assert p.store.table_entry("t")["roles"]["customer_id"] == "group"
    assert not problems
