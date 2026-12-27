"""Weak spots: groups for which the answers of a run could be put right, told apart from groups that are only harder."""

import json

import numpy as np
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import store_files, weak
from lowcodeml.portable import ROW, PipelineError


class Rows(weak._Rows):
    """Answers with a known truth, without a run."""

    def __init__(self, spec, actual, said, columns, seed, cluster=None):
        self.spec, self.actual, self.count, self.table = spec, actual, len(actual), columns
        self.weight, self.cluster = columns.get("__weight"), cluster
        self.prepare(said, seed)

    def codes(self, name):
        return self.table[name]


def look(kind, rows, seed):
    """Which groups are said to be weak. Group b is one row in ten."""
    rng = np.random.default_rng(seed)
    x, small = rng.normal(size=rows), rng.random(rows) < 0.1
    columns = {f"other_{i}": (rng.integers(0, 5, rows), list("12345")) for i in range(8)}
    columns["g"] = (small.astype(int), ["a", "b"])
    uneven = np.exp(1.5 * rng.normal(size=rows)) if kind == "uneven" else None
    if kind == "uneven":
        columns["__weight"] = uneven / uneven.mean()
    if kind.startswith("number"):
        actual = np.where(small & (kind == "number_reversed"), -x, x)
        actual = actual + rng.normal(size=rows) * np.where(small & (kind == "number_harder"), 3, 1)
        if kind == "number_middle":  # aims for the middle, so it misses the average on purpose
            actual, x = x + np.exp(rng.normal(size=rows)), x + 1
        aim = {"objective": "absolute"} if kind == "number_middle" else {}
        found = Rows({"task": "regression", "model": "ridge", "params": aim}, actual, x, columns, seed)
    else:
        share = (
            np.where(small, 0.3, 0.05)
            if kind == "perfect"
            else np.full(rows, 0.05 if kind == "uneven" else 0.3)
        )
        usual = np.log(share / (1 - share))
        said = usual + x
        real = {"reversed": np.where(small, usual - x, said), "shift": said + small}.get(kind, said)
        actual = (rng.random(rows) < 1 / (1 + np.exp(-real))).astype(int)
        found = Rows({"task": "classification"}, actual, 1 / (1 + np.exp(-said)), columns, seed)
    worst, _ = weak._rank(found, [c for c in columns if c != "__weight"], 50, lambda *_: None)
    weak._judge(found, worst)
    return {f"{g['column']}={g['value']}" for g in worst if g["weak"]}


@pytest.mark.parametrize(
    ("kind", "rows", "times", "least", "wrong"),
    [
        ("perfect", 3000, 100, 0, 0.05),
        ("uneven", 3000, 200, 0, 0.05),
        ("reversed", 3000, 40, 0.9, 0.1),
        ("shift", 10_000, 30, 0.8, 0.1),
        ("number", 3000, 100, 0, 0.05),
        ("number_harder", 3000, 100, 0, 0.05),
        ("number_middle", 3000, 100, 0, 0.05),
        ("number_reversed", 3000, 30, 0.9, 0.1),
    ],
)
def test_weak_groups_are_found_and_harder_ones_not_blamed(kind, rows, times, least, wrong):
    said = [look(kind, rows, seed) for seed in range(times)]
    changed = kind in ("reversed", "shift", "number_reversed")
    assert np.mean(["g=b" in s for s in said]) >= least
    false = [bool(s - {"g=b", "g=a"}) if changed else bool(s) for s in said]
    assert np.mean(false) <= wrong


@pytest.fixture
def shop(tmp_path):
    rng = np.random.default_rng(1)
    rows = 3000
    region = rng.choice(["north", "south", "west"], rows, p=[0.45, 0.4, 0.15])
    x = rng.normal(size=rows)
    chance = 1 / (1 + np.exp(-(np.where(region == "west", -2, 2) * x)))
    pl.DataFrame(
        {"id": range(rows), "region": region, "x": x, "y": (rng.random(rows) < chance).astype(int)}
    ).write_csv(tmp_path / "shop.csv")
    p = lc.create(tmp_path / "p", task="classification")
    p.add(tmp_path / "shop.csv")
    p.roles("shop", y="target", id="id")
    p.split("shop")
    return p


def test_a_run_and_its_weak_spot(shop, monkeypatch):
    run = shop.train("logistic", features=["x"])  # it never saw the region
    read = store_files.read
    opened = []
    monkeypatch.setattr(
        store_files, "read", lambda path, *more: opened.append(path.stem) or read(path, *more)
    )
    found = shop.weak_spots(run)
    assert opened and "test" not in opened
    assert [f"{g['column']}={g['value']}" for g in found["weak"]] == ["region=west"]
    assert "a correction for this group would lower the error" in found["weak"][0]["sentence"]
    assert "id" not in found["columns"]
    opened.clear()
    assert shop.weak_spots(run) == found and not opened  # kept
    assert shop.weak_spots(run, smallest=80)["asked"]["smallest"] == 80
    kept = shop.summary(run)
    assert "region = west" in next(m["text"] for m in kept["more"] if m["key"] == "weak")


