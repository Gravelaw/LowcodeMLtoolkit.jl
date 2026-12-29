"""Everyday cleaning: replacing a part of a text or by a pattern, and letters that were read in the wrong encoding."""

import random

import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import data, library, report
from lowcodeml import portable as core
from lowcodeml.cli import main
from lowcodeml.portable import PipelineError, apply_steps

# Names in scripts and languages that a file with the wrong encoding turns into odd letters.
NAMES = {
    "Portuguese": ["São João", "Conceição", "Magalhães", "SÃO", "IRMÃ", "Leão"],
    "German": ["Müller", "Jürgen Weiß", "Köln", "Österreich", "Straße"],
    "French": ["Élodie", "François", "Zoë", "L’Œuvre", "Noël à Orléans"],
    "Polish": ["Łódź", "Świętochłowice", "Żółć", "Wałęsa"],
    "Turkish": ["İstanbul", "Şişli", "Ağrı", "Çağlar"],
    "Danish": ["København", "Søren Ærø", "Ålborg"],
    "Czech": ["Dvořák", "Čapek", "Žižkov", "Plzeň"],
    "Vietnamese": ["Nguyễn Văn Đức", "Đà Nẵng", "Trương Mỹ Hoa"],
    "Greek": ["Ελένη", "Αθήνα", "Παπαδόπουλος"],
    "Russian": ["Владимир", "Санкт-Петербург", "Щукин"],
    "others": ["東京", "محمد", "שלום", "서울", "हिन्दी", "5 °C", "€ 20", "Ștefan Țepeș"],
}


def broken(text: str, encoding: str) -> str:
    """How a program shows UTF-8 that it takes for another encoding. Five bytes have no letter in Windows-1252."""
    raw = text.encode()
    if encoding == "latin-1":
        return raw.decode("latin-1")
    return "".join(chr(b) if b in (129, 141, 143, 144, 157) else bytes([b]).decode("cp1252") for b in raw)


@pytest.mark.parametrize("encoding", ["cp1252", "latin-1"])
def test_names_come_back_after_being_broken_once_or_twice(encoding):
    pairs = [(a, b) for all in NAMES.values() for a in all for b in all]
    names = [f"{a} {b}" for a, b in pairs] + [n for all in NAMES.values() for n in all]
    names = [*names, *(f"{n} {i}" for i in range(20) for n in names)][:1000]
    assert len(names) == 1000
    once = [broken(n, encoding) for n in names]
    twice = [broken(n, encoding) for n in once]
    df = pl.DataFrame({"right": names, "once": once, "twice": twice})
    out, _ = apply_steps(df, [{"op": "letters", "columns": ["right", "once", "twice"]}])
    assert out["right"].to_list() == out["once"].to_list() == out["twice"].to_list() == names


def test_right_text_stays_as_it_is():
    """Capitals with a tilde, and words before a closing quotation mark or a dash, look like broken letters."""
    right = [
        "SÃO",
        "IRMÃ",
        "Ã",
        "Â",
        "CAFÉ”",
        "“CAFÉ”",
        "SEÑ”",
        "BLÄ“",
        "„BLÄ“",
        "groß”",
        "KÖ–",
        "PÈ”",
        "SÌ”",
        "NESCAFÉ™",
        "ROSÉ™ 75 cl",
        "CAFFÈ™",
        "IRMÃ…",
        "IRMÃ»",
        "IRMÃ\u00a0JOANA",
        "SÃO JOÃO…",
        "NESTLÉ®",
        "CRÈME BRÛLÉ…",
    ]
    right += ["SÃ£", None, "", "plain", "a – b", "½ Â"]  # the first one was cut, so it cannot be put right
    right = [r for r in right if r != "SÃ£"]
    df = pl.DataFrame({"a": right})
    assert apply_steps(df, [{"op": "letters", "columns": ["a"]}])[0].equals(df)
    # Mixed: one part cannot be undone, so nothing changes.
    mixed = pl.DataFrame({"a": ["SÃ£o – SÃO"]})
    assert apply_steps(mixed, [{"op": "letters", "columns": ["a"]}])[0].equals(mixed)
    with pytest.raises(PipelineError, match="does not hold text"):
        apply_steps(pl.DataFrame({"a": [1]}), [{"op": "letters", "columns": ["a"]}])


@pytest.fixture
def towns(tmp_path):
    rows = range(120)
    pl.DataFrame(
        {
            "id": rows,
            "city": [
                ["São Paulo", broken("São Paulo", "cp1252"), "Oslo", broken("Łódź", "cp1252")][i % 4]
                for i in rows
            ],
            "weight": [99 if i % 10 == 0 else 50 + i % 20 for i in rows],
            "dose": [f"{i} mg" if i % 2 else f"{i}.5 MG" for i in rows],
            "seen": [f"2024-01-{1 + i % 28:02d}" for i in rows],
            "well": ["yes" if i % 3 else "no" for i in rows],
        }
    ).write_csv(tmp_path / "t.csv")
    p = lc.create(tmp_path / "p", task="classification")
    p.add(tmp_path / "t.csv")
    p.roles("t", id="id", well="target")
    return p


