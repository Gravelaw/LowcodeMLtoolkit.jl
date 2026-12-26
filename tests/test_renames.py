"""New names for columns: what follows them, and models that know the older ones (module CL-31 of the specs)."""

import json

import polars as pl
import pytest
from conftest import people

import lowcodeml as lc
from lowcodeml import actions, combine, dashboards, data, queries, renames, reshape, training
from lowcodeml.cli import main
from lowcodeml.portable import PipelineError

NEW = {"income": "Pay in €", "city": "town"}


def scores(path) -> list:
    """Predictions, without the ids."""
    frame = pl.read_csv(path)
    return frame.select(frame.columns[1:]).rows()


@pytest.fixture
def files(tmp_path):
    """New rows with the names the model learned, and the same rows with other names."""
    rows = people(60, seed=5).drop("left")
    rows.write_csv(tmp_path / "old.csv")
    rows.rename({"income": "Income"}).write_csv(tmp_path / "new.csv")
    return tmp_path


# ---- a table


def test_uses_types_rules_formulas_and_preparation_follow(project):
    p = project
    p.types("people", branch="category")
    p.roles("people", branch="ignore")
    p.steps("people", [{"op": "derive", "name": "rich", "formula": "income > 60 and city == 'income'"}])
    p.prep("people", {"columns": {"income": {"outliers": "iqr"}}})
    p.rules("people", [{"formula": "income >= 0"}])
    before = p.frame("people")
    found = p.rename("people", {"left": "gone", "branch": "Branch no", "income": "Pay in €"})
    assert found["names"] == {"left": "gone", "branch": "Branch no", "income": "Pay in €"}
    entry = p.store.manifest()["tables"]["people"]
    assert entry["roles"] == {"gone": "target", "id": "id", "Branch no": "ignore", "day": "ignore"}
    assert list(entry["prep"]["columns"]) == ["Pay in €"]
    assert entry["rules"] == [{"formula": "[Pay in €] >= 0"}]
    after = p.frame("people")
    assert after.rename({"gone": "left", "Branch no": "branch", "Pay in €": "income"}).equals(before)
    # A later formula uses the new name, and gives the numbers of the old one.
    p.steps("people", [*entry["steps"], {"op": "derive", "name": "double", "formula": "[Pay in €] * 2"}])
    assert p.frame("people")["double"].to_list() == [v * 2 for v in before["income"]]
    p.split("people")
    run = p.train(model="logistic")
    assert run["spec"]["target"] == "gone" and "Pay in €" in run["spec"]["features"]


def test_names_of_codes_and_several_measures_follow(project, tmp_path):
    p = project
    p.names("people", branch={1: "North", 2: "South"})
    p.measures("people", income="city")
    found = p.rename("people", {"branch": "Branch no", "income": "Pay in €", "city": "town"})
    assert "the names of its codes" in found["follows"]
    entry = p.store.manifest()["tables"]["people"]
    assert list(entry["codes"]) == ["Branch no"] and entry["measures"] == {"Pay in €": "town"}
    # The next version of the file still has its own names, and what was said stays.
    people(500, seed=9).write_csv(tmp_path / "people.csv")
    p.add(tmp_path / "people.csv", "people")
    entry = p.store.manifest()["tables"]["people"]
    assert list(entry["codes"]) == ["Branch no"] and entry["measures"] == {"Pay in €": "town"}
    p.steps("people", [])
    entry = p.store.manifest()["tables"]["people"]
    assert list(entry["codes"]) == ["branch"] and entry["measures"] == {"income": "city"}


def test_undo_brings_the_old_name_back(project):
    p = project
    entry = json.dumps(p.store.manifest()["tables"]["people"], sort_keys=True)
    p.rename("people", {"income": "pay", "left": "gone"})
    later = [
        *p.store.manifest()["tables"]["people"]["steps"],
        {"op": "derive", "name": "x", "formula": "pay * 2"},
    ]
    p.steps("people", later)
    x = p.frame("people")["x"].to_list()
    p.steps("people", later[1:])  # only the new names go, and the formula follows back
    [step] = p.store.manifest()["tables"]["people"]["steps"]
    assert step["formula"] == "income * 2" and p.frame("people")["x"].to_list() == x
    p.steps("people", [])
    assert json.dumps(p.store.manifest()["tables"]["people"], sort_keys=True) == entry


