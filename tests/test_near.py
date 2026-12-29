"""The same person twice: which pairs are found, what the answers do, and merging with a rule for each column."""

import datetime as dt
import json
import random

import polars as pl
import pytest
from test_gate import NO, YES, T, ask, new_home, server

import lowcodeml as lc
from lowcodeml import data, library, near
from lowcodeml import portable as core
from lowcodeml.cli import main
from lowcodeml.portable import ROW, PipelineError, apply_steps

FIRST, LAST, TOWNS, STREETS = 400, 1500, 150, 600


def word(r: random.Random) -> str:
    letters = "".join(r.choice("bdfghklmnrstv") + r.choice("aeiou") for _ in range(r.randint(1, 3)))
    return letters + r.choice(["", "n", "s", "r", "l"])


def typo(r: random.Random, text: str) -> str:
    i, kind = r.randrange(len(text)), r.random()
    if kind < 0.25 and i < len(text) - 1:
        return text[:i] + text[i + 1] + text[i] + text[i + 2 :]
    if kind < 0.5:
        return text[:i] + text[i + 1 :]
    if kind < 0.75:
        return text[:i] + r.choice("abcdefghijklmnopqrstuvwxyz") + text[i + 1 :]
    return text[:i] + r.choice("aeiou") + text[i:]


def made_up(people: int, copies: int, seed: int = 0) -> pl.DataFrame:
    """People, many of them in families at one address, and changed copies of some. `who` says who is who."""
    r = random.Random(seed)
    first = [word(r).title() for _ in range(FIRST)]
    last = [word(r).title() + r.choice(["", "sen", "berg", "man"]) for _ in range(LAST)]
    towns = [word(r).title() + "stad" for _ in range(TOWNS)]
    streets = [word(r).title() + " street" for _ in range(STREETS)]
    often = [1 / (i + 3) for i in range(LAST)]
    rows = []
    while len(rows) < people:
        surname, town = r.choices(last, often)[0], r.choices(towns, often[:TOWNS])[0]
        address, phone = f"{r.randint(1, 150)} {r.choice(streets)}", "".join(r.choices("0123456789", k=8))
        for _ in range(r.choices([1, 2, 3, 4], [0.6, 0.2, 0.12, 0.08])[0]):
            own = "".join(r.choices("0123456789", k=8))
            rows.append(
                {
                    "name": f"{r.choices(first, often[:FIRST])[0]} {surname}",
                    "born": dt.date(1930, 1, 1) + dt.timedelta(days=r.randint(0, 30_000)),
                    "town": town,
                    "address": address,
                    "phone": phone if r.random() < 0.5 else own,
                }
            )
    rows = [one | {"who": i} for i, one in enumerate(rows[:people])]
    for i in r.sample(range(people), copies):
        copy = dict(rows[i])
        for change in r.sample(
            ["name", "turned", "born", "moved", "phone", "blank", "married"], r.randint(1, 3)
        ):
            given, _, surname = copy["name"].rpartition(" ")
            if change == "name":
                copy["name"] = typo(r, copy["name"])
            elif change == "turned":
                copy["name"] = f"{surname.strip(',')}, {given.strip(',')}"
            elif change == "born" and copy["born"]:
                copy["born"] = copy["born"].replace(day=r.randint(1, 28))
            elif change == "moved":
                copy |= {"town": r.choice(towns), "address": f"{r.randint(1, 150)} {r.choice(streets)}"}
            elif change == "phone":
                copy["phone"] = "".join(r.choices("0123456789", k=8))
            elif change == "blank":
                copy[r.choice(["born", "phone", "address"])] = None
            else:
                copy["name"] = f"{given.strip(',')} {r.choice(last)}"
        rows.append(copy)
    r.shuffle(rows)
    return pl.DataFrame(rows, infer_schema_length=None)


