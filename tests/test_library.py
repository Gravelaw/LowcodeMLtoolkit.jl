"""Saved things: the same rule for every kind, and the same cells and scores in another project."""

import json
import shutil

import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import data, library, networks, reuse, training
from lowcodeml.cli import main
from lowcodeml.portable import PipelineError

FIXES = {"steps": [{"op": "derive", "name": "double", "formula": "age * 2"}], "columns": {"age": "number"}}
PREP = {"prep": {"scale": "robust", "columns": {"age": {"bins": 5}}}}
SEARCH = {
    "model": "lightgbm",
    "task": "classification",
    "search": {"trials": 3, "space": {"num_leaves": {"from": 4, "to": 32}, "min_child_samples": [5, 20]}},
}
BLOCK = {
    "nodes": [
        {"id": "entry", "kind": "entry", "settings": {}},
        {"id": "dense_1", "kind": "dense", "settings": {"units": 8, "activation": "relu"}},
        {"id": "exit", "kind": "exit", "settings": {}},
    ],
    "edges": [["entry", "dense_1"], ["dense_1", "exit"]],
    "blocks": {},
}
REPORT = {
    "title": "Monthly",
    "style": "plain",
    "entries": [
        {"block": "heading", "text": "Pay", "level": 1},
        {
            "title": "Rows by city",
            "asks": {"action": "summarize", "params": {"table": "people", "by": ["city"]}},
        },
    ],
}
SUMMARY = {"sql": "(max(age) - min(age))", "columns": {"age": "number"}}
ALL = {
    "fixes": FIXES,
    "preparation": PREP,
    "search": SEARCH,
    "block": BLOCK,
    "report": REPORT,
    "summary": SUMMARY,
}


def other(kind):
    """The same kind of thing with something else in it."""
    new = json.loads(json.dumps(ALL[kind]))
    if kind == "fixes":
        new["steps"][0]["formula"] = "age * 3"
    elif kind == "preparation":
        new["prep"]["scale"] = "minmax"
    elif kind == "search":
        new["search"]["trials"] = 4
    elif kind == "summary":
        new["sql"] = "median(age)"
    elif kind == "report":
        new["entries"][0]["text"] = "Income"
    else:
        new["nodes"][1]["settings"]["units"] = 16
    return new


# ---- the rule of versions


@pytest.mark.parametrize("kind", library.KINDS)
def test_a_version_never_changes_and_its_number_is_never_used_again(kind, user_folder):
    first = library.save(kind, "Mine", ALL[kind], "the first")
    file = library.folder(kind) / "Mine" / "0001.json"
    before = file.read_bytes()
    assert library.save(kind, "Mine", ALL[kind], "the first")["unchanged"]
    second = library.save(kind, "Mine", other(kind), "the second")
    assert (first["version"], second["version"], second["versions"]) == (1, 2, [1, 2])
    assert file.read_bytes() == before and library.get(kind, "Mine@1")["note"] == "the first"
    assert (
        library.newer(kind, library.stamp(first)) == 2 and library.newer(kind, library.stamp(second)) is None
    )

    library.delete(kind, "Mine")
    assert library.names(kind) == [] and library.newer(kind, library.stamp(first)) is None
    with pytest.raises(PipelineError, match=r"called 'Mine'\. None is saved yet"):
        library.get(kind, "Mine")
    assert library.save(kind, "mine", ALL[kind])["version"] == 3, "also with other capitals"
    with pytest.raises(PipelineError, match="already one called 'mine'"):
        library.save(kind, "MINE", ALL[kind])


@pytest.mark.parametrize("kind", library.KINDS)
def test_a_file_brings_the_same_thing_to_another_computer(kind, tmp_path, monkeypatch):
    here = library.save(kind, "Mine", ALL[kind], "for the team")
    file = library.as_file(kind, "Mine")
    monkeypatch.setenv("ITHAX_ML_HOME", str(tmp_path / "elsewhere"))
    assert library.from_file(file["text"], keep=False)["name"] == "Mine" and library.names(kind) == []
    there = library.from_file(file["text"])
    assert (there["version"], there["note"]) == (1, "for the team") and there["checksum"] == here["checksum"]


