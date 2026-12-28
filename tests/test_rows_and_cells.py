"""Cleaning by pointing: which repeated row stays, the order of the columns, fixes for some rows, one corrected value."""

import random

import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import clean, data, library, report
from lowcodeml import portable as core
from lowcodeml.portable import ROW, PipelineError, apply_steps


@pytest.fixture
def people(tmp_path):
    rng = random.Random(3)
    rows = [
        {
            "person": f"P{i:03}",
            "town": rng.choice(["Oslo", "Bergen", 'O\'Hara "x"', None]),
            "weight": None if i % 11 == 0 else round(rng.uniform(50, 95), 1),
            "age": rng.randint(20, 80),
            "seen": f"2024-0{rng.randint(1, 9)}-{rng.randint(10, 28)}",
        }
        for i in range(240)
    ]
    for r in rows:
        r["costs"] = round(3.0 * r["age"] + (r["weight"] or 70) + rng.gauss(0, 5), 2)
    pl.DataFrame(rows).write_csv(tmp_path / "people.csv")
    p = lc.create(tmp_path / "work", task="regression")
    p.add(tmp_path / "people.csv")
    p.roles("people", costs="target", person="id")
    return p


def answers(p, run, source):
    """The predictions of a model for a file or a table."""
    out = p.store.path / "answers.csv"
    out.unlink(missing_ok=True)
    p.predict(run, source, out)
    return pl.read_csv(out)[:, -1].to_list()


def names(p, table):
    return p.frame(table).columns[1:]  # the first one is the number of the row


# ---- which of the repeated rows stays


@pytest.mark.parametrize("seed", range(5))
@pytest.mark.parametrize("keep", core.KEEPS)
def test_the_row_that_stays_is_that_of_a_plain_loop(seed, keep):
    rng = random.Random(seed)
    rows = [
        (i, rng.choice("abcdefgh"), rng.choice([None, float("nan"), 1.0, 2.0, 3.0, 4.0])) for i in range(80)
    ]
    df = pl.DataFrame(rows, schema=[ROW, "who", "day"], orient="row")
    step = {"op": "dedupe", "columns": ["who"], "keep": keep}
    step |= {"by": "day"} if keep in ("highest", "lowest") else {}
    best: dict = {}
    for row in rows:
        high = None if row[2] is None or row[2] != row[2] else row[2]
        best.setdefault(row[1], []).append((row[0], high))
    wanted = []
    for all_ in best.values():
        known = [r for r in all_ if r[1] is not None] or all_
        if keep == "none":
            wanted += [all_[0][0]] if len(all_) == 1 else []
        elif keep in ("first", "last"):
            wanted.append(all_[0 if keep == "first" else -1][0])
        else:
            top = (max if keep == "highest" else min)((r[1] or 0) for r in known)
            wanted.append(next(r[0] for r in known if (r[1] or 0) == top))
    assert apply_steps(df, [step])[0][ROW].to_list() == sorted(wanted)


def test_the_newest_row_does_not_depend_on_the_order_of_the_file():
    df = pl.DataFrame({"id": [1, 1, 2, 2, 2], "day": [1, 3, 9, 7, 8], "v": list("abcde")})
    step = {"op": "dedupe", "columns": ["id"], "keep": "highest", "by": "day"}
    for seed in range(5):
        mixed = df.sample(fraction=1, shuffle=True, seed=seed)
        assert sorted(apply_steps(mixed, [step])[0]["v"]) == ["b", "c"]


def test_ties_and_different_answers_are_said(tmp_path):
    rows = {"id": [1, 1, 2, 2, 3], "day": [5, 5, 1, 2, 9], "costs": [1.0, 2.0, 3.0, 3.0, 4.0]}
    pl.DataFrame(rows).write_csv(tmp_path / "visits.csv")
    p = lc.create(tmp_path / "work", task="regression")
    p.add(tmp_path / "visits.csv")
    p.roles("visits", costs="target")
    step = {"op": "dedupe", "columns": ["id"], "keep": "highest", "by": "day"}
    seen = p.preview_step("visits", step)
    assert (seen["ties"], seen["target"], seen["target_differs"], seen["rows_after"]) == (1, "costs", 1, 3)
    p.steps("visits", [step])
    assert p.frame("visits")["costs"].to_list() == [1.0, 3.0, 4.0]
    assert report.step_words(step) == "remove repeated rows (same id), keep the one with the highest day"
    for wrong in ({"keep": "best"}, {"keep": "highest"}, {"by": "day"}, {"keep": "highest", "by": "no"}):
        with pytest.raises(PipelineError):
            p.steps("visits", [{"op": "dedupe", "columns": ["id"], **wrong}])


# ---- the order of the columns, and which are left out


