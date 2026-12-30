"""Unusual rows with PyOD: the answers are those of PyOD, but come from a few numbers and without PyOD."""

import json
import subprocess
import sys

import numpy as np
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import patterns, scoring
from lowcodeml import portable as core

METHODS = [k for k, m in core.PATTERNS.items() if m.get("needs") == "pyod"]
pytestmark = pytest.mark.usefixtures("pyod")


def matrix(rows=1500, seed=0):
    """Numbers, whole numbers, labels as 0 and 1 with a very rare one, and a column that never changes."""
    rng = np.random.default_rng(seed)
    labels = np.eye(3)[rng.choice(3, rows, p=[0.7, 0.29, 0.01])]
    numbers = [rng.normal(size=(rows, 2)), rng.exponential(size=rows), rng.integers(0, 4, rows)]
    return np.column_stack([*numbers, labels, np.ones(rows)])


def learned(method, x, seed=1, **params):
    return core._fit_pattern(method, core.check_pattern(method, "anomaly", params), x, seed, 1)


@pytest.fixture
def machines(tmp_path):
    """Two kinds of usual rows. In row 5 of each kind the link between load and heat is that of the other kind."""
    rng, n = np.random.default_rng(2), 1200
    second = np.arange(n) % 2 == 1
    load = rng.normal(0, 1, n)
    heat = np.where(second, -1, 1) * load + rng.normal(0, 0.15, n)
    load[[4, 5]], heat[[4, 5]] = 2, [-2, 2]
    table = {"id": np.arange(1, n + 1), "load": load + 8 * second, "heat": heat + 8 * second}
    table |= {"wear": rng.exponential(1, n), "site": rng.choice(["a", "b"], n)}
    pl.DataFrame(table).write_csv(tmp_path / "machines.csv")
    project = lc.create(tmp_path / "p")
    project.add(tmp_path / "machines.csv")
    project.roles("machines", id="id")
    return project


# ---- the same answers as PyOD


@pytest.mark.parametrize("bins", [3, 10, 50])
def test_hbos_is_that_of_pyod_also_beyond_its_bars(bins):
    from pyod.models.hbos import HBOS

    x, new = matrix(), np.random.default_rng(3).normal(size=(300, 8)) * 4
    theirs, ours = HBOS(n_bins=bins).fit(x), learned("hbos", x, bins=bins)
    for rows in (x, new):
        np.testing.assert_allclose(
            core.predict_patterns(ours, rows), theirs.decision_function(rows), atol=1e-9
        )


def test_the_mixture_is_that_of_pyod():
    from pyod.models.gmm import GMM

    x, new = matrix(), matrix(seed=4)
    theirs = GMM(3, reg_covar=0.01, random_state=1).fit(x)
    ours = learned("gmm", x, kinds=3)
    np.testing.assert_allclose(core.predict_patterns(ours, new), theirs.decision_function(new), atol=1e-8)


@pytest.mark.parametrize("columns", [1, 4, 8])  # with 8, one never changes
def test_mcd_is_that_of_pyod_as_a_distance_and_not_its_square(columns):
    from pyod.models.mcd import MCD

    x, new = matrix()[:, :columns], matrix(seed=4)[:, :columns]
    theirs, ours = MCD(random_state=1).fit(x), learned("mcd", x)
    np.testing.assert_allclose(
        core.predict_patterns(ours, new) ** 2, theirs.decision_function(new), atol=1e-7
    )


def test_ecod_is_that_of_pyod_where_ten_rows_lie_as_far_out(monkeypatch):
    from pyod.models.ecod import ECOD

    x = matrix()
    theirs, ours = ECOD().fit(x).decision_scores_, core.predict_patterns(learned("ecod", x), x)
    ends = np.minimum(*(np.stack([(s * c[:, None] >= s * c).sum(axis=1) for c in x.T]) for s in (1, -1)))
    inside = (ends >= core.FEWEST_AVERAGED).all(axis=0)
    assert 0.8 < inside.mean() < 1
    assert np.abs(ours - theirs)[inside].max() < 0.05  # up to 400 steps in a column
    assert np.corrcoef(ours, theirs)[0, 1] > 0.98
    # Without the limit and the steps nothing is left between them.
    monkeypatch.setattr(core, "FEWEST_AVERAGED", 1)
    monkeypatch.setattr(core, "TAIL_STEPS", len(x))
    np.testing.assert_allclose(core.predict_patterns(learned("ecod", x), x), theirs, atol=1e-9)


def test_ecod_names_no_value_with_fewer_than_ten_rows_behind_it():
    x = matrix()
    for j, column in enumerate(learned("ecod", x)["columns"]):
        for side, sign in (("below", 1), ("above", -1)):
            for value, rows in zip(column[side]["values"], column[side]["rows"], strict=True):
                assert (sign * x[:, j] <= value).sum() == rows >= core.FEWEST_AVERAGED


# ---- what each is there for


