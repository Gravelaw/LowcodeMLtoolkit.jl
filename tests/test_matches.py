"""How tables were matched before is where the next combination starts."""

import json

import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import combine, data, matches, queries
from lowcodeml.actions import remove_table
from lowcodeml.cli import main

ORDERS = "order,article,amount\n1,a1,3\n2,a1,4\n3,b2,5\n4,c3,6\n"
LAB = "sku,ph,other\na1,7.1,x\nb2,6.9,y\nc3,7.4,z\n"


@pytest.fixture
def project(tmp_path):
    project = lc.create(tmp_path / "p")
    for name, text in (("orders", ORDERS), ("lab", LAB)):
        (tmp_path / f"{name}.csv").write_text(text)
        project.add(tmp_path / f"{name}.csv")
    return project


def used(project, *tables, **recipe):
    found = combine.check(project.store, base=tables[0], tables=list(tables[1:]), **recipe)
    return found["recipe"]["on"], found["links"][0]["before"]


def test_a_second_combination_starts_with_the_pair_of_the_first(project):
    assert used(project, "orders", "lab") == ([], False)  # article and sku share no name
    project.combine("orders", "lab", on={"article": "sku"}, save="both")
    assert matches.kept(project.store) == [
        {"first": "orders", "second": "lab", "on": [["article", "sku"]], "one": ["lab"]}
    ]
    assert used(project, "orders", "lab") == ([["article", "sku"]], True)
    assert used(project, "lab", "orders") == ([["sku", "article"]], True)
    assert queries.suggest_link(project.store, "lab", ["orders"]) == {
        "to": "orders", "on": [["article", "sku"]], "before": True,
    }  # fmt: skip
    assert queries.suggest_link(project.store, "orders", ["lab"])["on"] == [["sku", "article"]]
    # What somebody chooses now is stronger, and is remembered in its place.
    assert used(project, "orders", "lab", on=[["amount", "ph"]]) == ([["amount", "ph"]], False)


def test_links_follow_new_names_and_go_with_their_table(project):
    project.combine("orders", "lab", on={"article": "sku"}, save="both")
    project.rename("lab", {"sku": "item"})
    assert used(project, "orders", "lab") == ([["article", "item"]], True)
    data.set_steps(project.store, "lab", [])
    assert used(project, "orders", "lab") == ([["article", "sku"]], True)
    remove_table(project.store, "lab")
    assert "links" not in project.store.manifest()


def test_a_link_whose_column_is_gone_is_not_used(project, tmp_path):
    project.combine("orders", "lab", on={"article": "sku"}, save="both")
    (tmp_path / "other.csv").write_text("article,ph\na1,7\nb2,6\nc3,8\n")
    project.add(tmp_path / "other.csv", "lab")
    assert used(project, "orders", "lab") == ([["article", "article"]], False)


def test_the_time_is_remembered_in_its_direction(project, tmp_path):
    days = [f"2024-03-{d:02}" for d in range(1, 21)]
    log = "machine,at,load\n" + "".join(f"m1,{d},{i}\n" for i, d in enumerate(days))
    (tmp_path / "log.csv").write_text(log)
    (tmp_path / "checks.csv").write_text(
        "unit,sampled,reported,ok\nm1,2024-03-02,2024-03-04,1\nm1,2024-03-09,2024-03-12,0\n"
    )
    project.add(tmp_path / "log.csv")
    project.add(tmp_path / "checks.csv")
    project.combine(
        "log", "checks", on={"machine": "unit"}, repeats="latest", known_by="at", dated="sampled",
        delay="1 days", save="known",
    )  # fmt: skip
    recipe = combine.check(project.store, base="log", tables=["checks"])["recipe"]
    assert [recipe[k] for k in ("repeats", "known_by", "dated", "delay")] == [
        "latest",
        "at",
        "sampled",
        "1 days",
    ]
    # The other way round only the columns are the same.
    turned = combine.check(project.store, base="checks", tables=["log"])["recipe"]
    assert turned["on"] == [["unit", "machine"]] and turned["delay"] is None
    # A way that somebody chooses stays.
    assert (
        combine.check(project.store, base="log", tables=["checks"], repeats="each")["recipe"]["repeats"]
        == "each"
    )


def test_a_table_is_linked_to_the_one_it_was_linked_to_before(project, tmp_path):
    (tmp_path / "makers.csv").write_text("code,town\nx,Rome\ny,Bern\nz,Oslo\n")
    project.add(tmp_path / "makers.csv")
    first = [
        {"tables": ["lab"], "on": [["article", "sku"]]},
        {"tables": ["makers"], "to": "lab", "on": [["other", "code"]]},
    ]
    combine.save(project.store, "all", base="orders", links=first)
    found = combine.check(project.store, base="orders", tables=["makers", "lab"])
    assert {link["tables"][0]: (link["to"], link["on"]) for link in found["recipe"]["links"]} == {
        "lab": ("orders", [["article", "sku"]]),
        "makers": ("lab", [["other", "code"]]),
    }


SAID = "lab had one row per sku. Now 2 have more."


def test_replacing_says_that_one_row_became_several(project, tmp_path, monkeypatch, capsys):
    project.combine("orders", "lab", on={"article": "sku"}, save="both")
    (tmp_path / "may.csv").write_text(LAB + "a1,7.2,x\nb2,7,y\nb2,8,y\n")
    made = project.add(tmp_path / "may.csv", "lab")
    assert made["compared"]["says"][0] == SAID and SAID in made["notes"]
    assert SAID in data.table_meta(project.store, "lab")["compared"]["says"]  # what the page shows under File
    # The table as it was had several rows for its own copy, but no combination counts on that name.
    assert not [
        s for s in project.add(tmp_path / "may.csv", "new", like="lab")["notes"] if "one row per" in s
    ]
    # orders had two rows for a1 all along.
    (tmp_path / "orders.csv").write_text(ORDERS + "5,a1,9\n5,b2,9\n")
    assert not [s for s in project.add(tmp_path / "orders.csv")["notes"] if "one row per" in s]
    monkeypatch.chdir(project.store.path)
    assert main(["add", str(tmp_path / "may.csv"), "--name", "lab"]) == 0
    assert SAID in capsys.readouterr().out


def test_rows_that_a_fix_takes_out_do_not_count(project, tmp_path):
    data.set_steps(project.store, "lab", [{"op": "dedupe", "columns": ["sku"]}])
    project.combine("orders", "lab", on={"article": "sku"}, save="both")
    (tmp_path / "may.csv").write_text(LAB + "a1,7.2,x\n")
    assert not [s for s in project.add(tmp_path / "may.csv", "lab")["notes"] if "one row per" in s]


def test_capitals_do_not_count_when_they_did_not_before():
    rows = pl.LazyFrame({"sku": ["A1", "a1 ", "b2", None, None], "day": [1, 1, 1, 1, 1]})
    assert matches.several_now(rows, "lab", [(["sku"], False)]) == []
    assert matches.several_now(rows, "lab", [(["sku"], True)]) == ["lab had one row per sku. Now 1 has more."]
    assert matches.several_now(rows, "lab", [(["gone"], True)]) == []


def test_the_command_line_starts_with_it_too(project, monkeypatch, capsys):
    monkeypatch.chdir(project.store.path)
    project.combine("orders", "lab", on={"article": "sku"}, save="both")
    capsys.readouterr()
    main(["combine", "orders", "lab"])
    assert "Matched on: article = sku, as last time" in capsys.readouterr().out
    main(["combine", "orders", "lab", "--json"])
    assert json.loads(capsys.readouterr().out)["recipe"]["on"] == [["article", "sku"]]