def test_a_left_out_column_is_gone_everywhere_and_comes_back(people, tmp_path):
    p = people
    step = {"op": "columns", "order": ["age", "person"], "leave_out": ["town"]}
    assert p.preview_step("people", step)["gone"] == ["town"]
    p.steps("people", [step])
    wanted = ["age", "person", "weight", "seen", "costs"]
    assert names(p, "people") == wanted
    assert p.query("SELECT * FROM people").columns == wanted
    assert list(data.table_types(p.store, "people")) == wanted
    assert [c["name"] for c in p.profile("people")["columns"]] == wanted
    out = p.save_file("people", "out.csv")
    assert pl.read_csv(p.store.path / "exports" / "out.csv").columns == wanted, out
    p.save_copy("people", "copy")
    assert names(p, "copy") == wanted
    assert not [i for i in p.suggest_cleaning("people")["found"] if "town" in i.get("columns", [])]
    p.steps("people", [])
    assert "town" in p.frame("people").columns


def test_a_later_file_puts_new_columns_at_the_end(people, tmp_path):
    p = people
    p.steps("people", [{"op": "columns", "order": ["age", "seen", "person"], "leave_out": ["town"]}])
    pl.read_csv(tmp_path / "people.csv").drop("seen", "town").with_columns(extra=pl.lit(1)).write_csv(
        tmp_path / "next.csv"
    )
    p.add(tmp_path / "next.csv", name="next", like="people")
    assert names(p, "next") == ["age", "person", "weight", "costs", "extra"]


def test_what_is_needed_cannot_be_left_out(people):
    p = people
    with pytest.raises(PipelineError, match="costs cannot be left out: it is the target"):
        p.steps("people", [{"op": "columns", "leave_out": ["costs"]}])
    bmi = {"op": "derive", "name": "double", "formula": "weight * 2"}
    with pytest.raises(
        PipelineError, match=r"Step 2 \(new column double from weight\) needs weight, which step 1"
    ):
        p.steps("people", [{"op": "columns", "leave_out": ["weight"]}, bmi])
    p.steps("people", [bmi, {"op": "columns", "leave_out": ["weight"]}])
    assert "double" in p.frame("people").columns
    with pytest.raises(PipelineError, match="is the name of a column that step 1 leaves out"):
        p.steps(
            "people",
            [{"op": "columns", "leave_out": ["weight"]}, {**bmi, "name": "weight", "formula": "age"}],
        )
    p.steps("people", [])
    p.rules("people", [{"column": "age", "min": 0}])
    with pytest.raises(PipelineError, match="a rule for new files checks it"):
        p.steps("people", [{"op": "columns", "leave_out": ["age"]}])
    with pytest.raises(PipelineError, match="in this order already"):
        p.preview_step("people", {"op": "columns", "order": ["person", "town"]})


@pytest.mark.parametrize("model", ["ridge", "neural_network"])
def test_models_give_the_same_answers_after_a_new_order(people, tmp_path, model):
    p = people
    p.steps("people", [{"op": "fill", "columns": ["town"], "value": "none"}])
    p.split("people", folds=3)
    run = p.train(model)
    before = answers(p, run, tmp_path / "people.csv")
    order = {"op": "columns", "order": ["seen", "costs", "age"]}
    p.steps("people", [*p.store.table_entry("people")["steps"], order])
    from lowcodeml.training import get_split

    assert not get_split(p.store)["stale"]
    again = p.train(model)
    assert again["summary"] == run["summary"]
    out = {"op": "columns", "order": ["seen", "costs"], "leave_out": ["town", "age"]}
    p.steps("people", [*p.store.table_entry("people")["steps"][:1], out])
    assert get_split(p.store)["stale"]
    assert answers(p, run, tmp_path / "people.csv") == before
    shown = answers(p, run, "people")  # the model takes its columns by name, also one that is left out
    assert shown == before


# ---- fixes for some rows only

RULES = {
    'town == "O\'Hara \\"x\\""': "town = 'O''Hara \"x\"'",
    'town == "Oslo" or is_missing(town)': "town = 'Oslo' OR town IS NULL",
    '(town == "Oslo" or town == "Bergen") and (age >= 30 and age < 60)': "town IN ('Oslo', 'Bergen') AND age >= 30 AND age < 60",
    "is_missing(weight) and age > 40": "weight IS NULL AND age > 40",
}


@pytest.mark.parametrize("rule", RULES)
def test_a_fix_changes_the_rows_that_sql_finds(people, rule):
    p = people
    before = p.frame("people")
    found = set(p.query(f"SELECT person FROM people WHERE {RULES[rule]}")["person"])
    assert 0 < len(found) < 240
    seen = clean.count_where(p.store, "people", rule)
    assert (seen["rows"], seen["of"]) == (len(found), 240)
    step = {"op": "blank", "columns": ["age"], "above": 0, "only_where": rule}
    assert p.preview_step("people", step)["rows_meant"] == len(found)
    p.steps("people", [step])
    after = p.frame("people")
    assert set(after.filter(pl.col("age").is_null())["person"]) == found
    assert after.drop("age").equals(before.drop("age"))
    p.steps("people", [{"op": "filter", "formula": rule}])
    assert set(p.frame("people")["person"]) == found
    p.steps("people", [{"op": "filter", "formula": f"not if_missing({rule}, False)"}])
    assert set(p.frame("people")["person"]) == set(before["person"]) - found


