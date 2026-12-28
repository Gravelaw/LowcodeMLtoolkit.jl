"""Agreement, layers, surveys, blanks filled several times and a trend over time.

The figures come from R 4 (mantelhaen.test, vcd::Kappa, cor.test, survey::svymean, svyciprop and svyglm, mice::pool.scalar) and
from the papers named beside them."""

import contextlib
import io
import json

import numpy as np
import polars as pl
import pytest
import scipy.stats
from scipy.signal import lfilter
from test_stats import table

import lowcodeml as lc
from lowcodeml import PipelineError, agreement, cli, fills, layers, over_time, surveys
from lowcodeml.project import ACTOR


def check(result, name):
    return next(c for c in result["checks"] if c["check"] == name)


# ---- agreement

# Peak flow of 17 people with two meters (Bland and Altman, Lancet 1986)
FLOW = (
    (494, 512), (395, 430), (516, 520), (434, 428), (476, 500), (557, 600), (413, 364), (442, 380), (650, 658),
    (433, 445), (417, 432), (656, 626), (267, 260), (478, 477), (178, 259), (423, 350), (427, 451),
)  # fmt: skip
# How two readers rated 128 people with multiple grades, one line for each grade of the first
READ = ((11, 2, 19), (1, 3, 3), (0, 8, 82))
# Ten things rated by 14 people in 5 classes (Fleiss' kappa 0.210 in the worked example of his method)
FOURTEEN = (
    "0,0,0,0,14 0,2,6,4,2 0,0,3,5,6 0,3,9,2,0 2,2,8,1,1 7,7,0,0,0 3,2,6,3,0 2,5,3,2,2 6,5,2,1,0 0,2,2,3,7"
)


def pairs_of(counts):
    return np.array([(i, j) for i, line in enumerate(counts) for j, n in enumerate(line) for _ in range(n)])


def test_kappa_is_that_of_r():
    given = pairs_of(READ)
    for weights, kappa, error in (
        (None, 0.3745, 0.07887),
        ("linear", 0.4018, 0.08297),
        ("squared", 0.4204, 0.08919),
    ):
        found = agreement.of_labels(given, 3, weights)
        assert found["kappa"] == pytest.approx(kappa, abs=1e-4)
        assert found["se"] == pytest.approx(error, rel=0.005)  # R divides by n and this by n - 1
    many = [[int(v) for v in one.split(",")] for one in FOURTEEN.split()]
    found = agreement.of_labels(np.array([np.repeat(range(5), one) for one in many]), 5)
    assert (found["kappa"], found["chance"]) == pytest.approx((0.20993, 0.21276), abs=1e-4)


def test_the_limits_of_two_meters():
    first, second = np.array(FLOW, dtype=float).T
    found = agreement.of_numbers(first, second)
    assert (found["difference"], found["sd"]) == pytest.approx((-2.1176, 38.7651), abs=1e-4)
    low, high = found["limits"]
    assert high["interval"] == pytest.approx([48.8596, 119.9255], abs=1e-3)  # qt() with a noncentrality
    assert low["value"] + high["value"] == pytest.approx(2 * found["difference"])
    large = np.random.default_rng(1).normal(size=(2, 1_001))
    exact, rough = agreement.of_numbers(*large[:, :1000]), agreement.of_numbers(*large)
    assert exact["limits"][1]["interval"] == pytest.approx(rough["limits"][1]["interval"], abs=0.01)


@pytest.mark.parametrize("n", [20, 60])
def test_the_ranges_of_agreement_hold(n):
    rng, held, limits = np.random.default_rng(n), 0, 0
    for _ in range(1500):
        first, other = rng.integers(0, 4, (2, n))
        given = np.column_stack([first, np.where(rng.random(n) < 0.6, first, other)])
        low, high = agreement.of_labels(given, 4)["interval"]
        held += low <= 0.6 <= high
        low, high = agreement.of_numbers(rng.normal(size=n), np.zeros(n))["limits"][1]["interval"]
        limits += low <= agreement.WITHIN <= high
    assert 0.925 < held / 1500 < 0.975 and 0.935 < limits / 1500 < 0.965


