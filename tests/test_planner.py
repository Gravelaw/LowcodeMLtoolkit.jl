"""The planner against DuckDB itself: random questions give the same answer over the parts as over the whole tables.

DuckDB plays the databases here. How PostgreSQL and ClickHouse compare is tested in test_databases.py."""

from __future__ import annotations

import collections
import os
import random

import duckdb
import pytest

from lowcodeml import planner
from lowcodeml.planner import Column, outside, read, split
from lowcodeml.planner import Table as Shape
from lowcodeml.portable import PipelineError
from lowcodeml.sources import Rule, local_conditions

QUESTIONS = int(os.environ.get("LOWCODEML_TEST_QUESTIONS", 1500))
SHAPES = {
    "orders": {
        "id": Column("integer"), "customer": Column("integer"), "region": Column("text"),
        "amount": Column("number", (12, 2)), "d": Column("number"), "ts": Column("moment"),
        "x=1 AND y": Column("integer"), "Paid": Column("boolean"),
    },
    "events": {
        "id": Column("integer"), "customer": Column("integer"), "kind": Column("text"), "v": Column("number"),
        "ts": Column("date"),
    },
}  # fmt: skip
MADE = {
    "orders": """select (range%40)::bigint id, case when range%7=0 then null else (range%9)::int end customer,
      [null,'N','S','','a''b',e'a\\n(id = 1)\\nb','ä','Nord'][1+range%8] region, ((range*37)%100/4)::decimal(12,2) amount,
      case range%6 when 0 then 'nan'::double when 1 then null else range/3 end d,
      timestamp '2025-03-29 22:00' + range*interval 5 hour ts, (range%3)::int "x=1 AND y",
      [true,false,null][1+range%3] "Paid" from range(60)""",
    "events": """select (range%30)::ubigint id, case when range%5=0 then null else (range%11)::int end customer,
      ['buy','see',null,'N'][1+range%4] kind, (range%8)::double v, date '2025-03-29'+(range%9)::int ts from range(50)""",
}
LIKE = ["'N%'", "'a%b'", "'N'", "'%o%'", "'No_d%'", "'%'"]
# Where each table of a question lies: two in databases, one in the project.
PLACES = {"shop.orders": "orders", "shop.public.events": "events", "events": "events", "orders": "orders"}


def q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