def test_every_fix_of_values_can_be_for_some_rows():
    df = pl.DataFrame(
        {"a": [" x", " x"], "b": [1, 2], "n": [None, None], "m": [1.0, None]},
        schema_overrides={"n": pl.Int64},
    )
    some = {"only_where": "b == 2"}
    steps = [
        ({"op": "tidy", "columns": ["a"]}, "a", [" x", "x"]),
        ({"op": "replace", "column": "a", "values": {"x": "y"}, "match": "part"}, "a", [" x", " y"]),
        ({"op": "replace", "column": "b", "values": {"1": "5", "2": "7"}, "type": "keep"}, "b", [1, 7]),
        ({"op": "fill", "columns": ["n"], "value": 3}, "n", [None, 3]),
        ({"op": "fill", "columns": ["m"], "how": "forward"}, "m", [1.0, 1.0]),
    ]
    for step, name, wanted in steps:
        assert apply_steps(df, [step | some])[0][name].to_list() == wanted
    with pytest.raises(PipelineError, match="another type of 'b'"):
        apply_steps(df, [{"op": "replace", "column": "b", "values": {"1": "x"}, "type": "text", **some}])
    with pytest.raises(PipelineError, match="cannot be done for some rows"):
        data.check_steps([{"op": "dedupe", **some}], {}, "analysis")


@pytest.mark.parametrize("model", ["ridge", "neural_network"])
def test_new_rows_get_the_same_fix(people, tmp_path, model):
    p = people
    p.roles("people", person=None)  # an Id would be needed for the answers anyway
    step = {"op": "replace", "column": "age", "values": {str(n): "0" for n in range(20, 81)}, "type": "keep"}
    p.steps("people", [step | {"only_where": 'town == "Oslo"'}])
    with pytest.raises(PipelineError, match="uses the target"):
        p.steps("people", [step | {"only_where": "costs > 100"}])
    p.split("people", folds=3)
    run = p.train(model, features=["age", "weight"])
    assert set(run["spec"]["inputs"]) >= {
        "age",
        "town",
    }  # the condition is read, though no input of the model
    rows = [{"age": a, "weight": 70.0, "town": t} for t in ("Oslo", "Bergen") for a in (30, 60)]
    pl.DataFrame(rows).write_csv(tmp_path / "new.csv")
    got = answers(p, run, tmp_path / "new.csv")
    assert got[0] == pytest.approx(got[1]) and got[2] != pytest.approx(got[3])


# ---- one corrected value


def correct(person="P010", old=None, new=61.5, column="weight", **more):
    step = {
        "op": "cell",
        "id": "person",
        "is": person,
        "column": column,
        "new": new,
        "reason": "typing error",
    }
    return step | ({} if old is None else {"old": old}) | more


def test_a_corrected_value_finds_its_cell_or_changes_nothing(people, tmp_path):
    p = people
    before = p.frame("people")
    old = before.filter(person="P010")["weight"].item()
    step = correct(old=old)
    seen = p.preview_step("people", step)
    assert [c["rows"] for c in seen["changed"]] == [1]
    p.steps("people", [step])

    def only(table):
        now, was = (f.sort("person") for f in (p.frame(table), before))
        differs = was.join(now, on="person", suffix="_now").filter(
            pl.col("weight").ne_missing(pl.col("weight_now"))
        )
        return differs.select("person", "weight_now").rows()

    assert only("people") == [("P010", 61.5)]
    p.steps(
        "people",
        [{"op": "filter", "formula": "age > 0"}, step, {"op": "derive", "name": "x", "formula": "age"}],
    )
    raw = pl.read_csv(tmp_path / "people.csv")
    cases = {
        "mixed": (raw.sample(fraction=1, shuffle=True, seed=1), [("P010", 61.5)], None),
        "fewer": (raw.filter(pl.col("person") > "P005"), [("P010", 61.5)], None),
        "twice": (pl.concat([raw, raw.filter(person="P010")]), [], "twice"),
        "other": (
            raw.with_columns(weight=pl.when(person="P010").then(1.0).otherwise("weight")),
            None,
            "changed",
        ),
        "without": (raw.filter(pl.col("person") != "P010"), [], "absent"),
    }
    for name, (rows, changes, why) in cases.items():
        rows.write_csv(tmp_path / f"{name}.csv")
        p.add(tmp_path / f"{name}.csv", name=name, like="people")
        log = data.step_log(p.store, name) or data.set_steps(
            p.store, name, p.store.table_entry(name)["steps"]
        )
        assert log[1].get("not_done") == why, name
        if changes is None:
            assert p.frame(name).filter(person="P010")["weight"].to_list() == [1.0]
        else:
            assert only(name) == changes


