"""Networks that the user drew, and the user's own blocks.

A network belongs to a project: networks/<name>/0001.json, 0002.json and so on. A saved version never changes, so a run
can always say which drawing it learned with. A block of the user's own is kept for all projects, in the user's home
folder, in the same way. A network holds a copy of every block it uses, so it does not change when a block does, and it
works on a computer that has never seen the block.

What a drawing means is in portable_network.py. This file keeps drawings, and compares them with the table."""

from __future__ import annotations

import copy
import functools
import itertools
import json
import math
import re
import shutil
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl

from . import data as tables
from . import portable as core
from . import portable_forecast as pf
from . import portable_network as pn
from .own_code import home_folder
from .portable import PipelineError
from .project import Store, check_name, digest, file_lock, now, read_json, write_json

LOOK_ROWS = 20_000  # rows that tell which columns a network will see
FEW_ROWS = 1_000
FAR_AWAY = 10  # spreads from the average, from which one value can pull a network around
MOST_TRIED = 8  # settings of blocks that a search looks at when nobody names them

# ---------------------------------------------------------------- blocks that come with the app


def _node(key: str, kind: str, **settings: Any) -> dict:
    return {"id": key, "kind": kind, "settings": settings}


BUILT_IN = {
    "Residual block": {
        "about": "Two layers with a way around them. What comes in is added to what they found, so many of these in a row "
        "still learn well.",
        "nodes": [
            _node("entry", "entry"),
            _node("normalize_1", "normalize", over="batch"),
            _node("dense_1", "dense", units=0, activation="relu"),
            _node("dropout_1", "dropout", rate=0.1),
            _node("dense_2", "dense", units=0, activation="none"),
            _node("join_1", "join", how="add"),
            _node("exit", "exit"),
        ],
        "edges": [
            ["entry", "normalize_1"],
            ["normalize_1", "dense_1"],
            ["dense_1", "dropout_1"],
            ["dropout_1", "dense_2"],
            ["entry", "join_1"],
            ["dense_2", "join_1"],
            ["join_1", "exit"],
        ],
    },
    "Attention block": {
        "about": "Lets every line look at all the others, then works on each line. The part that transformers are made of.",
        "nodes": [
            _node("entry", "entry"),
            _node("normalize_1", "normalize", over="layer"),
            _node("attention_1", "attention", heads=4),
            _node("dropout_1", "dropout", rate=0.1),
            _node("join_1", "join", how="add"),
            _node("normalize_2", "normalize", over="layer"),
            _node("dense_1", "dense", units=0, activation="gelu"),
            _node("dense_2", "dense", units=0, activation="none"),
            _node("join_2", "join", how="add"),
            _node("exit", "exit"),
        ],
        "edges": [
            ["entry", "normalize_1"],
            ["normalize_1", "attention_1"],
            ["attention_1", "dropout_1"],
            ["entry", "join_1"],
            ["dropout_1", "join_1"],
            ["join_1", "normalize_2"],
            ["normalize_2", "dense_1"],
            ["dense_1", "dense_2"],
            ["join_1", "join_2"],
            ["dense_2", "join_2"],
            ["join_2", "exit"],
        ],
    },
}
BUILT_IN["Gated block"] = {
    "about": "One half of it decides how much of the other half passes. Known as a gated linear unit.",
    "nodes": [
        _node("entry", "entry"),
        _node("dense_1", "dense", units=64, activation="none"),
        _node("dense_2", "dense", units=64, activation="sigmoid"),
        _node("join_1", "join", how="multiply"),
        _node("exit", "exit"),
    ],
    "edges": [
        ["entry", "dense_1"],
        ["entry", "dense_2"],
        ["dense_1", "join_1"],
        ["dense_2", "join_1"],
        ["join_1", "exit"],
    ],
}
_INSIDE = ("name", "nodes", "edges")


def _key(block: dict) -> str:
    """The same content has the same key in every network and on every computer."""
    plain = {
        "name": block["name"],
        "nodes": [{k: v for k, v in n.items() if k not in ("x", "y")} for n in block["nodes"]],
        "edges": block["edges"],
    }
    return "b" + digest(plain, 10)


def _library() -> Path:
    return home_folder() / "blocks"


def _versions(folder: Path) -> list[int]:
    if not folder.is_dir():
        return []
    return sorted(int(p.stem) for p in folder.glob("*.json") if p.stem.isdigit())


def _append(home: Path, name: str, entry: dict, same: tuple[str, ...]) -> dict:
    """Write the next version, unless it is what the last one says already."""
    home.mkdir(parents=True, exist_ok=True)
    for other in home.iterdir():  # Windows takes both spellings for one folder
        if other.is_dir() and other.name != name and other.name.lower() == name.lower():
            raise PipelineError(f"There is already one called '{other.name}'. Use that name, or another.")
    with file_lock(home / f".{name}.lock"):
        found = _versions(home / name)
        if found:
            last = read_json(home / name / f"{found[-1]:04d}.json")
            if all(last.get(k) == entry.get(k) for k in same):
                return {**last, "unchanged": True}
        entry = {"name": name, "version": (found[-1] if found else 0) + 1, "created": now(), **entry}
        (home / name).mkdir(exist_ok=True)
        write_json(home / name / f"{entry['version']:04d}.json", entry)
    return entry


def _split_name(ref: str) -> tuple[str, int | None]:
    name, at, version = str(ref).strip().rpartition("@")
    if not at:
        return check_name(version, "name"), None
    if not version.isdigit():
        raise PipelineError(f"'{ref}' is not a version. Write it like {name}@2.", "usage")
    return check_name(name, "name"), int(version)


def _read(home: Path, ref: str, what: str, others: list[str]) -> dict:
    name, version = _split_name(ref)
    found = _versions(home / name)
    if not found:
        known = f" Saved: {', '.join(others)}." if others else " None is saved yet."
        raise PipelineError(f"There is no {what} called '{name}'.{known}", "not_found")
    if version is not None and version not in found:
        raise PipelineError(
            f"{name} has no version {version}. It has: {', '.join(map(str, found))}.", "not_found"
        )
    return read_json(home / name / f"{version or found[-1]:04d}.json")


def list_blocks() -> list[dict]:
    """The blocks that come with the app and the user's own, newest version of each."""
    out = [
        {"name": n, "version": 1, "built_in": True, "key": _key({"name": n, **b}), "about": b["about"]}
        | {"parts": len(b["nodes"]) - 2, "nodes": b["nodes"], "edges": b["edges"], "blocks": {}}
        for n, b in BUILT_IN.items()
    ]
    home = _library()
    for folder in sorted(home.iterdir(), key=lambda p: p.name.lower()) if home.is_dir() else ():
        if not folder.is_dir() or not (found := _versions(folder)):
            continue
        try:
            one = read_json(folder / f"{found[-1]:04d}.json")
            parts = len(one["nodes"]) - 2
        except (ValueError, KeyError, OSError):  # one damaged file must not hide the others
            continue
        out.append({**one, "built_in": False, "key": _key(one), "parts": parts})
    return out


def get_block(ref: str) -> dict:
    """One block, as name or name@version."""
    name, _ = _split_name(ref)
    if name in BUILT_IN:
        return next(b for b in list_blocks() if b["name"] == name)
    mine = [b["name"] for b in list_blocks()]
    return _read(_library(), ref, "block", mine)


def save_block(block: dict, name: str, about: str = "") -> dict:
    """Keep a block for all projects. A block with this name gets a new version; networks keep the one they have."""
    name = check_name(name, "name for a block")
    if any(name.lower() == n.lower() for n in BUILT_IN):
        raise PipelineError(f"'{name}' comes with the app. Choose another name.")
    about = str(about).strip()[:300]
    inner = _used(block, block.get("blocks") or {})
    one = {"name": name, "nodes": block["nodes"], "edges": [list(e) for e in block["edges"]]}
    said = inspect_block(one, inner)
    if not said["ready"]:
        raise PipelineError(said["problems"][0]["text"], "network", said["problems"])
    entry = {"about": about, "nodes": one["nodes"], "edges": one["edges"], "blocks": inner}
    saved = _append(_library(), name, entry, ("nodes", "edges", "about"))
    return {**saved, "key": _key(saved)}


def delete_block(name: str) -> dict:
    """Forget a block. Networks that use it have their own copy and keep working."""
    if name in BUILT_IN:
        raise PipelineError(f"'{name}' comes with the app and cannot be deleted.")
    get_block(name)
    shutil.rmtree(_library() / _split_name(name)[0])
    return {"deleted": name}


def inspect_block(block: dict, blocks: dict) -> dict:
    """Whether a block works, tried with one row of numbers and with lines."""
    said = pn.inspect_block(block, blocks)
    lines = pn.inspect_block(block, blocks, (8, 64))
    takes = [w for w, s in (("row", said), ("lines", lines)) if s["ready"]]
    return {**(said if said["ready"] or not lines["ready"] else lines), "takes": takes}


def _used(graph: dict, blocks: dict) -> dict:
    """Only the definitions that a drawing needs, also those inside others."""
    out: dict[str, dict] = {}
    todo = [n.get("block") for n in graph["nodes"] if n.get("kind") == "custom"]
    while todo:
        key = todo.pop()
        if key in out or key not in blocks:
            continue
        out[key] = blocks[key]
        todo += [n.get("block") for n in blocks[key]["nodes"] if n.get("kind") == "custom"]
    return out


# ---------------------------------------------------------------- blocks in a drawing


def _free(nodes: list[dict], kind: str) -> str:
    taken = {n["id"] for n in nodes}
    return next(f"{kind}_{i}" for i in range(1, len(taken) + 2) if f"{kind}_{i}" not in taken)


def with_block(graph: dict, block: dict) -> tuple[dict, str]:
    """The drawing with the definition of a block in it, and the key that a `custom` node names it by."""
    key = _key(block)
    own = {k: block[k] for k in _INSIDE} | {
        "version": block.get("version", 1),
        "about": block.get("about", ""),
    }
    return {**graph, "blocks": {**(graph.get("blocks") or {}), **(block.get("blocks") or {}), key: own}}, key


