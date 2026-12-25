"""Combining tables without SQL: the right rows, honest counts, and suggestions that make sense."""

import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import PipelineError, combine, data
from lowcodeml.cli import main


@pytest.fixture
def league(tmp_path):
    """Players, one result each for most of them, and tracking rows in a table per year."""
    p = lc.create(tmp_path / "league")
    files = {
        "players": {"nfl_id": [9, 7, 8, 6], "name": ["Ann", "Bo", "Cy", "Di"], "team": ["a", "a", "b", "b"]},
        "results": {"nflId": [7, 8, 9, 5], "name": ["Bo", "Cy", "Ann", "Ed"], "jump": [1.5, 2.5, 3.5, 4.5]},
        "track_2023": {
            "game_id": [1, 1, 2],
            "nfl_id": [7, 7, 8],
            "s": [1.0, 3.0, 5.0],
            "event": ["x", "x", "y"],
        },
        "track_2024": {
            "game_id": [3, 3, 3],
            "nfl_id": [7, 9, 4],
            "s": [8.0, 2.0, 0.5],
            "event": ["y", "x", "x"],
        },
    }
    for name, columns in files.items():
        pl.DataFrame(columns).write_csv(tmp_path / f"{name}.csv")
        p.add(tmp_path / f"{name}.csv")
    return p


YEARS = ["track_2023", "track_2024"]


def test_one_row_per_player_from_a_table_per_year(league):
    found = league.combine("players", YEARS)
    assert found["recipe"]["on"] == [["nfl_id", "nfl_id"]]
    assert found["recipe"]["repeats"] == "summary"
    assert found["recipe"]["measures"] == {"game_id": ["different"], "s": ["average"]}
    assert (found["rows"], found["left"]["matched"], found["left"]["examples"]) == (4, 3, ["6"])
    assert (found["right"]["rows"], found["right"]["alone"], found["right"]["most"]) == (6, 1, 3)
    assert "3 of the 4 rows of players find a match in track." in found["sentence"]

    meta = league.combine("players", YEARS, save="season")
    assert meta["source"]["name"] == "players with track_2023 and track_2024"
    rows = league.query("FROM season").rows()  # in the order of players
    assert rows == [
        (9, "Ann", "a", 1, 1, 2.0),
        (7, "Bo", "a", 3, 2, 4.0),
        (8, "Cy", "b", 1, 1, 5.0),
        (6, "Di", "b", 0, None, None),
    ]


def test_the_counts_are_those_of_the_saved_table(league):
    for options in (
        {"repeats": "each"},
        {"repeats": "each", "keep": "matching"},
        {"keep": "matching"},
        {"on": {"team": "event"}},
    ):
        found = league.combine("players", YEARS, **options)
        if not found["ready"]:
            assert options == {"on": {"team": "event"}}
            with pytest.raises(PipelineError, match="No row matches"):
                league.combine("players", YEARS, save="none", **options)
            continue
        assert league.combine("players", YEARS, save="t", **options)["rows"] == found["rows"]


def test_repeated_rows_are_pointed_out(league):
    found = league.combine("players", "track_2023", repeats="each")
    assert found["rows"] == 5
    assert "Rows of players are repeated: one nfl_id has up to 2 rows" in found["warnings"][0]
    assert not league.combine("track_2023", "players")[
        "warnings"
    ]  # facts about a player on each of their rows


def test_a_copy_of_a_column_is_not_added_twice(league):
    found = league.combine("players", "results")
    assert found["recipe"]["on"] == [["nfl_id", "nflId"]]
    assert found["recipe"]["columns"] == ["jump"]
    assert "name says the same in both tables" in found["warnings"][0]
    other = league.combine("players", "results", columns=["name"])
    assert other["preview"]["columns"] == ["nfl_id", "name", "team", "name_results"]


def test_stacking(league, tmp_path):
    (tmp_path / "late.csv").write_text("nfl_id,s,wind\nx1,2,5\n")
    league.add(tmp_path / "late.csv")
    found = league.stack([*YEARS, "late"])
    assert found["rows"] == 7
    assert [p["column"] for p in found["partly"]] == ["game_id", "event", "wind"]
    assert "nfl_id is not the same kind everywhere" in found["warnings"][1]
    assert {r["from_table"] for r in found["preview"]["rows"]} == {*YEARS, "late"}
    meta = league.stack(YEARS, save="track")
    assert (meta["rows"], meta["columns"][-1]) == (6, "from_table")
    assert league.frame("track")["s"].to_list() == [1.0, 3.0, 5.0, 8.0, 2.0, 0.5]


