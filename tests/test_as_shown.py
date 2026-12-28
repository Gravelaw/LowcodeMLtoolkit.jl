"""A table of the project is predicted as its page shows it, with its own fixes, through every door."""

import polars as pl
import pytest
from conftest import people

import lowcodeml as lc
from lowcodeml import actions, forecasting, insight, registry
from lowcodeml.portable import PipelineError
from lowcodeml.scoring import Scorer

OLD = {"op": "blank", "columns": ["income"], "values": ["-99"]}
TEN = {"op": "derive", "name": "income", "formula": "income * 10"}
CITY = {"op": "replace", "column": "city", "values": {"Roma": "Rome"}}


def chances(path) -> list:
    return pl.read_csv(path)["left"].to_list()


@pytest.fixture
def new(tmp_path):
    rows = people(80, seed=5).drop("left")
    rows.write_csv(tmp_path / "new.csv")
    return tmp_path / "new.csv"


def model_with(project, steps):
    project.steps("people", steps)
    project.split("people")
    return project.train(model="logistic")


def as_file(project, run, rows: pl.DataFrame, folder) -> list:
    """The answers for a file that holds these rows."""
    rows.write_csv(folder / "shown.csv")
    project.predict(run, folder / "shown.csv", folder / "of-file.csv", output="probability")
    return pl.read_csv(folder / "of-file.csv")[:, -1].to_list()


def of_table(project, run, table, folder, **options):
    found = project.predict(run, table, folder / "of-table.csv", output="probability", **options)
    return pl.read_csv(folder / "of-table.csv")[:, -1].to_list(), found


def test_own_fixes_count(project, new, tmp_path):
    run = model_with(project, [])
    project.add(new, "new")
    before, said = of_table(project, run, "new", tmp_path, run_key="a")
    assert not any("fixes" in n for n in said["notes"])
    project.steps("new", [{"op": "derive", "name": "income", "formula": "0 * income"}])
    after, said = of_table(project, run, "new", tmp_path, run_key="a")
    assert not said["unchanged"]  # the same request, but another table
    assert after != before
    assert after == as_file(project, run, project.frame("new"), tmp_path)
    assert "new was read with its own fixes, as the Data page shows it." in said["notes"]
    project.steps("new", [])
    again, said = of_table(project, run, "new", tmp_path, run_key="a")
    assert again == before and not said["unchanged"]


def test_the_same_fixes_are_made_once(project, new, tmp_path):
    run = model_with(project, [TEN])
    project.add(new, "new")
    before, _ = of_table(project, run, "new", tmp_path)
    project.steps("new", [TEN])
    after, said = of_table(project, run, "new", tmp_path)
    assert after == before and not any("fixes" in n for n in said["notes"])


def test_the_same_fixes_and_one_more(project, new, tmp_path):
    run = model_with(project, [TEN, CITY])
    project.add(new, "new")
    project.steps("new", [TEN, {"op": "derive", "name": "age", "formula": "age + 20"}])
    got, said = of_table(project, run, "new", tmp_path)
    rows = pl.read_csv(new).with_columns(pl.col("age") + 20)
    assert got == pytest.approx(as_file(project, run, rows, tmp_path)) and said["notes"]


def test_a_repair_that_both_have_and_one_after_it(project, new, tmp_path):
    run = model_with(project, [OLD])
    pl.read_csv(new).with_columns(
        income=pl.when(pl.col("id") % 5 == 0).then(-99.0).otherwise("income")
    ).write_csv(new)
    project.add(new, "new")
    more = {"op": "derive", "name": "income", "formula": "if_else(is_missing(income), 30, income)"}
    project.steps("new", [OLD, more])
    got, _ = of_table(project, run, "new", tmp_path)
    assert got == as_file(project, run, project.frame("new"), tmp_path)


def test_fixes_that_would_be_made_twice_are_refused(project, new, tmp_path):
    run = model_with(project, [TEN])
    project.add(new, "new")
    late = {"op": "derive", "name": "income", "formula": "if_else(income > 500, 0, income)"}
    project.steps("new", [TEN, late])
    with pytest.raises(PipelineError, match="has fixes that the model makes itself"):
        of_table(project, run, "new", tmp_path)