def make_block(graph: dict, nodes: list[str], name: str, about: str = "") -> dict:
    """Turn some blocks of a drawing into one, keep it for later, and put it in their place."""
    chosen = {n["id"]: n for n in graph["nodes"] if n["id"] in set(nodes)}
    if not chosen:
        raise PipelineError("Choose the blocks that belong together first.", "network")
    edges = [list(e) for e in graph["edges"]]
    fixed = [n for n in chosen.values() if pn.BLOCKS[n["kind"]]["group"] in ("start", "end", "inside")]
    if fixed:
        raise PipelineError(
            f"{pn.name_of(fixed[0])} cannot be part of a block, because it depends on the table or the target. Leave "
            "it out.",
            "network",
        )
    into = [e for e in edges if e[1] in chosen and e[0] not in chosen]
    out = [e for e in edges if e[0] in chosen and e[1] not in chosen]
    if len({e[0] for e in into}) != 1:
        raise PipelineError(
            "A block has one way in: exactly one other block must lead to the ones you chose.", "network"
        )
    if len({e[0] for e in out}) != 1:
        raise PipelineError(
            "A block has one way out: exactly one of the blocks you chose must lead to the rest.", "network"
        )
    before, last = into[0][0], out[0][0]
    inside = [e for e in edges if e[0] in chosen and e[1] in chosen]
    block = {
        "nodes": [_node("entry", "entry"), *copy.deepcopy(list(chosen.values())), _node("exit", "exit")],
        "edges": [*(["entry", e[1]] for e in into), *inside, [last, "exit"]],
        "blocks": graph.get("blocks") or {},
    }
    saved = save_block(block, name, about)
    graph, key = with_block(graph, saved)
    rest = [n for n in graph["nodes"] if n["id"] not in chosen]
    own = {"id": _free(graph["nodes"], "custom"), "kind": "custom", "settings": {}, "block": key}
    places = [(n["x"], n["y"]) for n in chosen.values() if "x" in n and "y" in n]
    if places:
        own["x"], own["y"] = (round(sum(p[i] for p in places) / len(places)) for i in (0, 1))
    at = min(i for i, n in enumerate(graph["nodes"]) if n["id"] in chosen)
    rest.insert(at, own)
    kept = [e for e in edges if e[0] not in chosen and e[1] not in chosen]
    kept += [[before, own["id"]], *([own["id"], e[1]] for e in out)]
    graph = {**graph, "nodes": rest, "edges": kept}
    return {"graph": {**graph, "blocks": _used(graph, graph["blocks"])}, "node": own["id"], "block": saved}


def open_block(graph: dict, node: str) -> dict:
    """The reverse: put the parts of a block in its place, each repetition with its own."""
    one = next((n for n in graph["nodes"] if n["id"] == node and n["kind"] == "custom"), None)
    if one is None:
        raise PipelineError("Only a block of your own can be taken apart.", "network")
    inner = (graph.get("blocks") or {}).get(one.get("block"))
    if inner is None:
        raise PipelineError(f"What is inside {pn.name_of(one)} is missing.", "network")
    before = [e[0] for e in graph["edges"] if e[1] == node]
    after = [e[1] for e in graph["edges"] if e[0] == node]
    nodes = [n for n in graph["nodes"] if n["id"] != node]
    edges = [list(e) for e in graph["edges"] if node not in e]
    at = next(i for i, n in enumerate(graph["nodes"]) if n["id"] == node)
    added, last = [], before
    for _ in range(int((one.get("settings") or {}).get("repeat", 1))):
        ids = {}
        for part in inner["nodes"]:
            if part["kind"] in ("entry", "exit"):
                continue
            key = _free(nodes, part["kind"])
            ids[part["id"]] = key
            new = {k: copy.deepcopy(v) for k, v in part.items() if k not in ("x", "y")} | {"id": key}
            for name, value in (one.get("set") or {}).items():
                inside, _, rest = name.partition(".")
                if inside == part["id"]:
                    place = "set" if "." in rest else "settings"
                    new[place] = {**(new.get(place) or {}), rest: value}
            nodes.insert(at + len(added), new)
            added.append(key)
        ends = {p["id"]: p["kind"] for p in inner["nodes"]}
        out: list[str] = []
        for a, b in inner["edges"]:
            sources = last if ends[a] == "entry" else [ids[a]]
            if ends[b] == "exit":
                out = sources
            else:
                edges += [[s, ids[b]] for s in sources]
        last = out
    edges += [[s, b] for s in last for b in after]
    graph = {**graph, "nodes": nodes, "edges": edges}
    return {"graph": {**graph, "blocks": _used(graph, graph.get("blocks") or {})}, "nodes": added}


def renew_block(graph: dict, node: str) -> dict:
    """Give one place in the drawing the newest version of its block."""
    one = next((n for n in graph["nodes"] if n["id"] == node and n["kind"] == "custom"), None)
    if one is None:
        raise PipelineError("Only a block of your own has versions.", "network")
    newest = get_block(graph["blocks"][one["block"]]["name"])
    graph, key = with_block(graph, newest)
    inside = {n["id"] for n in newest["nodes"]}
    kept = {k: v for k, v in (one.get("set") or {}).items() if k.partition(".")[0] in inside}
    new = {**one, "block": key, "set": kept}
    graph = {**graph, "nodes": [new if n["id"] == node else n for n in graph["nodes"]]}
    return {"graph": {**graph, "blocks": _used(graph, graph["blocks"])}, "version": newest["version"]}


# ---------------------------------------------------------------- networks to begin with


def _chain(*nodes: dict) -> dict:
    ids = [n["id"] for n in nodes]
    return {
        "format": pn.FORMAT,
        "nodes": list(nodes),
        "edges": [list(e) for e in itertools.pairwise(ids)],
    }


def _simple() -> dict:
    return _chain(
        _node("input_1", "input"),
        _node("dense_1", "dense", units=64),
        _node("dense_2", "dense", units=32),
        _node("output", "output"),
    )


def _eight() -> dict:
    return _chain(
        _node("input_1", "input"),
        _node("dense_1", "dense", units=128),
        _node("dropout_1", "dropout", rate=0.1),
        _node("dense_2", "dense", units=64),
        _node("output", "output", members=8),
    )


def _careful() -> dict:
    return _chain(
        _node("input_1", "input"),
        _node("dense_1", "dense", units=128, activation="none"),
        _node("normalize_1", "normalize"),
        _node("activation_1", "activation"),
        _node("dropout_1", "dropout", rate=0.2),
        _node("dense_2", "dense", units=64),
        _node("output", "output"),
    )


def _wide_and_deep() -> dict:
    graph = _chain(
        _node("input_1", "input"),
        _node("dense_1", "dense", units=128),
        _node("dropout_1", "dropout", rate=0.1),
        _node("dense_2", "dense", units=64),
        _node("join_1", "join", how="beside"),
        _node("output", "output"),
    )
    graph["edges"].append(["input_1", "join_1"])
    return graph


def _own(graph: dict, name: str, repeat: int) -> dict:
    """Put a block that comes with the app where the node `own_1` stands."""
    graph, key = with_block(graph, get_block(name))
    for node in graph["nodes"]:
        if node["kind"] == "custom":
            node |= {"block": key, "settings": {"repeat": repeat}}
    return graph


def _residual() -> dict:
    graph = _chain(
        _node("input_1", "input"),
        _node("dense_1", "dense", units=64),
        _node("custom_1", "custom"),
        _node("normalize_1", "normalize"),
        _node("output", "output"),
    )
    return _own(graph, "Residual block", 3)


def _labels() -> dict:
    graph = _chain(
        _node("input_1", "input", columns="numbers"),
        _node("join_1", "join", how="beside"),
        _node("dense_1", "dense", units=128),
        _node("dropout_1", "dropout", rate=0.1),
        _node("dense_2", "dense", units=64),
        _node("output", "output"),
    )
    graph["nodes"].insert(1, _node("embedding_1", "embedding"))
    graph["edges"].append(["embedding_1", "join_1"])
    return graph


def _attention() -> dict:
    graph = _chain(
        _node("tokens_1", "tokens", size=32),
        _node("custom_1", "custom"),
        _node("normalize_1", "normalize", over="layer"),
        _node("pool_1", "pool", how="average"),
        _node("output", "output"),
    )
    return _own(graph, "Attention block", 2)


def _over_time() -> dict:
    """The readings in order, beside everything else."""
    graph = _chain(
        _node("readings_1", "readings"),
        _node("recurrent_1", "recurrent", units=64),
        _node("join_1", "join", how="beside"),
        _node("dense_2", "dense", units=64),
        _node("output", "output"),
    )
    graph["nodes"] += [_node("input_1", "input"), _node("dense_1", "dense", units=64)]
    graph["edges"] += [["input_1", "dense_1"], ["dense_1", "join_1"]]
    return graph


def _straight_lines() -> dict:
    """The last value and a straight line through all past values."""
    graph = _chain(
        _node("past", "readings", part="past"),
        _node("last", "pool", how="last"),
        _node("both", "join", how="beside"),
        _node("output", "output", loss="absolute"),
    )
    graph["nodes"] += [_node("change", "join", how="take_away"), _node("row", "pool", how="all")]
    graph["edges"] = [
        ["past", "change"],
        ["last", "change"],
        ["change", "row"],
        ["row", "both"],
        *graph["edges"],
    ]
    return graph


def _trend_and_rest() -> dict:
    graph = _chain(
        _node("past", "readings", part="past"),
        _node("trend", "neighbours", window=25),
        _node("trend_row", "pool", how="all"),
        _node("both", "join", how="beside"),
        _node("output", "output", loss="absolute"),
    )
    graph["nodes"] += [_node("rest", "join", how="take_away"), _node("rest_row", "pool", how="all")]
    graph["edges"] = [
        ["past", "rest"],
        ["trend", "rest"],
        ["rest", "rest_row"],
        ["rest_row", "both"],
        *graph["edges"],
    ]
    return graph


