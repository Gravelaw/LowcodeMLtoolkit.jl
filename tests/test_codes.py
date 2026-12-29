"""Names for codes: every chart and answer says the name, and no number changes."""

import json

import numpy as np
import polars as pl
import pytest
from test_borders import borders_file

import lowcodeml as lc
from lowcodeml import (
    PipelineError,
    chartmaker,
    codes,
    combine,
    dashboards,
    describe,
    overview,
    sql,
    stats,
    survival,
    visits,
)
from lowcodeml.chartkinds import KINDS

N = 1200
PHASE = {1: "First", 2: "Second look", 3: "Phase III"}
ARM = {0: "Placebo", 1: "Drug"}


@pytest.fixture
def project(tmp_path):
    rng = np.random.default_rng(3)
    phase, arm = rng.integers(1, 4, N), rng.integers(0, 2, N)
    pl.DataFrame(
        {
            "phase": phase,
            "arm": arm,
            "age": rng.normal(40, 9, N),
            "spent": 2.5 * phase + arm + rng.normal(100, 1, N),
            "size": rng.uniform(1, 2, N),
            "died": rng.integers(0, 2, N),
            "day": pl.Series(np.datetime64("2024-01-01") + rng.integers(0, 300, N)).cast(pl.Date),
        }
    ).write_parquet(tmp_path / "t.parquet")
    p = lc.create(tmp_path / "p")
    p.add(tmp_path / "t.parquet", "t")
    return p


def name_all(p, table="t"):
    codes.set_names(p.store, table, {"phase": PHASE, "arm": ARM, "died": {0: "Alive", 1: "Dead"}})


def numbers(value):
    """Every decimal of an answer. Whole numbers are left out, because labels can be numbers too."""
    if isinstance(value, dict):
        return [n for k, v in value.items() if k != "code" for n in numbers(v)]
    if isinstance(value, list | tuple):
        return [n for v in value for n in numbers(v)]
    return [round(value, 9)] if isinstance(value, float) else []


ASKED = {
    "line": {"across": "day:month", "colour": "phase"},
    "area": {"across": "day:month", "colour": "phase"},
    "slope": {"across": "day:month", "colour": "phase"},
    "bars": {"across": "phase"},
    "dot": {"across": "phase"},
    "beside": {"across": "phase", "colour": "arm"},
    "stacked": {"across": "phase", "colour": "arm"},
    "share": {"across": "phase", "colour": "arm"},
    "lean": {"across": "arm", "colour": "phase"},
    "heatmap": {"across": "phase", "colour": "arm"},
    "treemap": {"across": "phase", "colour": "arm"},
    "pie": {"across": "phase"},
    "donut": {"across": "phase"},
    "histogram": {"across": "age", "colour": "phase"},
    "curve": {"across": "age", "colour": "phase"},
    "cumulative": {"across": "age", "colour": "phase"},
    "box": {"across": "phase", "up": "spent"},
    "letters": {"across": "phase", "up": "spent"},
    "violin": {"across": "phase", "up": "spent"},
    "ridges": {"across": "phase", "up": "spent"},
    "strip": {"across": "phase", "up": "spent"},
    "swarm": {"across": "phase", "up": "spent"},
    "averages": {"across": "phase", "up": "spent"},
    "map": {"across": "phase", "up": "spent"},
    "scatter": {"across": "age", "up": "spent", "colour": "phase"},
    "bubbles": {"across": "age", "up": "spent", "also": "size", "colour": "phase"},
}


def test_every_chart_says_the_name(project):
    asked = {k: v for k, v in ASKED.items() if k in KINDS}
    assert len(asked) > 15
    project.add_borders(borders_file(project.store.path.parent, places=list(PHASE.values())))
    for kind, columns in asked.items():
        name_all(project)
        drawn = chartmaker.chart(project.store, "t", kind=kind, **columns)["result"]
        said = json.dumps(drawn, default=str)
        assert "Phase III" in said, kind
        for bare in (
            "phase = 3",
            '"phase": 3',
            '"phase": "3"',
            '"name": "3"',
            '"name": 3',
            "arm = 1",
            '"arm": 1',
        ):
            assert bare not in said, (kind, bare)


def test_a_filter_keeps_to_the_code(project):
    name_all(project)
    r = chartmaker.chart(project.store, "t", across="arm", where="phase == 3")["result"]
    assert sum(row["rows"] for row in r["rows"]) == project.frame("t").filter(phase=3).height
    panels = chartmaker.chart(project.store, "t", across="age", panels="phase")["result"]["panels"]
    assert [p["name"] for p in panels] == list(PHASE.values())  # in the order of the codes


def test_a_dashboard_filters_by_the_name(project):
    name_all(project)
    drawn = chartmaker.chart(project.store, "t", across="arm")
    dashboards.save_dashboard(project.store, "board", charts=[{"table": "t", "settings": drawn["settings"]}])
    whole = dashboards.dashboard(project.store, "board", [{"column": "phase", "values": ["Phase III"]}])
    assert whole["charts"][0]["rows"] == project.frame("t").filter(phase=3).height
    assert [c["name"] for c in whole["filters"][0]["choices"]] == list(PHASE.values())


