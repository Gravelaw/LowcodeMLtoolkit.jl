"""The register of column types: one place that knows them, and old projects that keep their answers."""

import ast
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import data, store_files
from lowcodeml import portable as core

OLD = Path(__file__).parent / "assets" / "old-project"
SOURCE = Path(core.__file__).parent
OLD_TYPES = {
    "integer", "number", "amount", "amount_comma", "boolean", "date", "date_dmy", "date_mdy", "datetime", "category", "text",
}  # fmt: skip
FAMILIES = {"exact", "clock", "length", "whole", "decimal", "yes or no", "date", "moment", "label", "text"}
# Code that may still compare with a word that is also the name of a type, and what the word means there.
MAY_ASK = {
    "data.py": {"infer_types", "_guess", "_settle", "_digits_lost"},  # tell the ways of writing apart
    "portable.py amount() of a formula": {"amount_columns", "reads_numbers"},
    "portable.py what a part of a formula gives": {"a_number", "call"},
    "portable.py what a prepared column holds": {"prep_names", "apply_prep"},
    "portable_forecast.py periods that are numbers": {
        "period_numbers", "period_dates", "period_settings", "_calendar", "partial_period",
    },
    "forecasting.py periods that are numbers": {"_periods_of", "real_time", "how_far"},
    "described.py periods that are numbers": {"_moments"},
    "alone.py families of types of DuckDB": {"_text_pair"},
    "combine.py families of types of DuckDB": {
        "look", "_checked_reading", "_as_numbers", "_perhaps", "_number",
        "_kind", "_equals", "_without_values", "__init__", "_comparable", "_suggest_measures", "_pair_up", "_would_match",
        "_under_each_other", "compared", "_maybe_codes", "by_dates", "orders", "_settle_order", "what",
    },
    "grouping.py families of types of DuckDB": {"_check_settings", "__init__", "_suggest", "_settle_every", "_clock", "kind_of"},
    "summaries.py families of types of DuckDB, from combine._kind": {"check", "same"},
    "own_summary.py types of DuckDB, of which it makes the families": {"gives"},
    "in_time.py families of types of DuckDB": {"__init__"},
    "past_rows.py families of types of DuckDB": {"check_measures"},
    "queries.py families of types of Polars": {"_outputs", "_test", "_constant", "tidy"},
    "sql_words.py families of types of DuckDB": {"_wrong_kind", "_compared"},
    "describe.py families of types of Polars": {"_measures", "_part"},
    "features.py what a prepared column holds": {"describe", "_words_for"},
    "renames.py two ways to read text, tried in turn": {"_unlike"},
    "gate.py an entry of an answer, and a kind of chart": {"_two_tables", "_on_dashboard"},
    "blocks.py a part of a report": {"check"},
    "report.py a part of a report": {"change"},
    "reuse.py what a saved fix needs": {"_fits"},
    "units.py amount() of a formula": {"_made"},
    "cli.py an entry of an answer": {"show"},
    "near.py what a column is compared as": {"written", "_levels", "_weigh", "_asked"},
    "portable.py what becomes of a column after `replace`": {"check_replace", "_replaced"},
    "data.py what becomes of a column after `replace`": {"check_replaced"},
    "reshape.py what the entries of a list are": {"_to_entries"},
    "over_time.py periods that are numbers": {"time_trend"},
    "plans.py the time until something happens, a kind of plan": {"plan_rows", "_sentence", "_notes"},
    "across.py what a value of a database becomes": {"_type"},
}  # fmt: skip
ALLOWED = {(where.split()[0], function) for where, functions in MAY_ASK.items() for function in functions}
# What a value of a database becomes is said in families of its own, such as "moment" and "exact" (`sources.Rule`).
OF_DATABASES = {"sources.py", "source_helper.py", "planner.py"}
FACTS = {
    "kind",
    "every",
    "block",
}  # `fact["kind"] == "category"` is about what a column holds, not about its type


@pytest.fixture
def old(tmp_path):
    with zipfile.ZipFile(OLD / "project.zip") as z:
        z.extractall(tmp_path / "old")
    return lc.open(tmp_path / "old")


def test_an_old_project_and_its_models_give_the_same_answers(old, tmp_path):
    known = pl.read_csv(OLD / "answers.csv")
    assert set(old.types("trees").values()) == OLD_TYPES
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


def _names_asked(tree: ast.Module, names: set[str]):
    """Every comparison with nothing but names of types, with the function it is in."""

    def words(side):
        if not isinstance(side, ast.Constant | ast.Tuple | ast.List | ast.Set):
            return set()
        return {c.value for c in ast.walk(side) if isinstance(c, ast.Constant) and isinstance(c.value, str)}

    def fact(side):
        return (
            isinstance(side, ast.Subscript)
            and isinstance(side.slice, ast.Constant)
            and side.slice.value in FACTS
        )

    def inside(node, function):
        for child in ast.iter_child_nodes(node):
            here = child.name if isinstance(child, ast.FunctionDef) else function
            if isinstance(child, ast.Compare):
                sides = [child.left, *child.comparators]
                if any(w and w <= names for w in map(words, sides)) and not any(map(fact, sides)):
                    yield here, child
            yield from inside(child, here)

    yield from inside(tree, "")


def _is_a_role(code: str) -> bool:
    """ "time" is also what a column is used as, and a way to set test rows aside."""
    return "'time'" in code and not re.search("type|kind", code)


