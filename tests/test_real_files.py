"""Faults that showed up with files as people publish them. The rows here are made up."""

import csv
import json

import numpy as np
import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import data
from lowcodeml import portable as core
from lowcodeml.portable import PipelineError
from lowcodeml.profile import answer_warnings


def found(p, table, kind):
    return [f for f in p.suggest_cleaning(table)["found"] if f["kind"] == kind]


@pytest.mark.parametrize("chunk", [8 << 20, 7])
def test_letters_cut_in_half_do_not_stop_an_import(tmp_path, monkeypatch, chunk):
    monkeypatch.setattr(data, "CHUNK", chunk)  # a letter may also lie across two chunks
    rows = [f"{i},日本の動画 {i}".encode() for i in range(50)]
    rows[7] = "7,日本の".encode()[:-1]  # cut after so many bytes
    rows[9] = "9,already \ufffd here".encode()
    (tmp_path / "videos.csv").write_bytes(b"id,title\n" + b"\n".join(rows) + b"\n")
    p = lc.create(tmp_path / "p", task="analysis")
    r = p.add(tmp_path / "videos.csv")
    assert r["rows"] == 50 and any("1 place in the file" in n for n in r["notes"])
    titles = p.query("SELECT title FROM videos ORDER BY id")["title"]
    assert titles[8] == "日本の動画 8" and titles[7] == "日本\ufffd"


def test_a_file_from_an_old_windows_program_is_still_read_as_such(tmp_path):
    text = "name,town\n" + "".join(f"Bjørn {i},Tromsø\n" for i in range(30))
    (tmp_path / "old.csv").write_bytes(text.encode("cp1252"))
    p = lc.create(tmp_path / "p", task="analysis")
    r = p.add(tmp_path / "old.csv")
    assert any("cp1252" in n for n in r["notes"])
    assert p.query("SELECT DISTINCT town FROM old")["town"].to_list() == ["Tromsø"]


def test_records_in_json(tmp_path):
    items = [
        {"id": str(i), "snippet": {"title": t, "open": i > 1}, "tags": ["a", "b"] if i == 1 else []}
        for i, t in enumerate(("Film", "Cars, bikes", 'Mu"sic'), 1)
    ]
    (tmp_path / "wrapped.json").write_text(json.dumps({"kind": "list", "items": items}), "utf-8")
    (tmp_path / "plain.json").write_text(json.dumps(items), "utf-8")
    (tmp_path / "lines.jsonl").write_text("\n".join(map(json.dumps, items)), "utf-8")
    (tmp_path / "columns.json").write_text('{"a": [1, 2], "b": ["x", null]}', "utf-8")
    p = lc.create(tmp_path / "p", task="analysis")
    for name in ("wrapped", "plain", "lines"):
        file = tmp_path / f"{name}.{'jsonl' if name == 'lines' else 'json'}"
        r = p.add(file)
        assert r["columns"] == ["id", "snippet.title", "snippet.open", "tags"]
        assert r["types"]["id"] == "integer" and r["types"]["snippet.open"] == "boolean"
        rows = p.query(f'SELECT "snippet.title" AS t, tags FROM {name} ORDER BY id').rows()
        assert rows == [("Film", '["a", "b"]'), ("Cars, bikes", None), ('Mu"sic', None)]
    p.add(tmp_path / "columns.json", "by_column")
    assert p.query("SELECT a, b FROM by_column").rows() == [(1, "x"), (2, None)]


@pytest.mark.parametrize(
    "text, says",
    [
        ('{"a": [{"x": 1}], "b": [{"x": 1}]}', "several lists"),
        ("[1, 2, 3]", "needs a list of records"),
        ('{"a": ', "not valid JSON"),
        ("[]", "needs a list of records"),
    ],
)
def test_json_without_one_table_says_so(tmp_path, text, says):
    (tmp_path / "t.json").write_text(text, "utf-8")
    p = lc.create(tmp_path / "p", task="analysis")
    with pytest.raises(PipelineError, match=says):
        p.add(tmp_path / "t.json")


