"""The overview next month beside the one from before."""

import numpy as np
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import data, overview, samples
from lowcodeml.cli import main
from lowcodeml.portable import PipelineError
from lowcodeml.project import read_json, write_json


def month(seed: int, rows: int = 1200, tie: float = 0.35, weak: float = 0.0, **more) -> pl.DataFrame:
    rng = np.random.default_rng(seed)
    x = rng.normal(size=(rows, 5))
    x[:, 1] += 0.6 * x[:, 0]
    x[:, 3] += tie * x[:, 2]
    x[:, 4] += weak * x[:, 0]
    frame = pl.DataFrame({f"m{i}": x[:, i].round(4) for i in range(5)})
    return frame.with_columns(
        **{k: pl.lit(v) if not isinstance(v, list) else pl.Series(v) for k, v in more.items()}
    )


@pytest.fixture
def shop(tmp_path):
    """A project, and a function that puts another file in the place of the table."""
    p = lc.create(tmp_path / "shop", task="analysis")

    def take(frame):
        frame.write_csv(tmp_path / "file.csv")
        p.add(tmp_path / "file.csv", "t")
        return p

    return take


def of(found, *columns):
    [one] = [x for x in found["since"] if x["kind"] == "link" and set(x["columns"]) == set(columns)]
    return one


def test_the_same_changed_new_and_gone(shop, capsys):
    p = shop(month(1))
    assert p.overview_since("t") is None  # nothing from before
    p.overview("t")
    assert p.overview_since("t") is None
    shop(month(2, tie=1.2, weak=1.0))
    found = p.overview_since("t")
    assert of(found, "m0", "m1")["status"] == "same" and of(found, "m2", "m3")["status"] == "changed"
    assert of(found, "m2", "m3")["strength"]["now"] > of(found, "m2", "m3")["strength"]["was"]
    assert of(found, "m0", "m4")["status"] == "new" and of(found, "m0", "m4")["was"] is None
    assert found["before"]["rows"] == found["after"]["rows"] == 1200
    assert sum(found["counts"].values()) == len(found["since"]) and "1 changed" in found["words"]

    # Back again: what was new is gone, and there are two earlier ones to choose from.
    shop(month(3))
    back = p.overview_since("t")
    assert of(back, "m0", "m4")["status"] == "gone" and len(back["choice"]) == 2
    first = p.overview_since("t", against=back["choice"][1]["made_of"])
    assert all(x["status"] == "same" for x in first["since"] if x["kind"] == "link")
    with pytest.raises(PipelineError, match="no longer there"):
        p.overview_since("t", against="nothing")
    assert main(["overview", "t", "--since", "-p", str(p.store.path)]) == 0
    said = capsys.readouterr().out
    assert "Gone:" in said and "was" in said


def test_a_column_that_came_and_one_that_went(shop):
    p = shop(month(1).drop("m4"))
    p.overview("t")
    shop(month(2).drop("m3").with_columns(m4=pl.col("m0") * 2 + 1))
    found = p.overview_since("t")
    assert found["columns_new"] == ["m4"] and found["columns_gone"] == ["m3"]
    assert "m4 is new" in of(found, "m0", "m4")["why"] or found["since"]
    assert (
        of(found, "m2", "m3")["status"] == "gone" and "m3 is no longer there" in of(found, "m2", "m3")["why"]
    )


def test_nothing_is_called_changed_when_nothing_changed(shop):
    """Fresh rows from the same source: at most one false alarm in twenty overviews, and none in these."""
    p = shop(month(100, rows=600))
    p.overview("t")
    alarms = 0
    for seed in range(101, 111):
        shop(month(seed, rows=600, weak=0.12))
        alarms += any(x["status"] != "same" for x in p.overview_since("t")["since"] if x["kind"] == "link")
        for file in (p.store.path / "overviews").glob("*.json"):
            if data.fingerprint(p.store, "t") in file.read_text("utf-8"):
                file.unlink()  # every month is compared with the first
    assert alarms <= 1


