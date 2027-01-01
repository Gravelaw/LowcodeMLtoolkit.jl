"""A folder with which a colleague who has the same files works every number of a report out again.

It holds the report, the code of every result, the versions of all packages, how each table was made and the checksums of
the files. It never holds a row. `repeat` makes a project of its own from the files, asks every question again and
compares each number.
"""

from __future__ import annotations

import contextlib
import re
import shutil
import tempfile
from importlib import metadata
from pathlib import Path
from typing import Any

from . import (
    __version__,
    combine,
    data,
    figures,
    further,
    holds,
    networks,
    own_code,
    renewal,
    report,
    reshape,
    sql,
    training,
)
from . import portable as core
from .portable import PipelineError
from .project import EXACT_FORMAT, Store, check_name, is_link, now, read_json, write_atomic, write_json
from .training import Progress, silent
from .typed import command
from .words import listed, plural

FILE = "pack.json"
CLOSE = 1e-6  # numbers of two computers can differ in the last digits
_OF_A_RUN = ("created", "label", "task", "model", "metric", "table", "snapshot", "spec", "summary", "rows")
_OF_A_RUN += ("threshold_rule", "baseline", "strategy", "source_sha256", "trained_as")
_OTHERS = "Other runs on the same rows"


# ---- making it


def pack(store: Store, folder: str | Path) -> dict:
    """Write the folder. Refuses while a result no longer fits its table, because its number could not come out again."""
    from .report_page import save_page

    folder, findings = Path(folder), report.findings(store)
    if folder.exists() and any(folder.iterdir()):
        raise PipelineError(f"{folder} is not empty. Name a new folder.", "exists")
    if not findings:
        raise PipelineError("The report is empty. Add a result first.", "usage")
    older = [f"{c['place']}. {c['title']}" for c in renewal.changed_results(store)]
    if older:
        raise PipelineError(
            f"The tables of {plural(len(older), 'result')} have changed since: {listed(older, 5)}. Update or remove "
            f"{'it' if len(older) == 1 else 'them'} first, or the numbers could not come out again.",
            "changed",
        )
    if holds.settings_of(report.words(store))["steps"] == "hide":
        raise PipelineError(
            "The file leaves out the values typed in steps and filters, and the folder cannot work without them. "
            "Choose to keep them on the Report page first, or send the report alone.",
            "choose",
        )
    asked = [_asked(store, i, f) for i, f in enumerate(findings, 1)]
    runs = _runs(store, findings)
    tables = _tables(store, findings, runs)
    folder.parent.mkdir(parents=True, exist_ok=True)
    work = folder.with_name(folder.name + ".part")
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir()
    try:
        save_page(store, work / "report.html")
        (work / "code").mkdir()
        for one, finding in zip(asked, findings, strict=True):
            write_atomic(work / "code" / one["code"], _code(finding, one))
        manifest = store.manifest()
        content = {
            "format": 2
            if manifest["format_version"] == EXACT_FORMAT
            else 1,  # 1 can be read by older versions
            "made": now(),
            "program": __version__,
            "project": {k: v for k, v in manifest.items() if k not in ("tables", "revision")},
            "tables": tables,
            "splits": [_split(store, k) for k in _splits(store, manifest, tables, runs)],
            "runs": {r["id"]: _run(store, r) for r in runs},
            "tested": [r["id"] for r in runs if _tested(store, r)],
            "results": asked,
        }
        write_json(work / FILE, content)
        for name in own_code.FILES:
            if (store.path / name).is_file():
                shutil.copy(store.path / name, work / name)
        for run in runs:
            if network := run["spec"].get("params", {}).get("network"):
                _network(store, network, work)
        write_atomic(work / "requirements.txt", _versions())
        write_atomic(work / "READ ME.txt", _read_me(content, store))
        if folder.exists():
            folder.rmdir()
        work.rename(folder)
    except BaseException:
        shutil.rmtree(work, ignore_errors=True)
        raise
    store.audit("report packed", results=len(asked))
    return {
        "folder": str(folder),
        "results": len(asked),
        "files": [{"file": f, "table": t["name"]} for t in tables for f in t["files"]],
        "without_numbers": [a["title"] for a in asked if not a["numbers"]],
        "own_code": [n for n in own_code.FILES if (folder / n).is_file()],
        "command": f"{command(None, 'repeat', folder)} --files FOLDER-WITH-THE-FILES",
    }


