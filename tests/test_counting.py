"""An assistant gets no number about a few people, also not from a tool that nobody has thought of yet.

`counted` leaves small groups out where groups are made, and `sent` lists every number that may leave with the way its
people were counted. These tests read the code, so a new way around the two fails here before anybody finds it."""

import ast
from pathlib import Path

import pytest

from lowcodeml import counted, doors, gate, sent

CODE = Path(counted.__file__).parent
GROUPS = {
    "group_by",
    "group_by_dynamic",
    "value_counts",
    "unique_counts",
    "over",
    "partition_by",
}
COUNTING = {"enough", "labels", "classes", "rare", "is_enough", "least", "size"}  # of `counted`
# They call `counted.enough` and hand on what is left. Other files have a `_rows` that does not.
WITH_COUNTS = {"groups_of", "_load_rows"}

# Whole files whose groups are no answer about a group.
FILES = {
    "it prepares, joins or cleans rows, or reads them for a model; what it answers is about the whole table": {
        *(
            "alone",
            "clean",
            "codes",
            "combine",
            "data",
            "features",
            "folds",
            "grouping",
            "groups",
            "in_time",
            "originals",
            "past_answers",
            "past_rows",
            "portable",
            "portable_forecast",
        ),
        *("matches", "parts", "statfiles"),
        *("profile", "queries", "related", "reshape", "samples", "sql_words", "training"),
    },
    "it is the counting itself, or looks at answers after they were made": {
        "counted",
        "described",
        "gate",
        "holds",
    },
    "it is about answers of a model in use, of which only days and rows are kept": {"registry", "watch"},
}
# Functions that group rows and leave the counting to another one, by the reason why that is enough.
ELSEWHERE = {
    "it finds the last answer about each row in the record of use": {
        "collected._once_a_day",
        "collected._told",
    },
    "the function that calls it has left small groups out before": {
        *("charts._by_group", "charts._boxes", "charts._levels", "describe._one_each"),
        *(
            "describe._measures",
            "explore._spans",
            "explore._filters",
            "explore._filters",
            "explore._lines",
            "explore._contributions",
            "overview._outcome_of",
        ),
        *(
            "stats._repeated_check",
            "stats._matched",
            "stats._levels",
            "more_groups.side_by_side",
            "stats._every_group_has_both",
            "survival._reach",
            "versus._labelled",
        ),
        *("fills.filled", "visits._design", "visits._look", "patterns._label_shares"),
        *("standalone._named", "standalone.without_single_labels"),
    },
    "it is kept for a person, and `weak._of_enough` leaves the small groups out for an assistant": {
        "weak.codes"
    },
    "it stays in the kept overview, only to compare the next one with, and `overview._shown` takes it out": {
        "overview.alike_within"
    },
    "an assistant gets no chart of this kind": {
        *("amounts.matrix", "charts.density", "charts._hexagons", "shapes._largest"),
    },
    "a series is a person unless somebody says otherwise, and then an assistant gets none": {
        *(
            "forecasting._total_curves",
            "forecasting._curves",
            "forecasting.backtest_view",
            "forecasting.known_rows",
        ),
        "corrections.view",
    },
    "it finds the test rows of another table, and gives row numbers that stay in the app or one number to compare": {
        *("locked._all_still_there", "locked._by_numbers"),
    },
    "it sees what repeats, or what belongs together, and answers in words about the column": {
        *(
            "blanks._planned",
            "measures._apart",
            "measures._beside_each_other",
            "measures.describe",
            "measures._twice",
        ),
        *("near._many", "near._pairs", "near._weigh"),
        *("outcomes.look", "similar.similar", "patterns._describe_unusual", "tryrow._about"),
    },
    "it is about answers of a model in use, of which only days and rows are kept, and `gate._in_use` gives one total": {
        "not_in_data.in_use"
    },
    "it reads which columns a query groups by, and no row": {"sql.rows_behind"},
    "it chooses the training rows that stay beside a model, and tells nobody how often a label is there": {
        "insight._facts"
    },
    "it says how many matches have two rows of the same moment, and `gate._AT_ONE_MOMENT` takes the number out": {
        "portable_sources.moment_words"
    },
    "it shows a person the rows behind a summary while they write it, and an assistant never gets them": {
        "try_summary._groups"
    },
}