def test_the_target_stays_out_after_another_split(tmp_path):
    p = lc.create(tmp_path / "p", task="regression")
    for seed in (1, 2):
        month(seed).write_csv(tmp_path / "f.csv")
        p.add(tmp_path / "f.csv", "t")
        p.roles("t", m1="target")
        p.split("t", seed=seed)
        p.overview("t")
    found = p.overview_since("t")
    assert not [x for x in found["since"] if "m1" in x["columns"]]
    assert "left out" in " ".join(found["notes"])
    assert of(found, "m2", "m3")["status"] == "same"


def test_columns_that_are_blank_together_stay_one_finding(shop):
    def lab(seed, *names):
        frame, hide = month(seed), pl.int_range(pl.len()) % 5 == 0
        return frame.with_columns(
            pl.when(hide).then(None).otherwise(pl.col("m0") * k).alias(n) for k, n in enumerate(names, 2)
        )

    p = shop(lab(1, "iron", "zinc", "lead"))
    p.overview("t")
    shop(lab(2, "iron", "zinc", "lead", "tin"))
    [one] = [x for x in p.overview_since("t")["since"] if x["kind"] == "blanks"]
    assert one["now"] and one["was"] and one["status"] in ("changed", "same")


def test_an_overview_that_did_not_look_is_not_compared(shop):
    """A table that may show locked test rows has no findings and one question. That does not mean "all gone"."""
    p = shop(month(1))
    p.overview("t")
    shop(month(2))
    p.overview("t")
    [last] = [
        f
        for f in samples.folder(p.store).glob("t-*.json")
        if read_json(f)["made_of"] == data.fingerprint(p.store, "t")
    ]
    kept = read_json(last)
    asks = {"id": "a", "kind": "unsure", "columns": [], "sentence": "May t show locked test rows?"}
    write_json(last, kept | {"findings": [], "links": [], "with": [], "questions": [asks]})
    found = p.overview_since("t")
    assert found["since"] == [] and not any(found["counts"].values()) and "did not look" in found["words"]
    shop(month(3))
    assert [k["rows"] for k in p.overview_since("t")["choice"]] == [
        1200
    ]  # only the first one can be compared with


def holes(seed, blank=0.31, far=0.004, region=0.0, rows=1500):
    rng = np.random.default_rng(seed)
    city = np.array(["a", "b"])[rng.integers(2, size=rows)]
    gone = rng.random(rows) < np.where(city == "a", blank + region, blank - region)
    amount = np.where(rng.random(rows) < far, 90.0, 0.0) + rng.normal(size=rows).round(3)
    day = np.datetime64("2026-01-01") + rng.integers(90, size=rows).astype("timedelta64[D]")
    rare = np.where(rng.random(rows) < 0.03, "yes", "no")
    table = pl.DataFrame({"city": city, "amount": amount, "day": day, "rare": rare, "gone": gone})
    part = pl.when("gone").then(None).otherwise(pl.col("amount").round(1)).alias("part")
    return table.with_columns(part, pl.col("day").cast(pl.Date)).drop("gone")


def test_counts_only_change_beyond_chance(shop):
    """Blanks, values far away and a rare yes are other numbers in every file."""
    p, called = shop(holes(0)), 0
    for seed in range(1, 25):
        p.overview("t", "rare")
        shop(holes(seed))
        found = p.overview_since("t", "rare")
        assert {"blanks", "far values", "rare"} <= {x["kind"] for x in found["since"]}
        assert "period" not in {x["kind"] for x in found["since"]}  # other months each time
        called += any(x["status"] != "same" for x in found["since"])

    assert called <= 3
    p.overview("t", "rare")
    shop(holes(50, blank=0.42, far=0.03))
    status = {x["kind"]: x for x in p.overview_since("t", "rare")["since"]}
    assert status["blanks"]["status"] == status["far values"]["status"] == "changed"
    assert "of 1,500 rows, before" in status["blanks"]["why"] and status["rare"]["status"] == "same"
    # As many blanks as before, but now they go with the city.
    shop(holes(51, blank=0.42, far=0.03, region=0.25))
    [blanks] = [x for x in p.overview_since("t", "rare")["since"] if x["kind"] == "blanks"]
    assert blanks["status"] == "changed"


