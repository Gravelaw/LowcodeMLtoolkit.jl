"""What the workbench finds to clean, the fixes that need no formula, and the preparation kept with a table."""

import json

import openpyxl
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import data, space, store_files
from lowcodeml.clean import blank_map, count_blanks, fill_effect
from lowcodeml.forecasting import history_plan
from lowcodeml.portable import ROW, PipelineError, formula_columns
from lowcodeml.training import get_run, get_split


@pytest.fixture
def messy(tmp_path):
    """60 different players, 2 of them twice, with every kind of problem in a column of its own."""
    rows = range(60)
    df = pl.DataFrame(
        {
            "id": rows,
            "height": [999 if i % 20 == 0 else 68 + i % 12 for i in rows],
            "college": [
                ["Ohio State", "Ohio State", "OHIO STATE", "Ohio  State", "Rome"][i % 5] for i in rows
            ],
            "position": [["WR", "CB", "unknown"][i % 3] for i in rows],
            "round": [None if i % 4 == 0 else 1 + i % 7 for i in rows],
            "pick": [None if i % 4 == 0 else 10 + i for i in rows],
            "speed": ["fast" if i == 7 else str(i / 10) for i in rows],
            "league": ["NFL"] * 60,
            "born": [f"2000-01-{1 + i % 28:02d}" for i in rows],
            "made": ["yes" if i % 5 else "no" for i in rows],
        }
    )
    pl.concat([df, df[:2]]).write_csv(tmp_path / "t.csv")
    p = lc.create(tmp_path / "p", task="classification")
    p.add(tmp_path / "t.csv")
    p.roles("t", made="target")
    return p


def test_every_problem_is_found_and_its_step_fixes_it(messy):
    found = {f["kind"]: f for f in messy.suggest_cleaning("t")["found"] if f["columns"] != ["position"]}
    assert found["repeated rows"]["rows"] == 2
    assert found["spelling"]["steps"][0]["values"] == {
        "OHIO STATE": "Ohio State",
        "Ohio  State": "Ohio State",
    }
    assert found["unknown"]["steps"] == [{"op": "blank", "columns": ["height"], "values": [999]}]
    assert found["numbers as text"]["types"] == {"speed": "number"}
    assert found["constant"]["roles"] == {"league": "ignore"}
    assert [g["columns"] for g in found["blanks"]["groups"]] == [["round", "pick"]]

    again = messy.suggest_cleaning("t")
    messy.types("t", accept_blanks=True, **found["numbers as text"]["types"])
    messy.roles("t", league="ignore")
    messy.steps("t", [s for f in again["found"] for s in f.get("steps", [])])
    assert [f["kind"] for f in messy.suggest_cleaning("t")["found"]] == ["blanks"]
    df = messy.frame("t")
    assert df.height == 60 and df["height"].max() == 79
    assert set(df["college"]) == {"Ohio State", "Rome"} and set(df["position"]) == {"WR", "CB", None}


def test_codes_and_ordinary_numbers_are_left_alone(tmp_path):
    rows = range(200)
    pl.DataFrame(
        {
            "zip": [f"{i:05d}" for i in rows],
            "score": [i % 100 for i in rows],  # 99 is only the highest score
            "city": [["Oslo", "Rome"][i % 2] for i in rows],
        }
    ).write_csv(tmp_path / "t.csv")
    p = lc.create(tmp_path / "p")
    p.add(tmp_path / "t.csv")
    p.types("t", zip="text")
    assert p.suggest_cleaning("t")["found"] == []


def test_codes_in_a_family_of_answers_are_one_finding(tmp_path):
    """-9 in numbered columns with a short scale. One such column, or one that is no scale, can be honest."""
    rows = range(200)
    data = {"nr": rows} | {
        f"QOL_{k}": [-9 if (i + k) % 20 == 0 else i % 5 for i in rows] for k in range(1, 5)
    }
    data |= {f"temp_{k}": [-9 if i % 10 == 0 else 20 + i % 3 for i in rows] for k in range(1, 5)}
    data |= {"points": [-9 if i % 20 == 0 else i % 5 for i in rows]}
    data |= {"dose": [i * 0.5 for i in rows]}  # no row is a copy
    data |= {f"vas_{k}": [999 if (i + k) % 50 == 0 else i % 100 for i in rows] for k in range(1, 4)}
    pl.DataFrame(data).write_csv(tmp_path / "t.csv")
    p = lc.create(tmp_path / "p")
    p.add(tmp_path / "t.csv")
    result = p.suggest_cleaning("t")
    assert [(f["columns"], f["steps"][0]["values"]) for f in result["found"]] == [
        ([f"QOL_{k}" for k in range(1, 5)], [-9]),
        ([f"vas_{k}" for k in range(1, 4)], [999]),
    ]
    assert result["found"][0]["text"].startswith("QOL (4 columns) is -9 in 10 rows of each column")
    assert "can be missed" in result["limits"]
    p.steps("t", result["found"][0]["steps"])
    assert p.frame("t")["QOL_3"].min() == 0 and p.frame("t")["points"].min() == -9


