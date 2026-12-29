"""Regressions for counts, ordered steps, far rows and rows in groups, and trends from step to step.

The figures come from R 4 (glm with sandwich's HC3, MASS::glm.nb, rlm and polr, geepack, prop.trend.test, cor.test) on the
data sets quine, housing and stackloss of R, and ohio of geepack."""

import contextlib
import io
import json
import tracemalloc

import numpy as np
import polars as pl
import pytest
import scipy.stats
from test_stats import table

from lowcodeml import PipelineError, counted, families, trends
from lowcodeml.project import ACTOR

# Eth, Sex, Age, Lrn, then the days that each child was away
AWAY = """
AMF0SL:2,11,14 AMF0AL:5,5,13,20,22 AMF1SL:6,6,15 AMF1AL:7,14 AMF2SL:6,32,53,57 AMF2AL:14,16,16,17,40,43,46
AMF3AL:8,23,23,28,34,36,38 AFF0SL:3 AFF0AL:5,11,24,45 AFF1SL:5,6,6,9,13,23,25,32,53,54 AFF1AL:5,5,11,17,19
AFF2SL:8,13,14,20,47,48,60,81 AFF2AL:2 AFF3AL:0,2,3,5,10,14,21,36,40 NMF0SL:6,17,67 NMF0AL:0,0,2,7,11,12
NMF1SL:0,0,5,5,5,11,17 NMF1AL:3,4 NMF2SL:22,30,36 NMF2AL:8,0,1,5,7,16,27 NMF3AL:0,30,10,14,27,41,69
NFF0SL:25 NFF0AL:10,11,20,33 NFF1SL:5,7,0,1,5,5,5,5,7,11,15 NFF1AL:5,14,6,6,7,28 NFF2SL:0,5,14,2,2,3,8,10,12
NFF2AL:1 NFF3AL:1,9,22,3,3,5,15,18,22,37
"""
# influence, type of house, contact, then how many are little, medium and highly satisfied
HOMES = """
LToL:21,21,28 MToL:34,22,36 HToL:10,11,36 LApL:61,23,17 MApL:43,35,40 HApL:26,18,54 LAtL:13,9,10 MAtL:8,8,12
HAtL:6,7,9 LTeL:18,6,7 MTeL:15,13,13 HTeL:7,5,11 LToH:14,19,37 MToH:17,23,40 HToH:3,5,23 LApH:78,46,43
MApH:48,45,86 HApH:15,25,62 LAtH:20,23,20 MAtH:10,22,24 HAtH:7,10,21 LTeH:57,23,13 MTeH:31,21,13 HTeH:5,6,13
"""
# whether the mother smokes, wheezing at the ages 7 to 10, then the number of children
WHEEZE = """
00000:237 00001:10 00010:15 00011:4 00100:16 00101:2 00110:7 00111:3 01000:24 01001:3 01010:3 01011:2
01100:6 01101:2 01110:5 01111:11 10000:118 10001:6 10010:8 10011:2 10100:11 10101:1 10110:6 10111:4 11000:7
11001:3 11010:3 11011:1 11100:4 11101:2 11110:4 11111:7
"""
# air flow, water temperature, acid, and what is lost
PLANT = [
    (80, 27, 89, 42),
    (80, 27, 88, 37),
    (75, 25, 90, 37),
    (62, 24, 87, 28),
    (62, 22, 87, 18),
    (62, 23, 87, 18),
    (62, 24, 93, 19),
    (62, 24, 93, 20),
    (58, 23, 87, 15),
    (58, 18, 80, 14),
    (58, 18, 89, 14),
    (58, 17, 88, 13),
    (58, 18, 82, 11),
    (58, 19, 93, 12),
    (50, 18, 89, 8),
    (50, 18, 86, 7),
    (50, 19, 72, 8),
    (50, 19, 79, 8),
    (50, 20, 80, 9),
    (56, 20, 82, 15),
    (70, 20, 91, 15),
]


def away() -> pl.DataFrame:
    rows = []
    for one in AWAY.split():
        who, days = one.split(":")
        rows += [(who[0], who[1], who[2:4], int(d)) for d in days.split(",")]
    return pl.DataFrame(rows, schema=["eth", "sex", "age", "days"], orient="row")


