"""What a review found where changes meet that were built side by side."""

import importlib.util
import json
import shlex
import subprocess
import sys

import numpy as np
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import PipelineError, combine, data, own_code, profile, scores, sql, store_files
from lowcodeml import portable as core
from lowcodeml.cli import main

# ---- code that came with a project


def test_the_code_that_runs_is_the_code_that_was_shown(project):
    """Python would rather run a compiled copy in __pycache__, which nobody was shown."""
    folder = project.store.path
    shown = "import polars as pl\ndef add(df):\n    return df.with_columns(new=pl.lit(1))\n"
    hidden = folder / "hidden.py"
    hidden.write_text(shown.replace("lit(1)", "lit(666)"))
    (folder / "steps.py").write_text(shown)
    cache = importlib.util.cache_from_source(str(folder / "steps.py"))
    import py_compile

    py_compile.compile(
        str(hidden), cfile=cache, invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH
    )
    project.allow_code()
    project.steps("people", [{"op": "python", "function": "add"}])
    assert project.frame("people")["new"].unique().to_list() == [1]


def test_a_line_about_the_encoding_cannot_turn_a_comment_into_code(tmp_path):
    code = tmp_path / "steps.py"
    code.write_text("# coding: unicode_escape\n# \\nraise SystemExit\nx = 1\n")
    assert core._load_module("steps", code, code.read_bytes()).x == 1
    code.write_bytes(b"x = '\xe9'\n")
    with pytest.raises(PipelineError, match="UTF-8"):
        core._load_module("steps", code, code.read_bytes())
    assert own_code.visible("a\x1b[2Kb\n") == "a\\x1b[2Kb\n"


def test_registering_a_run_of_someone_else_asks_for_a_file_that_exists(split, tmp_path, monkeypatch, capsys):
    folder = split.store.path
    (folder / "steps.py").write_text("def same(df):\n    return df\n")
    split.allow_code()
    split.steps("people", [{"op": "python", "function": "same"}])
    split.split("people")
    split.train("logistic")
    monkeypatch.setenv("ITHAX_ML_HOME", str(tmp_path / "another-computer"))
    with pytest.raises(PipelineError) as refused:
        split.register(1, "churn")
    assert refused.value.code == "code"
    file = refused.value.details[0]["file"]
    assert file == str(folder / "runs" / "0001" / "steps.py")
    # The command in the message works from any folder.
    monkeypatch.chdir(tmp_path)
    words = shlex.split(str(refused.value).split("allow it with: ithax-ml ")[1], posix=False)
    assert main([w.strip('"') for w in words]) == 0
    split.register(1, "churn")


# ---- numbers


@pytest.mark.parametrize("model", ["logistic", "lightgbm"])
def test_a_blank_label_counts_as_the_most_common_one_even_if_training_had_none(model):
    rng = np.random.default_rng(0)
    city = rng.choice(["x", "y", "z"], 600, p=[0.6, 0.2, 0.2])
    df = pl.DataFrame({core.ROW: np.arange(600), "city": city, "n": rng.normal(size=600)})
    prep = core.check_prep({"label_missing": "common"}, ["city", "n"])
    state = core.fit_prep(df, ["city", "n"], prep, model=model)
    new = pl.DataFrame({core.ROW: [0, 1], "city": ["x", None], "n": [0.0, 0.0]})
    x = core.apply_prep(new, state)[0]
    assert np.array_equal(x[0], x[1])


def test_the_best_threshold_is_judged_as_it_is_kept():
    """A chance of exactly 1 is still a yes at the highest threshold there is."""
    actual = np.array([1, 0, 0, 0, 1, 0, 0, 0, 0, 1.0])
    said = np.array([0.9, 1.0, 1.0, 0.8, 0.7, 0.6, 0.5, 0.4, 0.3, 0.2])
    spec = {"task": "classification", "classes": ["no", "yes"], "metrics": {}}
    spec["metrics"]["cost"] = {
        "kind": "costs",
        "better": "lower",
        "costs": {"false_alarm": 60, "missed": 1},
    }
    own = core.own_scores(spec)
    best = core.best_threshold(actual, said, "cost", spec, own)
    every = [own["cost"](actual, said, t) for t in np.linspace(1e-6, 1 - 1e-6, 2001)]
    assert 0 < best < 1 and own["cost"](actual, said, best) == pytest.approx(min(every))