class Questions:
    def __init__(self, seed: int, places: dict[str, str] = PLACES):
        self.r, self.places = random.Random(seed), places

    def value(self, target: str) -> str:
        texts = ["'N'", "'S'", "''", "'a''b'", "e'a\\n(id = 1)\\nb'", "'buy'", "'ä'", "'n'", "NULL"]
        times = ["'2025-03-30'", "'2025-03-30 02:30:00'", "'2025-04-02 00:00:00+05:30'", "timestamp '2025-04-01'",
                 "date '2025-04-02'", "current_timestamp - interval 1 year", "timestamptz '2025-04-01 03:00+02'",
                 "date '2025-04-10' - interval 3 day"]  # fmt: skip
        days = ["'2025-03-30'", "date '2025-04-02'", "'2025-04-01 12:00'", "timestamp '2025-04-01 12:00'",
                "date '2025-04-10' - 5", "current_date - 100", "timestamp '2025-04-02'"]  # fmt: skip
        numbers = ["1", "2", "5", "7", "2.5", "-1", "'5'", "1e1", "0", "2 + 3", "9007199254740993"]
        kinds = {"text": texts, "moment": times, "date": days, "boolean": ["true", "false", "'t'"]}
        return self.r.choice(kinds.get(target, numbers))

    def condition(self, among: list[tuple[str, str]], depth: int = 0) -> str:
        r = self.r
        alias, table = r.choice(among)
        column = r.choice(list(SHAPES[table]))
        target = SHAPES[table][column].target
        x = (f"{alias}." if r.random() < 0.75 else "") + q(column)
        op, k = r.choice(["=", "<", ">", "<=", ">=", "<>"]), r.random()
        value = lambda: self.value(target)  # noqa: E731
        if k < 0.36:
            return f"{x} {op} {value()}"
        if k < 0.41:
            return f"{value()} {op} {x}"
        if k < 0.49:
            return f"{x} between {value()} and {value()}"
        if k < 0.57:
            return f"{x} {r.choice(['in', 'not in'])} ({value()}, {value()})"
        if k < 0.66:
            return f"{x} is {r.choice(['', 'not '])}null"
        if k < 0.7 and target == "text":
            return f"{x} like {r.choice(LIKE)}"
        if k < 0.72 and target == "boolean":
            return r.choice([x, f"not {x}"])
        if k < 0.77:
            return f"({x} = {value()} or {x} in ({value()}, {value()}))"
        if k < 0.82 and depth < 2:
            return f"({self.condition(among, depth + 1)} {r.choice(['or', 'and'])} {self.condition(among, depth + 1)})"
        if k < 0.85:
            return f"not ({self.condition(among, 2)})"
        if k < 0.88:
            return f"coalesce({x}::varchar, '') {op} 'N'"
        if k < 0.92:
            return f"{alias}.customer {op} {r.choice(among)[0]}.customer"
        other = r.choice(list(self.places))
        inner = [("z", self.places[other])]
        if k < 0.97 and depth < 2:
            more = inner + ([] if r.random() < 0.7 else among)
            return (
                f"{alias}.customer {r.choice(['in', 'not in'])} (select {r.choice(['z.', ''])}customer from {other} z "
                f"where {self.condition(more, 2)})"
            )
        return f"exists (select 1 from {other} z where z.customer = {alias}.customer and {self.condition(inner, 2)})"

    def select(self) -> str:
        r = self.r
        place = r.choice(list(self.places))
        among = [("a", self.places[place])]
        text = f"{place} a"
        if r.random() < 0.15:
            text, among = place, [(place.split(".")[-1], self.places[place])]
        first = among[0][0]
        for alias in ("b", "c")[: r.choice([0, 1, 1, 1, 2])]:
            other = r.choice(list(self.places))
            how = r.choice(["join", "left join", "right join", "full join", "cross join", "natural join", "semi join",
                            "anti join", "asof join", "positional join", ",", "join", "left join"])  # fmt: skip
            near = r.choice(among)[0]
            text += f" {how} {other} {alias}"
            if how == "asof join":
                text += f" on {near}.customer = {alias}.customer and {near}.id >= {alias}.id"
            elif how not in ("cross join", "natural join", "positional join", ","):
                pair = [*among, (alias, self.places[other])]
                more = (
                    f" and {self.condition(pair if r.random() < 0.5 else pair[-1:], 2)}"
                    if r.random() < 0.5
                    else ""
                )
                text += (
                    " using (customer)"
                    if r.random() < 0.2 and len(among) == 1
                    else f" on {near}.customer = {alias}.customer{more}"
                )
            if how not in ("semi join", "anti join"):
                among.append((alias, self.places[other]))
        where = " and ".join(self.condition(among) for _ in range(r.randint(0, 3)))
        last = among[-1][0]
        chosen = r.choice(
            [
                f"count(*), count({last}.customer), min({last}.id)",
                f"{first}.customer k, count(*), max({first}.id)",
                f"{first}.id, {last}.customer",
                "*",
                f"{last}.*",
                f"{first}.customer as id, {first}.id as customer",
                f"{last}.*, count(*) over (partition by {first}.customer)",
                f"{first}",
            ]
        )
        return (
            f"select {chosen} from {text}"
            + (f" where {where}" if where else "")
            + (" group by 1" if " k," in chosen else "")
        )

    def first(self) -> str:
        """A table of orders in a database."""
        return next(p for p, table in self.places.items() if table == "orders" and "." in p)

    def one(self) -> str:
        k = self.r.random()
        if k < 0.75:
            return self.select()
        if k < 0.85:
            return f"select count(*) from ({self.select()}) union all select count(*) from ({self.select()})"
        if k < 0.95:
            return f"with t as ({self.select()}) select count(*), min(o.id) from t, {self.first()} o where {self.condition([('o', 'orders')], 2)}"
        return (
            f"with orders as (select * from {self.first()} where {self.condition([('orders', 'orders')], 2)}) "
            "select count(*) from orders"
        )