def homes() -> pl.DataFrame:
    types = {"To": "Tower", "Ap": "Apartment", "At": "Atrium", "Te": "Terrace"}
    levels, rows = {"L": "Low", "M": "Medium", "H": "High"}, []
    for one in HOMES.split():
        who, counts = one.split(":")
        for said, n in zip(("Low", "Medium", "High"), counts.split(","), strict=True):
            rows += [(levels[who[0]], types[who[1:3]], levels[who[3]], said)] * int(n)
    return pl.DataFrame(rows, schema=["influence", "type", "contact", "satisfied"], orient="row")


def wheeze() -> pl.DataFrame:
    rows, child = [], 0
    for one in WHEEZE.split():
        who, n = one.split(":")
        for _ in range(int(n)):
            rows += [(child, age, int(who[0]), int(who[3 + age])) for age in range(-2, 2)]
            child += 1
    return pl.DataFrame(rows, schema=["child", "age", "smokes", "wheezes"], orient="row")


# The labels that R compares with.
ALPHABET = {"eth": "A", "sex": "F", "age": "F0"}
FACTORS = list(ALPHABET)


def told(found: dict, key: str) -> dict:
    return {t["term"]: t[key] for t in found["terms"]}


def wanted(names: str, *values: float):
    return pytest.approx(dict(zip(names.split(", "), values, strict=True)), abs=1e-3)


def check(found: dict, name: str) -> dict:
    return next(c for c in found["checks"] if c["check"] == name)


# ---- counts

TERMS = "(intercept), eth = N, sex = M, age = F1, age = F2, age = F3"


def test_counts_as_in_r(tmp_path):
    p = table(tmp_path, away())
    found = p.regression("t", "days", FACTORS, model="poisson", references=ALPHABET, averages="age")
    assert told(found, "estimate") == wanted(
        TERMS, 2.871238, -0.531747, 0.105739, -0.226203, 0.349013, 0.296852
    )
    assert told(found, "se") == wanted(TERMS, 0.23801, 0.16259, 0.16035, 0.25785, 0.24855, 0.26071)
    row = found["terms"][1]
    assert row["rate_ratio"] == pytest.approx(np.exp(row["estimate"]))
    assert (row["p"] < 0.05) == (row["rate_interval"][1] < 1)
    assert found["spread"] == pytest.approx(13.88966, abs=1e-3)
    assert "negative binomial" in check(found, "spread")["detail"] and not check(found, "spread")["ok"]
    middle = {a["group"]: a["estimate"] for a in found["averages"]}
    assert middle["F1"] / middle["F0"] == pytest.approx(np.exp(-0.226203), abs=1e-3)
    assert {"rate_ratio"} <= set(found["pairs"][0]) and "odds_ratio" not in found["pairs"][0]

    wide = p.regression("t", "days", FACTORS, model="negative_binomial", references=ALPHABET)
    assert told(wide, "estimate") == wanted(
        TERMS, 3.007897, -0.567042, 0.063571, -0.365846, 0.179509, 0.252733
    )
    assert told(wide, "se") == wanted(TERMS, 0.219335, 0.154598, 0.159633, 0.233136, 0.231723, 0.242741)
    assert 1 / wide["extra_spread"] == pytest.approx(1.2507, abs=1e-3) and check(wide, "spread")["ok"]


def test_counts_out_of_something(tmp_path):
    rng = np.random.default_rng(5)
    days, arm = rng.integers(10, 300, 4000), np.repeat(["new", "old"], 2000)
    falls = rng.poisson(days / 50 * np.where(arm == "old", 2.0, 1.0))
    p = table(tmp_path, pl.DataFrame({"arm": arm, "days": days, "falls": falls}))
    found = p.regression("t", "falls", ["arm"], model="poisson", exposure="days", references={"arm": "new"})
    low, high = found["terms"][1]["rate_interval"]
    assert low < 2 < high < 2.15 and np.exp(found["terms"][0]["estimate"]) == pytest.approx(1 / 50, rel=0.03)
    pl.DataFrame({"arm": arm, "days": days - 10, "falls": falls}).write_parquet(tmp_path / "none.parquet")
    p.add(tmp_path / "none.parquet", "none")
    with pytest.raises(PipelineError, match="0 or less in some rows"):
        p.regression("none", "falls", ["arm"], model="poisson", exposure="days")


