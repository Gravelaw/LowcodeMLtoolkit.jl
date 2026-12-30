"""What can be deleted to free disk space, what would be lost, and deleting it.

Removing a table only takes it off the list of the project. Its files stay until someone deletes them here.
The small records (`meta.json`, `split.json`) are never deleted: the origin of a model and the looks at its
test rows can be shown for good. Importing the same file again brings its rows back.
"""

from __future__ import annotations

import contextlib
import shutil
import time
import uuid
from pathlib import Path

from . import across, data, editions, pipelines, registry, training, watch
from . import portable as core
from .jobs import busy_elsewhere
from .portable import PipelineError
from .project import Store, file_lock, held, read_json, replace
from .words import plural

ABANDONED = 24 * 3600  # seconds after which an unfinished file in .tmp belongs to nobody
RECORDS = {"meta.json", "split.json"}
CARD = {"manifest.json", "CARD.md"}  # what stays of a model version, so that its number is never used again


def disk_space(store: Store) -> dict:
    """What the project takes up, and which parts of it no table uses any more, largest first.

    `safe` items can be made again. The others hold the only copy in the project of an imported file, rows
    that a run still needs, or the record of a model in use; `loses` says what would stop working."""
    found = [{k: v for k, v in item.items() if k != "paths"} for item in _unused(store)]
    return {
        "items": found,
        "can_be_freed": sum(i["bytes"] for i in found),
        "project": _size(store.path),
        "disk_free": shutil.disk_usage(store.path).free,
    }


def free_space(store: Store, items: list[str], accept_losses: bool = False) -> dict:
    """Delete items of `disk_space` for good. Items that runs still need are refused unless `accept_losses`."""
    # New versions of tables that are made ready look unused until they are in place.
    with held(
        store.path / ".pipeline.lock",
        "Tables of this project are being updated. Try again when that is done.",
    ):
        return _free_space(store, items, accept_losses)


def _free_space(store: Store, items: list[str], accept_losses: bool) -> dict:
    if not items:
        raise PipelineError("Choose what to delete.", "usage")
    if job := busy_elsewhere(store):
        raise PipelineError(
            f"Something is still running in this project ({job['kind'].replace('_', ' ')}). "
            "Wait until it is done, then try again.",
            "locked",
        )
    trash = store.path / ".tmp" / f"trash-{uuid.uuid4().hex}"
    trash.mkdir(parents=True)
    # Imports put their files in place under the same lock, so what is unused here stays unused until it is gone.
    with file_lock(store.path / ".lock"):
        known = {i["id"]: i for i in _unused(store)}
        chosen = [known[i] for i in dict.fromkeys(items) if i in known]
        if len(chosen) < len(set(items)):
            _drop(trash)
            raise PipelineError("The list has changed since you opened it. Look at it again.", "stale")
        needed = [i for i in chosen if i["loses"]]
        if needed and not accept_losses:
            _drop(trash)
            raise PipelineError(
                "Some of this is still needed. " + " ".join(f"{i['title']}: {i['loses']}" for i in needed),
                "needed",
            )
        moved, blocked = 0, []
        for item in chosen:
            for path in item["paths"]:
                size = _size(path)
                try:
                    replace(path, trash / uuid.uuid4().hex)
                    moved += size
                except FileNotFoundError:
                    continue
                except OSError:  # Windows does not let go of a file that another program reads
                    blocked.append(item["title"])
                    break
    _drop(trash)
    freed = moved - (_size(trash) if trash.exists() else 0)
    if moved:
        store.audit(
            "disk space freed",
            deleted=[i["title"] for i in chosen if i["title"] not in blocked],
            bytes=freed,
            runs=sorted({r for i in chosen for r in i["runs"]}),
        )
    elif blocked:
        raise PipelineError(
            f"Nothing was deleted, because another program has these files open: {', '.join(blocked)}. "
            "Close it and try again.",
            "file_open",
        )
    return {"freed": freed, "deleted": [i["id"] for i in chosen], "still_open": blocked}


# ---- finding what is unused


