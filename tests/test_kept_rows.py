"""A copy or a newer file can keep the test rows of the first table, and a run says when it learned from them."""

import json
import re
import subprocess
import sys

import numpy as np
import polars as pl
import pytest

pytest.importorskip("playwright")
from playwright.sync_api import expect
from test_ui import page, workbench  # noqa: F401

import lowcodeml
from lowcodeml import actions, data, locked, pack, store_files, summary, training
from lowcodeml.portable import PipelineError


def orders(first=0, last=1000):
    rng = np.random.default_rng(3)
    n = 3000
    size, price = rng.normal(50, 9, n).round(2), rng.uniform(1, 99, n).round(2)
    every = pl.DataFrame(
        {
            "number": np.arange(n),
            "customer": rng.integers(0, 80, n),
            "day": pl.Series(np.arange(n)).cast(pl.Date),
            "size": size,
            "price": price,
            "cost": (2 * size + price + rng.normal(0, 5, n)).round(2),
        }
    )
    return every[first:last]


def add(p, tmp_path, frame, name):
    frame.write_csv(tmp_path / f"{name}.csv")
    p.add(tmp_path / f"{name}.csv", name=name)
    p.roles(name, cost="target", number="id")


@pytest.fixture
def project(tmp_path):
    p = lowcodeml.create(tmp_path / "p", task="regression")
    add(p, tmp_path, orders(), "orders")
    p.split("orders")
    add(p, tmp_path, orders(0, 1300), "newer")
    return p


def rows(p, split, part="test"):
    return set(store_files.read(data.split_file(p.store, split["id"], part))["number"].to_list())


def says(p, run):
    return [c["text"] for c in summary.cautions(p.store, run) if c["about"] == "learned"]


def test_a_newer_file_keeps_them(project):
    p = project
    first = p.split("orders")
    [offer] = locked.keepable(p.store, "newer")
    assert (offer["table"], offer["rows"], offer["of"], offer["few"]) == ("orders", 200, 200, False)
    made = p.split("newer", keep="orders", folds=4)
    assert rows(p, made) == rows(p, first)
    assert rows(p, made, "dev") == set(range(1300)) - rows(p, first)
    assert len(made["rows"]["folds"]) == 4 and not made["warnings"]
    run = p.train("linear")
    assert not says(p, run)
    # Both tables show the same rows, and neither shows a test row.
    for table in ("orders", "newer"):
        assert not set(p.query(f"SELECT number FROM {table}")["number"]) & rows(p, first)


def test_new_ones_are_said_on_every_run(project, tmp_path):
    p = project
    first = p.split("orders")
    made = p.split("newer")
    seen = len(rows(p, made, "dev") & rows(p, first))
    assert seen > 100
    [note] = [w for w in made["warnings"] if "--keep" in w]
    assert note.startswith("200 of the 200 test rows of orders are in this table too")
    run = p.train("linear")
    expected = (
        f"This run learned from {seen} of the 200 test rows of orders. Its own score is right. "
        "On the test rows of orders it would look too good."
    )
    assert says(p, run) == [expected]
    assert expected in [c["text"] for c in p.summary(run["id"])["cautions"]]
    # A run of the first table learned from no test row of the other one that it does not name.
    p.split("orders")
    assert "of newer" in says(p, p.train("linear"))[0]
    # It is still said once the table is gone.
    actions.remove_table(p.store, "newer")
    assert says(p, training.get_run(p.store, run["id"])) == [expected]


def test_it_is_said_when_the_first_table_is_split_later(tmp_path):
    p = lowcodeml.create(tmp_path / "p", task="regression")
    add(p, tmp_path, orders(), "orders")
    add(p, tmp_path, orders(0, 1300), "newer")
    p.split("newer")
    run = p.train("linear")
    assert not says(p, run)
    first = p.split("orders", seed=5)
    assert len(rows(p, first)) == 200
    assert "test rows of orders" in says(p, training.get_run(p.store, run["id"]))[0]


def test_open_test_rows_are_not_offered(project, tmp_path):
    """The first file is here once more, and its table has newer rows with test rows of their own."""
    p = project
    first = p.split("orders")
    add(p, tmp_path, orders(0, 1300), "orders")
    now = p.split("orders", seed=5)
    add(p, tmp_path, orders(), "again")
    assert first["id"] in str(p.store.table_entry("again")["locked"])
    assert first["id"] not in {f["split"] for f in locked.keepable(p.store, "again")}
    assert {f["split"] for f in locked.keepable(p.store, "newer")} == {now["id"]}


