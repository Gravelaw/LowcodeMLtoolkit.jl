"""Filling blanks from other rows of the table, and finding the columns that hold a value such as 99."""

import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import data
from lowcodeml.actions import set_task
from lowcodeml.data import guessed
from lowcodeml.forecasting import history_plan
from lowcodeml.portable import PipelineError, apply_steps
from lowcodeml.report import step_words
from lowcodeml.training import scoring_plan

VISITS = pl.DataFrame(
    {
        "who": ["b", "a", "a", "b", "a", None, "a", "b"],
        "day": [2, 3, 1, 1, 2, 5, None, 3],
        "weight": [None, 80, 70, None, None, None, None, 60],
        "arm": [None, "left", "right", "left", None, None, None, "left"],
    }
)


def fill(df=VISITS, **step) -> list:
    (name,) = step.setdefault("columns", ["weight"])
    return apply_steps(df, [{"op": "fill", **step}])[0][name].to_list()


BY_VISIT = {"within": ["who"], "order": "day"}


@pytest.mark.parametrize(
    ("step", "expected"),
    [
        # A row without a person or a day has no place among the others, so it stays blank.
        ({"how": "forward", **BY_VISIT}, [None, 80, 70, None, 70, None, None, 60]),
        ({"how": "backward", **BY_VISIT}, [60, 80, 70, 60, 80, None, None, 60]),
        ({"how": "between", **BY_VISIT}, [None, 80, 70, None, 75, None, None, 60]),
        ({"how": "forward"}, [None, 80, 70, 70, 70, 70, 70, 60]),  # in the order of the table
        ({"how": "between"}, [None, 80, 70, 68, 66, 64, 62, 60]),
        ({"how": "mean"}, [70, 80, 70, 70, 70, 70, 70, 60]),
        ({"how": "mean", "within": ["who"]}, [60, 80, 70, 60, 75, None, 75, 60]),
        ({"how": "median", "within": ["who"]}, [60, 80, 70, 60, 75, None, 75, 60]),
        ({"how": "forward", "columns": ["arm"], **BY_VISIT}, ["left", "left", "right", "left", "right", None, None, "left"]),
        ({"how": "common", "columns": ["arm"]}, ["left", "left", "right", *["left"] * 5]),
    ],
)  # fmt: skip
def test_blanks_get_values_from_other_rows(step, expected):
    assert fill(**step) == expected


def test_ties_dates_and_the_order_of_the_table():
    same_day = pl.DataFrame({"day": [1, 1, 1], "x": [5, None, 7]})
    assert fill(same_day, columns=["x"], how="forward", order="day") == [5, 5, 7]
    dates = VISITS.with_columns(pl.date(2024, 1, pl.col("day")).alias("day"))
    assert fill(dates, how="between", **BY_VISIT)[4] == 75
    tied = pl.DataFrame({"x": ["b", "a", None]})
    assert fill(tied, columns=["x"], how="common") == ["b", "a", "a"]
    done, log = apply_steps(VISITS, [{"op": "fill", "columns": ["weight"], "how": "forward", **BY_VISIT}])
    assert done.columns == VISITS.columns and done["day"].equals(VISITS["day"])
    assert log[0]["after"] == VISITS.height


def test_what_cannot_be_filled_says_so():
    for how in ("mean", "median", "between"):
        with pytest.raises(PipelineError, match="does not hold numbers"):
            fill(columns=["arm"], how=how)
    dates = VISITS.with_columns(pl.date(2024, 1, pl.col("day")).alias("day"), yes=pl.col("day") > 1)
    for column in ("day", "yes"):  # neither may turn into a number
        with pytest.raises(PipelineError, match="does not hold numbers"):
            fill(dates, columns=[column], how="mean")
    with pytest.raises(PipelineError, match="holds text"):
        fill(how="forward", order="arm")
    with pytest.raises(PipelineError, match="No column named nobody"):
        fill(how="forward", within=["nobody"])


@pytest.fixture
def study(tmp_path):
    VISITS.write_csv(tmp_path / "visits.csv")
    p = lc.create(tmp_path / "study", task="analysis")
    p.add(tmp_path / "visits.csv")
    return p