@pytest.mark.parametrize("seed", [1])
def test_false_alarms_of_counts_with_a_wide_spread(seed):
    rng, wrong = np.random.default_rng(seed), 0
    for _ in range(2000):
        side = np.arange(60) % 2
        y = rng.poisson(rng.gamma(1.0, 3.0, 60)).astype(float)
        fit = families.poisson(y, np.column_stack([np.ones(60), side]))
        wrong += fit.pvalues[1] < 0.05
    assert 0.035 < wrong / 2000 < 0.06


# ---- ordered steps


def test_ordered_steps_as_in_r(tmp_path):
    p = table(tmp_path, homes())
    order = ["Low", "Medium", "High"]
    base = {"influence": "Low", "type": "Tower", "contact": "Low"}
    asked = {"model": "ordered", "order": order, "references": base}
    found = p.regression("t", "satisfied", ["influence", "type", "contact"], **asked)
    estimate, se = told(found, "estimate"), told(found, "se")
    names = "influence = Medium, influence = High, type = Apartment, type = Atrium, type = Terrace, contact = High"
    assert estimate == wanted(names, 0.566394, 1.288819, -0.572350, -0.366187, -1.091015, 0.360284)
    assert se == wanted(names, 0.10465, 0.12716, 0.11924, 0.15517, 0.15149, 0.09554)
    assert found["terms"][0]["odds_ratio"] > 1 and found["steps"] == order
    assert "Low, Medium, High" in check(found, "order of the steps")["detail"]


def test_one_effect_that_does_not_fit_all_steps(tmp_path):
    rng = np.random.default_rng(2)
    x = rng.normal(size=3000)
    hidden = rng.logistic(size=3000)
    y = np.where(hidden > np.maximum(1 + x, -1), "c", np.where(hidden > -1, "b", "a"))
    p = table(tmp_path, pl.DataFrame({"x": x, "grade": y}))
    found = p.regression("t", "grade", ["x"], model="ordered", order=["a", "b", "c"])
    assert not check(found, "one effect for all steps")["ok"] and found["one_effect_p"] < 0.001
    first, second = (one["odds_ratios"][0] for one in found["by_step"])
    assert second < 0.7 < first


def test_words_without_an_order_are_refused(tmp_path):
    p = table(tmp_path, homes())
    for ask in (
        lambda: p.regression("t", "satisfied", ["contact"], model="ordered"),
        lambda: p.compare_steps("t", "contact", "satisfied"),
    ):
        with pytest.raises(PipelineError, match="the lowest first") as error:
            ask()
        assert error.value.code == "no_order"
    with pytest.raises(PipelineError, match="not in the order that you gave"):
        p.compare_steps("t", "contact", "satisfied", order=["Low", "High"])


# ---- far rows


def test_far_rows_as_in_r(tmp_path):
    p = table(tmp_path, pl.DataFrame(PLANT, schema=["air", "water", "acid", "loss"], orient="row"))
    found = p.regression("t", "loss", ["air", "water", "acid"], model="huber")
    names = "(intercept), air, water, acid"
    assert told(found, "estimate") == wanted(names, -41.026485, 0.829386, 0.926059, -0.127846)
    usual = {t["term"]: t["usual"]["estimate"] for t in found["terms"]}
    assert usual == wanted(names, -39.919674, 0.715640, 1.295286, -0.152123)
    assert found["least_rows"][0]["value"] == 15 and found["least_rows"][0]["weight"] == pytest.approx(
        0.368, abs=1e-3
    )


def test_single_rows_are_for_the_page_only(tmp_path):
    rng = np.random.default_rng(1)
    pay = rng.normal(50, 5, 200)
    pay[3] = 5000
    frame = pl.DataFrame({"id": np.arange(200) + 7000, "age": rng.normal(40, 9, 200), "pay": pay})
    p = table(tmp_path, frame)
    p.roles("t", id="id")
    found = p.regression("t", "pay", ["age"], model="huber")
    assert found["least_rows"][0]["id"] == "7003"
    from lowcodeml import report

    kept = report.finding_of(
        p.store, "regression", {"table": "t", "outcome": "pay", "factors": ["age"], "model": "huber"}
    )
    assert "7003" not in json.dumps(kept) and "least_rows" not in json.dumps(kept)
    who = ACTOR.set("an assistant")
    try:
        assert "least_rows" not in p.regression("t", "pay", ["age"], model="huber")
    finally:
        ACTOR.reset(who)


