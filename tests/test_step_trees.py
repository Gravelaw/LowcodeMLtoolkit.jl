"""Trees that learn the chance of each step of time, so that effects may change over time."""

import json

import numpy as np
import polars as pl
import pytest
from fastapi.testclient import TestClient

import lowcodeml as lc
from lowcodeml import portable as core
from lowcodeml import registry
from lowcodeml.portable import PipelineError
from lowcodeml.scoring import check_fitted
from lowcodeml.serve import create_app

STATE = [{"kind": "number", "name": f"x{i}"} for i in range(4)]
TIMES = [2.0, 4.0, 6.0, 8.0, 10.0]


def made(kind: str, rows: int, seed: int):
    """Inputs, what was watched, when it really happens, and the real chance that it has not happened by a time.
    "cross": half of the rows wear out late, the others fail early or not for long."""
    rng = np.random.default_rng(seed)
    x = rng.normal(size=(rows, 4))
    x[:, 0] = rng.random(rows) < 0.5
    if kind == "cross":
        shape = np.where(x[:, 0] == 1, 3.0, 0.6)
        scale = np.where(x[:, 0] == 1, 9.0, 12.8) * np.exp(-0.3 * x[:, 1])
    else:
        shape = np.full(rows, 1.3)
        scale = 10 * np.exp(-0.5 * x[:, 0] - 0.3 * x[:, 1] + 0.2 * x[:, 2])
    lasts, lost = scale * rng.exponential(size=rows) ** (1 / shape), rng.uniform(2, 16, rows)
    real = np.column_stack([np.minimum(lasts, lost), lasts <= lost, np.full(rows, np.nan)])
    truth = np.column_stack([np.exp(-((t / scale) ** shape)) for t in TIMES])
    return x.astype(np.float32), real, lasts, truth


def folds(rows: int):
    part = np.random.default_rng(1).integers(0, 3, rows)
    return lambda k: [(part != i, part == i) for i in range(k)]


def learned(x, real, **params):
    settings = core.check_model("step_trees", "survival", params)
    return core._fit_steps(settings, x, real, STATE, 0, 2, folds(len(x)), TIMES[0])


def left(model, x):
    return core._steps_over_time(model, core.predict_model(model, x), TIMES)[:, 1:]


@pytest.mark.parametrize("kind", ["cross", "constant"])
def test_it_beats_cox_where_effects_turn_around_and_hardly_loses_elsewhere(kind):
    brier, bias = [], []
    for seed in range(4):
        x, real, _, _ = made(kind, 2000, seed)
        new, _, lasts, truth = made(kind, 20_000, seed + 100)
        cox = core.fit_model("cox", "survival", {"alpha": 1.0}, x, real, STATE, 0, 1)
        core._settle(cox, x, real, None)
        usual = core._over_time(cox["curve"], core.predict_model(cox, new), TIMES)[:, 1:]
        said, still = left(learned(x, real), new), lasts[:, None] > np.array(TIMES)
        brier.append([((s - still) ** 2).mean() for s in (said, usual)])
        bias.append((said - truth).mean(axis=0))
    ours, theirs = np.mean(brier, axis=0)
    assert ours < theirs - 0.01 if kind == "cross" else ours < theirs + 0.01
    assert np.abs(np.mean(bias, axis=0)).max() < 0.03


def test_all_lines_of_a_row_stay_together(monkeypatch):
    """Column 3 names the row. No row that a model is asked about while it is checked was learned from."""
    x, real, _, _ = made("cross", 400, 0)
    x[:, 3] = np.arange(400)
    learned_from, seen = [], []
    fit, ask = core.fit_model, core.predict_model

    def fitting(name, task, params, lines, *rest, **more):
        learned_from.append(set(lines[:, 3]))
        return {**fit(name, task, params, lines, *rest, **more), "number": len(learned_from) - 1}

    def asking(model, lines):
        if "number" in model:
            seen.append((model["number"], set(lines[:, 3])))
        return ask(model, lines)

    monkeypatch.setattr(core, "fit_model", fitting)
    monkeypatch.setattr(core, "predict_model", asking)
    learned(x, real)
    checked = [(n, rows) for n, rows in seen if n > 0]
    assert len(learned_from) == 4 and len(checked) == 3
    assert all(not rows & learned_from[n] for n, rows in checked)
    assert set().union(*(rows for _, rows in checked)) == set(range(400))


