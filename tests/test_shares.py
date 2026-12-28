"""Shares, links and their ranges: against R 4 and published examples, and on made-up data where the answer is known."""

import json
import math
import re

import numpy as np
import polars as pl
import pytest
import scipy.stats
from statsmodels.stats.oneway import anova_oneway
from test_stats import CARS, SLEEP, table

import lowcodeml as lc
from lowcodeml import PipelineError, shares, stats
from lowcodeml.project import ACTOR

MORE = CARS.with_columns(
    hp=pl.Series([110, 110, 93, 110, 175, 105, 245, 62, 95, 123, 123, 180, 180, 180, 205, 215, 230, 66, 52, 65, 97, 150, 150, 245, 175, 66, 91, 113, 264, 175, 335, 109]),
    qsec=pl.Series([16.46, 17.02, 18.61, 19.44, 17.02, 20.22, 15.84, 20, 22.9, 18.3, 18.9, 17.4, 17.6, 18, 17.98, 17.82, 17.42, 19.47, 18.52, 19.9, 20.01, 16.87, 17.3, 15.41, 17.05, 18.9, 16.7, 16.9, 14.5, 15.5, 14.6, 18.6]),
)  # fmt: skip


def cells(counts, first="job", second="says") -> pl.DataFrame:
    rows = [(f"r{i}", f"c{j}") for i, row in enumerate(counts) for j, n in enumerate(row) for _ in range(n)]
    return pl.DataFrame(rows, schema=[first, second], orient="row")


def answers(both: int, lost: int, gained: int, neither: int) -> pl.DataFrame:
    """The answers of the same people before and after."""
    kinds = [("yes", "yes")] * both + [("yes", "no")] * lost + [("no", "yes")] * gained
    kinds += [("no", "no")] * neither
    rows = [
        (i, when, said)
        for i, pair in enumerate(kinds)
        for when, said in zip(("before", "after"), pair, strict=True)
    ]
    return pl.DataFrame(rows, schema=["person", "when", "says"], orient="row")


# ---- the numbers


@pytest.mark.parametrize(
    "counts, low, high",  # Newcombe, Statistics in Medicine 17 (1998), 873-890, table II, method 5 (Mee)
    [((56, 70, 48, 80), 0.0533, 0.3377), ((9, 10, 3, 10), 0.1821, 0.8370), ((5, 56, 0, 29), -0.0313, 0.1926)],
)
def test_the_range_of_a_difference_is_the_published_one(counts, low, high):
    assert shares.difference(*counts, 0.05) == pytest.approx([low, high], abs=6e-5)


def test_the_range_for_the_same_people_is_the_published_one():
    # Tango, Statistics in Medicine 17 (1998), 891-908: 1 and 7 changed among 21
    assert shares.paired_difference(1, 7, 21, 0.05) == pytest.approx([-0.517, -0.026], abs=6e-4)


def test_the_range_never_contradicts_the_test():
    """All counts up to 100 people, against expected shares in steps of 0.01, in both directions. The range of Wilson
    and the exact p-value are taken from tables, so that all half a million cases take seconds."""
    z = scipy.stats.norm.isf(0.025)
    expected = np.arange(1, 100) / 100
    both = [0, 0]
    for n in range(1, 101):
        x = np.arange(n + 1)
        chance = scipy.stats.binom.pmf(x[:, None], n, expected)  # rows: count, columns: expected share
        order = np.sort(chance, 0)
        total = np.vstack([np.zeros(99), order.cumsum(0)])
        middle, reach = (x + z * z / 2) / (n + z * z), z / (n + z * z) * np.sqrt(x * (n - x) / n + z * z / 4)
        for j, share in enumerate(expected):
            p = np.minimum(1, total[np.searchsorted(order[:, j], chance[:, j] * (1 + 1e-7), "right"), j])
            clear = p < 0.05
            inside = (middle - reach <= share) & (share <= middle + reach)
            for i in np.flatnonzero(clear == inside):  # only here is anything changed
                low, high = shares.agree([middle[i] - reach[i], middle[i] + reach[i]], share, p[i], 0.05)
                assert (low <= share <= high) == (not clear[i])
                assert low - 1e-12 <= x[i] / n <= high + 1e-12
                both[int(clear[i])] += 1
    assert both[0] > 1000 and both[1] > 10  # the two directions both occur