def test_no_weak_spot_in_words_and_too_few_rows(shop, tmp_path):
    run = shop.train("lightgbm", params={"n_estimators": 60})
    found = shop.weak_spots(run)
    assert not found["weak"] and found["sentence"] == "No group stands out from chance."
    assert "does not mean that there is none" in "\n".join(weak.lines(found))
    pl.read_csv(tmp_path / "shop.csv").head(300).write_csv(tmp_path / "few.csv")
    shop.add(tmp_path / "few.csv")
    shop.roles("few", y="target", id="id")
    shop.split("few")
    few = shop.weak_spots(shop.train("logistic"))
    assert "Too few rows" in few["sentence"] and not few["weak"]
    with pytest.raises(PipelineError, match="at least 10"):
        shop.weak_spots(run, smallest=2)


def test_whole_groups_stay_in_one_half(tmp_path):
    rng = np.random.default_rng(2)
    client = np.repeat(np.arange(300), 6)
    x = rng.normal(size=len(client))
    pl.DataFrame({"client": client, "x": x, "y": x + rng.normal(size=300)[client]}).write_csv(
        tmp_path / "t.csv"
    )
    p = lc.create(tmp_path / "p", task="regression")
    p.add(tmp_path / "t.csv")
    p.roles("t", y="target", client="group")
    p.split("t", "group")
    run = p.train("ridge", features=["x"])
    rows = weak._Rows(p.store, run, 42)
    table = store_files.read(rows.path)
    order = p.out_of_fold(run).select(ROW).join(table, on=ROW, how="left", maintain_order="left")
    halves = order.with_columns(half=pl.Series(rows.first)).group_by("client").agg(pl.col("half").n_unique())
    assert halves["half"].max() == 1
    assert not p.weak_spots(run)["weak"]


def test_every_door_tells_it(shop, capsys):
    from lowcodeml.cli import main

    run = shop.train("logistic", features=["x"])
    path = str(shop.store.path)
    for asked, words in (
        (["weak", "1"], "region = west"),
        (["slices", "1", "region"], "95% range"),
        (["errors", "1", "--rows", "3"], "x="),
    ):
        assert main([asked[0], "--project", path, *asked[1:]]) == 0
        assert words in capsys.readouterr().out
    from lowcodeml.report import finding_of

    for tool, more in (
        ("find_weak_spots", {}),
        ("score_by_group", {"column": "region"}),
        ("largest_errors", {"limit": 3}),
    ):
        kept = finding_of(shop.store, tool, {"run": run["id"], **more})
        assert kept["rows"] and kept["request"]["action"] == tool
        json.dumps(kept)
    with pytest.raises(PipelineError):
        finding_of(shop.store, "score_by_group", {"run": run["id"]})


def test_it_says_how_small_a_mistake_could_have_been_found():
    """More rows find smaller mistakes, and a mistake of that size is mostly found."""
    sizes = []
    for n in (2_000, 8_000):
        rng = np.random.default_rng(n)
        rows = object.__new__(weak._Rows)
        x = rng.normal(size=n)
        rows.spec, rows.count, rows.weight, rows.cluster, rows.kind = {}, n, None, None, "mean"
        rows.actual, rows.x = x + rng.normal(size=n), x
        rows.first = rng.random(n) < 0.5
        rows.error = rows.loss(rows.actual, rows.x)
        found = weak._findable(rows, [n // 10] * 3, 0.0, 1)
        assert found["rows"] == n // 10
        sizes.append(found["shift"])
    assert 0.2 < sizes[1] < sizes[0] < 1.2
    said = weak.findable_words({"findable": {"rows": 200, "shift": 0.8}})
    assert "(200 rows)" in said and "off by 0.8" in said and "A smaller one is found less often" in said
    assert "not even very large" in weak.findable_words({"findable": {"rows": 60, "shift": None}})


def test_rows_of_one_person_stay_in_one_half_without_a_group_split(tmp_path):
    rng = np.random.default_rng(4)
    who = np.repeat(np.arange(120), 5)
    pl.DataFrame(
        {"who": [f"p{i}" for i in who], "x": rng.normal(size=600), "y": rng.normal(size=600)}
    ).write_csv(tmp_path / "t.csv")
    p = lc.create(tmp_path / "t", task="regression")
    p.add(tmp_path / "t.csv")
    p.roles("t", who="id", y="target")
    p.split("t", "random")
    run = p.train("ridge")
    rows = weak._Rows(p.store, run, 0)
    assert rows.cluster is not None and len(np.unique(rows.cluster)) <= 120
    assert all(len(np.unique(rows.first[rows.cluster == c])) == 1 for c in np.unique(rows.cluster))
