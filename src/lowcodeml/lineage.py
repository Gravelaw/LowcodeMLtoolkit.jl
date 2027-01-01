"""What each table was made from, and what uses it: for the lists of tables, and before one is removed."""

from __future__ import annotations

from . import data, registry, training
from .actions import remove_table
from .portable import PipelineError
from .project import Store
from .words import listed, plural


def lineage(tables: dict, split: dict | None, runs: list[dict], models: list[dict]) -> dict[str, dict]:
    """For each table what it was made from and what uses it, as the menu of the workbench says it."""
    sources = {name: table["source"] for name, table in tables.items()}
    made_from = {
        name: [source["copied"]["table"]]
        if source.get("copied")
        else list({**source.get("inputs", {}), **source.get("made_from", {})})
        for name, source in sources.items()
    }
    out = {}
    for name in tables:
        mine = {r["id"] for r in runs if r["table"] == name}
        live = [m["name"] for m in models if any(v["production"] and v["run"] in mine for v in m["versions"])]
        rows = split and split["table"] == name and ("old test rows" if split["stale"] else "test rows")
        used = {
            "split": rows and f"new models learn from it, and {rows} are set aside",
            "runs": len(mine),
            "live_models": live,
            "tables": [other for other, names in made_from.items() if name in names],
        }
        out[name] = {
            "made_from": made_from[name],
            "removed_sources": [n for n in made_from[name] if n not in tables],
            "used_by": {k: v for k, v in used.items() if v},
        }
        out[name] = {k: v for k, v in out[name].items() if v}
    return out


def tables(store: Store) -> list[dict]:
    """The tables of a project with their size, what they were made from and what uses them."""
    found = store.manifest()
    entries = {name: data.table_meta(store, name) for name in found["tables"]}
    split = training.get_split(store) if found.get("active_split") else None
    ties = lineage(entries, split, training.list_runs(store), registry.list_models(store))
    return [
        {"table": name, "rows": meta["rows"], "columns": len(meta["columns"]), **ties[name]}
        for name, meta in entries.items()
    ]


def effects(used: dict) -> list[str]:
    """What the removal of a table means for what uses it, in sentences."""
    made, runs, out = used.get("tables", []), used.get("runs", 0), []
    if used.get("split"):
        out.append("The test rows set aside from it are no longer in use. Training needs a new split.")
    if made:
        out.append(
            f"{listed(made)} {'was' if len(made) == 1 else 'were'} made from it. The rows stay, but can no longer be "
            "updated from this table."
        )
    out += [f"{m}, in production, was trained on it and keeps working." for m in used.get("live_models", [])]
    if runs:
        out.append(
            f"{plural(runs, 'run')} used it, and {'keeps' if runs == 1 else 'keep'} working until you delete its files "
            "with ithax-ml space."
        )
    return out


def remove(store: Store, table: str, accept_losses: bool = False) -> dict:
    """Take a table out of the project. What uses it is said first, unless that is accepted."""
    store.table_entry(table)
    used = next(one for one in tables(store) if one["table"] == table).get("used_by", {})
    if used and not accept_losses:
        raise PipelineError(f"{table} is in use. {' '.join(effects(used))}", "needed")
    return remove_table(store, table)