def test_two_columns_swap_names(project):
    before = project.frame("people")
    project.rename("people", {"age": "income", "income": "age"})
    after = project.frame("people")
    assert after["age"].to_list() == before["income"].to_list()
    assert after["income"].to_list() == before["age"].to_list()


@pytest.mark.parametrize(
    ("names", "words"),
    [
        ({"income": "age"}, "already a column age"),
        ({"income": " "}, "not empty"),
        ({"income": "__x"}, "reserved"),
        ({"income": "a", "age": "a"}, "several columns"),
        ({"nothing": "a"}, "No column named 'nothing'"),
    ],
)
def test_names_that_cannot_be_given(project, names, words):
    with pytest.raises(PipelineError, match=words):
        project.rename("people", names)
    assert project.store.manifest()["tables"]["people"]["steps"] == []


def test_all_names_are_tidied_at_once(tmp_path):
    names = ["Total due (%)", "total_due_pct", "customerId", "2024", "Größe", "?!", "fine"]
    pl.DataFrame({n: [i] for i, n in enumerate(names)}).write_csv(tmp_path / "t.csv")
    p = lc.create(tmp_path / "p")
    p.add(tmp_path / "t.csv")
    seen = p.rename("t", tidy=True, save=False)
    assert p.frame("t").columns[1:] == names  # only a preview
    assert seen["names"] == {
        "Total due (%)": "total_due_pct_2", "customerId": "customer_id", "2024": "c_2024", "Größe": "größe", "?!": "column",
    }  # fmt: skip
    p.rename("t", tidy=True)
    assert p.frame("t").row(0)[1:] == tuple(range(len(names)))
    assert p.rename("t", tidy=True)["names"] == {}


def test_a_query_is_named_and_not_changed_and_later_tables_are_behind(project):
    p = project
    sql = "SELECT city, avg(income) AS m FROM people GROUP BY city"
    queries.keep_query(p.store, sql, "pay")
    p.save_query(sql, "typed")
    found = p.rename("people", {"income": "pay"})
    assert [(b["what"], b["name"]) for b in found["by_hand"]] == [("query", "pay"), ("table", "typed")]
    assert found["behind"] == ["typed"]
    assert queries.queries(p.store)["saved"]["pay"]["sql"] == sql


def test_a_saved_chart_follows_and_shows_the_same_numbers(project):
    p = project
    p.save_chart(
        "Pay", p.chart("people", across="day:month", up="income", summary="mean", where="city != 'Lima'")
    )
    before = p.open_chart("Pay")
    found = p.rename("people", {"income": "Pay in €", "day": "Signed up", "city": "town"})
    assert "the saved chart Pay" in found["follows"]
    [kept] = p.saved_charts()
    assert kept["settings"]["across"] == "Signed up:month" and kept["settings"]["where"] == "town != 'Lima'"
    after = p.open_chart("Pay")
    numbers = [[list(row.values()) for row in drawn["result"]["rows"]] for drawn in (before, after)]
    assert [row[:2] for row in numbers[1]] == [row[:2] for row in numbers[0]]
    # Averages are added up in several threads, so the last digit can differ.
    assert [row[2] for row in numbers[1]] == pytest.approx([row[2] for row in numbers[0]])
    assert "mean of Pay in €" in after["result"]["rows"][0]
    p.steps("people", [])
    assert p.open_chart("Pay")["settings"] == before["settings"]


def test_charts_with_a_second_number_and_panels_follow(project):
    p = project
    p.steps("people", [{"op": "derive", "name": "more", "formula": "age * 2 + income"}])
    p.save_chart("Three", p.chart("people", across="age", up="income", also="more", kind="bubbles"))
    p.save_chart("Each", p.chart("people", across="age", up="income", panels="city", kind="scatter"))
    p.rename("people", {"age": "Years", "more": "Second", "city": "town"})
    three, each = (p.open_chart(name)["settings"] for name in ("Three", "Each"))
    assert (three["across"], three["also"]) == ("Years", "Second")
    assert (each["across"], each["panels"]) == ("Years", "town")


