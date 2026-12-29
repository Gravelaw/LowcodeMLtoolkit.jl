"""Change against a base column for many columns at once (FE-04 of the specs)."""

import json

import numpy as np
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import from_base, origin
from lowcodeml.cli import main
from lowcodeml.portable import ROW, PipelineError
from lowcodeml.scoring import Scorer


@pytest.fixture
def visits(tmp_path):
    """40 visits in a wide table, with blanks and a base that is sometimes 0."""
    rng = np.random.default_rng(3)
    data = {f"hb_v{i}": np.round(rng.normal(12, 2, 200), 1) for i in range(1, 41)}
    data["hb_v1"][:4] = 0
    df = pl.DataFrame(data).with_columns(
        pl.when(pl.Series(rng.random(200)) > 0.05).then(c).alias(c) for c in data
    )
    df = df.with_columns(ill=pl.Series(rng.random(200) < 0.5), ward=pl.lit("a"))
    df.write_parquet(tmp_path / "visits.parquet")
    p = lc.create(tmp_path / "p", task="classification")
    p.add(tmp_path / "visits.parquet")
    p.roles("visits", ill="target")
    return p, df


LATER = [f"hb_v{i}" for i in range(2, 41)]


@pytest.mark.parametrize("percent", [False, True])
def test_39_visits_against_the_first(visits, percent):
    p, df = visits
    seen = p.change("visits", "hb_v1", LATER, percent, save=False)
    assert not seen["saved"] and p.store.table_entry("visits")["steps"] == []
    done = p.change("visits", "hb_v1", LATER, percent)
    assert len(done["names"]) == 39 and done["names"][0] == (
        "hb_v2_change_percent" if percent else "hb_v2_change"
    )
    made, base = p.frame("visits").sort(ROW), df["hb_v1"].to_numpy()
    for name, column in zip(done["names"], LATER, strict=True):
        want = df[column].to_numpy() - base
        if percent:
            want = np.divide(100 * want, base, out=np.full(200, np.nan), where=base != 0)
        np.testing.assert_allclose(made[name].cast(pl.Float64).fill_null(np.nan).to_numpy(), want, rtol=1e-12)
    zero = int((base == 0).sum())
    assert done["base_zero"] == (zero if percent else 0)
    assert any(f"hb_v1 is 0 in {zero} rows" in n for n in done["notes"]) is percent
    one = done["changes"][0]
    assert one["rows"] == made[done["names"][0]].count() and one["average"] == pytest.approx(
        made[done["names"][0]].mean()
    )
    # Ordinary fixes, which go together.
    steps = p.store.table_entry("visits")["steps"]
    assert [s["op"] for s in steps] == ["derive"] * 39
    assert (
        "hb_v1"
        in origin.origin(p.store, "visits", "hb_v2_change" + ("_percent" if percent else ""))["sentence"]
    )


def test_a_model_makes_them_again_for_new_rows(visits, tmp_path):
    p, df = visits
    p.change("visits", "hb_v1", LATER[:3])
    p.split("visits")
    for model in ("logistic", "neural_network"):
        run = p.train(model, features=["hb_v2_change", "hb_v3_change"])
        scorer = Scorer(p.store.path / "runs" / run["id"])
        assert sorted(scorer.spec["inputs"]) == ["hb_v1", "hb_v2", "hb_v3"]
        rows = df.head(5).drop("ill").to_dicts()
        answers = [scorer.records([r])[0][0]["ill_probability"] for r in rows]
        assert answers == pytest.approx([r["ill_probability"] for r in scorer.records(rows)[0]])


def test_what_is_refused(visits):
    p, _ = visits
    for given, words in (
        (("hb_v1", []), "at least one column"),
        (("hb_v1", ["hb_v1"]), "at least one column"),
        (("hb_v0", ["hb_v2"]), "No column named hb_v0"),
        (("hb_v1", ["ward"]), "ward does not hold numbers"),
        (("hb_v1", ["ill"]), "ill does not hold numbers"),
    ):
        with pytest.raises(PipelineError, match=words):
            p.change("visits", *given)
    p.change("visits", "hb_v1", ["hb_v2"])
    with pytest.raises(PipelineError, match="already a column named hb_v2_change"):
        p.change("visits", "hb_v1", ["hb_v2"])


def test_the_target_gives_no_change(visits):
    p, _ = visits
    p.roles("visits", ill=None, hb_v3="target")
    with pytest.raises(PipelineError, match="uses the target 'hb_v3'"):
        p.change("visits", "hb_v1", ["hb_v2", "hb_v3"], save=False)


def test_many_new_columns_need_a_yes(visits, monkeypatch):
    p, _ = visits
    monkeypatch.setattr(from_base, "MOST", 5)
    with pytest.raises(PipelineError, match="39 new columns") as refused:
        p.change("visits", "hb_v1", LATER)
    assert refused.value.code == "many" and refused.value.details == {"columns": 39, "most": 5}
    assert len(p.change("visits", "hb_v1", LATER, many=True)["names"]) == 39


def test_the_command_line(visits, capsys):
    p, _ = visits
    line = ["change", "visits", "hb_v1", "hb_v3*", "-p", str(p.store.path)]
    assert main(line) == 0
    text = capsys.readouterr().out
    assert "hb_v30_change" in text and "Add --save" in text
    assert main([*line, "--percent", "--save", "--json"]) == 0
    assert len(json.loads(capsys.readouterr().out)["names"]) == 11
    assert len(p.store.table_entry("visits")["steps"]) == 11
    assert main([*line, "--json"]) == 0  # the new columns are no visits
    assert len(json.loads(capsys.readouterr().out)["names"]) == 11