def test_agreement_in_words(tmp_path):
    first, second = np.array(FLOW, dtype=float).T
    p = table(tmp_path, pl.DataFrame({"old": first, "new": second}))
    found = p.check_agreement("t", ["old", "new"])
    assert "Whether that is close enough is for you to say" in found["sentence"]
    assert "not whether they agree" in check(found, "correlation is not agreement")["detail"]
    grade = np.array(["mild", "medium", "severe"])[pairs_of(READ)]
    frame = pl.DataFrame(
        {"a": grade[:, 0], "b": grade[:, 1], "c": grade[:, 1], "n": np.arange(len(grade)) + 0.5}
    )
    frame.write_parquet(tmp_path / "read.parquet")
    p.add(tmp_path / "read.parquet", "read")
    steps = {"weights": "linear", "order": ["mild", "medium", "severe"]}
    assert p.check_agreement("read", ["a", "b"], **steps)["estimate"] == pytest.approx(0.4018, abs=1e-4)
    assert not check(p.check_agreement("read", ["a", "b"]), "one-sided differences")["ok"]
    three = p.check_agreement("read", ["a", "b", "c"])
    assert three["raters"][-1]["kappa"] == 1 and "Fleiss" in three["method"] and three["p"] is None
    for wrong, said in (
        ({"columns": ["a"]}, "two or more"),
        ({"columns": ["a", "b"], "weights": "linear"}, "in which order"),
        ({"columns": ["a", "b", "c"], **steps}, "two raters"),
        ({"columns": ["a", "n"]}, "share no label"),
        ({"columns": ["a", "b"], "kind": "numbers"}, "Not every column"),
        ({"columns": ["a", "b"], "order": ["mild"]}, "only used with weights"),
    ):
        with pytest.raises(PipelineError, match=said):
            p.check_agreement("read", **wrong)


# ---- layers

# Admitted and rejected men, then women, in the six departments of Berkeley, 1973
BERKELEY = (
    (512, 313, 89, 19), (353, 207, 17, 8), (120, 205, 202, 391), (138, 279, 131, 244), (53, 138, 94, 299), (22, 351, 24, 317),
)  # fmt: skip


def test_odds_inside_layers_are_those_of_r():
    found = layers.odds_within(np.array(BERKELEY).reshape(6, 2, 2), 0.05)
    assert found["odds_ratio"] == pytest.approx(0.9046968, abs=1e-6)
    assert found["interval"] == pytest.approx([0.7719074, 1.0603298], abs=1e-5)
    assert (found["statistic"], found["p"]) == pytest.approx((1.5246, 0.2169), abs=1e-4)
    assert found["differ_p"] == pytest.approx(0.0020714, abs=1e-6)  # with Tarone's correction


def test_layers_take_away_what_they_mix_up(tmp_path):
    rows = [(d, s, a) for d, one in enumerate(BERKELEY) for (s, a), n in zip((("man", "yes"), ("man", "no"), ("woman", "yes"), ("woman", "no")), one, strict=True) for _ in range(n)]  # fmt: skip
    p = table(tmp_path, pl.DataFrame(rows, schema=["department", "sex", "admitted"], orient="row"))
    found = p.relate("t", "sex", "admitted", within="department")
    assert found["without_layers"] == pytest.approx(1.84108, abs=1e-4)
    assert (
        found["estimate"] == pytest.approx(0.9046968, abs=1e-6)
        and "differs between the layers" in found["sentence"]
    )
    assert "mixes the two up" in check(found, "layers matter")["detail"]
    assert [one["n"] for one in found["layers"]] == [sum(one) for one in BERKELEY]
    with pytest.raises(PipelineError, match="layers"):
        p.relate("t", "sex", "admitted", within="department", exact=True)
    with pytest.raises(PipelineError, match="two values each"):
        p.relate("t", "department", "admitted", within="sex")


def test_small_layers_give_no_nonsense():
    rng, wrong = np.random.default_rng(3), 0
    for _ in range(2000):
        counts = rng.integers(0, 6, (int(rng.integers(1, 6)), 2, 2))
        found = layers.odds_within(counts, 0.05)
        if found["p"] is None or found.get("interval") is None:
            continue
        low, high = found["interval"]
        assert low <= found["odds_ratio"] <= high and (found["p"] < 0.05) == (low > 1 or high < 1)
    for _ in range(2000):
        base = rng.random((4, 1)) * 0.6 + 0.2
        yes = rng.binomial(25, np.repeat(base, 2, axis=1))
        wrong += layers.odds_within(np.stack([yes, 25 - yes], axis=2), 0.05)["p"] < 0.05
    assert 0.038 < wrong / 2000 < 0.062