def test_what_cannot_be_corrected_says_why(people):
    p = people
    old = p.frame("people").filter(person="P010")["weight"].item()
    for wrong, said in [
        (correct("P999", old), "no row that you can see has person = P999"),
        (correct(old=1.0), "weight holds another value there now"),
        (correct(old=old, id="town", **{"is": "Oslo"}), "more than one row"),
        (correct(old=old, reason=""), "needs: reason"),
        (correct(old=old, new=old), "are the same"),
        (correct(old=old, new="heavy"), "does not fit"),
        (correct(column="person", old="P010", new="P011"), "is what names the row"),
    ]:
        with pytest.raises(PipelineError, match=said):
            p.steps("people", [wrong])
    with pytest.raises(PipelineError, match="belongs to one row"):
        library.plain_step(correct(old=old))


def test_blanks_dates_and_long_numbers_can_be_corrected(tmp_path):
    rows = {
        "id": [2**60 + 1, 2**60 + 2],
        "day": ["2024-01-02", None],
        "at": ["2024-01-02 10:00:01", "2024-01-03 11:30:00"],
        "yes": ["yes", "no"],
    }
    pl.DataFrame(rows).write_csv(tmp_path / "a.csv")
    p = lc.create(tmp_path / "work", task="analysis")
    p.add(tmp_path / "a.csv")
    steps = []
    for column, new in [("day", "2024-05-06"), ("at", "2024-05-06 07:08:09"), ("yes", True)]:
        for number in rows["id"]:
            found = clean.find_cell(p.store, "a", "id", str(number), column)
            if found["value"] == new:
                continue
            step = {
                "op": "cell",
                "id": "id",
                "is": found["is"],
                "column": column,
                "old": found["value"],
                "new": new,
                "reason": "x",
            }
            steps.append(step)
            assert all("not_done" not in line for line in p.steps("a", steps)), step
    out = p.frame("a")
    assert out["day"].cast(pl.String).to_list() == ["2024-05-06"] * 2
    assert out["at"].dt.to_string("%F %T").to_list() == ["2024-05-06 07:08:09"] * 2


def test_locked_rows_cannot_be_corrected_nor_counted(people):
    p = people
    before = p.frame("people")
    p.split("people", folds=3)
    seen = set(p.frame("people")["person"])
    locked = before.filter(~pl.col("person").is_in(list(seen)))
    who = locked["person"][0]
    with pytest.raises(PipelineError, match="no row that you can see"):
        p.steps("people", [correct(who, 1.0)])
    with pytest.raises(PipelineError, match="No row that you can see"):
        clean.find_cell(p.store, "people", "person", who, "weight")
    assert clean.count_where(p.store, "people", "age > 0")["of"] == len(seen)


@pytest.mark.parametrize("model", ["ridge", "neural_network"])
def test_new_rows_need_no_id_but_are_corrected_with_it(people, tmp_path, model):
    p = people
    p.roles("people", person=None)  # an Id would be needed for the answers anyway
    raw = p.frame("people")
    row = raw.filter(person="P010")
    p.steps(
        "people",
        [
            {"op": "rename", "names": {"person": "who"}},
            correct(old=row["weight"].item(), id="who", new=500.0),
        ],
    )
    p.split("people", folds=3)
    run = p.train(model, features=["age", "weight"])
    assert set(run["spec"]["inputs"]) == {"age", "weight"}
    row.drop("person").write_csv(tmp_path / "without.csv")
    row.write_csv(tmp_path / "with.csv")
    row.with_columns(weight=500.0).drop("person").write_csv(tmp_path / "right.csv")
    without, corrected, right = (
        answers(p, run, tmp_path / f"{n}.csv")[0] for n in ("without", "with", "right")
    )
    assert corrected == pytest.approx(right) and corrected != pytest.approx(without)
    assert answers(p, run, "people")[10] == pytest.approx(right)


def test_a_corrected_target_is_named_in_the_run_and_no_value_goes_to_the_log(people):
    p = people
    old = p.frame("people").filter(person="P010")["costs"].item()
    p.steps("people", [correct(column="costs", old=old, new=77.25)])
    p.split("people", folds=3)
    run = p.train("ridge")
    assert any("1 value of costs was corrected" in n for n in run["notes"])
    assert "77.25" not in str(p.log()) and "P010" not in str(p.log())
    told = report.step_words(p.store.table_entry("people")["steps"][0])
    assert told == f"correct costs from {old} to 77.25 where person is P010, because: typing error"