def test_the_steps_hold_what_was_watched():
    real = np.array([[1, 1], [2, 1], [2, 0], [3, 1], [3.5, 0], [4, 1], [9, 0]], dtype=float)
    real = np.column_stack([real, np.full(7, np.nan)])
    moments, place = core._time_steps(real, 2)
    assert moments.tolist() == [1, 2, 3, 4] and place[1] == 1 and place[3] == 2 and 0 < place[0] < 1
    who, step, what, part, low, high = core._in_steps(real, moments, place)
    assert np.bincount(who).tolist() == [1, 1, 1, 2, 2, 2, 2]
    assert what.sum() == 4 and part[who == 6].tolist() == [1, 1]
    lost = part[(who == 4) & (step == 1)]  # watched until 3.5: as far as the event at 3
    assert lost == pytest.approx(place[2] - 1)
    ended = what > 0  # between the moment before and its own
    assert low[ended] == pytest.approx([0, place[0], 0, place[2] - 1])
    assert high[ended] == pytest.approx([place[0], 1, place[2] - 1, 1])
    assert (low[~ended] == part[~ended]).all() and (high[~ended] == part[~ended]).all()
    # A row lost before anything happened says nothing.
    early = np.vstack([real, [0.5, 0, np.nan]])
    assert 7 not in core._in_steps(early, *core._time_steps(early, 2))[0]


def test_a_step_in_which_many_were_lost_keeps_its_pace():
    """One step, a steady pace of 1.4 and 0.6 for two outcomes, and nearly half of the rows lost within the step."""
    rng = np.random.default_rng(0)
    first, second = rng.exponential(1 / 1.4, 20_000), rng.exponential(1 / 0.6, 20_000)
    lost = rng.uniform(0, 1, 20_000)
    time = np.minimum(np.minimum(first, second), lost)
    codes = np.where(time == first, 1, np.where(time == second, 2, 0))
    edge = np.linspace(0, 1, 101)
    high = np.where(codes > 0, edge[np.minimum(np.searchsorted(edge, time), 100)], time)
    low = np.where(codes > 0, high - 0.01, time)
    none = np.zeros((20_000, 3))
    _, shifts = core._fit_step_curve(none, codes, np.zeros(20_000, int), low, high, 1)
    over = np.exp(shifts[0])
    assert np.log1p(over.sum()) == pytest.approx(2, rel=0.03)
    assert over[0] / over.sum() == pytest.approx(0.7, abs=0.02)


def test_many_rows_get_fewer_steps_and_few_events_a_hint(monkeypatch):
    x, real, _, _ = made("cross", 300, 0)
    monkeypatch.setattr(core, "MOST_STEPS_ROWS", 1500)
    model = learned(x, real, steps=20)
    assert 5 <= model["steps"] < 20 and any("too much memory" in n for n in model["notes"])
    assert any("Cox regression" in n for n in learned(x[:100], real[:100])["notes"])
    with pytest.raises(PipelineError, match="steps must be a whole number from 5 to 40"):
        core.check_model("step_trees", "survival", {"steps": 4})


def table(rows: int, seed: int, sold: bool = False) -> pl.DataFrame:
    x, real, _, _ = made("cross", rows, seed)
    end = np.where(real[:, 1] == 1, "broke", "running")
    if sold:
        gone = np.random.default_rng(seed).random(rows) < 0.4
        end = np.where(gone & (real[:, 1] == 0), "sold", end)
    kind = np.where(x[:, 0] == 1, "wears out", "fails early")
    inputs = {"kind": kind, "load": x[:, 1].round(3), "heat": x[:, 2].round(3)}
    return pl.DataFrame({"id": np.arange(rows), **inputs, "years": real[:, 0].round(3), "end": end})


def project(folder, **options):
    folder.mkdir()
    table(1500, 0, options.pop("sold", False)).write_csv(folder / "parts.csv")
    p = lc.create(folder / "p", task="survival")
    p.add(folder / "parts.csv")
    p.roles("parts", id="id", years="target", end="event")
    p.split("parts", positive="broke", **options)
    return p


@pytest.fixture(scope="module")
def parts(tmp_path_factory):
    p = project(tmp_path_factory.mktemp("steps") / "a")
    return p, p.train("cox", at=3), p.train("step_trees", at=3)