def test_broken_letters_are_found_and_repaired(towns):
    [found] = [f for f in towns.suggest_cleaning("t")["found"] if f["kind"] == "broken letters"]
    assert found["columns"] == ["city"] and found["rows"] == 60
    assert found["text"].startswith('city holds 2 values such as "') and 'They look like "' in found["text"]
    seen = towns.preview_step("t", found["steps"][0])
    assert seen["changed"] == [{"column": "city", "rows": 60}]
    [one] = seen["become_one"]
    assert one["to"] == "São Paulo" and one["values"] == 2 and one["rows"] == 60
    towns.steps("t", found["steps"])
    assert set(towns.frame("t")["city"]) == {"São Paulo", "Oslo", "Łódź"}
    assert not [f for f in towns.suggest_cleaning("t")["found"] if f["kind"] == "broken letters"]


def test_a_column_of_numbers_stays_one(towns):
    step = {"op": "replace", "column": "weight", "values": {"99": 98}}
    towns.steps("t", [step])
    assert towns.store.table_entry("t")["steps"] == [{**step, "type": "keep"}]
    weight = towns.frame("t")["weight"]
    assert weight.dtype.is_integer() and 98 in weight and 99 not in weight
    for values, fits in (({"99": "98.5"}, "number"), ({"99": "heavy"}, "text")):
        for ask in (towns.preview_step, lambda t, s: towns.steps(t, [s])):
            with pytest.raises(PipelineError, match="does not fit in 'weight'") as refused:
                ask("t", {"op": "replace", "column": "weight", "values": values})
            assert refused.value.code == "type_changes"
        towns.steps("t", [{"op": "replace", "column": "weight", "values": values, "type": fits}])
        now = towns.frame("t")["weight"]
        assert (now.dtype == pl.Float64 and 98.5 in now) if fits == "number" else "heavy" in now
    towns.steps("t", [{"op": "replace", "column": "seen", "values": {"2024-01-01": "2024-02-01"}}])
    assert towns.frame("t")["seen"].max().month == 2
    towns.steps("t", [{"op": "replace", "column": "weight", "values": {"99": ""}}])
    assert towns.frame("t")["weight"].null_count() == 12


def test_a_step_from_before_there_was_a_choice_gives_what_it_gave():
    df = pl.DataFrame({"n": [1, 2, None], "t": ["a", "b", None], "b": [True, None, False]})
    out, _ = apply_steps(
        df, [{"op": "replace", "columns": ["n", "t", "b"], "values": {"1": "one", "a": "x"}}]
    )
    assert out.to_dict(as_series=False) == {
        "n": ["one", "2", None],
        "t": ["x", "b", None],
        "b": ["true", None, "false"],
    }


def replaced(values: list, pairs: dict, **how) -> list:
    df = pl.DataFrame({"a": values}, schema={"a": pl.String})
    return apply_steps(df, [{"op": "replace", "column": "a", "values": pairs, **how}])[0]["a"].to_list()


def test_a_part_of_a_text_means_its_very_signs():
    assert replaced(["1.5 kg", "15 kg", None], {".": ","}, match="part") == ["1,5 kg", "15 kg", None]
    assert replaced(["a$b (c)", "A$B (C)"], {"a$b (c": "$1"}, match="part") == ["$1)", "A$B (C)"]
    assert replaced(["a$b (c)", "A$B (C)"], {"a$b (c": "$1"}, match="part", any_case=True) == ["$1)", "$1)"]
    assert replaced(["ÉCOLE", "école"], {"é": "e"}, match="part", any_case=True) == ["eCOLE", "ecole"]
    assert replaced(["kg", "", "5 kg"], {"kg": ""}, match="part") == [None, "", "5 "]
    # one after the other, in this order
    assert replaced(["ab"], {"a": "b", "b": "c"}, match="part") == ["cc"]


def test_a_pattern_keeps_what_its_brackets_found():
    assert replaced(["007", "0120", "x"], {"^0+": ""}, match="pattern") == ["7", "120", "x"]
    assert replaced(["5kg", "7 KG"], {r"(\d+) ?kg": "$1g"}, match="pattern", any_case=True) == ["5g", "7g"]
    for wrong in ("(a", "[", "*"):
        with pytest.raises(PipelineError, match="cannot be read") as refused:
            replaced(["a"], {wrong: "b"}, match="pattern")
        assert refused.value.code == "pattern" and "str.replace" not in str(refused.value)