def test_unk_and_a_letter_beside_its_word(tmp_path):
    rows = range(120)
    pl.DataFrame(
        {
            "nr": rows,
            "smoker": [["N", "Y", "UNK"][i % 3] for i in rows],
            "airport": [["OSL", "JFK", "UNK", "Rome"][i % 4] for i in rows],
            "sex": [["M", "F", "F", "Male"][i % 4] for i in rows],
            "blood": [["A", "B", "AB", "O"][i % 4] for i in rows],
        }
    ).write_csv(tmp_path / "t.csv")
    p = lc.create(tmp_path / "p")
    p.add(tmp_path / "t.csv")
    unknown, question = p.suggest_cleaning("t")["found"]
    assert unknown["steps"] == [{"op": "blank", "columns": ["smoker"], "values": ["UNK"]}]
    assert question["text"] == 'sex has "Male" beside "M". Is that the same?'
    assert "steps" not in question  # only a person knows


def test_one_replacement_for_several_columns(messy):
    step = {"op": "replace", "columns": ["college", "position"], "values": {"Rome": "Roma", "WR": "Receiver"}}
    seen = messy.preview_step("t", step)
    assert [c["column"] for c in seen["changed"] if c["rows"]] == ["college", "position"]
    messy.steps("t", [step])
    df = messy.frame("t")
    assert "Roma" in set(df["college"]) and "Receiver" in set(df["position"])
    messy.split("t")
    run = messy.train("logistic", features=["college"])  # new rows need only the column that the model uses
    assert "position" not in {
        c for s in get_run(messy.store, run["id"])["spec"]["steps"] for c in s["columns"]
    }


def test_the_target_is_not_offered_and_locked_rows_stay_out(messy):
    result = messy.suggest_cleaning("t")
    assert result["target"] == "made" and all("made" not in f["columns"] for f in result["found"])
    messy.split("t")
    assert messy.suggest_cleaning("t")["rows"] == messy.frame("t").height < 62
    # The split no longer describes the table, so the step shows. Its test rows stay out all the same.
    messy.steps("t", [{"op": "derive", "name": "twice", "formula": "pick * 2"}])
    seen = messy.preview_step("t", {"op": "fill", "columns": ["twice"], "value": 0})
    assert seen["rows_before"] == messy.frame("t").height < 62


@pytest.mark.parametrize(
    ("step", "column", "wanted"),
    [
        ({"op": "fill", "columns": ["round"], "value": "0"}, "round", 0),
        ({"op": "blank", "columns": ["height"], "above": 80.5}, "height", None),
        ({"op": "blank", "columns": ["born"], "below": "2000-01-05"}, "born", None),
        ({"op": "tidy", "columns": ["college"], "case": "title"}, "college", "Ohio State"),
    ],
)
def test_value_steps_keep_the_type_and_match_their_preview(messy, step, column, wanted):
    before, seen = messy.frame("t"), messy.preview_step("t", step)
    assert messy.frame("t").equals(before)
    messy.steps("t", [step])
    after = messy.frame("t")
    assert after.schema == before.schema
    changed = before[column].ne_missing(after[column])
    assert seen["changed"] == [{"column": column, "rows": changed.sum()}] and changed.sum() > 0
    assert after[column].filter(changed).unique().to_list() == [wanted]


def test_previews_of_removed_rows_and_new_columns(messy):
    gone = messy.preview_step("t", {"op": "drop_missing", "columns": ["pick"]})
    assert (gone["rows_before"], gone["rows_after"]) == (62, 46)
    assert all(e["pick"] is None for e in gone["examples"])
    made = messy.preview_step("t", {"op": "derive", "name": "ratio", "formula": "id / (id - 1)"})
    # 1 / 0 has no answer. It is a blank, not an endless number that breaks averages and models.
    assert made["changed"] == [{"column": "ratio", "rows": 60}] and "before" not in made