def test_what_a_file_may_not_hold():
    text = library.save("fixes", "Mine", FIXES) and library.as_file("fixes", "Mine")["text"]
    with pytest.raises(PipelineError, match="changed after it was saved"):
        library.from_file(text.replace("age * 2", "age * 9"))
    with pytest.raises(PipelineError, match="holds a set of fixes, not a preparation"):
        library.from_file(text, only="preparation")
    with pytest.raises(PipelineError, match="newer version of the app"):
        library.from_file(text.replace('"format": 1', '"format": 2'))
    with pytest.raises(PipelineError, match="2 MB"):
        library.from_file(" " * 2_000_001)
    for bad in ("[]", "{}", "no", '{"ithax-ml": "saved", "format": 1, "kind": "models"}'):
        with pytest.raises(PipelineError):
            library.from_file(bad)
    code = {"steps": [{"op": "python", "function": "clean"}]}
    with pytest.raises(PipelineError, match="Python code"):
        library.save("fixes", "Code", code)
    with pytest.raises(PipelineError, match="no setting code"):
        library.save("fixes", "Code", {"steps": [{**FIXES["steps"][0], "code": "x"}]})
    with pytest.raises(PipelineError, match="comes with the app"):
        library.save("block", "Residual block", BLOCK)


def test_a_damaged_file_is_named_and_hides_no_other(user_folder):
    for name in ("Good", "Bad", "Odd"):
        library.save("fixes", name, FIXES)
    (user_folder / "fixes" / "Bad" / "0001.json").write_text("{", encoding="utf-8")
    odd = user_folder / "fixes" / "Odd" / "0001.json"
    odd.write_text(odd.read_text(encoding="utf-8").replace("age * 2", "age * 7"), encoding="utf-8")
    found = {e["name"]: e for e in library.saved("fixes")}
    assert "damaged" not in found["Good"] and found["Bad"]["damaged"]
    (user_folder / "fixes" / "Bad" / "0001.json").write_text("[]")  # readable, and no saved thing
    found = {s["name"]: s for s in library.saved("fixes")}
    assert "damaged" not in found["Good"] and "is damaged" in found["Bad"]["why"]
    assert "changed outside the app" in found["Odd"]["why"]


def test_blocks_from_before_there_was_a_library_open_unchanged(user_folder):
    """As version 1 of the app wrote them: without kind or checksum."""
    folder = user_folder / "blocks" / "Old one"
    folder.mkdir(parents=True)
    old = {"name": "Old one", "version": 1, "created": "2026-12-26T00:00:00+00:00", "about": "words", **BLOCK}
    (folder / "0001.json").write_text(json.dumps(old, indent=2), encoding="utf-8")
    found = next(b for b in networks.list_blocks() if b["name"] == "Old one")
    assert found["nodes"] == BLOCK["nodes"] and found["about"] == found["note"] == "words"
    assert networks.save_block(BLOCK, "Old one", "words")["unchanged"]
    assert networks.get_block("Old one")["version"] == 1


# ---- values that would leave the project


def test_every_value_in_the_content_is_shown():
    steps = [
        {"op": "derive", "name": "kind", "formula": 'if_else(col("Total due") > 12.5, "north", city)'},
        {"op": "replace", "column": "city", "values": {"Oslo S": "Oslo"}},
        {"op": "blank", "columns": ["age"], "values": [999], "below": 0},
        {"op": "fill", "columns": ["note"], "value": "none"},
        {"op": "drop_missing", "columns": ["age"]},
    ]
    said = library.look("fixes", {"steps": steps})["values"]
    assert {v["where"]: set(v["values"]) for v in said} == {
        "fix 1": {12.5, "north"},
        "fix 2": {"Oslo S", "Oslo"},
        "fix 3": {999, 0},
        "fix 4": {"none"},
    }