def test_no_other_code_asks_for_the_name_of_a_type():
    """A new type must need one line in the register, not a search through the app."""
    found = [
        f"{file.name}:{node.lineno} in {function}: {ast.unparse(node)}"
        for file in sorted(SOURCE.glob("*.py"))
        for function, node in _names_asked(ast.parse(file.read_text("utf-8")), set(core.REGISTER))
        if file.name not in OF_DATABASES
        and (file.name, function) not in ALLOWED
        and not _is_a_role(ast.unparse(node))
    ]
    assert not found, "Ask a set of the register, such as core.WHOLE_TYPES:\n" + "\n".join(found)


MORE = """
    "whole_2": Type("trial", "whole", pl.Int64(), "BIGINT"),
    "decimal_trial": Type("trial", "decimal", pl.Float64(), "DOUBLE"),
    "moment_2": Type("trial", "moment", pl.Datetime("us"), "TIMESTAMP"),
    "label_2": Type("trial", "label", pl.String(), "VARCHAR"),
"""
TRY_THEM = """
import sys
import polars as pl
import lowcodeml as lc
from pathlib import Path

folder = Path(sys.argv[1])
rows = 60
pl.DataFrame({
    "id": range(rows), "big": [9007199254740993 + i for i in range(rows)], "part": [i % 7 + 0.5 for i in range(rows)],
    "at": [f"2026-01-{1 + i % 28:02d} 10:{i % 60:02d}:00" for i in range(rows)], "code": [i % 3 for i in range(rows)],
    "y": [i % 7 * 2.0 + i % 3 for i in range(rows)],
}).write_csv(folder / "t.csv")
p = lc.create(folder / "p", task="regression")
p.add(folder / "t.csv", "t")
chosen = {"big": "whole_2", "part": "decimal_trial", "at": "moment_2", "code": "label_2"}
p.types("t", **chosen)
seen = p.frame("t")
assert seen["big"].to_list() == [9007199254740993 + i for i in range(rows)]
assert [seen.schema[c] for c in chosen] == [pl.Int64, pl.Float64, pl.Datetime("us"), pl.String]
p.reshape("t", save="long", families={"value": ["big", "part"]})
assert p.types("long")["code"] == "label_2"
p.roles("t", id="id", y="target")
p.split("t", folds=2)
run = p.train("linear", features=["part", "at", "code"])
p.predict(run, folder / "t.csv", folder / "out.csv")
assert pl.read_csv(folder / "out.csv").height == rows
print("done")
"""


def test_a_new_type_needs_one_line(tmp_path):
    shutil.copytree(SOURCE, tmp_path / "app" / "lowcodeml", ignore=shutil.ignore_patterns("__pycache__"))
    register = tmp_path / "app" / "lowcodeml" / "portable.py"
    code = register.read_text("utf-8")
    assert code.count("\nREGISTER: dict[str, Type] = {\n") == 1
    register.write_text(
        code.replace("\nREGISTER: dict[str, Type] = {\n", "\nREGISTER: dict[str, Type] = {" + MORE), "utf-8"
    )
    (tmp_path / "try_them.py").write_text(TRY_THEM, "utf-8")
    done = subprocess.run(
        [sys.executable, tmp_path / "try_them.py", tmp_path],
        env={
            **os.environ,
            "PYTHONPATH": os.pathsep.join([str(tmp_path / "app"), os.environ.get("PYTHONPATH", "")]),
        },
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0 and "done" in done.stdout, done.stderr


def test_the_page_asks_for_families_too():
    """The names that mean nothing else, and lists of names. The words in `typeWords` say how a type is written."""
    own = "|".join(
        sorted(
            set(core.REGISTER)
            - {"number", "amount", "date", "text", "category", "datetime", "boolean", "time"}
        )
    )
    every = "|".join(sorted(set(core.REGISTER) - {"time"}))  # also a role
    several = rf'\[("({every})"(, )?){{2,}}\]'
    # These ask what a value is for a question or for a fix. The server says it, and "date" and "number" are families.
    families = {"builder.js", "pages-clean.js", "pages-near.js"}
    found = [
        f"{file.name}:{number}"
        for file in sorted((SOURCE / "ui").glob("*.js"))
        for number, line in enumerate(file.read_text("utf-8").splitlines(), 1)
        if re.search(rf'"({own})"', line) or (file.name not in families and re.search(several, line))
    ]
    # The exact decimal that stands for every number of places in the list of types, and
    # when rows were first seen: amounts would lose their sign, so only plain numbers are offered.
    # And the answers to questions about the ways of writing in a file.
    known = ["core.js", "pages-deploy.js", *["pages-look.js"] * 3]
    assert [f.split(":")[0] for f in found] == known, found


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
    (tmp_path / "s.csv").write_text("dot;comma\n1.125;2.500,25\n2.5;1.125\n")
    p.add(tmp_path / "s.csv", "s", types={"comma": "amount_comma"})
    exact = [data.ways_written(p.store, "s", c, "decimal_2", True)["best"] for c in ("dot", "comma")]
    assert exact == ["decimal_3", "amount_comma_2"]  # 1.125 never becomes 1125 by itself
    assert amounts["d"]["open"] and data.ways_written(p.store, "t", "e", "text")["ways"] == []


def test_every_type_a_person_chooses_has_a_name_and_every_way_an_example():
    for name, kind in core.REGISTER.items():
        ways = core.ways_of(name)
        assert core.REGISTER[ways[0]].called and core.native(name).startswith(type(kind.polars).__name__)
        assert (len(ways) == 1) or kind.example
        assert bool(kind.called) == (name == ways[0]) and bool(kind.written) == (name != ways[0])