def test_a_fix_after_a_shared_one_that_the_model_changes_further(project, new, tmp_path):
    """The model has one more fix for income, so what it reads cannot be compared with what the table shows."""
    run = model_with(
        project, [TEN, {"op": "derive", "name": "income", "formula": "if_else(income > 2000, None, income)"}]
    )
    pl.read_csv(new).with_columns(
        income=pl.when(pl.col("id") % 5 == 0).then(None).otherwise("income")
    ).write_csv(new)
    project.add(new, "new")
    fill = {"op": "fill", "columns": ["income"], "value": "300"}
    project.steps("new", [TEN, fill])
    with pytest.raises(PipelineError, match="It also has others: fill blanks in income with 300"):
        of_table(project, run, "new", tmp_path)
    project.steps("new", [fill, TEN])  # here the fill does come first
    got, _ = of_table(project, run, "new", tmp_path)
    rows = pl.read_csv(new).with_columns(pl.col("income").fill_null(300))
    assert got == as_file(project, run, rows, tmp_path)


def test_a_shared_fix_made_twice_or_in_another_order(project, new, tmp_path):
    most = {"op": "derive", "name": "income", "formula": "if_else(income > 500, 500, income)"}
    run = model_with(project, [TEN, most])
    project.add(new, "new")
    project.steps("new", [TEN, TEN, most])
    got, said = of_table(project, run, "new", tmp_path)
    rows = pl.read_csv(new).with_columns(pl.col("income") * 10)
    assert got == as_file(project, run, rows, tmp_path)
    assert any("with its own fixes" in n for n in said["notes"])
    for steps in ([most, TEN], [TEN, most, TEN]):
        project.steps("new", steps)
        with pytest.raises(PipelineError, match="has fixes that the model makes itself"):
            of_table(project, run, "new", tmp_path)
    project.steps("new", [CITY, TEN, most])  # one of its own, and the others in the order of the model
    of_table(project, run, "new", tmp_path)


def test_a_fix_on_a_column_that_the_model_makes(project, new, tmp_path):
    load = {"op": "derive", "name": "load", "formula": "income / age"}
    run = model_with(project, [load])
    project.add(new, "new")
    project.steps("new", [load])
    same, _ = of_table(project, run, "new", tmp_path)
    for more in ("load * 2", "if_else(load > 1, 1, load)", "age"):
        project.steps("new", [load, {"op": "derive", "name": "load", "formula": more}])
        with pytest.raises(PipelineError, match="It also has others: new column load"):
            of_table(project, run, "new", tmp_path)
    project.steps("new", [{"op": "derive", "name": "load", "formula": "age"}])
    with pytest.raises(PipelineError, match="gives load other values than the model"):
        of_table(project, run, "new", tmp_path)
    project.steps("new", [{"op": "derive", "name": "load", "formula": "age"}, load])  # the last one counts
    assert of_table(project, run, "new", tmp_path)[0] == same


def test_a_fix_that_the_model_learned_with_and_does_not_need(project, new, tmp_path):
    """The model keeps only the steps that its inputs need, but the new table may have all of them."""
    load = {"op": "derive", "name": "load", "formula": "income / age"}
    most = {"op": "derive", "name": "income", "formula": "min(income, 25)"}
    project.roles("people", income="ignore")
    run = model_with(project, [load, most])
    assert [s["name"] for s in Scorer(project.store.path / "runs" / run["id"]).spec["steps"]] == ["load"]
    project.add(new, "new")
    plain, _ = of_table(project, run, "new", tmp_path)
    for steps in ([load, most], [load], [most]):  # `most` came after `load` when the model learned
        project.steps("new", steps)
        got, said = of_table(project, run, "new", tmp_path)
        assert got == plain and not any("fixes" in n for n in said["notes"]), steps
    older = {"op": "derive", "name": "age", "formula": "age + 20"}
    project.steps("new", [older, load, most])
    got, _ = of_table(project, run, "new", tmp_path)
    project.steps("new", [older, load])
    assert got == of_table(project, run, "new", tmp_path)[0] != plain
    project.steps("new", [most, load])  # another order gives another load
    got, _ = of_table(project, run, "new", tmp_path)
    assert got == as_file(project, run, project.frame("new"), tmp_path) != plain


def test_a_fix_that_the_model_overwrites_and_the_table_ends_with(project, new, tmp_path):
    load = {"op": "derive", "name": "load", "formula": "income / age"}
    most = {"op": "derive", "name": "load", "formula": "min(load, 1)"}
    run = model_with(project, [load, most, load])
    project.add(new, "new")
    project.steps("new", [load, load, most])
    with pytest.raises(PipelineError, match="fixes that the model makes itself"):
        of_table(project, run, "new", tmp_path)


