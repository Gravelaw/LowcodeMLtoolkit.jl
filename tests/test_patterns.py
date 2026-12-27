"""Groups of similar rows and unusual rows: right answers, honest warnings, and every step after the search."""

import json

import numpy as np
import polars as pl
import pytest
from fastapi.testclient import TestClient
from sklearn.ensemble import IsolationForest
from sklearn.metrics import adjusted_rand_score
from sklearn.mixture import GaussianMixture
from test_export import execute

import lowcodeml as lc
from lowcodeml import PipelineError, actions, registry, store_files
from lowcodeml import portable as core
from lowcodeml.cli import main
from lowcodeml.scoring import Scorer, score_file
from lowcodeml.serve import create_app
from lowcodeml.stream import FileSource, JsonlSink, run_stream

SAID = {"meant_for": "planning", "not_meant_for": "single people", "contact": "Ada"}  # for the card

ROWS = 600


def shoppers(seed: int = 0) -> tuple[pl.DataFrame, np.ndarray]:
    """Three clear kinds of customers. Customer 7 spends far too much."""
    rng = np.random.default_rng(seed)
    kind = rng.choice(3, ROWS, p=[0.5, 0.3, 0.2])
    spend = np.array([20, 60, 120])[kind] + rng.normal(0, 6, ROWS)
    spend[6] = 900
    table = pl.DataFrame(
        {
            "id": np.arange(1, ROWS + 1),
            "spend": spend.round(2),
            "visits": (np.array([2, 12, 5])[kind] + rng.normal(0, 1, ROWS)).round(2),
            "basket": (np.array([10, 30, 80])[kind] + rng.normal(0, 3, ROWS)).round(2),
            "city": np.where(rng.random(ROWS) < 0.8, np.array(["Oslo", "Rome", "Lima"])[kind], "Paris"),
            "member": np.where(rng.random(ROWS) < 0.4, "yes", "no"),
            "joined": pl.Series(np.datetime64("2024-01-01") + rng.integers(0, 365, ROWS)).cast(pl.Date),
        }
    )
    return table, kind


@pytest.fixture
def shop(tmp_path):
    shoppers()[0].write_csv(tmp_path / "shoppers.csv")
    p = lc.create(tmp_path / "shop")
    p.add(tmp_path / "shoppers.csv")
    p.roles("shoppers", id="id")
    return p


@pytest.fixture
def groups(shop):
    return shop.find_groups("shoppers", 3, features=["spend", "visits", "city"])


@pytest.fixture
def unusual(shop):
    return shop.find_unusual("shoppers")


def answers(p, run) -> pl.DataFrame:
    return store_files.read(p.store.path / "runs" / run["id"] / "rows")


# ---- the methods


@pytest.mark.parametrize("method", ["kmeans", "gaussian_mixture"])
def test_known_groups_are_found(shop, method):
    run = shop.find_groups("shoppers", 3, method=method, features=["visits", "basket", "city"])
    assert adjusted_rand_score(shoppers()[1], answers(shop, run)["answer"]) > 0.95
    sizes = [g["rows"] for g in run["result"]["groups"]]
    assert sizes == sorted(sizes, reverse=True) and sum(sizes) == ROWS
    assert run["summary"]["stability"]["mean"] > 0.9
    assert run["summary"]["silhouette"]["mean"] > run["result"]["shuffled_silhouette"]
    first = run["result"]["groups"][0]["traits"]
    assert any("city is Oslo" in t for t in first) and any("visits is low" in t for t in first)


def test_the_number_of_groups_is_chosen_and_every_trial_is_kept(shop):
    run = shop.find_groups("shoppers", features=["visits", "basket"])
    assert run["spec"]["params"]["groups"] == 3
    assert [t["groups"] for t in run["trials"]] == list(range(2, 11))
    assert [t["groups"] for t in run["trials"] if t["chosen"]] == [3]


def test_noise_gets_a_warning(tmp_path):
    rng = np.random.default_rng(3)
    pl.DataFrame(rng.normal(size=(500, 5)), schema=list("abcde")).write_csv(tmp_path / "noise.csv")
    p = lc.create(tmp_path / "p")
    p.add(tmp_path / "noise.csv")
    run = p.find_groups("noise", 4)
    assert "clearer than in shuffled data" in " ".join(run["notes"]) or "groups change" in " ".join(
        run["notes"]
    )


def test_scores_equal_the_libraries():
    from scipy.spatial.distance import mahalanobis
    from sklearn.covariance import LedoitWolf

    x = np.random.default_rng(0).normal(size=(400, 4)) @ np.array(
        [[1, 0.5, 0, 0], [0, 1, 0, 0], [0, 0, 2, 1], [0, 0, 0, 1.0]]
    )
    forest = core._fit_pattern("isolation_forest", {"trees": 50, "rows_per_tree": 256}, x, 3, 1)
    theirs = IsolationForest(n_estimators=50, max_samples=256, random_state=3).fit(x)
    np.testing.assert_allclose(core.predict_patterns(forest, x), -theirs.score_samples(x), rtol=1e-12)

    distance = core.predict_patterns(core._fit_pattern("distance", {}, x, 0, 1), x)
    found = LedoitWolf().fit(x)
    expected = [mahalanobis(row, found.location_, found.precision_) for row in x]
    np.testing.assert_allclose(distance, expected, rtol=1e-9)

    mixture = core._fit_pattern("gaussian_mixture", {"groups": 3}, x, 5, 1)
    same = GaussianMixture(3, reg_covar=0.01, n_init=3, max_iter=300, random_state=5).fit(x)
    ours, order = core.predict_patterns(mixture, x), np.argsort(-np.bincount(same.predict(x)), kind="stable")
    np.testing.assert_allclose(ours, same.predict_proba(x)[:, order], atol=1e-9)


