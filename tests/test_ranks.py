"""The rank tests against published values, and the promise that a range and its p-value never disagree."""

import numpy as np
import polars as pl
import pytest
import scipy
from test_stats import PLANTS, SLEEP, table

import lowcodeml as lc
from lowcodeml import ranks
from lowcodeml.portable import PipelineError

ALPHA = 1 - 0.95


def agree(found: dict) -> bool:
    low, high = found["interval"]
    return (found["p"] < ALPHA) == (not low <= 0.5 <= high)


def test_plants_by_rank_match_r(tmp_path):
    r = table(tmp_path, PLANTS).compare_groups("t", "weight", "group", method="rank")
    assert (r["statistic"], r["p"], r["df"]) == (
        pytest.approx(7.988, abs=5e-4),
        pytest.approx(0.0184, abs=5e-5),
        2,
    )
    assert r["effect"]["value"] == pytest.approx(7.98823 / 29, abs=1e-5)
    pairs = {(p["first"], p["second"]): p for p in r["pairs"]}
    expected = {("ctrl", "trt1"): 0.593, ("ctrl", "trt2"): 0.134, ("trt1", "trt2"): 0.034}
    assert {k: round(p["p"], 3) for k, p in pairs.items()} == expected
    assert pairs["trt1", "trt2"]["interval"] == pytest.approx([0, 0.475], abs=5e-4)
    assert [low <= 0.5 <= high for low, high in (p["interval"] for p in pairs.values())] == [
        True,
        True,
        False,
    ]
    assert r["sentence"].startswith(
        "The groups differ (p = 0.0184). The clearest difference: a value from 'trt2' is larger than one from 'trt1' 84%"
    )
    assert {b["name"]: b["median"] for b in r["boxes"]}["ctrl"] == pytest.approx(5.155)
    assert any("whole distributions" in c["detail"] for c in r["checks"])


def test_the_range_of_a_small_table_keeps_to_its_p_value(tmp_path):
    a, b = [1, 2, 3, 6, 7, 8, 10, 14], [4, 5, 9, 11, 12, 13, 15, 16]
    frame = pl.DataFrame({"v": a + b, "g": ["a"] * 8 + ["b"] * 8})
    r = table(tmp_path, frame).compare_groups("t", "v", "g", method="rank")
    assert r["p"] == pytest.approx(0.0551, abs=5e-5)
    assert r["interval"] == pytest.approx([0, 0.5066], abs=5e-5)
    assert "includes no difference" in r["sentence"]


@pytest.mark.parametrize("digits", [6, 0])
def test_range_and_p_value_never_disagree(digits):
    rng = np.random.default_rng(1)
    for _ in range(2000):  # with both sets of digits: 4,000 studies with four groups
        groups = [
            np.round(rng.normal(rng.choice([0, 1.5]), 1, rng.integers(4, 21)), digits) for _ in range(4)
        ]
        i, j = rng.choice(4, 2, replace=False)
        found = ranks.pair(groups[i], groups[j], ALPHA, tests=6)
        assert found["interval"] is None or agree(found)


@pytest.mark.parametrize("tests", [1, 3])
def test_shuffled_range_and_p_value_never_disagree(tests):
    rng = np.random.default_rng(2)
    for k in range(150):
        a, b = (np.round(rng.normal(m, 1, rng.integers(3, 9)), k % 3) for m in (0, 1.3))
        found = ranks.pair(a, b, ALPHA, tests=tests, shuffle=True)
        assert found["interval"] is None or agree(found)


def test_shuffling_gives_the_p_value_of_scipy():
    rng = np.random.default_rng(3)
    a, b, c = rng.normal(0, 1, 6), rng.normal(1.2, 2, 7), rng.normal(0.5, 1, 6)

    def away(x, y, axis):
        return np.abs(scipy.stats.brunnermunzel(x, y, axis=axis).statistic)

    # 1,716 ways to divide the rows, so both go through all of them.
    theirs = scipy.stats.permutation_test(
        (a, b), away, alternative="greater", vectorized=True, n_resamples=9999
    )
    assert ranks.pair(a, b, ALPHA, shuffle=True)["p"] == pytest.approx(theirs.pvalue)
    h = scipy.stats.permutation_test(
        (a, b, c), lambda *x, axis: scipy.stats.kruskal(*x, axis=axis).statistic,
        alternative="greater", vectorized=True, n_resamples=9999, random_state=0,
    )  # fmt: skip
    assert ranks.several([a, b, c], shuffle=True)["p"] == pytest.approx(h.pvalue, abs=0.02)


def test_shuffling_is_fairer_in_small_groups():
    rng = np.random.default_rng(4)
    alarms = {True: 0, False: 0}
    for _ in range(600):  # no difference at all, so 5 in 100 is right
        a, b = rng.normal(size=5), rng.normal(size=5)
        for shuffle in alarms:
            p = ranks.pair(a, b, ALPHA, shuffle=shuffle)["p"]
            alarms[shuffle] += p is None or p < ALPHA
    assert alarms[True] / 600 < 0.065 < alarms[False] / 600