@pytest.fixture(scope="module")
def whole():
    """The databases and the project, all in one DuckDB."""
    db = duckdb.connect()
    db.execute("set timezone = 'UTC'")
    db.execute("attach ':memory:' as shop; create schema shop.public")
    for name, sql in MADE.items():
        db.execute(f"create table memory.main.{name} as {sql}")
        db.execute(f"create table shop.main.{name} as {sql}")
        db.execute(f"create table shop.public.{name} as {sql}")
    return db


def rules(table: str) -> dict[str, Rule]:
    return {c: Rule(c, "", k.target, "") for c, k in SHAPES[table].items()}


def over_parts(whole, sql: str) -> tuple[list, list[str], dict]:
    """The answer when each part holds no more than what the plan asks for."""
    there = {p: Shape(SHAPES[p[-1].lower()]) for p in outside(read(sql))}
    plan = split(sql, there, {n: list(c) for n, c in SHAPES.items()})
    db = duckdb.connect()
    db.execute("set timezone = 'UTC'")
    for name in MADE:
        rows = whole.sql(f"select * from memory.main.{name}").to_arrow_table()
        db.register("rows_", rows)
        db.execute(f"create table {name} as from rows_")
    for name, part in plan.parts.items():
        table = part.table.split(".")[-1]
        tests = local_conditions(rules(table), part.where, {c: q(c) for c in SHAPES[table]})
        rows = whole.sql(
            f"select {', '.join(map(q, part.columns))} from memory.main.{table}"
            + (f" where {' and '.join(tests)}" if tests else "")
            + (f" limit {part.limit}" if part.limit else "")
        ).to_arrow_table()
        db.register("rows_", rows)
        db.execute(f'create table "{name}" as from rows_')
    found = db.execute(plan.sql)
    return found.fetchall(), [c[0] for c in found.description], plan.parts


def alike(rows: list) -> list[str]:
    return sorted(map(repr, rows))


def test_random_questions_have_the_same_answer(whole):
    asked, seen = Questions(int(os.environ.get("LOWCODEML_TEST_SEED", 7))), collections.Counter()
    for _ in range(QUESTIONS):
        sql = asked.one()
        try:
            found = whole.execute(sql)
            want, names = found.fetchall(), [c[0] for c in found.description]
        except duckdb.Error:
            seen["no valid question"] += 1
            continue
        got, called, parts = over_parts(whole, sql)
        assert alike(got) == alike(want), sql
        assert called == names, sql
        seen["right"] += 1
        seen["conditions"] += sum(len(p.where) for p in parts.values())
        seen["fewer columns"] += sum(len(p.columns) < 5 for p in parts.values())
    assert seen["right"] > QUESTIONS * 0.6, seen
    assert seen["conditions"] > QUESTIONS * 0.3 and seen["fewer columns"] > QUESTIONS * 0.2, seen
    print(dict(seen))