# ---- fixes and new columns in a second project


@pytest.fixture
def shops(tmp_path):
    """Two projects with the same rows and other names for the columns."""
    rows = pl.DataFrame(
        {
            "Total due": [10.0, 25.5, None, 40.0, 7.0, 7.0],
            "round": [1, 2, 3, 4, 5, 5],
            "city": ["north", " north ", "South", None, "south", "south"],
        }
    )
    first, second = lc.create(tmp_path / "one"), lc.create(tmp_path / "two")
    rows.write_csv(tmp_path / "bills.csv")
    rows.rename({"Total due": "Sum [kr]", "round": "lap", "city": "place"}).write_csv(
        tmp_path / "faktura.csv"
    )
    first.add(tmp_path / "bills.csv")
    second.add(tmp_path / "faktura.csv")
    first.steps(
        "bills",
        [
            {"op": "tidy", "columns": ["city"], "case": "lower"},
            {"op": "derive", "name": "share", "formula": "[Total due] / round(round * 2)"},
            {
                "op": "derive",
                "name": "where",
                "formula": 'if_else(city == "city", "round", concat(city, "-round"))',
            },
            {"op": "derive", "name": "twice", "formula": "share * 2"},
        ],
    )
    return first, second


NAMES = {"Total due": "Sum [kr]", "round": "lap", "city": "place"}


def test_the_same_cells_with_other_column_names(shops):
    first, second = shops
    kept = first.save_for_all("fixes", "bills", table="bills")
    assert kept["columns"] == {"Total due": "number", "round": "number", "city": "text"}
    with pytest.raises(PipelineError, match="needs a column city, and faktura has none"):
        second.use_fixes("faktura", "bills")
    shown = second.use_fixes("faktura", "bills", NAMES, save=False)
    assert len(shown["rows"]) == 5 and "steps" not in shown
    assert second.store.table_entry("faktura")["steps"] == []

    done = second.use_fixes("faktura", "bills", NAMES)
    one, two = first.frame("bills"), second.frame("faktura")
    assert one.rows() == two.rows() and two.columns[-3:] == ["share", "where", "twice"]
    assert two["where"].to_list()[0] == "north-round"
    steps = second.store.table_entry("faktura")["steps"]
    assert {s["saved"]["name"] for s in steps} == {"bills"} and done["added"] == 4
    assert steps[1]["formula"] == "col('Sum [kr]') / round(lap * 2)"


def test_columns_that_do_not_fit(shops):
    first, second = shops
    first.save_for_all("fixes", "bills", table="bills")
    with pytest.raises(PipelineError, match="needs a number for Total due, and place holds text"):
        second.use_fixes("faktura", "bills", {**NAMES, "Total due": "place", "city": "place"})
    with pytest.raises(PipelineError, match="cannot both be the column lap"):
        second.use_fixes("faktura", "bills", {**NAMES, "Total due": "lap"})
    second.steps("faktura", [{"op": "derive", "name": "share", "formula": "lap"}])
    with pytest.raises(PipelineError, match="already has a column share"):
        second.use_fixes("faktura", "bills", NAMES)
    second.use_fixes("faktura", "bills", {**NAMES, "share": "part"})
    assert second.frame("faktura")["twice"].to_list() == first.frame("bills")["twice"].to_list()
    match = second.match_fixes("faktura", "bills")
    assert "lap" in match["columns"]["round"]["choices"] and match["taken"] == ["share", "where", "twice"]


