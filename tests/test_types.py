"""The register of column types: one place that knows them, and old projects that keep their answers."""

import ast
import zipfile
from pathlib import Path

import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import data, store_files
from lowcodeml import portable as core

OLD = Path(__file__).parent / "assets" / "old-project"
SOURCE = Path(core.__file__).parent
FAMILIES = {"exact", "clock", "length", "whole", "decimal", "yes or no", "date", "moment", "label", "text"}
# Names that only column types have. "number", "date" and "text" are also words for other things.
OWN_NAMES = {"integer", "amount", "amount_comma", "boolean", "date_dmy", "date_mdy", "category", "datetime"}
# What may still ask for a name, because the way of writing matters there or the word means something else.
MAY_ASK = {
    ("portable.py", "cast_expr"): "reads each way of writing",
    ("portable.py", "reads_numbers"): "amount() of a formula",
    ("portable.py", "amount_columns"): "amount() of a formula",
    ("data.py", "infer_types"): "tells the ways of writing apart",
    ("data.py", "_guess"): "tells the ways of writing apart",
    ("data.py", "_settle"): "tells the ways of writing apart",
    ("combine.py", "_kind"): "a type of DuckDB",
}
KINDS_OF_A_FACT = {"category", "datetime"}  # `fact["kind"] == "category"` is about what a column holds


@pytest.fixture
def old(tmp_path):
    with zipfile.ZipFile(OLD / "project.zip") as z:
        z.extractall(tmp_path / "old")
    return lc.open(tmp_path / "old")


def test_an_old_project_and_its_models_give_the_same_answers(old, tmp_path):
    known = pl.read_csv(OLD / "answers.csv")
    newer = {n for n, about in core.REGISTER.items() if n not in core.FIRST_TYPES}
    assert set(old.types("trees").values()) == set(core.TYPES) - newer
    for number, model in enumerate(known.columns, 1):
        old.predict(f"{number:04}", OLD / "new.csv", tmp_path / f"{model}.csv")
        now = pl.read_csv(tmp_path / f"{model}.csv")["y"]
        assert now.to_list() == pytest.approx(known[model].to_list(), rel=1e-9), model


def test_an_old_table_is_read_and_trained_as_before(old):
    again = old.train("linear")
    rows = [
        store_files.read(store_files.find(old.store.path / "runs" / r / "oof")).sort(core.ROW)
        for r in ("0001", again["id"])
    ]
    assert rows[0].columns == rows[1].columns
    for column in rows[0].columns:
        assert rows[1][column].to_list() == pytest.approx(rows[0][column].to_list(), rel=1e-6)


def test_each_type_has_a_family_and_reads_into_what_the_register_says():
    assert {t.family for t in core.REGISTER.values()} == FAMILIES
    raw = pl.DataFrame({"x": ["1", None]})
    for name, about in core.REGISTER.items():
        kept = (
            pl.Int64
            if about.read_as == "integer"
            else pl.Float64
            if name in core.SIZES | {*core.LENGTHS}
            else about.polars
        )
        assert raw.select(core.cast_expr("x", name, pl.String(), exact=True)).schema["x"] == kept, name
        assert about.words and about.duckdb


def test_the_names_in_duckdb_are_those_of_the_same_columns():
    import duckdb

    for name, about in core.REGISTER.items():
        if about.family in (
            "length",
            "clock",
        ):  # a number of hours, and a TIME that DuckDB would call TIME_NS
            continue
        frame = pl.DataFrame({"x": pl.Series([None], dtype=about.polars)})  # noqa: F841, DuckDB reads it
        assert str(duckdb.sql("SELECT x FROM frame").types[0]) == about.duckdb, name


def _names_asked(tree: ast.Module):
    """Every comparison with the name of a type, with the function it is in."""

    def inside(node, function):
        for child in ast.iter_child_nodes(node):
            here = child.name if isinstance(child, ast.FunctionDef) else function
            if isinstance(child, ast.Compare):
                words = {c.value for c in ast.walk(child) if isinstance(c, ast.Constant)}
                yield here, child, {w for w in words if isinstance(w, str)} & OWN_NAMES
            yield from inside(child, here)

    yield from inside(tree, "")


def test_no_other_code_asks_for_the_name_of_a_type():
    """A new type must need one line in the register, not a search through the app."""
    found = []
    for file in sorted(SOURCE.glob("*.py")):
        for function, node, names in _names_asked(ast.parse(file.read_text("utf-8"))):
            code = ast.unparse(node)
            if not names or (file.name, function) in MAY_ASK:
                continue
            if names <= KINDS_OF_A_FACT and "type" not in code:
                continue
            found.append(f"{file.name}:{node.lineno} in {function}: {code}")
    assert not found, "Ask a set of the register, such as core.WHOLE_TYPES:\n" + "\n".join(found)


def test_the_page_asks_for_families_too():
    found = []
    for file in sorted((SOURCE / "ui").glob("*.js")):
        for number, line in enumerate(file.read_text("utf-8").splitlines(), 1):
            for name in ("integer", "amount_comma", "date_dmy", "date_mdy"):
                if f'"{name}"' in line:
                    found.append(f"{file.name}:{number}")
    # When rows were first seen: amounts would lose their sign, so only plain numbers are offered.
    assert [f.split(":")[0] for f in found if not f.startswith("pages-boards")] == ["pages-deploy.js"]


def test_the_way_of_writing_is_found_from_the_values(tmp_path):
    p = lc.create(tmp_path / "p", task="analysis")
    rows = ['31/12/2024,01/02/2024,"1.200,50","1,200",x', '05/01/2024,03/02/2024,"2,5","3,400",y']
    (tmp_path / "t.csv").write_text("a,b,c,d,e\n" + "\n".join(rows) + "\n")
    p.add(tmp_path / "t.csv", "t")
    found = {c: data.ways_written(p.store, "t", c, "date") for c in "ab"}
    assert found["a"]["best"] == "date_dmy" and not found["a"]["open"]
    assert {w["type"]: w["fits"] for w in found["a"]["ways"]} == {"date": 0, "date_dmy": 2, "date_mdy": 1}
    assert found["b"]["open"]  # 1 February or 2 January
    amounts = {c: data.ways_written(p.store, "t", c, "number") for c in "cde"}
    assert amounts["c"]["best"] == "amount_comma" and not amounts["c"]["open"]
    assert amounts["d"]["open"] and data.ways_written(p.store, "t", "e", "text")["ways"] == []


def test_every_type_a_person_chooses_has_a_name_and_every_way_an_example():
    for name, kind in core.REGISTER.items():
        ways = core.ways_of(name)
        assert core.REGISTER[ways[0]].called and core.native(name).startswith(type(kind.polars).__name__)
        assert (len(ways) == 1) or kind.example
        assert bool(kind.called) == (name == ways[0]) and bool(kind.written) == (name != ways[0])