@pytest.mark.parametrize(
    ("step", "words"),
    [
        ({"op": "fill", "columns": ["round"], "value": "none"}, "'none' does not fit in 'round'"),
        ({"op": "fill", "columns": ["round"]}, "needs the value"),
        ({"op": "fill", "columns": ["nope"], "value": 1}, "No column named nope"),
        ({"op": "fill", "columns": ["made"], "value": "no"}, "uses the target"),
        ({"op": "blank", "columns": ["round"]}, "what to turn into blanks"),
        ({"op": "blank", "columns": ["college"], "above": 3}, "no lowest or highest"),
        ({"op": "tidy", "columns": ["round"]}, "does not hold text"),
        ({"op": "tidy", "columns": ["college"], "case": "Big"}, "case must be one of"),
        ({"op": "drop_missing", "columns": []}, "needs: columns"),
        ({"op": "drop_missing", "columns": "pick"}, "list of column names"),
    ],
)
def test_wrong_steps_are_refused_in_words(messy, step, words):
    for attempt in (lambda: messy.preview_step("t", step), lambda: messy.steps("t", [step])):
        with pytest.raises(PipelineError, match=words):
            attempt()


def test_a_model_repeats_the_fixes_on_new_rows(messy, tmp_path):
    """A step on several columns must not ask new rows for the ones the model does not use."""
    messy.steps(
        "t",
        [
            {"op": "fill", "columns": ["round", "pick"], "value": 0},
            {"op": "blank", "columns": ["height"], "values": [999]},
            {"op": "tidy", "columns": ["college", "position"], "case": "lower"},
            {"op": "drop_missing", "columns": ["height"]},
        ],
    )
    messy.split("t")
    run = messy.train("logistic", features=["round", "height", "college"])
    assert set(run["spec"]["inputs"]) == {"round", "height", "college"}
    assert run["spec"]["steps"][0]["columns"] == ["round"]
    new = pl.DataFrame({"round": [None, 0], "height": [999, None], "college": ["OHIO  state", "ohio state"]})
    new.write_csv(tmp_path / "new.csv")
    messy.predict(run, tmp_path / "new.csv", tmp_path / "out.csv", output="probability")
    chance = pl.read_csv(tmp_path / "out.csv")
    assert chance.height == 2 and chance.row(0)[-1] == pytest.approx(chance.row(1)[-1])


def test_a_column_may_have_the_name_of_a_function():
    assert formula_columns("round(round / 2) + log(x)") == {"round", "x"}


def test_the_preparation_kept_with_a_table_is_used_by_new_runs(messy):
    messy.split("t")
    assert messy.prep("t", {"outliers": "iqr", "scale": True, "columns": {"height": {"bins": 3}}}) == {
        "outliers": "iqr",
        "columns": {"height": {"bins": 3}},
    }
    run = messy.train("logistic", features=["round", "height"])
    assert run["spec"]["prep"]["outliers"] == "iqr" and run["spec"]["prep"]["columns"]["height"]["bins"] == 3
    assert any("preparation saved" in n for n in run["notes"])
    # Settings for a column that is no input do not matter, and a run may bring its own.
    assert messy.train("logistic", features=["round"])["spec"]["prep"]["columns"] == {}
    assert messy.train("logistic", features=["round"], prep={})["spec"]["prep"]["outliers"] == "keep"
    with pytest.raises(PipelineError, match="No column named 'nope'"):
        messy.prep("t", {"columns": {"nope": {"bins": 3}}})
    assert messy.prep("t", "auto")["select"] == "auto" and messy.prep("t", None) == {}
    assert "prep" not in messy.store.table_entry("t")


def test_a_forecast_keeps_only_the_columns_it_needs():
    steps = [
        {"op": "fill", "columns": ["sales", "price"], "value": 0},
        {"op": "drop_missing", "columns": ["shop"]},
        {"op": "tidy", "columns": ["note"]},
    ]
    types = {"day": "date", "sales": "number", "price": "number", "shop": "category", "note": "text"}
    inputs, kept = history_plan(steps, {"day", "sales"}, types)
    assert set(inputs) == {"day", "sales", "shop"}
    assert kept == [{"op": "fill", "columns": ["sales"], "value": 0}, steps[1]]