def test_the_same_file_twice(project, tmp_path):
    p = project
    first = p.split("orders")
    add(p, tmp_path, orders(), "again")
    assert rows(p, p.split("again", keep="orders")) == rows(p, first)
    made = p.split("again", seed=7)
    run = p.train("linear")
    seen = len(rows(p, made, "dev") & rows(p, first))
    assert f"learned from {seen} of the 200 test rows of orders" in says(p, run)[0]


def test_groups_stay_whole(tmp_path):
    p = lowcodeml.create(tmp_path / "p", task="regression")
    add(p, tmp_path, orders(), "orders")
    p.roles("orders", customer="group")
    first = rows(p, p.split("orders"))
    add(p, tmp_path, orders(0, 1300), "newer")
    p.roles("newer", customer="group")
    [offer] = locked.keepable(p.store, "newer")
    assert "why" not in offer
    made = p.split("newer", keep="orders")
    test, dev = rows(p, made), rows(p, made, "dev")
    who = dict(orders(0, 1300).select("number", "customer").iter_rows())
    assert first < test and not {who[n] for n in test} & {who[n] for n in dev}


def test_groups_that_would_take_most_rows(project):
    """The test rows of the first table are spread over nearly all groups."""
    p = project
    p.roles("newer", customer="group")
    [offer] = locked.keepable(p.store, "newer")
    assert "rows with the same customer stay together" in offer["why"]
    with pytest.raises(PipelineError, match=r"would be test rows instead of 200\. Set new ones aside"):
        p.split("newer", keep="orders")
    made = p.split("newer")
    assert made["rows"]["test"] < 400
    assert any("They cannot be kept: rows with the same customer" in w for w in made["warnings"])
    # A column that a formula makes is only known when the rows are set aside.
    p.roles("newer", customer="feature")
    p.steps("newer", [{"op": "derive", "name": "half", "formula": "customer * 2"}])
    p.roles("newer", half="group")
    with pytest.raises(PipelineError, match="rows with the same half stay together"):
        p.split("newer", keep="orders")


def customers(seed, answers, n=2000):
    """The same customers each time, with other answers. Those who pay more leave more often."""
    rng, now = np.random.default_rng(seed), np.random.default_rng(1000 * (seed + 1) + answers)
    pays = rng.normal(0, 1, n).round(3)
    left = now.random(n) < 1 / (1 + np.exp(1 - 1.5 * pays))
    columns = {"customer_id": np.arange(n) + 5000, "pays": pays, "since": rng.integers(1, 4000, n)}
    return pl.DataFrame(columns | {"left": np.where(left, "yes", "no")})


def two_months(tmp_path, one, two, **roles):
    p = lowcodeml.create(tmp_path / "p", task="classification")
    for name, frame in (("january", one), ("february", two)):
        frame.write_csv(tmp_path / f"{name}.csv")
        p.add(tmp_path / f"{name}.csv", name=name)
        p.roles(name, left="target", **roles)
        if name == "january":
            p.split(name)
    return p


@pytest.mark.parametrize("named", [True, False])
def test_a_test_row_stays_one_when_its_answer_changes(tmp_path, named):
    """Else only rows whose answer stayed the same would be the test, and any model would look too good."""
    gaps, stayed = [], []
    for seed in range(5):
        one, two = customers(seed, 1), customers(seed, 2)
        if not named:
            one, two = one.drop("customer_id"), two.drop("customer_id")
        (tmp_path / str(seed)).mkdir()
        p = two_months(tmp_path / str(seed), one, two, **({"customer_id": "id"} if named else {}))
        [offer] = locked.keepable(p.store, "february")
        assert (offer["rows"], offer["of"], "why" in offer) == (400, 400, False)
        scores = []
        for keep in ("january", None):
            made = p.split("february", keep=keep, seed=seed)
            scores.append(p.final_evaluation(p.train("logistic")["id"])["scores"]["accuracy"])
            if keep:
                test = store_files.read(data.split_file(p.store, made["id"], "test"))["__row"]
                assert len(test) == 400
                stayed.append((one["left"].gather(test) == two["left"].gather(test)).mean())
        gaps.append(scores[0] - scores[1])
    assert max(stayed) < 0.8  # many test rows have another answer now
    assert abs(np.mean(gaps)) < 0.03