def test_a_newer_version_is_offered_and_takes_the_place_of_the_old_one(shops):
    first, second = shops
    first.save_for_all("fixes", "bills", table="bills", which=[2, 4])
    second.use_fixes("faktura", "bills", NAMES_OF_TWO)
    second.steps(
        "faktura",
        [
            *second.store.table_entry("faktura")["steps"],
            {"op": "derive", "name": "more", "formula": "twice + 1"},
        ],
    )
    assert reuse.newer(second.store, "faktura") == {}
    first.steps(
        "bills",
        [
            {"op": "derive", "name": "share", "formula": "[Total due] / round"},
            {"op": "derive", "name": "twice", "formula": "share * 20"},
        ],
    )
    before = second.frame("faktura")
    first.save_for_all("fixes", "bills", table="bills")
    assert reuse.newer(second.store, "faktura") == {"fixes": {"bills": 2}}
    assert second.frame("faktura").equals(before), "nothing is taken by itself"
    second.use_fixes("faktura", "bills", NAMES_OF_TWO, instead=True)
    steps = second.store.table_entry("faktura")["steps"]
    assert [s["name"] for s in steps] == ["share", "twice", "more"] and steps[0]["saved"]["version"] == 2
    assert second.frame("faktura")["more"][0] == 201.0


NAMES_OF_TWO = {k: v for k, v in NAMES.items() if k != "city"}


def test_new_names_inside_saved_fixes(shops):
    first, second = shops
    steps = [
        {"op": "rename", "names": {"city": "town"}},
        {"op": "tidy", "columns": ["town"], "case": "upper"},
        {"op": "derive", "name": "city", "formula": 'concat(town, "!")'},
        {"op": "tidy", "columns": ["city"], "case": "title"},
    ]
    first.steps("bills", steps)
    assert first.save_for_all("fixes", "towns", table="bills")["columns"] == {"city": "text"}
    second.use_fixes("faktura", "towns", {"city": "place"})
    assert second.frame("faktura")["town"].to_list() == first.frame("bills")["town"].to_list()
    assert second.frame("faktura")["city"].to_list() == first.frame("bills")["city"].to_list()


# ---- preparations and values to try


def scores(run):
    return [run["summary"], run["trials"][0]["mean"], [t["params"] for t in run["trials"]]]


def again(project, tmp_path):
    """A second project with the same file and split."""
    second = lc.create(tmp_path / "again", task="classification")
    second.add(tmp_path / "people.csv")
    second.roles("people", left="target", id="id", branch="ignore", day="ignore")
    second.split("people")
    return second


def test_a_saved_preparation_gives_the_same_scores_elsewhere(split, tmp_path):
    settings = {"scale": "robust", "groups": 3, "columns": {"age": {"bins": 5}}}
    typed = split.train("logistic", prep=settings)
    split.save_for_all("preparation", "customers", table="people", prep=settings)
    second = again(split, tmp_path)
    used = second.train("logistic", prep="customers")
    assert used["summary"] == typed["summary"] and used["spec"]["prep"] == typed["spec"]["prep"]
    assert used["spec"]["prep_from"]["name"] == "customers" and used["spec"]["prep_from"]["version"] == 1
    assert "changed" not in used["spec"]["prep_from"] and "prep_from" not in typed["spec"]

    changed = second.train("logistic", prep={"saved": "customers@1", "groups": 0})
    assert changed["spec"]["prep_from"]["changed"] and changed["spec"]["prep"]["scale"] == "robust"

    second.prep("people", "customers")
    from_table = second.train("logistic")
    assert from_table["summary"] == typed["summary"] and from_table["spec"]["prep_from"]["version"] == 1
    second.prep("people", {"scale": "minmax"})
    assert "prep_from" not in second.store.table_entry("people")


def test_a_preparation_names_the_columns_that_are_not_here(split):
    settings = {"columns": {"age": {"bins": 5}, "weight_kg": {"outliers": "far"}}}
    library.save("preparation", "wide", {"prep": settings})
    run = split.train("logistic", prep="wide")
    assert run["spec"]["prep"]["columns"] == {"age": {"bins": 5}}
    assert any("settings for weight_kg, which is not an input" in n for n in run["notes"])
    assert reuse.listed("preparation", split.store, "people")[0]["missing"] == ["weight_kg"]


