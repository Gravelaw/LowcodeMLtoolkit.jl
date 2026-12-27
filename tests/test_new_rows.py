"""Copying only what changed: late rows, deleted rows, and when everything is copied after all."""

from __future__ import annotations

import datetime as dt
import json

import duckdb
import polars as pl
import pytest
import standin
from standin import StandIn

import lowcodeml as lc
from lowcodeml import connections, data, new_rows, pipelines, remote, store_files
from lowcodeml.portable import PipelineError

WAY = {"changed": "updated", "id": "id"}
T0 = dt.datetime(2025, 1, 5, 3, tzinfo=dt.UTC)  # the newest row is of 3 o'clock on this day


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.setenv("ITHAX_ML_HOME", str(tmp_path / "home"))
    made = StandIn("pw")
    connections.save(made.connection(), "pw")
    yield made
    remote.close_all()
    made.close()


@pytest.fixture
def store(server, tmp_path):
    project = lc.create(tmp_path / "p")
    project.add("shop:shop.events", "events")
    return project.store


def rows(store):
    return data.source_scan(store, "events").collect()


def at(server, change):
    before = server.changed
    server.changed = lambda df: change(before(df)) if "updated" in df.columns else before(df)


def new(server, id_, updated, value=1.0):
    row = pl.DataFrame({"id": [id_], "place": ["west"], "value": [value], "updated": [updated]})
    at(server, lambda df: pl.concat([df, row.cast(dict(df.schema))]))


def last(store):
    return pipelines.history(store, "events")[0]


def test_what_changed_comes_and_what_is_gone_goes(store, server, tmp_path):
    made = pipelines.save(store, "events", "events", least=0, changed_only={"events": WAY})
    assert made["changed_only"]["events"] == {"changed": "updated", "id": ["id"], "back": 1, "full": 7}
    assert any(
        "look back 1 day, compare the list of id, and copy everything every 7 days" in s
        for s in made["steps"]
    )
    pipelines.refresh(store, "events")  # how far the first copy reaches is not known, so this one is in full
    assert last(store)["copied"]["events"]["way"] == "all" and last(store)["result"] == "nothing new"

    new(server, 100, T0 + dt.timedelta(hours=2))
    new(server, 101, dt.datetime(2024, 5, 1, tzinfo=dt.UTC))  # entered late, with an old time
    changed = pl.col("id") == 95
    at(server, lambda df: df.with_columns(value=pl.when(changed).then(99.0).otherwise("value")))
    at(server, lambda df: df.filter(pl.col("id") >= 10))  # ten rows deleted, all of them old
    said = pipelines.refresh(store, "events")
    copied = last(store)["copied"]["events"]
    assert said["rows"]["events"] == [100, 92] and copied["way"] == "changed"
    assert (copied["added"], copied["changed"], copied["removed"]) == (2, 1, 10)
    assert copied["read"] < 30
    # The very same table as a copy of everything.
    other = lc.create(tmp_path / "hand")
    other.add("shop:shop.events", "events")
    assert other.store.table_entry("events")["snapshot"] == store.table_entry("events")["snapshot"]
    assert pipelines.refresh(store, "events")["result"] == "nothing new"


def test_a_change_without_its_time_waits_for_the_next_full_copy(store, server):
    pipelines.save(store, "events", "events", changed_only={"events": WAY})
    pipelines.refresh(store, "events")
    silently = pl.col("id") == 3
    at(server, lambda df: df.with_columns(value=pl.when(silently).then(-5.0).otherwise("value")))
    assert pipelines.refresh(store, "events")["result"] == "nothing new"

    reach = next(store.path.glob("pipelines/*/reach.json"))
    week = (dt.datetime.now(dt.UTC) - dt.timedelta(days=7)).isoformat()
    reach.write_text(json.dumps({k: v | {"full": week} for k, v in json.loads(reach.read_text()).items()}))
    assert pipelines.refresh(store, "events")["result"] == "done"
    assert rows(store).filter(pl.col("id") == 3)["value"].to_list() == [-5.0]
    assert last(store)["copied"]["events"]["way"] == "all"
    pipelines.refresh(store, "events")
    assert last(store)["copied"]["events"]["way"] == "changed"
    pipelines.refresh(store, "events", everything=True)
    assert last(store)["copied"]["events"]["way"] == "all"


