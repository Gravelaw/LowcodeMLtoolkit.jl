"""Several measures in one column, as laboratory files have them."""

import json

import numpy as np
import polars as pl
import pytest

import lowcodeml
from lowcodeml import clean, cli, data, overview
from lowcodeml.portable import PipelineError

TESTS = {"glucose": (5.5, 0.8), "sodium": (140, 3), "creatinine": (80, 12), "platelets": (250, 50)}


def lab(repeats=8):
    rng, rows = np.random.default_rng(4), []
    for patient in range(1, 121):
        for visit in range(1, 6):
            for test, (middle, spread) in TESTS.items():
                rows.append((patient, visit, test, round(float(rng.normal(middle, spread)), 2)))
    for i in range(repeats):  # typed a second time, with another number
        patient, visit, test, value = rows[37 * i + 5]
        rows.append((patient, visit, test, round(value * 1.3, 2)))
    schema = ["patient_id", "visit", "test", "value"]
    frame = pl.DataFrame(rows, schema, orient="row")
    return frame.with_columns(age=30 + pl.col("patient_id") % 50, dose=pl.col("visit") * 10.0)


def project(tmp_path, frame, name="lab"):
    file = tmp_path / f"{name}.csv"
    frame.write_csv(file)
    p = lowcodeml.create(tmp_path / f"p-{name}", task="analysis")
    p.add(file, name=name)
    return p


def asked(result):
    return [q for q in result["questions"] if q["kind"] == "measures"]


def test_a_lab_file_is_asked_about_once_and_then_described_per_test(tmp_path):
    p = project(tmp_path, lab())
    first = overview.overview(p.store, "lab")
    (question,) = asked(first)
    assert question["text"] == "Is value something else for each test?"
    assert "glucose" in question["why"] and "platelets" in question["why"]

    yes = question["answers"][0]
    assert yes["params"] == {"columns": {"value": "test"}}
    p.measures("lab", value="test")
    then = overview.overview(p.store, "lab")
    assert not asked(then)
    (facts,) = then["measures"]
    assert [part["label"] for part in facts["parts"]] == sorted(TESTS)
    glucose = next(part for part in facts["parts"] if part["label"] == "glucose")
    own = lab().filter(pl.col("test") == "glucose")["value"]
    assert glucose["median"] == pytest.approx(own.median())
    assert (glucose["min"], glucose["max"], glucose["rows"]) == (own.min(), own.max(), own.len())
    assert facts["repeated"] == len(facts["repeats"]) == 8
    assert facts["repeats"][0]["text"].endswith("2 different results.")
    twice = next(f for f in then["findings"] if f["kind"] == "entered twice")
    assert "7 more were entered twice" in twice["sentence"]
    assert not any("value" in link["columns"] for link in then["links"])
    assert "each test" in then["looked"]["not_ranked"]["value"]
    assert not any(f["columns"] == ["value"] for f in then["findings"])


def test_nothing_is_compared_with_the_mixed_column(tmp_path):
    p = project(tmp_path, lab())
    p.measures("lab", value="test")
    result = overview.overview(p.store, "lab", "value")
    assert not any("value" in f["columns"] and f["class"] == 2 for f in result["findings"])
    assert any("something else for each test" in note for note in result["notes"])


def test_no_is_remembered_and_can_be_taken_back(tmp_path):
    p = project(tmp_path, lab())
    p.measures("lab", value=False)
    assert not asked(overview.overview(p.store, "lab"))
    assert p.measures("lab") == {"measures": {"value": False}, "facts": []}
    p.measures("lab", value=None)
    assert asked(overview.overview(p.store, "lab"))


def test_prices_of_product_groups_are_one_measure(tmp_path):
    rng = np.random.default_rng(1)
    groups = {"pens": 2, "chairs": 90, "desks": 300}
    names = rng.choice(list(groups), 900)
    products = pl.DataFrame(
        {
            "product_id": np.repeat(np.arange(300), 3),
            "group": np.repeat(names[:300], 3),
            "week": np.tile([1, 2, 3], 300),
        }
    )
    size = products["group"].replace_strict(groups, return_dtype=pl.Float64).to_numpy()
    products = products.with_columns(price=pl.Series(np.round(size * rng.uniform(0.8, 1.2, 900), 2)))
    assert not asked(overview.overview(project(tmp_path, products, "prices").store, "prices"))

    # A shop sells many things of each group on one day.
    shops = pl.DataFrame({"store_id": rng.integers(0, 25, 4000), "day": rng.integers(1, 6, 4000)})
    group = rng.choice(list(groups), 4000)
    price = np.round(np.array([groups[g] for g in group]) * rng.uniform(0.8, 1.2, 4000), 2)
    shops = shops.with_columns(group=pl.Series(group), price=pl.Series(price))
    assert not asked(overview.overview(project(tmp_path, shops, "shops").store, "shops"))