def test_groups_that_do_not_overlap(tmp_path):
    frame = pl.DataFrame({"v": range(18), "g": ["a"] * 6 + ["b"] * 6 + ["c"] * 6})
    p = table(tmp_path, frame)
    r = p.compare_groups("t", "v", "g", method="rank")
    assert all(pair["p"] is None and pair["interval"] is None for pair in r["pairs"])
    assert "every value from 'c' is larger than every one from 'a'" in r["sentence"]
    shuffled = p.compare_groups("t", "v", "g", groups=["a", "b"], method="rank", permutation=True)
    assert shuffled["p"] == pytest.approx(2 / 924)  # two of the 924 ways to divide the rows
    assert shuffled["interval"] is None
    assert [e["variables"].get("permutation") for e in p.test_log()] == [None, True]


def test_groups_of_one_and_the_same_value():
    same = np.ones(5)
    assert ranks.pair(same, same, ALPHA) | {"df": None} == {
        "estimate": 0.5, "statistic": 0.0, "df": None, "apart": False, "p": 1.0, "interval": None
    }  # fmt: skip
    assert ranks.several([same, same, same])["p"] == 1


def test_typical_difference_within_pairs_matches_r(tmp_path):
    # wilcox.test(extra ~ group, sleep, paired = TRUE, conf.int = TRUE), which leaves out the pair without a change
    r = table(tmp_path, SLEEP).compare_groups("t", "extra", "group", pair="person", method="rank")
    assert r["p"] == pytest.approx(0.009091, abs=5e-7)
    assert r["interval"] == pytest.approx([-2.949921, -1.050018], abs=1e-3)
    assert r["estimate"] == pytest.approx(-1.400031, abs=1e-3)
    assert "typically 1.4 lower" in r["sentence"]
    # The example of R's own help page (depression scores before and after).
    before = [1.83, 0.50, 1.62, 2.48, 1.68, 1.88, 1.55, 3.06, 1.30]
    after = [0.878, 0.647, 0.598, 2.05, 1.06, 1.29, 1.06, 3.14, 1.29]
    found = ranks.within_pairs(np.array(before) - np.array(after), ALPHA)
    assert (found["statistic"], found["p"]) == (5, pytest.approx(0.0390625))
    assert found["interval"] == pytest.approx([0.010, 0.786])


def test_many_pairs_give_only_the_middle_difference():
    values = np.random.default_rng(5).normal(1, 1, ranks.MOST_PAIRS + 1)
    found = ranks.within_pairs(values, ALPHA)
    assert (found["interval"], found["typical"]) == (None, False)
    assert found["estimate"] == pytest.approx(np.median(values))
    assert ranks.within_pairs(np.zeros(5), ALPHA)["p"] == 1


def test_rows_of_one_person_count_once(tmp_path):
    rng = np.random.default_rng(6)
    person = np.repeat(np.arange(30), 4)
    score = rng.normal(size=30)[person] + rng.normal(0, 0.1, 120)
    frame = pl.DataFrame({"person": person, "arm": np.where(person % 3 == 0, "a", "b"), "score": score})
    p = table(tmp_path, frame)
    p.roles("t", person="group")
    r = p.compare_groups("t", "score", "arm", method="rank")
    assert r["p"] is None and r["interval"] is None and r["choose_one_row"] == "person"
    assert "120 rows belong to only 30 different values of person" in r["sentence"]
    first = p.compare_groups("t", "score", "arm", method="rank", one_row="first")
    assert first["n"]["used"] == 30 and first["p"] is not None
    by_hand = frame.unique("person", keep="first", maintain_order=True)
    a, b = (by_hand.filter(arm=g)["score"].to_numpy() for g in "ab")
    assert first["p"] == pytest.approx(scipy.stats.brunnermunzel(a, b).pvalue)
    assert not [c for c in first["checks"] if c["check"] == "independence"]
    with pytest.raises(PipelineError, match="first, last or average"):
        p.compare_groups("t", "score", "arm", method="rank", one_row="middle")


def test_what_shuffling_is_not_for(tmp_path):
    p = table(tmp_path, SLEEP)
    for options in ({"method": "rank", "pair": "person"}, {"control": "1"}):
        with pytest.raises(PipelineError, match="Shuffling does not go with"):
            p.compare_groups("t", "extra", "group", permutation=True, **options)
    # Averages can be shuffled too. The usual tests of these rows give 0.079, and 0.0028 for pairs.
    for options, p_value in (({}, 0.079), ({"pair": "person"}, 0.0028)):
        r = p.compare_groups("t", "extra", "group", permutation=True, **options)
        assert ("turned round" if options else "huffled") in r["method"] and r["p"] == pytest.approx(
            p_value, abs=0.01
        )
    large = pl.DataFrame({"v": np.arange(6000.0) % 77, "g": ["a", "b"] * 3000})
    q = lc.create(tmp_path / "large")
    large.write_parquet(tmp_path / "large.parquet")
    q.add(tmp_path / "large.parquet")
    with pytest.raises(PipelineError, match="too many rows"):
        q.compare_groups("large", "v", "g", method="rank", permutation=True)