def test_the_test_of_one_share_uses_that_rule():
    for n in (5, 37, 100):
        for x in range(0, n + 1, 3):
            for share in (0.05, 0.3, 0.5, 0.77):
                r = shares.one_share(x, n, share, 0.05)
                low, high = r["interval"]
                assert r["p"] == pytest.approx(scipy.stats.binomtest(x, n, share).pvalue)
                assert (low <= share <= high) == (r["p"] >= 0.05)


def test_mcnemar_and_its_range_never_disagree():
    for n in (8, 40, 70):
        for gained in range(n + 1):
            for lost in range(n + 1 - gained):
                r = shares.twice(gained, lost, n, 0.05)
                assert (r["interval"][0] <= 0 <= r["interval"][1]) == (r["p"] >= 0.05)


def test_ranges_of_strength_agree_with_their_test_and_hold_the_truth():
    rng = np.random.default_rng(3)
    # The true value of Cramer's V in a table of three by two with these chances
    chance = np.array([[0.2, 0.1], [0.15, 0.2], [0.1, 0.25]])
    even = np.outer(chance.sum(1), chance.sum(0))
    true = math.sqrt(((chance - even) ** 2 / even).sum())
    held = 0
    for _ in range(400):
        observed = rng.multinomial(200, chance.ravel()).reshape(3, 2)
        chi2, p, *_ = scipy.stats.chi2_contingency(observed, correction=False)
        low, high = shares.strength_range(chi2, observed, 0.05)
        assert (low == 0) == (p >= 0.05)
        assert low <= math.sqrt(chi2 / 200) <= high
        held += low <= true <= high
    assert 0.92 <= held / 400 <= 0.98


# ---- one share


def test_one_share_as_in_r(tmp_path):
    frame = pl.DataFrame({"says": ["yes"] * 7 + ["no"] * 13})
    p = table(tmp_path, frame)
    r = p.compare_shares("t", "says", expected=0.5)
    assert (r["label"], r["estimate"]) == ("yes", 0.35)
    assert r["p"] == pytest.approx(0.2631759644, abs=1e-9)  # binom.test(7, 20, 0.5)
    assert r["interval"] == pytest.approx([0.1811918, 0.5671457], abs=1e-6)  # prop.test, no correction
    assert "could be chance" in r["sentence"]
    plain = p.compare_shares("t", "says", label="no")
    assert plain["p"] is None and plain["estimate"] == 0.65
    assert "expected" not in plain["sentence"]


def test_mendels_peas(tmp_path):
    # R's own example of binom.test: 682 of 925 plants, against three quarters
    p = table(tmp_path, pl.DataFrame({"giant": [True] * 682 + [False] * 243}))
    r = p.compare_shares("t", "giant", expected=0.75)
    assert r["p"] == pytest.approx(0.3824915596, abs=1e-9)
    assert r["label"] in ("yes", "true")


def test_a_share_needs_a_clear_question(tmp_path):
    p = table(tmp_path, answers(5, 5, 5, 5).with_columns(kind=pl.Series(["a", "b", "c", "d"] * 10)))
    for options, said in [
        ({"moment": "when"}, "which column names the person"),
        ({"person": "person"}, "which column holds the moments"),
        ({"expected": 30}, "between 0 and 1"),
        ({"expected": 0.3, "person": "person", "moment": "when"}, "not both"),
        ({"label": "maybe"}, "No row has 'maybe'"),
    ]:
        with pytest.raises(PipelineError, match=said):
            p.compare_shares("t", "says", **options)
    with pytest.raises(PipelineError, match="several answers"):
        p.compare_shares("t", "kind")


# ---- the same people at two and more moments


def test_approval_ratings_as_in_r(tmp_path):
    # R's own example of mcnemar.test (Agresti, 1990): approval of the president's performance, 1,600 people twice
    r = table(tmp_path, answers(794, 150, 86, 570)).compare_shares(
        "t", "says", person="person", moment="when"
    )
    assert r["statistic"] == pytest.approx(17.3559322, abs=1e-6)
    assert r["p"] == pytest.approx(3.099293e-05, abs=1e-10)
    assert r["estimate"] == pytest.approx((86 - 150) / 1600)
    assert r["changes"] == {"gained": 86, "lost": 150, "same": 1364}
    assert [g["group"] for g in r["groups"]] == ["before", "after"]  # in time, not by the alphabet
    assert "less common at when = after" in r["sentence"]