# ---- surveys


def sample():
    i = np.arange(180)
    layer, unit, v, arm = i // 45, i // 9 % 5, i * 37 % 101, (i * 5 + i // 45) % 3
    return pl.DataFrame(
        {
            "layer": layer,
            "unit": unit,
            "w": 1 + (i * 7 % 11) + 3 * layer,
            "pain": 20 + unit * 3 + layer * 2 + v % 17,
            "age": 20 + (i * 13 % 53),
            "arm": np.array(["a", "b", "c"])[arm],
            "well": np.where((v + unit * 9 + 20 * (arm == 0)) % 100 > 55, "yes", "no"),
        }
    )


DRAWN = {"weight": "w", "layers": "layer", "units": "unit"}


def test_a_survey_is_that_of_r(tmp_path):
    p = table(tmp_path, sample())
    found = p.survey_estimates("t", "pain", **DRAWN)
    assert [found["estimate"], *found["interval"]] == pytest.approx(
        [37.6343915, 35.3541037, 39.9146794], abs=1e-6
    )
    assert found["groups"][0]["design_effect"] == pytest.approx(4.8098435, abs=1e-6)
    some = p.survey_estimates("t", "pain", where="age > 40", **DRAWN)  # all units still count
    assert [some["estimate"], *some["interval"], some["df"]] == pytest.approx([38.0514139, 35.4657503, 40.6370774, 16], abs=1e-6)  # fmt: skip
    share = p.survey_estimates("t", "well", **DRAWN)
    assert [share["estimate"], *share["interval"]] == pytest.approx(
        [0.47671958, 0.382111, 0.57302883], abs=1e-6
    )
    groups = p.survey_estimates("t", "pain", by="arm", **DRAWN)
    assert (groups["statistic"], groups["p"]) == pytest.approx((0.07698, 0.926297), abs=1e-5)
    assert groups["df"] == [2, 14] and len(groups["pairs"]) == 3
    two = p.survey_estimates("t", "pain", by="arm", where='arm != "c"', **DRAWN)
    assert (two["estimate"], two["p"]) == pytest.approx((-0.20605984, 0.79850727), abs=1e-5)


def test_a_regression_of_a_survey_is_that_of_r(tmp_path):
    p, asked = table(tmp_path, sample()), {"factors": ["age", "arm"], "references": {"arm": "a"}, **DRAWN}
    straight, chances = (p.survey_estimates("t", c, **asked)["terms"] for c in ("pain", "well"))
    assert [t["estimate"] for t in straight] == pytest.approx(
        [35.726581, 0.037586, 0.21958, 0.282332], abs=1e-5
    )
    assert [t["se"] for t in straight] == pytest.approx([1.878309, 0.041255, 0.795541, 0.706725], abs=1e-5)
    assert [t["p"] for t in straight[1:]] == pytest.approx([0.378845, 0.786877, 0.696016], abs=1e-5)
    assert [t["estimate"] for t in chances] == pytest.approx(
        [-0.399438, 0.002926, 0.24169, 0.270945], abs=1e-5
    )
    assert [t["se"] for t in chances] == pytest.approx([0.688084, 0.010261, 0.838321, 0.404773], abs=1e-4)


def test_the_weights_of_the_table_are_used_and_said(tmp_path):
    p = table(tmp_path, sample())
    p.roles("t", w="weight")
    found = p.survey_estimates("t", "pain")
    assert found["weight"] == "w" and all(c["check"] != "weights not used" for c in found["checks"])
    assert found["n"]["used"] == 180  # rows, not what they stand for
    assert not check(p.relate("t", "pain", "age"), "weights not used")["ok"]


def test_a_layer_with_one_unit_is_refused_until_it_is_joined(tmp_path):
    frame = sample().filter((pl.col("layer") > 1) | (pl.col("unit") == 0))
    p = table(tmp_path, frame)
    with pytest.raises(PipelineError, match="have a single unit: 0, 1") as stopped:
        p.survey_estimates("t", "pain", **DRAWN)
    assert stopped.value.code == "single_unit"
    found = p.survey_estimates("t", "pain", join_single=True, **DRAWN)
    assert "joined into one" in check(found, "joined layers")["detail"] and found["df"] == 12 - 3
    p.steps("t", [{"op": "filter", "formula": "layer > 0"}])
    found = p.survey_estimates("t", "pain", join_single=True, **DRAWN)
    assert "fewest units" in check(found, "joined layers")["detail"] and found["df"] == 11 - 2