def test_its_run_is_like_any_other(parts, tmp_path):
    p, cox, run = parts
    assert run["summary"]["brier_by_time"]["mean"] < cox["summary"]["brier_by_time"]["mean"] - 0.01
    assert run["curves"]["calibration"] and run["curves"]["over_time"]
    assert run["explanation"]["permutation"][0]["feature"] == "kind"
    assert {g["feature"] for g in run["explanation"]["gain"]} <= {"kind", "load", "heat"}
    json.dumps(run, allow_nan=False)
    said = p.partial_dependence(run["id"], "kind")
    chance = {q["label"] if "label" in q else q["value"]: q["prediction"] for q in said["points"]}
    assert chance["fails early"] > chance["wears out"] + 0.15  # by 3 years
    why = p.explain_row(run["id"], row=3)
    assert any("change over time" in n for n in why["notes"])
    assert why["start"] + sum(c["contribution"] for c in why["contributions"]) == pytest.approx(why["total"])
    p.predict(run["id"], "parts", tmp_path / "said.csv", output="both")
    out = pl.read_csv(tmp_path / "said.csv")
    assert out.columns == ["id", "years_risk", "end_by_3", "years_median"]
    # The later question turns the order around, which no other model can say.
    fitted = json.loads((p.store.path / "runs" / run["id"] / "model.json").read_text(encoding="utf-8"))
    assert fitted["format"] == core.CORRECTED
    two = pl.DataFrame({"kind": ["wears out", "fails early"], "load": [0.0, 0.0], "heat": [0.0, 0.0]})
    late = core.chances_at(fitted, two, [2.0, 11.0])
    assert late[0, 0] > late[1, 0] and late[0, 1] < late[1, 1]


def test_registered_and_served_it_says_the_same(parts, tmp_path):
    p, _, run = parts
    p.register(run["id"], "parts")
    rows = table(20, 7).drop("years", "end")
    rows.write_csv(tmp_path / "new.csv")
    p.predict(run["id"], tmp_path / "new.csv", tmp_path / "said.csv", output="both")
    said = pl.read_csv(tmp_path / "said.csv").to_dicts()
    client = TestClient(create_app(registry.resolve(p.store, "parts@1")))
    for row, want in zip(rows.to_dicts(), said, strict=True):
        assert client.post("/v1/predict", json={"rows": [row]}).json()["predictions"][0] == pytest.approx(
            want
        )


def test_a_damaged_file_is_refused(parts):
    p, _, run = parts
    text = (p.store.path / "runs" / run["id"] / "model.json").read_text(encoding="utf-8")
    check_fitted(json.loads(text))
    for change in ({"steps": 3}, {"codes": [0, 2]}, {"shifts": [[0.0]]}, {"slope": -1.0}):
        fitted = json.loads(text)
        fitted["model"] |= change
        with pytest.raises(PipelineError, match="damaged"):
            check_fitted(fitted)


def test_several_outcomes_get_chances_that_add_up(tmp_path):
    p = project(tmp_path / "b", sold=True, ended_by="sold")
    with pytest.raises(PipelineError, match="step_trees"):
        p.train("cox", at=5)
    run = p.train("step_trees", at=5)
    assert "risk_only" not in run["spec"]["event"] and run["spec"]["event"]["ended_by"] == ["sold"]
    assert run["summary"]["brier_by_time"]["mean"] < run["baseline"]["brier_by_time"]["mean"] - 0.005
    found = run["curves"]["calibration"]
    off = np.average(np.subtract(found["predicted"], found["observed"]), weights=found["rows"])
    assert abs(off) < 0.03
    fitted = json.loads((p.store.path / "runs" / run["id"] / "model.json").read_text(encoding="utf-8"))
    assert fitted["model"]["codes"] == [0, 1, 2]
    p.predict(run["id"], "parts", tmp_path / "out.csv", output="both")
    assert "end_by_5" in pl.read_csv(tmp_path / "out.csv").columns
    # In a stack or a search with other models it can only say who comes first, as they do.
    both = p.train("stack", params={"models": "cox+step_trees"})
    assert set(both["summary"]) == {"concordance", "concordance_uno"}
    assert any("compare the trees" in n for n in both["notes"])


def test_its_settings_can_be_searched(tmp_path):
    p = project(tmp_path / "c")
    run = p.train("step_trees", at=3, params={"n_estimators": 60}, grid={"steps": [6, 12]})
    assert {t["params"]["steps"] for t in run["trials"]} == {6, 12}
