"""Cleaning by pointing: which repeated row stays, the order of the columns, fixes for some rows, one corrected value."""

import json
import random

import polars as pl
import pytest
from fastapi.testclient import TestClient

import lowcodeml as lc
from lowcodeml import clean, data, library, report, tryrow
from lowcodeml import portable as core
from lowcodeml.portable import ROW, PipelineError, apply_steps
from lowcodeml.scoring import Scorer
from lowcodeml.serve import create_app
from lowcodeml.stream import FileSource, JsonlSink, run_stream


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


@pytest.mark.parametrize("model", ["ridge", "neural_network"])
def test_a_correction_counts_at_every_door(people, tmp_path, model):
    p = people
    p.roles("people", person=None)  # an Id would be needed for the answers anyway
    row = p.frame("people").filter(person="P010").drop(ROW, "costs", "seen", "town")
    p.steps("people", [correct(old=row["weight"].item(), new=500.0)])
    p.split("people", folds=3)
    if "P010" not in p.frame("people")["person"]:  # locked: the correction was made before
        pytest.skip("this row is a test row")
    run = p.train(model, features=["age", "weight"])
    p.final_evaluation(run)
    made = p.register(run, "costs", meant_for="a test", not_meant_for="anything else", contact="me")
    folder = p.store.path / "models" / "costs" / f"{made['version']:04}"
    wrong = row.to_dicts()[0]
    right, unnamed = wrong | {"weight": 500.0}, {k: v for k, v in wrong.items() if k != "person"}
    row.write_csv(tmp_path / "one.csv")
    wanted = answers(p, run, tmp_path / "one.csv")[0]

    scorer = Scorer(folder)
    with TestClient(create_app(folder)) as client:

        def told(*rows):
            reply = client.post("/v1/predict", json={"rows": rows})
            assert reply.status_code == 200, reply.text
            assert "Ignored" not in str(reply.json()["warnings"])
            return [r["costs"] for r in reply.json()["predictions"]]

        [plain] = told(unnamed)
        assert told(wrong, unnamed) == [pytest.approx(wanted), pytest.approx(plain)]
        assert told(right) == [pytest.approx(wanted)] and plain != pytest.approx(wanted)
        assert told(wrong | {"person": None}) == told(wrong | {"person": "P011"}) == [pytest.approx(plain)]
        assert told(wrong, wrong) == [pytest.approx(plain)] * 2  # as in a file: it names no row alone
    assert scorer.records([wrong])[0][0]["costs"] == pytest.approx(wanted)
    (tmp_path / "in.jsonl").write_text(json.dumps(wrong) + "\n" + json.dumps(unnamed) + "\n")
    source = FileSource(tmp_path / "in.jsonl", tmp_path / "at.json")
    sinks = [JsonlSink(tmp_path / n) for n in ("scored.jsonl", "dead.jsonl")]
    run_stream(scorer, source, *sinks, follow=False)
    lines = [json.loads(line) for line in (tmp_path / "scored.jsonl").read_text().splitlines()]
    assert [r["costs"] for r in lines] == [pytest.approx(wanted), pytest.approx(plain)]
    tried = p.try_row(run, {}, row=11)
    assert tried["was"]["number"] == pytest.approx(wanted)
    assert {i["name"] for i in tryrow.row_form(p.store, run["id"], row=11)["inputs"]} == {"age", "weight"}


def test_the_highest_does_not_look_at_locked_rows(people):
    p = people
    step = {"op": "dedupe", "columns": ["town"], "keep": "highest", "by": "weight"}
    p.split("people", folds=3)
    for work in (p.steps, lambda t, s: p.preview_step(t, s[0])):
        with pytest.raises(PipelineError, match="which row has the highest weight depends on them") as error:
            work("people", [step])
        assert error.value.code == "locked"


def test_a_name_that_is_not_there_is_refused_in_an_order(people, tmp_path):
    p = people
    for wrong in ({"order": ["agee"]}, {"leave_out": ["towm"]}):
        with pytest.raises(PipelineError, match=r"No column named (agee|towm)"):
            p.steps("people", [{"op": "columns", **wrong}])
    p.steps("people", [{"op": "columns", "order": ["age"], "leave_out": ["town"]}])
    fewer = pl.read_csv(tmp_path / "people.csv").drop("town")
    fewer.write_csv(tmp_path / "fewer.csv")
    p.add(tmp_path / "fewer.csv", "people")  # a later file may lack it
    assert names(p, "people")[0] == "age"