def test_of_500_copies_at_least_450_are_in_the_first_600_pairs():
    df = made_up(10_000, 500)
    who, rows = df["who"].to_numpy(), df.drop("who")
    pairs = near.find(rows, near.kinds_of(rows.lazy()))["pairs"]
    right = pl.Series(who[pairs["a"].to_numpy()] == who[pairs["b"].to_numpy()])
    assert right.head(600).sum() >= 450
    assert right.filter(pairs["chance"] >= near.LIKELY).mean() > 0.9


@pytest.fixture
def p(tmp_path):
    r = random.Random(4)
    df = made_up(400, 25, 1).with_row_index("n")
    df = df.with_columns(
        code=pl.format("P{}", "n"),
        weight=pl.Series([round(r.uniform(50, 90), 1) for _ in range(len(df))]),
        left=pl.Series([r.choice(["yes", "no"]) for _ in range(len(df))]),
    ).drop("n")
    df.drop("who").write_parquet(tmp_path / "people.parquet")
    made = lc.create(tmp_path / "work", task="classification")
    made.add(tmp_path / "people.parquet")
    made.roles("people", left="target")
    made.who = dict(zip(df["code"], df["who"], strict=True))
    return made


def judged(p, pairs):
    same = [x["ids"] for x in pairs if p.who[x["ids"][0]] == p.who[x["ids"][1]]]
    return same, [x["ids"] for x in pairs if x["ids"] not in same]


def test_answers_make_a_column_that_keeps_a_split_apart(p):
    seen = p.near_records("people")
    assert (seen["id"], seen["name"]) == ("code", "same_record")
    assert "left" not in seen["compare"] and "code" not in seen["compare"]
    same, different = judged(p, seen["pairs"])
    assert len(same) >= 18
    made = p.same_records("people", "code", same, different)
    assert made["group"] and made["answered"] == {"same": len(same), "different": len(different), "unsure": 0}
    table = p.frame("people")
    assert len(table) == 425  # nothing is merged
    value = dict(zip(table["code"], table["same_record"], strict=True))
    assert all(value[a] == value[b] for a, b in same) and not any(value[a] == value[b] for a, b in different)
    assert table["same_record"].n_unique() == 425 - made["rows"] + made["groups"]
    # What was answered is not asked again, and neither is what follows from two answers.
    again = p.near_records("people")
    asked = {tuple(sorted(x["ids"])) for x in again["pairs"]}
    assert not asked & {tuple(sorted(x)) for x in [*same, *different]}
    assert again["compare"] == seen["compare"]
    p.split("people")
    test = set(data.scoped_scan(p.store, "people")[0].collect()["code"])
    assert all((a in test) == (b in test) for a, b in same)


@pytest.mark.parametrize("model", ["logistic", "neural_network"])
def test_a_model_learns_and_answers_for_new_rows(p, tmp_path, model):
    same, _ = judged(p, p.near_records("people")["pairs"])
    p.same_records("people", "code", same)
    p.steps(
        "people", [*steps(p), {"op": "dedupe", "columns": ["same_record"], "take": {"weight": "average"}}]
    )
    p.split("people")
    run = p.train(model)["id"]
    p.frame("people").drop(ROW, "left", "same_record").head(1).write_csv(tmp_path / "one.csv")
    p.predict(run, tmp_path / "one.csv", tmp_path / "out.csv")
    assert pl.read_csv(tmp_path / "out.csv").height == 1


def steps(p):
    return p.store.table_entry("people")["steps"]


def test_answers_that_disagree_are_refused_and_can_be_taken_back(p):
    p.same_records("people", "code", [["P1", "P2"], ["P2", "P3"]])
    before = p.store.manifest()
    with pytest.raises(PipelineError, match="both are the same as") as error:
        p.same_records("people", "code", [], [["P3", "P1"]])
    assert error.value.code == "answers_differ" and p.store.manifest() == before
    p.same_records("people", "code", [], [["P3", "P2"], ["P1", "P3"]])  # the later answer wins
    value = dict(zip(*p.frame("people").select("code", "same_record").get_columns(), strict=True))
    assert (value["P2"], value["P3"]) == ("P1", "P3")
    p.same_records("people", "code", [], forget=[["P1", "P2"]])
    assert steps(p) == [] and "same_record" not in p.frame("people").columns
    with pytest.raises(PipelineError, match="No row that you can see has code = P999"):
        p.same_records("people", "code", [["P1", "P999"]])