def _asked(store: Store, place: int, finding: dict) -> dict:
    """The question of a result and its numbers, as far as the file shows them."""
    asked = finding.get("request")
    title = finding.get("title") or "Result"
    if not asked:
        raise PipelineError(
            f"{place}. {title} was kept before the program noted what was asked. Make it again and remove this one.",
            "no_update",
        )
    chosen = holds.settings_of(report.words(store))
    shown = holds.without(finding, chosen["results"].get(finding["id"]) or {}, chosen["smallest"])
    request = {"action": asked["action"], "params": dict(asked["params"])}
    if asked["action"] == "summary":  # the other runs are not in the folder
        parts = [p["key"] for p in finding.get("more") or [] if p["key"] != "runs"]
        request["params"]["parts"] = parts
    numbers = {
        n["name"]: {"value": n["value"], "said": n["said"]}
        for n in figures.of_result(shown)
        if not n["name"].startswith(_OTHERS) and n["value"] != holds.HIDDEN
    }
    out = {
        "place": place,
        "title": title,
        "request": request,
        "numbers": numbers,
        "code": f"{place:02d}-{re.sub(r'[^a-z0-9]+', '-', title.lower()).strip('-')[:40] or 'result'}"
        + (".sql" if finding.get("query") else ".py"),
    }
    names = {c["key"]: c for c in finding.get("columns") or []}
    return out | ({"columns": list(names.values())} if names else {})


def _code(finding: dict, asked: dict) -> str:
    if finding.get("code"):
        return finding["code"].rstrip() + "\n"
    action, params = asked["request"]["action"], asked["request"]["params"]
    given = ", ".join(f"{k}={v!r}" for k, v in params.items() if v is not None)
    return (
        "import lowcodeml\nfrom lowcodeml.actions import run_action\n\n# Run this in the folder that holds the project.\n"
        'p = lowcodeml.open(".")\n'
        + (
            f"print(p.summary({params.get('run')!r}))\n"
            if action == "summary"
            else f"print(run_action(p.store, {action!r}, dict({given})))\n"
        )
    )


def _runs(store: Store, findings: list[dict]) -> list[dict]:
    from .methods import _runs as of_findings

    runs = of_findings(store, findings)
    for run in runs:
        if "spec" not in run or run["task"] in core.PATTERN_TASKS:
            raise PipelineError(
                f"Run {run['id']} looked for a pattern, and the program cannot repeat that yet. Remove its results, or "
                "send the report alone.",
                "no_update",
            )
        if run["spec"].get("model") == "stack" or run["model"] == "stack":
            raise PipelineError(
                f"Run {run['id']} is a stack of other runs, and the program cannot repeat that yet. Remove its "
                "results, or send the report alone.",
                "no_update",
            )
    return runs


def _run(store: Store, run: dict) -> dict:
    """What it takes to train the run again. No curve goes along, because its points can be single rows."""
    came = further.chosen_in(run)
    return {
        **{k: run[k] for k in _OF_A_RUN if k in run},
        **({"settings_from": {**came, "elsewhere": True}} if came else {}),
        **({"forests": 2} if _with_forest(run) and _grown_today(store, run) else {}),
        "split": run["split"],
    }


def _with_forest(run: dict) -> bool:
    """Whether a random forest learned from a column of labels. Stacks are never in a pack."""
    spec = run["spec"]
    return spec.get("model") == "random_forest" and not core.LABEL_TYPES.isdisjoint(
        (spec.get("inputs") or {}).values()
    )


def _grown_today(store: Store, run: dict) -> bool:
    """Forests hardly used labels in small tables before 2026-12-27. A run keeps the code that it was trained with."""
    engine = store.path / "runs" / run["id"] / "portable.py"
    return engine.is_file() and b'"min_data_per_group"' in engine.read_bytes()


def _older_forests(content: dict) -> list[str]:
    """Why the numbers of these runs can differ. A pack from before this was noted says nothing about its forests."""
    runs = [k for k, run in content["runs"].items() if _with_forest(run) and run.get("forests") != 2]
    if not runs:
        return []
    what = (
        f"Run {runs[0]} has a random forest" if len(runs) == 1 else f"Runs {listed(runs)} have random forests"
    )
    return [
        f"{what}. Since the end of December 2026 random forests learn more from columns of labels in tables up to a few "
        "thousand rows. The report seems to be older than that, so this can be why numbers differ."
    ]


def _tested(store: Store, run: dict) -> bool:
    return any(
        e["run"] == run["id"] and "scores" in e
        for e in training.get_split(store, run["split"])["evaluations"]
    )