def grouping(module: str, code: str) -> dict[str, bool]:
    """The functions of a file that group rows, and whether they count the people in the groups."""
    out = {}
    tops = ast.parse(code).body
    inside = [f for c in tops if isinstance(c, ast.ClassDef) for f in c.body]
    for one in [f for f in [*tops, *inside] if isinstance(f, ast.FunctionDef | ast.AsyncFunctionDef)]:
        called = {
            n.func.attr
            for n in ast.walk(one)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
        }
        names = {n.func.id for n in ast.walk(one) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
        texts = [n.value for n in ast.walk(one) if isinstance(n, ast.Constant) and isinstance(n.value, str)]
        classes = any(
            isinstance(n, ast.Attribute) and ast.unparse(n) == "np.histogram" for n in ast.walk(one)
        )
        if classes or called & GROUPS or any("GROUP BY" in t for t in texts):
            attributes = [
                n for n in ast.walk(one) if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name)
            ]
            counts = any(n.value.id == "counted" and n.attr in COUNTING for n in attributes)
            out[f"{module}.{one.name}"] = (
                counts or bool((called | names) & WITH_COUNTS) or (module == "stats" and "_rows" in names)
            )
    return out


def test_rows_are_grouped_only_where_people_are_counted():
    """A new function that groups rows calls `counted.enough` or `explore.groups_of` first. Put it on a list above only
    if no number about a group can leave from it."""
    whole, single = set().union(*FILES.values()), set().union(*ELSEWHERE.values())
    found = {}
    for file in CODE.glob("*.py"):
        if file.stem not in whole:
            found |= grouping(file.stem, file.read_text("utf-8"))
    assert sorted(f for f, counts in found.items() if not counts and f not in single) == []
    assert sorted(f for f in single if found.get(f, True)) == [], "these count by now, or are gone"


def test_a_function_that_groups_without_counting_is_found():
    code = "def bad(lf):\n    return lf.group_by('a').len()\ndef good(lf):\n    return counted.enough(lf).group_by('a')"
    assert grouping("new", code) == {"new.bad": False, "new.good": True}


def test_threads_know_who_asks():
    """A plain pool starts threads that do not know that an assistant asks, so nothing would be counted in them."""
    plain = {f.stem for f in CODE.glob("*.py") if "ThreadPoolExecutor(" in f.read_text("utf-8")}
    # They work on numbers of a model, on files, or wait for other processes. None of them asks `counted`.
    assert plain <= {"folds", "portable", "portable_network", "project", "store_files"}
    assert not any("counted." in (CODE / f"{f}.py").read_text("utf-8") for f in plain - {"project"})


def test_every_tool_says_how_its_numbers_are_counted():
    assert set(sent.SENT) == set(doors.TOOLS)
    ways = {sent.SETTING, sent.ALL, sent.GROUPS, sent.GATE}
    assert all(set(lines) <= ways for lines in sent.SENT.values())
    looked_at = {t for t, lines in sent.SENT.items() if sent.GATE in lines}
    assert looked_at - set(gate.SHAPES) == {
        *("similar_spellings", "try_reshape"),  # lines with a count, which the gate checks for every tool
        # A report comes from `writer.contents`, `holds.why_not_sent` and `holds.without`.
        *("read_report", "write_report", "update_report", "save_report"),
    }


@pytest.fixture
def careful(tmp_path):
    """The gate of a project that sends only results, with 12 people of 30 rows each, and one of them alone in 'c'."""
    import polars as pl

    import lowcodeml as lc

    rows = [
        {"employee": f"e{i % 12}", "arm": "c" if i % 12 == 0 else "ab"[i % 2], "pay": i} for i in range(360)
    ]
    pl.DataFrame(rows).write_csv(tmp_path / "staff.csv")
    p = lc.create(tmp_path / "p")
    p.add(tmp_path / "staff.csv", "staff")
    counted.as_it_looks(p.store)
    return p.store


def test_a_tool_that_nobody_thought_of_sends_no_number(careful, monkeypatch):
    answer = {
        "title": "New",
        "mean": 12.5,
        "words": "The average is 12.5.",
        "deep": [{"rows": 4}],
        "table": "staff",
    }
    asked = {"table": "staff"}
    counted.COUNTS.set([])
    assert gate.Gate(careful, asked).clean("made_up", asked, answer) | {"not_sent": ""} == {
        **{"title": "New", "deep": [], "table": "staff"},
        "not_sent": "",
    }
    # One that is listed sends numbers about groups only when they were counted in this call.
    monkeypatch.setitem(sent.SENT, "listed", {sent.GROUPS: "mean deep.**"})
    assert "mean" not in gate.Gate(careful, asked).clean("listed", asked, answer)
    counted.note("staff", ["arm"])
    assert gate.Gate(careful, asked).clean("listed", asked, answer)["mean"] == 12.5
    counted.COUNTS.set(None)