QUESTIONS = {
    "two groups": lambda s: stats.compare_groups(s, "t", "spent", "arm"),
    "three groups": lambda s: stats.compare_groups(s, "t", "spent", "phase"),
    "by rank": lambda s: stats.compare_groups(s, "t", "spent", "phase", method="rank"),
    "labels": lambda s: stats.relate_categories(s, "t", "arm", "phase"),
    "yes or no": lambda s: stats.regression(s, "t", "died", ["age", "phase"]),
    "time": lambda s: survival.survival_curves(s, "t", "spent", "died", happened="1", group="arm"),
    "time and factors": lambda s: survival.survival_factors(s, "t", "spent", "died", ["age"], happened="1"),
}


@pytest.mark.parametrize("asked", QUESTIONS)
def test_no_number_of_a_test_changes(project, asked):
    before = QUESTIONS[asked](project.store)
    name_all(project)
    after = QUESTIONS[asked](project.store)
    after.pop("earlier", None)  # how it compares with the first time
    assert numbers(before) == numbers(after)
    assert any(n in json.dumps(after, default=str) for n in ("Drug", "Phase III", "Dead"))


def test_codes_that_are_text_keep_their_reference(project):
    project.types("t", phase="category", arm="category")
    before = stats.regression(project.store, "t", "spent", ["phase", "arm"])
    name_all(project)
    after = stats.regression(project.store, "t", "spent", ["phase", "arm"])
    assert numbers(before) == numbers(after)
    assert set(after["references"].values()) <= {*PHASE.values(), *ARM.values()}
    chosen = stats.regression(project.store, "t", "spent", ["arm"], references={"arm": "Placebo"})
    assert chosen["terms"][1]["term"] == "arm = Drug"
    two = stats.compare_groups(project.store, "t", "spent", "phase", groups=["First", "Phase III"])
    assert [g["group"] for g in two["groups"]] == ["First", "Phase III"]


def test_the_first_table_of_a_study_counts_named_codes(project):
    name_all(project)
    r = describe.describe_groups(project.store, "t", columns=["phase", "age"], group="arm")
    assert [g["group"] for g in r["groups"]] == ["Placebo", "Drug"]
    assert [i["label"] for i in r["parts"][0]["labels"]] == list(PHASE.values())


def test_visits_have_names(tmp_path):
    rng = np.random.default_rng(0)
    rows = [
        {"who": f"P{i}", "arm": i % 2, "visit": v, "y": float(i % 2) * v + rng.normal()}
        for i in range(60)
        for v in (1, 2, 3)
    ]
    pl.DataFrame(rows).write_parquet(tmp_path / "v.parquet")
    p = lc.create(tmp_path / "p")
    p.add(tmp_path / "v.parquet", "v")
    before = visits.compare_visits(p.store, "v", "y", "who", "arm", "visit")
    codes.set_names(p.store, "v", {"arm": ARM, "visit": {1: "Start", 2: "Week 4", 3: "Week 8"}})
    after = visits.compare_visits(p.store, "v", "y", "who", "arm", "visit", main_visit="Week 8")
    assert numbers(before) == numbers(after)
    assert [v["visit"] for v in after["visits"]] == ["Start", "Week 4", "Week 8"]
    assert "Week 8" in after["sentence"] and "'Drug'" in after["sentence"]


def test_the_overview_says_names(project):
    before = overview.overview(project.store, "t")
    assert any("fifth of phase" in f["sentence"] for f in before["findings"])
    name_all(project)
    after = overview.overview(project.store, "t")
    assert any("Phase III" in f["sentence"] for f in after["findings"])
    assert not any("fifth of phase" in f["sentence"] for f in after["findings"])


def test_names_go_with_the_column(project, tmp_path):
    name_all(project)
    pl.DataFrame({"arm": [0, 1], "dose": [1, 2]}).write_parquet(tmp_path / "a.parquet")
    project.add(tmp_path / "a.parquet", "doses")
    project.names("doses", dose={1: "Low", 2: "High"})
    s = project.store
    combine.save(s, "joined", base="t", tables=["doses"], on=[["arm", "arm"]])
    assert set(codes.codes_of(s, "joined")) == {"phase", "arm", "died", "dose"}
    sql.save_query(s, "select phase, arm + 5 as arm, age from t", "asked")
    assert set(codes.codes_of(s, "asked")) == {"phase"}  # arm holds other values now
    project.add(tmp_path / "t.parquet", "later", like="t")
    assert codes.codes_of(s, "later") == codes.codes_of(s, "t")


def test_tables_with_other_names_do_not_share_them(project, tmp_path):
    name_all(project)
    project.add(tmp_path / "t.parquet", "u")
    project.names("u", phase={3: "Third", 1: "First"}, arm=ARM)
    found = combine.check(project.store, how="rows", tables=["t", "u"])
    assert any("'Phase III' in t and 'Third' in u" in w for w in found["warnings"])
    combine.save(project.store, "both", how="rows", tables=["t", "u"])
    assert set(codes.codes_of(project.store, "both")) == {"arm", "died"}


