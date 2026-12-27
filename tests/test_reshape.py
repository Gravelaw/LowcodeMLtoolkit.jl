"""One row per visit instead of one column, and back. Nothing gets lost on the way."""

import numpy as np
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import data, reshape, store_files
from lowcodeml.cli import main
from lowcodeml.portable import ROW, PipelineError


def wide(rows=510, visits=40, skip=()):
    rng = np.random.default_rng(1)
    columns = {"patient_id": [f"p{i}" for i in range(rows)], "sex": rng.choice(["f", "m"], rows)}
    for name in ("weight", "pain"):
        for v in (v for v in range(1, visits + 1) if v not in skip):
            blank = rng.random(rows) < 0.1
            cells = rng.normal(70, 9, rows).round(2) if name == "weight" else rng.integers(0, 11, rows)
            columns[f"{name}_{v}"] = [None if b else c for b, c in zip(blank, cells.tolist(), strict=True)]
    return pl.DataFrame({k: list(v) for k, v in columns.items()})


@pytest.fixture
def study(tmp_path):
    def make(df, task="analysis", **roles):
        df.write_csv(tmp_path / "t.csv")
        p = lc.create(tmp_path / f"p{len(list(tmp_path.iterdir()))}", task=task)
        p.add(tmp_path / "t.csv", "t")
        if roles:
            p.roles("t", **roles)
        return p

    return make


def test_families_are_found_by_their_numbers():
    found = reshape.numbered(["id", "visit_1", "visit_2", "visit_10", "V1_BP", "V2_BP", "x9", "2020", "2021"])
    assert {n: list(m) for n, m in found.items()} == {"visit": [1, 2, 10], "BP": [1, 2]}


def test_columns_become_rows_and_blanks_stay(study):
    df = wide()
    p = study(df)
    assert [f["name"] for f in p.reshape("t")["found"]] == ["weight", "pain"]
    look = p.reshape("t", families=["weight", "pain"], counter="visit")
    assert (look["rows"], look["columns_after"], len(look["after"]["rows"])) == (20_400, 5, 5)
    made = p.reshape("t", save="visits", families=["weight", "pain"], counter="visit")
    long = p.frame("visits")
    assert made["rows"] == long.height == 20_400
    assert long.columns == [ROW, "patient_id", "sex", "visit", "weight", "pain"]
    blanks = sum(df[c].null_count() for c in df.columns if c.startswith("pain"))
    assert long["pain"].null_count() == blanks > 0
    assert p.store.table_entry("visits")["roles"] == {"patient_id": "group"}
    fewer = p.reshape("t", families=["weight", "pain"], drop_blank=True)["rows"]
    both = long.filter(pl.col("weight").is_null() & pl.col("pain").is_null()).height
    assert fewer == 20_400 - both < 20_400


@pytest.mark.parametrize("skip", [(), (7,)])
def test_there_and_back_gives_the_same_cells(study, skip):
    df = wide(80, 12, skip)
    p = study(df)
    p.reshape("t", save="long", families=["weight", "pain"], counter="visit")
    p.reshape(
        "long", save="back", way="columns", row=["patient_id"], names="visit", values=["weight", "pain"]
    )
    was, now = p.frame("t").drop(ROW), p.frame("back").drop(ROW)
    assert set(was.columns) == set(now.columns)
    assert now.select(was.columns).cast(was.schema).equals(was)


def test_a_number_that_only_one_family_has(study):
    p = study(wide(20, 5).drop("pain_3"))
    look = p.reshape("t", save="long", families=["weight", "pain"])
    long = p.frame("long")
    assert look["rows"] == 100 and long.filter(pl.col("number") == 3)["pain"].null_count() == 20
    assert "no column for 3" in p.reshape("t", families=["weight", "pain"])["warnings"][0]


def test_several_values_in_one_place_need_a_summary(study):
    df = pl.DataFrame({"who": ["a", "a", "a", "b"], "test": ["x", "x", "y", "x"], "v": [1, 3, 5, 7]})
    p = study(df)
    ask = {"way": "columns", "row": ["who"], "names": "test", "values": ["v"]}
    look = p.reshape("t", **ask)
    assert not look["ready"] and look["crowded"] == 1 and "up to 2 values" in look["sentence"]
    with pytest.raises(PipelineError, match="fall together"):
        p.reshape("t", save="w", **ask)
    found = {}
    for summary in reshape.SUMMARIES:
        found[summary] = p.reshape("t", **ask, summary=summary)["after"]["rows"][0]["v_x"]
    assert found == {"first": 1, "average": 2.0, "total": 4, "lowest": 1, "highest": 3}
    assert p.reshape("t", **ask, summary="total")["after"]["rows"][1] == {"who": "b", "v_x": 7, "v_y": None}