def test_a_row_from_the_year_2099_hides_nothing(store, server):
    pipelines.save(store, "events", "events", changed_only={"events": WAY})
    new(server, 500, dt.datetime(2099, 1, 1, tzinfo=dt.UTC))
    pipelines.refresh(store, "events")
    fact = next(iter(json.loads(next(store.path.glob("pipelines/*/reach.json")).read_text()).values()))
    assert dt.datetime.fromisoformat(fact["until"]).year < 2099
    now, changed = dt.datetime.now(dt.UTC), pl.col("id") == 1
    at(
        server,
        lambda df: df.with_columns(
            updated=pl.when(changed).then(now).otherwise("updated").cast(df["updated"].dtype)
        ),
    )
    pipelines.refresh(store, "events")
    copied = last(store)["copied"]["events"]
    assert copied["way"] == "changed" and copied["changed"] == 1


def test_a_row_whose_time_went_back_is_fetched_by_its_id(store, server, tmp_path):
    pipelines.save(store, "events", "events", changed_only={"events": WAY})
    pipelines.refresh(store, "events")
    newest, then = pl.col("id") >= 95, dt.datetime(2024, 12, 20, tzinfo=dt.UTC)  # as after a restored backup
    at(
        server,
        lambda df: df.with_columns(
            value=pl.when(newest).then(-1.0).otherwise("value"),
            updated=pl.when(newest).then(then).otherwise("updated").cast(df["updated"].dtype),
        ),
    )
    pipelines.refresh(store, "events")
    copied = last(store)["copied"]["events"]
    assert copied["way"] == "changed" and copied["changed"] == 5
    other = lc.create(tmp_path / "hand")
    other.add("shop:shop.events", "events")
    assert other.store.table_entry("events")["snapshot"] == store.table_entry("events")["snapshot"]


def test_columns_that_differ_only_in_capitals_keep_their_own_values(server, tmp_path, monkeypatch):
    twins = pl.DataFrame({"id": [1, 2], "ID": [10, 20], "Id": ["a", "b"], "updated": [T0, T0]})
    kinds = {"id": "Int64", "ID": "Int64", "Id": "String", "updated": "DateTime64(3, 'UTC')"}
    monkeypatch.setitem(standin.TABLES, ("shop", "twins"), ("", kinds, twins))
    project = lc.create(tmp_path / "p")
    made = project.add("shop:shop.twins", "twins", where=[{"column": "ID", "op": ">", "value": 0}])
    here = data.source_scan(project.store, "twins").collect()
    assert here.columns == ["__row", "id", "ID_2", "Id_3", "updated"]
    assert here["ID_2"].to_list() == [10, 20] and here["Id_3"].to_list() == ["a", "b"]
    assert any("'ID' is called 'ID_2' here" in n for n in made["notes"])

    way = {"changed": "updated", "id": ["ID_2"]}
    pipelines.save(project.store, "twins", "twins", changed_only={"twins": way})
    assert pipelines.refresh(project.store, "twins")["result"] == "nothing new"
    row = pl.DataFrame({"id": [1], "ID": [30], "Id": ["c"], "updated": [T0 + dt.timedelta(hours=1)]})
    server.changed = lambda df: pl.concat([df, row]) if "ID" in df.columns else df
    assert pipelines.refresh(project.store, "twins")["result"] == "done"
    assert pipelines.history(project.store, "twins")[0]["copied"]["twins"]["way"] == "changed"
    assert data.source_scan(project.store, "twins").collect()["ID_2"].sort().to_list() == [10, 20, 30]


def test_texts_of_a_database_stay_texts(server, tmp_path, monkeypatch):
    texts = pl.DataFrame(
        {"id": [1, 2, 3], "code": ["1.10", "1.1", "(1)"], "point": ["(1,2)"] * 3, "none": ["N/A", "-", "x"]}
    )
    kinds = {"id": "Int64", "code": "String", "point": "String", "none": "String"}
    monkeypatch.setitem(standin.TABLES, ("shop", "texts"), ("", kinds, texts))
    project = lc.create(tmp_path / "p")
    made = project.add("shop:shop.texts", "texts")
    seen = store_files.read(data.view_path(project.store, "texts"))
    assert seen["code"].to_list() == ["1.10", "1.1", "(1)"] and seen["point"].to_list() == ["(1,2)"] * 3
    assert any("'none': 2 texts say that there is no value" in n for n in made["notes"])

    digits = texts.with_columns(code=pl.Series(["10", "20", "30"]))
    monkeypatch.setitem(standin.TABLES, ("shop", "texts"), ("", kinds, digits))
    made = project.add("shop:shop.texts", "digits")
    assert made["types"]["code"] == "category"
    assert any("'code' is text there" in n and "choose the type integer" in n for n in made["notes"])