def test_trees_stay_steady_when_the_outcome_is_rare():
    """A leaf of rows that are already sure weighs almost nothing, so its answer can explode. On published card
    fraud (0.17% of the rows) that cost LightGBM half of its precision."""
    rng = np.random.default_rng(1)
    x = rng.standard_t(3, size=(20_000, 6))
    y = (rng.random(20_000) < 0.003).astype(float)
    x[y == 1, :3] += 4
    names = [f"x{i}" for i in range(6)]
    state = core.fit_prep(pl.DataFrame(x, names), names, {}, "lightgbm")
    params = core.check_model("lightgbm", "classification", {})
    model = core.fit_model("lightgbm", "classification", params, x, y, state, 1, 2)
    trees = [
        line.split("=")[1].split() for line in model["text"].splitlines() if line.startswith("leaf_weight=")
    ]
    assert len(trees) > 100 and min(float(w) for tree in trees for w in tree) > 0.9


def test_dates_in_other_forms(tmp_path):
    rows = 60
    start = pl.date(2017, 11, 14)
    days = pl.select(pl.date_range(start, start + pl.duration(days=rows - 1))).to_series()
    pl.DataFrame(
        {
            "trending": days.dt.strftime("%y.%d.%m"),
            "compact": days.dt.strftime("%Y%m%d").cast(pl.Int64),
            "day": days.dt.strftime("%d %b %Y"),
            "clock": [f"{i % 24:02}:{i % 60:02}:07" for i in range(rows)],
            "created_at": [1_500_000_000_000 + i * 86_400_000 for i in range(rows)],
            "views": [1_500_000_000 + i for i in range(rows)],  # as large as a time stamp, but not called one
            "code": [f"{i % 9}{i % 7}.{i % 5}{i % 9}.99" for i in range(rows)],
        }
    ).write_csv(tmp_path / "t.csv")
    p = lc.create(tmp_path / "p", task="analysis")
    p.add(tmp_path / "t.csv")
    steps = [s for f in found(p, "t", "dates") for s in f["steps"]]
    assert {s["name"]: s["formula"] for s in steps} == {
        "trending_as_date": 'read_date(trending, "yy.dd.mm")',
        "compact_as_date": 'read_date(compact, "yyyymmdd")',
        "day_with_time": "with_time([day], clock)",
        "created_at_as_date": "from_unix(created_at)",
    }
    p.steps("t", steps)
    seen = p.query(
        "SELECT trending_as_date AS a, compact_as_date AS b, day_with_time AS c, created_at_as_date AS d FROM t"
    )
    assert seen["a"].to_list() == seen["b"].to_list() == days.to_list()
    assert str(seen["c"][25]) == "2017-12-09 01:25:07" and str(seen["d"][0]) == "2017-07-14 02:40:00"
    assert not found(p, "t", "dates")  # made already


def test_a_date_that_can_be_read_in_two_ways_is_a_question(tmp_path):
    text = "d,n\n" + "".join(f"2{i % 9}.0{i % 9 + 1}.0{i % 7 + 1},{i}\n" for i in range(40))
    (tmp_path / "t.csv").write_text(text, "utf-8")
    p = lc.create(tmp_path / "p", task="analysis")
    p.add(tmp_path / "t.csv")
    p.types("t", d="text")
    (question,) = found(p, "t", "dates")
    assert "steps" not in question and "yy.dd.mm or yy.mm.dd" in question["text"]


def test_a_form_without_a_year_is_refused(tmp_path):
    (tmp_path / "t.csv").write_text("d\n01.02\n03.04\n", "utf-8")
    p = lc.create(tmp_path / "p", task="analysis")
    p.add(tmp_path / "t.csv")
    p.types("t", d="text")
    with pytest.raises(PipelineError, match="no year"):
        p.steps("t", [{"op": "derive", "name": "x", "formula": 'read_date(d, "dd.mm")'}])
        p.profile("t")