def test_answers_follow_new_names_and_a_newer_file(p, tmp_path):
    p.same_records("people", "code", [["P1", "P2"]])
    p.rename("people", {"code": "id", "same_record": "person"})
    p.same_records("people", "id", [["P4", "P5"]])
    assert [s["op"] for s in steps(p)].count("replace") == 1
    newer = pl.read_parquet(tmp_path / "people.parquet").sort("weight").filter(pl.col("code") != "P5")
    newer.write_parquet(tmp_path / "newer.parquet")
    p.add(tmp_path / "newer.parquet", "people")
    value = dict(zip(*p.frame("people").select("id", "person").get_columns(), strict=True))
    assert value["P1"] == value["P2"] == "P1" and value["P4"] == "P4" and value["P6"] == "P6"
    assert p.near_records("people")["answered"]["same"] == 2


def test_a_row_without_a_name_of_its_own_stands_alone(tmp_path):
    p = lc.create(tmp_path / "work", task="analysis")
    rows = pl.DataFrame(
        {"code": [f"P{i}" for i in range(1, 7)], "name": list("abcdef"), "income": [1, 2, 3, 4, 5, 6]}
    )
    p.add(rows, "t")
    p.same_records("t", "code", [["P1", "P2"], ["P5", "P6"]])
    p.steps("t", [*p.store.table_entry("t")["steps"], MERGE])
    assert p.frame("t")["income"].to_list() == [3, 3, 4, 11]
    codes = {"blank": ["P1", "P2", None, None, None, "P6"], "twice": ["P1", "P2", "P2", "P4", "P5", "P6"]}
    for name, code in codes.items():
        rows.with_columns(code=pl.Series(code)).write_csv(tmp_path / f"{name}.csv")
        made = p.add(tmp_path / f"{name}.csv", "t")
        assert any("Each of them stands alone" in n and "'code'" in n for n in made["notes"]), made["notes"]
        wanted = {"blank": [3, 3, 4, 5, 6], "twice": [1, 2, 3, 4, 11]}[name]
        assert p.frame("t")["income"].to_list() == wanted
        assert data.step_log(p.store, "t")[1]["apart"] == {"blank": 3, "twice": 2}[name]
    rows.write_csv(tmp_path / "right.csv")
    assert not any("stands alone" in n for n in p.add(tmp_path / "right.csv", "t")["notes"])
    with pytest.raises(PipelineError, match="cannot be kept with saved fixes"):
        library.plain_step(p.store.table_entry("t")["steps"][1])


MERGE = {"op": "dedupe", "columns": ["same_record"], "take": {"income": "total"}}


def test_rows_that_differ_only_in_the_id_are_counted(tmp_path):
    p = lc.create(tmp_path / "work", task="analysis")
    rows = made_up(300, 0).drop("who").with_row_index("code")
    p.add(pl.concat([rows, rows.head(12).with_columns(code=pl.col("code") + 1000)]), "t")
    seen = p.near_records("t")
    assert seen["equal"] == 12 and seen["id"] == "code" and not seen["hidden"]
    p.steps("t", [{"op": "dedupe", "columns": seen["others"]}])
    assert len(p.frame("t")) == 300 and p.near_records("t")["equal"] == 0


def test_a_short_table_is_compared(tmp_path):
    p = lc.create(tmp_path / "work", task="analysis")
    p.add(
        pl.DataFrame(
            {"id": [1, 2, 3, 4], "name": ["Anna Berg", "Ana Berg", "Bo", "Cy"], "town": ["O"] * 3 + ["R"]}
        ),
        "t",
    )
    assert p.near_records("t")["pairs"][0]["ids"] == [1, 2]


