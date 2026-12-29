"""The training rows that stand in for a column that is not known, where SHAP values are estimated."""

import json

import numpy as np
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import data as tables
from lowcodeml import insight, store_files

QUICK = {"neural_network": {"units": 8, "layers": 1, "max_epochs": 30}}


def visits(rows: int = 1500) -> pl.DataFrame:
    """Numbers with a tail and blanks, labels, a day and a free text. One person has a third of the rows."""
    rng = np.random.default_rng(3)
    size, cost = rng.normal(50, 10, rows), rng.exponential(20, rows)
    ward = rng.choice(["north", "south", "west"], rows, p=[0.6, 0.3, 0.1])
    words = np.array(["pain", "cough", "fever", "tired", "well"])
    return pl.DataFrame(
        {
            "id": np.arange(1, rows + 1),
            "person": np.where(np.arange(rows) % 3 == 0, 0, rng.integers(1, 200, rows)),
            "size": size,
            "cost": [None if b else c for b, c in zip(rng.random(rows) < 0.2, cost, strict=True)],
            "ward": ward,
            "day": pl.Series(np.datetime64("2024-01-01") + rng.integers(0, 365, rows)).cast(pl.Date),
            "said": [" ".join(rng.choice(words, 4)) + f" {i}" for i in range(rows)],
            "counts": np.where(ward == "west", 8.0, 1.0),
            "score": size / 10 + np.sqrt(cost) + 3 * (ward == "west") + rng.normal(0, 0.5, rows),
        }
    )


INPUTS = ["size", "cost", "ward", "day", "said"]


def start(folder, frame, *, group=False, weight=False):
    frame.write_csv(folder / "visits.csv")
    p = lc.create(folder / "p", task="regression")
    p.add(folder / "visits.csv")
    more = ({"person": "group"} if group else {}) | ({"counts": "weight"} if weight else {})
    p.roles("visits", **{"score": "target", "id": "id", **more})
    p.split("visits", folds=3)
    return p


def trained(p, model="neural_network"):
    return p.train(model, features=INPUTS, params=QUICK.get(model, {}), prep={"text": "pieces"})


def kept(p, run) -> pl.DataFrame:
    said = json.loads((p.store.path / "runs" / run["id"] / "explain.json").read_text("utf-8"))
    return pl.DataFrame(said["rows"])


def learned(p, run) -> pl.DataFrame:
    return store_files.read(tables.split_file(p.store, run["split"], "dev"))


@pytest.fixture(scope="module")
def plain(tmp_path_factory):
    p = start(tmp_path_factory.mktemp("plain"), visits())
    return p, trained(p)


def test_they_are_like_all_training_rows(plain):
    p, run = plain
    some, every = kept(p, run), learned(p, run)
    assert some.height == insight.TYPICAL_ROWS and some.columns == INPUTS  # no target, id or person
    for name in ("size", "cost"):
        spread = every[name].std()
        assert abs(some[name].mean() - every[name].mean()) < 0.15 * spread
        assert some[name].std() == pytest.approx(spread, rel=0.25)
    assert some["cost"].is_null().mean() == pytest.approx(0.2, abs=0.08)
    for ward in ("north", "south", "west"):
        assert (some["ward"] == ward).mean() == pytest.approx((every["ward"] == ward).mean(), abs=0.08)
    # The start of every explanation is their average answer, and that is about the one of all rows.
    start = p.explain_row(run, id=int(every["id"][0]))["start"]
    assert start == pytest.approx(every["score"].mean(), abs=0.15 * every["score"].std())


def test_they_are_real_training_rows_and_the_same_for_the_same_seed(plain, tmp_path):
    p, run = plain
    some, every = kept(p, run), learned(p, run)
    assert set(some["said"]) <= set(every["said"]) and some["said"].n_unique() == some.height
    aside = set(visits()["said"]) - set(every["said"])
    assert len(aside) > 100 and not aside & set(some["said"])
    assert kept(p, trained(p)).equals(some)
    # Other values in the rows set aside for the test change nothing.
    changed = visits().with_columns(
        size=pl.when(pl.col("said").is_in(list(aside))).then(999.0).otherwise(pl.col("size"))
    )
    other = start(tmp_path, changed)
    again = trained(other)
    assert set(learned(other, again)["said"]) == set(every["said"])
    assert kept(other, again).equals(some)