def people(tmp_path, **more):
    rng = np.random.default_rng(1)
    rows = 300
    columns = {"rowid": range(1, rows + 1), "day": range(1, rows + 1), "x": rng.normal(size=rows)}
    frame = {**columns, **{k: v(rows, rng) for k, v in more.items()}, "y": rng.integers(0, 2, rows)}
    pl.DataFrame({k: list(v) for k, v in frame.items()}).write_csv(tmp_path / "t.csv")
    p = lc.create(tmp_path / "p", task="classification")
    p.add(tmp_path / "t.csv")
    p.roles("t", y="target")
    return p


def test_a_count_of_the_rows_is_no_input(tmp_path):
    p = people(tmp_path)
    p.split("t")
    run = p.train("logistic")
    assert run["spec"]["features"] == ["day", "x"]  # a day can count from 1 as well
    assert any("rowid" in n and "where a row stood" in n for n in run["notes"])
    p.roles("t", rowid="feature")
    assert "rowid" in p.train("logistic")["spec"]["features"]


def test_an_id_that_was_made_a_category_is_an_input(tmp_path):
    p = people(tmp_path, category_id=lambda n, r: r.integers(1, 9, n))
    p.split("t")
    assert "category_id" not in p.train("logistic")["spec"]["features"]
    p.types("t", category_id="category")
    p.split("t")
    assert "category_id" in p.train("logistic")["spec"]["features"]


def test_copies_and_rows_about_one_thing_are_named_at_the_split(tmp_path):
    p = people(
        tmp_path,
        game_id=lambda n, r: [f"g{max(i, 5)}" for i in range(n)],
        video_id=lambda n, r: [f"v{i // 5}" for i in range(n)],
        store_id=lambda n, r: [f"s{i % 12}" for i in range(n)],
    )
    split = p.split("t")
    (said,) = split["warnings"]
    assert "5 rows repeat a value of 'game_id'" in said
    question = split["related"]["questions"][0]
    assert "video_id repeats, 5 rows each" in question["text"] and question["different"] == 60
    p.roles("t", video_id="group")
    split = p.split("t")
    assert not split["warnings"] and not split["related"]["questions"]


def test_a_column_that_tells_one_of_three_outcomes(tmp_path):
    rng = np.random.default_rng(2)
    y = rng.choice(["planet", "candidate", "false"], 3000)
    other = np.where(rng.random(3000) < 0.005, "yes", "no")
    df = pl.DataFrame(
        {
            "y": y,
            "review": np.where(y == "false", "bad", "good"),
            "score": np.where(y == "false", rng.random(3000) * 0.2, 0.19 + rng.random(3000)),
            "honest": rng.normal(size=3000) + (y == "false") * 2,
            "rare": other,
        }
    ).with_columns(
        pl.when(pl.int_range(pl.len()) % 200 == 0).then(pl.lit("bad")).otherwise("review").alias("review")
    )
    told = {w["column"]: w["evidence"] for w in answer_warnings(df, "y", df.columns[1:], {})}
    assert set(told) == {"review", "score"}
    assert "tells false from all other outcomes" in told["review"]


def test_extra_spaces_do_not_cost_the_capitals(tmp_path):
    with open(tmp_path / "t.csv", "w", encoding="utf-8", newline="") as handle:
        out = csv.writer(handle)
        out.writerow(["opening", "n"])
        out.writerows([f"Opening {i} |{' ' * (1 + j)}Main Line", i] for i in range(250) for j in range(2))
    p = lc.create(tmp_path / "p", task="analysis")
    p.add(tmp_path / "t.csv")
    (spelling,) = found(p, "t", "spelling")
    assert spelling["steps"] == [{"op": "tidy", "columns": ["opening"]}]
