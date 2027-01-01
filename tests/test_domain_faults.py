"""Faults that trials with real tables of many fields found: results that were wrong without a word."""

from datetime import datetime, timedelta

import numpy as np
import polars as pl
import pytest
from test_models import spec_for

import lowcodeml as lc
from lowcodeml import actions, answers, data, pipelines, related, summary, training
from lowcodeml import portable as core
from lowcodeml.cli import main
from lowcodeml.portable import PipelineError
from lowcodeml.project import ACTOR


def _project(tmp_path, df, name="t", task="classification", **roles):
    tmp_path.mkdir(exist_ok=True)
    df.write_csv(tmp_path / f"{name}.csv")
    p = lc.create(tmp_path / "p", task=task)
    p.add(tmp_path / f"{name}.csv", name)
    if roles:
        p.roles(name, **roles)
    return p


def _rows(n=300, seed=0):
    rng = np.random.default_rng(seed)
    x = rng.normal(size=(n, 3)).round(4)
    y = np.where(x[:, 0] + rng.normal(size=n) > 0, "yes", "no")
    return pl.DataFrame({"a": x[:, 0], "b": x[:, 1], "c": x[:, 2], "y": y})


# ---- copies and numbers of rows


def test_copies_among_the_test_rows_are_told(tmp_path):
    df = _rows()
    p = _project(tmp_path, pl.concat([df, df.head(200)]).sample(fraction=1, shuffle=True, seed=1), y="target")
    split = p.split("t")
    test = p.frame("t", scope="all")  # both parts
    assert test.height == 500
    [said] = [w for w in split["warnings"] if "are the same as a row that models learn from" in w]
    assert "of 100 test rows" in said and 40 < int(said.split()[0]) < 90
    run = p.train("logistic")
    assert said in [c["text"] for c in summary.cautions(p.store, run)]
    p.steps("t", [{"op": "dedupe"}])
    assert not any("are the same as" in w for w in p.split("t")["warnings"])


@pytest.mark.parametrize("name", ["rownames", "row_number", "note"])
def test_a_column_that_counts_rows_hides_no_copies(tmp_path, name):
    df = _rows()
    df = pl.concat([df, df.head(100)]).with_row_index(name, offset=1)
    p = _project(tmp_path, df, y="target", **({"note": "ignore"} if name == "note" else {}))
    [found] = [f for f in p.suggest_cleaning("t")["found"] if f["kind"] == "repeated rows"]
    assert found["rows"] == 100 and found["text"].endswith(f"apart from {name}")
    seen = p.related_rows("t")
    assert seen["copies"] == 100 and seen["beside"] == [name]
    assert any("are the same as" in w for w in p.split("t")["warnings"])
    p.steps("t", found["steps"])
    assert p.related_rows("t")["copies"] == 0 and p.frame("t", scope="all").height == 300


OWN_NAMES = [
    "count",
    "counts",
    "len",
    "n",
    "told",
    "rows",
    "index",
    "value",
    "v",
    "h",
    "d",
    "s",
    "0",
    "1",
    "literal",
]


@pytest.mark.parametrize("apart", [True, False])
def test_columns_may_have_the_names_that_the_app_counts_with(tmp_path, apart):
    """Such as "count" and "n", which many tables have. Copies are found all the same."""
    rng = np.random.default_rng(1)
    df = _rows().with_columns(pl.Series(c, rng.integers(0, 9, 300)) for c in OWN_NAMES)
    df = pl.concat([df, df.head(60), df.head(60)]).sample(fraction=1, shuffle=True, seed=1)
    p = _project(tmp_path, df.with_row_index("nr", offset=1) if apart else df, y="target")
    [found] = [f for f in p.suggest_cleaning("t")["found"] if f["kind"] == "repeated rows"]
    assert found["rows"] == p.related_rows("t")["copies"] == 120
    assert any("are the same as" in w for w in p.split("t")["warnings"])


@pytest.mark.parametrize("name", OWN_NAMES)
def test_what_holds_still_may_have_such_a_name(tmp_path, name):
    rng = np.random.default_rng(1)
    school = np.repeat(np.arange(1, 61), 10)
    town = [f"town {v}" for v in rng.integers(0, 30, 61)[school]]
    df = pl.DataFrame({"schoolNR": school * 7, name: town, "ses": rng.normal(size=61).round(3)[school]})
    df = df.with_columns(
        iq=pl.Series(rng.normal(size=600).round(2)), y=pl.Series(rng.choice(["a", "b"], 600))
    )
    [asked] = _project(tmp_path, df, y="target").related_rows("t")["questions"]
    assert asked["column"] == "schoolNR" and name in asked["steady"]


@pytest.mark.parametrize("name", ["count", "rows", "sign"])
def test_amounts_in_two_currencies_may_have_such_a_name(tmp_path, name):
    amounts = [f"{'$' if i % 3 else '€'}{i + 1}.50" for i in range(90)]
    p = _project(tmp_path, pl.DataFrame({name: amounts, "x": range(90)}), task="analysis")
    [found] = [f for f in p.suggest_cleaning("t")["found"] if name in f["columns"] and "$" in f["text"]]
    assert "60 $" in found["text"] and "30 €" in found["text"]


def test_names_that_r_gives_to_rows_are_no_input(tmp_path):
    """Also when some rows are gone, so that they no longer count from 1."""
    df = _rows().with_row_index("rownames", offset=1).filter(pl.col("a") > -1)
    p = _project(tmp_path, df, y="target")
    assert p.related_rows("t")["questions"] == []  # they rise with the rows, and say nothing of time
    p.split("t")
    assert "rownames" not in p.train("logistic")["spec"]["inputs"]


def test_a_number_can_name_what_rows_belong_to(tmp_path):
    rng = np.random.default_rng(1)
    school = np.repeat(np.arange(1, 61), 10)
    size, ses = rng.integers(200, 2000, 61)[school], rng.normal(size=61).round(3)[school]
    df = pl.DataFrame({"schoolNR": school * 7, "size": size, "ses": ses, "iq": rng.normal(size=600).round(2)})
    df = df.with_columns(lang=(df["iq"] * 2 + rng.normal(size=600)).round(2))
    p = _project(tmp_path, df, task="regression", lang="target")
    questions = p.related_rows("t")["questions"]
    assert [(q["column"], q["use"]) for q in questions] == [("schoolNR", "group")]