def _tables(store: Store, findings: list[dict], runs: list[dict]) -> list[dict]:
    """The tables behind the results, those they were made from first."""
    known, out = store.manifest()["tables"], {}

    def add(name: str) -> None:
        if name in out:
            return
        if name not in known:
            raise PipelineError(f"The table {name} is no longer in the project.", "not_found")
        meta = data.table_meta(store, name)
        source, options = meta["source"], meta["options"]
        if "remote" in source or "live" in source:
            raise PipelineError(
                f"{name} has rows of a database, which can have other rows by now, so it cannot be made again from "
                "files.",
                "changed",
            )
        if "copied" in source or (source.get("inputs") and data.outdated(store, name)):
            why = (
                "is a copy of a table as it was"
                if "copied" in source
                else "was made from tables that changed since"
            )
            raise PipelineError(f"{name} {why}, so it cannot be made again from the files.", "changed")
        for parent in source.get("inputs") or {}:
            add(parent)
        files = source.get("files") or [{"name": source["name"], "sha256": source["sha256"]}]
        out[name] = {
            "name": name,
            "snapshot": known[name]["snapshot"],
            "rows": meta["rows"],
            "options": options,
            "inputs": list(source.get("inputs") or {}),
            "files": {} if source.get("inputs") else {f["name"]: f["sha256"] for f in files},
            "pattern": source["name"] if source.get("files") else None,
            "settings": {k: v for k, v in known[name].items() if k != "snapshot"},
        }

    for finding in findings:
        for name in finding.get("made") or {}:
            add(name)
    for run in runs:
        add(run["table"])
    return list(out.values())


def _splits(store: Store, manifest: dict, tables: list[dict], runs: list[dict]) -> list[str]:
    names = {t["name"] for t in tables}
    locks = [k for t, k in data.locks(manifest).items() if t in names]
    active = (manifest.get("active_split") or {}).get("id")
    return sorted(
        {*locks, *(r["split"] for r in runs)}, key=lambda k: k == active
    )  # the active one is made last


def _split(store: Store, key: str) -> dict:
    split = training.get_split(store, key)
    settings = training.split_options(split)
    if "keep" in settings:  # the other table may not be in the pack
        settings["rows"] = training.test_rows(store, key)
    return {"id": key, "table": split["table"], "settings": settings}


def _network(store: Store, name: str, work: Path) -> None:
    ref = name.split("@")[0]
    source = networks._home(store) / ref
    if source.is_dir() and not (work / "networks" / ref).exists():
        shutil.copytree(source, work / "networks" / ref)


def _versions() -> str:
    """The versions of this program and of everything it needs, as `pip` and `uv` read them."""
    seen: dict[str, str] = {}
    wanted = ["ithax-ml", "torch"]
    while wanted:
        name = wanted.pop()
        with contextlib.suppress(metadata.PackageNotFoundError):
            found = metadata.distribution(name)
            key = re.sub(r"[-_.]+", "-", found.metadata["Name"]).lower()
            if key in seen:
                continue
            seen[key] = found.version
            wanted += [re.split(r"[^\w.-]", r)[0] for r in found.requires or [] if "extra ==" not in r]
    lines = [f"{k}=={v}" for k, v in sorted(seen.items()) if k != "ithax-ml"]
    return "\n".join([f"# Ithax-ML {__version__}, and what it was running with", *lines, ""])


def _read_me(content: dict, store: Store) -> str:
    files = [f"  {f}  (SHA-256 {sha})" for t in content["tables"] for f, sha in t["files"].items()]
    return "\n".join(
        [
            "How to work out every number of report.html again",
            "",
            "1. Put these files in one folder. They are not in here, because they hold the data:",
            *files,
            f"2. Install Ithax-ML {content['program']}. requirements.txt has the versions of all packages.",
            "3. Run this in the folder above this one:",
            "",
            "   ithax-ml repeat THIS-FOLDER --files FOLDER-WITH-THE-FILES",
            "",
            "It makes a project of its own, asks every question again and compares each number. A file with other",
            "content is refused by name. The folder code has the code or SQL of each result.",
            "",
            "pack.json holds the steps, filters and settings with the values that were typed in them, and the numbers",
            "that report.html shows. It holds no row of the data.",
            "",
        ]
    )


# ---- repeating it