@pytest.mark.parametrize(
    ("sql", "columns", "where"),
    [
        ("select id from shop.orders where region = 'N'", ["id", "region"], 1),
        ("select count(*) from shop.orders", ["Paid"], 0),
        ("select shop.orders.id from shop.orders where shop.orders.id > 3", ["id"], 1),
        ("select o.id from shop.orders o left join events e on e.id = o.id where e.id is null", ["id"], 0),
        ("select e.id from events e left join shop.orders o on o.id = e.id and o.region is null", ["id", "region"], 1),
        ("select id from shop.orders where ts >= now() - interval 7 day", ["id", "ts"], 1),
        ("select id from shop.orders where upper(region) = 'N'", ["id", "region"], 0),
        ("select id from shop.orders where region like 'No%'", ["id", "region"], 2),
        ("select id from shop.orders where id = 1 or id = 2", ["id"], 1),
        ("select id from shop.orders where id = 1 or region = 'N'", ["id", "region"], 0),
        ("select id from shop.orders where id > 1e3", ["id"], 0),
        ("select id from shop.orders where ts between '2025-04-02' and '2025-04-03'", ["id", "ts"], 2),
        # Beside a real time, the zone in the text counts. Between two texts it does not.
        ("select id from shop.orders where ts between '2025-04-02 00:00+05:30' and now()", ["id", "ts"], 0),
        ("select id from shop.orders where ts in ('2025-04-02 00:00+05:30', now())", ["id", "ts"], 0),
    ],
)  # fmt: skip
def test_what_is_sent(sql, columns, where):
    plan = split(sql, {("shop", "orders"): Shape(SHAPES["orders"])}, {"events": [*SHAPES["events"]]})
    [part] = plan.parts.values()
    assert set(part.columns) == set(columns) and len(part.where) == where


def test_a_few_rows_are_enough_for_a_look(whole):
    def limit(sql: str) -> tuple[int | None, bool]:
        plan = split(sql, {("shop", "orders"): Shape(SHAPES["orders"])}, {})
        return next(iter(plan.parts.values())).limit, plan.plain_rows

    assert limit("select * from shop.orders limit 10") == (10, True)
    assert limit("select id + 1 from shop.orders where region = 'N' limit 10 offset 5") == (15, True)
    assert limit("select * from shop.orders") == (None, True)
    for more in (
        "select * from shop.orders order by id limit 10",
        "select distinct region from shop.orders limit 10",
        "select sum(id) from shop.orders limit 10",
        "select id, row_number() over () from shop.orders limit 10",
        "select id from shop.orders where upper(region) = 'N' limit 10",
        "select id from shop.orders where region <> 'N' limit 10",
        "select region from shop.orders group by region limit 10",
        "select id from shop.orders limit 10%",
        "select unnest([1, id]) from shop.orders limit 10",
        "select id from shop.orders where id in (select id from shop.orders) limit 10",
    ):
        assert limit(more) == (None, False), more
    assert len(over_parts(whole, "select * from shop.orders where id < 9 limit 7")[0]) == 7


def test_two_tables_of_one_name_need_short_names():
    shape = Shape(SHAPES["orders"])
    with pytest.raises(PipelineError, match="short name"):
        split(
            "select * from shop.orders join mill.orders on true",
            {("shop", "orders"): shape, ("mill", "orders"): shape},
            {},
        )
    plan = split(
        "select a.id from shop.orders a join mill.orders b using (id) where a.id = 1",
        {("shop", "orders"): shape, ("mill", "orders"): shape},
        {},
    )
    assert [len(p.where) for p in plan.parts.values()] == [1, 0]


def test_a_column_without_a_name_is_called_as_it_was_written():
    known = {("shop", "k"): planner.Table({"id": planner.Column("integer", None)})}
    for query in (
        "select (select count(*) from shop.k), 1 + (select max(id) from shop.k where id > 3) union all select 1, 2",
        "select count(*), max(k.id) + 1, exists(select 1 from shop.k), 5 in (select id from shop.k) from shop.k",
    ):
        plan = planner.split(query, known, {})
        with duckdb.connect() as db:
            db.execute("create schema shop; create table shop.k as select 5::bigint id")
            wanted = [c[0] for c in db.execute(query).description]
            for part in plan.parts:
                db.execute(f"create view {part} as from shop.k")
            assert [c[0] for c in db.execute(plan.sql).description] == wanted