# ---- rows in groups


def test_rows_in_groups_as_in_r(tmp_path):
    p = table(tmp_path, wheeze())
    found = p.regression("t", "wheezes", ["age", "smokes"], cluster="child", alike=True)
    names = "(intercept), age, smokes"
    assert told(found, "estimate") == wanted(names, -1.880425, -0.113385, 0.265076)
    assert told(found, "se") == wanted(names, 0.113893, 0.043855, 0.177747)
    assert found["alike"] == pytest.approx(0.3543, abs=2e-3) and found["clusters"] == 537
    with pytest.raises(PipelineError, match="needs 20 or more"):
        p.regression("t", "wheezes", ["age"], cluster="child", alike=True, where="child > 522")
    few = p.regression("t", "age", ["wheezes"], cluster="child", alike=True, where="child > 500")
    assert "corrected for few groups" in few["method"]


def test_false_alarms_of_few_groups():
    rng, wrong = np.random.default_rng(3), 0
    groups = np.repeat(np.arange(24), 5)
    x = np.column_stack([np.ones(120), groups % 2])
    for _ in range(1000):
        y = np.repeat(rng.normal(size=24), 5) + rng.normal(size=120)
        wrong += families.together(y, x, groups, "number").pvalues[1] < 0.05
    assert 0.03 < wrong / 1000 < 0.065


# ---- what does not go together


@pytest.mark.parametrize(
    ("options", "said"),
    [
        ({"model": "gamma"}, "model must be one of"),
        ({"exposure": "days"}, "belongs to a regression for counts"),
        ({"alike": True}, "Say which rows are alike"),
        ({"model": "huber", "cluster": "eth"}, "use the usual regression"),
        ({"model": "ordered", "averages": "sex"}, "Steps have no average"),
        ({"order": ["a"]}, "An order of steps"),
    ],
)
def test_what_does_not_go_together(tmp_path, options, said):
    with pytest.raises(PipelineError, match=said):
        table(tmp_path, away()).regression("t", "days", ["sex", "age"], **options)


def test_a_group_without_any_count_is_named(tmp_path):
    frame = away().with_columns(days=pl.when(pl.col("age") == "F0").then(0).otherwise("days"))
    p = table(tmp_path, frame)
    with pytest.raises(PipelineError, match="with age = F0 every days is 0"):
        p.regression("t", "days", ["age"], model="poisson")
    frame.with_columns(half=pl.col("days") + 0.5).write_parquet(tmp_path / "u.parquet")
    p.add(tmp_path / "u.parquet", "u")
    with pytest.raises(PipelineError, match="not a count"):
        p.regression("u", "half", ["age"], model="poisson")


def test_a_line_below_zero_leads_to_the_counts(tmp_path):
    x = np.arange(200) / 20
    y = np.random.default_rng(0).poisson(np.exp(x / 3 - 1.5))
    p = table(tmp_path, pl.DataFrame({"x": x, "calls": y}))
    assert "looks like a count" in check(p.regression("t", "calls", ["x"]), "a count")["detail"]


# ---- from step to step

SMOKERS = [("Smoker", s, n) for s, n in enumerate((83, 90, 129, 70))] + [
    ("Other", s, n) for s, n in enumerate((3, 3, 7, 12))
]


def test_a_share_from_step_to_step_as_in_r(tmp_path):
    frame = pl.DataFrame(
        [(a, s) for a, s, n in SMOKERS for _ in range(n)], schema=["is", "hospital"], orient="row"
    )
    p = table(tmp_path, frame)
    found = p.compare_steps("t", "is", "hospital", label="Smoker")
    assert found["statistic"] ** 2 == pytest.approx(8.2249, abs=1e-3)
    assert found["p"] == pytest.approx(0.004132, abs=1e-5)
    assert found["estimate"] < 0 and found["interval"][1] < 0 and "falls with hospital" in found["sentence"]
    spaced = frame.with_columns(hospital=pl.col("hospital").replace_strict([0, 1, 2, 3], [0, 1, 2, 5]))
    spaced.write_parquet(tmp_path / "far.parquet")
    p.add(tmp_path / "far.parquet", "far")
    assert p.compare_steps("far", "is", "hospital", label="Smoker")["p"] == pytest.approx(0.0007051, abs=1e-6)