def test_everything_is_copied_when_only_that_helps(store, server):
    pipelines.save(store, "events", "events", changed_only={"events": WAY})
    pipelines.refresh(store, "events")
    twice = lambda df: pl.concat([df, df.filter(pl.col("id") == 50)])  # noqa: E731
    at(server, twice)
    said = pipelines.refresh(store, "events")
    assert said["result"] == "done" and "id does not name one row each" in said["news"][0]
    assert rows(store).height == 101


def test_an_empty_or_halved_list_of_ids_stops_the_run(store, server):
    pipelines.save(store, "events", "events", changed_only={"events": WAY})
    pipelines.refresh(store, "events")
    before, all_of_it = store.manifest()["tables"], server.changed
    at(server, lambda df: df.head(40))
    with pytest.raises(PipelineError, check=lambda e: e.code == "rules"):
        pipelines.refresh(store, "events")
    server.changed = all_of_it
    at(server, lambda df: df.head(0))
    with pytest.raises(PipelineError, check=lambda e: e.code == "empty"):
        pipelines.refresh(store, "events")
    assert store.manifest()["tables"] == before


def test_settings_that_do_not_fit_are_named(store, server):
    def refused(match, **how):
        with pytest.raises(PipelineError, match=match):
            pipelines.save(store, "events", "events", changed_only={"events": how})

    refused("last changed. Choose one of: updated", changed="value")
    refused("place does not name one row", changed="updated", id="place")
    refused("'value' can't be an id", changed="updated", id=["value"])
    refused("Which column names each row", changed="updated")
    refused("no column 'nothing'", changed="updated", id=["nothing"])
    refused("Unknown setting: gone", changed="updated", gone="mark")
    pipelines.save(store, "events", "events", changed_only={"events": WAY})
    assert pipelines.save(store, "events", changed_only={"events": None})["changed_only"] == {}


def test_heavy_work_goes_on_with_fewer_threads():
    class Small:
        """A DuckDB whose memory is enough for one thread."""

        threads = 6

        def execute(self, sql):
            if "current_setting" in sql:
                return self
            if sql.startswith("set threads="):
                self.threads = int(sql.partition("=")[2])
            elif self.threads > 1 or sql == "never":
                raise duckdb.OutOfMemoryException("too much")
            return self

        def fetchone(self):
            return (self.threads,)

    db = Small()
    assert new_rows.run(db, "sort") is db and db.threads == 1
    with pytest.raises(duckdb.OutOfMemoryException):
        new_rows.run(db, "never")


def test_a_time_that_is_none_any_more_means_a_full_copy(store, server, monkeypatch):
    pipelines.save(store, "events", "events", changed_only={"events": WAY})
    pipelines.refresh(store, "events")
    about, kinds, table = standin.TABLES["shop", "events"]
    monkeypatch.setitem(standin.TABLES, ("shop", "events"), (about, {**kinds, "updated": "Date"}, table))
    server.changed = lambda df: (
        df.with_columns(pl.col("updated").cast(pl.Date)) if "updated" in df.columns else df
    )
    said = pipelines.refresh(store, "events")
    assert "the type of updated changed" in said["news"][0]
    assert pipelines.refresh(store, "events")["result"] == "nothing new"
    assert last(store)["copied"]["events"]["way"] == "changed"


def test_how_far_a_copy_reaches(tmp_path):
    def reach(value, clock=dt.datetime(2026, 3, 2, 6, tzinfo=dt.UTC)):
        pl.DataFrame({"t": [None, value]}).write_parquet(tmp_path / "t.parquet")
        return new_rows.until(tmp_path / "t.parquet", "t", clock.timestamp())

    assert reach(dt.date(2026, 2, 1)) == "2026-02-01" and reach(dt.date(2099, 2, 1)) == "2026-03-01"
    assert (
        reach(dt.datetime(2099, 1, 1)) == "2026-03-01 18:00:00"
    )  # no zone, so it may be behind by half a day
    assert reach(dt.datetime(2099, 1, 1, tzinfo=dt.UTC)) == "2026-03-02 06:00:00"
    assert new_rows.after("2026-03-01", 1) == "2026-02-28"
    assert new_rows.after("2026-03-01 18:00:00", 3) == "2026-02-26 18:00:00"