@pytest.fixture
def wide(tmp_path):
    """Like a clinical table: 40 rows, columns that are blank together, and a family that is not."""
    rows = range(40)
    data = {"id": [f"P{i}" for i in rows], "made": [None if i == 3 else ["yes", "no"][i % 2] for i in rows]}
    data |= {f"SAE_{k}": [k + i if i < 5 else None for i in rows] for k in range(1, 21)}
    data |= {f"lab{k}": [None if i % 10 < k else i / 7 for i in rows] for k in range(1, 5)}
    data |= {f"same_{k}": [k] * 40 for k in range(1, 4)}
    pl.DataFrame(data).write_csv(tmp_path / "t.csv")
    p = lc.create(tmp_path / "p", task="classification")
    p.add(tmp_path / "t.csv")
    p.roles("t", made="target", id="id")
    return p


def test_a_wide_table_gives_few_findings(wide):
    found = {f["kind"]: f for f in wide.suggest_cleaning("t")["found"]}
    assert found["constant"]["roles"] == {f"same_{k}": "ignore" for k in range(1, 4)}
    assert found["no target"]["rows"] == 1 and "made" not in found["blanks"]["columns"]
    sae, lab = found["blanks"]["groups"]
    assert sae["together"] and len(sae["columns"]) == 20 and sae["rows"] == 35
    assert not lab["together"] and lab["columns"] == [f"lab{k}" for k in range(1, 5)]
    assert (lab["lowest"], lab["share"], lab["highest"], lab["rows"]) == (0.1, 0.25, 0.4, 16)
    # What is said to go is what goes.
    for group in (sae, lab):
        seen = wide.preview_step("t", {"op": "drop_missing", "columns": group["columns"]})
        assert seen["rows_before"] - seen["rows_after"] == group["rows"]
    assert (
        found["blanks"]["rows"] == wide.frame("t").height - wide.frame("t").drop("made").drop_nulls().height
    )

    wide.roles("t", **dict.fromkeys(sae["columns"], "ignore"))
    blanks = wide.suggest_cleaning("t")["found"][-1]
    assert [g["columns"] for g in blanks["groups"]] == [lab["columns"]] and blanks["unused"] == 20


def test_blanks_are_counted_and_drawn_as_they_are(wide):
    df = wide.frame("t")
    seen = count_blanks(wide.store, "t", ["SAE_1", "lab4"])
    assert seen == {"rows": 40, "any": 39, "each": {"SAE_1": 35, "lab4": 16}}
    assert count_blanks(wide.store, "t", [])["any"] == 0
    drawn = blank_map(wide.store, "t", [["SAE_1", "SAE_2"], ["lab1", "lab4"]])
    assert drawn["rows"] == 40
    assert drawn["order"][0] == df["SAE_1"].is_null().cast(float).to_list()
    both = ((df["lab1"].is_null().cast(float) + df["lab4"].is_null().cast(float)) / 2).to_list()
    assert drawn["order"][1] == both
    assert drawn["alike"][0] == [1.0] * 35 + [0.0] * 5
    assert sum(drawn["alike"][1]) == pytest.approx(sum(both), abs=0.01)
    with pytest.raises(PipelineError, match="No column named nope"):
        blank_map(wide.store, "t", [["nope"]])


def test_filling_is_suggested_with_a_reason_and_never_for_an_id(wide):
    found = wide.suggest_fills("t")
    by = {c["column"]: c for c in found["columns"]}
    assert "id" not in by and "made" not in by and len(by) == 24
    assert (by["SAE_1"]["method"], by["SAE_1"]["reason"]) == ("median", "mostly blank")
    before = wide.frame("t")["lab1"]
    seen = fill_effect(wide.store, "t", "lab1", "mean")
    assert seen["blank"] == 4 and seen["value"] == pytest.approx(before.mean())
    assert sum(seen["known"]) == 36 and sum(seen["all"]) == 40
    assert wide.frame("t")["lab1"].equals(before)
    with pytest.raises(PipelineError, match="No column named id"):
        fill_effect(wide.store, "t", "id", "mean")


FIXES = [
    {"op": "drop_missing", "columns": ["round"]},
    {"op": "derive", "name": "late", "formula": "round > 4"},
]