def test_a_grid_tries_whole_preparations(split):
    library.save("preparation", "tens", {"prep": {"bins": 10}})
    run = split.train("logistic", grid={"prep": ["auto", "tens", {}], "prep.unusual": [False, True]})
    assert len(run["trials"]) == 6
    assert [t["prep"]["prep"] for t in run["trials"]] == ["auto"] * 2 + ["tens@1"] * 2 + ["settings 3"] * 2
    best = run["trials"][run["best_trial"] - 1]["prep"]
    mark = run["spec"].get("prep_from")
    assert (mark is not None) == (best["prep"] == "tens@1")
    assert mark is None or bool(mark.get("changed")) == best["unusual"]


def test_saved_values_give_the_same_trials_as_typed_ones(split, tmp_path):
    typed = split.train("lightgbm", search=SEARCH["search"], params={"n_estimators": 20}, threads=1)
    split.save_for_all(
        "search", "small trees", model="lightgbm", search=SEARCH["search"], params={"n_estimators": 20}
    )
    second = again(split, tmp_path)
    used = second.train("lightgbm", search="small trees", threads=1)
    assert scores(used) == scores(typed)
    assert used["tuning"]["saved"]["name"] == "small trees" and "changed" not in used["tuning"]["saved"]
    fewer = second.train("lightgbm", search={"saved": "small trees", "trials": 2}, threads=1)
    assert len(fewer["trials"]) == 2 and fewer["tuning"]["saved"]["changed"]
    with pytest.raises(PipelineError, match="These values are for LightGBM"):
        second.train("logistic", search="small trees")


def test_values_for_a_drawing_belong_to_that_drawing(split):
    networks.save_network(split.store, "net", networks.template("simple"))
    networks.save_network(split.store, "deep", networks.template("careful"))
    given = {"search": {"space": {"dense_1.units": [8, 16]}}, "params": {"network": "net"}}
    split.save_for_all("search", "widths", model="custom_network", **given)
    found = library.get("search", "widths")
    assert "network" not in found["params"]
    graph = networks.get_network(split.store, "net")["graph"]
    for node in graph["nodes"]:
        node |= {"x": 5, "y": 6}
    reuse.check_drawing(found, {"net@1": graph})
    with pytest.raises(PipelineError, match="for another drawing"):
        reuse.check_drawing(found, {"deep@1": networks.get_network(split.store, "deep")["graph"]})


# ---- an empty library


def test_a_project_works_the_same_with_an_empty_library(split, tmp_path, user_folder):
    split.steps("people", [{"op": "derive", "name": "rich", "formula": "income > 50"}])
    split.save_for_all("fixes", "rich", table="people")
    split.save_for_all("preparation", "calm", table="people", prep={"outliers": "far"})
    split.save_for_all("search", "few", **{k: v for k, v in SEARCH.items() if k != "task"})
    library.save("block", "Mine", BLOCK)
    split.steps("people", [])
    split.use_fixes("people", "rich")
    split.prep("people", "calm")
    split.split("people")
    networks.save_network(split.store, "net", networks.template("simple"))
    before = split.train("lightgbm", search="few", threads=1)

    shutil.rmtree(user_folder)
    after = split.train("lightgbm", search=SEARCH["search"], threads=1)
    assert scores(after) == scores(before) and after["spec"] == before["spec"]
    split.steps("people", split.store.table_entry("people")["steps"])
    split.prep("people", {**split.store.table_entry("people")["prep"], "saved": before["spec"]["prep_from"]})
    assert split.store.table_entry("people")["prep_from"] == before["spec"]["prep_from"]
    rows = split.predict(before, tmp_path / "people.csv", tmp_path / "out.csv")
    assert rows["rows"] == 400 and split.export(before, tmp_path / "export")
    assert split.final_evaluation(before)
    assert training.get_run(split.store, before["id"])["tuning"]["saved"]["name"] == "few"
    assert data.step_log(split.store, "people")


# ---- the other doors