@pytest.mark.parametrize(
    ("left", "right", "expected"),
    [
        # An id of the own table must not be matched with the id of another one.
        ("id,customer_id\n1,2\n2,2\n3,1\n", "id,city\n1,Oslo\n2,Rome\n", [["customer_id", "id"]]),
        (
            "shop,day,sales\na,1,5\na,2,6\nb,1,7\n",
            "shop,day,rain\na,1,0\na,2,1\nb,1,3\n",
            [["shop", "shop"], ["day", "day"]],
        ),
        ("a,price\n1,1.5\n2,2.5\n", "b,price\n1,1.5\n2,2.5\n", None),  # equal prices say nothing
        ("code,x\n1,1\n", "code,y\n2,1\n", None),  # the same name, but no value in common
    ],
)
def test_suggested_columns(tmp_path, left, right, expected):
    p = lc.create(tmp_path / "p")
    for name, text in (("orders", left), ("customers", right)):
        (tmp_path / f"{name}.csv").write_text(text)
        p.add(tmp_path / f"{name}.csv")
    found = p.combine("orders", "customers")
    assert found["recipe"]["on"] == (expected or [])
    assert found["ready"] is bool(expected)
    if not expected:
        assert "Choose the columns that hold the same thing" in found["sentence"]
        with pytest.raises(PipelineError, match="Choose the columns"):
            p.combine("orders", "customers", save="x")


def test_keys_that_are_written_differently(tmp_path):
    p = lc.create(tmp_path / "p")
    (tmp_path / "a.csv").write_text("code,city,n\n7,Oslo,1\n8,rome,2\n,Lima,3\n")
    (tmp_path / "b.csv").write_text("code,city,v\n007,Oslo,10\n008,Rome,20\n")
    p.add(tmp_path / "a.csv")
    p.add(tmp_path / "b.csv")
    found = p.combine("a", "b", on="code", columns=["v"])
    assert found["left"]["matched"] == 2 and found["left"]["blank"] == 1
    assert any("compared as numbers, so 7 and 007 are the same" in w for w in found["warnings"])
    assert any("1 row of a have no code" in w for w in found["warnings"])
    strict = p.combine("a", "b", on="city")
    assert strict["left"]["matched"] == 1
    assert any("1 more row would match" in w for w in strict["warnings"])
    assert p.combine("a", "b", on="city", loose=True)["left"]["matched"] == 2


def test_names_that_get_in_the_way(tmp_path):
    """Tables called like parts of the query, quotes in names and capitals."""
    p = lc.create(tmp_path / "p")
    (tmp_path / "x.csv").write_text('Key,"it""s",summary\n1,a,5\n2,b,6\n')
    (tmp_path / "y.csv").write_text('key,"it""s",other\n1,z,7\n1,w,8\n')
    p.add(tmp_path / "x.csv", "first")
    p.add(tmp_path / "y.csv", "other")
    p.add(tmp_path / "y.csv", "summary")
    found = p.combine("first", "other", repeats="each", save="r")
    assert found["rows"] == 3
    assert p.frame("r")['it"s_other'].to_list() == ["z", "w", None]
    assert p.combine("summary", "first", save="s")["rows"] == 2


def test_the_result_remembers_where_it_came_from(league, tmp_path):
    league.combine("players", "results", save="both", keep="matching")
    assert data.outdated(league.store, "both") == []
    league.steps("results", [{"op": "filter", "formula": "jump > 2"}])
    assert data.outdated(league.store, "both") == ["results"]
    recipe = data.table_meta(league.store, "both")["options"]["combine"]
    combine.save(league.store, "both", **recipe)
    assert data.outdated(league.store, "both") == []
    assert league.frame("both").height == 2


def test_uses_and_types_come_along(project, tmp_path):
    (tmp_path / "branches.csv").write_text("branch,zone\n" + "".join(f"{i},{i % 3}\n" for i in range(40)))
    project.add(tmp_path / "branches.csv")
    project.types("branches", zone="category")
    assert project.combine("people", "branches")["warnings"] == []
    repeated = project.combine("branches", "people", repeats="each")
    assert "set the use of branch to Group" in repeated["warnings"][-1]
    project.combine("people", "branches", save="wide")
    entry = project.store.table_entry("wide")
    assert entry["roles"]["left"] == "target" and entry["roles"]["id"] == "id"
    assert entry["types"]["zone"] == "category"
    project.split("wide")
    assert project.train("logistic")["summary"]