@pytest.mark.parametrize("method", core.PATTERNS)
def test_a_row_gets_the_same_answer_alone_and_in_a_batch(tmp_path, method):
    # Four times the customers, because one method needs 2,000 rows.
    pl.concat([shoppers(seed)[0] for seed in range(4)]).with_columns(
        id=pl.int_range(1, 4 * ROWS + 1)
    ).write_csv(tmp_path / "shoppers.csv")
    shop = lc.create(tmp_path / "large")
    shop.add(tmp_path / "shoppers.csv")
    shop.roles("shoppers", id="id")
    if core.PATTERNS[method]["task"] == "clustering":
        run = shop.find_groups("shoppers", 3, method=method)
    else:
        run = shop.find_unusual("shoppers", method=method)
    fitted = json.loads((shop.store.path / "runs" / run["id"] / "model.json").read_text("utf-8"))
    table = shop.frame("shoppers")
    batch, _ = core.predict_pipeline(fitted, table)
    for i in (0, 6, 599, 4 * ROWS - 1):
        np.testing.assert_array_equal(core.predict_pipeline(fitted, table[i])[0][0], batch[i])


@pytest.mark.parametrize("method", ["distance", "isolation_forest"])
def test_an_impossible_value_is_flagged_with_its_reason(shop, method):
    run = shop.find_unusual("shoppers", 0.02, method=method)
    found = run["result"]
    row = next(t for t in found["top"] if t["id"] == 7)
    assert row["reasons"][0]["column"] == "spend" and row["reasons"][0]["value"] == 900
    assert found["flagged"] == 12 and sum(found["scores"]["counts"]) == ROWS
    above = [
        c
        for c, e in zip(found["scores"]["counts"], found["scores"]["edges"], strict=False)
        if e >= found["threshold"]
    ]
    assert sum(above) == found["flagged"]  # the limit is the edge of a bar
    why = shop.explain_row(run, id=7)
    assert why["unusual"] and why["reasons"][0]["column"] == "spend"
    assert why["score"] == pytest.approx(row["score"], abs=1e-12)


# ---- before the search


def test_roles_decide_which_columns_count(shop):
    shop.roles("shoppers", city="target", member="ignore")
    run = shop.find_groups("shoppers", 3)
    assert run["spec"]["features"] == ["spend", "visits", "basket", "joined"]
    assert any("'city' is the column to predict" in n for n in run["notes"])


def test_test_rows_stay_out(tmp_path, split):
    active = split.store.manifest()["active_split"]["id"]
    store_files.find(split.store.path / "splits" / active / "test").unlink()
    run = split.find_groups("people", 3)
    assert run["rows"] == 320 and run["split"] == active and "left" not in run["spec"]["inputs"]
    dev = store_files.read(split.store.path / "splits" / active / "dev")
    locked = next(i for i in range(400) if i not in set(dev["__row"]))
    odd = split.find_unusual("people")
    with pytest.raises(PipelineError, match="learned from"):
        split.explain_row(odd, row=locked + 1)
    split.export(run, tmp_path / "out")
    done = execute(tmp_path / "out")
    assert done.returncode == 0, done.stdout + done.stderr


def test_wrong_settings_say_what_to_do(shop):
    for call, words in (
        (lambda: shop.find_groups("shoppers", 1), "from 2 to 50"),
        (lambda: shop.find_groups("shoppers", method="distance"), "Use one of: kmeans"),
        (lambda: shop.find_groups("shoppers", features=["nope"]), "No column named nope"),
        (lambda: shop.find_unusual("shoppers", 0.7), "below 0.5"),
        (lambda: shop.find_unusual("shoppers", prep={"numeric_missing": "keep"}), "Fill missing numbers"),
        (lambda: shop.find_unusual("shoppers", params={"trees": 5}, method="isolation_forest"), "from 10 to"),
    ):
        with pytest.raises(PipelineError, match=words):
            call()


def test_columns_without_values_or_differences(tmp_path):
    n = 60
    flat = pl.DataFrame({"same": [1] * n, "blank": [None] * n, "x": np.arange(n) % 7 * 1.5})
    flat.write_csv(tmp_path / "flat.csv")
    p = lc.create(tmp_path / "p")
    p.add(tmp_path / "flat.csv")
    assert p.find_groups("flat", 2, features=["same", "blank", "x"])["rows"] == n
    assert p.find_unusual("flat", features=["same", "blank", "x"])["result"]["flagged"] >= 1
    with pytest.raises(PipelineError, match="nothing to find"):
        p.find_groups("flat", 2, features=["same"])
    with pytest.raises(PipelineError, match="only 7 different rows"):
        p.find_groups("flat", 9, features=["x"])


# ---- after the search


def test_questions_that_need_a_target_are_refused(shop, groups):
    for call in (
        lambda: shop.final_evaluation(groups),
        lambda: shop.slices(groups, "city"),
        lambda: shop.compare(groups, groups),
        lambda: shop.largest_errors(groups),
        lambda: shop.partial_dependence(groups, "spend"),
    ):
        with pytest.raises(PipelineError, match="has no target"):
            call()
    with pytest.raises(PipelineError, match="read their profile"):
        shop.explain_row(groups, row=1)


def test_new_rows_and_steps(shop, tmp_path):
    shop.steps(
        "shoppers",
        [
            {"op": "filter", "formula": "spend < 500"},
            {"op": "derive", "name": "per_visit", "formula": "spend / max(visits, 1)"},
        ],
    )
    run = shop.find_groups("shoppers", 3, features=["per_visit", "visits"])
    assert run["rows"] == ROWS - 1
    out = shop.predict(run, tmp_path / "shoppers.csv", tmp_path / "out.csv", output="both")
    assert out["columns"] == ["id", "group", "group_distance"] and out["rows"] == ROWS
    scored = pl.read_csv(tmp_path / "out.csv").filter(pl.col("id") != 7)
    assert scored["group"].to_list() == answers(shop, run)["answer"].to_list()


def test_kept_as_a_table(shop, groups, unusual):
    made = shop.save_result(groups, "kinds")
    assert made["rows"] == ROWS and made["added"] == ["group", "group_distance"]
    assert shop.store.table_entry("kinds")["roles"] == {"id": "id"}
    assert shop.frame("kinds")["group"].dtype == pl.String  # a name, not an amount
    assert shop.summarize("kinds", "group", value="spend", how="mean")["groups"] == 3
    assert shop.save_result(unusual, "odd")["added"] == ["unusual", "unusual_score"]
    assert shop.query("SELECT count(*) AS n FROM odd WHERE unusual")["n"][0] == 6
    with pytest.raises(PipelineError, match="already a table"):
        shop.save_result(groups, "odd")