def test_capitals_make_no_difference_for_whole_values():
    given = ["Oslo", "OSLO", "oslo ", None]
    assert replaced(given, {"oslo": "Rome"}, any_case=True) == ["Rome", "Rome", "oslo ", None]
    with pytest.raises(PipelineError, match="there twice"):
        replaced(given, {"oslo": "Rome", "OSLO": "Paris"}, any_case=True)


def test_what_a_replacement_cannot_do_is_refused(towns):
    for step, words in (
        ({"column": "city", "values": {"": "x"}, "match": "part"}, "Say which letters"),
        ({"column": "city", "values": {"a": "x"}, "match": "some"}, "match must be"),
        ({"column": "city", "values": {"a": "x"}, "type": "colour"}, "type must be"),
        ({"column": "weight", "values": {"9": "8"}, "match": "part"}, "only whole values"),
        ({"column": "city", "values": {"(": "x"}, "match": "pattern"}, "cannot be read"),
    ):
        with pytest.raises(PipelineError, match=words):
            towns.steps("t", [{"op": "replace", **step}])


def test_a_pattern_that_takes_too_long_is_refused(towns, monkeypatch):
    monkeypatch.setattr(data, "SLOWEST", -1.0)
    with pytest.raises(PipelineError, match="takes too long"):
        towns.steps("t", [{"op": "replace", "column": "city", "values": {"a+": "x"}, "match": "pattern"}])


def test_accents_go_only_where_they_are_accents():
    df = pl.DataFrame({"a": ["São  Tomé", "Ærø", "łódź", "Йод", "がく", None]})
    out, _ = apply_steps(df, [{"op": "tidy", "columns": ["a"], "accents": True}])
    assert out["a"].to_list() == ["Sao Tome", "Aero", "lodz", "Йод", "がく", None]


FIXES = [
    {"op": "letters", "columns": ["city"]},
    {"op": "tidy", "columns": ["city"], "accents": True, "case": "upper"},
    {
        "op": "replace",
        "column": "dose",
        "values": {r"^([\d.]+) ?mg$": "$1"},
        "match": "pattern",
        "any_case": True,
    },
    {"op": "replace", "column": "weight", "values": {"99": 98}, "type": "keep"},
]


@pytest.mark.parametrize("model", ["logistic", "random_forest", "neural_network"])
def test_new_rows_get_the_same_fixes_from_every_kind_of_model(towns, tmp_path, model):
    towns.steps("t", FIXES)
    towns.split("t", folds=3, seed=1)
    towns.register(towns.train(model), "towns")
    new = pl.DataFrame(
        {
            "id": [500, 501],
            "city": [broken("São Paulo", "cp1252"), "São Paulo"],
            "weight": [99, 98],
            "dose": ["7 MG", "7mg"],
            "seen": ["2024-01-05"] * 2,
        }
    )
    new.write_csv(tmp_path / "new.csv")
    towns.predict(1, tmp_path / "new.csv", tmp_path / "out.csv", output="both")
    out = pl.read_csv(tmp_path / "out.csv")
    one, other = out.drop([c for c in new.columns if c in out.columns]).rows()
    assert one == other


def test_fixes_are_told_in_words_and_kept_for_other_projects(towns):
    assert [report.step_words(s) for s in FIXES] == [
        "repair broken letters in city",
        "tidy the text in city (large letters, without accents)",
        r'in dose, replace the pattern "^([\d.]+) ?mg$" with "$1", capitals or not',
        'in weight, replace "99" with "98"',
    ]
    assert [library.plain_step(s) for s in FIXES] == FIXES
    names = {"city": "town", "dose": "amount"}
    assert [core.step_columns(core.rename_step(s, names)) for s in FIXES] == [
        {"town"},
        {"town"},
        {"amount"},
        {"weight"},
    ]


def made(df: pl.DataFrame, formula: str) -> list:
    return apply_steps(df, [{"op": "derive", "name": "made", "formula": formula}])[0]["made"].to_list()


@pytest.mark.parametrize("columns", [2, 3, 5])
def test_a_text_that_is_split_and_joined_is_the_same_again(tmp_path, columns):
    rng = random.Random(columns)
    texts = ["".join(rng.choice("ab,é;-") for _ in range(rng.randint(1, 14))) for _ in range(3000)]
    texts = [t.rstrip(",") for t in texts if t.strip(",")]  # a mark at the very end stands before nothing
    pl.DataFrame({"n": range(len(texts)), "t": texts}).write_parquet(tmp_path / "t.parquet")
    p = lc.create(tmp_path / "p", task="analysis")
    p.add(tmp_path / "t.parquet")
    found = p.split_column("t", "t", ",", into=columns)
    names = [s["name"] for s in found["steps"]]
    joined = {
        "op": "derive",
        "name": "again",
        "formula": f'join_all(",", {", ".join(f"[{n}]" for n in names)})',
    }
    p.steps("t", [*found["steps"], joined])
    df = p.frame("t")
    assert df["again"].to_list() == df["t"].to_list()
    # The numbers beside the columns are those of a plain loop.
    parts = [t.count(",") + 1 for t in df["t"] if t]
    assert found["more"] == sum(n > columns for n in parts) and found["fewer"] == sum(
        n < columns for n in parts
    )
    assert sum(one["rows"] for one in found["parts"]) == len(parts)