def test_what_cannot_be_done_is_refused(study):
    p = study(pl.DataFrame({"who": range(300), "day": range(300), "v": ["a"] * 300, "note": ["n"] * 300}))
    ask = {"way": "columns", "row": ["who"], "names": "day", "values": ["v"]}
    with pytest.raises(PipelineError, match="300 new columns, and 200"):
        p.reshape("t", **ask)
    assert p.reshape("t", **ask, most=300)["columns_after"] == 302
    with pytest.raises(PipelineError, match="no number"):
        p.reshape("t", **ask, most=300, summary="average")
    with pytest.raises(PipelineError, match="one job"):
        p.reshape("t", way="columns", row=["who"], names="who", values=["v"])
    with pytest.raises(PipelineError, match="No column named nobody"):
        p.reshape("t", way="columns", names="nobody", values=["v"])
    with pytest.raises(PipelineError, match="No numbered columns called visit"):
        p.reshape("t", families=["visit"])


def test_too_many_rows_are_refused_before_anything_is_made(study, monkeypatch):
    monkeypatch.setattr(reshape, "TOO_MANY", 100)
    with pytest.raises(PipelineError, match="200 rows"):
        study(wide(20, 10)).reshape("t", families=["pain"])


def test_mixed_kinds_become_text(study):
    p = study(
        pl.DataFrame({"id": [1, 2], "a_1": ["x", "y"], "a_2": [3, 4], "a_3": ["2024-01-01", "2024-01-02"]})
    )
    look = p.reshape("t", families=["a"])
    assert "becomes text" in look["warnings"][0]
    assert [r["a"] for r in look["after"]["rows"][:3]] == ["x", "3", "2024-01-01"]


def test_a_table_without_an_id_gets_one(study):
    p = study(wide(20, 3).drop("patient_id"))
    p.reshape("t", save="long", families=["pain"])
    assert p.store.table_entry("long")["roles"] == {"source_row": "group"}
    assert p.frame("long")["source_row"].n_unique() == 20


def test_patients_are_never_divided_and_locked_rows_stay_away(study):
    df = wide(200, 4).with_columns(left=pl.Series(np.random.default_rng(2).choice(["no", "yes"], 200)))
    p = study(df, task="classification", left="target")
    before = p.split("t")
    p.reshape("t", save="long", families=["weight", "pain"], counter="visit")
    long = p.frame("long", scope="all")
    assert long["patient_id"].n_unique() == before["rows"]["dev"] == 160
    assert p.store.table_entry("long")["roles"] == {"patient_id": "group", "left": "target"}
    split = p.split("long")
    folder = p.store.path / "splits" / split["id"]
    dev, test = (store_files.read(folder / f)["patient_id"] for f in ("dev", "test"))
    assert split["settings"]["strategy"] == "group" and not set(dev) & set(test)


def test_it_is_made_again_from_newer_rows(study, tmp_path):
    p = study(wide(20, 3))
    p.reshape("t", save="long", families=["pain"], counter="visit")
    wide(30, 3).write_csv(tmp_path / "t.csv")
    p.add(tmp_path / "t.csv", "t")
    assert data.outdated(p.store, "long") == ["t"]
    recipe = data.table_meta(p.store, "long")["options"]["reshape"]
    p.reshape(save="long", **recipe)
    assert p.frame("long").height == 90 and not data.outdated(p.store, "long")


def test_the_command_line(study, capsys):
    p = study(wide(20, 3))
    here = ["--project", str(p.store.path)]

    def run(*words):
        assert main(["reshape", *words, *here]) == 0
        return capsys.readouterr().out

    assert "weight: 3 columns, weight_1 to weight_3" in run("t")
    assert "20 rows and 8 columns become 60 rows and 5 columns." in run(
        "t", "weight", "pain", "--counter", "visit"
    )
    run("t", "kg=weight_1,weight_3", "--counter", "visit", "--save", "long")
    assert p.frame("long")["visit"].unique().sort().to_list() == [1, 3]
    assert "with 2 new columns" in run("long", "--names", "visit", "--values", "kg", "--row", "patient_id")
    assert main(["reshape", "t", "--summary", "first", *here]) == 2
    assert main(["reshape", "t", "pain", "--names", "sex", *here]) == 2