def test_more_than_the_answer_changed(tmp_path):
    """The column that names each row finds it. Without one nobody can tell, and new rows are proposed."""
    one, two = customers(0, 1), customers(0, 2)
    other = one["left"] != two["left"]
    two = two.with_columns(since=pl.when(other).then(pl.col("since") + 1).otherwise("since"))
    first = tmp_path / "named"
    first.mkdir()
    p = two_months(first, one, two[200:], customer_id="id")
    there = len(rows_of(p, "january") & set(range(200, 2000)))
    [offer] = locked.keepable(p.store, "february")
    assert (offer["rows"], "why" in offer) == (there, False)  # those that are gone say nothing
    (tmp_path / "not").mkdir()
    p = two_months(tmp_path / "not", one.drop("customer_id"), two.drop("customer_id"))
    [offer] = locked.keepable(p.store, "february")
    assert "of the 400 were not found. They are gone or changed, maybe together with left" in offer["why"]
    with pytest.raises(PipelineError, match=r"give it the use Id\. Set new ones aside"):
        p.split("february", keep="january")
    made = p.split("february")
    assert any("Test rows of january are in this table too" in w for w in made["warnings"])


def rows_of(p, table):
    return set(
        store_files.read(data.split_file(p.store, data.locks(p.store.manifest())[table], "test"))["__row"]
    )


def test_rows_that_only_the_answer_tells_apart(tmp_path):
    rng = np.random.default_rng(0)
    one = pl.DataFrame({"plan": rng.integers(0, 30, 1000), "area": rng.integers(0, 9, 1000)})
    one = one.with_columns(cost=pl.Series(rng.normal(9, 2, 1000)))
    p = lowcodeml.create(tmp_path / "p", task="regression")
    for name in ("first", "second"):
        one[: 1000 if name == "first" else 990].write_csv(tmp_path / f"{name}.csv")
        p.add(tmp_path / f"{name}.csv", name=name)
        p.roles(name, cost="target")
        if name == "first":
            p.split(name)
    [offer] = locked.keepable(p.store, "second")
    assert offer["why"] == "without cost, they cannot be told apart from other rows."


def test_answers_that_are_not_known_yet(tmp_path):
    one = customers(0, 1)
    two = one.with_columns(left=pl.when(pl.int_range(pl.len()) % 4 > 0).then("left"))
    p = two_months(tmp_path, one, two, customer_id="id")
    blank = len([r for r in rows_of(p, "january") if r % 4 == 0])
    [offer] = locked.keepable(p.store, "february")
    assert offer["why"] == f"{blank} of them have no left in this table."
    with pytest.raises(PipelineError, match=r"have no left in this table\. Set new ones aside"):
        p.split("february", keep="january")


def test_time_until_something_happens(tmp_path):
    """A year later everybody was watched for longer, and it happened to more of them."""
    rng, n = np.random.default_rng(0), 1500
    base = pl.DataFrame(
        {"patient_id": np.arange(n) + 1, "age": rng.integers(20, 90, n), "dose": rng.random(n)}
    )
    until, seen = rng.exponential(900, n), rng.integers(100, 700, n)
    p = lowcodeml.create(tmp_path / "p", task="survival")
    for name, more in (("first", 0), ("later", 365)):
        frame = base.with_columns(
            days=pl.Series(np.minimum(until, seen + more).round() + 1),
            died=pl.Series(np.where(until <= seen + more, "yes", "no")),
        )
        frame.write_csv(tmp_path / f"{name}.csv")
        p.add(tmp_path / f"{name}.csv", name=name)
        p.roles(name, days="target", died="event", patient_id="id")
        if name == "first":
            p.split(name, positive="yes")
    [offer] = locked.keepable(p.store, "later")
    assert (offer["rows"], "why" in offer) == (300, False)
    p.split("later", keep="first", positive="yes")
    assert rows_of(p, "later") == rows_of(p, "first")


def test_shared_test_rows_count_once(project, tmp_path):
    p = project
    p.split("newer", keep="orders")
    add(p, tmp_path, orders(0, 1400), "third")
    p.split("third")
    [text] = says(p, p.train("linear"))
    assert re.search(r"learned from \d+ of the 200 test rows of (orders and newer|newer and orders)", text)


def test_few_rows_are_said(project, tmp_path):
    p = project
    add(p, tmp_path, orders(0, 3000), "large")
    [offer] = [k for k in locked.keepable(p.store, "large") if k["table"] == "orders"]
    assert offer["few"]
    made = p.split("large", keep="orders")
    assert any("Only 200 of 3,000 rows are test rows" in w for w in made["warnings"])


def test_where_they_cannot_be_kept(project, tmp_path):
    p = project
    p.roles("newer", day="time")
    with pytest.raises(PipelineError, match="learn from rows that came after"):
        p.split("newer", keep="orders")
    p.roles("newer", day="feature")
    with pytest.raises(PipelineError, match="cannot be kept here"):
        p.split("newer", keep="nothing")
    add(p, tmp_path, orders(700, 1700), "later")  # fewer than half of the test rows
    assert not locked.keepable(p.store, "later")
    p.roles("newer", cost="feature", price="target")
    assert not locked.keepable(p.store, "newer")