def test_a_step_is_previewed_saved_and_checked(study):
    step = {"op": "fill", "columns": ["weight"], "how": "mean", "within": ["who"]}
    seen = study.preview_step("visits", step)
    assert seen["changed"] == [{"column": "weight", "rows": 4}] and seen["still_blank"] == 1
    assert study.store.table_entry("visits")["steps"] == []
    study.steps("visits", [step])
    assert study.frame("visits")["weight"].null_count() == 1

    for wrong, says in (
        ({"how": "magic"}, "how must be one of"),
        ({"how": "forward", "within": "who"}, "must be a list"),
        ({"how": "forward", "order": "weight"}, "cannot be filled by itself"),
        ({}, "needs the value"),
    ):
        with pytest.raises(PipelineError, match=says):
            study.steps("visits", [{"op": "fill", "columns": ["weight"], **wrong}])


def test_statistics_are_for_projects_without_models(tmp_path):
    """An average of all rows also knows the test rows, and a forecast cannot know what comes later."""
    VISITS.write_csv(tmp_path / "visits.csv")
    for task, refused in (
        ("classification", {"mean", "median", "common"}),
        ("forecasting", {"mean", "median", "common", "backward", "between"}),
    ):
        p = lc.create(tmp_path / task, task=task)
        p.add(tmp_path / "visits.csv")
        for how in ("forward", "backward", "between", "mean", "median", "common"):
            steps = [{"op": "fill", "columns": ["weight"], "how": how, **BY_VISIT}]
            if how in refused:
                with pytest.raises(PipelineError, match="test rows" if how[0] in "mc" else "later rows"):
                    p.steps("visits", steps)
            else:
                p.steps("visits", steps)