def _unused(store: Store) -> list[dict]:
    manifest = store.manifest()
    live = {entry["snapshot"] for entry in manifest["tables"].values()} | pipelines.kept_rows(store, manifest)
    # Splits whose test rows were found in another table: the next version of the file is compared with them again.
    held = {
        f["split"] for e in manifest["tables"].values() for f in e.get("locked", {}).get("from", {}).values()
    }
    active = set(data.locks(manifest).values()) | held
    runs = training.list_runs(store)
    splits = [read_json(p) for p in sorted((store.path / "splits").glob("*/split.json"))]
    live |= {s["snapshot"] for s in splits if s["id"] in held}
    names = _names(store)
    found = []
    for record in sorted((store.path / "data").glob("*/meta.json")):
        folder = record.parent
        if folder.name in live:
            continue
        meta = read_json(record)
        mine = [s for s in splits if s["snapshot"] == folder.name]
        paths = [*_files(folder), *(f for s in mine for f in _files(store.path / "splits" / s["id"]))]
        name = names.get((meta["source"]["sha256"], meta["rows"]))
        old = name in manifest["tables"]
        found.append(
            {
                "id": f"data:{folder.name}",
                "kind": "table",
                "title": f"{'Earlier rows of ' if old else ''}{name or meta['source']['name']}",
                "about": f"{'Replaced' if old else 'Removed'} table, {meta['rows']:,} rows from "
                f"{meta['source']['name']}"
                + (
                    ", with its test rows. If these rows come back, nobody knows then which were test rows"
                    if mine
                    else ""
                ),
                "paths": paths,
                "runs": [r["id"] for r in runs if r["snapshot"] == folder.name],
                "exports": False,
            }
        )
    for split in splits:
        if split["snapshot"] in live and split["id"] not in active:
            found.append(
                {
                    "id": f"split:{split['id']}",
                    "kind": "split",
                    "title": f"Old split of {split['table']} ({split['id'][:8]})",
                    "about": f"{split['rows']['dev']:,} rows to learn from and {split['rows']['test']:,} test rows, "
                    "copied for a split that is no longer in use",
                    "paths": _files(store.path / "splits" / split["id"]),
                    # Groups and unusual rows are read from the imported file, not from the split.
                    "runs": [
                        r["id"]
                        for r in runs
                        if r["split"] == split["id"] and r["task"] not in core.PATTERN_TASKS
                    ],
                    "exports": True,
                }
            )
    found.append(
        {
            "id": "copies",
            "kind": "copies",
            "title": "Old working copies",
            "about": "Copies of your tables from before you changed their types or steps",
            "paths": _old_copies(store, manifest),
            "runs": [],
        }
    )
    found.append(
        {
            "id": "unfinished",
            "kind": "unfinished",
            "title": "Unfinished files",
            "about": "Left behind by an import or a job that was stopped",
            "paths": _abandoned(store),
            "runs": [],
        }
    )
    if kept := editions.editions(store):
        found.append(
            {
                "id": "editions",
                "kind": "editions",
                "title": "Saved files of the report",
                "about": f"{plural(len(kept), 'edition')}, each as it was sent",
                "paths": sorted((store.path / editions.FOLDER).glob("[0-9]*")),
                "runs": [],
                "loses": "You can no longer look up what an earlier file said. The report itself stays.",
            }
        )
    for record in watch.records(store):
        found.append(
            {
                "id": f"live:{record['model']}",
                "kind": "live",
                "title": f"Record of live use of {record['model']}",
                "about": "What the model was asked and answered while it was watched, and the outcomes added later",
                "paths": record["files"],
                "runs": [],
                "loses": f"The drift and accuracy over time of {record['model']} on the Deploy page start again. "
                "The model keeps working. It cannot be brought back.",
            }
        )
    if fetched := [f for k in across.kept(store) for f in (k["file"], k["file"].with_suffix(".json"))]:
        found.append(
            {
                "id": "fetched",
                "kind": "fetched",
                "title": "Rows that databases sent for queries",
                "about": "Kept so that the same question does not ask the database twice. A query that needs them later "
                "reads them there again",
                "runs": [],
                "paths": fetched,
            }
        )
    found += _versions(store)
    for item in found:
        item["bytes"] = sum(map(_size, item["paths"]))
        item["models"] = _models(store, item["runs"]) if item["runs"] else []
        item["loses"] = item.get("loses") or _losses(item, item.pop("exports", True))
        # Everything else can be made again from the import and the settings.
        item["safe"] = item["kind"] not in ("table", "live", "editions", "version") and not item["runs"]
    return sorted((i for i in found if i["paths"]), key=lambda i: -i["bytes"])