def test_a_row_that_fits_none_of_two_kinds(machines):
    run = machines.find_unusual("machines", handle="4/1200", method="gmm", features=["load", "heat"])
    kinds = run["result"]["kinds"]
    assert {t["id"] for t in run["result"]["top"]} >= {5, 6}
    assert [k["rows"] for k in kinds["found"]] == pytest.approx([600, 600], abs=5)
    assert run["spec"]["params"] == {"kinds": 2} and len(kinds["tried"]) == core.MOST_KINDS
    why = {t["id"]: t["reasons"][0] for t in run["result"]["top"]}
    # What goes with the other column in this kind, not the middle of the table. The spread of a kind is kept from
    # getting too thin, which pulls it a little towards the middle.
    odd, usual = why[5], {"load": -2, "heat": 2}
    assert odd["usual"] == pytest.approx(usual[odd["column"]], abs=0.5) and odd["contribution"] > 5
    assert (np.array(run["result"]["stands_out"]["values"]) > -1e-9).all()
    plain = machines.find_unusual("machines", handle="4/1200", features=["load", "heat"])
    assert not {t["id"] for t in plain["result"]["top"]} & {5, 6}


def test_many_rows_that_are_wrong_in_the_same_way():
    rng, wrong = np.random.default_rng(0), 300
    x = rng.normal(size=(1500, 4))
    x[:, 1] = 0.95 * x[:, 0] + 0.3 * x[:, 1]
    x[:wrong] = rng.normal(size=(wrong, 4)) * 0.3 + [2.2, -2.2, 0, 0]

    def found(method):
        scores = core.predict_patterns(learned(method, x), x)
        return (np.argsort(-scores, kind="stable")[:wrong] < wrong).mean()

    assert found("mcd") > 0.95 and found("distance") < 0.5


def test_the_short_side_of_a_long_tail():
    rng, odd = np.random.default_rng(0), 20
    x = np.exp(rng.normal(size=(2000, 3)))
    x[:odd] = -0.5  # below everything, yet close to the average
    x = (x - x.mean(axis=0)) / x.std(axis=0)

    def found(method):
        scores = core.predict_patterns(learned(method, x), x)
        return (np.argsort(-scores, kind="stable")[:odd] < odd).mean()

    assert found("ecod") == 1 and found("distance") == 0


# ---- the way through the app


@pytest.mark.parametrize("method", METHODS)
def test_it_answers_and_explains_without_pyod(machines, tmp_path, method):
    run = machines.find_unusual("machines", method=method)
    found, folder = run["result"], machines.store.path / "runs" / run["id"]
    assert found["flagged"] == 12 and found["stands_out"]["rows"] == [t["row"] for t in found["top"]]
    assert len(found["stands_out"]["values"][0]) == len(found["stands_out"]["columns"]) == 4
    fitted = json.loads((folder / "model.json").read_text("utf-8"))
    scoring._check_model(fitted["model"], 5)
    machines.frame("machines").write_csv(tmp_path / "new.csv")
    code = """
import json, sys
sys.modules["pyod"] = sys.modules["numba"] = sys.modules["matplotlib"] = None
sys.path.insert(0, sys.argv[1])
import polars as pl, portable
scores, _ = portable.predict_pipeline(json.load(open(sys.argv[1] + "/model.json")), pl.read_csv(sys.argv[2]))
print(json.dumps(scores.tolist()))
"""
    said = subprocess.run(
        [sys.executable, "-c", code, str(folder), str(tmp_path / "new.csv")],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    own = patterns.learned_rows(machines.store, run)["answer"].to_numpy()
    np.testing.assert_allclose(json.loads(said), own, rtol=1e-9)
    row = found["top"][0]["id"]
    assert machines.explain_row(run, id=row)["unusual"]


@pytest.mark.parametrize("method", METHODS)
def test_a_damaged_model_is_refused(method):
    x = matrix()
    model = learned(method, x)
    scoring._check_model(model, 8)
    with pytest.raises((ValueError, KeyError)):
        scoring._check_model(model, 7)
    if model["kind"] == "tails":
        model["columns"][0]["below"]["values"].reverse()
    elif model["kind"] == "bins":
        model["edges"][0].reverse()
    else:
        model["whiten"] = model["whiten"][:-1]
    with pytest.raises(ValueError):
        scoring._check_model(model, 8)


def test_the_same_seed_gives_the_same_model():
    x = matrix()
    for method in METHODS:
        assert learned(method, x) == learned(method, x)


def test_it_says_what_does_not_work(machines, monkeypatch):
    with pytest.raises(core.PipelineError, match="kinds must be a whole number from 1 to 20"):
        machines.find_unusual("machines", method="gmm", params={"kinds": 0})
    with pytest.raises(core.PipelineError, match="has no setting bins"):
        machines.find_unusual("machines", method="ecod", params={"bins": 5})
    few = pl.DataFrame({f"c{i}": np.random.default_rng(i).normal(size=30) for i in range(8)})
    spec = {"features": few.columns, "prep": core.check_prep({}, few.columns), "model": "mcd", "seed": 1}
    with pytest.raises(core.PipelineError, match="needs 5 for each"):
        core.fit_patterns(few, {**spec, "task": "anomaly", "params": {}, "threads": 1, "share": 0.1})
    monkeypatch.setattr(core, "pyod_missing", lambda: "This method needs PyOD, which is not installed.")
    with pytest.raises(core.PipelineError, match="needs PyOD"):
        machines.find_unusual("machines", method="ecod")
    assert machines.find_unusual("machines")["result"]["flagged"] == 12