def repeat(
    folder: str | Path, files: str | Path, keep: str | Path | None = None, progress: Progress = silent
) -> dict:
    """Make the tables again from `files`, answer every question again and compare each number with the pack.

    `keep`: a new folder for the project that this makes. Otherwise it is removed at the end. Python code of the pack
    only runs after you have allowed it, as in any project."""
    folder, files = Path(folder), Path(files)
    if not (folder / FILE).is_file():
        raise PipelineError(
            f"There is no {FILE} in {folder}. Name the folder that somebody sent you.", "not_found"
        )
    content = read_json(folder / FILE)
    if content.get("format") not in (1, 2):
        raise PipelineError(
            "A newer version of Ithax-ML made this folder. Update the program first.", "newer"
        )
    _check_form(content, folder)
    _check_files(content, files)
    own = Path(keep) if keep else None
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
        place = own or Path(temporary) / "project"
        store = _project(content, folder, files, place, progress)
        notes = [f"Ithax-ML {__version__} here, {content['program']} there."] * (
            __version__ != content["program"]
        )
        notes += [
            f"The table {t['name']} came out with another order of rows or another form than before."
            for t in content["tables"]
            if store.table_entry(t["name"])["snapshot"] != t["snapshot"]
        ]
        renamed = _train(store, content, progress)
        results = []
        for i, one in enumerate(content["results"]):
            progress(
                f"Result {i + 1} of {len(content['results'])}: {one['title']}", i / len(content["results"])
            )
            results.append(_compare(store, one, renamed))
    if any(r["different"] for r in results):
        notes += _older_forests(content)
    same = sum(r["same"] for r in results)
    return {
        "ok": all(not r["different"] and not r["error"] for r in results),
        "numbers": sum(r["same"] + len(r["different"]) for r in results),
        "same": same,
        "results": results,
        "notes": notes,
        "project": str(own) if own else None,
    }


def _check_form(content: dict, folder: Path) -> None:
    """Refuse a folder that names a place outside of what it may read and write, before a table is read or anything is
    made. It comes from somebody else. Files are named without a folder, runs have a number, and nothing in it is a
    link. Links among the data files are the reader's own and are followed."""
    try:
        names = [
            name for t in content["tables"] for name in (*t["files"], t.get("pattern")) if name is not None
        ]
        fits = (
            all(isinstance(n, str) and n not in ("", "..") and Path(n).name == n for n in names)
            and all(re.fullmatch(r"[0-9]{1,9}", key) for key in content["runs"])
            and all(t["inputs"] or (t["files"] and "catalog" not in t["options"]) for t in content["tables"])
        )
        for table in content["tables"]:
            check_name(table["name"], "table name")
    except (KeyError, TypeError, AttributeError) as error:
        raise PipelineError(f"{FILE} is not complete.", "integrity") from error
    inside = [folder / name for name in (FILE, *own_code.FILES, "networks")]
    inside += (folder / "networks").rglob("*")
    if not fits or any(is_link(path) for path in inside):
        raise PipelineError(
            f"{folder} names files or runs that lie outside of the folders for them, so it could reach other places on "
            "this computer. Nothing was made from it. Ask whoever sent it to make the folder again.",
            "integrity",
        )


def _check_files(content: dict, files: Path) -> None:
    missing, other = [], []
    for table in content["tables"]:
        for name, sha in table["files"].items():
            path = files / name
            if not path.is_file():
                missing.append(name)
            elif core.sha256_file(path) != sha:
                other.append(name)
    if missing:
        raise PipelineError(f"{files} has no {listed(sorted(set(missing)), 10)}.", "not_found")
    if other:
        many = len(set(other)) > 1
        raise PipelineError(
            f"{listed(sorted(set(other)), 10)} {'are not the files' if many else 'is not the file'} that the report "
            f"was made from. {'Their' if many else 'Its'} content is different.",
            "different",
        )