def test_few_changed_answers_take_the_exact_test(tmp_path):
    r = table(tmp_path, answers(20, 7, 1, 12)).compare_shares("t", "says", person="person", moment="when")
    assert r["p"] == pytest.approx(scipy.stats.binomtest(1, 8).pvalue)
    assert "exact" in r["method"]
    assert not next(c for c in r["checks"] if c["check"] == "people who changed")["ok"]


def test_people_with_one_answer_are_left_out_and_counted(tmp_path):
    frame = answers(20, 7, 1, 12).with_columns(
        pl.when((pl.col("person") < 4) & (pl.col("when") == "after"))
        .then(None)
        .otherwise("says")
        .alias("says")
    )
    p = table(tmp_path, frame)
    r = p.compare_shares("t", "says", person="person", moment="when")
    assert (r["n"]["people"], r["n"]["without_partner"]) == (36, 4)
    assert "4 missed one" in next(c["detail"] for c in r["checks"] if c["check"] == "people")
    twice = pl.concat([frame, frame.head(1)])
    twice.write_parquet(tmp_path / "again.parquet")
    p.add(tmp_path / "again.parquet", "again")
    with pytest.raises(PipelineError, match="more than one row"):
        p.compare_shares("again", "says", person="person", moment="when")


def test_three_moments_take_cochrans_test(tmp_path):
    from statsmodels.stats.contingency_tables import cochrans_q

    rng = np.random.default_rng(5)
    yes = rng.random((60, 3)) < [0.3, 0.5, 0.75]
    frame = pl.DataFrame(
        [(i, 10 * j, "y" if yes[i, j] else "n") for i in range(60) for j in range(3)],
        schema=["who", "week", "well"],
        orient="row",
    )
    r = table(tmp_path, frame).compare_shares("t", "well", person="who", moment="week")
    q = cochrans_q(yes.astype(int))
    assert (r["statistic"], r["p"], r["df"]) == (pytest.approx(q.statistic), pytest.approx(q.pvalue), 2)
    assert [g["group"] for g in r["groups"]] == ["0", "10", "20"]
    assert len(r["pairs"]) == 3
    first = r["pairs"][0]
    gained, lost = int((yes[:, 1] & ~yes[:, 0]).sum()), int((yes[:, 0] & ~yes[:, 1]).sum())
    assert first["estimate"] == pytest.approx((gained - lost) / 60)
    assert first["p"] == pytest.approx(shares.twice(gained, lost, 60, 0.05, tests=3)["p"])


def test_no_effect_is_seldom_called_one():
    """Two thousand runs without an effect: the share of false alarms at 5%."""
    rng = np.random.default_rng(11)
    alarms = {}
    for people in (300, 1000):
        level = rng.random((2000, people, 1))  # people differ, moments do not
        yes = rng.random((2000, people, 2)) < level
        gained = (yes[:, :, 1] & ~yes[:, :, 0]).sum(1)
        lost = (yes[:, :, 0] & ~yes[:, :, 1]).sum(1)
        alarms[people] = np.mean(
            [
                shares.twice(int(g), int(m), people, 0.05)["p"] < 0.05
                for g, m in zip(gained, lost, strict=True)
            ]
        )
    assert all(0.04 <= a <= 0.06 for a in alarms.values()), alarms
    level = rng.random((2000, 200, 1))
    yes = (rng.random((2000, 200, 4)) < level).astype(int)
    of_person, of_moment = yes.sum(2), yes.sum(1)
    q = 3 * (4 * (of_moment**2).sum(1) - of_moment.sum(1) ** 2) / (of_person * (4 - of_person)).sum(1)
    assert 0.04 <= (scipy.stats.chi2.sf(q, 3) < 0.05).mean() <= 0.06


# ---- two labels