def test_ids_can_be_numbers(tmp_path):
    p = lc.create(tmp_path / "work", task="analysis")
    p.add(pl.DataFrame({"id": [7, 8, 9], "name": ["Anna Berg", "Ana Berg", "Bo"]}), "t")
    p.same_records("t", "id", [[7, 8]])
    assert p.frame("t")["same_record"].to_list() == ["7", "7", "9"]


def test_locked_test_rows_are_neither_shown_nor_answered(p):
    p.split("people")
    hidden = set(p.who) - set(data.scoped_scan(p.store, "people")[0].collect()["code"])
    assert hidden
    seen = p.near_records("people", shown=1000)
    assert not hidden & {i for x in seen["pairs"] for i in x["ids"]}
    with pytest.raises(PipelineError, match="No row that you can see"):
        p.same_records("people", "code", [[sorted(hidden)[0], sorted(set(p.who) - hidden)[0]]])
    merge = {"op": "dedupe", "columns": ["phone"], "take": {"weight": "average"}}
    for work in (lambda: p.steps("people", [merge]), lambda: clean_look(p, merge)):
        with pytest.raises(PipelineError, match="Test rows are set aside"):
            work()


def clean_look(p, step):
    from lowcodeml.clean import preview_step

    return preview_step(p.store, "people", step)


def test_too_many_pairs_are_refused_before_the_work(tmp_path):
    p = lc.create(tmp_path / "work", task="analysis")
    p.add(pl.DataFrame({"id": range(8000), "town": ["Oslo", "Rome"] * 4000, "born": range(8000)}), "t")
    with pytest.raises(PipelineError, match="Most come from town"):
        p.near_records("t", {"town": "name"}, together=["town"])
    with pytest.raises(PipelineError, match="is blank or the same in several rows"):
        p.near_records("t", {"town": "name"}, id="town")
    with pytest.raises(PipelineError, match="can be compared as name, date, code, number"):
        p.near_records("t", {"town": "words"})


# ---- merging


@pytest.mark.parametrize("seed", range(6))
@pytest.mark.parametrize("keep", ["first", "last", "highest"])
def test_a_merge_is_that_of_a_plain_loop(seed, keep):
    r = random.Random(seed)
    some = [None, float("nan"), 1.0, 2.0, 5.0]
    rows = [
        {ROW: i, "who": r.choice("abcdef"), "day": r.randint(1, 99), "t": r.choice([None, "x", "y"])}
        | {how: r.choice(some) for how in core.TAKES}
        for i in range(60)
    ]
    take = {how: how for how in core.TAKES} | {"t": "filled"}
    step = {"op": "dedupe", "columns": ["who"], "keep": keep, "take": take}
    step |= {"by": "day"} if keep == "highest" else {}
    got, _ = apply_steps(pl.DataFrame(rows, infer_schema_length=None), [step])
    want = []
    for who in {x["who"] for x in rows}:
        those = [x for x in rows if x["who"] == who]
        stays = {"first": those[0], "last": those[-1], "highest": max(those, key=lambda x: x["day"])}[keep]
        order, out = [stays, *(x for x in those if x is not stays)], dict(stays)
        for column, how in take.items():
            there = [x[column] for x in order if x[column] is not None and x[column] == x[column]]
            ways = {"filled": lambda v: v[0], "highest": max, "lowest": min, "total": sum}
            ways["average"] = lambda v: sum(v) / len(v)
            out[column] = ways[how](there) if there else None
        want.append(out)
    want = pl.DataFrame(want, schema=got.schema).sort(ROW)
    for one, two in zip(got.sort(ROW).to_dicts(), want.to_dicts(), strict=True):
        assert one == pytest.approx(two)