def test_a_row_counts_as_much_as_its_weight(tmp_path):
    p = start(tmp_path, visits(), weight=True)
    run = trained(p)
    some, every = kept(p, run), learned(p, run)
    west = (every["ward"] == "west").to_numpy()
    share = every["counts"].to_numpy()[west].sum() / every["counts"].sum()
    assert share > 0.4 and west.mean() < 0.15
    assert (some["ward"] == "west").mean() == pytest.approx(share, abs=0.08)


def test_a_person_has_the_same_share_here(tmp_path):
    p = start(tmp_path, visits(), group=True)
    run = trained(p)
    some, every = kept(p, run), learned(p, run)
    who = some.join(every.select("said", "person"), on="said")["person"]
    assert len(who) == some.height and "person" not in some.columns
    for person, rows in every["person"].value_counts().iter_rows():
        assert abs((who == person).sum() - some.height * rows / every.height) <= 1


def test_a_small_table_gives_all_its_rows(tmp_path):
    p = start(tmp_path, visits(60))
    run = p.train("svm", features=INPUTS[:3])
    some, every = kept(p, run), learned(p, run)
    assert every.height < insight.TYPICAL_ROWS
    assert some.equals(every.sort("id").select(INPUTS[:3]))


def test_a_small_table_with_weights_counts_them(tmp_path):
    """50 places for fewer rows: a row that stands for many has several of them."""
    p = start(tmp_path, visits(60), weight=True)
    run = p.train("svm", features=INPUTS[:3])
    some, every = kept(p, run), learned(p, run)
    due = insight.TYPICAL_ROWS * every["counts"].to_numpy() / every["counts"].sum()
    assert every.height < insight.TYPICAL_ROWS == some.height and due.max() > 2
    for size, places in zip(every["size"], due, strict=True):
        assert abs((some["size"] == size).sum() - places) < 1


def test_columns_that_say_nothing_are_no_problem(tmp_path):
    frame = visits(300).with_columns(size=pl.lit(1.0), ward=pl.lit("north"), cost=pl.lit(None, pl.Float64))
    facts = [insight._facts(frame[c], np.full(300, 1 / 300)) for c in ("size", "ward", "cost", "said", "day")]
    assert all(np.isfinite(f).all() for f in facts) and not any(f.any() for f in facts[:3])


def test_older_runs_and_versions_keep_their_reasons(plain):
    p, run = plain
    folder = p.store.path / "runs" / run["id"]
    now = (folder / "explain.json").read_bytes()
    p.register(run, "new")
    assert (p.store.path / "models" / "new" / "0001" / "explain.json").read_bytes() == now
    who = int(learned(p, run)["id"][0])
    assert p.explain_row("new@1", id=who)["contributions"] == p.explain_row(run, id=who)["contributions"]
    # A run with the 24 rows of an earlier version keeps them, also when it is registered now.
    fitted = json.loads((folder / "model.json").read_text("utf-8"))
    before = insight.background(p.store, run["split"], fitted, older=True)
    assert len(before["rows"]["size"]) == 24
    try:
        (folder / "explain.json").write_text(json.dumps(before), "utf-8")
        p.register(run, "old")
        said = json.loads((p.store.path / "models" / "old" / "0001" / "explain.json").read_text("utf-8"))
        assert said == before
        # So does a run from before they were kept at all.
        old = p.explain_row(run, id=who)
        (folder / "explain.json").unlink()
        assert p.explain_row(run, id=who) == old
    finally:
        (folder / "explain.json").write_bytes(now)


def test_an_export_holds_none_of_them(plain, tmp_path):
    p, run = plain
    p.export(run, tmp_path / "out")
    files = [f for f in (tmp_path / "out").rglob("*") if f.is_file()]
    assert files and "explain.json" not in {f.name for f in files}