@pytest.mark.parametrize(
    ("steps", "said"),
    [
        ([{"op": "filter", "formula": "not is_missing(costs)"}], False),
        ([{"op": "filter", "formula": "age > 30"}], False),
        ([{"op": "filter", "formula": "costs > 150"}], True),
        ([{"op": "dedupe", "columns": ["age"], "keep": "highest", "by": "costs"}], True),
        ([{"op": "rename", "names": {"costs": "price"}}, {"op": "filter", "formula": "price > 150"}], True),
        ([{"op": "filter", "formula": "costs > 150"}, {"op": "rename", "names": {"costs": "price"}}], True),
    ],
)
def test_rows_chosen_by_the_target_are_said_with_the_split(people, steps, said):
    people.steps("people", steps)
    warned = people.split("people", folds=3)["warnings"]
    assert any("New rows cannot be chosen that way" in w for w in warned) == said


def test_numbers_that_became_text_can_be_split(tmp_path):
    rng = random.Random(1)
    rows = [{"beds": rng.randint(1, 30), "age": rng.randint(20, 90)} for _ in range(300)]
    pl.DataFrame([r | {"costs": r["age"] * 2.0 + rng.random()} for r in rows]).write_csv(tmp_path / "t.csv")
    p = lc.create(tmp_path / "work", task="regression")
    p.add(tmp_path / "t.csv")
    p.roles("t", costs="target")
    p.steps("t", [{"op": "replace", "column": "beds", "values": {"9": "many"}, "type": "text"}])
    p.split("t", folds=3)
    assert p.train("ridge")["id"]


EXACT = {"price": "decimal_2", "at": "time", "seen": "datetime:Europe/Berlin", "n": "int8"}
LARGE = "1234567890123456.78"  # more digits than a usual number holds


@pytest.fixture
def visits(tmp_path):
    """Rows with exact types. The first two are an hour apart, although the clocks show the same."""
    (tmp_path / "visits.csv").write_text(
        "id,who,price,at,seen,n\n"
        f"1,A,{LARGE},08:30:00,2026-10-25T02:30:00+02:00,3\n"
        "2,A,0.10,17:15:00,2026-10-25T02:30:00+01:00,4\n"
        "3,B,0.20,09:00:00,2026-07-01T10:00:00+02:00,5\n"
        "4,C,,,,\n"
        "5,C,0.15,06:00:00,2026-07-02T10:00:00+02:00,7\n",
        "utf-8",
    )
    p = lc.create(tmp_path / "exact", task="analysis")
    p.add(tmp_path / "visits.csv", types=EXACT)
    return p


def exact(p, column):
    return [None if v is None else str(v) for v in p.frame("visits", exact=True)[column]]


def test_the_row_that_stays_is_judged_by_its_exact_values(visits):
    one = {"op": "dedupe", "columns": ["who"]}
    for keep, by, first in (
        ("highest", "price", "1"),
        ("lowest", "at", "1"),
        ("highest", "seen", "2"),  # an hour later, which the clocks don't show
    ):
        step = one | {"keep": keep, "by": by}
        assert clean.preview_step(visits.store, "visits", step)["ties"] == 0
        visits.steps("visits", [step])
        assert exact(visits, "id")[0] == first
    visits.steps(
        "visits", [one | {"take": {"price": "total", "at": "highest", "seen": "filled", "n": "highest"}}]
    )
    assert exact(visits, "price") == ["1234567890123456.88", "0.20", "0.15"]
    assert exact(visits, "at") == ["17:15:00", "09:00:00", "06:00:00"]
    assert exact(visits, "seen")[0] == "2026-10-25 02:30:00+02:00" and exact(visits, "n") == ["4", "5", "7"]


def test_an_average_of_exact_decimals_is_not_rounded(visits):
    visits.steps(
        "visits",
        [
            {"op": "filter", "formula": 'who != "A"'},
            {"op": "replace", "column": "who", "values": {"C": "B"}},
            {"op": "dedupe", "columns": ["who"], "take": {"price": "average"}},
        ],
    )
    assert visits.frame("visits")["price"].to_list() == [pytest.approx(0.175)]
    assert data.table_types(visits.store, "visits")["price"] == "number"
    with pytest.raises(PipelineError, match="no numbers"):
        visits.steps("visits", [{"op": "dedupe", "columns": ["who"], "take": {"at": "average"}}])


