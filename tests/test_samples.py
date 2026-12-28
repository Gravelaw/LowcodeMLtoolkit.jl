"""Samples of large tables: random, without test rows, and with enough rows of a rare outcome."""

import numpy as np
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import clean, overview, profile, samples, store_files
from lowcodeml.portable import ROW


@pytest.fixture
def small_samples(monkeypatch):
    """A "large" table has more than 4,000 rows here, so that the tests stay quick."""
    monkeypatch.setattr(samples, "ROWS", 4_000)
    monkeypatch.setattr(overview, "FIRST", 1_000)
    monkeypatch.setattr(overview.strongest, "__defaults__", (None, 3_000))


def made(tmp_path, frame, task="analysis", **roles):
    frame.write_parquet(tmp_path / "t.parquet")
    p = lc.create(tmp_path / "p", task=task)
    p.add(tmp_path / "t.parquet")
    if roles:
        p.roles("t", **roles)
    return p


def rare(n=60_000):
    rng = np.random.default_rng(3)
    yes = rng.random(n) < 0.005
    return pl.DataFrame(
        {
            "up": rng.normal(size=n) + 3 * yes,
            "also": rng.normal(size=n) + 3 * yes,
            "kind": rng.choice(["a", "b", "c"], n),
            "yes": np.where(yes, "yes", "no"),
        }
    )


def test_random_the_same_each_time_and_made_once(tmp_path, small_samples):
    # Two machines write rows in turn, which every tenth row would not show.
    p = made(tmp_path, pl.DataFrame({"machine": [1, 2] * 10_000, "n": range(20_000)}))
    assert not samples.ready(p.store, "t")
    file = samples.prepare(p.store, "t")
    assert samples.ready(p.store, "t") and samples.prepare(p.store, "t") == file
    some = samples.some_rows(p.store, "t", ["machine", "n"], 1_000)
    assert some.height == 1_000 and some[ROW].is_sorted()
    assert abs((some["machine"] == 1).mean() - 0.5) < 0.05
    assert abs(some["n"].mean() - 10_000) < 600  # the first rows of the file are a sample too
    assert some.equals(samples.some_rows(p.store, "t", ["machine", "n"], 1_000))


def test_another_table_another_sample_and_no_test_rows(tmp_path, small_samples):
    p = made(tmp_path, rare(), "classification", yes="target")
    before = samples.prepare(p.store, "t")
    p.split("t", folds=2)
    after = samples.prepare(p.store, "t")
    assert after != before and not before.exists()
    split = p.store.manifest()["active_split"]["id"]
    test = store_files.read(p.store.path / "splits" / split / "test")[ROW]
    some = samples.some_rows(p.store, "t", ["up"], 3_000)
    more, _ = samples.rare_rows(p.store, "t", "yes", samples.some_rows(p.store, "t", ["yes"], 3_000))
    for rows in (pl.read_parquet(after)[ROW], some[ROW], more[ROW]):
        assert not rows.is_in(test.implode()).any()


def test_a_rare_outcome_gets_more_rows_for_its_own_links_only(tmp_path, small_samples):
    p = made(tmp_path, rare())
    r = p.overview("t", understand="yes")
    assert "more rows with yes were read" in " ".join(r["notes"])
    assert {k["columns"][0] for k in r["with"]} == {"up", "also"}
    # Both rise with yes, and among so many rows with yes they would seem to go together.
    assert not [k for k in r["links"] if set(k["columns"]) == {"up", "also"}]
    # The sentence counts all rows, on a scale on which something is left to see.
    said = next(f["sentence"] for f in r["findings"] if f["kind"] == "link")
    assert " of 1,000 rows with " in said


def test_the_first_look_is_from_few_rows_and_not_kept(tmp_path, small_samples):
    p = made(tmp_path, rare())
    assert overview.first_look(p.store, "t") is None  # reading the whole table would not be quick
    samples.prepare(p.store, "t")
    first = overview.first_look(p.store, "t", "yes")
    assert first["first"] == 1_000 and first["columns"][0]["count"] == 1_000
    assert first["scope"]["total"] == 60_000 and "From 1,000 of 60,000 rows" in " ".join(first["notes"])
    assert not list((p.store.path / "overviews").glob("*.json"))
    final = p.overview("t", understand="yes")
    assert "first" not in final and final["columns"][0]["count"] == 60_000


def test_no_first_look_at_a_small_table(tmp_path):
    p = made(tmp_path, rare(2_000))
    assert overview.first_look(p.store, "t") is None


def test_quantiles_of_sorted_values_are_the_usual_ones():
    from lowcodeml.profile import QUANTILES, _in_sorted

    rng = np.random.default_rng(1)
    for n in (1, 2, 7, 1_000):
        order = np.sort(rng.normal(size=n))
        assert _in_sorted(order, QUANTILES) == pytest.approx(np.quantile(order, QUANTILES), rel=1e-12)
    assert np.isnan(_in_sorted(np.array([1.0, np.nan]), QUANTILES)).all()


def test_cleaning_finds_the_same_with_and_without_known_facts(tmp_path):
    """Facts that are known save reading a column again. They must not hide anything."""
    n = 3_000
    rng = np.random.default_rng(2)
    messy = pl.DataFrame(
        {
            "age": pl.Series(rng.integers(20, 80, n)).set(pl.Series(np.arange(n) < 9), 999),
            "city": rng.choice(["Rome", "rome ", "Oslo"], n),
            "sex": rng.choice(["M", "Male", "F"], n),
            "answer": rng.choice(["a", "b", "unknown"], n),
            "holes": pl.Series(rng.normal(size=n)).set(pl.Series(np.arange(n) % 7 == 0), None),
            "same": ["x"] * n,
            **{f"qol_{i}": rng.choice([-9, 0, 1, 2, 3], n) for i in range(4)},
            **{f"n{i}": rng.normal(size=n) for i in range(12)},
        }
    )
    for name, frame in (("t", messy), ("copies", pl.concat([messy, messy[:5]]))):
        folder = tmp_path / name
        folder.mkdir()
        p = made(folder, frame, "classification")
        before = clean.suggest(p.store, "t")
        profile.profile(p.store, "t")
        assert clean.suggest(p.store, "t") == before
        assert len(before["found"]) >= 6
        assert ("repeated rows" in {f["kind"] for f in before["found"]}) == (name == "copies")