def test_a_bias_that_cancels_between_windows_is_not_a_good_one():
    swings = core.summarize([{"bias": -40.0}, {"bias": 41.0}])
    steady = core.summarize([{"bias": -2.0}, {"bias": -3.0}])
    assert abs(swings["bias"]["mean"]) < abs(steady["bias"]["mean"])
    assert core.mean_loss("bias", steady) < core.mean_loss("bias", swings)


def test_an_export_repeats_the_training_also_after_a_score_was_worked_out_again(split, tmp_path):
    code = split.store.path / "metrics.py"
    code.write_text("def share(actual, predicted):\n    return float((actual * predicted).mean())\n")
    split.add_metric("mine", function="share", better="higher", allow_code=True)
    split.train("logistic", metric="mine")
    trained = split.runs()[0]["summary"]["mine"]["mean"]
    code.write_text("def share(actual, predicted):\n    return 10 * float((actual * predicted).mean())\n")
    split.allow_code("metrics.py")
    scores.score_runs(split.store)
    assert split.runs()[0]["summary"]["mine"]["mean"] == pytest.approx(10 * trained)
    split.export(1, tmp_path / "out")
    done = subprocess.run([sys.executable, "run.py"], cwd=tmp_path / "out", capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr


def test_a_whole_number_that_gives_the_answer_away_is_not_called_an_identifier(tmp_path):
    rng = np.random.default_rng(1)
    yes = rng.random(400) < 0.4
    paid = rng.permutation(400) + np.where(yes, 5000, 0)
    pl.DataFrame({"paid": paid, "y": np.where(yes, "a", "b")}).write_csv(tmp_path / "t.csv")
    p = lc.create(tmp_path / "p", task="classification")
    p.add(tmp_path / "t.csv")
    p.roles("t", y="target")
    found = [w for w in profile.profile(p.store, "t")["warnings"] if w["column"] == "paid"]
    assert found[0]["kind"] == "answer" and "100.0%" in found[0]["evidence"]


def test_comparing_by_a_score_that_no_run_has(split):
    split.train("logistic")
    split.train("baseline")
    with pytest.raises(PipelineError, match="Unknown metric 'nonsense'"):
        split.compare(1, 2, metric="nonsense")


# ---- tables


@pytest.fixture
def visits(tmp_path):
    """Patients, and several visits of each with a code, a count and a measurement."""
    rng = np.random.default_rng(0)
    n = 6000
    p = lc.create(tmp_path / "study", task="classification")
    who = pl.DataFrame({"patient_id": np.arange(300), "died": rng.choice(["yes", "no"], 300)})
    who.write_csv(tmp_path / "patients.csv")
    pl.DataFrame(
        {
            "patient_id": rng.integers(0, 300, n),
            "place": rng.integers(1, 6, n),
            "children": rng.integers(0, 5, n),
            "dose": rng.normal(size=n),
            "label": rng.choice(["p", "q", "r"], n),
        }
    ).write_csv(tmp_path / "visits.csv")
    p.add(tmp_path / "patients.csv")
    p.add(tmp_path / "visits.csv")
    return p


def test_codes_are_not_averaged(visits):
    found = visits.combine("patients", ["visits"])
    measures = found["recipe"]["measures"]
    assert measures["place"] == ["most_common"]
    assert measures["children"] == ["average"] and measures["dose"] == ["average"]
    assert any(w.startswith("place may hold codes") for w in found["warnings"])


def test_saving_the_same_combination_again_keeps_the_test_rows_locked(visits, tmp_path):
    settings = {"measures": {"dose": ["average"], "label": ["most_common"]}}
    first = visits.combine("patients", ["visits"], save="all", **settings)
    visits.roles("all", died="target")
    visits.split("all")
    before = visits.store.manifest()["active_split"]
    assert visits.combine("patients", ["visits"], save="all", **settings)["id"] == first["id"]
    assert visits.store.manifest()["active_split"] == before
    # What another order of adding up does: the last digits differ. The rows that are stored win.
    file = data.source_file(visits.store, first["id"])
    noisy = store_files.read(file).with_columns(pl.col("average_dose") * (1 + 1e-15))
    assert not noisy.equals(store_files.read(file))
    noisy.write_parquet(file)
    about = file.with_name("meta.json")
    about.write_text(json.dumps(json.loads(about.read_text()) | {"checksum": store_files.rows_sha256(noisy)}))
    again = visits.combine("patients", ["visits"], save="all", **settings)
    assert again["id"] == first["id"] and visits.store.manifest()["active_split"] == before
    assert store_files.read(data.source_file(visits.store, again["id"])).equals(noisy)
    # A real difference is another table.
    other = tmp_path / "other.parquet"
    noisy.with_columns(pl.col("average_dose") + 1).write_parquet(other)
    inputs = data.table_meta(visits.store, "all")["source"]["inputs"]
    assert sql._same_rows(visits.store, "all", inputs, other) is None
    assert sql._same_rows(visits.store, "all", inputs, file)


def test_the_most_common_value_does_not_depend_on_the_order(visits):
    tables = [visits.query("SELECT patient_id, label FROM visits").sample(fraction=1, shuffle=True, seed=1)]
    rows = tables[0].group_by("patient_id", "label").len().sort("len", "label", descending=[True, False])
    expected = dict(
        rows.unique("patient_id", keep="first", maintain_order=True)["patient_id", "label"].rows()
    )
    visits.combine("patients", ["visits"], measures={"label": ["most_common"]}, save="all")
    got = dict(visits.query('SELECT patient_id, most_common_label FROM "all"').rows())
    assert {k: v for k, v in got.items() if v is not None} == expected


def test_a_column_without_values_in_one_file_stays_a_number(tmp_path):
    p = lc.create(tmp_path / "p")
    (tmp_path / "y1.csv").write_text("shop,amount\na,\nb,\n")
    (tmp_path / "y2.csv").write_text("shop,amount\na,5.5\nb,7\n")
    p.add(tmp_path / "y1.csv")
    p.add(tmp_path / "y2.csv")
    found = combine.check(p.store, ["y1", "y2"], how="rows")
    assert not any("not the same kind" in w for w in found["warnings"])
    p.stack(["y1", "y2"], save="years")
    assert data.table_types(p.store, "years")["amount"] == "number"


def test_two_files_never_end_up_in_one_table(tmp_path, capsys):
    lc.create(tmp_path / "p")
    for name, value in (("sales.2023.csv", 1), ("sales_2023.csv", 2)):
        (tmp_path / name).write_text(f"a,b\n{value},x\n{value},y\n")
    files = [str(tmp_path / n) for n in ("sales.2023.csv", "sales_2023.csv")]
    assert main(["add", "-p", str(tmp_path / "p"), *files]) != 0
    assert "sales_2023" in capsys.readouterr().err
    assert not lc.open(tmp_path / "p").store.manifest()["tables"]


def test_other_rows_under_the_name_of_a_split_table_end_the_split(project, tmp_path):
    people = pl.read_csv(tmp_path / "people.csv")
    people.head(200).write_csv(tmp_path / "fewer.csv")
    project.add(tmp_path / "fewer.csv", like="people")
    project.split("people")
    project.add(tmp_path / "fewer.csv", "people", like="fewer")
    assert "active_split" not in project.store.manifest()


def test_a_step_with_an_empty_setting_can_be_saved(project):
    project.steps("people", json.loads('[{"op": "tidy", "columns": ["city"], "case": null}]'))
    assert "case" not in project.store.table_entry("people")["steps"][0]
