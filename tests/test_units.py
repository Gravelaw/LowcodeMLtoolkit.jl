"""Numbers with units, amounts in several currencies, and dates that can be read in two ways."""

import subprocess
import sys

import numpy as np
import polars as pl
import pytest
from fastapi.testclient import TestClient

import lowcodeml as lc
from lowcodeml import registry
from lowcodeml.portable import PipelineError, compile_formula
from lowcodeml.scoring import Scorer, score_file
from lowcodeml.serve import create_app

rng = np.random.default_rng(3)


def read(values, formula):
    df = pl.DataFrame({"v": values}, schema={"v": pl.String})
    return df.select(compile_formula(formula, df.schema).alias("x"))["x"].to_list()


def open_table(tmp_path, columns, task="analysis", **roles):
    pl.DataFrame({k: list(v) for k, v in columns.items()}).write_csv(tmp_path / "t.csv")
    p = lc.create(tmp_path / "p", task=task)
    p.add(tmp_path / "t.csv", "t")
    if roles:
        p.roles("t", **roles)
    return p


def found(p, kind):
    return [f for f in p.suggest_cleaning("t")["found"] if f["kind"] == kind]


def test_units_are_read_and_turned_into_one():
    got = read(["10 lb", "52 kg", "52kg", " 1,200 g ", "3 LBS.", "0.5 t", "-2 kg"], 'in_unit(v, "kg")')
    assert got == pytest.approx([4.5359237, 52, 52, 1.2, 1.36077711, 500, -2], abs=1e-12)
    assert got[1] == 52.0
    assert read(["52 stone", "52", "kg", "1,2 kg", "5 cm", "", None], 'in_unit(v, "kg")') == [None] * 7
    assert read(["52", "10 lb"], 'in_unit(v, "lb", "lb")') == [52.0, 10.0]
    assert read(["98.6 °F", "37 C"], 'in_unit(v, "°C")') == pytest.approx([37, 37])
    assert read(["37 °C"], 'in_unit(v, "F")') == pytest.approx([98.6])
    with pytest.raises(PipelineError, match="'stone' is no unit"):
        read(["1 kg"], 'in_unit(v, "stone")')
    with pytest.raises(PipelineError, match="'cm' is no unit"):
        read(["1 kg"], 'in_unit(v, "kg", "cm")')
    assert read(["$1,200.50", "€3", "free"], "amount(v)") == [1200.5, 3.0, None]


def test_units_are_found_with_a_ready_fix(tmp_path):
    weights = [f"{50 + i % 40} kg" for i in range(290)] + [f"{110 + i} lb" for i in range(10)]
    p = open_table(tmp_path, {"weight": weights, "address": [f"{i} Main St" for i in range(300)]})
    (one,) = found(p, "units")
    assert one["text"] == "weight holds numbers with units: 290 kg, 10 lb"
    p.steps("t", one["steps"])
    assert p.frame("t")["weight_in_kg"].null_count() == 0
    assert not found(p, "units")


def test_what_cannot_be_read_or_has_no_unit_is_told(tmp_path):
    p = open_table(tmp_path, {"w": [f"{i} kg" for i in range(1, 91)] + ["7"] * 8 + ["52 stone"] * 2})
    (one,) = found(p, "units")
    assert (
        one["without"] == 8 and '2 values cannot be read and become blank, such as "52 stone"' in one["why"]
    )


def test_twelve_hour_times_are_read(tmp_path):
    hours = [f"{i % 12 + 1}:{i % 60:02} {'AM' if i % 5 else 'PM'}" for i in range(299)]
    p = open_table(
        tmp_path, {"at": ["12/31/2024 2:30 PM", *(f"12/{i % 18 + 13}/2024 {h}" for i, h in enumerate(hours))]}
    )
    p.types("t", at="text")
    (one,) = found(p, "dates")
    assert (
        one["steps"][0]["formula"] == 'read_date([at], "mm/dd/yyyy hh:mi am")'
        or "read_date(at" in one["steps"][0]["formula"]
    )
    p.steps("t", one["steps"])
    made = p.frame("t")["at_as_date"]
    assert made.null_count() == 0 and str(made[0]) == "2024-12-31 14:30:00"


