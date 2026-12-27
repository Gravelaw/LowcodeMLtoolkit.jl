"""Columns that are blank together, and what goes with their blanks."""

import numpy as np
import polars as pl

import lowcodeml as lc
from lowcodeml.cli import main


def project(tmp_path, frame, **roles):
    p = lc.create(tmp_path / "p", task="analysis")
    frame.write_parquet(tmp_path / "t.parquet")
    p.add(tmp_path / "t.parquet", "t")
    if roles:
        p.roles("t", **roles)
    return p


def visits(patients=150):
    rng = np.random.default_rng(1)
    who, visit = (g.ravel() for g in np.meshgrid(range(patients), range(1, 7), indexing="ij"))
    n = len(who)

    def lab(keep):
        values = pl.Series(rng.normal(size=n).round(2))
        return pl.select(pl.when(pl.Series(keep)).then(values)).to_series()

    frame = {"patient_id": who, "visit": visit, "score": rng.normal(size=n)}
    frame |= {f"lab_{chr(97 + i % 26)}{i // 26}x": lab(visit < 4) for i in range(34)}
    frame |= {f"scan_{k}": lab((visit == 1) | (visit == 5)) for k in ("left", "right")}
    return pl.DataFrame(frame)


def test_blanks_by_plan_are_two_findings_and_not_forty(tmp_path):
    p = project(tmp_path, visits(), patient_id="group")
    found = [f for f in p.overview("t")["findings"] if f["class"] == 5]
    assert len(found) == 2
    sizes = {len(f["columns"]): f for f in found}
    assert "only filled where visit is 1, 2 or 3." in sizes[34]["sentence"]
    assert "only filled where visit is 1 or 5." in sizes[2]["sentence"]
    assert "nobody measured" in sizes[2]["why"]


def test_blanks_that_go_with_another_column(tmp_path):
    rng = np.random.default_rng(2)
    age, n = rng.integers(18, 90, 4000), 4000
    bare = rng.random(n) < np.where(age > 60, 0.31, 0.06)
    pay = pl.select(pl.when(pl.Series(~bare)).then(pl.Series(rng.normal(size=n)))).to_series()
    luck = pl.select(pl.when(pl.Series(rng.random(n) > 0.2)).then(pl.Series(rng.normal(size=n)))).to_series()
    p = project(tmp_path, pl.DataFrame({"age": age, "income": pay, "luck": luck, "z": rng.normal(size=n)}))
    seen = {g["columns"][0]: g for g in p.blanks("t")["groups"]}
    assert seen["income"]["link"]["column"] == "age"
    assert "of 100 rows with age" in seen["income"]["clue"] and "or more, in" in seen["income"]["clue"]
    assert "poor guess" in seen["income"]["why"]
    assert seen["luck"]["clue"] is None and "does not prove" in p.blanks("t")["note"]


def test_columns_that_share_nearly_all_blanks_are_one_group(tmp_path):
    rng = np.random.default_rng(3)
    bare = rng.random(3000) < 0.3
    other = bare.copy()
    other[np.flatnonzero(bare)[:20]] = False
    frame = pl.DataFrame(
        {"n": rng.normal(size=3000), "one": rng.normal(size=3000), "two": rng.normal(size=3000)}
    )
    frame = frame.with_columns(
        pl.when(pl.Series(~bare)).then("one").alias("one"),
        pl.when(pl.Series(~other)).then("two").alias("two"),
    )
    (group,) = project(tmp_path, frame).blanks("t")["groups"]
    assert set(group["columns"]) == {"one", "two"} and "nearly the same rows" in group["text"]


def test_from_the_command_line(tmp_path, capsys):
    p = project(tmp_path, visits(), patient_id="group")
    assert main(["blanks", "t", "-p", str(p.store.path)]) == 0
    said = capsys.readouterr().out
    assert "only filled where visit is 1 or 5" in said