def test_locked_test_rows_stay_out(split, tmp_path):
    (tmp_path / "branches.csv").write_text("branch,zone\n" + "".join(f"{i},{i % 3}\n" for i in range(40)))
    split.add(tmp_path / "branches.csv")
    found = split.combine("people", "branches")
    assert found["left"]["rows"] == 320
    assert "80 test rows are left out" in found["scope"]["note"]


def test_mistakes_are_explained(league):
    for arguments, words in (
        ({"base": "players", "tables": []}, "at least one table"),
        ({"base": "players", "tables": ["players"]}, "cannot be added to itself"),
        ({"base": "players", "tables": YEARS, "on": "height"}, "no column named 'height'"),
        ({"base": "players", "tables": YEARS, "measures": {"event": ["average"]}}, "holds text"),
        ({"base": "players", "tables": YEARS, "measures": {"s": ["mean"]}}, "Unknown summary 'mean'"),
    ):
        with pytest.raises(PipelineError, match=words):
            league.combine(**arguments)
    with pytest.raises(PipelineError, match="at least two tables"):
        league.stack(["players"])


def test_a_result_that_explodes_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(combine, "TOO_MANY", 1000)
    p = lc.create(tmp_path / "p")
    for name in ("a", "b"):
        pl.DataFrame({"kind": ["x"] * 100, name: range(100)}).write_csv(tmp_path / f"{name}.csv")
        p.add(tmp_path / f"{name}.csv")
    with pytest.raises(PipelineError, match="10,000 rows"):
        p.combine("a", "b", on="kind", repeats="each", save="ab")


def test_command_line(league, monkeypatch, capsys):
    monkeypatch.chdir(league.store.path)
    assert main(["combine", "players", *YEARS, "--measure", "s=highest,lowest"]) == 0
    out = capsys.readouterr().out
    assert "Matched on: nfl_id" in out and "highest_s" in out and "--save NAME" in out
    assert main(["combine", *YEARS, "--stack", "--save", "track"]) == 0
    assert main(["combine", "players", "track", "--on", "nfl_id=nfl_id", "--every-row", "--save", "all"]) == 0
    assert league.frame("all").height == 6
    assert main(["combine", *YEARS, "--stack", "--matching"]) == 2


def test_rows_that_would_count_twice(league):
    league.stack(YEARS, save="track")
    found = league.combine("players", [*YEARS, "track"])
    assert "track was made from track_2023 and track_2024" in found["warnings"][-1]


def test_capitals_do_not_hide_a_match(tmp_path):
    p = lc.create(tmp_path / "p")
    (tmp_path / "a.csv").write_text("town,n\nOslo,1\nBergen,2\nMoss,3\n")
    (tmp_path / "b.csv").write_text("Town,people\nOSLO,7\nBergen,2\nDrammen,1\n")
    p.add(tmp_path / "a.csv")
    p.add(tmp_path / "b.csv")
    found = p.combine("a", "b")
    assert found["recipe"]["on"] == [["town", "Town"]]
    assert (found["left"]["matched"], found["would_match"]) == (1, 1)
    assert found["recipe"]["loose"] is False


def test_an_id_of_every_row_is_not_summarized(tmp_path):
    p = lc.create(tmp_path / "p")
    pl.DataFrame({"member_no": range(20)}).write_csv(tmp_path / "members.csv")
    visits = {"visit_id": range(200), "member_no": [i % 20 for i in range(200)], "minutes": [5] * 200}
    pl.DataFrame(visits).write_csv(tmp_path / "visits.csv")
    p.add(tmp_path / "members.csv")
    p.add(tmp_path / "visits.csv")
    assert p.combine("members", "visits")["preview"]["columns"] == [
        "member_no",
        "number_of_visits",
        "average_minutes",
    ]


