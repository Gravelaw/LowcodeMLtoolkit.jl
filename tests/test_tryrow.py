"""A row that is changed by hand: the answer is that of a file, test rows stay closed and nothing is kept."""

import json

import polars as pl
import pytest
from test_summary import of_kind

from lowcodeml import store_files, tryrow
from lowcodeml.cli import main
from lowcodeml.portable import PipelineError

KINDS = ["numbers", "two", "three", "survival", "groups", "unusual"]


def files(p):
    return {f: f.read_bytes() for f in p.store.path.rglob("*") if f.is_file()}


@pytest.mark.parametrize("kind", KINDS)
def test_the_answer_is_that_of_a_scored_file(kind, tmp_path):
    p, run = of_kind(kind, tmp_path)
    form = tryrow.row_form(p.store, run["id"])
    assert form["start"] == "a typical row" and form["inputs"]
    number = next(i for i in form["inputs"] if "number" in i["kind"])
    before = files(p)
    tried = p.try_row(run, {number["name"]: number["high"]})
    assert files(p) == before  # no log, no file
    assert tried["changed"] == [number["name"]] and not any("above" in n for n in tried["notes"])
    row = {c: [v] for c, v in tried["values"].items()}
    inputs, key = run["spec"]["inputs"], run["spec"]["id"]
    if key in row:
        row[key] = ["987654"]  # a typical row is nobody's, and a file needs an id
    pl.DataFrame(
        row, schema_overrides={c: pl.String for c in row if inputs[c] in ("text", "category")}
    ).write_csv(tmp_path / "one.csv")
    p.predict(run, tmp_path / "one.csv", tmp_path / "said.csv", output="both")
    said = pl.read_csv(tmp_path / "said.csv", infer_schema=False).to_dicts()[0]
    for name, value in tried["now"]["answer"].items():
        if isinstance(value, float):
            assert float(said[name]) == pytest.approx(value, rel=1e-6), name
        else:
            assert said[name].lower() == str(value).lower()
    assert tried["careful"].startswith("This shows what the model says")
    assert bool(tried["reasons"]) == (kind != "groups")


def test_a_forecast_is_refused(tmp_path):
    p, run = of_kind("forecasting", tmp_path)
    with pytest.raises(PipelineError, match="whole history"):
        p.try_row(run, {})


def test_a_row_by_its_id_and_what_the_model_does_not_know(tmp_path):
    p, run = of_kind("two", tmp_path)
    split = next((p.store.path / "splits").iterdir())
    known, locked = (store_files.read(split / n) for n in ("dev", "test"))
    key = run["spec"]["id"]
    mine = str(known[key][3])
    tried = p.try_row(run, {}, id=mine)
    assert tried["was"] == tried["now"] and tried["start"] == f"{key} {mine}" and tried["changed"] == []
    assert tried["now"]["number"] == pytest.approx(p.explain_row(run, id=mine)["prediction"])
    with pytest.raises(PipelineError, match="Locked test rows"):
        p.try_row(run, {}, id=str(locked[key][0]))
    with pytest.raises(PipelineError, match="Locked test rows"):
        p.try_row(run, {}, row=int(locked["__row"][0]) + 1 if "__row" in locked.columns else 10**6)
    odd = p.try_row(run, {"income": 1e9, "city": "Atlantis"}, id=mine)["notes"]
    assert any(n.startswith("income: 1 value is far outside") for n in odd)
    assert any(n.startswith("city: this label was never seen") for n in odd)
    with pytest.raises(PipelineError, match="What was typed for income cannot be read"):
        p.try_row(run, {"income": "plenty"})
    with pytest.raises(PipelineError, match="Do you mean income"):
        p.try_row(run, {"incomes": 3})


def test_every_door_and_the_report(tmp_path, capsys):
    p, run = of_kind("three", tmp_path)
    folder = str(p.store.path)
    assert main(["try", run["id"], "--set", "income=987654321", "--set", "city=", "-p", folder]) == 0
    said = capsys.readouterr().out
    assert "city = blank" in said and "far outside the training rows" in said and "Chance of" in said
    log = (p.store.path / "audit.jsonl").read_text("utf-8")
    assert "987654321" not in log
    assert p.report()["results"] == [] or not p.report()["results"]
    p.add_to_report("A try", "try_row", run=run["id"], values={"income": 987654321})
    kept = json.loads((p.store.path / "findings.json").read_text("utf-8"))[0]
    assert kept["rows"][0]["column"] == "income" and kept["rows"][0]["value"] == 987654321
    assert "987654321" not in (p.store.path / "audit.jsonl").read_text("utf-8")


def test_an_answer_without_end_is_said_and_has_no_reasons(tmp_path):
    p, _ = of_kind("numbers", tmp_path)
    run = p.train("ridge", log_target=True)
    tried = p.try_row(run, {"a": 1e6})
    assert tried["now"]["number"] is None and tried["reasons"] == []
    assert "too large to write" in tried["said"] and any("No reasons" in n for n in tried["notes"])