def test_a_column_is_split_by_what_its_rows_hold(towns, tmp_path):
    pl.DataFrame(
        {"name": ["Smith, Anna", "Berg, Bo", "Li, Cy, jr"] * 20, "code": ["AB-123", "CD-456", "E1-7"] * 20}
    ).write_csv(tmp_path / "names.csv")
    towns.add(tmp_path / "names.csv")
    found = towns.split_column("names", "name")
    assert found["mark"] == ", " and [s["name"] for s in found["steps"]] == ["name 1", "name 2", "name 3"]
    two = towns.split_column("names", "name", into=["last", "first"])
    assert (two["more"], two["fewer"]) == (20, 0)
    towns.steps("names", two["steps"])
    assert towns.frame("names").row(2, named=True)["first"] == "Cy, jr"
    by = towns.split_column("names", "name", pattern="[, ]+", into=2)["steps"]
    assert [s["formula"] for s in by] == ['part_by(name, "[, ]+", 1)', 'part_by(name, "[, ]+", 2)']
    cut = towns.split_column("names", "code", at=[2, 3])["steps"]
    assert [s["formula"] for s in cut] == ["cut(code, 1, 2)", "cut(code, 3, 3)", "cut(code, 4)"]
    assert made(towns.frame("names")[:1], cut[2]["formula"]) == ["123"]
    seen = towns.preview_step("names", {**cut[0], "name": "a"}, more=[{**cut[2], "name": "b"}])
    assert seen["examples"][0] == {"code": "AB-123", "a": "AB", "b": "123"}
    assert [c["rows"] for c in seen["changed"]] == [60, 60]
    for wrong, words in (
        ({"mark": ","} | {"pattern": ","}, "choose one"),
        ({"at": [3, 2]}, "from low to high"),
        ({"into": 1}, "2 to 20"),
        ({"into": ["name", "b"]}, "already a column"),
        ({"pattern": "("}, "cannot be read"),
        ({"mark": ""}, "at which mark"),
    ):
        with pytest.raises(PipelineError, match=words):
            towns.split_column("names", "code", **wrong)
    with pytest.raises(PipelineError, match="does not hold text"):
        towns.split_column("t", "weight")
    towns.roles("names", code="target")
    with pytest.raises(PipelineError, match="uses the target"):
        towns.split_column("names", "code", at=[2])


def test_numbers_and_marks_inside_a_text():
    df = pl.DataFrame({"a": ["Bo (Oslo) 1,234.5 kg", "-3 to −4", "5-10", "none", None, "x(y"]})
    assert made(df, "number_in(a)") == [1234.5, -3, 5, None, None, None]
    assert made(df, "number_in(a, 2)") == [None, -4, 10, None, None, None]
    assert made(df, 'inside(a, "(", ")")') == ["Oslo", None, None, None, None, None]
    assert made(df, 'inside(a, "(", "")') == ["Oslo) 1,234.5 kg", None, None, None, None, "y"]
    assert made(pl.DataFrame({"a": ["1.234,5 €", "2,5"]}), 'number_in(a, 1, ",")') == [1234.5, 2.5]
    df = pl.DataFrame({"a": ["x", None, None], "b": [1, 2, None]})
    assert made(df, 'join(" ", a, b)') == ["x 1", "2", None]
    assert made(df, 'join_all("-", a, b)') == ["x 1".replace(" ", "-"), "-2", None]
    for wrong in (
        'part(a, "", 1)',
        'part(a, ",", 0)',
        "cut(a, 3, 2)",
        'inside(a, "", "")',
        'number_in(a, 1, ";")',
        'join(" ")',
    ):
        with pytest.raises(PipelineError):
            core.compile_formula(wrong, df.schema)
            core.check_kinds(wrong, df.schema)


def test_the_command_line_splits_and_saves(towns, capsys):
    here = ["--project", str(towns.store.path)]
    assert main(["split-column", "t", "dose", "--at", " ", "--into", "amount,unit", "--save", *here]) == 0
    assert "dose is split into amount, unit." in capsys.readouterr().out
    assert set(towns.frame("t")["unit"]) == {"mg", "MG"}
    assert main(["split-column", "t", "seen", "--after", "x", *here]) != 0