@pytest.mark.parametrize("options", [{}, {"repeats": "each"}, {"keep": "matching"}])
def test_a_sample_is_a_part_of_the_saved_table(league, options):
    league.combine("players", YEARS, save="all", **options)
    saved = [tuple(r.values()) for r in data.json_rows(league.query("FROM \"all\""))]
    for sample in (
        {"rows": 2},
        {"rows": 2, "how": "random", "seed": 3},
        {"rows": 5, "column": "name", "values": ["bo ", "Di"]},
    ):
        shown = league.combine("players", YEARS, sample=sample, **options)
        again = combine.try_sample(league.store, sample, **shown["recipe"])
        assert again == shown["preview"]
        rows = [tuple(r.values()) for r in again["rows"]]
        assert 0 < len(rows) <= sample["rows"] and set(rows) <= set(saved)


def test_certain_rows_of_a_sample(league):
    def look(values, column="name", **options):
        sample = {"rows": 4, "column": column, "values": values}
        return league.combine("players", YEARS, sample=sample, **options)["preview"]

    found = look(["BO", "Di", "Zed"])
    assert [r["name"] for r in found["rows"]] == ["Bo", "Di"]
    assert found["about"].startswith("2 rows of players with BO or Di in name.")
    assert found["notes"] == ["players has no Zed in name."]
    left_out = look(["Bo", "Di"], keep="matching")
    assert left_out["notes"] == ["Left out, because there is no match in track: Di."]
    assert look(["Zed"])["rows"] == []
    assert [r["nfl_id"] for r in look(["007", "x"], "nfl_id")["rows"]] == [7]
    # Every value gets its turn, also if the first one alone would fill the sample.
    turns = {"rows": 2, "column": "nfl_id", "values": [7, 8]}
    rows = league.combine("track_2023", "players", sample=turns)["preview"]["rows"]
    assert [r["nfl_id"] for r in rows] == [7, 8]


def test_a_sample_of_tables_under_each_other(league):
    found = league.stack(YEARS, sample={"rows": 4, "how": "random"})["preview"]
    assert [r["from_table"] for r in found["rows"]] == ["track_2023"] * 2 + ["track_2024"] * 2
    found = league.stack(YEARS, sample={"column": "nfl_id", "values": [9, 55]})["preview"]
    assert [r["nfl_id"] for r in found["rows"]] == [9]
    assert found["notes"] == ["No table has 55 in nfl_id."]


def test_a_sample_that_cannot_be_shown(league):
    for sample, words in (
        ({"rows": 0}, "1 to 10,000 rows"),
        ({"how": "last"}, "how must be one of"),
        ({"how": "chosen", "column": "name"}, "at least one value"),
        ({"column": "height", "values": ["1"]}, "no column named 'height'"),
        ({"limit": 5}, "Unknown setting"),
    ):
        with pytest.raises(PipelineError, match=words):
            league.combine("players", YEARS, sample=sample)
    with pytest.raises(PipelineError, match="always has all rows"):
        league.combine("players", YEARS, save="t", sample={"rows": 5})


def test_tables_of_different_kinds_are_not_mixed(league, monkeypatch):
    found = league.combine("players", [*YEARS, "results"])
    assert (found["ready"], found["kinds"]) == (False, [YEARS, ["results"]])
    with pytest.raises(PipelineError, match="hold different things"):
        league.combine("players", [*YEARS, "results"], save="mixed")
    assert league.combine("players", [*YEARS, "results"], on="nfl_id", alike=True, save="mixed")["rows"] == 4
    # One that was saved before this rule can still be updated.
    recipe = data.table_meta(league.store, "mixed")["options"]["combine"]
    old = {k: v for k, v in recipe.items() if k != "alike"}
    monkeypatch.setattr(data, "table_meta", _without(data.table_meta, "alike"))
    assert combine.save(league.store, "mixed", **old)["rows"] == 4


def _without(read, key):
    def reading(store, name):
        meta = read(store, name)
        meta["options"].get("combine", {}).pop(key, None)
        return meta

    return reading


def test_a_sample_on_the_command_line(league, monkeypatch, capsys):
    monkeypatch.chdir(league.store.path)
    assert main(["combine", "players", *YEARS, "--where", "name=Bo,Cy"]) == 0
    assert "2 rows of players with Bo or Cy in name." in capsys.readouterr().out
    assert main(["combine", "players", *YEARS, "--rows", "2", "--random"]) == 0
    assert "2 random rows of players." in capsys.readouterr().out
    assert main(["combine", "players", *YEARS, "results"]) == 0
    assert "use --alike" in capsys.readouterr().out
    assert main(["combine", "players", *YEARS, "--rows", "2", "--save", "t"]) == 2