# Measured against "simple" on real tables, with three folds each.
EIGHT = (
    "Eight answers together are steadier than one. On real tables it erred up to 15% less than Simple, and never "
    "clearly more."
)

TEMPLATES: dict[str, dict] = {
    "simple": {
        "label": "Simple",
        "about": "Two layers. A good first network, and quick to train.",
        "make": _simple,
    },
    "eight": {
        "label": "Eight at once",
        "about": "Two layers and eight answers that learn side by side, in one network. Their average is steadier than one "
        "answer. Takes several times as long as Simple. Known as an ensemble.",
        "make": _eight,
    },
    "careful": {
        "label": "With brakes",
        "about": "Normalize keeps the numbers on one scale and Dropout stops the network from learning rows by heart. For "
        "small or noisy tables.",
        "make": _careful,
    },
    "wide_and_deep": {
        "label": "Short and long way",
        "about": "The columns also go straight to the answer, next to the layers. Good when simple effects do most of the "
        "work. Known as wide and deep.",
        "make": _wide_and_deep,
    },
    "labels": {
        "label": "Labels as numbers",
        "about": "Learns a few numbers for every label. For tables with columns of many labels, such as teams, shops or "
        "postcodes. Known as embeddings.",
        "make": _labels,
        "needs": "both",
    },
    "residual": {
        "label": "Deep with shortcuts",
        "about": "Three blocks that each have a way around them, so a deeper network still learns well. For large tables. "
        "Known as a ResNet.",
        "make": _residual,
    },
    "attention": {
        "label": "Columns that look at each other",
        "about": "Every column becomes a line of numbers, and Attention finds out which belong together. The slowest one. "
        "Known as a transformer.",
        "make": _attention,
    },
    "over_time": {
        "label": "Readings over time",
        "about": "Memory reads the last readings of a log in order, beside the other columns. Combine tables puts them there, "
        'with "The last ones". Known as a GRU.',
        "make": _over_time,
        "needs": "readings",
    },
    "whole_past": {
        "label": "Whole past",
        "about": "Reads the past of a series in order, with what is known in advance about each period to forecast. The same "
        'as "Neural network on the whole past" in the list of models. Known as TiDE.',
        "make": pf.whole_past,
        "needs": "series",
    },
    "straight_lines": {
        "label": "Straight lines",
        "about": "Each period to forecast is a straight line through all past values. Quick, and hard to beat on some series. "
        "Known as NLinear.",
        "make": _straight_lines,
        "needs": "series",
    },
    "trend_and_rest": {
        "label": "Trend and rest",
        "about": "Splits the past into its trend and what is left, with a straight line through each. Known as DLinear.",
        "make": _trend_and_rest,
        "needs": "series",
    },
}


def recommended(store: Store) -> dict:
    """The ready-made network to begin with for the table of this project: {name, why}."""
    if store.manifest()["task"] == "forecasting":
        return {
            "name": "whole_past",
            "why": "This project forecasts, and it reads the past of each series in order.",
        }
    try:
        table = look(store)
        if pn.inspect(template("over_time"), table["inputs"], table["outputs"])["ready"]:
            return {
                "name": "over_time",
                "why": "This table holds readings over time, and it reads them in order.",
            }
    except PipelineError:  # no split yet, or one that has to be made again
        pass
    return {"name": "eight", "why": EIGHT}


def templates(task: str = "forecasting") -> list[dict]:
    """The ready-made networks. Those that forecast whole series show only where there is something to forecast."""
    return [
        {"name": n, "label": t["label"], "about": t["about"], "needs": t.get("needs"), "graph": t["make"]()}
        for n, t in TEMPLATES.items()
        if t.get("needs") != "series" or task == "forecasting"
    ]


def options(store: Store) -> dict:
    """What the builder can begin with: the networks of the project, ready-made ones, and blocks."""
    return {
        "networks": list_networks(store),
        "templates": templates(store.manifest()["task"]),
        "recommended": recommended(store),
        "blocks": list_blocks(),
        "parts": pn.BLOCKS,
        "pytorch": pn.installed(),
    }


def settings_in_words() -> dict[str, dict[str, str]]:
    """Every setting of every kind of block: what it can be, and the usual value."""

    def words(rule: dict) -> str:
        if rule.get("columns"):
            can = "all, numbers, labels or a list of columns"
        elif "choices" in rule:
            can = ", ".join(rule["choices"])
        else:
            can = f"{rule['low']:g} to {rule['high']:g}"
        only = " and ".join(f"{k} {' or '.join(map(str, v))}" for k, v in rule.get("when", {}).items())
        usual = rule["standard"] if isinstance(rule["standard"], str) else f"{rule['standard']:g}"
        return f"{can}; usually {usual}" + (f"; only with {only}" if only else "")

    return {
        kind: {k: words(rule) for k, rule in part["settings"].items()}
        for kind, part in pn.BLOCKS.items()
        if part["settings"]
    }


def template(name: str) -> dict:
    if name not in TEMPLATES:
        raise PipelineError(f"There is no template '{name}'. Use one of: {', '.join(TEMPLATES)}.", "usage")
    return TEMPLATES[name]["make"]()


# ---------------------------------------------------------------- networks of a project


def _task(store: Store) -> str:
    """What a network answers in this project. A forecast is a number too."""
    task = store.manifest()["task"]
    return "regression" if task == "forecasting" else task


def _home(store: Store) -> Path:
    return store.path / "networks"


def list_networks(store: Store) -> list[dict]:
    """The networks of the project, newest version of each."""
    out = []
    home = _home(store)
    for folder in sorted(home.iterdir(), key=lambda p: p.name.lower()) if home.is_dir() else ():
        if not folder.is_dir() or not (found := _versions(folder)):
            continue
        try:
            one = read_json(folder / f"{found[-1]:04d}.json")
            parts = len(one["graph"]["nodes"])
        except (ValueError, KeyError, OSError):
            out.append({"name": folder.name, "version": found[-1], "damaged": True, "versions": found})
            continue
        entry = {k: one[k] for k in ("name", "version", "created", "note")}
        out.append({**entry, "versions": found, "blocks": parts})
    return out


def get_network(store: Store, network: str) -> dict:
    """One network, as name or name@version: {name, version, created, note, graph, versions}."""
    found = _read(_home(store), network, "network", [n["name"] for n in list_networks(store)])
    return {**found, "versions": _versions(_home(store) / found["name"])}


def save_network(store: Store, name: str, graph: dict, note: str = "") -> dict:
    """Keep a drawing as the next version of a network. An unfinished one can be saved too, but not trained."""
    name = check_name(name, "name for a network")
    graph = plain(graph)
    saved = _append(_home(store), name, {"note": str(note).strip()[:300], "graph": graph}, ("graph",))
    if not saved.get("unchanged"):
        store.audit("network saved", network=name, version=saved["version"])
    return {**saved, "versions": _versions(_home(store) / name)}


def delete_network(store: Store, name: str) -> dict:
    """Delete all versions of a network. Runs that learned with it keep their copy of the drawing."""
    name = get_network(store, name)["name"]
    shutil.rmtree(_home(store) / name)
    store.audit("network deleted", network=name)
    return {"deleted": name}


def plain(graph: Any) -> dict:
    """The drawing with nothing in it that does not belong there."""
    if not isinstance(graph, dict) or not isinstance(graph.get("nodes"), list):
        raise PipelineError('A network needs {"nodes": [...], "edges": [...]}.', "network")
    if len(json.dumps(graph, default=str)) > 2_000_000:
        raise PipelineError("This drawing is too large.", "network")
    nodes, blocks = [], dict(graph.get("blocks") or {})
    for node in graph["nodes"]:
        if (
            not isinstance(node, dict)
            or not isinstance(node.get("id"), str)
            or node.get("kind") not in pn.BLOCKS
        ):
            kind = node.get("kind") if isinstance(node, dict) else None
            if isinstance(kind, str) and kind not in pn.BLOCKS:
                raise PipelineError(
                    f'There is no block "{kind[:40]}". Kinds: {", ".join(pn.BLOCKS)}.', "network"
                )
            raise PipelineError('A block needs an "id" and a "kind", both as text.', "network")
        kept = {
            k: node[k] for k in ("id", "kind", "settings", "label", "block", "set", "x", "y") if k in node
        }
        for k in ("x", "y"):
            if k in kept and not (isinstance(kept[k], int | float) and math.isfinite(kept[k])):
                del kept[k]
        if "label" in kept:
            kept["label"] = str(kept["label"]).strip()[:60]
            if not kept["label"]:
                del kept["label"]
        if kept["kind"] == "custom" and kept.get("block") not in blocks:  # it can be named, as in the library
            found, kept["block"] = with_block({"blocks": blocks}, get_block(str(kept.get("block"))))
            blocks = found["blocks"]
        nodes.append(kept)
    edges = [list(e) for e in graph.get("edges") or []]
    return {"format": graph.get("format", pn.FORMAT), "nodes": nodes, "edges": edges} | {
        "blocks": _used({"nodes": nodes}, blocks)
    }


def chosen(store: Store, params: dict, tried: dict | None) -> tuple[dict, dict, dict[str, dict]]:
    """The settings, what is to be tried, and the drawings they name, all with exact versions. `tried` is a grid, or the
    space of a search."""
    graphs: dict[str, dict] = {}

    def exact(ref: Any) -> str:
        if not ref:
            names = [n["name"] for n in list_networks(store)]
            known = f" Saved: {', '.join(names)}." if names else " Draw one first, or start from a template."
            raise PipelineError(f"Choose the network to train, with the setting network.{known}", "network")
        one = get_network(store, ref)
        with pn.plainly():
            pn.take_apart(one["graph"])
        graphs[f"{one['name']}@{one['version']}"] = one["graph"]
        return f"{one['name']}@{one['version']}"

    tried = dict(tried or {})
    if isinstance(several := tried.get("network"), list) and several:
        tried["network"] = list(dict.fromkeys(exact(ref) for ref in several))
        params = {k: v for k, v in params.items() if k != "network"}
    else:
        params = {**params, "network": exact(params.get("network"))}
    return params, tried, graphs


