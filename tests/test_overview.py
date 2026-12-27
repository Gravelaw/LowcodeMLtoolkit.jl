"""The overview of a table: what it says about a table with known contents, and what it keeps to itself."""

import json

import numpy as np
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import PipelineError, actions
from lowcodeml import overview as made
from lowcodeml.cli import main
from lowcodeml.data import set_prep


def customers(rows=4000, seed=1) -> pl.DataFrame:
    rng = np.random.default_rng(seed)
    contract = rng.choice(["monthly", "yearly", "two years"], rows, p=[0.55, 0.25, 0.2])
    left = rng.random(rows) < np.where(contract == "monthly", 0.42, 0.08)
    fee = rng.gamma(4, 20, rows).round(2)
    fee[:3] = 5000
    days = rng.integers(0, 300, rows).astype("timedelta64[D]")
    note = rng.normal(size=rows).round(3)
    return pl.DataFrame(
        {
            "customer_id": np.arange(rows),
            "signup": np.datetime64("2024-01-10") + days,
            "contract": contract,
            "fee": fee,
            "region": rng.choice(list("NSEW"), rows),
            "code": rng.integers(1, 5, rows),
            "same": ["x"] * rows,
            "note": pl.Series(note).set(pl.Series(rng.random(rows) < 0.12), None),
            "churned": np.where(left, "yes", "no"),
        }
    )


def project(tmp_path, frame, task="analysis", **roles) -> lc.Project:
    p = lc.create(tmp_path / "p", task=task)
    frame.write_parquet(tmp_path / "t.parquet")
    p.add(tmp_path / "t.parquet", "t")
    if roles:
        p.roles("t", **roles)
    return p


def by_kind(result):
    return {f["kind"]: f for f in result["findings"]}


def test_the_weight_of_a_row_is_no_finding(tmp_path):
    frame = customers().with_columns(
        counts_for=pl.when(pl.col("contract") == "monthly").then(1.0).otherwise(3.0)
    )
    frame = frame.with_columns(pl.col("counts_for") + pl.Series(np.arange(4000) % 7) / 100)
    p = project(tmp_path, frame)
    assert any("counts_for" in f["columns"] for f in p.overview("t")["findings"])
    p.roles("t", counts_for="weight")
    seen = p.overview("t")
    assert not any("counts_for" in f["columns"] for f in seen["findings"])
    assert "The column counts_for is not used: here each row counts once." in seen["notes"]


def test_what_stands_out_in_a_churn_table(tmp_path):
    p = project(tmp_path, customers())
    seen = p.overview("t", understand="churned")
    found = by_kind(seen)
    first = next(f for f in seen["findings"] if f["class"] == 2)
    assert first["columns"] == ["contract", "churned"] and first["word"] == "clear"
    assert first["sentence"].startswith("churned is yes in 4")
    assert "rows with contract monthly, in" in first["sentence"]
    assert first["low"] <= first["strength"] <= first["high"]
    assert found["constant"]["columns"] == ["same"]
    assert found["blanks"]["sentence"].startswith("The column note is blank in 12%")
    assert found["far values"]["columns"] == ["fee"] and "above" in found["far values"]["sentence"]
    assert "Not tested." in found["period"]["sentence"]
    assert len(seen["findings"]) <= 8
    assert not [f for f in seen["findings"] if "code" in f["columns"]]
    assert not [f for f in seen["findings"] if "customer_id" in f["columns"]]


def test_it_is_kept_until_something_changes_and_holds_no_rows(tmp_path):
    p = project(tmp_path, customers())
    assert made.kept_overview(p.store, "t") is None
    before = p.overview("t")
    assert p.overview("t")["made"] == before["made"] == made.kept_overview(p.store, "t")["made"]
    files = list((p.store.path / "overviews").glob("*.json"))
    assert len(files) == 1
    p.roles("t", region="ignore")
    assert made.kept_overview(p.store, "t") is None
    p.overview("t")
    assert files[0].is_file() and len(list((p.store.path / "overviews").glob("*.json"))) == 2


def test_noise_has_no_links_and_says_what_was_compared(tmp_path):
    rng = np.random.default_rng(5)
    p = project(tmp_path, pl.DataFrame({f"v{i}": rng.normal(size=400).round(4) for i in range(12)}))
    seen = p.overview("t", understand="v0")
    assert seen["links"] == seen["with"] == []
    assert not [f for f in seen["findings"] if f["class"] in (2, 3)]
    if not seen["findings"]:
        assert seen["nothing"] == "Nothing stands out. 11 columns were compared with v0."