@pytest.mark.parametrize(
    "values", [["05/04/2024 10:00"] * 40, [f"0{i % 9 + 1}/04/2024 10:00" for i in range(40)]]
)
def test_a_date_with_two_meanings_is_a_question_with_an_answer_each(tmp_path, values):
    p = open_table(tmp_path, {"at": values, "n": range(40)})
    assert p.frame("t")["at"].dtype == pl.String
    questions = found(p, "dates")
    assert all("steps" not in q for q in questions)
    if len(set(values)) > 1:
        first, second = questions[0]["choices"]
        assert [first["label"], second["label"]] == ["1 April 2024", "4 January 2024"]
        assert "Which day is 01/04/2024 10:00?" in questions[0]["why"]
        p.steps("t", second["steps"])
        assert str(p.frame("t")["at_as_date"][0]) == "2024-01-04 10:00:00"


def test_currencies_get_a_column_with_the_sign(tmp_path):
    p = open_table(tmp_path, {"price": [f"${i}.50" for i in range(30)] + [f"€{i}.50" for i in range(20)]})
    (one,) = found(p, "currencies")
    assert "30 $, 20 €" in one["text"]
    p.steps("t", one["steps"])
    made = p.frame("t")
    assert made["price_currency"].value_counts().sort("count")["count"].to_list() == [20, 30]
    assert made["price_amount"][31] == 1.5
    assert not found(p, "currencies")


@pytest.fixture(params=["logistic", "neural_network"])
def model(request, tmp_path):
    """A model that reads weights with units, in a project where one training row could not be read."""
    n = 1200
    kg = rng.normal(70, 9, n).round(1)
    weight = [f"{k} kg" if i % 9 else f"{round(k / 0.45359237, 3)} lb" for i, k in enumerate(kg)]
    weight[5] = "unknown to us"
    ill = np.where(kg + rng.normal(0, 4, n) > 72, "yes", "no")
    p = open_table(
        tmp_path, {"weight": weight, "x": rng.normal(size=n), "ill": ill}, "classification", ill="target"
    )
    p.steps("t", [{"op": "derive", "name": "kg", "formula": 'in_unit(weight, "kg")'}])
    p.split("t")
    run = p.train(request.param)["id"]
    p.register(run, "m")
    return p, run, pl.DataFrame({"weight": weight, "x": rng.normal(size=n)})


def test_new_rows_that_cannot_be_read_stop_scoring(model, tmp_path):
    p, run, rows = model
    rows = rows.head(20).with_columns(weight=pl.lit("60 kg"))
    odd = rows.with_columns(
        pl.when(pl.int_range(20) == 3).then(pl.lit("52 stone")).otherwise("weight").alias("weight")
    )
    odd.write_csv(tmp_path / "new.csv")
    with pytest.raises(
        PipelineError, match=r"weight: 1 value cannot be read .* such as '52 stone' in row 4"
    ) as error:
        p.predict(run, tmp_path / "new.csv", tmp_path / "out.csv")
    assert error.value.details[0]["row"] == 4
    blank = rows.with_columns(pl.when(pl.int_range(20) == 3).then(None).otherwise("weight").alias("weight"))
    blank.write_csv(tmp_path / "blank.csv")
    p.predict(run, tmp_path / "blank.csv", tmp_path / "out.csv")
    assert pl.read_csv(tmp_path / "out.csv").height == 20


def test_drift_counts_what_was_read(model, tmp_path):
    p, _, rows = model
    baseline = registry.read_json(registry.resolve(p.store, "m@1") / "baseline.json")
    assert baseline["columns"]["kg"]["kind"] == "number" and "weight" not in baseline["columns"]
    kg = rng.normal(70, 9, 1200)
    shift = {}
    for name, factor in {"same": 1, "heavier": 1.2}.items():
        pl.DataFrame({"weight": [f"{k:.1f} kg" for k in kg * factor], "x": rows["x"]}).write_csv(
            tmp_path / f"{name}.csv"
        )
        found = p.drift("m@1", tmp_path / f"{name}.csv")
        shift[name] = next(c["psi"] for c in found["columns"] if c["column"] == "kg")
    assert shift["same"] < 0.1 < 0.5 < shift["heavier"]