def test_a_saved_preparation_serves_groups_too(split):
    split.save_for_all("preparation", "calm", table="people", prep={"columns": {"age": {"bins": 4}}})
    found = split.find_groups("people", 3, prep="calm")
    assert found["spec"]["prep_from"]["name"] == "calm"
    assert found["spec"]["prep"]["columns"] == {"age": {"bins": 4}}
    assert "Used the saved preparation calm, version 1." in found["notes"]


def test_settings_by_hand_come_on_top_of_a_saved_preparation(split):
    split.save_for_all("preparation", "calm", table="people", prep={"columns": {"age": {"bins": 4}}})
    settings, mark = reuse.split_prep({"saved": "calm", "columns": {"income": {"bins": 3}}})
    assert settings["columns"] == {"age": {"bins": 4}, "income": {"bins": 3}} and mark["changed"]
    exact, _ = reuse.split_prep({"saved": mark, "columns": {}})  # a page sends all settings, not some
    assert exact["columns"] == {}


def test_the_values_a_run_tried_can_be_kept(split):
    ran = split.train("lightgbm", params={"n_estimators": 20}, search=SEARCH["search"], threads=1)
    given = reuse.search_of_run(split.store, ran["id"])
    reuse.save(split.store, "search", "small trees", **given)
    found = library.get("search", "small trees")
    assert found["params"] == {"n_estimators": 20} and found["search"] == SEARCH["search"]
    assert scores(split.train("lightgbm", search="small trees", threads=1)) == scores(ran)
    plain = split.train("logistic")
    with pytest.raises(PipelineError, match="did not search"):
        reuse.search_of_run(split.store, plain["id"])


def test_the_command_line_saves_uses_and_deletes(split, tmp_path, capsys):
    from lowcodeml.cli import main

    def run(*words, code=0):
        assert main([str(w) for w in words]) == code
        return "".join(capsys.readouterr())

    at = ("-p", split.store.path)
    split.steps("people", [{"op": "derive", "name": "rich", "formula": "income > 50"}])
    said = run("saved", "fixes", "rich", "people", *at, code=3)
    assert "fix 1: 50" in said and library.names("fixes") == []
    assert "Saved rich@1" in run("saved", "fixes", "rich", "people", "--yes", *at)
    assert "rich@1" in run("saved", "list")
    assert "Needs: income (number)" in run("saved", "show", "fixes", "rich")
    run("saved", "file", "fixes", "rich", tmp_path / "rich.json")
    assert "Saved copy@1" in run("saved", "add", tmp_path / "rich.json", "--name", "copy")
    assert "--yes" in run("saved", "delete", "fixes", "copy", code=3)
    assert "Deleted copy" in run("saved", "delete", "fixes", "copy", "--yes")
    split.steps("people", [])
    assert "Nothing was changed" in run("saved", "use", "rich", "people", "--try", *at)
    assert split.store.table_entry("people")["steps"] == []
    assert "Added 1 from rich, version 1" in run("saved", "use", "rich", "people", *at)
    assert "(from rich, version 1)" in run("origin", "people", "rich", *at)
    split.split("people")
    split.prep("people", {"outliers": "far"})
    run("saved", "preparation", "calm", "people", *at)
    run("train", "lightgbm", "--search", "--trials", "2", "--prep-from", "calm", "--prep", "bins=4", *at)
    first = training.list_runs(split.store)[-1]["id"]
    assert training.get_run(split.store, first)["spec"]["prep_from"]["changed"]
    run("saved", "search", "few", first, *at)
    run("train", "lightgbm", "--search-from", "few", *at)
    last = training.get_run(split.store, training.list_runs(split.store)[-1]["id"])
    assert last["id"] != first and last["tuning"]["saved"]["name"] == "few"