def test_the_target_waits_for_test_rows(tmp_path):
    p = project(tmp_path, customers(), "classification", churned="target")
    seen = p.overview("t")
    assert seen["asleep"] and seen["understand"] is None and seen["with"] == []
    assert not [f for f in seen["findings"] if "churned" in f["columns"] and f["kind"] == "link"]
    with pytest.raises(PipelineError, match="Set test rows aside"):
        p.overview("t", understand="churned")
    p.split("t")
    after = p.overview("t")
    assert after["understand"] == "churned" and not after["asleep"]
    assert after["scope"]["total"] < 4000  # the locked rows stay out
    assert after["with"][0]["columns"] == ["contract", "churned"]


def test_each_hint_can_be_used_as_it_is(tmp_path):
    frame = customers().with_columns(shop=pl.int_range(4000) % 40)
    frame = frame.with_columns(pl.format("shop {}", "shop").alias("shop"))
    p = project(tmp_path, frame, "classification", churned="target")
    hints = [n for f in p.overview("t")["findings"] for n in f["next"] if n["do"] == "prepare"]
    assert {json.dumps(h["prep"]) for h in hints} == {
        '{"columns": {"fee": {"outliers": "far"}}}',
        '{"columns": {"shop": {"categories": "target"}}}',
    }
    for hint in hints:
        set_prep(p.store, "t", hint["prep"])


def test_a_test_of_a_listed_pair_says_where_the_question_came_from(tmp_path):
    p = project(tmp_path, customers())

    def said(result):
        return [c["detail"] for c in result["checks"] if c["check"] == "same rows"]

    assert said(p.relate("t", "contract", "churned")) == []
    pairs = p.overview("t")["looked"]["pairs"]
    assert said(p.relate("t", "contract", "churned")) == [
        f"This question came from looking at {pairs} pairs in the same rows. The p-value does not confirm it."
    ]
    assert said(p.relate("t", "region", "churned")) == []


def test_a_finding_set_aside_comes_back_only_when_it_changed(tmp_path):
    p = project(tmp_path, customers())
    link = next(f for f in p.overview("t")["findings"] if f["kind"] == "link")
    p.set_aside("t", link["id"])
    seen = p.overview("t")
    assert link["id"] not in [f["id"] for f in seen["findings"]] and seen["aside"] == 1
    # The same table with other rows left out: the link is as strong as before, so it stays away.
    p.steps("t", [{"op": "filter", "formula": "code < 4"}])
    assert link["id"] not in [f["id"] for f in p.overview("t")["findings"]]
    # Without the monthly customers who stayed, the link is a much stronger one.
    p.steps("t", [{"op": "filter", "formula": "(contract != 'monthly') or churned"}])
    again = [f for f in p.overview("t")["findings"] if f["id"] == link["id"]]
    assert again and not link["low"] <= again[0]["strength"] <= link["high"]
    p.set_aside("t", link["id"], aside=False)
    with pytest.raises(PipelineError, match="not set aside"):
        p.set_aside("t", link["id"], aside=False)


def test_a_finding_set_aside_stays_away_after_a_new_name(tmp_path):
    p = project(tmp_path, customers())
    link = next(f for f in p.overview("t")["findings"] if f["kind"] == "link")
    p.set_aside("t", link["id"])
    p.rename("t", {c: f"The {c}" for c in link["columns"]})
    found = p.overview("t")
    columns = {f"The {c}" for c in link["columns"]}
    assert found["aside"] == 1 and columns not in [set(f["columns"]) for f in found["findings"]]
    p.steps("t", [])
    assert link["id"] not in [f["id"] for f in p.overview("t")["findings"]]
    p.set_aside("t", link["id"], aside=False)


def test_what_is_refused(tmp_path):
    p = project(tmp_path, customers())
    with pytest.raises(PipelineError, match="No column named"):
        p.overview("t", understand="nope")
    with pytest.raises(PipelineError, match="not in the overview"):
        p.set_aside("t", "nope")


def test_on_the_command_line(tmp_path, capsys):
    p = project(tmp_path, customers())
    assert main(["overview", "t", "-p", str(p.store.path), "--understand", "churned"]) == 0
    out = capsys.readouterr().out
    assert "with contract monthly" in out and "5. " in out


def test_one_question_until_it_is_answered(tmp_path):
    several = customers().with_columns(customer_id=pl.int_range(0, 4000) % 800)
    p = project(tmp_path, several)
    r = p.overview("t")
    (q,) = r["questions"]
    assert q["text"] == "Do the rows with the same customer_id belong together?"
    assert "800 different values stand in 4,000 rows" in q["why"]
    # Set aside, it comes again only when the table changes.
    p.set_aside("t", q["id"])
    assert p.overview("t")["questions"] == []
    p.steps("t", [{"op": "filter", "formula": "fee < 1000"}])
    assert p.overview("t")["questions"][0]["id"] == q["id"]
    actions.run_action(p.store, q["answers"][0]["action"], {"table": "t", **q["answers"][0]["params"]})
    assert p.overview("t")["questions"] == []