def test_versions_gates_and_drift(shop, groups, unusual, tmp_path):
    shop.register(groups, "kinds", **SAID)
    gates = {g["gate"]: g["passed"] for g in registry.gates(shop.store, "kinds", 1)}
    assert gates == {
        "intact": True,
        "says what it is for": True,
        "stable": True,
        "clearer than in shuffled data": True,
        "clearer than one cloud": True,
    }
    shop.promote("kinds", 1, by="sam", reason="first")
    shop.register(shop.find_groups("shoppers", 4), "kinds")
    assert not {g["gate"]: g["passed"] for g in registry.gates(shop.store, "kinds", 2)}[
        "same meaning as production"
    ]
    card = (shop.store.path / "models" / "kinds" / "0001" / "CARD.md").read_text("utf-8")
    assert "no accuracy to report" in card and "Group 1" in card

    assert shop.drift("kinds", "shoppers", min_rows=100)["prediction"]["psi"] == pytest.approx(0)
    shoppers()[0].filter(pl.col("city") == "Rome").write_csv(tmp_path / "rome.csv")
    assert shop.drift("kinds", tmp_path / "rome.csv", min_rows=100)["prediction"]["status"] == "alert"
    shop.register(unusual, "odd")
    assert shop.drift("odd@1", "shoppers", min_rows=100)["prediction"]["status"] == "ok"

    shop.predict(groups, tmp_path / "shoppers.csv", tmp_path / "scored.csv")
    trace = registry.lineage(shop.store, tmp_path / "scored.csv")
    assert trace["split"] is None and trace["registered"][0]["model"] == "kinds"