def test_a_corrected_value_keeps_the_exact_type_of_its_column(visits):
    def fixed(column, old, new, id="id", name=3):
        return {
            "op": "cell",
            "id": id,
            "is": name,
            "column": column,
            "old": old,
            "new": new,
            "reason": "typo",
        }

    before = {c: exact(visits, c) for c in EXACT}
    for column, old, new, now in (
        ("price", 0.2, 0.25, "0.25"),
        ("at", "09:00:00", "09:30", "09:30:00"),
        ("seen", "2026-07-01 10:00", "2026-07-01 11:00", "2026-07-01 11:00:00+02:00"),
        ("n", 5, 6, "6"),
    ):
        seen = visits.preview_step("visits", fixed(column, old, new))
        assert [c["rows"] for c in seen["changed"]] == [1]
        visits.steps("visits", [fixed(column, old, new)])
        after = {c: exact(visits, c) for c in EXACT}
        assert after == before | {column: [*before[column][:2], now, *before[column][3:]]}
        assert data.table_types(visits.store, "visits")[column] == EXACT[column]
    # What the page shows can be sent back, also as the name of the row.
    assert clean.find_cell(visits.store, "visits", "id", 3, "at")["value"] == "09:00:00"
    visits.steps("visits", [fixed("n", 6, None, "at", "09:00:00") | {"old": 5}])
    assert exact(visits, "n") == ["3", "4", None, None, "7"]
    visits.steps("visits", [])
    shown = clean.find_cell(visits.store, "visits", "id", 1, "price")["value"]
    visits.steps("visits", [fixed("price", shown, 1.5, name=1)])
    assert exact(visits, "price")[:3] == ["1.50", "0.10", "0.20"]


@pytest.mark.parametrize(
    "column, old, new, said",
    [
        ("price", 0.2, 0.255, "2 places"),
        ("price", 0.2, LARGE, "15 digits"),
        ("price", 0.2, "9:30", "holds numbers"),
        ("at", "09:00:00", 25, "time of day"),
        ("seen", "2026-07-01 10:00", "2026-03-29 02:30", "never showed"),  # left out in spring
    ],
)
def test_a_new_value_that_would_cost_the_exact_type_is_refused(visits, column, old, new, said):
    cell = {"op": "cell", "id": "id", "is": 3, "column": column, "old": old, "new": new, "reason": "typo"}
    for step in (cell, {"op": "replace", "column": column, "values": {str(old): str(new)}}):
        for go in (visits.preview_step, lambda t, s: visits.steps(t, [s])):
            with pytest.raises(PipelineError, match=said):
                go("visits", step)


def test_times_of_day_are_replaced_as_the_clock_shows_them(visits):
    step = {"op": "replace", "column": "at", "values": {"09:00:00": "10:00", "17:15": "10:00"}}
    seen = visits.preview_step("visits", step)
    assert {e["after"] for e in seen["examples"]} == {"10:00:00"}
    assert seen["become_one"][0]["to"] == "10:00:00"
    visits.steps("visits", [step])
    assert exact(visits, "at") == ["08:30:00", "10:00:00", "10:00:00", None, "06:00:00"]
    with pytest.raises(PipelineError, match="the text 8"):
        visits.steps("visits", [step | {"type": "text"}])


def test_every_time_of_day_is_found_whether_one_row_or_many(tmp_path):
    """One value divided by a number and a whole column divided by it differed in the last digit for a third of all
    minutes. Such times stayed as they were, without a word."""
    times = [f"{h:02}:{m:02}:00" for h in range(24) for m in range(60)]
    times += [f"{h:02}:{m:02}:{s:02}" for h in range(0, 24, 5) for m in range(0, 60, 7) for s in (1, 29, 59)]
    lines = [f"r{i},{t},{t[:5]}" for i, t in enumerate(times)]
    (tmp_path / "t.csv").write_text("id,at,took\n" + "\n".join(lines) + "\n", "utf-8")
    p = lc.create(tmp_path / "p", task="analysis")
    p.add(tmp_path / "t.csv", "t", types={"at": "time", "took": "duration_h"})
    p.steps("t", [{"op": "replace", "column": "at", "values": dict.fromkeys(times, "00:05")}])
    assert set(map(str, p.frame("t", exact=True)["at"])) == {"00:05:00"}

    p.steps("t", [])
    p.steps("t", [{"op": "blank", "columns": ["at"], "values": times[:1440]}])
    assert p.frame("t")["at"].null_count() == 1440
    p.steps("t", [])
    p.steps("t", [{"op": "blank", "columns": ["at"], "below": "00:10", "above": "00:19"}])
    assert [str(v) for v in p.frame("t", exact=True)["at"][:1440].drop_nulls()] == times[10:20]

    p.steps("t", [])
    rows = core.widened(p.frame("t", exact=True).select("id", "at", "took").with_row_index(core.ROW))
    for i, time in enumerate(times):
        step = {"op": "cell", "id": "id", "is": f"r{i}", "column": "at", "old": time, "new": "00:05"}
        assert core.cell_at(rows, step)[1] is None, time
        # As a name of the row, and lengths of time as JSON brings them back.
        length = json.loads(json.dumps(rows["took"][i]))
        named = {"id": "at", "is": time, "column": "took", "old": length, "new": 1}
        assert core.cell_at(rows, named)[1] is None, time
    assert clean.find_cell(p.store, "t", "id", "r5", "at")["value"] == "00:05:00"

    # One row alone gets the same number as in its column, so a model sees new rows as it saw the old ones.
    for kind, column in (("time", "at"), ("duration_h", "took")):
        text = pl.DataFrame({"v": times if column == "at" else [t[:5] for t in times]})
        whole = text.select(core.cast_expr("v", kind, pl.String()))["v"]
        alone = [text[i].select(core.cast_expr("v", kind, pl.String())).item() for i in range(len(times))]
        assert whole.to_list() == alone