def test_a_dashboard_follows_and_a_filter_for_two_tables_is_named(project):
    p = project
    p.save_copy("people", "other")
    chart = p.chart("people", across="city", up="income", summary="mean")
    dashboards.add_to_dashboard(p.store, "Pay", "people", chart["settings"])
    dashboards.save_dashboard(
        p.store, "Pay", filters=[{"column": "income", "from": 20}, {"column": "city", "values": ["Oslo"]}]
    )
    found = p.rename("people", {"income": "pay"})
    assert "the dashboard Pay" in found["follows"] and found["by_hand"] == []
    held = dashboards.saved_dashboard(p.store, "Pay")
    assert held["charts"][0]["settings"]["up"] == "pay"
    assert held["filters"] == [{"column": "pay", "from": 20}, {"column": "city", "values": ["Oslo"]}]

    dashboards.add_to_dashboard(p.store, "Pay", "other", {"kind": "number"})
    found = p.rename("people", {"city": "town"})
    assert [(b["what"], b["columns"]) for b in found["by_hand"]] == [("dashboard", ["city"])]
    held = dashboards.saved_dashboard(p.store, "Pay")
    assert held["charts"][0]["settings"]["across"] == "town"
    assert held["filters"][1]["column"] == "city"


def test_fills_from_all_rows_move_to_the_preparation_under_the_new_name(tmp_path):
    p = lc.create(tmp_path / "p", task="analysis")
    people().write_csv(tmp_path / "people.csv")
    p.add(tmp_path / "people.csv")
    p.steps("people", [{"op": "fill", "columns": ["age"], "how": "median"}])
    p.rename("people", {"age": "Age now"})
    p.save_copy("people", "kept")
    p.rename("kept", {"Age now": "years"})
    actions.set_task(p.store, "classification")
    p.roles("people", left="target", id="id")
    p.split("people", move_fills=True)
    entry = p.store.manifest()["tables"]["people"]
    assert [s["op"] for s in entry["steps"]] == ["rename"]
    assert entry["prep"]["columns"] == {"Age now": {"numeric_missing": "median"}}
    p.roles("kept", left="target", id="id")
    assert any("Blanks in years were filled" in w for w in p.split("kept")["warnings"])


# ---- the next file


def test_the_next_file_may_keep_the_old_name(project, tmp_path):
    p = project
    p.rename("people", {"income": "pay"})
    people(200, seed=3).write_csv(tmp_path / "next.csv")
    p.add(tmp_path / "next.csv", "people")
    assert p.frame("people").height == 200 and "pay" in p.frame("people").columns
    assert p.store.manifest()["tables"]["people"]["roles"]["left"] == "target"


def test_the_next_file_may_have_the_new_name(project, tmp_path):
    p = project
    p.rename("people", {"income": "pay"})
    rows = people(200, seed=3)
    rows.rename({"income": "pay"}).write_csv(tmp_path / "next.csv")
    p.add(tmp_path / "next.csv", "people")
    assert p.frame("people")["pay"].to_list() == rows["income"].to_list()


# ---- models


@pytest.mark.parametrize("model", ["logistic", "lightgbm", "neural_network"])
def test_a_model_from_before_reads_the_renamed_table_with_the_same_predictions(split, files, model):
    p = split
    p.register(p.train(model=model), "churn")
    p.add(files / "old.csv", "fresh")
    before = actions.score(p.store, source="fresh", name="a.csv", model="churn@1")
    p.rename("fresh", {"income": "Pay in €", "city": "town"})
    after = actions.score(p.store, source="fresh", name="b.csv", model="churn@1")
    assert scores(before["path"]) == scores(after["path"])
    assert actions.missing_columns(p.store, "fresh", model="churn@1")["missing"] == []
    drift = actions.drift_check(p.store, "churn@1", "fresh", min_rows=20)
    assert {c["column"] for c in drift["columns"]} >= {"income", "city"}


def test_one_answer_serves_all_doors_with_the_same_predictions(split, files, capsys):
    p = split
    run = p.train(model="logistic")
    p.register(run, "churn")
    p.add(files / "old.csv", "old")
    p.add(files / "new.csv", "new")
    want = scores(actions.score(p.store, source="old", name="old.csv", model="churn@1")["path"])
    asked = actions.missing_columns(p.store, "new", model="churn@1")
    assert asked["missing"] == ["income"]
    assert asked["same"] == [{"column": "income", "candidate": "Income", "similar_values": True}]
    with pytest.raises(PipelineError, match="income"):  # nothing is matched by itself
        actions.score(p.store, source="new", name="x.csv", model="churn@1")

    words = ["score", "--in", str(files / "new.csv"), "-p", str(p.store.path), "--model", "churn@1"]
    assert main([*words, "--out", str(files / "wrong.csv"), "--rename", "city=income"]) != 0
    assert main([*words, "--out", str(files / "none.csv")]) != 0  # a refused answer is not kept
    capsys.readouterr()
    assert main([*words, "--out", str(files / "cli.csv"), "--rename", "Income=income"]) == 0
    assert scores(files / "cli.csv") == want
    # From now on, files with the same columns need no answer, on the page as well.
    assert main([*words, "--out", str(files / "again.csv")]) == 0
    assert actions.missing_columns(p.store, "new", model="churn@1")["missing"] == []
    page = actions.score(p.store, source="new", name="page.csv", model="churn@1")
    assert scores(files / "again.csv") == scores(page["path"]) == want
    assert "Income was used as income." in page["notes"]
    p.predict(run, files / "new.csv", files / "py.csv", rename={"Income": "income"})
    assert scores(files / "py.csv") == want
    assert p.drift("churn@1", files / "new.csv", min_rows=20)["rows"] == 60