def test_what_a_survey_refuses(tmp_path):
    p = table(tmp_path, sample().with_columns(minus=pl.col("w") - 3))
    for asked, said in (
        ({}, "Name the column with the weights"),
        ({"weight": "minus"}, "below 0"),
        ({"weight": "arm"}, "no weights"),
        ({**DRAWN, "by": "arm", "factors": ["age"]}, "not both"),
        ({"weight": "pain"}, "different column"),
        ({**DRAWN, "where": "layer == 0 and unit == 1"}, "first units"),
    ):
        with pytest.raises(PipelineError, match=said):
            p.survey_estimates("t", "pain", **asked)


def test_a_survey_without_a_difference_rarely_finds_one():
    rng, wrong = np.random.default_rng(12), 0
    layer = np.repeat(range(4), 8)
    unit = np.repeat(range(32), 12)
    member = np.tile([0, 1], 192)[:, None] == [0, 1]
    for _ in range(2000):
        w, y = rng.gamma(4, size=384), rng.normal(size=384) + rng.normal(size=32)[unit]
        size = w @ member
        middle = (w * y) @ member / size
        adds = w[:, None] * member * (y[:, None] - middle) / size
        spread = surveys.totals_covariance(adds, unit, layer[unit], unit)
        t = (middle[0] - middle[1]) / np.sqrt(spread[0, 0] + spread[1, 1] - 2 * spread[0, 1])
        wrong += 2 * scipy.stats.t.sf(abs(t), 27) < 0.05
    assert 0.04 < wrong / 2000 < 0.062


# ---- blanks filled several times


def test_the_rules_of_rubin_are_those_of_r():
    found = fills.joined(np.array([[1.1], [1.4], [0.9], [1.3], [1.0]]), np.array([[0.3], [0.32], [0.28], [0.31], [0.3]]), 46, 0.05)  # fmt: skip
    assert (found[0]["estimate"], found[0]["se"], found[0]["df"]) == pytest.approx(
        (1.14, 0.3781269628, 14.7010313)
    )


def holes(rng, n):
    kind, z = rng.choice(["a", "b", "c"], n, p=[0.5, 0.3, 0.2]), rng.normal(size=n)
    x = z / 2 + rng.normal(size=n)
    y = 0.5 * x + 0.6 * (kind == "b") - 0.7 * (kind == "c") + 0.3 * z + rng.normal(size=n)
    gone = rng.random(n) < 1 / (1 + np.exp(1 - y)), rng.random(n) < 0.2  # high outcomes lose x more often
    x, kind = ([None if g else v for v, g in zip(one, where, strict=True)] for one, where in zip((x.tolist(), kind.tolist()), gone, strict=True))  # fmt: skip
    return pl.DataFrame({"x": x, "kind": kind, "z": z}), y


def test_filled_blanks_give_back_what_was_there():
    rng, held, middle, alone = np.random.default_rng(5), 0, [], []
    for _ in range(150):
        frame, y = holes(rng, 150)
        found, errors = [], []
        for one in fills.filled(frame, ["x", "kind", "z"], y, 10, seed=int(rng.integers(1e9))):
            x = np.column_stack([np.ones(150), one["x"], one["kind"] == "b", one["kind"] == "c", one["z"]])
            inner = np.linalg.inv(x.T @ x)
            b = inner @ x.T @ y
            found.append(b)
            errors.append(np.sqrt(np.diag(inner) * ((y - x @ b) ** 2).sum() / 145))
        x = fills.joined(np.array(found), np.array(errors), 145, 0.05)[1]
        held += x["interval"][0] <= 0.5 <= x["interval"][1]
        middle.append(x["estimate"])
        whole = frame.with_columns(y=y).drop_nulls()
        x = np.column_stack(
            [np.ones(whole.height), whole["x"], whole["kind"] == "b", whole["kind"] == "c", whole["z"]]
        )
        alone.append(np.linalg.lstsq(x, whole["y"].to_numpy(), rcond=None)[0][1])
    assert held / 150 > 0.89 and abs(np.mean(middle) - 0.5) < 0.03
    assert np.mean(alone) < np.mean(middle) - 0.01  # rows without blanks alone say too little