def test_blanks_take_times_of_day(visits):
    visits.steps("visits", [{"op": "blank", "columns": ["at"], "values": ["17:15"]}])
    assert exact(visits, "at") == ["08:30:00", None, "09:00:00", None, "06:00:00"]
    visits.steps("visits", [{"op": "fill", "columns": ["at"], "value": "10:10"}])
    assert exact(visits, "at") == ["08:30:00", "17:15:00", "09:00:00", "10:10:00", "06:00:00"]
    assert [c["column"] for c in visits.find_values("visits", ["10:10"])["columns"]] == ["at"]
    for step in ({"op": "blank", "values": ["9:30"]}, {"op": "fill", "value": "9:30"}):
        for go in (visits.preview_step, lambda t, s: visits.steps(t, [s])):
            with pytest.raises(PipelineError, match="holds numbers"):
                go("visits", step | {"columns": ["price"]})


def test_nearly_the_same_records_shows_clocks_and_counts_exact_rows(tmp_path):
    (tmp_path / "v.csv").write_text(
        "id,who,at,price\n1,Anna Berg,08:30:00,1234567890123456.78\n2,Anna Berg,08:30:00,1234567890123456.79\n"
        "3,Anna Berg,09:30:00,1.10\n4,Anna Berg,09:30:00,1.10\n5,Carl Dahl,07:00:00,2.20\n",
        "utf-8",
    )
    p = lc.create(tmp_path / "p", task="analysis")
    p.add(tmp_path / "v.csv", "v", types={"at": "time", "price": "decimal_2"})
    found = p.near_records("v", {"who": "name", "at": "number"}, together=["who"])
    assert found["equal"] == 1  # 3 and 4, and not the two that differ in the last digit
    clocks = {
        v for pair in found["pairs"] for c in pair["values"] if c["column"] == "at" for v in c["values"]
    }
    assert "08:30:00" in clocks and "09:30:00" in clocks


@pytest.mark.parametrize("model", ["ridge", "neural_network"])
def test_new_rows_with_exact_types_are_corrected_too(tmp_path, model):
    """The row is named by an exact decimal, and a time of day in it is corrected."""
    rng = random.Random(5)
    rows = [
        {
            "code": f"{i}.10",
            "at": f"{rng.randint(6, 21):02}:{rng.randint(0, 59):02}:00",
            "size": rng.randint(1, 9),
        }
        for i in range(120)
    ]
    for r in rows:
        r["costs"] = 2.0 * int(r["at"][:2]) + r["size"] + rng.gauss(0, 0.2)
    pl.DataFrame(rows).write_csv(tmp_path / "trips.csv")
    p = lc.create(tmp_path / "p", task="regression")
    p.add(tmp_path / "trips.csv", types={"code": "decimal_2", "at": "time"})
    p.roles("trips", costs="target", code="ignore")
    old = rows[7]["at"]
    p.steps(
        "trips",
        [
            {
                "op": "cell",
                "id": "code",
                "is": 7.1,
                "column": "at",
                "old": old,
                "new": "23:30",
                "reason": "typo",
            }
        ],
    )
    p.split("trips", folds=3)
    run = p.train(model, features=["at", "size"])
    new = {"code": "7.10", "at": old, "size": 4}
    pl.DataFrame([new, new | {"code": "8.10", "at": "23:30:00"}, new | {"code": "8.10"}]).write_csv(
        tmp_path / "new.csv"
    )
    corrected, right, without = answers(p, run, tmp_path / "new.csv")
    assert corrected == pytest.approx(right) and corrected != pytest.approx(without)
