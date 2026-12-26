"""Filling blanks from other rows of the table, and finding the columns that hold a value such as 99."""

import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml.forecasting import history_plan
from lowcodeml.portable import PipelineError, apply_steps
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