def test_a_model_repeats_the_fill_with_the_columns_it_needs(tmp_path):
    steps = [
        {"op": "derive", "name": "when", "formula": "day * 2"},
        {"op": "fill", "columns": ["weight", "arm"], "how": "forward", "within": ["who"], "order": "when"},
    ]
    types = {"who": "text", "day": "number", "weight": "number", "arm": "text", "y": "yes/no"}
    for inputs, kept in (
        scoring_plan(steps, {"weight"}, types, "y"),
        history_plan(steps, {"weight"}, types),
    ):
        assert set(inputs) == {"who", "day", "weight"}
        assert kept == [steps[0], {**steps[1], "columns": ["weight"]}]
    average = [{"op": "fill", "columns": ["weight"], "how": "mean"}]  # not the average of the rows to score
    assert apply_steps(VISITS, average, scoring=True)[0].equals(VISITS)

    rows = range(200)
    df = pl.DataFrame(
        {
            "who": [i // 5 for i in rows],
            "day": [i % 5 for i in rows],
            "weight": [None if i % 5 in (2, 3) else float(i // 5 % 7) for i in rows],
            "y": ["yes" if i // 5 % 7 > 3 else "no" for i in rows],
        }
    )
    df.write_csv(tmp_path / "t.csv")
    p = lc.create(tmp_path / "p", task="classification")
    p.add(tmp_path / "t.csv")
    p.roles("t", y="target", who="ignore", day="ignore")
    p.steps("t", [{"op": "fill", "columns": ["weight"], "how": "forward", **BY_VISIT}])
    p.split("t")
    p.train("logistic")
    p.predict(1, "t", tmp_path / "out.csv", output="probability")
    given = pl.read_csv(tmp_path / "out.csv")
    chance = given.columns[-1]
    # Each patient has one weight, so with the filled one every row of a patient gets the same answer.
    assert (
        given.with_columns(who=pl.Series(rows) // 5)
        .group_by("who")
        .agg(pl.col(chance).n_unique())[chance]
        .max()
        == 1
    )
    p.add(tmp_path / "t.csv", name="again")
    row = p.explain_row(1, row=13, table="again")
    assert row["contributions"][0]["value"] == 2


def test_the_columns_that_hold_a_value(tmp_path):
    rows = range(100)
    pl.DataFrame(
        {
            "grade": [99 if i < 7 else 1 + i % 4 for i in rows],
            "age": [28 + i % 72 for i in rows],
            "born": [f"{'1900' if i == 0 else 1990 + i % 9}-01-01" for i in rows],
            "note": ["99" if i < 3 else f"text {i % 5}" for i in rows],
            "other": [i % 3 for i in rows],
            "made": ["yes" if i % 2 else "no" for i in rows],
        }
    ).write_csv(tmp_path / "t.csv")
    p = lc.create(tmp_path / "p", task="analysis")
    p.add(tmp_path / "t.csv")
    found = p.find_values("t", ["99", "nobody"])["columns"]
    assert found == [
        {"column": "grade", "rows": 7, "low": 1, "high": 4, "apart": True},
        {"column": "age", "rows": 1, "low": 28, "high": 98, "apart": False},  # a real age
        {"column": "note", "rows": 3},
    ]
    (born,) = p.find_values("t", ["1900-01-01"])["columns"]
    assert born["column"] == "born" and born["apart"] and born["low"].startswith("1990-01-01")
    assert p.find_values("t", ["12345"])["columns"] == []


ROUNDS = pl.DataFrame(
    {
        "site": ["n", "n", "s", "n", "n", "s", "n"],
        "who": [1, 1, 1, 1, 1, 1, None],
        "year": [2, 1, 1, 1, 2, 1, 1],
        "visit": [1, 2, 2, 1, 2, 1, 3],
        "weight": [None, None, None, 60, 90, 50, None],
        "pulse": [None, 72, 80, None, 75, None, None],
    }
)


def test_several_columns_say_whose_rows_they_are_and_which_comes_first():
    """Person 1 of the north is not person 1 of the south, and visit 1 of year 2 comes after visit 2 of year 1."""
    by = {"within": ["site", "who"], "order": ["year", "visit"]}
    done, _ = apply_steps(ROUNDS, [{"op": "fill", "columns": ["weight", "pulse"], "how": "forward", **by}])
    assert done["weight"].to_list() == [60, 60, 50, 60, 90, 50, None]
    assert done["pulse"].to_list() == [72, 72, 80, None, 75, None, None]
    # Years and visits have no common unit, so every row in between is one step of the line.
    assert fill(ROUNDS, how="between", **by) == [80, 70, None, 60, 90, 50, None]
    assert fill(ROUNDS, how="forward", **by | {"order": ["visit", "year"]}) == [60, 60, 50, 60, 90, 50, None]
    assert fill(ROUNDS, how="backward", **by) == [90, 90, None, 60, 90, 50, None]
    one = fill(VISITS, how="between", within=["who"], order=["day"])
    assert one == fill(VISITS, how="between", **BY_VISIT)
    with pytest.raises(PipelineError, match="'site' holds text"):
        fill(ROUNDS, how="forward", order=["year", "site"])


def test_a_fact_is_taken_from_any_row_of_the_same_one(study):
    """A blank stays when nobody knows, or when two rows disagree. Nothing comes from somebody else."""
    df = pl.DataFrame(
        {
            "who": [1, 1, 2, 2, 2, 3, None, 4, 4],
            "sex": [None, "f", "m", None, "f", None, None, "m", None],
            "born": [1950, None, None, 1960, 1960, None, None, None, None],
        }
    )
    assert fill(df, columns=["sex"], how="same", within=["who"]) == [
        "f",
        "f",
        "m",
        None,
        "f",
        None,
        None,
        "m",
        "m",
    ]
    assert fill(df, columns=["born"], how="same", within=["who"]) == [
        1950,
        1950,
        1960,
        1960,
        1960,
        *[None] * 4,
    ]
    with pytest.raises(PipelineError, match="Say in `within`"):
        fill(df, columns=["sex"], how="same")
    step = {"op": "fill", "columns": ["arm"], "how": "same", "within": ["who"]}
    seen = study.preview_step("visits", step)
    assert seen["changed"] == [{"column": "arm", "rows": 1}]  # b was always in the left arm, a in both
    assert seen["still_blank"] == 3 and seen["disagree"] == 2
    assert step_words(step) == "fill blanks in arm with the one known value of the same who"
    with pytest.raises(PipelineError, match="Say in `within`"):
        study.steps("visits", [step | {"within": []}])


def test_filling_by_statistics_knows_which_rows_belong_together(tmp_path):
    VISITS.rename({"who": "patient_id"}).write_csv(tmp_path / "visits.csv")
    p = lc.create(tmp_path / "p", task="classification")
    p.add(tmp_path / "visits.csv")
    assert p.suggest_fills("visits")["repeats"] == ["patient_id"]


def test_a_step_with_several_columns_is_checked_and_told(study):
    step = {"op": "fill", "columns": ["weight"], "how": "forward", "within": ["who"], "order": ["day", "arm"]}
    assert "of the same who, by day, then arm" in step_words(step)
    with pytest.raises(PipelineError, match="order must be a column name or a list"):
        study.steps("visits", [step | {"order": {"day": 1}}])
    with pytest.raises(PipelineError, match="weight cannot be filled by itself"):
        study.steps("visits", [step | {"order": ["day", "weight"]}])


def test_one_calculation_over_many_columns_of_a_row():
    df = pl.DataFrame({"a": [1, None, None], "b b": [2.5, 4, None], "c": ["x", None, None]})
    steps = [
        {"op": "derive", "name": name, "formula": f"{name}(a, [b b])"}
        for name in ("total", "average", "filled")
    ]
    done = apply_steps(df, [*steps, {"op": "derive", "name": "any", "formula": "filled(a, c)"}])[0]
    assert done["total"].to_list() == [3.5, 4, None]  # not 0: nothing was measured
    assert done["average"].to_list() == [1.75, 4, None]
    assert done["filled"].to_list() == [2, 1, 0] and done["any"].to_list() == [2, 0, 0]


@pytest.mark.parametrize("model", ["xgboost", "neural_network", "custom_network"])
def test_everything_after_the_fills_works_with_every_kind_of_model(tmp_path, request, model):
    """Trees and networks get the same filled table, and every step after training takes either."""
    if model == "custom_network":
        request.getfixturevalue("torch")
    elif model == "xgboost":
        pytest.importorskip("xgboost")
    rows = range(400)
    pl.DataFrame(
        {
            "site": ["n" if i % 2 else "s" for i in rows],
            "who": [i // 8 for i in rows],
            "year": [1 + i // 4 % 2 for i in rows],
            "visit": [i // 2 % 2 for i in rows],
            "weight": [None if i // 2 % 4 in (1, 2) else 50.0 + i // 8 % 7 + 3 * (i % 2) for i in rows],
            "pulse": [None if i % 5 == 0 else 60.0 + i % 11 for i in rows],
            "y": ["yes" if i // 8 % 7 + 3 * (i % 2) > 4 else "no" for i in rows],
        }
    ).write_csv(tmp_path / "t.csv")
    p = lc.create(tmp_path / "p", task="classification")
    p.add(tmp_path / "t.csv")
    p.roles("t", y="target", who="ignore", year="ignore", visit="ignore")
    by = {"within": ["site", "who"], "order": ["year", "visit"]}
    p.steps(
        "t",
        [
            {"op": "fill", "columns": ["weight", "pulse"], "how": "forward", **by},
            {"op": "derive", "name": "both", "formula": "average(weight, pulse)"},
        ],
    )
    p.split("t", folds=3)
    params = {}
    if model == "custom_network":
        p.save_network("first", p.network("simple"))
        params = {"network": "first", "max_epochs": 25}
    run = p.train(model, params=params)
    assert run["summary"]["roc_auc"]["mean"] > 0.75
    assert {f["feature"] for f in p.importance(run)["features"]} >= {"weight", "both"}
    assert p.explain_row(run, row=13)["contributions"]
    assert p.explain_rows(run, rows=20) and p.partial_dependence(run, "weight") and p.slices(run, "site")
    assert p.predict(run, "t", tmp_path / "out.csv")["rows"] == 400
    p.register(run, "winner")
    assert p.final_evaluation(run, by="me")
    assert p.drift("winner@1", "t")
    assert p.compare(run, p.train("logistic"))


def filled_study(tmp_path) -> lc.Project:
    """A project that explored first: blanks in two columns are filled with a value from all rows."""
    rows = {
        "age": [None if i % 9 == 0 else 20 + i % 50 for i in range(200)],
        "arm": [None if i % 11 == 0 else "ab"[i % 2] for i in range(200)],
        "ill": ["yes" if i % 3 else "no" for i in range(200)],
    }
    pl.DataFrame(rows).write_csv(tmp_path / "people.csv")
    p = lc.create(tmp_path / "study")
    p.add(tmp_path / "people.csv")
    p.steps(
        "people",
        [
            {"op": "fill", "columns": ["age"], "how": "mean"},
            {"op": "filter", "formula": "age > 21"},
            {"op": "fill", "columns": ["arm"], "how": "common"},
        ],
    )
    return p


def test_a_filled_table_does_not_stop_a_project_from_predicting(tmp_path):
    p = filled_study(tmp_path)
    p.add(tmp_path / "people.csv", name="other")
    for task in ("regression", "forecasting", "survival", "classification"):
        set_task(p.store, task)
    assert len(p.store.table_entry("people")["steps"]) == 3
    p.roles("other", ill="target")
    p.split("other")  # the filled table is none of its business

    p.roles("people", ill="target")
    with pytest.raises(PipelineError, match="age, arm are filled from rows") as error:
        p.split("people")
    assert error.value.code == "fills"
    with pytest.raises(PipelineError, match="test rows"):  # a new one is still refused
        p.steps("people", [{"op": "fill", "columns": ["age"], "how": "median"}])

    kept, said = p.split("people", move_fills=True)["warnings"]  # and nothing about the fills
    assert kept.startswith("40 of the 40 test rows of other are in this table too")
    assert (
        "test rows are the same as a row that models learn from" in said
    )  # 200 people of 50 ages, no more to say
    entry = p.store.table_entry("people")
    assert [s["op"] for s in entry["steps"]] == ["filter"]
    assert entry["prep"]["columns"] == {
        "age": {"numeric_missing": "mean"},
        "arm": {"label_missing": "common"},
    }
    spec = p.train("logistic")["spec"]
    assert spec["prep"]["columns"] == entry["prep"]["columns"]


def test_moving_a_fill_keeps_what_somebody_chose_and_leaves_the_target_alone(tmp_path):
    p = filled_study(tmp_path)
    p.steps("people", [{"op": "fill", "columns": ["age", "arm"], "how": "common"}])
    p.prep("people", {"columns": {"arm": {"label_missing": "own"}}, "scale": False})
    set_task(p.store, "regression")
    p.roles("people", age="target")
    made = p.split("people", move_fills=True)
    assert made["excluded"] == 23  # nobody knows the answer for these rows
    assert p.store.table_entry("people")["prep"] == {
        "columns": {"arm": {"label_missing": "own"}},
        "scale": "off",
    }


def test_a_table_made_from_a_filled_one_says_so(tmp_path):
    p = filled_study(tmp_path)
    p.save_copy("people", "cleaned")
    p.save_copy("cleaned", "cleaned again")
    p.save_query("SELECT age, ill FROM cleaned", "asked")
    p.save_query("SELECT ill FROM cleaned", "without")
    assert guessed(p.store, "cleaned again") == {"age": "mean", "arm": "common"}
    assert guessed(p.store, "asked") == {"age": "mean"}
    assert guessed(p.store, "without") == guessed(p.store, "people") == {}
    set_task(p.store, "classification")
    p.roles("cleaned again", ill="target", arm="ignore")
    (warning,) = p.split("cleaned again")["warnings"]
    assert warning.startswith("Blanks in age were filled from all rows before 'cleaned again' was made")


def test_a_copy_from_before_this_was_written_down(tmp_path, monkeypatch):
    p = filled_study(tmp_path)
    with monkeypatch.context() as old:
        old.setattr(data, "guessed", lambda *_, **__: {})
        p.save_copy("people", "cleaned")
        p.save_copy("cleaned", "again")
    assert "guessed" not in data.table_meta(p.store, "again")["source"]
    assert guessed(p.store, "again") == {"age": "mean", "arm": "common"}