def drawn_settings(graphs: dict[str, dict], space: dict) -> dict:
    """What a search over the settings in `space` starts from: the first drawing, as it was drawn."""
    name = next(iter(graphs))
    drawn = pn.tunable(graphs[name])
    return {"network": name, **{k: drawn[k]["value"] for k in space if k in drawn}}


def check_trial(params: dict, graphs: dict[str, dict], task: str) -> None:
    """Refuse settings of blocks that the drawing does not have or allow, and a loss that does not suit the target."""
    loss_of(params, graphs, task)


def loss_of(params: dict, graphs: dict[str, dict], task: str) -> str:
    """The name of the loss that a run with these settings learns with."""
    whole = core.check_model("custom_network", task, params)
    return pn.loss_of({"params": whole, "networks": graphs, "task": task})["loss"]


# ---------------------------------------------------------------- against the table


def no_range(per: dict) -> str:
    return (
        f"A range does not work yet for {per['count']} counted over {per['over']}: a row that covers little varies much "
        f"more than one that covers a lot, and the network cannot see that. Choose another loss, such as poisson."
    )


@functools.lru_cache(maxsize=16)
def _look(
    path: str, split_id: str, features: tuple[str, ...], prep: str, log_target: bool, scale: str = "none"
) -> dict:
    """What a network would be given, learned from some of the training rows. `prep` is JSON."""
    from . import training

    store = Store(path)
    split, settings = training.get_split(store, split_id), json.loads(prep)
    names, target = list(features), split["target"]
    lf = pl.scan_parquet(tables.split_file(store, split_id, "dev"), glob=False)
    height = split["rows"]["dev"]
    if height > LOOK_ROWS:
        lf = lf.gather_every(math.ceil(height / LOOK_ROWS))
    df = lf.select(target, *names).collect()
    task = store.manifest()["task"]
    spec = {"task": task, "target": target, "classes": split["classes"], "log_target": log_target}
    y = core.encode_target(df[target], spec)
    if scale != "none" and not core.misfits(y, scale):  # training says what does not fit
        y = core.to_scale(y, core.learn_scale(y, scale))
    outputs, options = 1, {}
    if core.is_multiclass(spec):
        seen, y = np.unique(y, return_inverse=True)
        outputs = len(split["classes"])
        options = {"classes": len(seen), "outcomes": [split["classes"][int(c)] for c in seen]}
    # Products, components and chosen columns take long to learn. The builder does not need them.
    quick = settings | {
        "select": "all",
        "interactions": 0,
        "pca": 0,
        "groups": 0,
        "unusual": False,
        "squeeze": 0,
    }
    state = core.fit_prep(df, names, quick, "custom_network", None, y, **options)
    labels = [s["name"] for s in state if s["kind"] in ("codes", "target")]
    counts = {}
    if labels:
        whole = pl.scan_parquet(tables.split_file(store, split_id, "dev"), glob=False)
        counts = whole.select(pl.col(c).n_unique() for c in labels).collect().row(0, named=True)
    tails, bent = [], []
    x = core.apply_prep(df, state)[0]
    for place, name in zip(core.matrix_columns(state), [s["name"] for s in state], strict=True):
        entry = next(s for s in state if s["name"] == name)
        if entry["kind"] != "number" or not len(place):
            continue
        values = x[:, place[0]]
        spread = float(values.std())
        away = float(np.abs(values - values.mean()).max() / spread) if spread > 0 else 0.0
        if away > FAR_AWAY:
            own = {**settings, **settings["columns"].get(name, {})}
            (bent if own["transform"] == "none" and abs(core.skewness(values)) > 3 else tails).append(name)
    tail = float(core.skewness(y)) if task == "regression" else 0.0
    return {
        "inputs": pn.matrix_inputs(state),
        "outputs": outputs,
        "rows": height,
        "labels": counts,
        "tails": tails,
        "bent": bent,
        "target": target,
        "target_tail": tail if task == "regression" and float(np.min(y)) >= 0 else 0.0,
        "table": split["table"],
        "text": [s["name"] for s in state if s["kind"] in ("words", "pieces")],
        "averaged": [s["name"] for s in state if s["kind"] == "target"],
        "counted": split.get("counted"),
    }


def look(
    store: Store,
    features: list[str] | None = None,
    prep: dict | str | None = None,
    log_target: bool = False,
    split_id: str | None = None,
    target_scale: dict | str | None = None,
    graph: dict | None = None,
) -> dict:
    """The columns a network would see with the present split, and what the preparation should change for it. For a
    forecast they depend on the drawing (`graph`)."""
    from . import training

    split = training.get_split(store, split_id)
    if split["stale"]:
        raise PipelineError("The table changed after this split was made. Create a new split.", "stale_split")
    if split["settings"]["strategy"] == "horizon":
        from . import forecasting

        return forecasting.look(store, split, bool(log_target), graph)
    names, _ = training.feature_choice(store, split, features, prep)
    if prep is None:
        prep = training.saved_prep(store, split["table"], names)
    settings = core.check_prep(training.prep_settings(prep), names)
    numbers = store.manifest()["task"] == "regression"
    log_target = bool(log_target) and numbers
    scale = (core.check_target_scale(target_scale) or {}).get("scale", "none") if numbers else "none"
    key = json.dumps(settings, sort_keys=True)
    found = _look(str(store.path.resolve()), split["id"], tuple(names), key, log_target, scale)
    return {**found, "prep": settings, "advice": _prep_advice(found, settings, log_target or scale != "none")}


def _prep_advice(found: dict, prep: dict, log_target: bool) -> list[dict]:
    """What in the table would make it hard for a network, each with a change that helps."""
    out = []

    def say(text: str, change: dict | None = None, words: str = "", **more: Any) -> None:
        fix = {"do": "prep", "prep": change, "words": words} if change is not None else None
        out.append({"node": None, "level": "warn", "text": text, **({"fix": fix} if fix else {}), **more})

    def own(columns: list[str], **settings: Any) -> dict:
        old = prep["columns"]
        return {"columns": {**old, **{c: {**old.get(c, {}), **settings} for c in columns}}}

    if core.scale_of(prep) == "off":
        say(
            "The numbers are not scaled. A network learns badly when one column is much larger than another.",
            {"scale": "standard"},
            "Scale the numbers",
        )
    if names := found["bent"]:
        say(
            f"{_some(names)} {'has' if len(names) == 1 else 'have'} a long tail: a few values are far above the rest, and "
            "they would pull the network around.",
            own(names, transform="power"),
            "Pull the tails in",
        )
    if names := found["tails"]:
        say(
            f"{_some(names)} {'has' if len(names) == 1 else 'have'} values extremely far from the others.",
            own(names, outliers="far"),
            "Limit extreme values",
        )
    cap = int(prep["max_categories"])
    many = {c: n for c, n in found["labels"].items() if n > cap and c not in found["averaged"]}
    if many:
        most = max(many.values())
        say(
            f"{_some(list(many))} {'has' if len(many) == 1 else 'have'} up to {most:,} labels, but only the {cap} most "
            "common are kept apart. Labels as numbers can learn from more.",
            {"max_categories": min(10_000, most)},
            "Keep more labels",
        )
    if found["target_tail"] > 2 and not log_target:
        say(
            f"{found['target']} has a long tail. Learning its logarithm often helps.",
            log_target=True,
        )
    if found["rows"] < FEW_ROWS:
        say(
            f"There are {found['rows']:,} rows to learn from. With so few, tree models and simple regressions usually do "
            "better. Compare them.",
        )
    return out


def _some(names: list[str]) -> str:
    return ", ".join(names[:4]) + (f" and {len(names) - 4} more" if len(names) > 4 else "")


def check_network(
    store: Store,
    network: str | None = None,
    graph: dict | None = None,
    features: list[str] | None = None,
    prep: dict | str | None = None,
    log_target: bool = False,
    target_scale: dict | str | None = None,
    places: bool = False,
) -> dict:
    """What there is to say about a network before it is trained: the size of every step, the number of weights, problems
    with a change that solves them, and what the preparation of the table should do for it. With `places`, also where a
    search could look for each of the other settings."""
    from . import tuning

    graph = get_network(store, network)["graph"] if graph is None else plain(graph)
    table = look(store, features, prep, log_target, target_scale=target_scale, graph=graph)
    ahead = table.get("ahead", False)
    said = pn.inspect(graph, table["inputs"], table["outputs"], table["rows"], _task(store), ahead)
    said["problems"] += [p for p in table["advice"] if not p.get("log_target")]
    if any(s["kind"] == "readings" for s in said["steps"]) and not (ahead or table["prep"]["missing_flag"]):
        said["problems"].append(
            {
                "node": None,
                "level": "warn",
                "text": "The preparation does not mark blanks, so a series with fewer readings looks as if it had usual "
                "ones in their place.",
                "fix": {"do": "prep", "prep": {"missing_flag": True}, "words": "Mark blanks"},
            }
        )
    lonely = {i["name"] for i in table["inputs"]}
    for step in said["steps"]:
        seen = step.get("reads", {})
        for at in [
            *seen.get("numbers", []),
            *(o["at"] for o in seen.get("labels", [])),
            *(at for part in ("lines", "blanks") for line in seen.get(part, []) for at in line),
        ]:
            lonely -= {i["name"] for i in table["inputs"] if i["at"] == at}
    if said["ready"] and lonely:
        said["problems"].append(
            {"node": None, "level": "note", "text": f"No block reads {_some(sorted(lonely))}."}
        )
    per, answer = table.get("counted"), next((n for n in graph["nodes"] if n["kind"] == "output"), {})
    if per and (answer.get("settings") or {}).get("loss") == "range":
        said["ready"] = False
        fix = {
            "do": "set",
            "node": answer["id"],
            "key": "loss",
            "value": "poisson",
            "words": "Learn by poisson",
        }
        said["problems"].insert(
            0, {"node": answer["id"], "level": "error", "text": no_range(per), "fix": fix}
        )
    said["layers"] = layers(said["steps"])
    said["steps"] = [{k: v for k, v in s.items() if k not in ("weights", "reads")} for s in said["steps"]]
    said["columns"] = [
        {k: i[k] for k in ("name", "label") if k in i} | {"of": i["of"]} for i in table["inputs"]
    ]
    said["table"] = {k: table[k] for k in ("rows", "outputs", "table", "target")}
    said["table"]["log_target"] = any(p.get("log_target") for p in table["advice"])
    found = ranges(graph, table["inputs"], table["outputs"], ahead=ahead) if said["ready"] else {}
    said["ranges"] = {name: tuning.shown(place) for name, place in found.items()}
    said["settings"] = {
        name: rule
        for name, rule in (pn.tunable(graph) if said["ready"] else {}).items()
        if rule.get("only") in (None, _task(store))
    }
    if places and said["ready"]:
        others = {k: rule for k, rule in said["settings"].items() if k not in found}
        said["other_ranges"] = other_ranges(graph, others, table["inputs"], table["outputs"], ahead)
    said["pytorch"] = pn.installed()
    return said