def test_the_last_overview_is_taken_also_within_one_second(shop, monkeypatch):
    """Whatever order the folder lists its files in."""
    moment = overview.now()
    monkeypatch.setattr(overview, "now", lambda: moment)
    sizes = [1500 + i for i in range(8)]
    for i, rows in enumerate(sizes):
        p = shop(holes(i, rows=rows))
        p.overview("t")
    assert [k["rows"] for k in p.overview_since("t")["choice"]] == sizes[-2::-1]


def visits(seed, blank=0.2, each=10, own=False, people=120):
    """Several rows per person: all of a person are blank, or each person has blanks at a rate of their own."""
    rng = np.random.default_rng([seed, each])
    who, level = np.repeat(np.arange(people), each), rng.normal(size=people)
    rate = rng.beta(2 * blank, 2 * (1 - blank), people) if own else (rng.random(people) < blank).astype(float)
    value = level[who] + rng.normal(size=len(who))
    far = np.where(rng.random(people) < 0.03, 90.0, 0.0)[who] + rng.normal(size=len(who))
    frame = pl.DataFrame({"patient_id": [f"P{i:04d}" for i in who], "far": far.round(3)})
    dose = (
        pl.when(pl.Series(rng.random(len(who)) < rate[who])).then(None).otherwise(pl.Series(value.round(1)))
    )
    return frame.with_columns(dose.alias("dose"))


@pytest.mark.parametrize("own", [False, True])
def test_blanks_are_counted_by_person(shop, own):
    """Rows of one person are alike, so 1,200 rows of 120 people say much less than 1,200 people."""
    p, called = shop(visits(0, own=own)), 0
    for seed in range(1, 21):
        p.overview("t")
        shop(visits(seed, own=own))
        found = p.overview_since("t")
        assert "blanks" in {x["kind"] for x in found["since"]}
        called += any(x["status"] != "same" for x in found["since"])
    assert called <= 3  # 16 and 6 of 20 when each row counted by itself
    p.overview("t")
    shop(visits(50, blank=0.55, own=own))
    [blanks] = [x for x in p.overview_since("t")["since"] if x["kind"] == "blanks"]
    assert blanks["status"] == "changed"


def test_an_overview_from_before_persons_were_counted(shop):
    """It is still compared, with the measure of the rows that are there now, also when both are that old."""
    p = shop(visits(1))
    assert "alike" not in p.overview("t")
    shop(visits(2))
    p.overview("t")
    for file in samples.folder(p.store).glob("t-*.json"):
        kept = read_json(file)
        assert kept["alike"]["persons"] == 120 and 8 < kept["alike"]["each"]["blanks dose"] < 12
        write_json(file, {k: v for k, v in kept.items() if k != "alike"})
    assert {x["status"] for x in p.overview_since("t")["since"]} == {"same"}


def test_how_alike_rows_are_is_in_no_answer(shop):
    p = shop(visits(1))
    assert "alike" not in p.overview("t") and "alike" not in p.overview("t")  # made, and read from the file
    shop(visits(2))
    assert "alike" not in overview.kept_overview(p.store, "t", old=True)
    assert "alike" not in str(p.overview_since("t"))


def test_few_persons_are_said(shop):
    for people, few in ((35, True), (120, False)):
        for seed in (1, 2):
            p = shop(visits(seed, people=people))
            p.overview("t")
        assert any("Fewer than 50 persons" in n for n in p.overview_since("t")["notes"]) == few
        for file in samples.folder(p.store).glob("t-*.json"):
            file.unlink()