def test_own_code_that_writes_a_column_of_the_model(project, new, tmp_path):
    run = model_with(project, [{"op": "derive", "name": "load", "formula": "income / age"}])
    project.add(new, "new")
    (project.store.path / "steps.py").write_text(
        "import polars as pl\n\ndef own(df):\n    return df.with_columns(load=pl.col('age') * 1.0)\n"
    )
    project.allow_code()
    project.steps("new", [{"op": "python", "function": "own"}])
    with pytest.raises(PipelineError, match=r"gives load other values than the model.*itself: .*own"):
        of_table(project, run, "new", tmp_path)


def test_a_copy_with_the_fixes_of_the_model_in_it(project, new, tmp_path):
    run = model_with(project, [TEN, CITY])
    project.add(new, "new")
    project.steps("new", [TEN])
    project.save_copy("new", "copy")
    with pytest.raises(PipelineError, match=r"is a copy of new and has fixes .* Predict from new instead"):
        of_table(project, run, "copy", tmp_path)
    project.steps("new", [CITY])  # made twice, this one changes nothing
    project.save_copy("new", "labels")
    want, _ = of_table(project, run, "new", tmp_path)
    assert of_table(project, run, "labels", tmp_path)[0] == want


def test_rows_that_own_fixes_leave_out(project, new, tmp_path):
    adults = {"op": "filter", "formula": "age >= 40"}
    run = model_with(project, [adults])
    project.add(new, "new")
    all_rows, said = of_table(project, run, "new", tmp_path)
    assert len(all_rows) == 80
    project.steps("new", [adults])  # as for the rows it learned from: every new row gets an answer
    assert of_table(project, run, "new", tmp_path)[0] == all_rows
    project.steps("new", [adults, {"op": "filter", "formula": "city == 'Rome'"}])
    got, said = of_table(project, run, "new", tmp_path)
    romans = pl.read_csv(new)["city"].eq("Rome").to_list()
    assert got == [a for a, r in zip(all_rows, romans, strict=True) if r]
    assert any(f"The {80 - len(got)} row(s) that they leave out have no answer" in n for n in said["notes"])
    project.steps("new", [{"op": "filter", "formula": "age > 900"}])
    with pytest.raises(PipelineError, match="leave out all of its rows"):
        of_table(project, run, "new", tmp_path)


@pytest.mark.parametrize(
    "less",
    [
        {"op": "filter", "formula": "pay < 60"},
        {"op": "drop_missing", "columns": ["pay"]},
        {"op": "dedupe", "columns": ["pay"]},
    ],
    ids=lambda s: s["op"],
)
def test_every_row_gets_an_answer_when_the_model_learned_without_some(project, new, tmp_path, less):
    """Also when the column that decides has another name now and is no input."""
    names = [{"op": "rename", "names": {"income": "salary"}}, {"op": "rename", "names": {"salary": "pay"}}]
    project.steps("people", [*names, less])
    project.roles("people", pay="ignore")
    project.split("people")
    run = project.train(model="logistic")
    rows = pl.read_csv(new).with_columns(pl.when(pl.col("id") % 5 > 0).then("income"))
    rows.write_csv(tmp_path / "some.csv")
    project.add(tmp_path / "some.csv", "some")
    plain, _ = of_table(project, run, "some", tmp_path)
    project.steps("some", [*names, less])
    got, said = of_table(project, run, "some", tmp_path)
    assert got == plain and len(got) == 80 and not any("fixes" in n for n in said["notes"])


def test_a_column_that_a_formula_makes_and_one_with_a_new_name(project, new, tmp_path):
    run = model_with(project, [])
    rows = pl.read_csv(new)
    want = as_file(project, run, rows, tmp_path)
    rows.with_columns(half=pl.col("income") / 2).drop("income").rename({"age": "years"}).write_csv(new)
    project.add(new, "new")
    names = {"op": "rename", "names": {"years": "age"}}
    made = {"op": "derive", "name": "income", "formula": "half * 2"}
    project.steps("new", [names, made])
    assert renames_missing(project, "new", run) == []
    assert of_table(project, run, "new", tmp_path)[0] == pytest.approx(want)
    project.steps("new", [{**made, "name": "pay"}])
    got, _ = of_table(project, run, "new", tmp_path, rename={"pay": "income", "years": "age"})
    assert got == pytest.approx(want)


def renames_missing(project, table, run):
    return actions.missing_columns(project.store, table, run=run["id"])["missing"]


def test_a_formula_that_takes_an_older_name(project, new, tmp_path):
    run = model_with(project, [])
    project.add(new, "new")
    project.steps(
        "new",
        [
            {"op": "rename", "names": {"income": "raw"}},
            {"op": "derive", "name": "income", "formula": "raw + 100"},
        ],
    )
    rows = pl.read_csv(new).with_columns(pl.col("income") + 100)
    assert of_table(project, run, "new", tmp_path)[0] == pytest.approx(as_file(project, run, rows, tmp_path))