def test_types_that_do_not_fit_are_refused(split, files):
    p = split
    p.register(p.train(model="logistic"), "churn")
    rows = people(60, seed=5).drop("left", "income").with_columns(Income=pl.lit("much"))
    rows.write_csv(files / "words.csv")
    p.add(files / "words.csv", "words")
    assert actions.missing_columns(p.store, "words", model="churn@1")["same"] == []
    with pytest.raises(PipelineError, match="Income cannot be used as income"):
        actions.score(p.store, source="words", name="x.csv", model="churn@1", rename={"Income": "income"})


def test_a_run_from_before_is_exported_and_found_by_the_new_name(split):
    p = split
    run = p.train(model="logistic")
    p.register(run, "churn")
    p.rename("people", {"income": "pay", "left": "gone"})
    assert p.export(run)["path"]
    found = p.origin("people", "pay")
    assert found["models"][0]["model"] == "churn"


def test_the_kind_of_model_can_change_after_a_new_name(project):
    p = project
    p.rename("people", {"income": "Pay in €", "left": "gone"})
    p.split("people")
    for model in ("lightgbm", "neural_network"):
        run = p.train(model=model)
        assert "Pay in €" in run["spec"]["features"]


# ---- the command line


def test_new_names_from_the_command_line(project, capsys):
    where = ["-p", str(project.store.path)]
    words = ["clean", "people", "--rename", "income=pay", *where]
    assert main([*words, "--dry-run"]) == 0
    assert "income -> pay" in capsys.readouterr().out
    assert "income" in project.frame("people").columns
    assert main(words) == 0
    assert "pay" in project.frame("people").columns
    assert main(["clean", "people", "--tidy-names", *where]) == 0
    assert "All names stay" in capsys.readouterr().out


def test_names_of_outcomes_and_ids_that_count_once_follow(project, tmp_path):
    p = project
    p.roles("people", city="target", left="feature", branch="group", each_id_once=True)
    p.outcomes("people", {"Lima": "Oslo"})
    p.rename("people", {"city": "Home", "branch": "Office", "age": "Years"})
    p.split("people", folds=3)
    split = p.store.manifest()["active_split"]["id"]
    assert training.get_split(p.store, split)["outcomes"] == {"Lima": "Oslo"}
    run = p.train("lightgbm", params={"n_estimators": 10})
    assert run["spec"]["once"] == "Office" and not training.get_split(p.store, split)["stale"]
    p.register(run, "homes")
    people(1500, seed=4).write_csv(tmp_path / "next.csv")
    people(1500, seed=4).rename({"branch": "Office"}).write_csv(tmp_path / "new.csv")
    first, second = (p.drift("homes@1", tmp_path / f"{n}.csv") for n in ("next", "new"))
    assert first["columns"] == second["columns"] and first["prediction"] == second["prediction"]


def test_a_formula_keeps_its_strings():
    step = {"op": "derive", "name": "a", "formula": "if_else(income > 2, 'income', [city x])"}
    done = renames.core.rename_step(step, {"income": "Pay", "city x": "town"})
    assert done["formula"] == "if_else(Pay > 2, 'income', town)"


def visits(p, folder, name="v"):
    rows = [(w, v, 10.0 * w + v, w + v / 10) for w in (1, 2, 3) for v in (1, 2)]
    pl.DataFrame(rows, schema=["who", "visit", "value", "value_new"], orient="row").write_csv(
        folder / f"{name}.csv"
    )
    pl.DataFrame({"who": [1, 2, 3], "age": [30, 40, 50]}).write_csv(folder / "f.csv")
    p.add(folder / f"{name}.csv")
    p.add(folder / "f.csv")