def test_a_cleaned_table_shows_its_fixes_after_a_split_too(messy):
    """The rows of a split made before a fix show the table without it. Its test rows stay locked."""
    store = messy.store
    split = messy.split("t")
    test = store_files.read(store.path / "splits" / split["id"] / "test")[ROW]
    messy.steps("t", FIXES)

    seen, _ = data.scoped_scan(store, "t")
    seen = seen.collect()
    assert "late" in seen.columns and not seen["round"].null_count()
    assert seen.height > 0 and not set(seen[ROW]) & set(test)
    everything = store_files.read(data.view_path(store, "t"))
    assert set(everything[ROW]) - set(seen[ROW]) == set(everything[ROW]) & set(test)
    count = messy.query("SELECT count(*) AS n, count(late) AS filled FROM t").row(0, named=True)
    assert count["n"] == seen.height
    assert {c["name"] for c in messy.profile("t")["columns"]} >= {"late"}

    imported = data.preview(store, "t", limit=1000, imported=True)
    assert imported["total"] == len(imported["rows"]) == 62 - len(test)
    assert "late" not in imported["columns"] and any(r["round"] is None for r in imported["rows"])
    # The copy without the test rows is in use, and an old one after the next change.
    mine, _ = data.learn_file(store, "t", data.view_path(store, "t"), get_split(store, split["id"]))
    assert (mine := store_files.find(mine)) and mine not in space._old_copies(store, store.manifest())
    messy.steps("t", FIXES[:1])
    assert mine in space._old_copies(store, store.manifest())


def test_averages_beside_a_scale_do_not_stop_the_search(tmp_path):
    """The average of a patient whose answers are all -9 is -9.0, beside averages such as 2.5."""
    rows = range(80)
    data_ = {f"average_Q{k}": [-9.0 if i % 16 == 0 else (i + k) % 9 / 2 for i in rows] for k in range(1, 5)}
    data_ |= {
        f"most_common_Q{k}": [-9.0 if i % 16 == 0 else float((i + k) % 5) for i in rows] for k in range(1, 5)
    }
    pl.DataFrame(data_).write_csv(tmp_path / "t.csv")
    p = lc.create(tmp_path / "p", task="analysis")
    p.add(tmp_path / "t.csv")
    (found,) = [f for f in p.suggest_cleaning("t")["found"] if f["kind"] == "unknown"]
    assert found["columns"] == [f"most_common_Q{k}" for k in range(1, 5)]
    assert found["steps"][0]["values"] == [-9]


def test_a_copy_keeps_the_fixes_and_the_first_table_can_go_back(messy, tmp_path):
    store = messy.store
    messy.types("t", speed="number", accept_blanks=True)
    messy.steps("t", FIXES)
    messy.roles("t", late="ignore", id="id")
    messy.prep("t", {"numeric_missing": "mean", "columns": {"late": {"label_missing": "common"}}})
    before = messy.frame("t")
    assert [s["after"] for s in data.step_log(store, "t")] == [before.height] * 2

    made = messy.save_copy("t", "t cleaned", restore=True)
    assert made == {"table": "t cleaned", "rows": before.height, "columns": 11, "restored": True}
    entry = store.table_entry("t cleaned")
    assert messy.frame("t cleaned").drop(ROW).equals(before.drop(ROW))
    assert entry["steps"] == [] and entry["roles"] == {"made": "target", "id": "id", "late": "ignore"}
    assert entry["prep"]["numeric_missing"] == "mean"
    source = data.table_meta(store, "t cleaned")["source"]
    assert source["copied"] == {"table": "t", "steps": FIXES, "types": {"speed": "number"}}
    assert source["origins"] == data.origins(data.table_meta(store, "t"))  # still known to be the same rows

    first = store.table_entry("t")
    assert (first["types"], first["steps"]) == ({}, [])
    assert "late" not in first["roles"] and not first["prep"]["columns"]
    assert messy.frame("t").height == 62
    messy.split("t")
    messy.split("t cleaned")
    with pytest.raises(PipelineError, match="already a table"):
        messy.save_copy("t", "t cleaned")

    messy.steps("t", FIXES)
    for name in ("cleaned.csv", "cleaned.parquet"):
        written = messy.save_file("t", name)
        assert written["rows"] == before.height
        again = lc.create(tmp_path / name.replace(".", "-"))
        again.add(written["path"], name="t")
        assert again.frame("t").height == before.height and "late" in again.frame("t").columns
    for wrong in ("cleaned.csv", "../out.csv", "a\\b.csv", "out.txt", ".csv"):
        with pytest.raises(PipelineError):
            messy.save_file("t", wrong)


def test_a_fix_saved_while_the_table_is_measured_mixes_nothing_up(messy, monkeypatch):
    """Facts are kept beside the rows they belong to, so a wrong pair would stay wrong."""
    find, fill = data.scoped_file, [{"op": "fill", "columns": ["round"], "value": 0}]

    def blanks():
        return next(c["missing"] for c in messy.profile("t")["columns"] if c["name"] == "round")

    def saved_just_after(*asked):
        found = find(*asked)
        monkeypatch.setattr(data, "scoped_file", find)
        messy.steps("t", fill)
        return found

    before = messy.frame("t")["round"].null_count()
    monkeypatch.setattr(data, "scoped_file", saved_just_after)
    assert blanks() == before > 0
    assert blanks() == 0
    messy.steps("t", [])
    assert blanks() == before


