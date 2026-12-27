"""A link that turns round, or vanishes, inside the groups of another column always gets a note. Others hardly do."""

import numpy as np
import polars as pl
import pytest

import lowcodeml as lc


def table(kind, seed, people=False, rows=3000):
    rng = np.random.default_rng(seed)
    who = np.repeat(np.arange(rows // 20), 20) if people else np.arange(rows)
    group = rng.integers(0, 4, who.max() + 1)[who]
    own = [rng.normal(size=who.max() + 1)[who] * 0.7 for _ in range(2)] if people else [0, 0]
    a, b = (rng.normal(size=rows) * 0.7 + part for part in own)
    if kind == "turns":
        a, b = 1.5 * group + a, 1.5 * group - 0.8 * a + 0.6 * b
    elif kind == "gone":
        a, b = group + a, group + b
    else:
        b = b + 0.6 * a
    return pl.DataFrame(
        {
            "who": who,
            "a": a,
            "b": b,
            "region": [f"r{g}" for g in group],
            **{f"other_{i}": rng.integers(0, 2 + i, rows).astype(str) for i in range(6)},
            "day": pl.Series(rng.integers(0, 900, rows)).cast(pl.Date),
        }
    )


def link(tmp_path, frame, people=False, **options):
    p = lc.create(tmp_path, task="analysis")
    frame.write_parquet(tmp_path.with_suffix(".parquet"))
    p.add(tmp_path.with_suffix(".parquet"), "t")
    p.roles("t", who="group" if people else "id")
    seen = p.overview("t", **options)
    return next(k for k in seen["links"] + seen["with"] if {"a", "b"} == set(k["columns"]))


@pytest.mark.parametrize("people", [False, True])
@pytest.mark.parametrize("kind", ["turns", "gone"])
def test_a_link_that_comes_from_groups_gets_a_note(tmp_path, kind, people):
    for seed in range(3):
        note = link(tmp_path / f"{seed}", table(kind, seed, people), people)["inside"]
        assert (note["kind"], note["by"]) == (kind, "region")
        assert "inside each region" in note["text"]


@pytest.mark.parametrize("people", [False, True])
def test_an_ordinary_link_gets_none(tmp_path, people):
    assert link(tmp_path / "p", table("same", 1, people), people)["inside"] is None


def test_the_rates_of_the_specification():
    from lowcodeml import inside, links

    def said(kind, seed, people):
        df = table(kind, seed, people)
        who = df["who"].to_numpy() if people else None
        ready = links.Table([df["a"].to_numpy(), df["b"].to_numpy()], [True, True], who, names=["a", "b"])
        return inside.notes(df, ready, [(0, 1)], [c for c in df.columns if c not in "ab" and c != "who"])[0]

    for people in (False, True):
        for kind in ("turns", "gone"):
            assert all(said(kind, seed, people) for seed in range(40))
        assert sum(said("same", seed, people) is not None for seed in range(100)) <= 5


def test_the_outcome_of_a_rare_yes(tmp_path):
    rng = np.random.default_rng(2)
    ward = rng.integers(0, 2, 8000)
    dose = rng.normal(size=8000) + 2.5 * ward
    ill = rng.random(8000) < np.where(ward, 0.12, 0.005)
    frame = pl.DataFrame(
        {"who": range(8000), "a": dose, "b": np.where(ill, "yes", "no"), "ward": ward.astype(str)}
    )
    found = link(tmp_path / "p", frame, understand="b")
    assert found["target"] == "b" and found["inside"]["by"] == "ward"


def test_over_time(tmp_path):
    rng = np.random.default_rng(3)
    day = rng.integers(0, 1000, 3000)
    frame = pl.DataFrame(
        {
            "who": range(3000),
            "a": day / 150 + rng.normal(size=3000),
            "b": day / 150 + rng.normal(size=3000),
            "day": pl.Series(day).cast(pl.Date),
        }
    )
    note = link(tmp_path / "p", frame)["inside"]
    assert note["by"] == "day" and "inside each part of day" in note["text"]


@pytest.mark.parametrize("bands", [2, 4, 5])
def test_the_same_column_in_bands_says_nothing(bands):
    from lowcodeml import inside, links

    for seed in range(20):
        rng = np.random.default_rng(seed)
        age = rng.uniform(20, 80, 2000).round()
        pressure = 0.5 * age + rng.normal(0, 9, 2000)
        cut = np.quantile(age, np.arange(1, bands) / bands)
        df = pl.DataFrame(
            {"a": age, "b": pressure, "age_group": [f"g{k}" for k in np.searchsorted(cut, age, side="right")]}
        )
        ready = links.Table([age, pressure], [True, True], names=["a", "b"])
        assert inside.notes(df, ready, [(0, 1)], ["age_group"]) == [None]
        # A few people in the wrong band, or up to two years off at every border, are still the same column.
        for wrong in (0.01, 0.02):
            some = rng.random(2000) < wrong
            drawn = np.where(some, rng.integers(0, bands, 2000), np.searchsorted(cut, age, side="right"))
            other = df.with_columns(age_group=pl.Series([f"g{k}" for k in drawn]))
            assert inside.notes(other, ready, [(0, 1)], ["age_group"]) == [None]