def test_dates_in_the_way_that_the_user_said(tmp_path, project, new):
    project.split("people")
    run = project.train(model="logistic", features=["age", "day"])
    rows = pl.read_csv(new, try_parse_dates=True).with_columns(day=pl.lit("03/04/2024"))
    want = as_file(project, run, rows.with_columns(day=pl.lit("2024-04-03")), tmp_path)
    rows.write_csv(new)
    project.add(new, "new")
    project.types("new", day="date_dmy")
    assert of_table(project, run, "new", tmp_path)[0] == want


def test_labels_keep_their_writing(tmp_path, project, new):
    """A fix of one column must not change how the others are written."""
    project.types("people", branch="category")
    run = model_with(project, [])
    project.add(new, "new")
    project.types("new", branch="number")
    project.steps("new", [{"op": "derive", "name": "age", "formula": "age + 0"}])
    want = as_file(project, run, pl.read_csv(new), tmp_path)
    assert of_table(project, run, "new", tmp_path)[0] == want


def test_every_door(project, new, tmp_path):
    run = model_with(project, [CITY])
    project.register(run, "stay")
    project.add(new, "new")
    project.steps("new", [{"op": "derive", "name": "income", "formula": "income / 100"}])
    shown = pl.read_csv(new).with_columns(pl.col("income") / 100)
    want = pytest.approx(as_file(project, run, shown, tmp_path))
    store = project.store
    # the page, HTTP and assistants
    done = actions.score(store, source="new", name="page.csv", model="stay@1", output="probability")
    assert pl.read_csv(done["path"])[:, -1].to_list() == want and "own fixes" in " ".join(done["notes"])
    # watching: the same as for a file with the shown rows
    project.add(tmp_path / "shown.csv", "flat")
    drifts = [project.drift("stay@1", t, min_rows=20) for t in ("new", "flat")]
    assert drifts[0]["columns"] == drifts[1]["columns"]
    assert "with its own fixes" in drifts[0]["read"] and "read" not in drifts[1]
    # reasons for one row and for many
    one = [insight.explain_row(store, run["id"], table=t, row=3) for t in ("new", "flat")]
    assert one[0]["prediction"] == pytest.approx(one[1]["prediction"])
    # comparing versions, corrections and outcomes all read rows here
    scorer = Scorer(registry.resolve(store, "stay@1"), "stay@1")
    with registry.rows_for(store, scorer, "new") as lf:
        assert lf.collect()["income"].to_list() == pytest.approx(shown["income"].to_list())
    with registry.open_rows(store, "new", wanted=["income"]) as lf:
        assert lf.collect()["income"].to_list() == pytest.approx(shown["income"].to_list())


def test_what_happened_is_read_as_shown(project, new, tmp_path):
    run = model_with(project, [])
    project.register(run, "stay")
    codes = people(80, seed=5).with_columns(left=pl.col("left").replace({"yes": "1", "no": "2"}))
    codes.write_csv(new)
    project.add(new, "new")
    project.types("new", left="category")
    project.steps("new", [{"op": "replace", "column": "left", "values": {"1": "yes", "2": "no"}}])
    scorer = Scorer(registry.resolve(project.store, "stay@1"), "stay@1")
    with registry.open_rows(project.store, "new", None, ["id", "left"], scorer) as lf:
        assert lf.collect()["left"].to_list() == people(80, seed=5)["left"].to_list()


def test_an_export_repeats_it(project, new, tmp_path):
    import subprocess
    import sys

    run = model_with(project, [CITY])
    project.add(new, "new")
    project.steps(
        "new",
        [
            {"op": "rename", "names": {"age": "years"}},
            {"op": "derive", "name": "income", "formula": "income / 100"},
        ],
    )
    folder = tmp_path / "out"
    project.export(run, folder, score_table="new", output="probability")
    subprocess.run([sys.executable, "run.py"], cwd=folder, check=True, capture_output=True)
    assert (folder / "predictions.csv").read_bytes() == (folder / "expected-predictions.csv").read_bytes()