def test_a_look_at_the_rows_counts_for_both(project):
    p = project
    p.split("orders")
    run = p.train("linear")
    p.final_evaluation(run["id"])
    made = p.split("newer", keep="orders")
    assert len(training.get_split(p.store, made["id"])["evaluations"]) == 1
    second = p.train("linear")
    assert "already used 1 time" in p.final_evaluation(second["id"])["warning"]
    assert len(p.split("orders")["evaluations"]) == 2


def test_do_it_again_keeps_them(project, tmp_path):
    p = project
    first = rows(p, p.split("orders"))
    p.split("newer", keep="orders")
    orders(0, 1500).write_csv(tmp_path / "newer.csv")
    p.again("newer", tmp_path / "newer.csv")
    now = training.get_split(p.store, data.locks(p.store.manifest())["newer"])
    assert now["settings"]["keep"] == "orders" and rows(p, now) == first and now["rows"]["dev"] == 1300
    # Rows without them get new ones, and that is said.
    orders(1000, 2200).write_csv(tmp_path / "newer.csv")
    done = p.again("newer", tmp_path / "newer.csv")
    now = training.get_split(p.store, data.locks(p.store.manifest())["newer"])
    assert "keep" not in now["settings"] and now["rows"]["test"] == 240
    assert "The test rows of orders are not found in newer any more" in json.dumps(done, default=str)


def test_do_it_again_says_why_it_draws_new_ones(project, tmp_path):
    p = project
    p.split("newer", keep="orders")
    frame = orders(0, 1500).with_columns(cost=pl.when(pl.col("number") % 3 > 0).then("cost"))
    frame.write_csv(tmp_path / "newer.csv")
    done = p.again("newer", tmp_path / "newer.csv")
    now = training.get_split(p.store, data.locks(p.store.manifest())["newer"])
    assert "keep" not in now["settings"]
    assert "of them have no cost in this table. Set new ones aside. That was done." in json.dumps(
        done, default=str
    )


def test_an_export_repeats_them(project, tmp_path):
    p = project
    p.split("newer", keep="orders")
    for run in (p.train("linear"), p.find_groups("newer", 2)):
        out = p.export(run["id"], tmp_path / run["id"])["path"]
        done = subprocess.run([sys.executable, "run.py"], cwd=out, capture_output=True, text=True)
        assert done.returncode == 0, done.stdout + done.stderr


def test_a_packed_split_needs_no_other_table(project, tmp_path):
    p = project
    first = rows(p, p.split("orders"))
    made = p.split("newer", keep="orders")
    packed = json.loads(json.dumps(pack._split(p.store, made["id"])))
    q = lowcodeml.create(tmp_path / "q", task="regression")
    add(q, tmp_path, orders(0, 1300), "newer")
    pack._set_aside(q.store, packed)
    assert rows(q, training.get_split(q.store)) == first


def test_the_window_proposes_to_keep_them(page, workbench, tmp_path):  # noqa: F811
    p = lowcodeml.create(tmp_path / "projects" / "shop", task="regression")
    add(p, tmp_path, orders(), "orders")
    first = p.split("orders")
    add(p, tmp_path, orders(0, 1300), "newer")
    page.goto(workbench)
    expect(page.get_by_role("link", name="shop").first).to_be_visible()
    page.evaluate("() => { location.hash = '#/shop/data?table=newer&choose=rows'; }")
    which, share = page.get_by_label("Which test rows"), page.get_by_label("Test rows (%)")
    expect(which).to_have_value("orders")
    expect(share).to_be_hidden()
    which.select_option("")
    expect(share).to_be_visible()
    expect(page.get_by_text("Models can learn from them here, and each run then says so.")).to_be_visible()
    which.select_option("orders")
    page.get_by_role("button", name="Set aside", exact=True).click()
    expect(page.get_by_text("The test rows are set aside").first).to_be_visible(timeout=30_000)
    made = training.get_split(p.store, data.locks(p.store.manifest())["newer"])
    assert made["settings"]["keep"] == "orders" and rows(p, made) == rows(p, first)
    p.split("newer")
    run = p.train("linear")
    page.evaluate(f"() => {{ location.hash = '#/shop/model?run={run['id']}'; }}")
    expect(
        page.get_by_text(re.compile("This run learned from \\d+ of the 200 test rows of orders"))
    ).to_be_visible()
    # Where they cannot be kept, new ones are chosen and the reason is there.
    p.roles("newer", customer="group")
    page.evaluate("() => { location.hash = '#/shop/data?table=newer&choose=rows'; }")
    expect(
        page.get_by_text("The test rows of orders cannot be kept: rows with the same customer")
    ).to_be_visible()
    expect(which).to_be_hidden()
    expect(share).to_be_visible()