SWAPPED = {"value": "value_old", "value_new": "value"}


def as_update(p, name):
    """The settings that the page opens with "Change the combination"."""
    from lowcodeml.api import _table

    return _table(p.store, name)["options"]


@pytest.mark.parametrize("raw", [True, False], ids=["as stored", "as on the page"])
def test_a_combination_keeps_its_column_when_the_name_is_used_again(project, tmp_path, raw):
    p = project
    visits(p, tmp_path)
    p.combine("f", "v", on="who", repeats="summary", measures={"value": ["average"]}, save="c")
    p.reshape("v", way="columns", row=["who"], names="visit", values=["value"], save="s")
    version = p.store.table_entry("c")["snapshot"]
    p.rename("v", SWAPPED)
    stored = lambda n: data.table_meta(p.store, n)["options"] if raw else as_update(p, n)  # noqa: E731
    recipe, shape = dict(stored("c")["combine"]), dict(stored("s")["reshape"])
    if not raw:
        assert recipe["measures"] == {"value_old": ["average"]} and "named" not in recipe | shape
    combine.save(p.store, "c", **recipe)
    now = p.frame("c")
    assert now["average_value_old"].to_list() == [11.5, 21.5, 31.5] and "average_value" not in now.columns
    reshape.save(p.store, "s", **shape)
    assert p.frame("s")["value_old_1"].to_list() == [11.0, 21.0, 31.0]
    # Saved again after the names went around, the settings mean the columns of that day.
    p.rename("v", {"value": "x"})
    combine.save(p.store, "c", **data.table_meta(p.store, "c")["options"]["combine"])
    assert p.frame("c")["average_value_old"].to_list() == [11.5, 21.5, 31.5]
    assert p.store.table_entry("c")["snapshot"] != version


def test_new_names_go_on_through_made_tables(project, tmp_path):
    p = project
    visits(p, tmp_path)
    p.reshape("v", way="columns", row=["who"], names="visit", values=["value"], save="s")
    p.steps("s", [{"op": "derive", "name": "more", "formula": "value_2 - value_1"}])
    p.combine("f", "s", on="who", save="cs")
    before = p.frame("cs").sort("who")
    found = p.rename("v", {"who": "person", "value": "level", "visit": "session"})
    assert found["behind"] == ["s", "cs"]  # in the order in which to make them again
    again = lambda name, how, make: make.save(p.store, name, **as_update(p, name)[how])  # noqa: E731
    said = again("s", "reshape", reshape)["notes"]
    assert any("who is now person" in n for n in said)
    assert set(p.frame("s").columns) >= {"person", "level_1", "level_2", "more"}
    again("cs", "combine", combine)
    now = p.frame("cs").sort("who")
    assert now["level_1"].to_list() == before["value_1"].to_list()
    assert now["more"].to_list() == before["more"].to_list()
    assert set(p.origin("s")) >= {"person", "level_1", "more"}
    # A name that somebody gave in the made table stays, and a second new name goes on too.
    p.rename("s", {"level_1": "first"})
    p.rename("v", {"level": "height"})
    again("s", "reshape", reshape)
    assert {"person", "first", "height_2", "more"} <= set(p.frame("s").columns)
    again("s", "reshape", reshape)  # nothing new: nothing changes
    assert {"person", "first", "height_2", "more"} <= set(p.frame("s").columns)
    again("cs", "combine", combine)
    assert p.frame("cs").sort("who")["height_2"].to_list() == before["value_2"].to_list()


def test_the_columns_beside_a_target_are_still_known_after_a_new_name(project, tmp_path):
    p = project
    visits(p, tmp_path)
    p.combine("f", "v", on="who", repeats="summary", measures={"value": ["average", "highest"]}, save="c")
    beside = data.left_out(p.store, "c", "average_value")
    assert beside["highest_value"] == "same rows"
    p.rename("v", {"value": "level"})
    combine.save(p.store, "c", **as_update(p, "c")["combine"])
    assert data.left_out(p.store, "c", "average_level")["highest_level"] == "same rows"