def test_a_number_from_step_to_step_as_in_r(tmp_path):
    values = [40, 35, 38, 43, 44, 41, 38, 40, 47, 44, 40, 42, 48, 40, 45, 43, 46, 44]
    grade = np.repeat(["low", "mid", "high"], 6)
    p = table(tmp_path, pl.DataFrame({"v": values, "grade": grade}))
    found = p.compare_steps("t", "v", "grade", order=["low", "mid", "high"])
    assert found["p"] == pytest.approx(0.04142079, abs=1e-6)
    assert (
        [g["group"] for g in found["groups"]] == ["low", "mid", "high"] == [b["name"] for b in found["boxes"]]
    )
    assert found["interval"][0] > 0.5 and "rises with grade" in found["sentence"]


def test_steps_that_go_up_and_down_are_no_trend(tmp_path):
    rng = np.random.default_rng(4)
    dose = np.repeat([0, 1, 2], 100)
    v = rng.normal(size=300) + np.where(dose == 1, 2, 0)
    well = rng.random(300) < np.where(dose == 1, 0.8, 0.3)
    p = table(tmp_path, pl.DataFrame({"dose": dose, "v": v, "well": well}))
    assert "not in one direction" in check(p.compare_steps("t", "v", "dose"), "one direction")["detail"]
    assert not check(p.compare_steps("t", "well", "dose"), "a straight line")["ok"]


def test_trends_in_small_groups_agree_with_their_ranges():
    rng = np.random.default_rng(3)
    for _ in range(300):
        k = rng.integers(3, 6)
        step = np.repeat(range(k), rng.integers(1, 9, k))
        v = rng.normal(size=len(step)).round(rng.integers(0, 3)) + step * rng.choice([0, 1])
        yes = rng.random(len(step)) < 0.4
        if np.ptp(v) > 0:
            found = trends.of_ranks(v, step)
            known = scipy.stats.kendalltau(step, v, method="asymptotic")
            assert (found["p"], found["tau"]) == pytest.approx((known.pvalue, known.statistic))
            low, high = found["interval"]
            assert 0 <= low <= high <= 1 and (found["p"] < 0.05) == (low > 0.5 or high < 0.5)
        if 0 < yes.sum() < len(yes):
            found = trends.of_shares(yes, step, range(k))
            low, high = found["interval"]
            assert -1 <= low <= high <= 1 and (found["p"] < 0.05) == (low > 0 or high < 0)


def test_false_alarms_from_step_to_step():
    rng, step, wrong = np.random.default_rng(6), np.repeat(range(4), 25), np.zeros(2)
    for _ in range(2000):
        wrong += trends.of_ranks(rng.normal(size=100), step)["p"] < 0.05, trends.of_shares(rng.random(100) < 0.3, step, range(4))["p"] < 0.05  # fmt: skip
    assert ((wrong / 2000 > 0.04) & (wrong / 2000 < 0.062)).all()


def test_an_assistant_hears_of_no_step_with_a_few_people(tmp_path):
    rng = np.random.default_rng(8)
    dose = np.r_[np.repeat(range(5), 60), [5, 5]]
    frame = pl.DataFrame(
        {"dose": dose, "well": np.r_[rng.random(300) < 0.5, [True, True]], "v": rng.normal(size=302)}
    )
    p = table(tmp_path, frame.with_columns(rare=np.r_[[True] * 3, [False] * 299]))
    who = ACTOR.set("an assistant")
    try:
        for outcome in ("v", "well"):  # another step goes too, or the total would tell of the small one
            steps = p.compare_steps("t", outcome, "dose")["steps"]
            assert "5" not in steps and len(steps) == 4
        for ask in (
            lambda: p.compare_steps("t", "rare", "dose"),
            lambda: p.regression("t", "dose", ["v"], model="ordered"),
        ):
            with pytest.raises(PipelineError):
                ask()
    finally:
        ACTOR.reset(who)


# ---- every way in