def test_few_rows_warn_and_the_exact_test_is_a_choice(tmp_path):
    tea = cells([[3, 1], [1, 3]])
    p = table(tmp_path, tea)
    usual = p.relate("t", "job", "says")
    assert usual["method"] == "Pearson chi-squared test"
    check = next(c for c in usual["checks"] if c["check"] == "expected counts")
    assert not check["ok"] and "exact test" in check["detail"]
    exact = p.relate("t", "job", "says", exact=True)
    assert exact["p"] == pytest.approx(0.4857142857, abs=1e-9)  # R's fisher.test
    odds = exact["effect"]
    assert 1 / odds["value"] == pytest.approx(6.408308867, rel=1e-4)  # the other way round
    assert [1 / v for v in reversed(odds["interval"])] == pytest.approx(
        [0.2117329, 621.9337505], rel=0.01
    )  # R stops its search early at the far end
    assert exact["interval"][0] <= 0 <= exact["interval"][1]


def test_an_empty_combination_still_gives_an_odds_ratio(tmp_path):
    r = table(tmp_path, cells([[0, 20], [6, 14]])).relate("t", "job", "says")
    assert all(math.isfinite(v) for v in [r["effect"]["value"], *r["effect"]["interval"]])
    assert "half a row" in next(c["detail"] for c in r["checks"] if c["check"] == "empty combination")


def test_job_satisfaction_as_in_r(tmp_path):
    # R's own example of fisher.test (Agresti, 2002): income and job satisfaction
    counts = [[1, 3, 10, 6], [2, 3, 10, 7], [1, 6, 14, 12], [0, 1, 9, 11]]
    p = table(tmp_path, cells(counts))
    assert p.relate("t", "job", "says")["statistic"] == pytest.approx(5.965514589, abs=1e-8)
    # The p-value from shuffled labels: its own error is 0.004 with 9,999 tables
    assert p.relate("t", "job", "says", exact=True)["p"] == pytest.approx(0.782684939, abs=0.015)


# ---- two numbers


def test_partial_correlation_as_in_r(tmp_path):
    found = table(tmp_path, MORE).relate("t", "mpg", "wt", factors=["hp", "qsec"])
    assert found["estimate"] == pytest.approx(-0.738220233, abs=1e-8)
    assert found["p"] == pytest.approx(3.21722153e-06, rel=1e-6)
    assert "held equal" in found["sentence"]
    assert any("may be missing" in c["detail"] for c in found["checks"])


def test_what_is_held_equal_has_limits(tmp_path):
    p = table(tmp_path, MORE.with_columns(twice=2 * pl.col("wt")))
    for options, said in [
        ({"factors": ["wt"]}, "same time"),
        ({"factors": ["hp"], "method": "kendall"}, "choose Pearson"),
        ({"factors": ["hp"], "method": "spearman"}, "links that are not there"),
        ({"factors": ["twice"]}, "nothing is left"),
    ]:
        with pytest.raises(PipelineError, match=said):
            p.relate("t", "mpg", "wt", **options)
    with pytest.raises(PipelineError, match="too few"):
        p.relate("t", "mpg", "wt", factors=["hp"], where="mpg > 26")


def test_a_link_through_a_third_column_goes_away(tmp_path):
    rng = np.random.default_rng(2)
    heat = rng.normal(size=400)
    frame = pl.DataFrame(
        {"ice": heat + rng.normal(size=400), "drownings": heat + rng.normal(size=400), "heat": heat}
    )
    p = table(tmp_path, frame)
    assert p.relate("t", "ice", "drownings")["p"] < 1e-6
    assert p.relate("t", "ice", "drownings", factors=["heat"])["p"] > 0.05


def test_the_picture_shows_the_same_part_of_a_large_table(tmp_path):
    rng = np.random.default_rng(2)
    frame = pl.DataFrame({"a": rng.normal(size=5000), "b": rng.normal(size=5000)})
    p = table(tmp_path, frame)
    one, two = (p.relate("t", "a", "b")["points"] for _ in range(2))
    assert one == two
    assert (len(one["x"]), one["of"]) == (stats.DRAWN_POINTS, 5000)


# ---- effect sizes


def test_every_effect_size_has_a_range(tmp_path):
    p = table(tmp_path, SLEEP)
    r = p.compare_groups("t", "extra", "group", pair="person")
    # t = -4.0621 with 10 pairs: MBESS and R's noncentral t give -2.118 to -0.415 for dz
    assert r["effect"]["interval"] == pytest.approx([-2.118, -0.415], abs=1e-3)