def test_numbers_that_go_together_name_nothing(tmp_path):
    rng = np.random.default_rng(1)
    age = rng.integers(20, 80, 600)
    df = pl.DataFrame({"age": age, "born": 2020 - age, "years": age - 18, "x": rng.normal(size=600)})
    df = df.with_columns(band=pl.col("age") // 10 * 10, words=(pl.col("age") // 20).cast(pl.String) + "s")
    p = _project(tmp_path, df, task="regression", x="target")
    assert p.related_rows("t")["questions"] == []


# ---- formulas


def test_the_smallest_of_a_whole_column_is_not_min(tmp_path):
    p = _project(tmp_path, _rows(), task="regression", a="target")
    for name, whole in (("max", "largest"), ("min", "smallest")):
        with pytest.raises(PipelineError, match=whole):
            p.add_metric("Worst", formula=f"{name}(abs(actual - predicted))")
        p.add_metric(f"Worst {name}", formula=f"{whole}(abs(actual - predicted))")
        with pytest.raises(PipelineError, match="only one"):
            p.steps("t", [{"op": "derive", "name": "d", "formula": f"{name}(b)"}])
        p.steps("t", [{"op": "derive", "name": "d", "formula": f"{name}(b, c)"}])


def test_whole_numbers_are_written_without_a_point(tmp_path):
    df = pl.DataFrame({"month": [1.0, 2.0, None, 12.0], "x": [1.5, 2.0, 3.0, 4.0]})
    p = _project(tmp_path, df.with_columns(month=pl.col("month") * 1.0), task="analysis")
    made = [{"op": "derive", "name": "m", "formula": "month / 1"}]
    for wrong in ("text(m)", 'concat(m, "/2024")', 'read_date(m, "mm")'):
        with pytest.raises(PipelineError, match=r"whole\(m\)"):
            p.steps("t", [*made, {"op": "derive", "name": "d", "formula": wrong}])
    p.steps("t", [*made, {"op": "derive", "name": "d", "formula": "text(whole(m))"}])
    assert p.frame("t")["d"].to_list() == ["1", "2", None, "12"]
    p.steps("t", [{"op": "derive", "name": "d", "formula": "text(x)"}])  # these have decimals


def test_true_and_false_in_small_letters(tmp_path):
    df = pl.DataFrame({"ok": [True, False, None], "x": [1, 2, 3]})
    p = _project(tmp_path, df, task="analysis")
    for word in ("false", "False", "FALSE"):
        p.steps("t", [{"op": "filter", "formula": f"ok == {word}"}])
        assert p.frame("t")["x"].to_list() == [2]
    df = pl.DataFrame({"true": [1, 2], "x": [1, 2]})  # a column with that name needs brackets
    df.write_csv(tmp_path / "named.csv")
    p.add(tmp_path / "named.csv", "named")
    p.steps("named", [{"op": "derive", "name": "d", "formula": "[true] + 1"}])
    assert p.frame("named")["d"].to_list() == [2, 3]
    with pytest.raises(lc.PipelineError, match=r"Write \[true\] for the column"):
        p.steps("named", [{"op": "derive", "name": "d", "formula": "true + 1"}])


def test_a_formula_can_make_the_target(tmp_path):
    df = _rows().with_columns(visits=pl.Series(np.random.default_rng(3).poisson(1.0, 300)))
    p = _project(tmp_path, df.drop("y"))
    step = {"op": "derive", "name": "came", "formula": 'if_else(visits > 0, "yes", "no")'}
    p.steps("t", [step])
    p.roles("t", came="target")
    p.steps("t", [step, {"op": "derive", "name": "d", "formula": "a + b"}])  # and others beside it
    split = p.split("t")
    assert any("visits" in w for w in split["warnings"])
    p.roles("t", visits="ignore")
    p.split("t")
    run = p.train("logistic")
    assert set(run["spec"]["inputs"]) == {"a", "b", "c"}
    _rows(5).drop("y").write_csv(tmp_path / "new.csv")
    assert p.predict(run, tmp_path / "new.csv", tmp_path / "out.csv")["rows"] == 5
    with pytest.raises(PipelineError, match="uses the target"):
        p.steps("t", [step, {"op": "derive", "name": "d", "formula": 'came == "yes"'}])


# ---- answers


def test_a_group_with_one_outcome_has_no_odds_ratio(tmp_path):
    rng = np.random.default_rng(0)
    ward = rng.choice(["A", "B", "C"], 400, p=[0.6, 0.35, 0.05])
    ill = np.where((rng.random(400) < 0.3) & (ward != "C"), "yes", "no")
    df = pl.DataFrame({"ward": ward, "ill": ill, "age": rng.integers(20, 80, 400)})
    p = _project(tmp_path, df, task="analysis")
    with pytest.raises(PipelineError, match=r"None of the \d+ row.* with ward = C has the outcome 'yes'"):
        p.regression("t", "ill", ["ward", "age"])
    who = ACTOR.set("an assistant")  # it would hear the outcome of everybody in ward C
    try:
        with pytest.raises(PipelineError, match="A group of ward has only one outcome"):
            p.regression("t", "ill", ["ward", "age"])
    finally:
        ACTOR.reset(who)
    done = p.regression("t", "ill", ["ward", "age"], where='ward != "C"')
    assert all(np.isfinite(t["odds_interval"]).all() for t in done["terms"])


def test_a_regression_speaks_of_the_outcome_that_models_predict(tmp_path):
    df = _rows().with_columns(y=pl.col("y").replace({"yes": "ill", "no": "well"}))
    p = _project(tmp_path, df, y="target")
    assert "'well'" in p.regression("t", "y", ["a"])["estimand"]  # nobody said which one
    p.split("t", positive="ill")
    assert "'ill'" in p.regression("t", "y", ["a"])["estimand"]


def test_few_rows_name_the_size_of_the_leaves(tmp_path):
    rng = np.random.default_rng(0)
    y = rng.choice(["a", "b", "c"], 60)
    df = pl.DataFrame({"x": (y == "a") * 2.0 + rng.normal(size=60) * 0.1, "z": (y == "b") * 1.0, "y": y})
    p = _project(tmp_path, df, y="target")
    p.split("t")
    said = [n for n in p.train("lightgbm")["notes"] if "never answers" in n]
    assert said and "min_child_samples" in said[0]
    assert not [
        n for n in p.train("lightgbm", params={"min_child_samples": 3})["notes"] if "min_child_samples" in n
    ]


def test_the_general_date_setting_says_that_it_leaves_the_time_column(tmp_path):
    df = _rows().with_columns(day=pl.date(2024, 1, 1) + pl.duration(days=pl.int_range(300)))
    p = _project(tmp_path, df, y="target", day="time")
    p.split("t")
    said = p.train("logistic", prep={"dates": "parts"})["notes"]
    assert any(n.startswith("'day' puts the rows in order") for n in said)
    own = p.train("logistic", prep={"columns": {"day": {"dates": "parts"}}})
    assert "day" in own["spec"]["inputs"] and not any("puts the rows in order" in n for n in own["notes"])


def test_weak_groups_say_which_column_is_no_input(tmp_path):
    from lowcodeml import weak

    rng = np.random.default_rng(0)
    n = 3000
    x, later = rng.normal(size=n), rng.choice(["on time", "late"], n)
    y = x + (later == "late") * 6 + rng.normal(size=n)
    df = pl.DataFrame({"x": x, "later": later, "y": y})
    p = _project(tmp_path, df, task="regression", y="target")
    p.split("t")
    found = weak.weak_spots(p.store, p.train("linear", features=["x"])["id"])
    said = [g["sentence"] for g in found["weak"] if g["column"] == "later"]
    assert said and all("(later is not an input)" in s for s in said)


def test_better_without_a_range_can_be_luck():
    from lowcodeml import training

    run = {
        "metric": "mae",
        "task": "forecasting",
        "spec": {"task": "forecasting", "metric": "mae"},
        "model": "x",
    }
    found = {"score": 0.32, "simple": 0.323, "low": None, "high": None, "verdict": "passed", "note": ""}
    said = training.range_words({**run, "summary": {}}, {**found, "guess": "last"})
    assert "Lower on this one stretch of time, which can be luck." in said


def test_scaled_numbers_are_not_used_as_they_are(tmp_path):
    from lowcodeml import features

    state = {"name": "x", "kind": "number", "power": None, "clip": None, "flag": False}
    assert features._words_for({**state, "spread": 2.0}, {}) == "centred and scaled"
    assert features._words_for({**state, "spread": 1.0}, {}) == "used as it is"


# ---- files and tables


def test_none_as_an_answer_is_told(tmp_path):
    df = pl.DataFrame({"injury": ["none", "knee", "hip", "None", "knee"] * 10, "x": range(50)})
    df.write_csv(tmp_path / "t.csv")
    p = lc.create(tmp_path / "p", task="analysis")
    notes = p.add(tmp_path / "t.csv", "t")["notes"]
    assert [n for n in notes if n.startswith("injury: 'none' in 20 rows was read as blank")]
    df.with_columns(injury=pl.col("injury").replace({"none": "", "None": ""})).write_csv(tmp_path / "u.csv")
    assert not any("'none'" in n for n in p.add(tmp_path / "u.csv", "u")["notes"])


def test_columns_that_are_set_apart_by_spaces(tmp_path):
    rows = [("Site name", "year", "flow")] + [(f"Old mill {i}", 1990 + i, i * 1.5) for i in range(12)]
    text = "".join(f"{a:<20}{b:>6}  {c:>8}\n" for a, b, c in rows)
    (tmp_path / "aligned.txt").write_text(text)
    p = lc.create(tmp_path / "p", task="analysis")
    assert "The columns are set apart by spaces." in p.add(tmp_path / "aligned.txt", "t")["notes"]
    frame = p.frame("t")
    assert (
        frame.height == 12 and frame["flow"].to_list()[-1] == 16.5 and frame["Site name"][0] == "Old mill 0"
    )
    (tmp_path / "said.txt").write_text("said\nI am here\nyou\nnobody knows\nit is so\nas it was\nyes\n")
    assert p.add(tmp_path / "said.txt", "said")["columns"] == ["said"]


def test_quarters_can_become_dates(tmp_path):
    df = pl.DataFrame({"a": ["1998 Q1", "1998 Q4", "1999 Q2"], "b": ["Q1/2001", "Q2/2001", "Q3/2001"]})
    p = _project(tmp_path, df, task="analysis")
    steps = [f["steps"][0] for f in p.suggest_cleaning("t")["found"] if f["kind"] == "dates"]
    p.steps("t", steps)
    frame = p.frame("t")
    assert frame["a_as_date"].dt.to_string("%Y-%m-%d").to_list() == ["1998-01-01", "1998-10-01", "1999-04-01"]
    assert frame["b_as_date"].dt.month().to_list() == [1, 4, 7]


def test_the_name_of_a_stacked_table_is_no_input(tmp_path):
    p = _project(tmp_path, _rows(150), "north")
    _rows(150, 1).write_csv(tmp_path / "south.csv")
    p.add(tmp_path / "south.csv", "south")
    p.stack(["north", "south"], save="both")
    p.roles("both", y="target")
    p.split("both")
    run = p.train("logistic")
    assert "from_table" not in run["spec"]["inputs"]
    assert any("from_table" in n and "which table a row came from" in n for n in run["notes"])
    _rows(5, 2).drop("y").write_csv(tmp_path / "new.csv")
    assert p.predict(run, tmp_path / "new.csv", tmp_path / "o.csv")["rows"] == 5
    p.roles("both", from_table="feature")  # who wants it has it
    p.split("both")
    assert "from_table" in p.train("logistic")["spec"]["inputs"]


# ---- what gives the answer away, and what a model relies on


def test_the_last_day_of_a_series_is_asked_about_and_the_day_is_not(tmp_path):
    rng = np.random.default_rng(0)
    last = rng.integers(20, 60, 25)
    engine = np.repeat(np.arange(25), last)
    cycle = np.concatenate([np.arange(1, n + 1) for n in last])
    df = pl.DataFrame(
        {
            "engine": engine,
            "cycle": cycle,
            "last": last[engine],
            "days": last[engine],
            "heat": rng.normal(size=len(engine)),
        }
    )
    df = df.with_columns(left=pl.col("last") - pl.col("cycle"))
    p = _project(tmp_path, df, task="regression", left="target", engine="group")
    p.split("t")
    asked = p.train("linear")["suspects"]
    assert sorted(s["column"] for s in asked) == ["days", "last"]
    assert "Together with cycle" in asked[0]["evidence"]
    assert not p.train("linear", features=["cycle", "heat"])["suspects"]
    p.roles("t", engine=None)
    p.split("t")
    assert sorted(s["column"] for s in p.train("linear", features=["cycle", "last", "days"])["suspects"]) == [
        "days",
        "last",
    ]


def test_components_are_changed_as_they_are_made():
    from lowcodeml import portable as core
    from lowcodeml.answers import _Part

    rng = np.random.default_rng(0)
    df = pl.DataFrame({f"x{i}": rng.normal(size=300) + (i % 3) * rng.normal(size=300) for i in range(12)})
    df = df.with_columns(
        x1=pl.when(pl.col("x1") > 1).then(None).otherwise("x1"), y=pl.col("x0") + pl.col("x5")
    )
    df = df.with_columns(pl.Series(core.FOLD, np.arange(300) % 3), pl.Series(core.ROW, np.arange(300)))
    names = [f"x{i}" for i in range(12)]
    state = core.fit_prep(df, names, core.check_prep({"pca": 4}, names), "logistic")
    one = _Part({"model": {"kind": "linear"}, "prep": state}, df)
    for column in ("x1", "x4"):
        other = df.select(column).reverse()
        mixed = one.touched({column})[-1]
        assert len(mixed) == 4
        want = core.apply_prep(df.with_columns(other[column]), state)[0]
        for place, entry in mixed:
            assert np.array_equal(one.component(entry, other), want[:, place])


def test_a_use_that_nobody_knows_names_the_nearest(tmp_path):
    p = _project(tmp_path, _rows())
    with pytest.raises(PipelineError, match="Did you mean 'target'"):
        p.roles("t", y="targt")


def test_the_effect_of_a_column_names_those_that_move_with_it(tmp_path):
    df = _rows().with_columns(d=pl.col("a") * 2 + 0.01 * pl.col("b"))
    p = _project(tmp_path, df, y="target")
    p.split("t")
    run = p.train("logistic")
    assert p.partial_dependence(run, "a")["linked"] == ["d"] and not p.partial_dependence(run, "c")["linked"]


def test_joined_rows_are_counted_as_periods_too(tmp_path):
    df = pl.DataFrame({"day": np.repeat(np.arange(60), 3), "y": np.random.default_rng(0).normal(size=180)})
    p = _project(tmp_path, df, task="forecasting", y="target", day="time")
    said = p.split("t", horizon=5, every="number", combine="sum")["warnings"]
    assert any("180 rows make 60 periods, and 5 of them are test periods" in w for w in said)


def test_equal_answers_to_a_few_questions_are_no_copies(tmp_path):
    rng = np.random.default_rng(0)
    df = pl.DataFrame({q: rng.choice(["a", "b", "c"], 500) for q in ("one", "two", "three")})
    p = _project(tmp_path, df.with_row_index("nr", offset=1), one="target")
    assert not [f for f in p.suggest_cleaning("t")["found"] if f["kind"] == "repeated rows"]
    assert p.related_rows("t")["copies"] == 0
    assert not any("are the same as" in w for w in p.split("t")["warnings"])


def _alike(kind: str, n: int = 600) -> pl.DataFrame:
    """Different people, wards or products whose columns go together."""
    rng = np.random.default_rng(1)
    if kind == "ages":
        age = rng.integers(20, 70, n)
        return pl.DataFrame(
            {
                "age": age,
                "born": 2024 - age,
                "sex": rng.choice(["f", "m"], n),
                "ill": rng.choice(["y", "n"], n),
            }
        )
    if kind == "wards":
        ward = rng.integers(0, 12, n)
        facts = {"ward": ward, "beds": ward * 3 + 10, "floor": ward // 3, "head": ward % 5}
        return pl.DataFrame({**facts, "sex": rng.choice(["f", "m"], n), "ill": rng.choice(["y", "n"], n)})
    if kind == "sales":
        product = rng.integers(0, 40, n)
        return pl.DataFrame(
            {"product": product, "price": product * 1.5 + 3, "ill": np.where(product % 3, "y", "n")}
        )
    if kind == "marks":
        one, two = rng.integers(0, 5, (2, n))
        return pl.DataFrame({"one": one, "two": two, "total": one + two, "ill": rng.choice(["y", "n"], n)})
    if kind in ("at rest", "a few states", "empty forms"):
        values, still = rng.normal(size=(n, 10)).round(2), rng.random(n) < 0.12
        states = rng.normal(size=(6, 10)).round(2)[rng.integers(0, 6, n)] if kind == "a few states" else 0.0
        values = np.where(still[:, None], states, values)
        df = pl.DataFrame({f"v{i}": values[:, i] for i in range(10)}, strict=False)
        if kind == "empty forms":
            df = df.with_columns(pl.when(pl.Series(~still)).then(pl.all()))
        return df.with_columns(ill=pl.Series(rng.choice(["y", "n"], n)))
    mood = rng.normal(size=n)  # a survey whose questions ask about the same
    return pl.DataFrame(
        {f"q{i}": np.clip(np.round(mood + rng.normal(0, 0.4, n)), -2, 2).astype(int) for i in range(8)}
    ).with_columns(ill=pl.Series(rng.choice(["y", "n"], n)))


@pytest.mark.parametrize(
    "kind", ["ages", "wards", "survey", "sales", "marks", "at rest", "a few states", "empty forms"]
)
def test_different_people_with_alike_data_are_no_copies(tmp_path, kind):
    p = _project(tmp_path, _alike(kind).with_row_index("nr", offset=1), ill="target")
    assert not [f for f in p.suggest_cleaning("t")["found"] if f["kind"] == "repeated rows"]
    assert p.related_rows("t")["copies"] == 0
    assert not any("are the same as" in w for w in p.split("t")["warnings"])


def test_copies_of_people_with_many_facts_are_found(tmp_path):
    rng = np.random.default_rng(2)
    df = _alike("ages").with_columns(
        height=pl.Series(rng.normal(170, 9, 600).round(1)), town=pl.Series(rng.integers(0, 90, 600))
    )
    df = pl.concat([df, df.sample(60, seed=1)]).sample(fraction=1, shuffle=True, seed=3)
    p = _project(tmp_path, df.with_row_index("nr", offset=1), ill="target")
    assert [f["rows"] for f in p.suggest_cleaning("t")["found"] if f["kind"] == "repeated rows"] == [60]
    assert any("are the same as" in w for w in p.split("t")["warnings"])


def test_copies_beside_empty_forms_are_found(tmp_path):
    df = _alike("empty forms")
    whole = df.filter(pl.col("v0").is_not_null())
    df = pl.concat([df, whole.sample(40, seed=1)]).sample(fraction=1, shuffle=True, seed=3)
    p = _project(tmp_path, df.with_row_index("nr", offset=1), ill="target")
    assert any("are the same as" in w for w in p.split("t")["warnings"])


@pytest.mark.parametrize("numbers", [True, False])
def test_words_name_what_whole_numbers_are_about(tmp_path, numbers):
    """The beds of a ward and its rate hold still within the ward, also when many wards have as many beds as others."""
    rng = np.random.default_rng(4)
    ward = rng.integers(0, 40, 900)
    df = pl.DataFrame({"ward": [f"W{w}" for w in ward], "beds": rng.integers(8, 60, 40)[ward]})
    df = df.with_columns(rate=pl.Series(rng.integers(100, 999, 40)[ward] / (1 if numbers else 1000)))
    df = df.with_columns(x=pl.Series(rng.normal(size=900)), y=pl.Series(rng.choice(["a", "b"], 900)))
    asked = _project(tmp_path, df, y="target").related_rows("t")["questions"]
    assert [(q["column"], q["use"]) for q in asked] == [("ward", "group")]


@pytest.mark.parametrize("name", ["year", "wave", "when", "code"])
def test_years_say_when_and_name_nothing(tmp_path, name):
    """`when` holds months such as 201801, and `code` nothing that says it is a time."""
    rng = np.random.default_rng(0)
    at = np.sort(rng.integers(0, 34, 800))
    year = {"year": 1990 + at, "wave": at + 1, "when": (2018 + at // 12) * 100 + at % 12 + 1, "code": at + 1}[
        name
    ]
    facts = rng.normal(size=(40, 2))[at].round(3)
    df = pl.DataFrame(
        {
            name: year,
            "price": facts[:, 0],
            "rate": facts[:, 1],
            "x": rng.normal(size=800),
            "y": rng.choice(["a", "b"], 800),
        }
    )
    asked = _project(tmp_path, df, y="target").related_rows("t")["questions"]
    if name == "code":
        assert asked[0]["use"] == "group" and "If code counts time" in asked[0]["text"]
    else:
        assert [(q["column"], q["use"]) for q in asked] == [(name, "time")]


def test_a_list_of_names_stays_one_column(tmp_path):
    names = [f"{a} {b}" for a in ("Anna", "Ben", "Cleo") for b in ("Smith", "Jones", "Li")]
    (tmp_path / "t.csv").write_text("full name\n" + "\n".join(names) + "\n")
    p = lc.create(tmp_path / "p", task="analysis")
    p.add(tmp_path / "t.csv")
    assert p.frame("t").columns[1:] == ["full name"]


def test_an_old_model_with_a_column_called_true_goes_on():
    rows = pl.DataFrame({"true": [1, 2], "TRUE": [5, 6]})
    assert rows.select(v=core.compile_formula("true + TRUE", rows.schema))["v"].to_list() == [6, 8]


# ---- copies that nobody can be sure of, and names that the app uses itself


def _marks(n=1200):
    """Sites judged by nine marks with two or three values, so that many of them are the same."""
    rng = np.random.default_rng(3)
    kind = rng.integers(0, 2, n)
    marks = {f"mark {i}": np.clip(rng.integers(0, 2, n) + (kind if i % 2 else 0), 0, 2) for i in range(8)}
    return pl.DataFrame({**marks, "bad": np.where(kind + rng.normal(0, 0.5, n) > 0.5, "yes", "no")})


def test_the_split_tells_what_cleaning_tells(tmp_path):
    """Nothing numbers the rows, so cleaning counts equal ones. The split and the result give the number as well."""
    df = _marks()
    p = _project(tmp_path, df, bad="target")
    [found] = [f for f in p.suggest_cleaning("t")["found"] if f["kind"] == "repeated rows"]
    split = p.split("t")
    assert found["rows"] == split["related"]["copies"] == df.height - df.unique().height > 100
    [said] = [w for w in split["warnings"] if "are the same as" in w]
    assert "If they are different things with the same values" in said
    cautions = [c["text"] for c in summary.cautions(p.store, p.train("logistic"))]
    assert cautions.count(said) == 1


def test_beside_a_row_number_what_may_be_chance_is_told_and_not_claimed(tmp_path, monkeypatch):
    """A few mixtures were tested twice with the same result: more than chance makes, but not ten times as many."""
    df = _rows()
    df = pl.concat([df, df.head(60)]).sample(fraction=1, shuffle=True, seed=1).with_row_index("nr", offset=1)
    p = _project(tmp_path, df, y="target")
    monkeypatch.setattr(related, "_times_chance", lambda *_: 5.0)
    [found] = [f for f in p.suggest_cleaning("t")["found"] if f["kind"] == "repeated rows"]
    assert found["text"] == "60 rows are the same as another row, apart from nr" and "steps" not in found
    seen = p.related_rows("t")
    assert (seen["copies"], seen["unsure"], seen["beside"]) == (60, True, ["nr"])
    split = p.split("t")
    [said] = [w for w in split["warnings"] if "are the same as" in w]
    assert "If they are copies" in said and split["related"]["unsure"]
    p.steps("t", [{"op": "dedupe", "columns": found["same"]}])  # what the button opens
    assert p.frame("t", scope="all").height == 300
    p.steps("t", [])
    monkeypatch.setattr(related, "_times_chance", lambda *_: 1.9)  # as people with the same answers
    assert not [f for f in p.suggest_cleaning("t")["found"] if f["kind"] == "repeated rows"]
    assert p.related_rows("t")["copies"] == 0 and not any(
        "the same as" in w for w in p.split("t")["warnings"]
    )


@pytest.mark.parametrize("apart", [True, False])
@pytest.mark.parametrize("kind", ["copies", "between", "marks", "chance", "few kinds"])
def test_cleaning_count_split_and_result_agree(tmp_path, kind, apart):
    rng = np.random.default_rng(5)
    x = pl.DataFrame({c: rng.integers(0, high, 1000) for c, high in (("a", 40), ("b", 40), ("c", 9))})
    x = {
        "copies": lambda: pl.concat([_rows(1000).drop("y"), _rows(1000).drop("y").head(200)]),
        "between": lambda: pl.concat([x, x.sample(200, seed=2)]),
        "marks": lambda: _marks().drop("bad"),
        "chance": lambda: x,
        "few kinds": lambda: x.with_columns(a=pl.col("a") % 5, b=pl.col("b") % 4),
    }[kind]()
    df = x.with_columns(y=pl.concat_str(pl.all()).hash(1) % 2).sample(fraction=1, shuffle=True, seed=1)
    df = df.with_columns(pl.col("y").replace_strict({0: "no", 1: "yes"}))
    p = _project(tmp_path, df.with_row_index("nr", offset=1) if apart else df, y="target")
    found = [f for f in p.suggest_cleaning("t")["found"] if f["kind"] == "repeated rows"]
    seen, split = p.related_rows("t"), p.split("t")
    said = [w for w in split["warnings"] if "are the same as" in w]
    cautions = [c["text"] for c in summary.cautions(p.store, p.train("logistic"))]
    assert [c for c in cautions if "are the same as" in c] == said
    assert split["related"]["copies"] == seen["copies"] == (found[0]["rows"] if found else 0)
    assert bool(found) == bool(said) == (not apart or kind in ("copies", "between"))
    if found:
        unsure = kind != "copies"
        assert ("steps" not in found[0]) == ("exact copies" not in found[0]["text"]) == unsure
        assert seen.get("unsure", False) == ("If they are copies" in said[0]) == unsure
        assert ("same" in found[0]) == apart


def test_how_often_chance_makes_equal_rows(tmp_path):
    rng = np.random.default_rng(5)
    x = pl.DataFrame(
        {"a": rng.integers(0, 40, 1000), "b": rng.integers(0, 40, 1000), "c": rng.integers(0, 9, 1000)}
    )
    more = pl.concat([x, x.sample(200, seed=2)])
    for df, low, high in ((x, 0.1, 2), (more, 2, 10)):
        p = _project(tmp_path / str(df.height), df.with_row_index("nr"), task="analysis")
        times = related._times_chance(df.lazy(), df.columns, df.height - df.unique().height)
        assert low < times < high
    assert p.related_rows("t")["unsure"]


@pytest.mark.parametrize("name", ["count", "len", "rows", "sum"])
def test_every_part_takes_columns_with_the_names_of_counts(tmp_path, name):
    rng = np.random.default_rng(1)
    n, x = 240, rng.normal(size=240).round(3)
    labels = [None if i % 17 == 0 else f"w{v}" for i, v in enumerate(rng.integers(0, 3, n))]
    two = rng.choice(["yes", "no"], n)
    df = pl.DataFrame(
        {name: labels, "x": x, "y": two, "z": [None if i % 9 == 0 else i / 7 for i in range(n)]}
    )
    p = _project(tmp_path / "input", df, y="target")
    for look in (p.profile, p.overview, p.blanks, p.stands_out, p.suggest_cleaning):
        look("t")
    p.describe_groups("t", ["x", name], "y")
    p.regression("t", "x", [name])
    p.split("t", folds=3)
    run = p.train("logistic")
    assert p.try_row(run) and p.weak_spots(run) and p.final_evaluation(run)["scores"]
    p.register(run, "m")
    p.predict(run, tmp_path / "input" / "t.csv", tmp_path / "out.csv")
    # As what is predicted, in words.
    df = pl.DataFrame({name: rng.choice(["a", "b", "c"], n), "x": x, "z": x + 1, "other": two})
    p = _project(tmp_path / "target", df, **{name: "target"})
    assert p.outcomes("t")
    p.split("t", folds=3)
    assert p.summary(p.train("logistic"))
    # As the series of a forecast.
    days = [f"2024-0{1 + i // 28}-{1 + i % 28:02}" for i in range(80)]
    df = pl.DataFrame({"day": days * 3, name: np.repeat(["a", "b", "c"], 80), "v": x})
    p = _project(tmp_path / "ahead", df, task="forecasting", day="time", v="target", **{name: "group"})
    p.overview("t")
    p.split("t", horizon=5)
    p.train("ridge")


def test_a_result_with_two_columns_of_one_name_says_what_to_do(tmp_path):
    df = pl.DataFrame({"rows": ["a", "b"] * 20, "missing": ["c", "d"] * 20, "x": range(40)})
    p = _project(tmp_path, df, task="analysis")
    with pytest.raises(PipelineError, match="column of its own that is called 'rows'"):
        p.summarize("t", "rows")
    with pytest.raises(PipelineError, match="called 'missing'"):
        p.summarize("t", "missing", how="mean", value="x")
    assert p.summarize("t", "missing")["groups"] == 2


def test_an_answer_that_was_cut_is_asked_about_too(tmp_path):
    rng = np.random.default_rng(0)
    last = rng.integers(130, 300, 40)
    engine = np.repeat(np.arange(40), last)
    cycle = np.concatenate([np.arange(1, n + 1) for n in last])
    df = pl.DataFrame({"engine": engine, "cycle": cycle, "highest": last[engine], "heat": cycle % 7})
    df = df.with_columns(left=pl.min_horizontal(pl.col("highest") - pl.col("cycle"), pl.lit(100)))
    p = _project(tmp_path, df, task="regression", left="target", engine="group")
    [asked] = [w for w in p.profile("t")["warnings"] if w["kind"] == "answer"]
    assert asked["column"] == "highest" and "cut at its highest value" in asked["evidence"]
    p.split("t")
    assert [s["column"] for s in p.train("linear")["suspects"]] == ["highest"]

    # Rows at the end that the sum does not explain: then it is no cut, and the columns do not give the answer.
    odd = df.with_columns(left=pl.when(pl.col("cycle") % 5 == 0).then(100).otherwise("left"))
    other = _project(tmp_path / "odd", odd, task="regression", left="target", engine="group")
    assert not [w for w in other.profile("t")["warnings"] if w["kind"] == "answer"]


@pytest.mark.parametrize("names", [("a", "b", "c"), ("count", "len", "rows")])
def test_rows_added_again_under_new_numbers_are_told(tmp_path, names):
    rng = np.random.default_rng(1)
    df = _rows(600).rename(dict(zip("abc", names, strict=True)))
    df = df.with_columns(patient=pl.Series(rng.integers(0, 200, 600)), visit_id=pl.Series(range(600)))
    df = df.with_columns(
        type_id=pl.col("visit_id") % 4
    )  # a label, though its name ends like that of a number
    again = df.head(200).with_columns(pl.col("patient") + 1000, pl.col("visit_id") + 5000)
    p = _project(tmp_path, pl.concat([df, again]), y="target", patient="group")
    [said] = [w for w in p.split("t")["warnings"] if "test rows are the same" in w]
    assert "apart from patient and visit_id. If" in said and "under new numbers" in said

    alone = _project(tmp_path / "alone", df, y="target", patient="group")
    assert not [w for w in alone.split("t")["warnings"] if "test rows are the same" in w]


@pytest.mark.parametrize("text", [False, True])
def test_rows_added_again_under_a_new_id_are_told_in_a_random_split(tmp_path, text):
    df = _rows(400).with_row_index("number").with_columns(number=pl.col("number").cast(pl.Int64) * 7 + 90)
    df = pl.concat([df, df.head(80).with_columns(pl.col("number") + 9000)])
    if text:
        df = df.with_columns(number="P-" + pl.col("number").cast(pl.String))
    p = _project(tmp_path, df, y="target", number="id")
    [said] = [w for w in p.split("t")["warnings"] if "test rows are the same" in w]
    assert "apart from number" in said and "If they are the same things" in said
    alone = _project(tmp_path / "alone", df.head(400), y="target", number="id")
    assert not [w for w in alone.split("t")["warnings"] if "test rows are the same" in w]


@pytest.mark.parametrize("use", ["group", "ignore", "feature"])
def test_a_second_number_counts_only_as_an_input(tmp_path, use):
    df = _rows(400).with_columns(visit=pl.Series(range(400)) * 7 + 90, patient=pl.Series(range(400)) * 3 + 11)
    again = df.head(80).with_columns(pl.col("visit") + 9000, pl.col("patient") + 5000)
    p = _project(tmp_path, pl.concat([df, again]), y="target", visit="id", patient=use)
    said = [w for w in p.split("t", strategy="random")["warnings"] if "test rows are the same" in w]
    assert len(said) == (use != "feature"), "an input makes the rows different for the model"


def test_different_people_with_the_same_answers_are_no_copies_under_new_numbers(tmp_path):
    rng = np.random.default_rng(2)
    df = pl.DataFrame({f"q{i}": rng.integers(0, 3, 900) for i in range(3)})
    df = df.with_columns(
        patient=pl.Series(np.repeat(range(300), 3)), y=pl.Series(rng.choice(["no", "yes"], 900))
    )
    p = _project(tmp_path, df, y="target", patient="group")
    assert not [w for w in p.split("t")["warnings"] if "under new numbers" in w]


def test_other_blanks_are_told_beside_the_word_none(tmp_path):
    df = pl.DataFrame({"injury": ["none", "knee", "", "hip", "knee"] * 10, "x": range(50)})
    p = _project(tmp_path, df)
    [note] = [n for n in data.table_meta(p.store, "t")["notes"] if "'none'" in n]
    assert note.startswith("injury: 'none' in 10 rows") and "the real blanks there, in 10 rows" in note


def test_the_word_none_in_several_columns_is_told_for_each(tmp_path):
    """Two such columns stopped the import, as in the diabetes file of UCI."""
    df = pl.DataFrame(
        {"glucose": ["None", "Norm", "", ">200"] * 10, "a1c": ["None", "None", "", ">8"] * 10, "x": range(40)}
    )
    p = _project(tmp_path, df)
    notes = [n for n in data.table_meta(p.store, "t")["notes"] if "'none'" in n]
    assert [n.split(" rows")[0] for n in notes] == ["glucose: 'none' in 10", "a1c: 'none' in 20"]
    assert all("the real blanks there, in 10 rows" in n for n in notes)


# ---- dates that a step makes


def _stamped(tmp_path, stamps, task="regression"):
    rng = np.random.default_rng(3)
    a = rng.normal(size=len(stamps)).round(3)
    df = pl.DataFrame({"stamp": stamps, "a": a, "b": (2 * a + rng.normal(size=len(stamps))).round(3)})
    return _project(tmp_path, df, task=task)


def _moments(form, n=300):
    start = datetime(2008, 7, 19, 11, 55)
    return [f"{start + timedelta(hours=7 * i):{form}}" for i in range(n)]


def test_rows_are_split_by_a_date_that_a_step_made(tmp_path):
    """The step that Clean offers. Its column has no type of the file, and the split stopped with a KeyError."""
    p = _stamped(tmp_path, _moments("%d/%m/%Y %H:%M:%S"))
    [found] = [f for f in p.suggest_cleaning("t")["found"] if f["kind"] == "dates"]
    p.steps("t", found["steps"])
    p.roles("t", stamp_as_date="time", b="target")
    assert p.split("t")["settings"]["strategy"] == "time"
    rows = p.frame("t", scope="all")["stamp_as_date"]
    learn = p.frame("t")["stamp_as_date"]
    assert learn.len() < rows.len() and learn.max() < rows.filter(~rows.is_in(learn.implode())).min()
    p.train("ridge")
    out = tmp_path / "answers.csv"
    p.predict(1, tmp_path / "t.csv", out)
    assert pl.read_csv(out).height == 300


@pytest.mark.parametrize(
    "form, says",
    [
        ("%d/%m/%Y %H:%M:%S", "holds dates written as dd/mm/yyyy hh:mi:ss."),
        ("%d.%m.%Y %H:%M", "holds dates written as dd.mm.yyyy hh:mi."),
    ],
)
def test_the_note_on_dates_agrees_with_clean(tmp_path, form, says):
    p = _stamped(tmp_path, _moments(form))
    [note] = [n for n in data.table_meta(p.store, "t")["notes"] if n.startswith("'stamp'")]
    assert says in note and "several ways" not in note
    [found] = [f for f in p.suggest_cleaning("t")["found"] if f["kind"] == "dates"]
    assert note.split("written as ")[1].split(". Kept")[0] in found["text"]


def test_dates_that_fit_two_orders_are_left_to_the_person(tmp_path):
    p = _stamped(tmp_path, [f"0{i % 9 + 1}/0{i % 7 + 1}/2024 10:{i % 50 + 10}:00" for i in range(300)])
    [note] = [n for n in data.table_meta(p.store, "t")["notes"] if n.startswith("'stamp'")]
    assert "can be read as dd/mm/yyyy hh:mi:ss or mm/dd/yyyy hh:mi:ss" in note
    [found] = [f for f in p.suggest_cleaning("t")["found"] if f["kind"] == "dates"]
    assert len(found["choices"]) == 2


def test_dates_in_both_orders_are_still_called_mixed(tmp_path):
    p = _stamped(tmp_path, ["25/04/2024 10:00:00", "04/26/2024 11:00:00"] * 150)
    [note] = [n for n in data.table_meta(p.store, "t")["notes"] if n.startswith("'stamp'")]
    assert "written in several ways" in note


# ---- faults of the second study


def test_moments_with_slashes_are_read(tmp_path):
    for i, form in enumerate(("%Y/%m/%d %H:%M", "%Y/%m/%d %H:%M:%S")):
        p = _stamped(tmp_path / str(i), _moments(form))
        assert data.table_types(p.store, "t")["stamp"] == "datetime"
        assert p.frame("t")["stamp"][1] == datetime(2008, 7, 19, 18, 55)


def test_a_log_without_names_is_asked_about(tmp_path):
    (tmp_path / "log.txt").write_text(
        "".join(
            f"Nov {1 + i // 24} {i % 24:02}:02:34 web: user{i} came, by door {i % 3}x\n" for i in range(60)
        )
    )
    p = lc.create(tmp_path / "p", task="regression")
    with pytest.raises(PipelineError, match="Are these the names of the columns") as error:
        p.add(tmp_path / "log.txt", "log")
    assert error.value.code == "names_or_data"
    assert p.add(tmp_path / "log.txt", "log", header_row=0)["rows"] == 60


def test_text_files_with_names_raise_no_question(tmp_path):
    p = lc.create(tmp_path / "p", task="regression")
    # The names of the first file stand in the middle again, because two files were put together.
    lines = ["open,city", *(f"0{i % 9}:30,town {i}" for i in range(20))]
    (tmp_path / "a.csv").write_text("\n".join(lines + lines))
    (tmp_path / "b.csv").write_text("colour,size\n" + "red,small\nblue,large\n" * 10)
    p.add(tmp_path / "a.csv", "a")
    p.add(tmp_path / "b.csv", "b")
    assert [*data.table_types(p.store, "b")] == ["colour", "size"]


def test_a_second_row_with_the_names_is_asked_about(tmp_path):
    (tmp_path / "t.csv").write_text(
        "X1,X2,Y\nlimit,age,left\n" + "".join(f"{i * 10},{i},{i % 2}\n" for i in range(30))
    )
    p = lc.create(tmp_path / "p", task="regression")
    with pytest.raises(PipelineError, match="limit, age, left") as error:
        p.add(tmp_path / "t.csv", "t")
    assert error.value.code == "title_rows" and error.value.details[0] == {"header_row": 2}
    was = ACTOR.set("assistant")
    try:
        with pytest.raises(PipelineError) as error:
            p.add(tmp_path / "t.csv", "t")
        assert "limit" not in str(error.value)
    finally:
        ACTOR.reset(was)
    assert p.add(tmp_path / "t.csv", "t", header_row=2)["rows"] == 30
    assert set(data.table_types(p.store, "t").values()) == {"integer"}


def test_too_many_periods_are_refused_before_the_season_is_looked_for(tmp_path, monkeypatch):
    import statsmodels.tsa.seasonal as seasonal

    monkeypatch.setattr(seasonal, "STL", None)
    monkeypatch.setattr(seasonal, "MSTL", None)
    p = _stamped(tmp_path, [f"{datetime(2020, 1, 1) + timedelta(hours=i)}" for i in range(3_200)])
    with pytest.raises(PipelineError, match="3,200 periods, and this looks at up to 3,000") as error:
        p.time_trend("t", "b", "stamp", every="hour")
    assert error.value.code == "too_many"


def test_a_place_measured_in_summer_only_is_not_called_short(tmp_path):
    days = [f"{year}-{month:02}-15" for year in range(2010, 2020) for month in range(4, 10)]
    p = _stamped(tmp_path, days)
    [season] = [
        c["detail"]
        for c in p.time_trend("t", "b", "stamp", every="month")["checks"]
        if "season" in c["detail"] and "could pass" in c["detail"]
    ]
    assert "have no value" in season and "Less than two" not in season


def test_measures_without_a_summary_are_refused(tmp_path):
    p = lc.create(tmp_path / "p", task="regression")
    pl.DataFrame({"shop": range(20), "size": range(20)}).write_csv(tmp_path / "shops.csv")
    pl.DataFrame({"shop": [i % 20 for i in range(60)], "paid": range(60)}).write_csv(tmp_path / "sales.csv")
    p.add(tmp_path / "shops.csv", "shops")
    p.add(tmp_path / "sales.csv", "sales")
    with pytest.raises(PipelineError, match=r"measures need repeats='summary'.*paid would not be summarized"):
        p.combine("shops", "sales", on="shop", repeats="each", measures={"paid": ["total"]}, save="both")
    p.combine("shops", "sales", on="shop", repeats="summary", measures={"paid": ["total"]}, save="both")


def test_text_as_the_only_input_says_what_to_do(tmp_path):
    rng = np.random.default_rng(0)
    words = ["rent", "term", "court", "notice", "fee", "party"]
    clauses = [f"{' '.join(rng.choice(words, 5))} {i}" for i in range(200)]
    p = _project(
        tmp_path, pl.DataFrame({"clause": clauses, "kind": rng.choice(["x", "y"], 200)}), kind="target"
    )
    p.split("t")
    with pytest.raises(
        PipelineError, match=r"'clause' is free text and was left out. Give it the role 'feature'"
    ):
        p.train("logistic")


def test_figures_of_rows_with_weights_say_that_they_count_once(tmp_path):
    rng = np.random.default_rng(0)
    df = _rows().with_columns(
        w=pl.Series(rng.uniform(1, 5, 300).round(2)), k=pl.Series(rng.choice(["u", "v"], 300))
    )
    p = _project(tmp_path, df, w="weight")
    for made in (
        p.averages("t", "a", "y"),
        p.boxes("t", "a", "y"),
        p.grouped_bars("t", "y", "k"),
        p.histogram("t", "a"),
        p.summarize("t", ["y"], value="a", how="mean"),
    ):
        assert any("Each row counts once here. The weights in w" in note for note in made["notes"])
    assert not any("counts once" in note for note in p.histogram("t", "w")["notes"])
    p.roles("t", w=None)
    assert not any("counts once" in note for note in p.averages("t", "a", "y")["notes"])


def test_the_sentence_on_averages_speaks_for_the_groups_that_are_shown(tmp_path):
    rng = np.random.default_rng(0)
    teachers = [f"t{i}" for i in range(40) for _ in range(5 + i % 7)]
    p = _project(
        tmp_path, pl.DataFrame({"teacher": teachers, "mark": rng.normal(size=len(teachers)).round(3)})
    )
    assert p.averages("t", "mark", "teacher")["sentence"].startswith(
        "Among the 30 values of teacher with the most rows, the average of mark is highest"
    )
    assert "Among the 30" in p.boxes("t", "mark", "teacher")["sentence"]


def test_what_holds_the_count_behind_a_target_is_no_input_and_no_weak_group(tmp_path):
    rng, n = np.random.default_rng(0), 900
    years = rng.uniform(0.3, 1, n).round(3)
    claims = rng.poisson(years)
    p = lc.create(tmp_path / "p", task="regression")
    pl.DataFrame({"policy": range(n), "area": rng.choice(list("abcd"), n), "years": years}).write_csv(
        tmp_path / "policies.csv"
    )
    sizes = {"policy": np.repeat(np.arange(n), claims), "amount": rng.gamma(2, 500, claims.sum()).round()}
    pl.DataFrame(sizes).write_csv(tmp_path / "claims.csv")
    p.add(tmp_path / "policies.csv", "policies")
    p.add(tmp_path / "claims.csv", "claims")
    p.combine(
        "policies", "claims", on="policy", repeats="summary", save="book", measures={"amount": ["total"]}
    )
    p.roles("book", number_of_claims="target", policy="id")
    table = p.regression("book", "number_of_claims", ["area"], model="poisson", exposure="years")
    assert not any("counts once" in c["detail"] for c in table["checks"])
    p.count_over("book", "years")
    p.split("book")
    run = p.train("glm", metric="poisson", params={"family": "poisson"})
    assert run["spec"]["features"] == ["area"]
    p.roles("book", total_amount="ignore")
    assert p.weak_spots(run)["columns"] == ["area"]
    table = p.regression("book", "number_of_claims", ["area"], model="poisson", exposure="years")
    assert not any("counts once" in c["detail"] for c in table["checks"])


def test_the_school_is_asked_and_not_the_class_or_a_time(tmp_path):
    rng, rows = np.random.default_rng(0), []
    for school in range(40):
        beds, fee = rng.integers(100, 900), rng.integers(1, 99)
        for _ in range(1 + (school % 5 == 0)):
            number = int(rng.integers(1, 10_000))
            rows += [(school * 3 + 1, number, beds, fee, round(rng.normal(), 3)) for _ in range(12)]
    df = pl.DataFrame(rows, schema=["schoolNR", "classNR", "size", "fee", "mark"], orient="row")
    p = _project(tmp_path, df, task="regression", mark="target")
    found = related.related_rows(p.store, "t")["questions"]
    assert [(q["column"], q["use"]) for q in found] == [("schoolNR", "group")]


def test_a_round_of_a_survey_is_no_layer(tmp_path):
    rng = np.random.default_rng(0)
    shops = np.repeat(np.arange(15), 20)
    level = rng.normal(0, 30, 15)[shops]
    df = pl.concat(
        pl.DataFrame(
            {"round": [name] * 300, "shop": shops, "y": (level + rng.normal(size=300) + more).round(2)}
        )
        for name, more in (("first", 0), ("second", 30))
    )
    p = _project(tmp_path, df, task="regression")
    wrong = p.survey_estimates("t", "y", by="round", units="shop", layers="round")
    [check] = [c for c in wrong["checks"] if "round is no layer" in c["detail"]]
    assert not check["ok"]
    right = p.survey_estimates("t", "y", by="round", units="shop")
    assert not any("no layer" in c["detail"] for c in right["checks"])


def test_copies_are_found_beside_a_row_number_that_starts_again(tmp_path):
    """Two parts that a program wrote, each with its own numbers in a first column without a name."""
    df, rows = _rows(), []
    for part in (df, pl.concat([df.tail(40), _rows(200, seed=5)])):
        rows += [f"{i},{','.join(map(str, row))}" for i, row in enumerate(part.iter_rows())]
    (tmp_path / "t.csv").write_text("\n".join([",a,b,c,y", *rows]))
    p = lc.create(tmp_path / "p", task="classification")
    p.add(tmp_path / "t.csv", "t")
    assert p.related_rows("t")["copies"] == 40
    assert any("40 rows are exact copies" in f["text"] for f in p.suggest_cleaning("t")["found"])


def test_rows_matched_by_two_different_columns_are_all_counted(tmp_path):
    times = [f"2026-01-{1 + i // 10:02} {i % 10 + 8:02}:00" for i in range(60)]
    df = pl.DataFrame(
        {
            "at": times,
            "sender": [["P", "Q", "R", "S"][i % 4] for i in range(60)],
            "receiver": [["Q", "R", "T", "U"][i % 4] for i in range(60)],
            "amount": range(60),
        }
    )
    p = _project(tmp_path, df, task="analysis")
    how = {"on": {"sender": "receiver"}, "known_by": "at", "measures": {"amount": ["average"]}}
    said = p.combine("t", "t", back="2 days", **how)["sentence"]
    assert "30 of the 60 rows of t get figures from earlier rows whose receiver is their sender" in said
    assert "30 have no row whose receiver is their sender" in said
    with pytest.raises(PipelineError, match="back is one length of time, such as '7 days'"):
        p.combine("t", "t", back=["1 day", "7 days"], **how)


def test_only_summaries_without_a_date_are_said_to_carry_the_test_rows(tmp_path):
    days = [f"2026-01-{1 + i % 28:02}" for i in range(60)]
    p = _project(tmp_path, pl.DataFrame({"shop": [i % 5 for i in range(60)], "day": days, "paid": range(60)}))
    how = {"on": "shop", "repeats": "summary", "measures": {"paid": ["average"]}}
    dated = p.combine("t", "t", known_by="day", dated="day", save="before", **how)
    assert not any("a later split cannot undo" in note for note in dated["notes"])
    p.add(tmp_path / "t.csv", "sales")
    pl.DataFrame({"shop": range(5), "size": range(5)}).write_csv(tmp_path / "shops.csv")
    p.add(tmp_path / "shops.csv", "shops")
    whole = p.combine("shops", "sales", save="whole", **how)
    assert any("a later split cannot undo" in note for note in whole["notes"])


def test_rows_from_frame_can_be_added_again(tmp_path):
    p = lc.create(tmp_path / "p", "classification")
    p.add(pl.DataFrame({"size": range(60), "grade": ["good", "bad"] * 30}), "parts")
    rows = p.frame("parts").filter(pl.col("size") != 7)
    rows.write_parquet(tmp_path / "rows.parquet")
    rows.write_csv(tmp_path / "rows.csv")
    for name, given in (("a", tmp_path / "rows.parquet"), ("b", tmp_path / "rows.csv"), ("c", rows)):
        added = p.add(given, name)
        assert any("'x__row' here" in n for n in added["notes"])
        assert p.frame(name).columns == ["__row", "x__row", "size", "grade"]
        assert p.frame(name, scope="all")["x__row"].to_list() == rows["__row"].to_list()
        p.roles(name, grade="target")
        p.split(name, "stratified")
        assert p.train("logistic")["spec"]["features"] == ["size"]


def wide_rows(columns, n=120):
    rng = np.random.default_rng(3)
    x = rng.normal(size=(n, columns)).round(3)
    grade = np.where(x[:, 0] + x[:, 1] + rng.normal(size=n) / 2 > 0, "good", "bad")
    return pl.DataFrame({f"m{i}": x[:, i] for i in range(columns)}).with_columns(grade=pl.Series(grade))


def test_types_of_many_columns_are_asked_in_parts(tmp_path, monkeypatch):
    values = {
        "whole": ["1", "20", "-3"], "number": ["1.5", "2.25", "3.0"], "code": ["007", "12", "13"],
        "chapter": ["3.1", "3.10", "3.2"], "yes": ["yes", "no", "yes"], "day": ["2024-01-02", "2024-02-03", ""],
        "money": ["$1", "$2.50", "$3"], "long": ["1234567890123456789", "1", "2"], "word": ["a", "b", "c"],
    }  # fmt: skip
    lf = pl.DataFrame({c: v * 20 for c, v in values.items()}).with_row_index("__row").lazy()
    signs: dict = {}
    usual = data.infer_types(lf, 60, signs=signs)
    assert [usual[0][c] for c in ("whole", "number", "code", "day")] == [
        "integer",
        "number",
        "category",
        "date",
    ]
    monkeypatch.setattr(data, "AT_ONCE", 2)
    again: dict = {}
    assert data.infer_types(lf, 60, signs=again) == usual and again == signs
    monkeypatch.setattr(data, "_plain_numbers", lambda *_: {})
    assert data.infer_types(lf, 60, signs=again) == usual and again == signs


def test_many_columns_are_shuffled_once_and_the_best_of_them_more_often(tmp_path, monkeypatch):
    p = lc.create(tmp_path / "p", "classification")
    p.add(wide_rows(30), "parts")
    p.roles("parts", grade="target")
    p.split("parts", "stratified")
    usual = p.train("logistic")["explanation"]
    assert "once" not in usual
    monkeypatch.setattr(training, "CLOSELY", 10)
    monkeypatch.setattr(answers, "WIDE", 5)
    found = p.train("logistic", prep={"scale": "robust"})["explanation"]
    assert found["once"] == 20 and len(found["permutation"]) == 30
    assert sum(one["sd"] > 0 for one in found["permutation"]) <= 10
    assert {one["feature"] for one in found["permutation"][:2]} == {"m0", "m1"}


@pytest.mark.parametrize("several", [False, True])
def test_a_wide_linear_model_answers_as_before_when_one_column_changes(monkeypatch, several):
    rows = wide_rows(12).with_columns(kind=pl.Series(["a", "b", None, "c"] * 30))
    if several:
        rows = rows.with_columns(grade=pl.Series(["good", "bad", "fair"] * 40))
    classes = sorted(rows["grade"].unique())
    features = [c for c in rows.columns if c != "grade"]
    spec = spec_for("logistic", features=features, target="grade") | {"classes": classes}
    fitted = core.fit_pipeline(rows, spec)
    monkeypatch.setattr(answers, "WIDE", 5)
    asked = answers.Answers(fitted, rows)
    for columns in (["m0"], ["kind"], ["m3", "kind"]):
        other = rows.select(columns).reverse()
        [found] = asked.with_other([other])
        expected = core.predict_pipeline(fitted, rows.with_columns(other.get_columns()))[0]
        np.testing.assert_allclose(found, expected, rtol=1e-12)


def test_a_note_tells_codes_from_free_text(tmp_path):
    rows = wide_rows(2).with_columns(
        account=pl.Series([f"0{i * 7919 % 99991:05d}" for i in range(120)]),
        remark=pl.Series([f"paid in {i * 31} parts" for i in range(120)]),
    )
    p = lc.create(tmp_path / "p", "classification")
    p.add(rows, "payments")
    p.roles("payments", grade="target")
    p.split("payments", "stratified")
    notes = " ".join(p.train("logistic")["notes"])
    assert "'account' holds many different codes or names and was left out" in notes
    assert "'remark' is free text and was left out" in notes


def test_a_spreadsheet_if_names_the_function_to_use():
    with pytest.raises(PipelineError, match="Use if_else for a choice"):
        core.compile_formula("if(a == 2, 1, 0)", pl.Schema({"a": pl.Int64}))


@pytest.mark.parametrize("head", ["id,temp,hum\n-,degC,percent\n", "INFO,disk,ok\n"])
def test_a_table_with_doubtful_names_is_updated_without_asking(tmp_path, head):
    def write(path, n):
        line = "{i},{i}.5,{i}\n" if "temp" in head else "INFO,net,slow\nWARN,disk,ok\n"
        path.write_text(head + "".join(line.format(i=i) for i in range(n)))

    p = lc.create(tmp_path / "p", "analysis")
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    write(tmp_path / "a.csv", 20)
    write(inbox / "one.csv", 20)
    with pytest.raises(PipelineError, match="names"):
        p.add(tmp_path / "a.csv", "a")
    with pytest.raises(PipelineError, match="names"):
        p.add(inbox, "all", as_one=True)
    with pytest.MonkeyPatch.context() as old:  # as versions before 0.2.0b6 took them
        old.setattr(data, "doubt_names", lambda *_: None)
        p.add(tmp_path / "a.csv", "a")
        p.add(inbox, "all", as_one=True)
    write(tmp_path / "a.csv", 30)
    write(inbox / "one.csv", 30)
    assert p.refresh("a", settle=0)["fresh"] and p.refresh("all", settle=0)["fresh"]
    assert actions.look_at_file(p.store, str(tmp_path / "a.csv"), like="a")["questions"] == []
    with pytest.raises(PipelineError, match="names"):
        p.add(tmp_path / "a.csv", "new")
    pipelines.save(p.store, "nightly", "a", settle=0)
    write(tmp_path / "a.csv", 40)
    assert main(["refresh", "nightly", "--scheduled", "-p", str(p.store.path)]) == 0
    assert p.frame("a").height > 40