def layers(steps: list[dict]) -> list[dict]:
    """The steps as rows of a table."""
    return [
        {
            "step": s["id"],
            "node": s["node"],
            "kind": s["kind"],
            "in": " and ".join(pn.shape_words(tuple(g)) for g in s.get("in", [])),
            "out": pn.shape_words(tuple(s["out"])),
            "weights": s["count"],
        }
        for s in steps
    ]


# ---------------------------------------------------------------- numbers in ranges


def ranges_read(df: pl.DataFrame, fitted: dict) -> dict[str, list[float]]:
    """The edges of the ranges in the units of each column: the lowest value of the training, the cuts, the highest."""
    model, state, out = fitted["model"], fitted["prep"], {}
    steps = [s for s in model["steps"] if "edges" in s["weights"]]
    if not steps:
        return {}
    x, inputs = core.apply_prep(df, state)[0], {i["at"]: i for i in pn.matrix_inputs(state)}
    for step in steps:
        edges = pn._unpack(step["weights"]["edges"])
        for at, cuts in zip(step["reads"]["numbers"], edges, strict=True):
            one = inputs[at]
            name = one["of"][0]
            if one["of"] != [one["name"]] or name in out or not df[name].dtype.is_numeric():
                continue  # made from other columns, or from a label
            raw = df[name].cast(pl.Float64).to_numpy()
            known = np.isfinite(raw)
            raw, prepared = raw[known], x[known, at]
            if not len(raw):
                continue
            order = np.argsort(prepared, kind="stable")
            own = np.interp(np.unique(cuts), prepared[order], np.sort(raw))
            out[name] = [float(raw.min()), *own[1:-1].tolist(), float(raw.max())]
    return out


# ---------------------------------------------------------------- how the training went


def advice_of(run: dict) -> dict:
    """What a run said to try next, to be kept with the run that does it."""
    advice = run.get("training_advice") or {}
    if not advice.get("change"):
        raise PipelineError(f"Run {run['id']} does not say what to try next.", "usage")
    return {"run": run["id"], **{k: advice[k] for k in ("said", "change", "now")}}


def because(advised: dict | None, params: dict) -> dict:
    """The reason to keep with a run, if its settings do what the run before it said."""
    done = advised and all(params.get(k) == v for k, v in advised["change"].items())
    return {"because": advised} if done else {}