def test_a_formula_with_a_second_way_is_not_refused():
    from lowcodeml.portable import apply_steps

    both = {
        "op": "derive",
        "name": "d",
        "formula": 'if_missing(read_date(v, "dd.mm.yyyy"), read_date(v, "yyyy/mm/dd"))',
    }
    df = pl.DataFrame({"v": ["01.02.2024", "2024/02/01"]})
    assert apply_steps(df, [both], scoring=True, refuse_unread=True)[0]["d"].null_count() == 0
    with pytest.raises(PipelineError, match="'soon' in row 2"):
        apply_steps(pl.DataFrame({"v": ["01.02.2024", "soon"]}), [both], scoring=True, refuse_unread=True)


def test_an_export_reads_units_as_the_app_does(model, tmp_path):
    p, run, rows = model
    rows.filter(pl.col("weight") != "unknown to us").write_csv(tmp_path / "new.csv")
    p.add(tmp_path / "new.csv", "new")
    p.export(run, tmp_path / "out", score_table="new")
    done = subprocess.run([sys.executable, "run.py"], cwd=tmp_path / "out", capture_output=True, text=True)
    assert done.returncode == 0 and "identical to the original" in done.stdout, done.stdout + done.stderr


@pytest.mark.parametrize("model", ["ridge", "neural_network"])
def test_another_currency_than_the_model_learned_is_named(tmp_path, model):
    """€ is read as the same plain number as $, so the answers would be wrong without a word."""
    p = lc.create(tmp_path / "p", task="regression")

    def sales(name, sign, paid="£"):
        lines = [f"{sign}{100 + i % 37}.50,{paid}{i % 7 + 1},{2 * (i % 37) + i % 7}" for i in range(1200)]
        (tmp_path / name).write_text("price,paid,pay\n" + "\n".join(lines) + "\n", encoding="utf-8")
        return tmp_path / name

    p.add(sales("sales.csv", "$"))
    p.types("sales", price="amount")
    p.steps("sales", [{"op": "derive", "name": "cost", "formula": "amount(paid)"}])
    p.roles("sales", pay="target")
    p.split("sales")
    p.register(p.train(model), "pay")
    p.promote("pay", 1, waive=True, by="Tester", reason="test")
    live = registry.resolve(p.store, "pay")
    assert Scorer(live).spec["signs"] == {"price": ["$"], "paid": ["£"]}

    # The same signs, and plain numbers from a program, say nothing.
    def notes_of(source):
        return " ".join(score_file(Scorer(live), source, tmp_path / "out.csv")["notes"])

    assert "values with" not in notes_of(sales("same.csv", "$"))
    assert "values with" not in notes_of(sales("plain.csv", "", ""))
    said = notes_of(sales("euro.csv", "€"))
    assert "price has values with €; the model learned from only $" in said and "paid" not in said
    assert "paid has values with $" in notes_of(sales("paid.csv", "$", "$"))

    client = TestClient(create_app(live))
    for price, named in (("€100.50", True), ("$100.50", False), (100.5, False)):
        answer = client.post("/v1/predict", json={"rows": [{"price": price, "paid": "£3"}]}).json()
        assert ("price has values with €" in " ".join(answer["warnings"])) is named, answer

    found = p.drift("pay@1", tmp_path / "euro.csv")
    price = next(c for c in found["columns"] if c["column"] == "price")
    assert found["status"] == price["status"] == "alert" and "price has values with €" in price["note"]
    assert not any(c.get("note") for c in p.drift("pay@1", tmp_path / "same.csv")["columns"])
    assert any(
        "values with $" in c.get("note", "") for c in p.drift("pay@1", tmp_path / "paid.csv")["columns"]
    )