def test_http_and_stream(shop, groups, unusual, tmp_path):
    rows = (
        shoppers()[0]
        .select("id", "spend", "visits", "basket", "city", "member", pl.col("joined").cast(pl.String))
        .to_dicts()
    )
    for run, name in ((groups, "kinds"), (unusual, "odd")):
        shop.register(run, name)
        client = TestClient(create_app(shop.store.path / "models" / name / "0001"))
        found = client.post("/v1/predict", json={"rows": rows[:7]}).json()["predictions"]
        if name == "odd":
            assert [r["unusual"] for r in found] == [False] * 6 + [True]
        else:
            assert [r["group"] for r in found] == answers(shop, groups)["answer"][:7].to_list()
        assert client.get("/v1/schema").json()["task"] == run["task"]
    (tmp_path / "in.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows[:20]))
    scorer = registry.OpenBundle(shop.store.path / "models" / "odd" / "0001").scorer
    source = FileSource(tmp_path / "in.jsonl", tmp_path / "at.json")
    run_stream(
        scorer, source, JsonlSink(tmp_path / "out.jsonl"), JsonlSink(tmp_path / "bad.jsonl"), follow=False
    )
    assert len((tmp_path / "out.jsonl").read_text().splitlines()) == 20


def test_reasons_travel_with_a_registered_model(shop, groups, unusual, tmp_path):
    shop.register(unusual, "odd")
    shop.register(groups, "kinds")
    run = shop.explain_row(unusual, id=7)
    assert shop.explain_row("odd@1", id=7) == run

    odd = Scorer(registry.resolve(shop.store, "odd@1"))
    out = score_file(odd, tmp_path / "shoppers.csv", tmp_path / "out.csv", output="both", reasons=2)
    assert out["columns"][-2:] == ["reason_1", "reason_2"]
    first = pl.read_csv(tmp_path / "out.csv").filter(pl.col("id") == 7)["reason_1"][0]
    assert first.startswith(f"{run['reasons'][0]['column']} = ") and "(usual: " in first

    row = shoppers()[0].filter(pl.col("id") == 7).with_columns(pl.col("joined").cast(pl.String)).to_dicts()
    client = TestClient(create_app(shop.store.path / "models" / "odd" / "0001"))
    found = client.post("/v1/explain", json={"rows": row}).json()["explanations"][0]
    assert found["unusual"] and found["score"] == pytest.approx(run["score"])
    assert found["reasons"][0]["column"] == run["reasons"][0]["column"]
    assert client.post("/v1/explain", json={"rows": row, "outcome": "x"}).status_code == 422

    client = TestClient(create_app(shop.store.path / "models" / "kinds" / "0001"))
    assert client.post("/v1/explain", json={"rows": row}).status_code == 422
    with pytest.raises(PipelineError, match="read their profile"):
        shop.predict(groups, tmp_path / "shoppers.csv", tmp_path / "no.csv", reasons=2)
    assert not (tmp_path / "no.csv").exists()
    for ask in (shop.importance, shop.explain_rows, shop.shap_values):
        with pytest.raises(PipelineError, match="has no target"):
            ask("odd@1")


@pytest.mark.parametrize("kind", ["groups", "unusual"])
def test_an_export_repeats_the_result(shop, tmp_path, kind, request):
    run = request.getfixturevalue(kind)
    shop.export(run, tmp_path / "out", score_table="shoppers", output="both")
    done = execute(tmp_path / "out")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "identical to the original" in done.stdout and "stability" in done.stdout


def test_a_damaged_forest_is_refused(shop):
    run = shop.find_unusual("shoppers", method="isolation_forest", params={"trees": 10})
    fitted = json.loads((shop.store.path / "runs" / run["id"] / "model.json").read_text("utf-8"))
    fitted["model"]["trees"][0]["left"][0] = 10**6
    with pytest.raises(PipelineError, match="damaged"):
        core.predict_pipeline(fitted, shop.frame("shoppers"))


def test_command_line(shop, capsys):
    folder = ["-p", str(shop.store.path)]
    assert main(["groups", "shoppers", "--groups", "3", "--save", "kinds", *folder]) == 0
    assert "Group 1:" in (said := capsys.readouterr().out) and "Kept as table 'kinds'" in said
    assert main(["unusual", "shoppers", "--share", "0.02", *folder]) == 0
    assert "id 7: spend = 900" in capsys.readouterr().out
    assert main(["explain", "2", "--id", "7", *folder]) == 0
    assert "unusual" in capsys.readouterr().out
    assert main(["runs", *folder]) == 0
    assert "stability" in capsys.readouterr().out


def test_same_seed_same_answer(shop):
    first, second = (shop.find_groups("shoppers", 3) for _ in range(2))
    read = [(shop.store.path / "runs" / r["id"] / "model.json").read_bytes() for r in (first, second)]
    assert read[0] == read[1] and first["summary"] == second["summary"]


# ---- a preparation that suits groups, and how much of each group comes back


def tailed(rows: int = 1500) -> tuple[pl.DataFrame, np.ndarray]:
    """Four kinds of customers whose money and orders have long tails."""
    rng = np.random.default_rng(0)
    kind = rng.integers(0, 4, rows)
    money, orders = (np.log(np.array(m)[kind]) for m in ([20, 20, 150, 150], [2, 14, 2, 14]))
    return pl.DataFrame(
        {
            "money": np.exp(money + rng.normal(0, 0.45, rows)),
            "orders": np.exp(orders + rng.normal(0, 0.45, rows)),
        }
    ), kind


@pytest.fixture
def search(tmp_path):
    p = lc.create(tmp_path / "search")

    def add(name, table):
        table.write_csv(tmp_path / f"{name}.csv")
        p.add(tmp_path / f"{name}.csv")
        return p

    return add


PLAIN = {"transform": "none", "outliers": "keep"}


def test_long_tails_do_not_decide_the_groups(search, capsys):
    table, kind = tailed()
    p = search("tails", table)
    plain, usual = p.find_groups("tails", 4, prep=PLAIN), p.find_groups("tails", 4)
    match = [adjusted_rand_score(kind, answers(p, r)["answer"]) for r in (plain, usual)]
    assert match[1] > 0.85 and match[1] > match[0] + 0.1
    assert "in money and orders may decide the groups" in " ".join(plain["notes"])
    assert usual["result"]["prepared"]["tails"] == ["money", "orders"]
    assert "may decide the groups" not in " ".join(usual["notes"])
    assert main(["groups", "tails", "--groups", "4", "-p", str(p.store.path)]) == 0
    assert "Long tails pulled in for: money and orders." in capsys.readouterr().out
    # The same table on a log scale has no long tails, so there is nothing to warn about.
    search("logs", table.select(pl.all().log()))
    assert "may decide the groups" not in " ".join(p.find_groups("logs", 4, prep=PLAIN)["notes"])


def test_a_few_impossible_rows_do_not_become_a_group(search):
    rng = np.random.default_rng(1)
    kind = rng.integers(0, 3, 900)
    x = np.array([[0, 0], [8, 0], [0, 8]])[kind] + rng.normal(size=(900, 2))
    x[:3, 0] = 1e5
    p = search("odd", pl.DataFrame(x, schema=["a", "b"]))
    assert p.find_groups("odd", prep=PLAIN)["result"]["groups"][-1]["rows"] == 3
    run = p.find_groups("odd")
    assert adjusted_rand_score(kind, answers(p, run)["answer"]) > 0.95
    assert run["result"]["apart"] == []  # three rows are not a group


def test_a_small_group_far_away_is_named_when_limits_may_hide_it(search):
    rng = np.random.default_rng(2)
    kind = rng.choice(3, 2000, p=[0.485, 0.485, 0.03])
    a, b = np.array([0, 5, 2.5])[kind], np.array([0, 0, 40])[kind]
    table = pl.DataFrame({"a": a + rng.normal(size=2000), "b": b + rng.normal(size=2000)})
    p, small = search("shops", table), int((kind == 2).sum())
    run = p.find_groups("shops", 2)
    assert run["result"]["apart"] == [{"column": "b", "rows": small, "share": small / 2000}]
    assert f"{small} rows" in run["notes"][0] and "keep far values" in run["notes"][0]
    kept = p.find_groups("shops", 3, prep=PLAIN)
    assert kept["result"]["groups"][-1]["rows"] == small and kept["result"]["apart"] == []
    assert kept["result"]["long_tails"] == []  # or the next note would send people back


def test_every_group_says_how_much_of_it_comes_back(search):
    rng = np.random.default_rng(3)
    kind = rng.integers(0, 3, 900)
    x = np.array([[0, 0], [9, 0], [0, 9]])[kind] + rng.normal(size=(900, 2))
    p = search("three", pl.DataFrame(x, schema=["a", "b"]))
    run = p.find_groups("three", 3)
    assert len(run["folds"]) == 20 and all(g["comes_back"] >= 0.95 for g in run["result"]["groups"])
    assert all(0 < g["comes_back_lowest"] <= g["comes_back"] for g in run["result"]["groups"])
    # Round groups of noise that nobody should rely on. The check before production says which ones.
    p = search("noise", pl.DataFrame(rng.normal(size=(500, 5)), schema=list("abcde")))
    run = p.find_groups("noise", 6)
    weak = [g["group"] for g in run["result"]["groups"] if g["comes_back"] < 0.6]
    assert weak and f"group {weak[0]} (" in " ".join(run["notes"])
    p.register(run, "noise")
    gate = next(g for g in registry.gates(p.store, "noise", 1) if g["gate"] == "stable")
    assert not gate["passed"] and f"group {weak[0]} by" in gate["detail"]
    card = (p.store.path / "models" / "noise" / "0001" / "CARD.md").read_text("utf-8")
    assert "do not rely on it" in card


def test_overlap_of_groups():
    first, second = np.array([1, 1, 1, 1, 2, 2]), np.array([2, 2, 2, 1, 1, 1])
    assert core._came_back(first, second, 3, 2) == [3 / 4, 2 / 3, None]


# ---- how many rows can be checked, and known cases


def payments(rows: int = 1200) -> pl.DataFrame:
    """Payments with 30 cases of fraud. Two out of three stand out, and `blocked` is only known afterwards."""
    rng = np.random.default_rng(5)
    fraud = np.zeros(rows, dtype=int)
    fraud[rng.choice(rows, 30, replace=False)] = 1
    x = rng.normal(size=(rows, 3))
    x[np.flatnonzero(fraud)[:20]] += 6
    return pl.DataFrame(x, schema=["a", "b", "c"]).with_columns(
        fraud=pl.Series(fraud), blocked=pl.Series(fraud * 1.0 + rng.normal(0, 0.1, rows))
    )


def test_known_cases_check_the_result_and_never_change_it(search, capsys):
    p = search("pay", payments())
    abc = ["a", "b", "c"]
    plain = p.find_unusual("pay", handle="20/1000", features=abc)
    # The known column stays out, also when it is named as an input.
    run = p.find_unusual("pay", handle=(20, 1000), features=[*abc, "fraud"], known="fraud=1")
    both = [(p.store.path / "runs" / r["id"] / "model.json").read_bytes() for r in (plain, run)]
    assert both[0] == both[1] and answers(p, plain).equals(answers(p, run))
    assert plain["result"] == run["result"] and plain["known"] is None
    assert any("'fraud' holds the known cases and was left out" in n for n in run["notes"])
    known = run["known"]
    real = payments()["fraud"].to_numpy() == 1
    flagged = answers(p, run)["answer"].to_numpy() >= run["spec"]["threshold"]
    assert (known["known"], known["found"], known["flagged"]) == (30, int((real & flagged).sum()), 24)
    assert known["low"] < known["share_found"] < known["high"]
    assert "precision" not in known and "pr_auc" not in known  # nobody checked the others
    again = p.find_unusual(
        "pay", 0.02, features=abc, known={"column": "fraud", "value": 1}, rest_checked=True
    )
    assert again["known"]["precision"] == known["found"] / 24 and again["known"]["pr_auc"] > 0.5
    assert again["known"]["result_number"] == 2 and "result 2 checked" in " ".join(again["notes"])

    p.register(run, "watch")
    card = (p.store.path / "models" / "watch" / "0001" / "CARD.md").read_text("utf-8")
    assert f"{known['found']} of your 30 known cases (fraud = 1)" in card
    call = ["unusual", "pay", "--handle", "20/1000", "--known", "fraud=1", "-p", str(p.store.path)]
    assert main(call) == 0 and "of your 30 known cases" in capsys.readouterr().out


def test_an_input_that_gives_known_cases_away_is_named(search):
    p = search("pay", payments())
    run = p.find_unusual("pay", known="fraud=1")
    assert run["known"]["gives_away"] == ["blocked"] and "fraud" not in run["spec"]["features"]
    p.steps("pay", [{"op": "derive", "name": "double", "formula": "fraud * 2"}])
    run = p.find_unusual("pay", features=["a", "double"], known="fraud=1")
    assert run["spec"]["features"] == ["a"] and any("made from 'fraud'" in n for n in run["notes"])


def test_few_known_cases_give_counts_only(search):
    few = payments().with_columns(
        kind=pl.when(pl.int_range(pl.len()) < 4).then(pl.lit("theft")).otherwise(None)
    )
    p = search("few", few)
    known = p.find_unusual("few", known="kind=theft", rest_checked=True)["known"]
    assert known["known"] == 4 and not {"share_found", "precision", "pr_auc"} & set(known)


def test_the_range_of_the_share_found_holds():
    from lowcodeml.patterns import share_range

    rng, right = np.random.default_rng(0), 0
    for found in rng.binomial(50, 0.6, 1000):
        low, high = share_range(int(found), 50)
        right += low <= 0.6 <= high
    assert 920 <= right <= 980
    assert share_range(14, 20) == pytest.approx((0.481, 0.855), abs=0.001)


def test_wrong_ways_to_ask_for_rows_to_check(shop):
    for options, words in (
        ({"handle": "20"}, "two whole numbers"),
        ({"handle": "600/1000"}, "fewer than half"),
        ({"handle": "20/1000", "share": 0.1}, "not both"),
        ({"known": "city"}, "such as fraud=1"),
        ({"known": "nope=1"}, "No column named nope"),
        ({"known": "city=Bern"}, "No row has city = Bern"),
        ({"rest_checked": True}, "Name the column"),
    ):
        with pytest.raises(PipelineError, match=words):
            shop.find_unusual("shoppers", **options)


def test_scoring_says_how_many_rows_there_are_to_check(shop, unusual, tmp_path):
    for output in ("label", "probability", "both"):
        out = shop.predict(unusual, tmp_path / "shoppers.csv", tmp_path / f"{output}.csv", output=output)
        assert out["notes"][0] == "Flagged 6 of 600 rows; you planned 6."


# ---- names


def test_names_go_everywhere_and_are_offered_again(shop, tmp_path, capsys):
    columns = ["spend", "visits", "basket"]
    first = shop.find_groups("shoppers", 3, features=columns)
    assert all(g["suggested"] for g in first["result"]["groups"])
    assert "offered" not in first["result"]["groups"][0]
    shop.predict(first, tmp_path / "shoppers.csv", tmp_path / "plain.csv", run_key="a")
    assert pl.read_csv(tmp_path / "plain.csv").columns == ["id", "group"]
    shop.name_groups(first, {1: "small baskets", 3: "big  baskets"}, {3: "Call them in March."})
    named = shop.predict(first, tmp_path / "shoppers.csv", tmp_path / "plain.csv", run_key="a")
    assert named["unchanged"] is False and named["columns"] == ["id", "group", "group_name"]
    words = {1: "small baskets", 2: "Group 2", 3: "big baskets"}
    scored = pl.read_csv(tmp_path / "plain.csv")
    assert [words[g] for g in scored["group"]] == scored["group_name"].to_list()

    # A version keeps the names it was registered with, over HTTP and after a rollback too.
    shop.register(first, "kinds")
    shop.name_groups(first, {2: "regulars"})
    shop.register(first, "kinds")
    row = shoppers()[0].head(40).with_columns(pl.col("joined").cast(pl.String)).to_dicts()
    middle = next(i for i, g in enumerate(scored["group"].head(40)) if g == 2)
    for version, expected in ((1, "Group 2"), (2, "regulars")):
        folder = registry.resolve(shop.store, f"kinds@{version}")
        assert registry.verify(folder)["gap"] == 0
        found = TestClient(create_app(folder)).post("/v1/predict", json={"rows": [row[middle]]}).json()
        assert found["predictions"][0]["group_name"] == expected
    card = (registry.resolve(shop.store, "kinds@2") / "CARD.md").read_text("utf-8")
    assert "Group 2, regulars" in card and "Call them in March." in card
    made = shop.save_result(first, "named")
    assert made["added"] == ["group", "group_name", "group_distance"]
    shop.export(first, tmp_path / "out", score_table="shoppers", output="both")
    done = execute(tmp_path / "out")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "group_name" in pl.read_csv(tmp_path / "out" / "predictions.csv").columns

    # Another seed and another method find the same rows, so they are offered the names. A person takes them.
    folder = ["-p", str(shop.store.path)]
    for method in ("kmeans", "gaussian_mixture"):
        again = shop.find_groups("shoppers", 3, features=columns, seed=7, method=method)
        groups = again["result"]["groups"]
        assert {g["offered"]["name"] for g in groups} == {"small baskets", "regulars", "big baskets"}
        assert not any("name" in g for g in groups)
        shop.name_groups(again, offered=True)
        before = answers(shop, first).rename({"answer": "old"}).join(answers(shop, again), on=core.ROW)
        now = {g["group"]: g["name"] for g in again_groups(shop, again)}
        words[2] = "regulars"
        same = [words[o] == now[n] for o, n in zip(before["old"], before["answer"], strict=True)]
        assert np.mean(same) > 0.95
    assert main(["name-groups", "1", "2=", "--note", "1=Many of them", *folder]) == 0
    assert again_groups(shop, first)[1].get("name") is None and "Many of them" in capsys.readouterr().out


def again_groups(p, run):
    from lowcodeml.training import get_run

    return get_run(p.store, run["id"])["result"]["groups"]


def test_names_that_cannot_be_used(shop, groups, unusual):
    for run, names, notes, words in (
        (groups, {1: "loyal", 2: " Loyal "}, None, "cannot both be named"),
        (groups, {1: "group 2"}, None, "is another group"),
        (groups, {9: "x"}, None, "no group 9"),
        (groups, {1: "x" * 61}, None, "at most 60"),
        (groups, None, {1: "a note"}, "a name first"),
        (groups, None, None, "Give a group number"),
        (unusual, {1: "x"}, None, "Only groups"),
    ):
        with pytest.raises(PipelineError, match=words):
            shop.name_groups(run, names, notes)
    with pytest.raises(PipelineError, match="No group resembles"):
        shop.name_groups(groups, offered=True)


# ---- rows unlike their neighbours, and results side by side


def crossed(rows: int = 4000) -> pl.DataFrame:
    """Two far groups with twelve rows alone between them. Rows 1 to 12 are nobody's neighbours."""
    rng = np.random.default_rng(4)
    x = rng.normal(size=(rows, 2)) + np.where(rng.random(rows) < 0.5, -12, 12)[:, None]
    x[:12] = rng.uniform(-3, 3, (12, 2))
    kind = np.where(x[:, 0] > 0, "right", "left")
    return pl.DataFrame({"id": np.arange(1, rows + 1), "a": x[:, 0], "b": x[:, 1], "side": kind})


def test_neighbours_equal_the_library_and_keep_no_row():
    from sklearn.neighbors import LocalOutlierFactor
    from threadpoolctl import threadpool_limits

    x = crossed().select("a", "b").to_numpy()
    model = core._fit_pattern("neighbours", {"neighbours": 50}, x, 3, 1)
    assert model == core._fit_pattern("neighbours", {"neighbours": 50}, x, 3, 4)
    assert min(model["rows"]) >= 10 and len(model["centers"]) <= 200
    centers = np.array(model["centers"])
    assert not (centers[:, None] == x).all(axis=2).any()
    theirs = LocalOutlierFactor(n_neighbors=model["neighbours"], novelty=True).fit(centers)
    scores = core.predict_patterns(model, x)
    np.testing.assert_allclose(scores, -theirs.score_samples(x), rtol=1e-9)
    with threadpool_limits(4):
        np.testing.assert_array_equal(core.predict_patterns(model, x), scores)
    for i in (0, 77):
        assert core.predict_patterns(model, x[i : i + 1])[0] == scores[i]


def test_rows_between_groups_and_results_side_by_side(search, tmp_path, capsys, monkeypatch):
    p = search("two", crossed())
    p.roles("two", id="id")
    far = p.find_unusual("two", handle="12/4000", features=["a", "b"])
    near = p.find_unusual("two", handle="12/4000", features=["a", "b"], method="neighbours")
    ids = {t["id"] for t in near["result"]["top"]}
    between = set(range(1, 13))
    assert len(ids & between) >= 10 and len({t["id"] for t in far["result"]["top"]} & between) <= 3
    assert any("no single row" in n for n in near["notes"]) and any(
        "between two groups" in n for n in near["notes"]
    )

    both = p.compare_unusual(far, near)
    assert both["id"] == "id" and [r["flagged"] for r in both["runs"]] == [12, 12]
    assert (
        both["flagged_by_any"] == 24 - both["flagged_by_all"] and len(both["top"]) == both["flagged_by_any"]
    )
    for row in both["top"]:
        assert any(row["flagged"]) and all(
            (place <= 12) == flag for place, flag in zip(row["places"], row["flagged"], strict=True)
        )
    assert main(["unusual-side-by-side", "1", "2", "-p", str(p.store.path)]) == 0
    assert "flagged_by_all" in capsys.readouterr().out
    with pytest.raises(PipelineError, match="two or three different"):
        p.compare_unusual(near, near)
    p.steps("two", [{"op": "filter", "formula": "a < 100"}])
    with pytest.raises(PipelineError, match="not about the same rows"):
        p.compare_unusual(near, p.find_unusual("two", features=["a", "b"]))

    # One row at a time over HTTP, in a file and in a stream: the same score.
    p.register(near, "odd")
    folder = registry.resolve(p.store, "odd@1")
    p.predict(near, tmp_path / "two.csv", tmp_path / "out.csv", output="both", reasons=1)
    scored = pl.read_csv(tmp_path / "out.csv")
    rows = crossed().head(3).to_dicts()
    client = TestClient(create_app(folder))
    for i, row in enumerate(rows):
        one = client.post("/v1/predict", json={"rows": [row]}).json()["predictions"][0]
        assert one["unusual_score"] == scored["unusual_score"][i]
    (tmp_path / "in.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    run_stream(
        registry.OpenBundle(folder).scorer, FileSource(tmp_path / "in.jsonl", tmp_path / "at.json"),
        JsonlSink(tmp_path / "said.jsonl"), JsonlSink(tmp_path / "bad.jsonl"), follow=False,
    )  # fmt: skip
    said = [json.loads(line) for line in (tmp_path / "said.jsonl").read_text().splitlines()]
    assert (
        scored["unusual_score"][0] in said[0].values()
        or scored["unusual_score"][0] in said[0].get("prediction", {}).values()
    )
    p.export(near, tmp_path / "exported", score_table="two", output="both")
    done = execute(tmp_path / "exported")
    assert done.returncode == 0, done.stdout + done.stderr

    # A large file gets reasons for flagged rows only.
    monkeypatch.setattr(core, "SMALL", 1000)
    p.predict(near, tmp_path / "two.csv", tmp_path / "large.csv", output="both", reasons=1)
    large = pl.read_csv(tmp_path / "large.csv")
    assert large.filter("unusual")["reason_1"].equals(scored.filter("unusual")["reason_1"])
    assert large.filter(~pl.col("unusual"))["reason_1"].null_count() == large.height - 12


def test_usual_among_neighbours_is_told_in_the_values_of_the_column(search):
    table = crossed().with_columns(
        when=pl.date(2024, 1, 1) + pl.duration(days=pl.when(pl.col("a") > 0).then(300).otherwise(0)),
        big=(pl.col("a") / 4 + 5).exp(),
    )
    table = table.with_columns(
        side=pl.when(pl.int_range(pl.len()) == 20).then(pl.lit("none")).otherwise("side")
    )
    p = search("told", table)
    p.roles("told", id="id")
    prep = {"transform": "auto"}
    run = p.find_unusual("told", method="neighbours", features=["big", "when", "side"], prep=prep)
    row = next(i for i, v in enumerate(table["a"]) if v > 11)
    found = {r["column"]: r["usual"] for r in p.explain_row(run, id=row + 1)["reasons"]}
    around = table.filter(pl.col("a") > 0)["big"]
    assert around.min() < found["big"] < around.max() and found["side"] == "right"
    assert found["when"] == "2024-10-27"


def test_too_few_rows_for_neighbours(shop):
    with pytest.raises(PipelineError, match="At least 2,000"):
        shop.find_unusual("shoppers", method="neighbours")


def test_the_curve_can_be_undone():
    values = np.random.default_rng(0).normal(size=200)
    for lam in (-1.5, 0.0, 0.4, 2.0, 2.7):
        power = {"shift": 0.3, "unit": 2.0, "lambda": lam}
        np.testing.assert_allclose(core._unbend(core._bend(values, power), power), values, atol=1e-9)


# ---- rows that stand for more than one


def surveyed(tmp_path, repeated=False):
    """Three kinds of people; the third kind was asked too seldom, so each of them stands for more."""
    rng = np.random.default_rng(8)
    kind = rng.choice(3, 900, p=[0.5, 0.35, 0.15])
    table = pl.DataFrame(
        {
            "id": np.arange(900),
            "age": np.array([25.0, 45, 70])[kind] + rng.normal(0, 3, 900),
            "trips": np.array([9.0, 2, 5])[kind] + rng.normal(0, 0.6, 900),
            "city": np.where(rng.random(900) < 0.8, np.array(["Oslo", "Rome", "Lima"])[kind], "Paris"),
            "since": pl.Series([19_000 + 100 * int(k) for k in kind], dtype=pl.Int32).cast(pl.Date),
            "stands_for": np.where(kind == 2, 4, rng.choice([1, 2], 900)),
        }
    )
    if repeated:
        table = table.select(pl.exclude("stands_for").repeat_by("stands_for").explode())
        table = table.with_columns(id=pl.int_range(pl.len()))
    name = "repeated" if repeated else "people"
    table.write_csv(tmp_path / f"{name}.csv")
    p = lc.create(tmp_path / name / "project")
    p.add(tmp_path / f"{name}.csv")
    p.roles(name, id="id", **({} if repeated else {"stands_for": "weight"}))
    return p, table


# The preparation does not count by weights, so plain numbers in similar units are compared here.
PLAIN = {"transform": "none", "outliers": "keep"}


def test_weights_give_the_groups_of_repeated_rows(tmp_path):
    p, table = surveyed(tmp_path)
    run = p.find_groups("people", 3, prep=PLAIN)
    assert "stands_for" not in run["spec"]["features"] and run["spec"]["weight"] == "stands_for"
    assert any("Each row counts by 'stands_for'" in n for n in run["notes"])
    told = {c["text"]: c["level"] for c in p.summary(run)["cautions"]}
    assert next(level for text, level in told.items() if "Each row counts by" in text) == "know"
    many, _ = surveyed(tmp_path, repeated=True)
    same = many.find_groups("repeated", 3, prep=PLAIN)
    ours, theirs = answers(p, run)["answer"], answers(many, same)["answer"]
    assert ours.repeat_by(table["stands_for"]).explode().to_list() == theirs.to_list()
    for mine, other in zip(run["result"]["groups"], same["result"]["groups"], strict=True):
        assert mine["share"] == pytest.approx(other["share"]) and mine["rows"] < other["rows"]
        assert mine["traits"] == other["traits"]
    for mine, other in zip(run["result"]["columns"], same["result"]["columns"], strict=True):
        if mine["kind"] == "number":
            for a, b in zip(mine["groups"], other["groups"], strict=True):
                assert a["difference"] == pytest.approx(b["difference"])
                assert a["value"] == (
                    b["value"] if isinstance(b["value"], str) else pytest.approx(b["value"])
                )
        else:
            assert mine["overall"]["share"] == pytest.approx(other["overall"]["share"])

    # Only proportions matter.
    p.steps("people", [{"op": "derive", "name": "tenth", "formula": "stands_for / 10"}])
    p.roles("people", stands_for="ignore", tenth="weight")
    again = p.find_groups("people", 3, prep=PLAIN)
    a, b = (
        json.loads((p.store.path / "runs" / r["id"] / "model.json").read_text("utf-8"))["model"]["centers"]
        for r in (run, again)
    )
    np.testing.assert_allclose(a, b, rtol=1e-9)


def test_the_number_of_groups_is_tried_with_weights(tmp_path):
    p, _ = surveyed(tmp_path)
    run = p.find_groups("people", features=["age", "trips"])
    assert [t["groups"] for t in run["trials"] if t["chosen"]] == [3] and run["spec"][
        "weight"
    ] == "stands_for"


def test_other_methods_refuse_weights_and_can_go_on_without(tmp_path, capsys):
    p, _ = surveyed(tmp_path)
    for find in (
        lambda **o: p.find_groups("people", 3, method="gaussian_mixture", **o),
        lambda **o: p.find_unusual("people", **o),
        lambda **o: p.find_unusual("people", method="isolation_forest", **o),
    ):
        with pytest.raises(PipelineError, match="Groups with k-means can"):
            find()
        run = find(learn_weight=False)
        assert "weight" not in run["spec"] and any("counted the same" in n for n in run["notes"])
    folder = ["-p", str(p.store.path)]
    assert main(["groups", "people", "--groups", "3", "--no-weight", *folder]) == 0
    assert "counted the same" in capsys.readouterr().out
    with pytest.raises(PipelineError, match="cannot also be an input"):
        p.find_groups("people", 3, features=["age", "stands_for"])
    p.steps("people", [{"op": "derive", "name": "less", "formula": "stands_for - 1"}])
    p.roles("people", stands_for="ignore", less="weight")
    with pytest.raises(PipelineError, match="are zero"):
        p.find_groups("people", 3)


def test_weighted_groups_downstream(tmp_path):
    """New rows need no weight. Where a file has one, drift counts by it."""
    p, table = surveyed(tmp_path)
    run = p.find_groups("people", 3)
    table.drop("stands_for").write_csv(tmp_path / "new.csv")
    p.predict(run, tmp_path / "new.csv", tmp_path / "said.csv")
    assert pl.read_csv(tmp_path / "said.csv")["group"].to_list() == answers(p, run)["answer"].to_list()
    p.register(run, "kinds", meant_for="planning", not_meant_for="prices", contact="Ada")
    p.promote("kinds", 1, by="sam", reason="first")
    assert "of the weight" in (registry.resolve(p.store, "kinds@1") / "CARD.md").read_text("utf-8")
    assert p.drift("kinds", tmp_path / "people.csv", min_rows=100)["prediction"]["psi"] == pytest.approx(0)
    assert p.drift("kinds", tmp_path / "new.csv", min_rows=100)["prediction"]["psi"] > 0.05
    p.export(run, tmp_path / "out", score_table="people")
    done = execute(tmp_path / "out")
    assert done.returncode == 0, done.stdout + done.stderr


def test_each_id_counts_once_in_groups(tmp_path):
    """Patients with many visits weigh no more than patients with one, with and without rows set aside."""
    rng = np.random.default_rng(3)
    kind = rng.choice(3, 300, p=[0.5, 0.3, 0.2])
    visits = pl.DataFrame({"patient": np.arange(300), "kind": kind, "n": np.where(kind == 2, 6, 1 + kind)})
    visits = visits.select(pl.exclude("n").repeat_by("n").explode())
    kind = visits["kind"].to_numpy()
    table = visits.drop("kind").with_columns(
        age=np.array([25.0, 45, 70])[kind] + rng.normal(0, 3, len(kind)),
        trips=np.array([9.0, 2, 5])[kind] + rng.normal(0, 0.6, len(kind)),
        each=1 / pl.len().over("patient"),
        ill=rng.choice(["yes", "no"], len(kind)),
    )
    table.write_csv(tmp_path / "visits.csv")
    p = lc.create(tmp_path / "project")
    p.add(tmp_path / "visits.csv")
    p.roles("visits", patient="group", each="weight", ill="target")
    by_column = p.find_groups("visits", 3, prep=PLAIN)
    p.roles("visits", each_id_once=True)
    run = p.find_groups("visits", 3, prep=PLAIN)
    assert run["spec"]["once"] == "patient" and "each" not in run["spec"]["features"]
    assert any(n.startswith("Each 'patient' counts once") for n in run["notes"])
    assert answers(p, run)["answer"].equals(answers(p, by_column)["answer"])
    shares = [g["share"] for g in run["result"]["groups"]]
    assert shares == pytest.approx([g["share"] for g in by_column["result"]["groups"]])
    with pytest.raises(PipelineError, match="that let each 'patient' count once"):
        p.find_unusual("visits")
    p.register(run, "kinds")
    table.drop("each", "ill").write_csv(tmp_path / "new.csv")
    moved = p.drift("kinds@1", tmp_path / "new.csv")
    assert all(c["psi"] < 0.001 for c in moved["columns"] if c.get("psi") is not None)
    p.export(run, tmp_path / "exported")
    done = execute(tmp_path / "exported")
    assert done.returncode == 0, done.stdout + done.stderr
    actions.set_task(p.store, "classification")
    p.split("visits", "group", folds=3)
    apart = p.find_groups("visits", 3, prep=PLAIN)
    assert apart["split"] and apart["spec"]["once"] == "patient"
    p.export(apart, tmp_path / "exported_too")
    done = execute(tmp_path / "exported_too")
    assert done.returncode == 0, done.stdout + done.stderr