def test_a_merge_says_what_it_takes_and_refuses_what_makes_no_sense(p):
    good = {"op": "dedupe", "columns": ["phone"], "take": {"born": "highest", "address": "filled"}}
    seen = clean_look(p, good)
    assert {c["column"] for c in seen["changed"]} == {"born", "address"}
    p.steps("people", [good])
    p.rename("people", {"born": "birthday"})
    assert (
        steps(p)[0]["take"] == {"born": "highest", "address": "filled"} or "birthday" in steps(p)[0]["take"]
    )
    for wrong, said in (
        ({"take": {"born": "newest"}}, "take says for each column how"),
        ({"take": {"phone": "filled"}}, "phone is the same in these rows already"),
        ({"take": {"born": "highest"}, "keep": "none"}, "a row that stays"),
        ({"take": {"born": "average"}}, "holds no numbers"),
        ({"take": {"nobody": "filled"}}, "nobody"),
    ):
        with pytest.raises(PipelineError, match=said):
            p.steps("people", [{"op": "dedupe", "columns": ["phone"], **wrong}])


def test_an_average_of_whole_numbers_asks_for_decimals():
    df = pl.DataFrame({ROW: [0, 1], "who": ["a", "a"], "n": [1, 2]})
    step = {"op": "dedupe", "columns": ["who"], "take": {"n": "average"}}
    with pytest.raises(PipelineError, match="Change its type to number first"):
        apply_steps(df, [step])
    assert apply_steps(df, [step | {"take": {"n": "total"}}])[0]["n"].to_list() == [3]


# ---- the other doors


def test_the_command_line(p, capsys, tmp_path, monkeypatch):
    monkeypatch.chdir(p.store.path)
    assert main(["near", "people", "--compare", "name=name", "born=date", "--together", "born,name:3"]) == 0
    assert "Are these the same?" in capsys.readouterr().out
    (tmp_path / "answers.csv").write_text("a,b,answer\nP1,P2,same\nP3,P4,Different\n")
    assert main(["near", "people", "--id", "code", "--answers", str(tmp_path / "answers.csv")]) == 0
    out = capsys.readouterr().out
    assert "same_record is the same for 2 rows in 1 group" in out and "1 different" in out
    (tmp_path / "answers.csv").write_text("P1,P2,maybe\n")
    assert main(["near", "people", "--id", "code", "--answers", str(tmp_path / "answers.csv")]) == 2


@pytest.mark.anyio
async def test_an_assistant_gets_numbers_and_no_pair(tmp_path):
    home = new_home(tmp_path)
    [(_, error, text)] = await ask(server(tmp_path), [("find_near_records", T)])
    assert not error and "pairs" not in json.loads(text) and "compared" in text
    assert home is None or "judged" not in text


@pytest.mark.anyio
async def test_an_assistant_gets_no_small_number(tmp_path):
    p = new_home(tmp_path)
    rows = {
        "id": range(40),
        "name": [f"n{i}" for i in range(40)],
        "phone": ["x1", "x1", *(f"p{i}" for i in range(38))],
    }
    p.add(pl.DataFrame(rows), "people")
    asked = {"project": "demo", "table": "people", "compare": {"phone": "code"}, "together": ["phone"]}
    [(_, error, text)] = await ask(server(tmp_path), [("find_near_records", asked)])
    assert not error and json.loads(text)["compared"] == "a few", text


@pytest.mark.anyio
async def test_an_assistant_asks_before_it_changes_who_is_the_same(tmp_path):
    p = new_home(tmp_path)
    p.same_records("staff", "id", [p.frame("staff")["id"].to_list()[:2]])
    before = p.store.table_entry("staff")["steps"]
    other = [before[0], before[1] | {"values": {"1": "9"}}]
    age = {"op": "derive", "name": "x", "formula": "1"}
    call = lambda steps: ("set_table_steps", T | {"steps": steps})  # noqa: E731
    for steps in ([], other, [*before, {"op": "replace", "column": "same_record", "values": {"3": "4"}}]):
        [(_, error, text)] = await ask(server(tmp_path), [call(steps)], reply=NO)
        assert error and p.store.table_entry("staff")["steps"] == before, text
    [(_, error, text)] = await ask(server(tmp_path), [call([{"step": 1}, {"step": 2}, age])], reply=NO)
    assert not error, text  # the answers stay as they are
    [(_, error, text)] = await ask(server(tmp_path), [call([])], reply=YES)
    assert not error and p.store.table_entry("staff")["steps"] == [], text