def test_names_from_files(project, tmp_path):
    plain = tmp_path / "codes.csv"
    plain.write_text("column,code,name\nphase,1,First\nphase,3,Phase III\nage,1,One\nnowhere,1,x\n")
    r = project.names("t", file=plain)
    assert [i["column"] for i in r["left_out"]] == ["age", "nowhere"]
    assert codes.codes_of(project.store, "t")["phase"]["names"] == {"1": "First", "3": "Phase III"}
    redcap = tmp_path / "dictionary.csv"
    redcap.write_text(
        '"Variable / Field Name","Form Name","Field Type","Field Label","Choices, Calculations, OR Slider Labels"\n'
        'phase,a,radio,"<b>Study phase</b>","1, Phase I | 2, Phase II, open | 3, Phase III"\n'
        "died,a,yesno,Died,\n"
        "size,a,calc,Size,[age] * 2\n"
    )
    project.names("t", file=redcap)
    kept = codes.codes_of(project.store, "t")
    assert kept["phase"]["title"] == "Study phase" and kept["phase"]["names"]["2"] == "Phase II, open"
    assert kept["died"]["names"] == {"0": "No", "1": "Yes"} and "size" not in kept


def test_one_file_names_many_columns(tmp_path):
    many = 295
    pl.DataFrame({f"q{i}": [1, 2, 3] * 10 for i in range(many)}).write_parquet(tmp_path / "w.parquet")
    p = lc.create(tmp_path / "p")
    p.add(tmp_path / "w.parquet", "w")
    lines = [f"q{i},{c},answer {c}" for i in range(many) for c in (1, 2, 3)]
    (tmp_path / "n.csv").write_text("\n".join(["column,code,name", *lines]))
    assert len(p.names("w", file=tmp_path / "n.csv")["named"]) == many


def test_what_cannot_have_names(project, tmp_path):
    for column in ("age", "day"):
        with pytest.raises(PipelineError, match=r"need no names|not a code"):
            project.names("t", **{column: {1: "One"}})
    with pytest.raises(PipelineError, match="both called"):
        project.names("t", phase={1: "Same", 2: "Same"})
    with pytest.raises(PipelineError, match="another code"):
        project.names("t", phase={1: "2", 2: "Two"})
    with pytest.raises(PipelineError, match="whole numbers"):
        project.names("t", phase={"one": "First"})
    with pytest.raises(PipelineError, match="No column"):
        project.names("t", nowhere={1: "One"})
    project.names("t", phase=PHASE)
    project.names("t", phase=None)
    assert codes.codes_of(project.store, "t") == {}


def test_other_kinds(project):
    s = project.store
    codes.set_names(s, "t", {"phase": {"names": PHASE, "kind": "amounts", "title": "Phase"}})
    drawn = chartmaker.chart(s, "t", across="phase", kind="bars")["result"]
    assert "Phase III" not in json.dumps(drawn, default=str)
    codes.set_names(s, "t", {"phase": {1: "First"}})  # what is there stays: the kind and the title
    assert codes.codes_of(s, "t")["phase"] == {
        "title": "Phase",
        "kind": "amounts",
        "names": {"1": "First"},
        "said": True,
    }
    shown = codes.to_name(s, "t", "arm")
    assert [c["code"] for c in shown["codes"]] == ["0", "1"] and shown["alike"] == ["died"]


def test_a_model_keeps_the_names_and_its_numbers(tmp_path):
    from fastapi.testclient import TestClient

    from lowcodeml import insight, registry
    from lowcodeml.serve import create_app

    rng = np.random.default_rng(0)
    x = rng.normal(size=600)
    pl.DataFrame(
        {"x": x, "phase": rng.integers(1, 4, 600), "died": (x + rng.normal(size=600) > 0).astype(int)}
    ).write_parquet(tmp_path / "m.parquet")
    p = lc.create(tmp_path / "p", task="classification")
    p.add(tmp_path / "m.parquet", "m")
    p.roles("m", died="target")
    p.split("m")
    plain = p.train("logistic")
    p.names("m", phase=PHASE, died={0: "Alive", 1: "Dead"})
    run = p.train("logistic")
    assert run["summary"] == plain["summary"] and "codes" not in plain
    points = insight.partial_dependence(p.store, run["id"], "phase")["points"]
    assert [q["label"] for q in points] == list(PHASE.values())
    why = insight.explain_row(p.store, run["id"], row=int(p.frame("m")["__row"][0]) + 1)["contributions"]
    assert next(c for c in why if c["feature"] == "phase")["label"] in PHASE.values()
    p.register(run, "m")
    rows = [{"x": 3.0, "phase": 2}, {"x": -3.0, "phase": 1}]
    with TestClient(create_app(registry.version_folder(p.store, "m", 1))) as client:
        usual = client.post("/v1/predict", json={"rows": rows}).json()["predictions"]
        assert all("label" not in r for r in usual)  # strict programs see what they always saw
        named = client.post("/v1/predict", json={"rows": rows, "labels": True}).json()["predictions"]
        assert [r["label"] for r in named] == ["Dead", "Alive"]
        assert client.get("/v1/schema").json()["codes"]["phase"]["names"]["3"] == "Phase III"