def test_small_groups_have_a_range_too():
    """SciPy's noncentral F gives no number for some of these."""
    rng = np.random.default_rng(0)
    for i in range(300):
        many = rng.integers(3, 6)
        groups = [
            rng.normal(0, rng.uniform(0.3, 3), rng.integers(3, 6)) if i % 2 else rng.lognormal(0, 1.5, 5)
            for _ in range(many)
        ]
        p = float(anova_oneway(groups, use_var="unequal").pvalue)
        low, high = shares.variation_range(groups, p, 0.05)
        assert 0 <= low <= high <= 1
        assert (low > 0) == (p < 0.05)


def test_three_groups_of_three(tmp_path):
    values = [2.4, 1.1, 0.9, -0.9, 0.24, 0.2, 2.97, -0.7, -0.84]
    p = table(tmp_path, pl.DataFrame({"g": list("AAABBBCCC"), "v": values}))
    assert len(p.compare_groups("t", "v", "g")["effect"]["interval"]) == 2


@pytest.mark.parametrize("counts", [[[1, 1, 3], [0, 0, 1], [1, 1, 0]], [[1, 0, 2], [2, 1, 0]]])
def test_the_exact_test_of_a_tiny_table(tmp_path, counts):
    found = table(tmp_path, cells(counts)).relate("t", "job", "says", exact=True)
    assert 0 < found["p"] <= 1


def test_the_exact_test_of_a_large_table():
    counts = np.full((3, 4), 20_000)
    counts[0, 0] += 1500
    assert shares.shuffled_tables(counts) == pytest.approx(1e-4)
    value, (low, high) = shares.exact_odds(np.array([[250_000, 250_000], [251_000, 249_000]]), 0.05)
    assert low < value < 1 and high == pytest.approx(0.99985, abs=1e-4)


def test_the_exact_odds_ratio_is_that_of_scipy():
    rng = np.random.default_rng(1)
    for _ in range(40):
        counts = rng.integers(1, 30, (2, 2))
        value, span = shares.exact_odds(counts, 0.05)
        found = scipy.stats.contingency.odds_ratio(counts)
        wide = found.confidence_interval(0.95)
        assert [value, *span] == pytest.approx([found.statistic, wide.low, wide.high], rel=1e-8)


def test_ranks_and_their_range_never_disagree(tmp_path):
    rng, p = np.random.default_rng(3), None
    for i in range(60):
        frame = pl.DataFrame({"a": rng.normal(size=10), "b": rng.normal(size=10)})
        frame = frame.with_columns(b=pl.col("b") + 0.9 * pl.col("a"))
        frame.write_parquet(tmp_path / f"t{i}.parquet")
        p = p or lc.create(tmp_path / "ranks")
        p.add(tmp_path / f"t{i}.parquet", f"t{i}")
        found = p.relate(f"t{i}", "a", "b", method=("spearman", "kendall")[i % 2])
        low, high = found["interval"]
        assert (low > 0 or high < 0) == (found["p"] < 0.05)


# ---- for an assistant


@pytest.fixture
def asking():
    who = ACTOR.set("an assistant")
    yield
    ACTOR.reset(who)


@pytest.mark.parametrize("wanted", ["yes", "no", None])
def test_an_assistant_gets_no_share_beside_a_few(tmp_path, asking, wanted):
    p = table(tmp_path, pl.DataFrame({"says": ["no"] * 196 + ["yes"] * 4}))
    with pytest.raises(PipelineError) as error:
        p.compare_shares("t", "says", label=wanted)
    assert error.value.code == "not_sent" or "has several answers" in str(error.value)
    assert "196" not in str(error.value)


def test_an_assistant_gets_no_change_of_a_few(tmp_path, asking):
    p = table(tmp_path, answers(30, 1, 12, 30))
    with pytest.raises(PipelineError, match="changes"):
        p.compare_shares("t", "says", person="person", moment="when")


def test_an_assistant_does_not_hear_how_few_missed_a_visit(tmp_path, asking):
    p = table(tmp_path, answers(30, 9, 12, 30)[1:])
    found = p.compare_shares("t", "says", person="person", moment="when")
    said = json.dumps([found[k] for k in ("sentence", "checks", "groups", "n", "scope", "method")])
    assert re.findall(r"(?<![\d.])(?:80|160|1 missed)(?![\d.])", said) == []
    assert "A few people missed one" in said and found["p"] > 0