def test_two_units_of_one_test_are_named(tmp_path):
    frame = lab(0).with_columns(
        unit=pl.when((pl.col("test") == "glucose") & (pl.col("patient_id") > 60))
        .then(pl.lit("mg/dL"))
        .when(pl.col("test") == "glucose")
        .then(pl.lit("mmol/L"))
        .otherwise(pl.lit("other"))
    )
    p = project(tmp_path, frame)
    assert asked(overview.overview(p.store, "lab"))[0]["columns"] == ["value", "test"]
    p.measures("lab", value="test")
    (found,) = [f for f in overview.overview(p.store, "lab")["findings"] if f["kind"] == "two units"]
    assert found["sentence"] == "The results of glucose come in 2 units: mg/dL and mmol/L."


def test_the_answer_goes_with_new_files_and_copies(tmp_path):
    p = project(tmp_path, lab())
    p.measures("lab", value="test")
    lab(3).write_csv(tmp_path / "next.csv")
    p.add(tmp_path / "next.csv", name="next", like="lab")
    data.save_copy(p.store, "lab", "copy")
    for table in ("next", "copy"):
        assert p.measures(table)["measures"] == {"value": "test"}


def test_wrong_answers_are_refused(tmp_path):
    p = project(tmp_path, lab())
    for wrong in (
        {"value": "nothing"},
        {"value": "value"},
        {"value": True},
        {"test": "visit"},
        {"value": "dose_"},
    ):
        with pytest.raises(PipelineError):
            p.measures("lab", **wrong)
    with pytest.raises(PipelineError, match="different values"):
        p.measures("lab", value="patient_id")


def test_a_model_with_the_mixed_column_says_so(tmp_path):
    rng = np.random.default_rng(2)
    frame = lab(0).with_columns(ill=pl.Series(rng.choice(["yes", "no"], 2400)))
    frame.write_csv(tmp_path / "lab.csv")
    p = lowcodeml.create(tmp_path / "p", task="classification")
    p.add(tmp_path / "lab.csv", name="lab")
    p.roles("lab", ill="target", patient_id="group")
    p.measures("lab", value="test")
    p.split("lab")
    run = p.train(model="logistic")
    notes = getattr(run, "notes", None) or run["notes"]
    assert any(n.startswith("'value' holds something else for each test") for n in notes)


def test_results_below_the_limit(tmp_path):
    values = [f"{v:.1f}" for v in np.linspace(12, 60, 90)] + ["<12"] * 20 + ["< 12"] * 5
    p = project(tmp_path, pl.DataFrame({"crp": values, "n": range(115)}), "crp")
    (found,) = [f for f in clean.suggest(p.store, "crp")["found"] if f["kind"] == "beyond the limit"]
    assert found["rows"] == 25 and "below the limit of measurement" in found["text"]
    assert "steps" not in found
    blank, limit = found["choices"]
    p.steps("crp", limit["steps"])
    rows = p.frame("crp")
    marked = rows.filter(pl.col("crp_below_limit"))
    assert marked.height == 25 and set(marked["crp_number"]) == {12.0}
    assert rows["crp_number"].null_count() == 0
    p.steps("crp", [])
    p.types("crp", accept_blanks=True, **blank["types"])
    assert p.frame("crp")["crp"].null_count() == 25


def test_from_the_command_line(tmp_path, capsys):
    p = project(tmp_path, lab())
    where = ["-p", str(p.store.path)]
    assert cli.main(["measures", "lab", "value=test", *where]) == 0
    said = capsys.readouterr().out
    assert "value, by test:" in said and said.count("2 different results.") == 8
    assert cli.main(["measures", "lab", "value=no", "--json", *where]) == 0
    assert json.loads(capsys.readouterr().out)["measures"] == {"value": False}
