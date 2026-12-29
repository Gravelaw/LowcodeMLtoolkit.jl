"""A number compared with the others of its own group, learned from the rows to learn from (FE-14 of the specs)."""

import json
import subprocess
import sys

import numpy as np
import polars as pl
import pytest
from fastapi.testclient import TestClient

import lowcodeml as lc
from lowcodeml import data, insight, registry, renames, store_files
from lowcodeml import portable as core
from lowcodeml.portable import PipelineError
from lowcodeml.scoring import Scorer
from lowcodeml.serve import create_app

NAME = "hb compared within hospital"
PREP = {"columns": {"hb": {"against": "hospital"}}}


def visits(rows=600, seed=1):
    """Each hospital measures on a level of its own, and only the distance from it matters."""
    rng = np.random.default_rng(seed)
    place = rng.integers(0, 12, rows)
    away = rng.normal(0, 1, rows)
    hb = 12 + rng.normal(0, 6, 12)[place] + away
    ill = rng.random(rows) < 1 / (1 + np.exp(-3 * away))
    frame = pl.DataFrame(
        {"hospital": [f"H{p}" for p in place], "hb": hb, "age": rng.normal(50, 9, rows), "ill": ill}
    )
    blank = pl.Series(rng.random(rows))
    return frame.with_columns(
        hb=pl.when(blank < 0.05).then(None).otherwise(pl.col("hb")),
        hospital=pl.when(blank > 0.97).then(None).otherwise(pl.col("hospital")),
    )


@pytest.fixture(scope="module")
def ward(tmp_path_factory):
    folder = tmp_path_factory.mktemp("ward")
    visits().write_csv(folder / "visits.csv")
    p = lc.create(folder / "project", task="classification")
    p.add(folder / "visits.csv")
    p.roles("visits", ill="target")
    p.split("visits")
    return p


def by_hand(rows, smoothing):
    """The rule in words."""
    known = [r["hb"] for r in rows if r["hb"] is not None]
    overall = sum(known) / len(known)

    def average(group):
        own = [r["hb"] for r in rows if r["hospital"] == group and group is not None and r["hb"] is not None]
        return (sum(own) + smoothing * overall) / (len(own) + smoothing) if own else overall

    return average


@pytest.mark.parametrize("smoothing", [0, 10])
def test_the_new_column_is_the_distance_from_the_average_of_the_group(smoothing):
    df = visits()
    learn = np.arange(df.height) % 3 > 0
    prep = {"columns": {"hb": {"against": "hospital", "against_rows": smoothing}}}
    state = core.fit_prep(df, ["hospital", "hb"], {**prep, "numeric_missing": "keep"}, "lightgbm", learn)
    names = core.prep_names(state)
    assert names == ["hospital", "hb", NAME]  # the number itself stays
    average = by_hand(df.filter(pl.Series(learn)).to_dicts(), smoothing)
    new = pl.DataFrame({"hospital": ["elsewhere", None, "H1"], "hb": [3.0, 4.0, None], "ill": [True] * 3})
    whole = pl.concat([df.select(new.columns), new])
    x, unseen = core.apply_prep(whole, state)
    want = [
        np.nan if r["hb"] is None else r["hb"] - average(r["hospital"]) for r in whole.iter_rows(named=True)
    ]
    np.testing.assert_allclose(x[:, 2] + state[-1]["center"], want, rtol=1e-9)
    assert unseen["hospital"] == 1  # a later new group gets the average of all, and that is said

    line = core.fit_prep(df, ["hospital", "hb"], prep, "logistic", learn)
    x = core.apply_prep(whole, line)[0][:, -1] * line[-1]["spread"] + line[-1]["center"]
    np.testing.assert_allclose(x, np.nan_to_num(want), atol=1e-9)  # a blank is no distance


def test_a_row_that_is_not_learned_from_changes_no_average():
    df = visits()
    learn = np.arange(df.height) % 5 > 0
    other = df.with_columns(hb=pl.when(pl.Series(learn)).then(pl.col("hb")).otherwise(-1000.0))
    states = [core.fit_prep(d, ["hospital", "hb"], PREP, "logistic", learn) for d in (df, other)]
    assert states[0] == states[1]


def test_groups_can_be_whole_numbers_and_there_can_be_too_many(monkeypatch):
    monkeypatch.setattr(core, "MOST_GROUPS", 2)
    df = pl.DataFrame({"shop": [7, 7, 7, 8, 8, 9], "sold": [1.0, 2, 3, 10, 12, 50]})
    prep = {"columns": {"sold": {"against": "shop", "against_rows": 0}}}
    state = core.fit_prep(df, ["sold", "shop"], prep, "lightgbm")
    assert state[-1]["levels"] == ["7", "8"] and state[-1]["other"]
    new = pl.DataFrame({"shop": [7, 8, 9, 10], "sold": [2.0, 11, 13, 13]})
    x, unseen = core.apply_prep(new, state)
    np.testing.assert_allclose(x[:, -1] + state[-1]["center"], [0, 0, 0, 0], atol=1e-12)
    assert unseen == {"shop": 1}  # 9 was in training, only without an average of its own