def test_an_update_without_new_names_makes_the_same_table(project, tmp_path):
    """Another version would throw its test rows away. Tables from before this was kept have no `named`."""
    p = project
    visits(p, tmp_path)
    p.combine("f", "v", on="who", repeats="summary", save="c")
    was = p.store.table_entry("c")["snapshot"]
    recipe = data.table_meta(p.store, "c")["options"]["combine"]
    assert recipe["named"] == {"f": {}, "v": {}}
    combine.save(p.store, "c", **as_update(p, "c")["combine"])
    assert p.store.table_entry("c")["snapshot"] == was


def test_rows_without_an_id_are_told_when_they_become_one(project, tmp_path):
    p = project
    pl.DataFrame({"who": [1, 1, None, None], "visit": [1, 2, 1, 2], "x": [1.0, 2, 3, 4]}).write_csv(
        tmp_path / "b.csv"
    )
    p.add(tmp_path / "b.csv")
    found = p.reshape("b", way="columns", row=["who"], names="visit", values=["x"])
    assert any(w.startswith("2 rows have no who. They become one row together") for w in found["warnings"])


def test_a_reshaped_table_stays_right_however_often_it_is_updated(project, tmp_path):
    p = project
    visits(p, tmp_path)
    shape = {"way": "columns", "row": ["who"], "names": "visit"}
    p.reshape("v", **shape, values=["value", "value_new"], save="s")
    p.combine("f", "s", on="who", columns=["value_1"], save="cs")
    p.reshape("v", **shape, values=["value"], save="plain")
    first = p.frame("cs").sort("who")["value_1"].to_list()
    p.rename("v", {"value": "value_new", "value_new": "value"})
    for _ in range(3):
        reshape.save(p.store, "s", **as_update(p, "s")["reshape"])
        combine.save(p.store, "cs", **as_update(p, "cs")["combine"])
        now = p.frame("cs").sort("who")
        assert [now[c].to_list() for c in now.columns if c.startswith("value")] == [first]
    # A column that is called like a table of the project.
    p.rename("v", {"value_new": "f"})
    for _ in range(3):
        reshape.save(p.store, "plain", **as_update(p, "plain")["reshape"])
        assert p.frame("plain").sort("who")["f_1"].to_list() == [11.0, 21.0, 31.0]
    assert data.table_meta(p.store, "plain")["options"]["reshape"]["named"]["v"]["f"] == ["file", "value"]


def test_a_table_from_before_names_were_kept_takes_the_names_of_today(project, tmp_path):
    """Nobody knows if its settings are older than the new names, so nothing is translated by guess."""
    p = project
    visits(p, tmp_path)
    p.rename("v", SWAPPED)
    p.combine("f", "v", on="who", repeats="summary", measures={"value": ["average"]}, save="c")
    p.reshape("v", way="columns", row=["who"], names="visit", values=["value"], save="s")
    for name, kind in (("c", "combine"), ("s", "reshape")):
        path = p.store.path / "data" / p.store.table_entry(name)["snapshot"] / "meta.json"
        meta = json.loads(path.read_text(encoding="utf-8"))
        del meta["options"][kind]["named"]
        path.write_text(json.dumps(meta), encoding="utf-8")
    before = p.frame("c")["average_value"].to_list()
    said = combine.save(p.store, "c", **as_update(p, "c")["combine"])["notes"]
    assert p.frame("c")["average_value"].to_list() == before == pytest.approx([1.15, 2.15, 3.15])
    assert any(n.startswith("value of v: this name belonged to another column before") for n in said)
    reshape.save(p.store, "s", **as_update(p, "s")["reshape"])
    assert p.frame("s").sort("who")["value_1"].to_list() == [1.1, 2.1, 3.1]
    # From now on it is known, also after yet another name.
    p.rename("v", {"value": "x", "value_old": "value"})
    said = combine.save(p.store, "c", **as_update(p, "c")["combine"])["notes"]
    assert p.frame("c")["average_x"].to_list() == pytest.approx(before)
    assert not any("belonged to another column" in n for n in said)


def test_rows_with_one_blank_id_beside_another_are_told_too(project, tmp_path):
    p = project
    rows = {"who": [1, 1, None, None], "g": ["a"] * 4, "visit": [1, 2, 1, 2], "x": [1.0, 2, 3, 4]}
    pl.DataFrame(rows).write_csv(tmp_path / "b.csv")
    p.add(tmp_path / "b.csv")
    said = p.reshape("b", way="columns", row=["who", "g"], names="visit", values=["x"])["warnings"]
    assert any(w.startswith("2 rows have no who. Those with the same g become one row") for w in said)
    assert not any("no g" in w or "as if they belonged to nobody" in w for w in said)