def training_advice(spec: dict, model: dict) -> dict | None:
    """What the curves say about the training: {case, said, change, now}. `change` holds the setting to try instead and
    `now` its value so far. None for a model without curves. The limits were measured on made-up tables."""
    curve, params = model.get("learning") or {}, spec["params"]
    if "stopped" not in curve:
        return None
    training, validation = np.array(curve["training"]), np.array(curve["validation"])
    best, rate = curve["best"] - 1, float(params["learning_rate"])
    usual = core.STEP_SIZES[params["optimizer"]]

    def says(case: str, words: str, name: str, value: float) -> dict:
        return {"case": case, "said": words, "change": {name: value}, "now": {name: params[name]}}

    # Up and down as much as forward. The first round says little: the network has only just begun.
    moves = np.diff(training[1:])
    up, down = moves[moves > 0].sum(), -moves[moves < 0].sum()
    if curve["stopped"] == "broken" or (len(moves) >= 4 and up > 0.4 * down and up > 0.05 * training.min()):
        smaller = usual if rate > 10 * usual else _round(rate / 3)
        if smaller >= 1e-7:
            return says("steps", "The error jumps: the steps are too large.", "learning_rate", smaller)
    if training.min() > 0.98 * training[0] and len(training) > 5:
        if rate > usual:
            return says("steps", "It learned nothing: the steps are too large.", "learning_rate", usual)
        words = "It learned next to nothing. The inputs may say little about the target."
        return {"case": "nothing", "said": words, "change": {}, "now": {}}
    if stuck := _stuck(spec, model, says_rate=rate > usual / 2):
        return stuck if stuck["change"] else says("idle", stuck["said"], "learning_rate", _round(rate / 3))
    rounds = int(params["max_epochs"])
    if (
        curve["stopped"] == "rounds"
        and params["schedule"] != "falling"  # its best round is meant to be one of the last
        and best + 1 >= rounds - max(1, rounds // 20)
    ):
        before = validation[max(0, best - max(3, rounds // 10))]
        if len(validation) == 1 or before - validation[best] > 0.02 * validation[best]:
            words = "The error was still falling at the last round."
            if rounds >= 100 and rate < usual / 3:
                words += " The steps are very small."
                return says("rounds", words, "learning_rate", usual)
            if rounds < 10_000:
                return says("rounds", f"{words} More rounds may help.", "max_epochs", min(10_000, 2 * rounds))
    # By heart: most of what it learned from its own rows came when the error on the others no longer fell.
    end = training[-1]
    if (
        curve["stopped"] == "patience"
        and end < 0.93 * training[best]
        and training[best] - end > 0.3 * (training[0] - end)
        and validation[-1] > validation[best]
    ):
        now = float(params["weight_decay"])
        more = 3 * now if params["optimizer"] == "sgd" else max(1.0, 3 * now)
        more = min(10.0, _round(more) or 0.01)
        if more > now:
            words = (
                "It soon learned its rows by heart, and got worse on others. A larger penalty holds it back."
            )
            return says("heart", words, "weight_decay", more)
    return {"case": None, "said": "The training looks normal.", "change": {}, "now": {}}


def _stuck(spec: dict, model: dict, says_rate: bool) -> dict | None:
    """Blocks in which at least half of the units always give 0. Steps that are too large throw them there. If the steps
    are small already, another activation keeps them learning."""
    found = [one for one in (model.get("inside") or {}).get("idle", ()) if 2 * one["idle"] >= one["units"]]
    if not found:
        return None
    worst = max(found, key=lambda one: one["idle"] / one["units"])
    step = next(s for s in model["steps"] if s["id"] == worst["step"])
    graph = pn.graph_of(spec)
    top = next(n for n in graph["nodes"] if n["id"] == step["node"])
    where = pn.name_of(top, graph.get("blocks"))
    if inside := step["id"].partition(".")[2]:
        where += f", {pn.name_of({'id': inside.rpartition('.')[2], 'kind': step['kind']})}"
    said = (
        f"{worst['idle']} of {worst['units']} units of {where} always give 0, so they learn nothing any more."
    )
    if says_rate:
        return {"said": said, "change": {}}
    setting = "kind" if step["kind"] == "activation" else "activation"
    name = re.sub(r"#\d+", "", f"{step['id']}.{setting}")
    change, now = {name: "leaky_relu"}, {name: step["settings"][setting]}
    return {"case": "idle", "said": f"{said} Leaky ReLU keeps them learning.", "change": change, "now": now}


def _round(value: float) -> float:
    """To one digit, such as 0.0003."""
    return float(f"{value:.0e}")


# ---------------------------------------------------------------- searching


def ranges(
    graph: dict, inputs: list[dict], outputs: int, optimizer: str = "adamw", ahead: bool = False
) -> dict[str, Any]:
    """Where a search looks for the settings of this network, as in `tuning.SPACES`. Only settings that can change alone:
    making one of two paths wider that are added up would not work."""
    usual = core.STEP_SIZES.get(optimizer, 0.001)
    found: dict[str, Any] = {
        "learning_rate": (usual / 10, usual * 10, "log"),
        "weight_decay": (1e-6, 0.3, "log"),
    }
    kinds = {"units": [], "rate": [], "repeat": [], "size": []}
    for name, one in pn.tunable(graph).items():
        value, setting = one["value"], one["setting"]
        if setting == "units" and value and one.get("like", "units") == "units":
            place = (max(4, value // 4), min(4096, value * 4), "log")
        elif setting == "rate":
            place = (0.0, 0.5, "even")
        elif setting == "repeat":
            place = (1, max(4, min(20, 2 * value)), "even")
        elif setting == "size" and value:
            place = [v for v in (16, 32, 64, 128) if v <= 4 * value]
        else:
            continue
        ends = place if isinstance(place, list) else [place[0], place[1]]
        if len(ends) < 2 or not all(_works(graph, {name: v}, inputs, outputs, ahead) for v in ends):
            continue
        kinds[setting].append((name, place))
    for name, place in [*kinds["units"], *kinds["rate"], *kinds["repeat"], *kinds["size"]][:MOST_TRIED]:
        found[name] = place
    return found


def other_ranges(graph: dict, rules: dict[str, dict], inputs: list[dict], outputs: int, ahead: bool) -> dict:
    """Where a search could look for the settings that it leaves alone by itself. A list holds only what works in this
    drawing. Settings that say what is asked, such as the loss, are left out: runs could not be compared by them."""
    # The training first, as `portable.MODELS` has it.
    out: dict[str, Any] = {
        "warm_up": {"from": 0, "to": 10},
        "average_weights": ["no", "yes"],
        "optimizer": ["adamw", "sgd", "muon"],
        "schedule": ["careful", "steady", "falling"],
        "gradient_limit": [0.5, 1.0, 5.0, 0],
        "batch_size": [32, 64, 128, 256, 512],
        "second_memory": [0.95, 0.99, 0.999],
    }
    asks = {*pn._LOSS, "part", "latest"}
    for name, rule in rules.items():
        if rule["setting"] in asks:
            continue
        works = lambda v, name=name: _works(graph, {name: v}, inputs, outputs, ahead)  # noqa: E731
        if "choices" in rule:
            some = [v for v in rule["choices"] if works(v)]
            place = some if len(some) > 1 else None
        else:
            low, high, now = rule["low"], rule["high"], rule["value"]
            if rule.get("whole"):
                some = [
                    v for v in (1, 2, 3, 4, 6, 8, 12, 16, 24, 32, 48, 64, 128, 256, 512) if low <= v <= high
                ]
                some = [v for v in some if (now or 64) / 4 <= v <= max(8, 4 * (now or 64)) and works(v)]
                place = some if len(some) > 1 else None
            elif (now and high / max(low, 1e-12) >= 100) or (low == 0 and high > 1):
                ends = max(low, (now or 1) / 10), min(high, (now or 1) * 10)
                place = {"from": ends[0], "to": ends[1]}
            else:
                place = {"from": low, "to": min(high, max(0.5, 2 * now))}
        if place:
            out[name] = place
    return out


def _works(graph: dict, change: dict, inputs: list[dict], outputs: int, ahead: bool = False) -> bool:
    try:
        return pn.inspect(pn.with_settings(graph, change), inputs, outputs, ahead=ahead)["ready"]
    except PipelineError:
        return False


# ---------------------------------------------------------------- as PyTorch code

_TORCH = {
    "relu": "nn.ReLU()",
    "gelu": 'nn.GELU(approximate="tanh")',
    "silu": "nn.SiLU()",
    "selu": "nn.SELU()",
    "leaky_relu": "nn.LeakyReLU()",
    "tanh": "nn.Tanh()",
    "sigmoid": "nn.Sigmoid()",
    "mish": "nn.Mish()",
    "softplus": "nn.Softplus()",
    "prelu": f"nn.PReLU(init={pn.FIRST_SLOPE})",
    "softmax": "nn.Softmax(dim=-1)",
}


_STARTS = {
    "he": "nn.init.kaiming_normal_({})",
    "glorot": "nn.init.xavier_normal_({})",
}


def _bend_code(settings: dict, key: str) -> str | None:
    if settings.get(key) == "leaky_relu":
        return f"nn.LeakyReLU({settings['slope']})"
    if settings.get(key) == "elu":
        return f"nn.ELU({settings['alpha']})"
    return _TORCH.get(settings.get(key, "none"))


def _more_code(me: str, step: dict) -> list[str]:
    """How the weights of a block start, and what the optimizer has to be told about them."""
    s, out = step["settings"], []
    if s.get("members", 1) == 1 and (way := _STARTS.get(s.get("start", "auto"))):
        names = ["in_proj_weight", "out_proj.weight"] if step["kind"] == "attention" else ["weight"]
        if step["kind"] == "recurrent":
            both = 2 if s["direction"] == "both" else 1
            names = [
                f"ways[{i // both}][{i % both}].weight_{part}_l0"
                for i in range(s["layers"] * both)
                for part in ("ih", "hh")
            ]
        out += [way.format(f"self.{me}.{name}") for name in names]
    usual = {k: rule["standard"] for k, rule in pn.BLOCKS[step["kind"]]["settings"].items()}
    told = [
        f"{words} times {s[key]:g}"
        for key, words in (("speed", "learning rate"), ("penalty", "weight decay"))
        if key in s and s[key] != usual[key]
    ]
    if s.get("learns") == "no":
        return [*out, f"self.{me}.requires_grad_(False)"]
    return out + (
        [f"# In the optimizer, a group of its own for self.{me}: {', '.join(told)}"] if told else []
    )


_RANGES_CODE = '''def cut(x, count):
    """The edges of `count` ranges per column, with about as many rows in each. Equal ones become one."""
    out = []
    for column in x.T:
        edges = torch.quantile(column, torch.linspace(0, 1, count + 1, dtype=x.dtype)).unique()
        out.append(torch.cat([edges, edges[-1:].expand(count + 1 - len(edges))]))
    return torch.stack(out)


def ranges(x, edges):
    """How far each value has come through each range, from 0 to 1. The first and the last go on without end."""
    low, wide = edges[:, :-1], edges.diff(dim=1)
    real = wide > 0
    last = real & ~torch.nn.functional.pad(real[:, 1:], (0, 1))
    full = (x[:, :, None] - low) / torch.where(real, wide, 1.0) * real
    full = torch.cat([full[:, :, :1], full[:, :, 1:].clamp(min=0)], dim=2)
    return torch.where(last, full, full.clamp(max=1))


'''


_LABELS_CODE = '''def one_of(x, codes, shares):
    """A column for each label, 1 where it holds. A label that was never there counts as the average row."""
    held = x == torch.tensor(codes, device=x.device)
    return torch.where(held.any(dim=1, keepdim=True), held.to(x.dtype), torch.tensor(shares, dtype=x.dtype, device=x.device))


'''


_READINGS_CODE = '''def moments(x, places, blanks, told):
    """Readings as (rows, moments, series), the oldest first, and which moments hold any. A column of zeros and one of
    ones behind x stand for what no column holds. A blank is 0, and the series in `told` say when they are blank."""
    x = torch.cat([x, x.new_zeros(x.shape[0], 1), x.new_ones(x.shape[0], 1)], dim=1)
    blank = x[:, torch.tensor(blanks)]
    return torch.cat([x[:, torch.tensor(places)] * (1 - blank), blank[:, :, told]], dim=2), blank.amin(dim=2) < 0.5


'''
_MEMORY_CODE = '''class Memory(nn.Module):
    """A GRU or LSTM that skips moments without any reading."""

    def __init__(self, kind, size, units, layers=1, both=False, dropout=0.0, every=False):
        super().__init__()
        self.every, self.dropout = every, nn.Dropout(dropout)
        sizes = [size] + [units * (1 + both)] * (layers - 1)
        self.ways = nn.ModuleList(nn.ModuleList(kind(n, units, batch_first=True) for _ in range(1 + both)) for n in sizes)

    def forward(self, x, there):
        rows, moments, _ = x.shape
        count, place = there.sum(1), torch.arange(moments, device=x.device).expand(rows, moments)
        order = torch.where(there, place, place + moments).argsort(dim=1)  # the empty moments go to the end
        turned = torch.where(place < count[:, None], count[:, None] - 1 - place, place)
        pick = lambda values, at: values.gather(1, at[:, :, None].expand(-1, -1, values.shape[2]))
        x = pick(x, order)
        for i, ways in enumerate(self.ways):
            x = self.dropout(x) if i else x
            said = [way(pick(x, turned) if j else x)[0] for j, way in enumerate(ways)]
            last = torch.cat([s[torch.arange(rows, device=x.device), (count - 1).clamp(min=0)] for s in said], dim=1)
            x = torch.cat([pick(s, turned) if j else s for j, s in enumerate(said)], dim=2)
            x = x * (place < count[:, None])[:, :, None]
        if not self.every:
            return last * (count > 0)[:, None]
        return torch.zeros_like(x).scatter(1, order[:, :, None].expand(-1, -1, x.shape[2]), x)


'''
_WAVES_CODE = '''def order(moments, size):
    """A pattern for each place, counted back from the last one."""
    turns = torch.arange(moments).flip(0)[:, None] / 10_000 ** (torch.arange(0, size, 2) / size)
    return torch.stack([turns.sin(), turns.cos()], dim=2).flatten(1)[:, :size]


'''


def network_code(store: Store, network: str | None = None, graph: dict | None = None) -> str:
    """The network as a PyTorch module that can be read, changed and used without Ithax-ML."""
    graph = get_network(store, network)["graph"] if graph is None else plain(graph)
    table = look(store, graph=graph)
    with pn.plainly():
        steps = pn.measure(
            pn.take_apart(graph), table["inputs"], table["outputs"], ahead=table.get("ahead", False)
        )
    return code_of(steps, table["inputs"], _task(store))


_LOSS_CODE = {
    "squared": "nn.functional.mse_loss(said, truth)",
    "huber": "2 * nn.functional.huber_loss(said, truth, delta={extreme_from})",
    "absolute": "nn.functional.l1_loss(said, truth)",
    "percentage": "((truth - said) / truth).abs().mean()",
    "quantile": "torch.maximum({level} * (truth - said), ({level} - 1) * (truth - said)).mean()",
    "range": "torch.maximum(levels * (truth[:, None] - said), (levels - 1) * (truth[:, None] - said)).mean()",
    "poisson": "nn.functional.poisson_nll_loss(said, truth)",
    "tweedie": "((2 - {p}) * said).exp().div(2 - {p}).sub(truth * ((1 - {p}) * said).exp() / (1 - {p})).mean()",
    "cross_entropy": "nn.functional.{entropy}(said, truth)",
    "focal": "((1 - torch.exp(-each)) ** {focus} * each).mean()",
}


_AROUND_CODE = '''def around(x, window, there=None):
    """The average of each line and those around it. Beyond an end, the last line there counts again. Lines that hold
    nothing do not count."""
    lines = x.shape[1]
    at = torch.arange(lines)[:, None] + torch.arange(window) - (window - 1) // 2
    at = at.clamp(0, lines - 1).to(x.device)
    if there is None:
        return x[:, at].mean(dim=2)
    held = there[:, at, None]
    return (x[:, at] * held).sum(dim=2) / held.sum(dim=2).clamp(min=1)


'''


_APART_CODE = '''
def apart(x, factors):
    """Each member of the network has its own factors. The rows come once for each member, one after the other."""
    return (x.reshape(-1, *factors.shape) * factors).flatten(0, 1)


'''


def _together_code(answer: dict, task: str) -> list[str]:
    """How the answers of several members become one."""
    s, members, many = answer["settings"], answer["settings"]["members"], answer["out"][0] > 1
    loss = pn.LOSSES[task][0] if s["loss"] == "auto" else s["loss"]
    if task == "classification":
        way, what = (".softmax(-1)", "chances") if many else (".sigmoid()", "chances")
    else:
        way, what = (".exp()", "answers") if loss in core.LOG_OBJECTIVES else ("", "answers")
    return [
        "",
        "",
        "def together(said):",
        f'    """The average of the {what} of the {members} members, one row for each row of x."""',
        f"    return said.reshape(-1, {members}, {answer['out'][0]}){way}.mean(dim=1)",
    ]


def _loss_code(answer: dict, task: str) -> list[str]:
    """The loss of a drawing as a function."""
    s, many = answer["settings"], answer["out"][0] > 1
    loss = pn.LOSSES[task][0] if s["loss"] == "auto" else s["loss"]
    entropy = "cross_entropy" if many else "binary_cross_entropy_with_logits"
    lines = ["", "", "def loss(said, truth):"]
    about = f"What it learns to get right: {loss.replace('_', '-')}."
    if loss in core.LOG_OBJECTIVES:
        about += " The network gives the logarithm of the answer."
    if s["members"] > 1:
        about += " Every member learns by itself."
    if loss == "range":
        about += " The network gives three numbers: low, middle and high."
        ends = [round((1 - s["share"]) / 2, 6), 0.5, round((1 + s["share"]) / 2, 6)]
        lines += [f'    """{about}"""', f"    levels = torch.tensor({ends}, device=said.device)"]
    else:
        lines += [f'    """{about}"""'] + ([] if many else ["    said = said[:, 0]"])
    if s["members"] > 1:
        lines.append(f"    truth = truth.repeat_interleave({s['members']}, dim=0)")
    if loss == "focal":
        lines.append(f'    each = nn.functional.{entropy}(said, truth, reduction="none")')
    if loss == "cross_entropy" and s["smoothing"]:
        if many:
            return [
                *lines,
                f"    return nn.functional.{entropy}(said, truth, label_smoothing={s['smoothing']})",
            ]
        lines.append(f"    truth = truth * (1 - {s['smoothing']}) + {s['smoothing']} / 2")
    kept = {k: v for k, v in s.items() if isinstance(v, int | float)}
    return [*lines, f"    return {_LOSS_CODE[loss].format(**kept, p=core.TWEEDIE_POWER, entropy=entropy)}"]


def _pool_code(me: str, come: str, how: str, there: str | None) -> list[str]:
    """Several lines as one row of numbers. Lines that hold nothing do not count."""
    if not there:
        way = {"average": ".mean(dim=1)", "largest": ".amax(dim=1)", "last": "[:, -1]", "all": ".flatten(1)"}
        return [f"{me} = {come}{way[how]}"]
    held, some = f"{there}[:, :, None]", f"{there}.any(dim=1, keepdim=True)"
    if how == "last":
        at = f"{there}.shape[1] - 1 - {there}.flip(1).long().argmax(dim=1)"
        return [f"{me} = {come}[torch.arange(x.shape[0]), {at}] * {some}"]
    return [
        f"{me} = "
        + {
            "average": f"({come} * {held}).sum(dim=1) / {there}.sum(dim=1, keepdim=True).clamp(min=1)",
            "largest": f"torch.where({held}, {come}, {pn.FAR}).amax(dim=1) * {some}",
            "all": f"({come} * {held}).flatten(1)",
        }[how]
    ]


def code_names(steps: list[dict]) -> dict[str, str]:
    """What each step is called in the code."""
    names: dict[str, str] = {}
    for step in steps:
        plain = "".join(c if c.isalnum() else "_" for c in step["id"])
        while plain in names.values() or not plain[0].isalpha():
            plain = f"x_{plain}" if not plain[0].isalpha() else f"{plain}_"
        names[step["id"]] = plain
    return names


def code_of(steps: list[dict], inputs: list[dict], task: str) -> str:
    names = code_names(steps)
    there: dict[str, str] = {}  # what says which lines of a step hold something
    make, run, members = [], [], pn.members_of(steps)
    if members > 1:
        run.append(f"x = x.repeat_interleave({members}, dim=0)  # each row once for each member")
    lines = any(
        len(s["out"]) == 2 and s["kind"] == "normalize" and s["settings"]["over"] == "batch" for s in steps
    )
    for step in steps:
        me, kind, s = names[step["id"]], step["kind"], step["settings"]
        got = [names[f] for f in step["from"]]
        own = step["weights"].get("apart")
        if own:
            first = ", 1" if len(own) == 3 else ""  # a line begins with one factor for all its numbers
            begin = "torch.randn({}).sign()" if kind in ("input", "readings") else "torch.randn({})"
            shape = f"{own[0]}, {own[1]}{first}"
            repeat = f".repeat(1, 1, {own[2]})" if first else ""
            if kind == "readings":  # a series begins with one factor for all its moments
                shape, repeat = f"{own[0]}, 1, {own[2]}", f".repeat(1, {own[1]}, 1)"
            begin = begin.format(shape) + repeat
            make.append(f"self.{me}_apart = nn.Parameter({begin})")
        come, size = got[0] if got else "x", step["in"][0][-1] if step["in"] else 0
        known = [there.get(f) for f in step["from"]]
        full = " | ".join(dict.fromkeys(known)) if known and all(known) else None
        if full and len(step["out"]) == 2 and kind != "cut":  # its lines are pieces, not moments
            there[step["id"]] = f"({full})" if "|" in full else full
        if kind == "readings":
            spots = [at.tolist() for at in pn._spots(step["reads"], len(inputs))]
            make.append(f"# The oldest moment first. Series: {', '.join(step['reads']['series'])}")
            make.append(f"self.{me}_places, self.{me}_blanks = {spots[0]}, {spots[1]}")
            run.append(
                f"{me}, {me}_there = moments(x, self.{me}_places, self.{me}_blanks, {pn._told(step['reads'])})"
            )
            there[step["id"]] = f"{me}_there"
            if own:
                run.append(f"{me} = apart({me}, self.{me}_apart)")
            continue
        if kind in ("input", "embedding", "tokens"):
            numbers, labels = step["reads"]["numbers"], step["reads"]["labels"]
            parts = [f"x[:, {numbers}]"] if numbers else []
            if kind == "input":
                parts += [
                    f"one_of(x[:, [{one['at']}]], {one['codes']}, {[round(v, 9) for v in one['shares']]})"
                    if "shares" in one
                    else f"(x[:, [{one['at']}]] == torch.tensor({one['codes']}, device=x.device)).to(x.dtype)"
                    for one in labels
                ]
            else:
                shapes = [step["weights"][f"table{i}"] for i in range(len(labels))]
                if labels:
                    make.append(f"self.{me} = nn.ModuleList([")
                    make += [
                        f"    nn.Embedding({a}, {b}),  # {one['name']!r}"
                        for (a, b), one in zip(shapes, labels, strict=True)
                    ]
                    make.append("])")
                spots = [one["at"] for one in labels]
                looked = f"[table(x[:, at].long()) for table, at in zip(self.{me}, {spots})]"
                make += _more_code(me, step)
                if kind == "embedding":
                    run.append(f"{me} = torch.cat({looked}, dim=1)")
                    if own:
                        run.append(f"{me} = apart({me}, self.{me}_apart)")
                    continue
                parts = []
                if numbers:
                    (m, d), count = step["weights"]["shift"], s["waves"]
                    shift = f" + self.{me}_shift" if s["bias"] == "yes" else ""
                    if shift:
                        make.append(f"self.{me}_shift = nn.Parameter(torch.zeros({m}, {d}))")
                    if s["numbers"] == "waves":
                        make.append(
                            f"self.{me}_waves = nn.Parameter(torch.randn({m}, {count}) * {s['frequency']})"
                        )
                        make.append(
                            f"self.{me}_weights = nn.Parameter(torch.randn({m}, {2 * count}, {d}) / {d}**0.5)"
                        )
                        run.append(f"turns = 2 * torch.pi * x[:, {numbers}, None] * self.{me}_waves")
                        run.append("waves = torch.cat([turns.sin(), turns.cos()], dim=2)")
                        parts.append(f'torch.einsum("rcw,cwd->rcd", waves, self.{me}_weights){shift}')
                    elif s["numbers"] == "ranges":
                        make += [
                            f"# Before training: net.{me}_edges = cut(x[:, {numbers}], {s['ranges']}), with the training rows",
                            f'self.register_buffer("{me}_edges", torch.zeros({m}, {s["ranges"] + 1}))',
                            f"self.{me}_weights = nn.Parameter(torch.randn({m}, {s['ranges']}, {d}) * (2 / {s['ranges']} / {d}) ** 0.5)",
                        ]
                        run.append(f"full = ranges(x[:, {numbers}], self.{me}_edges)")
                        parts.append(f'torch.einsum("rcw,cwd->rcd", full, self.{me}_weights){shift}')
                    else:
                        make.append(f"self.{me}_weights = nn.Parameter(torch.randn({m}, {d}) / {d}**0.5)")
                        parts.append(f"x[:, {numbers}, None] * self.{me}_weights{shift}")
                if labels:
                    parts.append(f"torch.stack({looked}, dim=1)")
            run.append(
                f"{me} = " + (parts[0] if len(parts) == 1 else f"torch.cat([{', '.join(parts)}], dim=1)")
            )
            if own:
                run.append(f"{me} = apart({me}, self.{me}_apart)")
        elif kind == "per_step":
            made = step["out"][0] * s["size"]
            make.append(
                f"self.{me} = nn.Linear({size}, {made}{'' if s['bias'] == 'yes' else ', bias=False'})"
            )
            if bend := _bend_code(s, "activation"):
                make.append(f"self.{me}_bend = {bend}")
            said = f"self.{me}_bend(self.{me}({come}))" if bend else f"self.{me}({come})"
            run.append(f"{me} = {said}.reshape(x.shape[0], {step['out'][0]}, {s['size']})")
        elif kind == "cut":
            held = f"({come} * {full}[:, :, None])" if full else come
            run.append(f"{me} = {held}.reshape(x.shape[0], {step['out'][0]}, {s['length']})")
        elif kind == "neighbours":
            run.append(f"{me} = around({come}, {s['window']}{f', {full}' if full else ''})")
        elif kind == "output" and len(step["in"][0]) == 2:  # one number from each line
            if members > 1:
                make.append(
                    f"self.{me}_weights = nn.Parameter(torch.randn({members}, {size}, 1) * 0.1 / {size}**0.5)"
                )
                shift = ""
                if s["bias"] == "yes":
                    make.append(f"self.{me}_shift = nn.Parameter(torch.zeros({members}, 1, 1))")
                    shift = f" + self.{me}_shift"
                run.append(
                    f"{me} = {come}.reshape(-1, {members}, *{come}.shape[1:]) @ self.{me}_weights{shift}"
                )
                run.append(f"{me} = {me}.flatten(0, 1)[:, :, 0]")
            else:
                make.append(f"self.{me} = nn.Linear({size}, 1{'' if s['bias'] == 'yes' else ', bias=False'})")
                run.append(f"{me} = self.{me}({come})[:, :, 0]")
        elif kind == "output" and members > 1:
            units = step["out"][-1]
            wide = {"he": f"(2 / {size})**0.5", "glorot": f"(2 / {size + units})**0.5"}
            wide = wide.get(s["start"], f"0.1 / {size}**0.5")
            make.append(f"self.{me}_weights = nn.Parameter(torch.randn({members}, {size}, {units}) * {wide})")
            shift = ""
            if s["bias"] == "yes":
                make.append(f"self.{me}_shift = nn.Parameter(torch.zeros({members}, {units}))")
                shift = f" + self.{me}_shift"
            run.append(f"{come} = {come}.reshape(-1, {members}, {size})")
            run.append(
                f'{me} = (torch.einsum("nmd,mdo->nmo", {come}, self.{me}_weights){shift}).flatten(0, 1)'
            )
        elif kind in ("dense", "output"):
            bias = "" if s["bias"] == "yes" else ", bias=False"
            make.append(f"self.{me} = nn.Linear({size}, {step['out'][-1]}{bias})")
            bend = _bend_code(s, "activation")
            if bend:
                make.append(f"self.{me}_bend = {bend}")
            run.append(f"{me} = " + (f"self.{me}_bend(self.{me}({come}))" if bend else f"self.{me}({come})"))
        elif kind == "activation":
            make.append(f"self.{me} = {_bend_code(s, 'kind')}")
            run.append(f"{me} = self.{me}({come})")
        elif kind == "dropout":
            make.append(f"self.{me} = nn.Dropout{'1d' if s['hides'] == 'lines' else ''}({s['rate']})")
            run.append(f"{me} = self.{me}({come})")
        elif kind == "normalize":
            what = (
                {"layer": "LayerNorm", "rms": "RMSNorm"}[s["over"]]
                if s["over"] != "batch"
                else "BatchLines"
                if len(step["out"]) == 2
                else "BatchNorm1d"
            )
            asked = [str(size)] + (
                [f"eps={s['epsilon']}"] if s["epsilon"] != 1e-5 or s["over"] == "rms" else []
            )
            if s["over"] == "batch" and s["momentum"] != 0.1:
                asked.append(f"momentum={s['momentum']}")
            if s["learned"] == "no":
                asked.append("affine=False" if s["over"] == "batch" else "elementwise_affine=False")
            make.append(f"self.{me} = {'' if what == 'BatchLines' else 'nn.'}{what}({', '.join(asked)})")
            run.append(f"{me} = self.{me}({come})")
        elif kind == "recurrent":
            asked = [f"nn.{s['memory'].upper()}", str(size), str(s["units"])]
            asked += [f"layers={s['layers']}"] if s["layers"] > 1 else []
            asked += ["both=True"] if s["direction"] == "both" else []
            asked += [f"dropout={s['dropout']}"] if s["dropout"] and s["layers"] > 1 else []
            asked += ["every=True"] if s["gives"] == "every" else []
            make.append(f"self.{me} = Memory({', '.join(asked)})")
            all_there = f"torch.ones({come}.shape[:2], dtype=torch.bool, device=x.device)"
            run.append(f"{me} = self.{me}({come}, {full or all_there})")
        elif kind == "window":
            back = (s["window"] - 1) * s["gaps"]
            before = back if s["sees"] == "earlier" else (s["window"] - 1) // 2 * s["gaps"]
            asked = [str(size), str(s["units"]), str(s["window"])]
            asked += ([f"dilation={s['gaps']}"] if s["gaps"] > 1 else []) + (
                [] if s["bias"] == "yes" else ["bias=False"]
            )
            make.append(f"self.{me} = nn.Conv1d({', '.join(asked)})")
            if bend := _bend_code(s, "activation"):
                make.append(f"self.{me}_bend = {bend}")
            held = f"({come} * {full}[:, :, None])" if full else come
            run.append(f"{me} = nn.functional.pad({held}.transpose(1, 2), ({before}, {back - before}))")
            run.append(f"{me} = self.{me}({me}).transpose(1, 2)")
            if bend:
                run.append(f"{me} = self.{me}_bend({me})")
        elif kind == "attention":
            if s["order"] == "learned":
                make.append(f"self.{me}_order = nn.Parameter(torch.zeros({step['in'][0][0]}, {size}))")
                run.append(f"{me} = {come} + self.{me}_order")
                come = me
            elif s["order"] == "waves":
                run.append(f"{me} = {come} + order({step['in'][0][0]}, {size}).to({come})")
                come = me
            asked = [str(size), str(s["heads"])] + ([f"dropout={s['dropout']}"] if s["dropout"] else [])
            asked += ([] if s["bias"] == "yes" else ["bias=False"]) + ["batch_first=True"]
            make.append(f"self.{me} = nn.MultiheadAttention({', '.join(asked)})")
            hide = f", key_padding_mask=(~{full}) * {pn.FAR}" if full else ""
            run.append(f"{me} = self.{me}({come}, {come}, {come}, need_weights=False{hide})[0]")
        elif kind == "factor":
            make.append(f"self.{me} = nn.Parameter(torch.ones({size}))")
            run.append(f"{me} = {come} * self.{me}")
        elif kind == "join" and s["how"] == "likeness":
            run.append(f"{me} = nn.functional.cosine_similarity({got[0]}, {got[1]}, dim=-1)[..., None]")
        elif kind == "join":
            sign = {"add": " + ", "multiply": " * ", "take_away": " - "}.get(s["how"])
            if s["how"] == "take_away":  # one row can be taken from every line
                rows = [len(shape) == 1 and len(step["out"]) == 2 for shape in step["in"]]
                got = [f"{one}[:, None]" if row else one for one, row in zip(got, rows, strict=True)]
            run.append(f"{me} = " + (sign.join(got) if sign else f"torch.cat([{', '.join(got)}], dim=-1)"))
        elif kind == "pool":
            run += _pool_code(me, come, s["how"], full)
        if step["in"]:
            make += _more_code(me, step)
    columns = [
        f"    # {i['at']}: {i['name']!r}{' (the number of the label)' if i['label'] else ''}" for i in inputs
    ]
    helper = (
        [
            "class BatchLines(nn.BatchNorm1d):",
            '    """Batch normalization over rows and lines together."""',
            "",
            "    def forward(self, x):",
            "        return super().forward(x.transpose(1, 2)).transpose(1, 2)",
            "",
            "",
        ]
        if lines
        else []
    )
    if any(s["settings"].get("numbers") == "ranges" and s["reads"]["numbers"] for s in steps):
        helper += _RANGES_CODE.splitlines()
    kinds = {s["kind"] for s in steps}
    for text, used in (
        (_LABELS_CODE, any("shares" in o for s in steps for o in (s.get("reads") or {}).get("labels", []))),
        (_READINGS_CODE, "readings" in kinds),
        (_MEMORY_CODE, "recurrent" in kinds),
        (_AROUND_CODE, "neighbours" in kinds),
        (_WAVES_CODE, any(s["settings"].get("order") == "waves" for s in steps)),
    ):
        helper += text.splitlines() if used else []
    if members > 1:
        helper += _APART_CODE.splitlines()[1:]
    return "\n".join(
        [
            '"""A network drawn in Ithax-ML. It gives raw scores: use a sigmoid or softmax to get chances."""',
            "",
            "import torch",
            "from torch import nn",
            "",
            "",
            *helper,
            "class Network(nn.Module):",
            "    # The columns of x, prepared and scaled:",
            *columns,
            "",
            "    def __init__(self):",
            "        super().__init__()",
            *(f"        {line}" for line in make),
            "",
            "    def forward(self, x):",
            *(f"        {line}" for line in run),
            f"        return {names[steps[-1]['id']]}",
            *_loss_code(steps[-1], task),
            *(_together_code(steps[-1], task) if members > 1 else []),
            "",
        ]
    )