def _sales(folder, kind, label="Total", total=None, rows=50, columns=("Region", "Amount")):
    """A report with a title in row 1, the names in row 4, `rows` sales and a total."""
    amounts = [round(10 + i * 1.37, 2) for i in range(rows)]
    lines = [["Sales of May"], [], ["Made by Zoë"], list(columns)]
    lines += [[f"R{i % 5}", a] for i, a in enumerate(amounts)]
    lines += [[label, round(sum(amounts), 2) if total is None else total]]
    path = folder / f"sales.{kind}"
    if kind == "csv":
        path.write_text("\n".join(",".join(map(str, line)) for line in lines), encoding="utf-8")
    else:
        book = openpyxl.Workbook()
        for line in lines:
            book.active.append(line)
        book.save(path)
    return path, sum(amounts)


@pytest.mark.parametrize("kind", ["csv", "xlsx"])
def test_a_total_in_the_last_row_goes_and_the_sum_is_right(tmp_path, kind):
    path, right = _sales(tmp_path, kind)
    p = lc.create(tmp_path / "p", task="analysis")
    p.add(path, "sales", header_row=4)
    (found,) = [f for f in p.suggest_cleaning("sales")["found"] if f["kind"] == "total row"]
    assert found["text"] == 'The last row looks like a total: Region says "Total"' and found["rows"] == 1
    p.steps("sales", found["steps"])
    df = p.frame("sales")
    assert df.height == 50 and df["Amount"].sum() == pytest.approx(right)
    assert not [f for f in p.suggest_cleaning("sales")["found"] if f["kind"] == "total row"]
    # The total of the next month goes too.
    p.add(_sales(tmp_path, kind, label="TOTAL ", rows=30)[0], "sales", header_row=4)
    assert p.frame("sales").height == 30


@pytest.mark.parametrize(
    "wrong", [{"label": "Total Energy"}, {"total": 12.5}, {"total": 0}, {"rows": 1}, {"label": "R9"}]
)
def test_what_only_resembles_a_total_stays(tmp_path, wrong):
    p = lc.create(tmp_path / "p", task="analysis")
    p.add(_sales(tmp_path, "csv", **wrong)[0], header_row=4)
    assert not [f for f in p.suggest_cleaning("sales")["found"] if f["kind"] == "total row"]


def test_a_total_beside_dates_lets_them_be_dates_afterwards(tmp_path):
    lines = [f"2024-05-{i % 28 + 1:02d},{i}" for i in range(40)]
    (tmp_path / "t.csv").write_text("\n".join(["Sales day,Amount", *lines, f"Sum:,{sum(range(40))}"]))
    p = lc.create(tmp_path / "p", task="analysis")
    p.add(tmp_path / "t.csv")
    total = next(f for f in p.suggest_cleaning("t")["found"] if f["kind"] == "total row")["steps"]
    p.steps("t", total)
    day = next(f for f in p.suggest_cleaning("t")["found"] if f["kind"] == "dates")
    p.steps("t", [*total, *day["steps"]])
    assert p.frame("t")["Sales day_as_date"].dtype == pl.Date and p.frame("t").height == 40


def test_steps_are_added_from_the_command_line(messy, tmp_path, capsys):
    """The advice about similar spellings must not take the other steps away."""
    from lowcodeml.cli import main

    at, file = ["-p", str(messy.store.path)], tmp_path / "more.json"
    column = next(iter(data.table_meta(messy.store, "t")["types"]))
    messy.steps("t", [{"op": "blank", "columns": [column], "values": [1]}])
    first = messy.store.table_entry("t")["steps"]
    file.write_text(json.dumps([{"op": "blank", "columns": [column], "values": [2]}]))
    assert main(["steps", "t", str(file), "--add", *at]) == 0
    assert "gone" not in capsys.readouterr().err
    both = messy.store.table_entry("t")["steps"]
    assert both[:1] == first and len(both) == 2
    assert main(["steps", "t", str(file), *at]) == 0
    assert "1 step that t had is gone" in capsys.readouterr().err
    assert messy.store.table_entry("t")["steps"] == both[1:]
    assert main(["steps", "t", "--add", *at]) == 2