def test_the_code_of_every_kind_runs(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    p = table(tmp_path, away().with_columns(watched=pl.Series(np.arange(146) % 9 + 1)))
    for name, frame in (("homes", homes()), ("wheeze", wheeze().filter(pl.col("child") % 4 == 0))):
        frame.write_parquet(tmp_path / f"{name}.parquet")
        p.add(tmp_path / f"{name}.parquet", name)
    steps = {"model": "ordered", "order": ["Low", "Medium", "High"]}
    for found in (
        p.regression("t", "days", FACTORS, model="poisson", exposure="watched", averages="age"),
        p.regression("t", "days", FACTORS, model="poisson", cluster="watched"),
        p.regression("t", "days", FACTORS, model="negative_binomial", exposure="watched"),
        p.regression("t", "days", FACTORS, model="huber"),
        p.regression("homes", "satisfied", ["influence", "type"], **steps),
        p.regression("homes", "satisfied", ["influence"], cluster="type", **steps),
        p.regression("wheeze", "wheezes", ["age", "smokes"], cluster="child", alike=True),
        p.regression("wheeze", "age", ["wheezes"], cluster="child", alike=True),
        p.compare_steps("homes", "contact", "satisfied", order=steps["order"]),
        p.compare_steps("t", "days", "age", order=["F0", "F1", "F2", "F3"]),
    ):
        room, out = {}, io.StringIO()
        with contextlib.redirect_stdout(out):
            exec(found["code"], room)
        if "terms" in found:
            assert sorted(room["fit"].params) == pytest.approx(
                sorted(told(found, "estimate").values()), abs=1e-6
            )
            assert sorted(room["fit"].pvalues) == pytest.approx(sorted(told(found, "p").values()), abs=1e-6)
        else:
            assert f"{found['p']:.6g}"[:6] in out.getvalue()


def test_a_test_of_another_kind_can_be_done_again(tmp_path, capsys):
    from lowcodeml import cli

    p = table(tmp_path, away())
    p.regression("t", "days", ["sex"], model="poisson")
    p.compare_steps("t", "days", "age", order=["F0", "F1", "F2", "F3"])
    assert [one["asked"]["test"] for one in p.test_log()] == ["regression", "compare_steps"]
    for number in (1, 2):
        assert p.test_again(number)["earlier"]
    root = ["--project", str(p.store.path)]
    for words, said in (
        (["regression", "t", "days", "sex", "--model", "negative_binomial"], "sex = M"),
        (["steps", "t", "days", "age", "--order", "F0,F1,F2,F3"], "trend"),
    ):
        assert cli.main(["test", *words, *root]) == 0
        assert said in capsys.readouterr().out


# ---- labels, combinations and clusters that have nothing to be compared with


def table_of_31(tmp_path, seed=1):
    """31 rows of a count: 15 of "a", 15 of "b" and one of "c"."""
    rng = np.random.default_rng(seed)
    rows = {"y": rng.poisson(5, 31), "g": ["a"] * 15 + ["b"] * 15 + ["c"], "x": rng.normal(size=31)}
    return table(tmp_path, pl.DataFrame(rows))


@pytest.mark.parametrize(
    "more", [{}, {"model": "poisson"}, {"model": "negative_binomial"}, {"averages": "g"}]
)
def test_a_label_with_one_row_gets_no_number_and_changes_no_other(tmp_path, more, monkeypatch):
    monkeypatch.chdir(tmp_path)
    p = table_of_31(tmp_path)
    found = p.regression("t", "y", ["g", "x"], **more)
    assert [t["term"] for t in found["terms"]] == ["(intercept)", "g = b", "x"]
    (said,) = [c for c in found["checks"] if c["check"] == "rows that stand alone"]
    assert "g = c (1 row)" in said["detail"] and "Join it" in said["detail"] and not said["ok"]
    assert found["n"]["used"] == 30 and found["n"]["excluded"] == 1
    without = p.regression("t", "y", ["g", "x"], where="g != 'c'", **more)
    assert told(found, "p") == pytest.approx(told(without, "p"), rel=1e-6)
    with contextlib.redirect_stdout(io.StringIO()):
        exec(found["code"], {})


def test_nothing_is_left_when_the_only_other_label_has_one_row(tmp_path):
    p = table_of_31(tmp_path)
    with pytest.raises(PipelineError, match=r"g = c \(1 row\).*Join it"):
        p.regression("t", "y", ["g"], model="poisson", where="g != 'b'")


def test_a_combination_with_one_row_gives_no_average_in_any_order(tmp_path):
    rng = np.random.default_rng(3)
    rows = pl.DataFrame(
        {
            "y": rng.normal(size=61),
            "a": ["p"] * 30 + ["q"] * 31,
            "b": ["m", "n"] * 15 + ["m"] * 30 + ["n"],
        }
    )
    p = table(tmp_path, rows)
    rows[rng.permutation(61)].write_parquet(tmp_path / "other.parquet")
    p.add(tmp_path / "other.parquet", "other")
    found, turned = (
        p.regression(t, "y", ["a", "b"], products=[["a", "b"]], averages="a") for t in ("t", "other")
    )
    assert any("a = q with b = n (1 row)" in c["detail"] for c in found["checks"])
    assert [t["p"] for t in found["terms"]] == pytest.approx([t["p"] for t in turned["terms"]], rel=1e-6)
    (gone,) = [one for one in found["averages"] if one["estimate"] is None]
    assert gone["group"] == "q" and gone["within"] == "b = n"
    assert all(np.isfinite(pair["p"]) for pair in found["pairs"])


def test_a_combination_in_which_nothing_happened_has_no_ratio(tmp_path):
    rng = np.random.default_rng(4)
    rows = {
        "y": np.r_[rng.poisson(5, 60), np.zeros(20, int)],
        "a": ["p"] * 40 + ["q"] * 40,
        "b": (["m"] * 20 + ["n"] * 20) * 2,
    }
    p = table(tmp_path, pl.DataFrame(rows))
    for model in ("poisson", "negative_binomial"):
        with pytest.raises(PipelineError, match="a = q and b = n every y is 0"):
            p.regression("t", "y", ["a", "b"], products=[["a", "b"]], model=model)


def test_a_label_in_one_cluster_only_says_nothing(tmp_path):
    rng = np.random.default_rng(5)
    at = np.repeat(np.arange(30), 8)
    rows = {
        "y": rng.normal(size=240) + rng.normal(size=30)[at],
        "g": np.where(at == 3, "c", np.where(at % 2, "a", "b")).tolist(),
        "ward": [f"w{i}" for i in at],
    }
    p = table(tmp_path, pl.DataFrame(rows))
    for more in ({}, {"alike": True}):
        found = p.regression("t", "y", ["g"], cluster="ward", **more)
        assert len(found["terms"]) == 2
        assert any(
            "g = c (8 rows)" in c["detail"] and "lie in one ward" in c["detail"] for c in found["checks"]
        )
    with pytest.raises(PipelineError, match="one value for each group"):
        p.regression("t", "y", ["ward"], cluster="ward")


def test_two_rows_of_a_label_are_called_rough(tmp_path):
    p = table(tmp_path, pl.DataFrame({"y": [float(i % 7) for i in range(32)], "g": ["a"] * 30 + ["b"] * 2}))
    found = p.regression("t", "y", ["g"])
    assert any(c["check"] == "rows per label" and "g = b (2)" in c["detail"] for c in found["checks"])


def test_averages_need_little_memory_for_many_rows():
    from lowcodeml import adjusted

    tracemalloc.start()
    adjusted._null_space(np.column_stack([np.ones(20_000), np.arange(20_000.0)]))
    top = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert top < 50e6  # all rows by all rows are 3.2 GB
    rng = np.random.default_rng(0)
    one = np.ones(12)
    blind = adjusted._null_space(np.column_stack([one, rng.normal(size=12), 2 * one]))
    assert blind.shape == (3, 1) and abs(blind[0, 0] + 2 * blind[2, 0]) < 1e-9


def test_many_equal_months_do_not_turn_a_rise_into_a_fall(tmp_path):
    months = pl.date_range(pl.date(2020, 1, 1), pl.date(2023, 12, 1), "1mo", eager=True)
    p = table(tmp_path, pl.DataFrame({"month": months, "cases": [0] * 34 + [1, 0] * 7}))
    found = p.time_trend("t", "cases", "month", every="month")
    assert "rises over time" in found["sentence"] and "same value" in found["sentence"]
    assert found["estimate"] is None and found["interval"] is None and found["effect"]["value"] > 0.3


def test_counts_of_a_million_rows_need_little_memory_and_the_same_numbers():
    from lowcodeml import families

    rng = np.random.default_rng(0)
    x = np.column_stack([np.ones(200_000), rng.normal(size=200_000), rng.integers(0, 2, 200_000)])
    y = rng.poisson(np.exp(1 + 0.2 * x[:, 1] + 0.3 * x[:, 2]) * rng.gamma(2, 0.5, 200_000)).astype(float)
    found = families.negative_binomial(y, x)
    assert found.params == pytest.approx([1, 0.2, 0.3], abs=0.02)
    assert found.more["extra"] == pytest.approx(0.5, abs=0.02)
    assert found.more["spread"] == pytest.approx(1, abs=0.02)


def test_large_amounts_that_differ_little_lose_no_digits():
    from lowcodeml import families

    rng = np.random.default_rng(1)
    groups = np.repeat(np.arange(60), 10)
    x = np.column_stack([np.ones(600), rng.normal(size=600)])
    y = rng.normal(size=600) + rng.normal(size=60)[groups] + 0.5 * x[:, 1]
    plain, far = (families.together(v, x, groups, "number") for v in (y, y + 5e9))
    assert far.params - [5e9, 0] == pytest.approx(plain.params, abs=1e-5)
    assert far.bse == pytest.approx(plain.bse, rel=1e-6)


def test_an_uneven_spread_is_said_when_far_rows_count_less(tmp_path):
    rng = np.random.default_rng(2)
    x = rng.uniform(1, 10, 300)
    frame = pl.DataFrame({"x": x, "even": x + rng.normal(size=300), "wide": x + x * rng.normal(size=300)})
    p = table(tmp_path, frame)
    said = {
        y: [c["check"] for c in p.regression("t", y, ["x"], model="huber")["checks"]]
        for y in ("even", "wide")
    }
    assert "same spread" in said["wide"] and "same spread" not in said["even"]


def test_what_stands_alone_is_named_exactly(tmp_path):
    rng = np.random.default_rng(0)
    frame = pl.DataFrame(
        {
            "y": rng.normal(size=60),
            "smoker": [True] + [False] * 59,
            "age": rng.normal(50, 9, 60),
            "far": [1e9, *rng.normal(size=59)],
            "g": ["a"] * 20 + ["b"] * 20 + ["c"] * 20,
            "h": ["r", *rng.choice(["p", "q"], 19), *rng.choice(["r", "s"], 40)],
            "k": ["z"] + ["a", "b"] * 29 + ["a"],
        }
    )
    p = table(tmp_path, frame)
    for factors, more, said in (
        (["smoker", "age"], {}, r"for smoker = yes \(1 row\).*smoker has the same value in all rows"),
        (["g", "h"], {}, r"for g = a with h = r \(1 row\).*repeat each other exactly"),
        (["k", "age"], {"references": {"k": "z"}}, "Nothing can be compared with k = z.*another label of k"),
    ):
        with pytest.raises(PipelineError, match=said):
            p.regression("t", "y", factors, **more)
    found = p.regression("t", "y", ["far", "age"])
    assert "values of far that" in str(found["checks"]) and found["n"]["excluded"] == 1


def test_too_few_rows_for_the_terms_are_called_that(tmp_path):
    rng = np.random.default_rng(0)
    p = table(tmp_path, pl.DataFrame({c: rng.normal(size=8) for c in "abcdefgy"}))
    with pytest.raises(PipelineError, match="8 rows are too few"):
        p.regression("t", "y", list("abcdefg"))


def test_an_assistant_hears_neither_the_label_nor_the_rows_that_stand_alone(tmp_path):
    rng = np.random.default_rng(1)
    site = np.repeat([f"s{i}" for i in range(12)], 10)
    kind = np.where(site == "s3", "only-there", rng.choice(["k", "l"], 120))
    p = table(tmp_path, pl.DataFrame({"y": rng.normal(size=120), "site": site, "kind": kind}))
    assert "only-there (10 rows)" in str(p.regression("t", "y", ["kind"], cluster="site")["checks"])
    counted.as_it_looks(p.store)
    who = ACTOR.set("an assistant")
    try:
        told = str(p.regression("t", "y", ["kind"], cluster="site")["checks"])
    finally:
        ACTOR.reset(who)
    assert "a label, a combination or a value" in told and "only-there" not in told and "10 rows" not in told