def _versions(store: Store) -> list[dict]:
    """Versions of models that are not live. A service that runs with one keeps it in memory until it stops."""
    out = []
    for model in registry.list_models(store):
        for version in model["versions"]:
            if version["production"]:
                continue
            name, folder = f"{model['name']}@{version['version']}", store.path / "models" / model["name"]
            state = "Taken out of use" if version["withdrawn"] else "Not in production"
            source = f"run {version['run']}" if version["run"] else "added from a file"
            out.append(
                {
                    "id": f"version:{name}",
                    "kind": "version",
                    "title": f"Model {name}",
                    "about": f"{state}. {version['label']}, {source}",
                    "paths": [p for p in _files(folder / f"{version['version']:04d}") if p.name not in CARD],
                    "runs": [],
                    "loses": f"{name} can no longer answer, be promoted or be packaged, and services that were "
                    f"started for it do not start again. Its model card stays."
                    + (
                        ""
                        if version["run"]
                        else " Its run is not in this project, so it cannot be registered again."
                    ),
                }
            )
    return out


def _losses(item: dict, exports: bool) -> str | None:
    """What will no longer work, in one or two sentences."""
    if not item["runs"]:
        return None
    many = len(item["runs"]) > 1
    lost = ["explained from its own rows", "scored on the test rows", "registered as a model"]
    if not exports:
        lost.append("exported")
    text = (
        f"{'Runs' if many else 'Run'} {', '.join(item['runs'])} {'keep their' if many else 'keeps its'} scores and "
        f"can still predict, but can no longer be {', '.join(lost[:-1])} or {lost[-1]}."
    )
    if item["models"]:
        text += f" Registered models keep working: {', '.join(item['models'])}."
    return text


def _models(store: Store, runs: list[str]) -> list[str]:
    return [
        f"{m['name']}@{v['version']}"
        for m in registry.list_models(store)
        for v in m["versions"]
        if v["run"] in runs
    ]


def _names(store: Store) -> dict[tuple, str]:
    """The last name each imported file had as a table, from the log."""
    return {
        (e["sha256"], e.get("rows")): e["table"]
        for e in store.audit_log()
        if e["event"] in ("table imported", "table made with SQL", "table copied")
    }


def _files(folder: Path) -> list[Path]:
    return sorted(p for p in folder.iterdir() if p.is_file() and p.name not in RECORDS)


def _old_copies(store: Store, manifest: dict) -> list[Path]:
    """Typed copies that no table uses. The list of steps next to a copy goes first: without it, a copy
    counts as not made yet."""
    current: dict[str, set[str]] = {}
    for table, entry in manifest["tables"].items():
        view, stems = (
            data.view_file(store, table, entry["steps"]),
            current.setdefault(entry["snapshot"], set()),
        )
        stems.add(view.stem)
        if lock := data.lock_of(store, table):
            stems.add(data.learn_file(store, table, view, training.get_split(store, lock))[0].name)
    old = [
        path
        for snapshot, stems in current.items()
        for path in (store.path / "data" / snapshot).glob("view-*")
        if path.stem not in stems
    ]
    return sorted(old, key=lambda p: (p.suffix != ".json", p.name))


def tidy(project: Path) -> None:
    """Delete what uploads and stopped programs left behind more than a day ago."""
    for path in (project / ".tmp").glob("*"):
        if time.time() - _touched(path) > ABANDONED:
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path, ignore_errors=True)
            else:
                with contextlib.suppress(OSError):  # still open on Windows
                    path.unlink(missing_ok=True)


def _abandoned(store: Store) -> list[Path]:
    folder, limit = store.path / ".tmp", time.time() - ABANDONED
    if not folder.is_dir():
        return []
    return [
        p
        for p in sorted(folder.iterdir())
        if max((_touched(f) for f in [p, *p.rglob("*")]), default=0) < limit
    ]


def _touched(path: Path) -> float:
    try:
        return path.lstat().st_mtime
    except OSError:  # gone in the meantime, so someone is working there
        return time.time()


def _size(path: Path) -> int:
    total = 0
    for file in [path] if path.is_file() else path.rglob("*"):
        with contextlib.suppress(OSError):  # a file may vanish while we look
            total += file.lstat().st_size if file.is_file() else 0
    return total


def _drop(folder: Path) -> None:
    """What cannot be deleted now is offered again later, as an unfinished file."""
    shutil.rmtree(folder, ignore_errors=True)
