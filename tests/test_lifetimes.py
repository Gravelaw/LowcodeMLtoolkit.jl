"""Smooth curves for how long something lasts, against published figures and SciPy."""

import numpy as np
import polars as pl
import pytest
from scipy import stats

import lowcodeml as lc
from lowcodeml import lifetimes
from lowcodeml.portable import PipelineError

# https://www.itl.nist.gov/div898/handbook/apr/section4/apr413.htm: 20 units, watched for 500 hours
NIST = [54, 187, 216, 240, 244, 335, 361, 373, 375, 386, *[500] * 10]


def table(folder, columns):
    pl.DataFrame(columns).write_csv(folder / "units.csv")
    p = lc.create(folder / "p", task="analysis")
    p.add(folder / "units.csv")
    return p


def test_the_example_of_nist(tmp_path):
    p = table(tmp_path, {"hours": NIST, "failed": ["yes"] * 10 + ["no"] * 10})
    r = p.survival_curves("units", "hours", "failed", smooth="weibull")
    [one] = r["smooth"]["groups"]
    assert one["shape"]["value"] == pytest.approx(1.7208, abs=5e-5)
    assert one["scale"]["value"] == pytest.approx(606.5, abs=0.05)
    assert (
        "It seems to happen more and more often as time goes on, but this can be chance (shape 1.72, 0.971"
        in r["sentence"]
    )
    assert "It has happened for 10% by 164." in r["sentence"]
    # Beyond the 500 hours it is a guess, and the other curve says how much of one.
    far = p.survival_curves("units", "hours", "failed", smooth="weibull", at=2000)
    [said] = [c for c in far["checks"] if c["check"] == "beyond the time watched"]
    assert "Nobody was watched up to 2,000" in said["detail"] and "A log-normal curve says" in said["detail"]
    with pytest.raises(PipelineError, match="A smooth curve can say more, as a guess"):
        p.survival_curves("units", "hours", "failed", at=2000)


def test_the_curves_of_scipy_and_the_code(tmp_path, monkeypatch, capsys):
    rng = np.random.default_rng(1)
    lasts = {"old": rng.weibull(0.7, 400) * 20, "new": rng.lognormal(3, 0.6, 400)}
    stop = rng.uniform(5, 60, 800)
    time = np.concatenate(list(lasts.values()))
    rows = {
        "t": np.minimum(time, stop),
        "gone": ["yes" if a <= b else "no" for a, b in zip(time, stop, strict=True)],
    }
    p = table(tmp_path, {**rows, "kind": ["old"] * 400 + ["new"] * 400})
    df = p.frame("units")
    for kind, theirs in (("weibull", stats.weibull_min), ("lognormal", stats.lognorm)):
        r = p.survival_curves("units", "t", "gone", group="kind", smooth=kind)
        for curve, one in zip(r["curves"], r["smooth"]["groups"], strict=True):
            mine = df.filter(pl.col("kind") == curve["group"])
            open_ = (mine["gone"].cast(pl.String).is_in(["no", "false"])).to_numpy()
            shape, _, scale = theirs.fit(
                stats.CensoredData.right_censored(mine["t"].to_numpy(), open_), floc=0
            )
            x = np.array(one["times"])
            np.testing.assert_allclose(one["share"], theirs.sf(x, shape, 0, scale), atol=2e-4)
        monkeypatch.chdir(tmp_path)
        exec(compile(r["code"], "code", "exec"), {})
        assert capsys.readouterr().out.count("smooth curve") == 2
    # Each kind fits its own rows better, and "best" takes that one.
    for name, best in (("old", "weibull"), ("new", "lognormal")):
        r = p.survival_curves("units", "t", "gone", where=f"kind == '{name}'", smooth="best")
        assert r["smooth"]["kind"] == best and not any(
            c["check"] == "the smooth curve fits" for c in r["checks"]
        )


def test_rows_that_came_later_count_from_then_on():
    rng = np.random.default_rng(2)
    time, came = rng.weibull(1.5, 40_000) * 10, rng.uniform(0, 12, 40_000)
    there = time > came
    time, came = time[there], came[there]
    status = (time <= 15).astype(int)
    found = lifetimes.fit("weibull", np.minimum(time, 15), status, np.minimum(came, 14.9))
    assert 1 / np.exp(found["p"][1]) == pytest.approx(1.5, abs=0.04)
    assert np.exp(found["p"][0]) == pytest.approx(10, abs=0.15)
    wrong = lifetimes.fit("weibull", np.minimum(time, 15), status)
    assert np.exp(wrong["p"][0]) > 11  # as if everybody had been there from the start


def test_what_does_not_fit_is_said(tmp_path):
    rng = np.random.default_rng(3)
    # A third fails in the first days, nothing for a long time, and the others wear out together.
    time = np.concatenate([rng.uniform(0.1, 3, 200), rng.normal(100, 5, 400)])
    p = table(tmp_path, {"t": time, "gone": ["yes"] * 590 + ["no"] * 10, "end": (["x", "y", "z"] * 200)})
    r = p.survival_curves("units", "t", "gone", smooth="best", happened="yes")
    [said] = [c for c in r["checks"] if c["check"] == "the smooth curve fits"]
    assert not said["ok"] and "do not read figures from it" in said["detail"]
    with pytest.raises(PipelineError, match="A smooth curve is for one outcome"):
        p.survival_curves("units", "t", "end", happened="x", ended_by="y", smooth="best")
    with pytest.raises(PipelineError, match="smooth must be best"):
        p.survival_curves("units", "t", "gone", happened="yes", smooth="gamma")


def test_times_of_zero_and_few_rows(tmp_path):
    p = table(
        tmp_path,
        {
            "t": [0, 0, *range(1, 39), *range(3, 33)],
            "gone": ["yes"] * 40 + ["yes", "no"] * 4 + ["no"] * 22,
            "k": ["a"] * 40 + ["b"] * 30,
        },
    )
    r = p.survival_curves("units", "t", "gone", group="k", smooth="weibull")
    assert {c["group"]: s is None for c, s in zip(r["curves"], r["smooth"]["groups"], strict=True)} == {
        "a": False,
        "b": True,
    }
    details = " ".join(c["detail"] for c in r["checks"])
    assert "2 rows with a time of 0 count as 0.5" in details and "needs at least 5 rows" in details