def test_a_forecast_starts_from_the_shown_history(tmp_path):
    days = pl.date_range(pl.date(2024, 1, 1), pl.date(2024, 5, 29), eager=True)
    table = pl.DataFrame({"day": days, "sold": [100.0 + i % 7 * 10 for i in range(len(days))]})
    table.write_csv(tmp_path / "sales.csv")
    p = lc.create(tmp_path / "shop", task="forecasting")
    p.add(tmp_path / "sales.csv")
    p.roles("sales", sold="target", day="time")
    p.split("sales", horizon=7)
    run = p.train("last_value")
    p.add(tmp_path / "sales.csv", "later")
    before = forecasting.forecast_view(p.store, "later", run=run["id"])
    p.steps("later", [{"op": "derive", "name": "sold", "formula": "sold * 2"}])
    after = forecasting.forecast_view(p.store, "later", run=run["id"])
    p.predict(run, "later", tmp_path / "f.csv")
    assert any("own fixes" in n for n in after["notes"]) and not any(
        "own fixes" in n for n in before["notes"]
    )
    assert pl.read_csv(tmp_path / "f.csv")["sold"].min() >= 199


def test_rows_under_way_under_another_name_or_by_a_formula(tmp_path):
    import numpy as np

    rng = np.random.default_rng(0)
    size, time = rng.normal(0, 1, 300), rng.exponential(20, 300).round(1) + 0.1
    table = pl.DataFrame(
        {"id": range(300), "size": size, "months": time, "gone": rng.choice(["yes", "no"], 300)}
    )
    table.write_csv(tmp_path / "all.csv")
    p = lc.create(tmp_path / "way", task="survival")
    p.add(tmp_path / "all.csv")
    p.roles("all", id="id", months="target", gone="event")
    p.split("all", positive="yes")
    run = p.train("cox")
    now = table.drop("gone").head(40)
    now.rename({"months": "so far"}).write_csv(tmp_path / "now.csv")
    now.rename({"months": "there"}).write_csv(tmp_path / "named.csv")
    now.with_columns(weeks=pl.col("months") * 4).drop("months").write_csv(tmp_path / "made.csv")
    for name in ("now", "named", "made"):
        p.add(tmp_path / f"{name}.csv")
    p.rename("named", {"there": "so far"})
    p.steps("made", [{"op": "derive", "name": "so far", "formula": "weeks / 4"}])
    answers = []
    for name in ("now", "named", "made"):
        p.predict(run, name, tmp_path / "s.csv", since="so far", ahead=5)
        answers.append(pl.read_csv(tmp_path / "s.csv")[:, 1].to_list())
    assert answers[1] == pytest.approx(answers[0]) and answers[2] == pytest.approx(answers[0])


def test_original_tables_of_the_project_count_their_own_fixes(tmp_path):
    from test_originals import new_files, patients, visits

    p = lc.create(tmp_path / "clinic", task="classification")
    first = patients(300)
    first.write_csv(tmp_path / "patients.csv")
    visits(first["id"]).write_csv(tmp_path / "visits.csv")
    p.add(tmp_path / "patients.csv")
    p.add(tmp_path / "visits.csv")
    p.steps("visits", [{"op": "filter", "formula": "pain > 0"}])
    p.combine("patients", "visits", save="all", on="id")
    p.roles("all", ill="target", id="id")
    p.split("all")
    run = p.train("logistic")
    files = new_files(tmp_path / "new")
    p.add(files["patients"], "p2")
    p.add(files["visits"], "v2")

    def answers(sources):
        done = p.predict(run, sources, tmp_path / "o.csv", output="probability")
        return pl.read_csv(tmp_path / "o.csv"), done["notes"]

    given = {"patients": "p2", "visits": "v2"}
    plain, _ = answers(given)
    p.steps("v2", [{"op": "filter", "formula": "pain > 0"}])  # the model makes this one
    same, notes = answers(given)
    assert same.equals(plain) and not any("own fixes" in n for n in notes)
    p.steps("p2", [{"op": "derive", "name": "age", "formula": "age + 15"}])
    other, notes = answers(given)
    older = pl.read_csv(files["patients"]).with_columns(pl.col("age") + 15)
    older.write_csv(tmp_path / "older.csv")
    want, _ = answers({**files, "patients": tmp_path / "older.csv"})
    assert other[:, -1].to_list() == pytest.approx(want[:, -1].to_list())
    assert other[:, -1].to_list() != plain[:, -1].to_list() and any(
        "p2 was read with its own" in n for n in notes
    )
    # Rows of the other table get no answer themselves, so nothing is said of answers that they lack.
    p.steps("v2", [{"op": "filter", "formula": "pain > 5"}])
    fewer, notes = answers(given)
    assert fewer.height == plain.height
    assert "v2 was read with its own fixes, as the Data page shows it." in notes
    p.steps("v2", [{"op": "filter", "formula": "pain > 1000"}])
    with pytest.raises(PipelineError, match="finds anything in visits"):
        answers(given)