def test_a_regression_that_fills_blanks(tmp_path):
    frame, y = holes(np.random.default_rng(9), 300)
    p = table(
        tmp_path,
        frame.with_columns(y=y, high=pl.Series(y) > 0, mostly=pl.when(pl.int_range(300) < 100).then(1.5)),
    )
    found = p.regression("t", "y", ["x", "kind", "z"], fill_blanks=True)
    assert (
        found["n"]["used"] == 300
        and found["terms"] == p.regression("t", "y", ["x", "kind", "z"], fill_blanks=True)["terms"]
    )
    left_out = p.regression("t", "y", ["x", "kind", "z"])
    assert left_out["n"]["used"] == frame.drop_nulls().height
    assert "wider than with every value known" in check(found, "what the blanks cost")["detail"]
    assert {b["column"]: b["count"] for b in found["blanks"]} == {
        c: frame[c].null_count() for c in frame.columns
    }
    chances = p.regression("t", "high", ["x", "z"], fill_blanks=True)
    assert "odds_ratio" in chances["terms"][1]
    for asked, said in (
        ({"factors": ["mostly", "z"]}, "More than half of mostly"),
        ({"factors": ["z"]}, "nothing to fill"),
        ({"factors": ["x"], "model": "huber"}, "plain regression only"),
        ({"factors": ["x", "z"], "products": [["x", "z"]]}, "plain regression only"),
    ):
        with pytest.raises(PipelineError, match=said):
            p.regression("t", "y", fill_blanks=True, **asked)


# ---- a trend over time

NILE = (
    1120, 1160, 963, 1210, 1160, 1160, 813, 1230, 1370, 1140, 995, 935, 1110, 994, 1020, 960, 1180, 799, 958, 1140,
    1100, 1210, 1150, 1250, 1260, 1220, 1030, 1100, 774, 840,
)  # fmt: skip


def test_the_trend_is_that_of_r_before_the_repair():
    found = over_time.of_periods(np.array(NILE, dtype=float))
    assert found["slope"] == pytest.approx(-1.1111111) and found["tau"] == pytest.approx(-0.07176099)
    assert found["s"] / found["plain_error"] == pytest.approx(-0.55366, abs=1e-5)


@pytest.mark.parametrize(("n", "alike", "season"), [(30, 0.0, 1), (60, 0.5, 1), (60, 0.4, 12)])
def test_a_series_without_a_trend_rarely_shows_one(n, alike, season):
    rng, wrong, plain = np.random.default_rng(n), 0, 0
    for _ in range(1000):
        y = lfilter([1], [1, -alike], rng.normal(size=n + 40))[40:]
        plain += scipy.stats.kendalltau(range(n), y).pvalue < 0.05
        y = y + 3 * np.sin(2 * np.pi * np.arange(n) / season) * (season > 1)
        y[rng.random(n) < 0.05] = np.nan
        found = over_time.of_periods(y, season)
        low, high = found["interval"]
        assert low <= found["slope"] <= high and (found["p"] < 0.05) == (low > 0 or high < 0)
        wrong += found["p"] < 0.05
    assert wrong / 1000 < 0.085 and (not alike or plain > 1.5 * wrong)


def test_a_trend_with_a_season(tmp_path):
    rng, n = np.random.default_rng(2), 60
    months = pl.date_range(pl.date(2019, 1, 1), pl.date(2023, 12, 1), "1mo", eager=True)
    y = 50 + 0.2 * np.arange(n) + 10 * np.sin(2 * np.pi * np.arange(n) / 12) + rng.normal(size=n)
    p = table(tmp_path, pl.DataFrame({"month": months, "sold": y, "shop": ["North", "South"] * 30}))
    found = p.time_trend("t", "sold", "month")
    assert found["season"] == 12 and abs(found["estimate"] - 0.2) < 0.03 and found["p"] < 1e-6
    assert "sold rises over time" in found["sentence"] and len(found["points"]) == 60
    p.steps("t", [{"op": "filter", "formula": 'month < date("2020-10-01")'}])
    short = p.time_trend("t", "sold", "month")
    assert short["season"] == 1 and not check(short, "season")["ok"]
    with pytest.raises(PipelineError, match="Choose one series"):
        p.time_trend("t", "sold", "month", group="shop")