def test_a_column_that_may_know_the_answer_is_a_question(tmp_path):
    late = customers().with_columns(refund=pl.when(pl.col("churned") == "yes").then(1).otherwise(0))
    p = project(tmp_path, late, "classification", churned="target")
    p.split("t", folds=2)
    (q,) = p.overview("t")["questions"]
    assert q["text"] == "Do you know refund before churned?"
    known, out = q["answers"]
    actions.run_action(p.store, known["action"], {"table": "t", **known["params"]})
    assert p.overview("t")["questions"] == []
    actions.run_action(p.store, "known_before", {"table": "t", "columns": ["refund"], "known": False})
    actions.run_action(p.store, out["action"], {"table": "t", **out["params"]})
    assert p.overview("t")["questions"] == []


def test_rows_with_a_date_each_and_no_use_time_get_a_hint(tmp_path):
    rng = np.random.default_rng(3)
    days = pl.date_range(pl.date(2023, 1, 1), pl.date(2024, 12, 31), eager=True)
    walks = pl.DataFrame({"day": days, **{c: rng.normal(size=len(days)).cumsum() for c in "abc"}})
    p = project(tmp_path, walks)
    hint = "The rows may be in time order. Set the use Time for day"
    assert any(n.startswith(hint) for n in made.overview(p.store, "t")["notes"])
    p.roles("t", day="time")
    assert not any(n.startswith(hint) for n in made.overview(p.store, "t")["notes"])


def test_a_rare_yes_is_said_as_yes(tmp_path):
    rng = np.random.default_rng(3)
    frame = pl.DataFrame({"y": np.where(rng.random(900) < 0.04, "yes", "no"), "a": rng.normal(size=900)})
    result = made.overview(project(tmp_path, frame).store, "t", "y")
    rare = next(f for f in result["findings"] if f["kind"] == "rare")
    assert rare["sentence"].endswith("have y = yes.")


def test_only_some_rows(tmp_path):
    rng = np.random.default_rng(5)
    side = rng.choice(["West", "East"], 3000)
    a = rng.normal(size=3000)
    frame = pl.DataFrame(
        {"side": side, "a": a, "b": np.where(side == "West", a, 0) + rng.normal(size=3000) / 2}
    )
    p = project(tmp_path, frame)
    west = p.overview("t", where='side == "West"')
    link = next(f for f in west["findings"] if f["kind"] == "link")
    assert link["where"] == west["where"] == 'side == "West"' and set(link["columns"]) == {"a", "b"}
    assert link["next"][0]["where"] == link["chart"]["where"] == west["where"]
    assert west["scope"]["total"] == (side == "West").sum() and "where side ==" in west["scope"]["note"]
    assert not [f for f in p.overview("t", where='side == "East"')["findings"] if f["kind"] == "link"]
    # Every number is that of a table with these rows only.
    alone = project(tmp_path / "two", frame.filter(pl.col("side") == "West"))
    same = next(f for f in alone.overview("t")["findings"] if f["kind"] == "link")
    assert (same["strength"], same["sentence"]) == (link["strength"], link["sentence"])
    # A finding that is set aside there is still in the overview of all rows, and comes back with a new name of a column.
    whole = next(f for f in p.overview("t")["findings"] if f["kind"] == "link")
    p.set_aside("t", link["id"], where=west["where"])
    assert link["id"] not in [f["id"] for f in p.overview("t", where=west["where"])["findings"]]
    assert whole["id"] in [f["id"] for f in p.overview("t")["findings"]]
    p.rename("t", {"side": "half"})
    seen = p.overview("t", where='half == "West"')
    assert not [f for f in seen["findings"] if f["kind"] == "link"] and seen["aside"] == 1
    for wrong, code in (("half == 'North'", "empty"), ("nobody > 3", "invalid")):
        with pytest.raises(PipelineError) as error:
            p.overview("t", where=wrong)
        assert error.value.code == code


def test_what_could_be_predicted(tmp_path):
    p = project(tmp_path, customers())
    offered = {c["column"]: c for c in p.overview("t")["could_predict"]}
    assert offered["churned"]["task"] == "classification" and "last column" in offered["churned"]["why"]
    assert not {"customer_id", "same"} & offered.keys() and len(offered) <= 5
    p.steps("t", [{"op": "derive", "name": "double_outcome", "formula": "fee * 2"}])
    assert "double_outcome" not in [c["column"] for c in p.overview("t")["could_predict"]]
    p.roles("t", churned="target")
    assert not p.overview("t")["could_predict"]


def test_ids_and_constants_cannot_be_predicted(tmp_path):
    frame = pl.DataFrame({"order_id": range(500), "kind": ["x"] * 500, "label": ["a"] * 498 + ["b"] * 2})
    assert project(tmp_path, frame).overview("t")["could_predict"] == []
