"""Changes made ready out of sight: all of them are put in place at once, or none."""

import polars as pl
import pytest

import lowcodeml as lc
from lowcodeml import combine, data, sql, training
from lowcodeml.draft import Draft


def project(tmp_path):
    p = lc.create(tmp_path / "demo", task="regression")
    for name, n in (("orders", 60), ("customers", 60)):
        file = tmp_path / f"{name}.csv"
        pl.DataFrame({"id": range(n), name[0]: [i % 7 for i in range(n)]}).write_csv(file)
        p.add(file, name)
    return p.store


def more_orders(tmp_path, draft):
    file = tmp_path / "new.csv"
    pl.DataFrame({"id": range(80), "o": [i % 5 for i in range(80)]}).write_csv(file)
    data.import_table(draft, file, "orders")


def test_all_tables_change_in_one_step_and_the_log_follows(tmp_path):
    store = project(tmp_path)
    old, revision = store.manifest(), store.manifest()["revision"]
    draft = Draft(store)
    more_orders(tmp_path, draft)
    combine.save(draft, "ready", base="orders", tables=["customers"], how="columns", on=[["id", "id"]])
    data.set_roles(draft, "ready", {"o": "target"})
    sql.save_query(draft, "SELECT o, count(*) AS n FROM ready GROUP BY o", "counts")
    split = training.make_split(draft, "ready")
    assert store.manifest() == old and len(store.audit_log()) == 3
    assert draft.made == {draft.now["tables"][t]["snapshot"] for t in ("orders", "ready", "counts")}

    def locks(manifest):
        manifest["active_split"] = draft.now["active_split"]
        manifest["locks"] = draft.now.get("locks", {})

    draft.place(store, ["orders", "ready", "counts"], locks, why="a new file")
    now = store.manifest()
    assert now["revision"] == revision + 1 and set(now["tables"]) == {
        "orders",
        "customers",
        "ready",
        "counts",
    }
    assert data.locks(now) == {"ready": split["id"]} and store.audit_intact()
    assert [e.get("why") for e in store.audit_log()[3:]] == ["a new file"] * len(draft.events)
    assert data.source_scan(store, "orders").select(pl.len()).collect().item() == 80


def test_nothing_changes_when_someone_else_was_faster(tmp_path):
    store = project(tmp_path)
    draft = Draft(store)
    more_orders(tmp_path, draft)
    store.update(lambda m: m["tables"]["orders"].update(steps=[{"op": "drop_duplicates", "columns": ["id"]}]))
    before = store.manifest()
    with pytest.raises(lc.PipelineError, match="orders was changed while"):
        draft.place(store, ["orders"])
    assert store.manifest() == before

    data.set_roles(store, "customers", {"c": "target"})
    draft = Draft(store)
    training.make_split(store, "customers")
    before = store.manifest()
    with pytest.raises(lc.PipelineError, match="Test rows of customers"):
        draft.place(store, ["orders", "customers"])
    assert store.manifest() == before
