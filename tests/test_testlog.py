"""The record of tests: questions of their own, their adjustment, doing a test again, and people with several rows."""

import json

import numpy as np
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import cli, testlog
from lowcodeml.portable import PipelineError


@pytest.fixture
def shop(tmp_path):
    rng = np.random.default_rng(3)
    n = 400
    pl.DataFrame(
        {
            "fare": rng.normal(20, 4, n) + np.repeat([0, 1.5], n // 2),
            "age": rng.normal(40, 9, n),
            "side": np.repeat(["a", "b"], n // 2),
            "deck": rng.choice(["x", "y", "z"], n),
            "paid": rng.choice(["yes", "no"], n),
        }
    ).write_parquet(tmp_path / "trips.parquet")
    p = lc.create(tmp_path / "shop", task="analysis")
    p.add(tmp_path / "trips.parquet")
    return p


def written(p, values, family="", **more):
    """A log as today's app wrote it: without the fields that came later."""
    path = p.store.path / "tests.jsonl"
    lines = path.read_text().splitlines() if path.exists() else []
    for v in values:
        entry = {
            "number": len(lines) + 1,
            "time": "2026-12-01T10:00:00Z",
            "table": "trips",
            "method": "Welch's t-test",
        }
        entry |= {
            "variables": {"value": f"v{v}"},
            "family": family,
            "p": v,
            "estimate": 1.0,
            "interval": None,
        }
        lines.append(json.dumps(entry | {"rows": 9} | more))
    path.write_text("\n".join(lines) + "\n")


def test_two_ways_to_allow_for_many_tests(shop):
    written(shop, [0.01, 0.02, 0.03, 0.04], "fares")
    assert [e["p_adjusted"] for e in shop.test_log("fares")] == pytest.approx([0.04, 0.06, 0.06, 0.06])
    with pytest.raises(PipelineError, match="no longer grows"):
        shop.set_question("fares", adjustment="fdr")
    assert shop.set_question("fares", closed=True, adjustment="fdr")["tests"] == 4
    log = shop.test_log("fares")
    assert [e["p_adjusted"] for e in log] == pytest.approx([0.04] * 4)
    assert {e["adjusted_by"] for e in log} == {"false discovery rate"}
    assert [e["p_holm"] for e in log] == pytest.approx([0.04, 0.06, 0.06, 0.06])
    # An open list grows, so it goes back to Holm.
    shop.set_question("fares", closed=False)
    [q] = shop.test_questions()
    assert (q["name"], q["tests"], q["closed"], q["adjustment"]) == ("fares", 4, False, "holm")


def test_a_list_that_was_opened_again_says_so(shop):
    p = shop
    p.compare_groups("trips", "fare", "side", family="fares")
    p.set_question("fares", closed=True, adjustment="fdr")
    p.set_question("fares", closed=True)  # changes nothing
    p.set_question("fares", closed=False)
    p.compare_groups("trips", "age", "side", family="fares")
    p.set_question("fares", closed=True)
    p.set_question("fares", adjustment="fdr")
    said = [c["text"] for c in p.test_questions()[0]["changes"]]
    assert said == [
        "Closed, false discovery rate, with 1 test.",
        "Opened again, with 1 test. 1 more was added then.",
        "Closed, Holm, with 2 tests.",
        "Adjusted by false discovery rate, with 2 tests.",
    ]
    assert sum(e["event"] == "test question" for e in p.store.audit_log()) == 4
    assert "Opened again, with 1 test. 1 more was added then." in cli.show_tests(
        {"tests": p.test_log(), "questions": p.test_questions()}
    )


def test_do_again_follows_a_new_name(shop):
    p = shop
    asked = [
        p.compare_groups("trips", "fare", "side", family="fares"),
        p.relate("trips", "fare", "age", where="age > 30"),
        p.regression("trips", "fare", ["age", "deck"], references={"deck": "y"}),
    ]
    p.set_question("fares", closed=True)
    # Another column takes the old name, so the name alone would lead to the wrong one.
    p.rename("trips", {"fare": "price", "deck": "floor", "age": "years", "paid": "fare"})
    for first in asked:
        again = p.test_again(first["number"])
        assert (again["p"], again["estimate"]) == (first["p"], first["estimate"]) and again["earlier"]["same"]
        if first["p"] is not None:  # a regression says too little to be sure that it is the same
            assert again["repeat_of"] == first["number"]


def test_a_question_has_its_own_list(shop):
    written(shop, [0.01, 0.02], "fares")
    written(shop, [0.03])
    by_number = {e["number"]: e["p_adjusted"] for e in shop.test_log()}
    assert by_number == pytest.approx({1: 0.02, 2: 0.02, 3: 0.04})  # the last allows for the whole project
    assert [e["p_holm"] for e in shop.test_log()] == pytest.approx([0.03, 0.04, 0.04])


def test_a_closed_list_takes_no_new_test(shop):
    first = shop.compare_groups("trips", "fare", "side", family="fares")
    shop.set_question("fares", closed=True)
    again = shop.test_again(first["number"])
    assert again["repeat_of"] == first["number"]
    with pytest.raises(PipelineError, match="is closed"):
        shop.compare_groups("trips", "age", "side", family="fares")
    assert len(shop.test_log()) == 2
    with pytest.raises(PipelineError, match="No test belongs"):
        shop.set_question("nothing", closed=True)


def test_an_old_log_keeps_its_marks(shop):
    written(shop, [0.01, 0.02, 0.01])
    log = shop.test_log()
    assert [e["repeat_of"] for e in log] == [None, None, 1]
    assert [e["p_holm"] for e in log] == [e["p_adjusted"] for e in log] == pytest.approx([0.02, 0.02, 0.02])
    with pytest.raises(PipelineError, match="older version"):
        shop.test_again(1)
    with pytest.raises(PipelineError, match="no test 9"):
        shop.test_again(9)


def test_every_kind_can_be_done_again(shop):
    p = shop
    asked = [
        p.compare_groups("trips", "fare", "side", smallest_effect=2.5),
        p.compare_groups("trips", "fare", "deck", method="rank", groups=["x", "z"], permutation=True),
        p.relate("trips", "fare", "age", method="spearman", where="age > 30"),
        p.relate("trips", "side", "paid"),
        p.regression("trips", "fare", ["age", "deck"], references={"deck": "y"}),
    ]
    entry = p.test_log()[0]
    assert entry["asked"]["settings"]["smallest_effect"] == 2.5
    assert entry["effect"]["name"] == "Hedges' g" and entry["statistic"] == asked[0]["statistic"]
    assert entry["versions"]["scipy"] and entry["fingerprint"]
    assert p.test_log()[4]["asked"]["settings"]["references"] == {"deck": "y"}
    for first in asked:
        again = p.test_again(first["number"])
        for key in ("p", "estimate", "interval", "sentence", "verdict", "terms"):
            assert again.get(key) == first.get(key), key
        assert again["repeat_of"] == first["number"] and again["earlier"]["same"]
        assert first["earlier"] is None
    p.explain_change("trips", "fare", 'side == "a"', 'side == "b"', ["deck"])
    changed = p.test_again(p.test_log()[-1]["number"])
    assert changed["segments"] and p.test_log()[-1]["repeat_of"]


def test_the_same_question_on_changed_data_is_a_new_test(shop):
    first = shop.compare_groups("trips", "fare", "side")
    terms = shop.regression("trips", "fare", ["age"])
    shop.steps("trips", [{"op": "filter", "formula": "age > 25"}])
    again = shop.test_again(first["number"])
    assert again["repeat_of"] is None and not again["earlier"]["same"]
    assert "trips changed since, so this counts as a new test" in again["earlier"]["text"]
    assert f"p {first['p']:.4g}" in again["earlier"]["text"]
    # A regression has no single p-value to tell them apart.
    assert shop.test_again(terms["number"])["repeat_of"] is None


def test_the_same_from_the_command_line(shop, capsys):
    where = ["-p", str(shop.store.path)]

    def run(*words):
        code = cli.main(["test", *words, *where, "--json"])
        return code, json.loads(capsys.readouterr().out)

    options = ["--smallest", "2", "--question", "fares"]
    assert (
        run("groups", "trips", "fare", "side", *options)[1]["p"]
        == shop.compare_groups("trips", "fare", "side")["p"]
    )
    assert run("columns", "trips", "fare", "age", "--method", "kendall")[1]["method"].startswith("Kendall")
    code, fitted = run("regression", "trips", "fare", "age", "deck", "--reference", "deck=y")
    assert code == 0 and fitted["references"] == {"deck": "y"}
    assert run("again", "1")[1]["repeat_of"] == 1
    assert run("question", "fares", "--adjust", "fdr")[0] != 0
    assert run("question", "fares", "--close", "--adjust", "fdr")[1]["adjustment"] == "fdr"
    assert len(run("log")[1]["tests"]) == 5 and len(run("log", "fares")[1]["tests"]) == 2
    for words in (
        ["groups", "trips", "fare", "side"],
        ["log"],
        ["regression", "trips", "fare", "age"],
        ["again", "2"],
    ):
        assert cli.main(["test", *words, *where]) == 0
    said = capsys.readouterr().out
    assert (
        "fares (false discovery rate, closed)" in said and "asked the same and gave the same numbers" in said
    )


def several(rows, people, **columns):
    return pl.DataFrame({"y": np.random.default_rng(1).normal(size=rows)}).with_columns(
        side=pl.Series(["a", "b"] * (rows // 2)), **columns
    )


def warned(tmp_path, df):
    p = lc.create(tmp_path / "p", task="analysis")
    df.write_parquet(tmp_path / "t.parquet")
    p.add(tmp_path / "t.parquet")
    found = p.compare_groups("t", "y", "side")["checks"]
    return [c["detail"] for c in found if c["check"].startswith("repeated")]


@pytest.mark.parametrize("name", ["customer", "patient_id", "USUBJID"])
def test_twelve_people_are_enough_to_warn(tmp_path, name):
    said = warned(tmp_path, several(600, 12, **{name: pl.Series([i % 12 for i in range(600)])}))
    assert said and f"only 12 different values of {name}" in said[0]


def test_labels_and_kinds_are_no_people(tmp_path):
    kinds = pl.Series(["new", "old", "loyal", "gone"] * 150)
    assert not warned(tmp_path, several(600, 4, customer=kinds, category_id=pl.Series([1, 2, 3, 4] * 150)))


def test_customers_for_each_day_are_no_people(tmp_path):
    days = pl.date_range(pl.date(2025, 1, 1), pl.date(2026, 2, 4), eager=True)[:400]
    counts = pl.Series(np.random.default_rng(2).integers(100, 167, 400))
    assert not warned(tmp_path, several(400, 67, day=days, customer=counts))


def test_the_functions_are_not_tests():
    assert not testlog.test_log.__test__