@pytest.mark.parametrize("model", ["logistic", "lightgbm", "random_forest", "svm", "neural_network"])
def test_every_model_learns_more_from_the_distance(ward, model):
    plain = ward.train(model, features=["hb", "age"], prep={})
    run = ward.train(model, features=["hb", "age"], prep=PREP)
    auc = [r["summary"]["roc_auc"]["mean"] for r in (plain, run)]
    assert auc[1] > auc[0] + 0.05
    # The group is no column of the model, and yet every new row needs it.
    assert run["spec"]["features"] == ["hb", "age", "hospital"] and "hospital" in run["spec"]["inputs"]
    told = {c["column"]: c for c in run["preparation"]["columns"]}
    assert told["hospital"]["did"] == "dropped: it only says which rows are compared"


def test_one_row_a_file_http_and_an_export_agree(ward, tmp_path):
    run = ward.train("logistic", features=["hb", "age"], prep=PREP)
    rows = visits(40, seed=5).drop("ill").with_columns(hospital=pl.col("hospital").replace("H3", "new"))
    rows.write_csv(tmp_path / "new.csv")
    answers = ward.predict(run, tmp_path / "new.csv", tmp_path / "out.csv", output="probability")
    assert any("hospital: " in n and "never seen" in n for n in answers["notes"])
    [column] = answers["columns"]
    whole = pl.read_csv(tmp_path / "out.csv")[column].to_numpy()

    folder = ward.store.path / "runs" / run["id"]
    scorer = Scorer(folder)
    one = [scorer.values(rows[i : i + 1])[0] for i in range(rows.height)]
    np.testing.assert_allclose(one, whole, rtol=1e-12)
    ward.register(run, "m")
    with TestClient(create_app(registry.version_folder(ward.store, "m", 1))) as client:
        said = client.post("/v1/predict", json={"rows": rows.to_dicts()}).json()["predictions"]
        np.testing.assert_allclose([r["ill_probability"] for r in said], whole, rtol=1e-9)
        lacking = client.post("/v1/predict", json={"rows": rows.drop("hospital").to_dicts()})
        assert lacking.status_code == 422 and "hospital" in lacking.text
    ward.add(tmp_path / "new.csv")
    ward.export(run, tmp_path / "export", score_table="new", output="probability")
    (tmp_path / "export" / "lowcodeml.py").write_text("raise ImportError")
    done = subprocess.run([sys.executable, "run.py"], cwd=tmp_path / "export", capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr
    found = pl.read_csv(tmp_path / "export" / "predictions.csv")
    np.testing.assert_allclose(found[found.columns[-1]], whole, rtol=1e-9)


def test_the_folds_learn_their_own_averages(ward):
    """What the scores rest on: the averages come from the other folds alone."""
    run = ward.train("logistic", features=["hb"], prep=PREP)
    folder = ward.store.path / "runs" / run["id"]
    model = json.loads((folder / "model.json").read_text())
    assert model["format"] == core.CORRECTED  # an app from before must refuse it
    dev = store_files.read(ward.store.path / "splits" / run["split"] / "dev")
    average = by_hand(dev.to_dicts(), 10)
    entry = model["prep"][-1]
    np.testing.assert_allclose(entry["values"][2:], [average(g) for g in entry["levels"]])


def test_groups_kept_apart_by_the_split_are_said(tmp_path):
    visits().drop_nulls("hospital").write_csv(tmp_path / "visits.csv")
    p = lc.create(tmp_path / "project", task="classification")
    p.add(tmp_path / "visits.csv")
    p.roles("visits", ill="target", hospital="group")
    p.split("visits")
    run = p.train("logistic", prep=PREP)
    assert any("only repeats 'hb'" in n for n in run["notes"])
    assert any("only repeats 'hb'" in n for n in p.preview_prep("logistic", PREP)["notes"])


def test_what_cannot_be_compared_is_refused(ward):
    for own, words in (
        ({"hb": {"against": "clinic"}}, "no such column"),
        ({"hb": {"against": "hb"}}, "the name of another column"),
        ({"hb": {"against": "ill"}}, "that is the target"),
        ({"hospital": {"against": "age"}}, "holds no numbers"),
        ({"hb": {"against": "hospital", "against_rows": -1}}, "a whole number from 0"),
    ):
        with pytest.raises(PipelineError, match=words):
            ward.train("logistic", prep={"columns": own})


def test_explanations_and_the_same_again(ward):
    run = ward.train("lightgbm", features=["hb", "age"], prep=PREP)
    shown = ward.preview_prep("logistic", PREP, features=["hb", "age"])
    [one] = shown["against"]
    assert one["group"] == "hospital" and len(one["groups"]) == 12 and one["smoothing"] == 10
    pushes = insight.explain_rows(ward.store, run["id"])
    assert {f["feature"] for f in pushes["features"]} >= {"hb", "hospital"}
    # The settings of a run can be used as they stand, with or without the group as an input.
    again = ward.train("lightgbm", features=["hb", "age"], prep=run["spec"]["prep"])
    assert again["summary"]["roc_auc"] == run["summary"]["roc_auc"]
    both = ward.train("lightgbm", features=["hb", "age", "hospital"], prep=run["spec"]["prep"])
    assert "only_groups" not in both["spec"]["prep"]["columns"].get("hospital", {})


def test_a_direction_holds_for_the_distance_too(ward):
    run = ward.train("lightgbm", features=["hb", "age"], prep=PREP, directions={"hb": "up"})
    grid = pl.DataFrame({"hb": np.linspace(-5, 30, 60), "age": 50.0, "hospital": "H2"})
    answers = Scorer(ward.store.path / "runs" / run["id"]).values(grid)
    assert (np.diff(answers) >= -1e-12).all() and np.ptp(answers) > 0.1


def test_similar_rows_can_use_the_distance(ward):
    run = ward.find_groups("visits", features=["hb", "age"], groups=3, prep=PREP)
    assert run["spec"]["features"] == ["hb", "age", "hospital"]


def test_a_new_name_of_the_group_is_followed():
    entry = {"roles": {}, "steps": [], "prep": PREP}
    steps = [{"op": "rename", "names": {"hospital": "clinic"}}]
    out = renames.follow(entry, steps, ["hospital", "hb"])
    assert out["prep"]["columns"] == {"hb": {"against": "clinic"}}


def test_a_saved_preparation_goes_without_a_group_that_is_not_there(ward, tmp_path, user_folder):
    prep = {"columns": {"hb": {"against": "hospital", "against_rows": 5}, "age": {"bins": 4}}}
    ward.save_for_all("preparation", "by hospital", table="visits", prep=prep)
    visits(300, seed=2).drop("hospital").write_csv(tmp_path / "other.csv")
    p = lc.create(tmp_path / "project", task="classification")
    p.add(tmp_path / "other.csv")
    p.roles("other", ill="target")
    p.split("other")
    run = p.train("logistic", prep="by hospital")
    assert run["spec"]["prep"]["columns"] == {"age": {"bins": 4}}
    [note] = [n for n in run["notes"] if "compares" in n]
    assert note.endswith("other has no column hospital, so hb is not compared.")
    kept = data.set_prep(p.store, "other", "by hospital")
    assert "hb" not in json.dumps(kept)
    assert (
        ward.train("logistic", prep="by hospital")["spec"]["prep"]["columns"]["hb"] == prep["columns"]["hb"]
    )


def test_a_hospital_that_is_only_compared_can_be_refused_when_it_is_new(ward):
    run = ward.train("logistic", features=["hb", "age"], prep={**PREP, "new_labels": "refuse"})
    model = json.loads((ward.store.path / "runs" / run["id"] / "model.json").read_text())
    [entry] = [s for s in model["prep"] if s["kind"] == "against"]
    assert entry["refuses"] and core.format_of(model) == core.MEANT
    rows = pl.DataFrame({"hb": [12.0, 12.0], "age": [50.0, 50.0], "hospital": ["H1", "elsewhere"]})
    assert core.rows_with_new_labels(model, rows, refused=True)["hospital"].tolist() == [False, True]
    core.refuse_new_labels(model, rows.head(1))
    with pytest.raises(PipelineError, match="hospital"):
        core.refuse_new_labels(model, rows)


def test_numbers_that_stand_for_labels_have_no_average(tmp_path):
    rng = np.random.default_rng(0)
    pl.DataFrame(
        {
            "hospital": rng.choice(["a", "b"], 300),
            "ward": rng.integers(1, 5, 300),
            "ill": rng.random(300) < 0.5,
        }
    ).write_csv(tmp_path / "t.csv")
    p = lc.create(tmp_path / "project", task="classification")
    p.add(tmp_path / "t.csv")
    p.roles("t", ill="target")
    p.names("t", ward={"kind": "labels"})
    p.split("t")
    prep = {"columns": {"ward": {"against": "hospital"}}}
    with pytest.raises(PipelineError, match="'ward' stand for labels or steps"):
        p.train("logistic", prep=prep)
    with pytest.raises(PipelineError, match="'ward' stand for labels or steps"):
        p.preview_prep("logistic", prep=prep)
    assert p.train("logistic", prep=prep, meanings="off")["id"]


def test_exact_decimals_are_compared_too(tmp_path):
    visits().with_columns(pl.col("hb").cast(pl.Decimal(10, 2))).write_parquet(tmp_path / "visits.parquet")
    p = lc.create(tmp_path / "project", task="classification")
    p.add(tmp_path / "visits.parquet")
    p.roles("visits", ill="target")
    p.split("visits")
    run = p.train("logistic", prep=PREP)
    fitted = json.loads((p.store.path / "runs" / run["id"] / "model.json").read_text())
    assert [s["name"] for s in fitted["prep"] if s["kind"] == "against"] == [NAME]