# ---- every way in


def test_an_assistant_hears_nothing_of_a_few_people(tmp_path):
    n = 200
    rng = np.random.default_rng(1)
    first = rng.choice(["x", "y"], n)
    second = first.copy()
    second[:3] = np.where(first[:3] == "x", "y", "x")
    frame = pl.DataFrame(
        {"first": first, "second": second, "site": ["A"] * 197 + ["B"] * 3, "w": rng.gamma(4, size=n)}
    )
    p = table(tmp_path, frame.with_columns(rare=pl.Series([True] * 3 + [False] * 197)))
    who = ACTOR.set("an assistant")
    try:
        for ask in (
            lambda: p.check_agreement("t", ["first", "second"]),  # they differ on three people
            lambda: p.survey_estimates("t", "rare", weight="w"),
        ):
            with pytest.raises(PipelineError):
                ask()
        with contextlib.suppress(PipelineError):
            assert "B" not in json.dumps(p.relate("t", "first", "second", within="site"), default=str)
    finally:
        ACTOR.reset(who)


def test_code_log_and_command_line(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    frame = sample().with_columns(
        day=pl.date_range(pl.date(2024, 1, 1), pl.date(2024, 6, 28), eager=True),
        old=pl.when(pl.int_range(180) % 5 > 0).then(pl.col("age")),
        other=pl.when(pl.int_range(180) % 6 > 0).then("arm").otherwise(pl.lit("a")),
        again=pl.col("pain") + pl.int_range(180) % 4,
        side=pl.when(pl.int_range(180) % 2 == 0).then(pl.lit("left")).otherwise(pl.lit("right")),
    )
    p = table(tmp_path, frame)
    asked = (
        p.check_agreement("t", ["arm", "other"]),
        p.check_agreement("t", ["pain", "again"]),
        p.relate("t", "side", "well", within="arm"),
        p.survey_estimates("t", "well", by="arm", **DRAWN),
        p.survey_estimates("t", "pain", factors=["age", "arm"], **DRAWN),
        p.regression("t", "pain", ["old", "arm"], fill_blanks=True),
        p.time_trend("t", "pain", "day"),
    )
    for found in asked:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            exec(found["code"], {})
        assert len(out.getvalue()) > 20
        json.dumps(found, allow_nan=False)
    for number in range(1, 8):
        assert p.test_again(number)["earlier"]
    root = ["--project", str(p.store.path)]
    for words, said in (
        ("agreement t arm other", "kappa"),
        ("agreement t pain again", "upper limit"),
        ("columns t side well --within arm", "Cochran-Mantel-Haenszel"),
        ("survey t pain --weight w --layers layer --units unit --by arm", "all 3 groups together"),
        ("survey t well age --weight w --layers layer --units unit", "age"),
        ("regression t pain old arm --fill-blanks", "Blanks were filled 20 times"),
        ("trend t pain day --every week", "Sen's slope"),
    ):
        assert cli.main(["test", *words.split(), *root]) == 0
        assert said in capsys.readouterr().out


@pytest.mark.parametrize(
    "asked", [{}, {"cluster": "who", "alike": True}, {"fill_blanks": True}, {"model": "huber"}]
)
def test_an_outcome_with_one_value_has_no_regression(tmp_path, asked):
    p = lc.create(tmp_path / "p", task="analysis")
    n = 120
    frame = {"y": [5.0] * n, "g": ["a", "b"] * 60, "z": [None if i % 9 == 0 else i % 7 for i in range(n)]}
    pl.DataFrame(frame | {"who": [f"w{i % 40}" for i in range(n)]}).write_parquet(tmp_path / "t.parquet")
    p.add(tmp_path / "t.parquet", "t")
    with pytest.raises(PipelineError, match="y has the same value in all of these rows"):
        p.regression("t", "y", ["g", "z"], **asked)


def test_kappa_without_an_error_has_no_range_and_none_goes_below_minus_one(tmp_path):
    assert agreement.of_labels(np.array([[0, 0], [1, 0], [0, 0], [1, 0]]), 2)["interval"] is None
    low, high = agreement.of_labels(np.array([[0, 1], [1, 0], [0, 1], [1, 0], [0, 0]]), 2)["interval"]
    assert -1 <= low <= high <= 1
    first = ["x", "y"] * 1000
    frame = pl.DataFrame({"a": first, "b": ["y", *first[1:]], "c": ["x"] * 2000})
    p = table(tmp_path, frame)
    nearly = p.check_agreement("t", ["a", "b"])["sentence"]
    assert "99.9% of the rows" in nearly and "100%" not in nearly
    assert "no range" in p.check_agreement("t", ["a", "c"])["sentence"]


def test_an_assistant_gets_no_figure_that_gives_the_cells_of_two_raters(tmp_path):
    first, second = ["x"] * 60 + ["y"] * 60, ["x"] * 30 + ["y"] * 30 + ["y"] * 50 + ["x"] * 10
    p = table(tmp_path, pl.DataFrame({"a": first, "b": second}))
    mine = p.check_agreement("t", ["a", "b"])
    assert "seen" in mine and "Bowker's test)" in check(mine, "one-sided differences")["detail"]
    who = ACTOR.set("an assistant")
    try:
        found = p.check_agreement("t", ["a", "b"])
    finally:
        ACTOR.reset(who)
    assert "seen" not in found and "chance" not in found
    assert "(Bowker's test)" in check(found, "one-sided differences")["detail"]


def test_likeness_over_two_periods_is_said():
    rng = np.random.default_rng(4)
    noise = rng.normal(size=400)
    every_other = noise.copy()
    for i in range(2, 400):
        every_other[i] += 0.7 * every_other[i - 2]
    assert over_time.of_periods(every_other, 1)["further"] > 0.4
    assert over_time.of_periods(noise, 1)["further"] < 0.25
    assert over_time.of_periods(lfilter([1], [1, -0.5], noise), 1)["further"] < 0.25


def test_periods_held_back_never_count_as_zero(tmp_path):
    days = pl.date_range(pl.date(2024, 1, 1), pl.date(2024, 2, 9), eager=True)
    frame = pl.DataFrame({"day": days}).with_columns(n=pl.int_range(40) % 7 + 10)
    rows = pl.concat([frame] * 6).filter((pl.col("day") != days[20]) | (pl.int_range(240) < 80))
    p = table(tmp_path, rows)
    assert p.time_trend("t", "n", "day", every="day", gaps="zero")["p"] is not None
    who = ACTOR.set("an assistant")
    try:
        with pytest.raises(PipelineError, match="can't count as zero"):
            p.time_trend("t", "n", "day", every="day", gaps="zero")
        p.time_trend("t", "n", "day", every="day")
    finally:
        ACTOR.reset(who)


def test_a_series_that_is_all_season_has_no_trend():
    found = over_time.of_periods(np.arange(42.0) % 7, 7)
    assert found["p"] == 1 and found["slope"] == 0 and found["statistic"] == 0


def test_rare_counts_with_a_season_get_no_tiny_slope(tmp_path):
    months = pl.date_range(pl.date(2016, 1, 1), pl.date(2023, 12, 1), "1mo", eager=True)
    counts = np.random.default_rng(0).poisson(np.linspace(0.02, 0.9, 96))
    p = table(tmp_path, pl.DataFrame({"month": months, "cases": counts}))
    found = p.time_trend("t", "cases", "month", every="month")
    assert found["season"] == 12 and found["p"] < 0.05 and "rises over time" in found["sentence"]
    assert found["estimate"] is None and found["interval"] is None


def test_periods_are_not_called_rows_and_no_small_slope_stands(tmp_path):
    months = pl.date_range(pl.date(2016, 1, 1), pl.date(2023, 12, 1), "1mo", eager=True)
    counts = np.random.default_rng(1).poisson(0.3, 96)
    p = table(tmp_path, pl.DataFrame({"month": months, "cases": counts}))
    found = p.time_trend("t", "cases", "month", every="month")
    assert found["season"] == 12 and found["p"] >= 0.05 and found["estimate"] is None
    assert found["sentence"].startswith("No clear trend") and "No usual step" in found["sentence"]
    gone = pl.DataFrame({"month": months, "cases": np.arange(96.0)}).filter(pl.int_range(96) % 9 != 2)
    gone.write_parquet(tmp_path / "gone.parquet")
    p.add(tmp_path / "gone.parquet", "gone")
    note = p.time_trend("gone", "cases", "month", every="month")["scope"]["note"]
    assert "rows used" not in note and "85 of them with a value" in note