def _project(content: dict, folder: Path, files: Path, place: Path, progress: Progress) -> Store:
    if place.exists() and any(place.iterdir()):
        raise PipelineError(f"{place} is not empty. Name a new folder.", "exists")
    about = content["project"]
    store = Store.create(place, about["task"], about.get("name"))
    more = {
        k: v
        for k, v in about.items()
        if k
        not in (
            "format_version",
            "revision",
            "name",
            "created",
            "tables",
            "locks",
            "active_split",
            "released",
        )
    }
    store.update(lambda m: m.update(more))
    for name in own_code.FILES:
        if (folder / name).is_file():
            shutil.copy(folder / name, store.path / name)
            own_code.require(store.path / name)
    if (folder / "networks").is_dir():
        shutil.copytree(folder / "networks", networks._home(store), dirs_exist_ok=True)
    for table in content["tables"]:
        name, options = table["name"], table["options"]
        progress(f"Making the table {name}", None)
        if not table["inputs"]:
            source = files / (table["pattern"] or next(iter(table["files"])))
            data.import_table(store, str(source) if table["pattern"] else source, name, **options)
        elif recipe := options.get("combine"):
            combine.save(store, name, **recipe)
        elif recipe := options.get("reshape"):
            reshape.save(store, name, **recipe)
        else:
            sql.save_query(store, options["sql"], name)

        def settle(manifest: dict, name: str = name, settings: dict = table["settings"]) -> None:
            made = {k: v for k, v in manifest["tables"][name].items() if k in ("snapshot", "place")}
            manifest["tables"][name] = {k: v for k, v in settings.items() if k != "place"} | made

        store.update(settle)
    for split in content["splits"]:
        progress(f"Setting rows of {split['table']} aside", None)
        _set_aside(store, split)
    return store


def _set_aside(store: Store, split: dict) -> None:
    """The same test rows. A pack from before groups were placed in another way does not say so."""
    training.make_split(store, split["table"], **{"balanced": True, **split["settings"]})


def _train(store: Store, content: dict, progress: Progress) -> dict[str, str]:
    """Train the runs of the report again. Returns their new numbers by the old ones."""
    renamed = {}
    for key, run in content["runs"].items():
        home = store.path / "runs" / key
        home.mkdir(parents=True)
        # Another split, so that it cannot be taken for the run that it is compared with.
        old = {
            **run,
            "split": "of the pack",
            "trials": [],
            "summary": run["summary"],
            "folds": [],
            "notes": [],
        }
        write_json(home / "run.json", old)
    before = {s["id"]: s for s in content["splits"]}
    for key, run in content["runs"].items():
        progress(f"Training run {key} again", None)
        split = before[run["split"]]
        _set_aside(store, split)  # the open one is trained on
        renamed[key] = renewal.training_again(store, {**run, "id": key, "split": "of the pack"}, progress)
        if key in content["tested"]:
            training.final_evaluation(store, renamed[key], by="ithax-ml repeat")
    return renamed


def _compare(store: Store, one: dict, renamed: dict[str, str]) -> dict:
    out: dict[str, Any] = {
        "place": one["place"],
        "title": one["title"],
        "same": 0,
        "different": [],
        "error": None,
    }
    params = dict(one["request"]["params"])
    for name in ("run", "model"):
        if str(params.get(name)) in renamed:
            params[name] = renamed[str(params[name])]
    for name in ("runs", "run_ids"):
        if params.get(name):
            params["runs"] = [renamed.get(str(r), r) for r in params.pop(name)]
    try:
        old = {"title": one["title"], "request": {"action": one["request"]["action"], "params": params}}
        old |= {"columns": one["columns"]} if "columns" in one else {}
        found = renewal.answer(store, old)
    except PipelineError as error:
        return {**out, "error": str(error)}
    numbers = {}
    for n in figures.of_result(found):
        name = n["name"]
        for was, is_ in renamed.items():
            name = name.replace(f"Run {is_}", f"Run {was}")
        numbers[name] = n
    for name, was in one["numbers"].items():
        now_ = numbers.get(name)
        if now_ and (now_["said"] == was["said"] or _close(now_["value"], was["value"])):
            out["same"] += 1
        else:
            out["different"].append({"name": name, "was": was["said"], "now": now_ and now_["said"]})
    return out


def _close(a: Any, b: Any) -> bool:
    try:
        return abs(a - b) <= CLOSE * max(abs(a), abs(b))
    except TypeError:
        return False


def in_words(found: dict) -> str:
    """The comparison for a terminal."""
    lines = [
        f"All {found['numbers']} numbers of the report came out again."
        if found["ok"] and found["numbers"]
        else f"{found['same']} of {found['numbers']} numbers came out again."
    ]
    for r in found["results"]:
        said = r["error"] or (
            f"{plural(r['same'], 'number')} the same"
            if not r["different"] and r["same"]
            else f"{len(r['different'])} different"
            if r["different"]
            else "answered again; it has only a picture, so there is no number to compare"
        )
        lines.append(f"{r['place']:3}  {r['title']}: {said}")
        lines += [
            f"       {d['name']}: {d['now'] or 'not there'}, was {d['was']}" for d in r["different"][:10]
        ]
    return "\n".join([*lines, *(f"note: {n}" for n in found["notes"])])