def test_an_assistant_does_not_hear_how_few_have_no_partner(tmp_path, asking):
    p = table(tmp_path, pl.DataFrame({"who": [*range(20), *range(19)], "g": ["a"] * 20 + ["b"] * 19, "v": np.random.default_rng(0).normal(size=39)}))  # fmt: skip
    found = p.compare_groups("t", "v", "g", pair="who")
    said = " ".join(c["detail"] for c in found["checks"]) + found["sentence"]
    assert found["n"] == {} and "n" not in found["groups"][0] and "19" not in said


# ---- every way in


def test_the_code_of_every_new_test_runs(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    p = table(tmp_path, answers(20, 17, 11, 12))
    visits = [(i, w, "y" if (i * 7 + w) % 3 else "n") for i in range(30) for w in (1, 2, 3)]
    pl.DataFrame(visits, schema=["who", "week", "well"], orient="row").write_parquet(tmp_path / "v.parquet")
    MORE.write_parquet(tmp_path / "cars.parquet")
    for name in ("v", "cars"):
        p.add(tmp_path / f"{name}.parquet", name)
    for r in (
        p.compare_shares("t", "says", expected=0.5, where="when == 'before'"),
        p.compare_shares("t", "says", person="person", moment="when"),
        p.compare_shares("v", "well", person="who", moment="week"),
        p.relate("cars", "mpg", "wt", factors=["hp", "qsec"]),
        p.relate("cars", "mpg", "wt", method="spearman"),
        p.relate("t", "when", "says", exact=True, where="person < 26"),
    ):
        capsys.readouterr()
        exec(r["code"], {})
        assert f"{r['p']:.6g}"[:6] in capsys.readouterr().out, r["code"]


def test_the_log_repeats_a_test_of_shares(tmp_path):
    p = table(tmp_path, answers(20, 17, 11, 12))
    first = p.compare_shares("t", "says", person="person", moment="when")
    again = p.test_again(first["number"])
    assert (again["p"], again["number"]) == (first["p"], 2)


def test_an_older_test_done_again_says_what_changed(tmp_path):
    """Fisher's test used to be chosen by itself, and the setting that chooses it now did not exist."""
    p = table(tmp_path, cells([[8, 2], [3, 7]]))
    number = p.relate("t", "job", "says")["number"]
    path = p.store.path / "tests.jsonl"
    entry = json.loads(path.read_text("utf-8"))
    del entry["asked"]["settings"]["exact"]
    entry |= {"method": "Fisher's exact test", "p": 0.0697789}
    path.write_text(json.dumps(entry) + "\n", "utf-8")
    earlier = p.test_again(number)["earlier"]
    assert not earlier["same"]
    assert "It used another method: Fisher's exact test" in earlier["text"]


def test_a_choice_that_does_not_fit_is_refused(tmp_path):
    p = table(tmp_path, MORE.with_columns(label=pl.when(pl.col("mpg") > 20).then(pl.lit("a")).otherwise(pl.lit("b"))))  # fmt: skip
    with pytest.raises(PipelineError, match="for labels"):
        p.relate("t", "mpg", "wt", exact=True)
    with pytest.raises(PipelineError, match="needs two numbers"):
        p.relate("t", "label", "wt", factors=["hp"])


def test_shares_from_the_command_line(tmp_path, capsys):
    from lowcodeml.cli import main

    p = table(tmp_path, answers(20, 17, 11, 12))
    MORE.write_parquet(tmp_path / "cars.parquet")
    p.add(tmp_path / "cars.parquet", "cars")
    at = ["--project", str(p.store.path)]
    for given, said in [
        (["shares", "t", "says", "--person", "person", "--moment", "when"], "McNemar"),
        (["columns", "t", "when", "says", "--exact"], "Fisher"),
        (["columns", "cars", "mpg", "wt", "--equal", "hp,qsec"], "held equal"),
    ]:
        assert main(["test", *given, *at]) == 0
        assert said in capsys.readouterr().out
    assert isinstance(p, lc.Project)