def test_the_values_of_each_kind_of_model_can_be_saved(split):
    given = {
        "search": {
            "trials": 4,
            "models": ["lightgbm", "random_forest"],
            "space": {"lightgbm.num_leaves": {"from": 4, "to": 16}},
        },
        "params": {"class_weight": "balanced", "lightgbm.n_estimators": 20, "random_forest.n_estimators": 10},
    }

    def tried(run):
        return [{k: v for k, v in t.items() if k != "seconds"} for t in run["trials"]]

    typed = split.train("auto", **given, threads=1)
    split.save_for_all("search", "two kinds", model="auto", **given)
    named = split.train("auto", search="two kinds", threads=1)
    assert tried(named) == tried(typed) and named["tuning"]["saved"]["name"] == "two kinds"
    reuse.save(split.store, "search", "of the run", **reuse.search_of_run(split.store, typed["id"]))
    assert library.get("search", "of the run")["params"] == given["params"]
    again = split.train("auto", search="of the run", threads=1)
    assert tried(again) == tried(typed)
    best = split.train(from_trial=f"{named['id']}:{named['best_trial']}")
    assert not best.get("tuning") and best["summary"] == named["summary"]


def test_going_on_keeps_where_the_values_came_from(split):
    split.save_for_all("search", "few", **{k: v for k, v in SEARCH.items() if k != "task"})
    library.save("preparation", "tens", {"prep": {"bins": 10}})
    first = split.train("lightgbm", search="few", prep="tens", threads=1)
    for kind, name in (("search", "few"), ("preparation", "tens")):
        library.delete(kind, name)
    more = split.train(continue_from=first["id"], search={"trials": 2})
    assert (
        more["tuning"]["saved"]["name"] == "few" and more["spec"]["prep_from"] == first["spec"]["prep_from"]
    )
    assert len(more["trials"]) == len(first["trials"]) + 2
    one = split.train(from_trial=f"{more['id']}:1")
    assert one["spec"]["prep_from"] == first["spec"]["prep_from"]


def test_one_trial_of_a_grid_of_preparations_can_be_a_run(split):
    library.save("preparation", "tens", {"prep": {"bins": 10}})
    grid = {"prep": ["auto", "tens", {}], "prep.unusual": [False, True]}
    run = split.train("logistic", grid=grid)
    for trial in run["trials"]:
        one = split.train(from_trial=f"{run['id']}:{trial['trial']}")
        assert one["summary"][run["metric"]]["mean"] == pytest.approx(trial["mean"], abs=1e-12)
        mark = one["spec"].get("prep_from")
        assert (mark is not None) == (trial["prep"]["prep"] == "tens@1")
        assert mark is None or bool(mark.get("changed")) == trial["prep"]["unusual"]


def test_a_half_written_file_can_be_replaced_or_deleted(user_folder):
    for name in ("Again", "Gone"):
        library.save("fixes", name, FIXES)
        (user_folder / "fixes" / name / "0001.json").write_text('{"name": "Ag', encoding="utf-8")
    assert library.save("fixes", "Again", FIXES)["version"] == 2
    assert main(["saved", "delete", "fixes", "Gone", "--yes"]) == 0
    assert library.names("fixes") == ["Again"]
    (user_folder / "fixes" / "Gone" / "last.json").write_text("", encoding="utf-8")
    assert library.save("fixes", "Gone", FIXES)["name"] == "Gone"


@pytest.mark.parametrize("steps", [5, [5], [{"op": "derive"}], None])
def test_a_file_with_wrong_content_is_named_in_the_list(user_folder, steps):
    library.save("fixes", "Good", FIXES)
    (user_folder / "fixes" / "Odd").mkdir()
    odd = {"name": "Odd", "version": 1, "created": "2026-12-26T00:00:00+00:00", "note": "", "steps": steps}
    (user_folder / "fixes" / "Odd" / "0001.json").write_text(
        json.dumps({**odd, "columns": {}}), encoding="utf-8"
    )
    found = {e["name"]: e for e in reuse.listed("fixes")}
    assert found["Odd"]["damaged"] and "damaged" not in found["Good"]
