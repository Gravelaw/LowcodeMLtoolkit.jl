"""Networks that somebody drew: checking them, training them with PyTorch, and answering without it.

RULE: the same as for portable.py, which is the only file this one may use. Both are stored with every run of a
drawn network and copied unchanged into its export.

A drawing is plain data: blocks with settings, and arrows between them. A block of the user's own holds a drawing
itself. Before anything is calculated, all of them are taken apart into `steps`: one simple operation after another,
each naming the steps it reads from. The checks, the training and the answers all follow this one list, so the
picture, the numbers beside it and the trained model can never disagree.
"""

from __future__ import annotations

import base64
import contextlib
import itertools
import math
import re
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from typing import Any

import numpy as np

try:
    from . import portable as core
except ImportError:  # in an export both files stand on their own
    import portable as core

PipelineError = core.PipelineError
FORMAT = 1
MAX_BLOCKS = 200  # on one canvas
MAX_STEPS = 1000  # after blocks of one's own are taken apart
MAX_WEIGHTS = 20_000_000
MAX_DEPTH = 5  # a block in a block in a block …
REFIT_ROWS = 50_000  # with fewer rows, the left-out ones are worth learning from as well
CARD_WORK = 50_000_000  # weights times rows in one step, from which a graphics card is worth its overhead
MANY_LINES = 100

_COLUMNS = {"standard": "all", "columns": True}
_SIZE = {"standard": 64, "low": 0, "high": 4096, "whole": True}
ACTIVATIONS = [
    "relu", "gelu", "silu", "selu", "leaky_relu", "elu", "mish", "softplus", "prelu", "tanh", "sigmoid", "none"
]  # fmt: skip
# `more`: for people who know what they want, so the page folds it away. `when`: it only counts when another setting of
# the block has one of these values. The standard is always what a network did before the setting existed, because a
# stored network does not name settings that are newer than itself.
_YES = {"standard": "yes", "choices": ["yes", "no"], "more": True}
_START = {"standard": "auto", "choices": ["auto", "he", "glorot"], "more": True}
_TIMES = {"standard": 1.0, "low": 0.0, "high": 100.0, "more": True}
_SLOPE = {"standard": 0.01, "low": 0.0, "high": 1.0}
_ALPHA = {"standard": 1.0, "low": 0.01, "high": 10.0}  # how far below zero ELU goes
MAY_STOP = ("relu",)  # below zero these give 0 and learn nothing, so that a unit can end there for good
MOST_WATCHED = 1000  # rows that `_inside` looks at
MOST_LOOKED = 60  # lines of an Attention whose looks are kept with a run
FIRST_SLOPE = 0.25  # what PReLU begins with, before it learns its slope
# penalty and speed multiply weight_decay and learning_rate of the training, for the weights of this block alone.
# A block that does not learn keeps the weights it begins with.
_FASTER = {**_TIMES, "low": 0.001}
_MAY_LEARN = {"learns": _YES, "speed": {**_FASTER, "when": {"learns": ["yes"]}}}
_LEARNS = {"start": _START, "penalty": {**_TIMES, "when": {"learns": ["yes"]}}, **_MAY_LEARN}
# What a network can learn to get right. "auto" is the first one that suits the target.
LOSSES = {
    "regression": ["squared", "huber", "absolute", "percentage", "quantile", "poisson", "tweedie", "range"],
    "classification": ["cross_entropy", "focal"],
}
STEP_LOSSES = ("squared", "huber", "absolute", "quantile")  # those for values around 0
_LOSS = {
    "loss": {
        "standard": "auto",
        "choices": ["auto", *LOSSES["regression"], *LOSSES["classification"]],
        "for": {task: ["auto", *names] for task, names in LOSSES.items()},
    },
    "level": {"standard": 0.5, "low": 0.001, "high": 0.999, "when": {"loss": ["quantile"]}},
    # Three answers for each row: a low one, the middle and a high one. `share` of the rows should lie between.
    "share": {"standard": 0.8, "low": 0.1, "high": 0.99, "when": {"loss": ["range"]}},
    "extreme_from": {"standard": 1.0, "low": 0.1, "high": 10.0, "when": {"loss": ["huber"]}},
    "focus": {"standard": 2.0, "low": 0.1, "high": 5.0, "when": {"loss": ["focal"]}},
}
# Several members: small networks in one drawing. They share every weight but two kinds. Each has its own factor for every
# number that a start block gives ("apart"), and an answer of its own, and the answers are averaged. The method is the
# small form of TabM (Gorishniy and others, 2025).
_MEMBERS = {"standard": 1, "low": 1, "high": 64, "whole": True}
# A column of a series: the same thing several times, such as speed_back_1, speed_back_2 or sales_1 to sales_12.
_NUMBERED = re.compile(r"(.+?)[ _.-]?(\d{1,4})")
FAR = -1e9  # what a line that is not there scores, so that nobody looks at it
# takes: the fewest and the most arrows into a block. None: any number.
BLOCKS: dict[str, dict] = {
    "input": {
        "label": "Columns",
        "group": "start",
        "takes": (0, 0),
        "about": "The columns of your table. A label becomes one 0 or 1 per value.",
        "settings": {"columns": _COLUMNS},
    },
    "embedding": {
        "label": "Labels as numbers",
        "group": "start",
        "takes": (0, 0),
        "about": "Learns a few numbers for each label, so that labels that act alike get similar ones. Good for "
        "columns with many labels. Known as an embedding.",
        "settings": {
            "columns": {"standard": "labels", "columns": True},
            "size": {"standard": 0, "low": 0, "high": 512, "whole": True},  # 0: from the number of labels
            "penalty": {**_TIMES, "standard": 0.0, "when": {"learns": ["yes"]}},
            **_MAY_LEARN,
        },
    },
    "tokens": {
        "label": "One line per column",
        "group": "start",
        "takes": (0, 0),
        "about": "Turns every column into a line of learned numbers, so that Attention can compare columns.",
        "settings": {
            "columns": _COLUMNS,
            "size": {"standard": 32, "low": 1, "high": 512, "whole": True},
            "numbers": {"standard": "straight", "choices": ["straight", "waves", "ranges"]},
            "ranges": {"standard": 16, "low": 2, "high": 256, "whole": True, "when": {"numbers": ["ranges"]}},
            "waves": {"standard": 8, "low": 1, "high": 64, "whole": True, "when": {"numbers": ["waves"]}},
            "frequency": {  # cycles per spread of the column
                "standard": 0.5,
                "low": 0.01,
                "high": 10.0,
                "more": True,
                "when": {"numbers": ["waves"]},
            },
            "bias": _YES,
            "penalty": _TIMES,
            "speed": _FASTER,
        },
    },
    "readings": {
        "label": "Readings over time",
        "group": "start",
        "takes": (0, 0),
        "about": "Columns that hold the same thing several times, such as speed_back_1 to speed_back_20, as one line per "
        "moment, the oldest first. Blank moments are skipped by the blocks behind it. Combine tables makes such columns "
        "from a log.",
        "settings": {
            "columns": _COLUMNS,
            # In a forecast over whole series: what is known up to the start (the names end with back_1, back_2 and so on),
            # or what is known for the periods to forecast (ahead_1, ahead_2 and so on).
            "part": {"standard": "all", "choices": ["all", "past", "ahead"]},
            "latest": {  # number 1, or the highest number
                "standard": "first",
                "choices": ["first", "last"],
                "when": {"part": ["all"]},
            },
            "longest": {
                "standard": 0,
                "low": 0,
                "high": 1000,
                "whole": True,
            },  # 0: all, else the oldest are cut
        },
    },
    "dense": {
        "label": "Dense",
        "group": "layer",
        "takes": (1, 1),
        "about": "Every unit looks at everything that comes in. The usual layer.",
        "settings": {
            "units": {**_SIZE, "when": {"like": ["units"]}},  # 0: as many as come in
            # As wide as what comes in, or what comes into the block of one's own around it, `times` a factor. So the
            # inside of a block can be wider than its ends, whatever it stands behind.
            "like": {"standard": "units", "choices": ["units", "input", "block"], "more": True},
            "times": {
                "standard": 1.0,
                "low": 0.1,
                "high": 16.0,
                "more": True,
                "when": {"like": ["input", "block"]},
            },
            "activation": {"standard": "relu", "choices": ACTIVATIONS},
            "slope": {**_SLOPE, "when": {"activation": ["leaky_relu"]}},
            "alpha": {**_ALPHA, "when": {"activation": ["elu"]}},
            "bias": _YES,
            **_LEARNS,
        },
    },
    "recurrent": {
        "label": "Memory",
        "group": "layer",
        "takes": (1, 1),
        "about": "Reads the lines one after the other and remembers what matters. For readings over time. Known as GRU "
        "and LSTM.",
        "settings": {
            "memory": {"standard": "gru", "choices": ["gru", "lstm"]},
            "units": {"standard": 64, "low": 1, "high": 1024, "whole": True},
            "layers": {"standard": 1, "low": 1, "high": 4, "whole": True},
            "direction": {"standard": "forward", "choices": ["forward", "both"]},
            "gives": {"standard": "last", "choices": ["last", "every"]},
            "dropout": {"standard": 0.0, "low": 0.0, "high": 0.9, "when": {"layers": [2, 3, 4]}},
            **_LEARNS,
        },
    },
    "window": {
        "label": "Sliding window",
        "group": "layer",
        "takes": (1, 1),
        "about": "Looks at a few neighbouring lines at a time and finds short patterns, wherever they are. For regular "
        "readings over time. Known as a convolution.",
        "settings": {
            "units": {"standard": 32, "low": 1, "high": 4096, "whole": True},
            "window": {"standard": 3, "low": 1, "high": 64, "whole": True},
            "gaps": {"standard": 1, "low": 1, "high": 64, "whole": True},
            "sees": {"standard": "earlier", "choices": ["earlier", "around"]},
            "activation": {"standard": "relu", "choices": ACTIVATIONS},
            "slope": {**_SLOPE, "when": {"activation": ["leaky_relu"]}},
            "alpha": {**_ALPHA, "when": {"activation": ["elu"]}},
            "bias": _YES,
            **_LEARNS,
        },
    },
    "attention": {
        "label": "Attention",
        "group": "layer",
        "takes": (1, 1),
        "about": "Each line looks at all the others and takes what it needs from them. Needs lines, such as those "
        "from One line per column.",
        "settings": {
            "heads": {"standard": 4, "low": 1, "high": 32, "whole": True},
            "order": {"standard": "none", "choices": ["none", "waves", "learned"]},
            "dropout": {"standard": 0.0, "low": 0.0, "high": 0.9},
            "bias": _YES,
            **_LEARNS,
        },
    },
    "per_step": {
        "label": "A line per period ahead",
        "group": "layer",
        "takes": (1, 1),
        "about": "Gives each period to forecast a line of learned numbers, so that what is known in advance about it can "
        "stand beside them. For forecasts over whole series.",
        "settings": {
            "size": {"standard": 8, "low": 1, "high": 256, "whole": True},
            "activation": {"standard": "none", "choices": ACTIVATIONS},
            "slope": {**_SLOPE, "when": {"activation": ["leaky_relu"]}},
            "alpha": {**_ALPHA, "when": {"activation": ["elu"]}},
            "bias": _YES,
            **_LEARNS,
        },
    },
    "activation": {
        "label": "Activation",
        "group": "shape",
        "takes": (1, 1),
        "about": "Bends the numbers, so that the network can learn curves. Dense brings one of its own.",
        "settings": {
            "kind": {"standard": "relu", "choices": [*ACTIVATIONS[:-1], "softmax"]},
            "slope": {**_SLOPE, "when": {"kind": ["leaky_relu"]}},
            "alpha": {**_ALPHA, "when": {"kind": ["elu"]}},
        },
    },
    "normalize": {
        "label": "Normalize",
        "group": "shape",
        "takes": (1, 1),
        "about": "Keeps the numbers on one scale, which makes deep networks learn faster.",
        "settings": {
            "over": {"standard": "batch", "choices": ["batch", "layer", "rms"]},
            "momentum": {
                "standard": 0.1,
                "low": 0.001,
                "high": 1.0,
                "more": True,
                "when": {"over": ["batch"]},
            },
            "epsilon": {"standard": 1e-5, "low": 1e-10, "high": 1.0, "more": True},
            "learned": _YES,
            "speed": {**_FASTER, "when": {"learned": ["yes"]}},
        },
    },
    "dropout": {
        "label": "Dropout",
        "group": "shape",
        "takes": (1, 1),
        "about": "Ignores some numbers at random while learning, so that the network does not learn rows by heart.",
        "settings": {
            "rate": {"standard": 0.2, "low": 0.0, "high": 0.9},
            "hides": {"standard": "numbers", "choices": ["numbers", "lines"]},
        },
    },
    "factor": {
        "label": "Factor per column",
        "group": "shape",
        "takes": (1, 1),
        "about": "Learns one factor for each number that comes in, so that some count more from the start. It does not say "
        "how important a column is.",
        "settings": _MAY_LEARN,
    },
    "join": {
        "label": "Join",
        "group": "path",
        "takes": (2, None),
        "about": "Brings several paths together: side by side, added up, multiplied, or the later ones taken away from the "
        "first. One row can be taken away from every line. Of two paths it can also say how alike they are.",
        "settings": {
            "how": {"standard": "beside", "choices": ["beside", "add", "multiply", "take_away", "likeness"]}
        },
    },
    "pool": {
        "label": "Lines to one",
        "group": "path",
        "takes": (1, 1),
        "about": "Turns lines back into one row of numbers: their average, the largest, the last one, or all of them.",
        "settings": {"how": {"standard": "average", "choices": ["average", "largest", "last", "all"]}},
    },
    "cut": {
        "label": "Cut into lines",
        "group": "path",
        "takes": (1, 1),
        "about": "Cuts the numbers that come in into lines of equal length, such as a past of 168 hours into 7 days. "
        "Attention can then compare the pieces.",
        "settings": {"length": {"standard": 12, "low": 1, "high": 4096, "whole": True}},
    },
    "neighbours": {
        "label": "Average of neighbours",
        "group": "path",
        "takes": (1, 1),
        "about": "Each line becomes the average of the lines around it, which leaves the trend. Taken away from the lines "
        "themselves, it leaves the rest. Nothing is learned here.",
        "settings": {"window": {"standard": 25, "low": 2, "high": 1000, "whole": True}},
    },
    "output": {
        "label": "Answer",
        "group": "end",
        "takes": (1, 1),
        "about": "The prediction, and the loss: what the network learns to get right. Its size follows from the target.",
        "settings": {
            **_LOSS,
            # Classes that are a little less sure than yes and no. Only while it learns.
            "smoothing": {
                "standard": 0.0,
                "low": 0.0,
                "high": 0.5,
                "more": True,
                "only": "classification",
                "when": {"loss": ["auto", "cross_entropy"]},
            },
            "starts_at": {
                "standard": "zero",
                "choices": ["zero", "share"],
                "more": True,
                "only": "classification",
            },
            "members": _MEMBERS,
            "bias": _YES,
            "start": _START,
            "penalty": _TIMES,
            "speed": _FASTER,
        },
    },
    "custom": {
        "label": "Your block",
        "group": "own",
        "takes": (1, 1),
        "about": "Several blocks that were saved as one.",
        "settings": {"repeat": {"standard": 1, "low": 1, "high": 20, "whole": True}},
    },
    "entry": {
        "label": "What comes in",
        "group": "inside",
        "takes": (0, 0),
        "about": "What the block is given.",
        "settings": {},
    },
    "exit": {
        "label": "What goes out",
        "group": "inside",
        "takes": (1, 1),
        "about": "What the block gives on.",
        "settings": {},
    },
}


STARTS = ("input", "embedding", "tokens", "readings")


# ---------------------------------------------------------------- the drawing


class _Bad(Exception):
    """Something in a drawing that has to change. `fix` is a change that would do."""

    def __init__(self, node: str | None, text: str, fix: dict | None = None):
        super().__init__(text)
        self.problem = {"node": node, "level": "error", "text": text, **({"fix": fix} if fix else {})}


def name_of(node: dict, blocks: dict | None = None) -> str:
    """What a person calls a block."""
    if node.get("label"):
        return node["label"]
    if node["kind"] == "custom" and blocks and node.get("block") in blocks:
        return blocks[node["block"]]["name"]
    number = node["id"].rpartition("_")[2]
    return BLOCKS[node["kind"]]["label"] + (f" {number}" if number.isdigit() else "")


def settings_of(node: dict) -> dict:
    """The settings of a block with the usual values filled in. Refuses unknown ones and values that make no sense."""
    known, given = BLOCKS[node["kind"]]["settings"], node.get("settings") or {}
    if not isinstance(given, dict) or (unknown := set(given) - set(known)):
        names = ", ".join(sorted(map(str, unknown))) if isinstance(given, dict) else "like this"
        raise _Bad(
            node["id"], f"{name_of(node)} has no setting {names}. Settings: {', '.join(known) or 'none'}."
        )
    out = {}
    for key, rule in known.items():
        value = given.get(key, rule["standard"])
        if "choices" in rule:
            right, words = value in rule["choices"], f"one of: {', '.join(rule['choices'])}"
        elif rule.get("columns"):
            several = isinstance(value, list) and value and all(isinstance(c, str) for c in value)
            right, words = (
                value in ("all", "numbers", "labels") or several,
                "all, numbers, labels or column names",
            )
        else:
            number = isinstance(value, int | float) and not isinstance(value, bool)
            whole = rule.get("whole")
            right = number and rule["low"] <= value <= rule["high"] and (not whole or value == int(value))
            words = f"a {'whole ' if whole else ''}number from {rule['low']:g} to {rule['high']:g}"
            value = int(value) if right and whole else value
        if not right:
            raise _Bad(node["id"], f"{name_of(node)}: {key} must be {words}.")
        out[key] = value
    return out


def _structure(graph: Any, inside: bool) -> tuple[dict[str, dict], dict[str, list[str]]]:
    """The blocks by id, and what each of them reads from, in the order of the arrows."""
    if not isinstance(graph, dict) or not isinstance(graph.get("nodes"), list) or not graph["nodes"]:
        raise _Bad(None, "The network has no blocks yet.")
    if len(graph["nodes"]) > MAX_BLOCKS:
        raise _Bad(
            None, f"A network has at most {MAX_BLOCKS} blocks. Save parts of it as blocks of your own."
        )
    nodes: dict[str, dict] = {}
    allowed = set(BLOCKS) - ({*STARTS, "output"} if inside else {"entry", "exit"})
    for node in graph["nodes"]:
        key, kind = (node.get("id"), node.get("kind")) if isinstance(node, dict) else (None, None)
        plain = isinstance(key, str) and key.replace("_", "").isalnum() and key.isascii() and len(key) <= 40
        if not plain or kind not in BLOCKS:
            raise _Bad(None, f"A block is damaged: id {key!r}, kind {kind!r}.")
        if key in nodes:
            raise _Bad(key, f"Two blocks have the id {key}.")
        if kind not in allowed:
            where = "inside a block of your own" if inside else "in a network"
            raise _Bad(key, f"{name_of(node)} cannot be used {where}.")
        nodes[key] = node
    sources: dict[str, list[str]] = {key: [] for key in nodes}
    for edge in graph.get("edges") or []:
        if not isinstance(edge, list | tuple) or len(edge) != 2 or any(e not in nodes for e in edge):
            raise _Bad(None, f"An arrow is damaged: {edge!r}.")
        if edge[0] not in sources[edge[1]]:
            sources[edge[1]].append(edge[0])
    end, start = ("exit", "entry") if inside else ("output", None)
    for kind in filter(None, (end, start)):
        found = [n for n in nodes.values() if n["kind"] == kind]
        if len(found) != 1:
            words = BLOCKS[kind]["label"]
            fix = {"do": "add", "kind": kind, "words": "Add it"} if not found else None
            raise _Bad(
                found[1]["id"] if found else None,
                f"There are {len(found)} blocks '{words}', but only one is possible."
                if found
                else f"The block '{words}' is missing.",
                fix,
            )
    return nodes, sources


def _in_order(nodes: dict[str, dict], sources: dict[str, list[str]]) -> list[str]:
    """The blocks that lead to the end, each after those it reads from."""
    end = next(k for k, n in nodes.items() if n["kind"] in ("output", "exit"))
    order: list[str] = []
    state: dict[str, int] = {}
    todo = [(end, iter(sources[end]))]
    state[end] = 1
    while todo:
        key, rest = todo[-1]
        for source in rest:
            if state.get(source) == 1:
                raise _Bad(key, f"The arrows go round in a circle through {name_of(nodes[key])}. Remove one.")
            if source not in state:
                state[source] = 1
                todo.append((source, iter(sources[source])))
                break
        else:
            state[key] = 2
            order.append(key)
            todo.pop()
    return order


def _count_arrows(node: dict, got: int, blocks: dict) -> None:
    least, most = BLOCKS[node["kind"]]["takes"]
    name = name_of(node, blocks)
    if got < least:
        text = (
            f"{name} has nothing coming in."
            if got == 0
            else f"{name} needs at least {least} arrows coming in."
        )
        raise _Bad(node["id"], f"{text} Draw an arrow to it.")
    if most is not None and got > most:
        if most == 0:
            raise _Bad(node["id"], f"{name} is a beginning, so no arrow can lead to it.")
        fix = {"do": "join", "node": node["id"], "words": "Add a Join"}
        raise _Bad(
            node["id"], f"{name} takes one arrow, but {got} lead to it. Bring them together with a Join.", fix
        )


def take_apart(graph: dict) -> list[dict]:
    """The steps of a drawing: {id, kind, settings, from, node}. `node` is the block on the canvas it belongs to.
    Blocks that do not lead to the answer are left out."""
    if isinstance(graph, dict) and graph.get("format", FORMAT) != FORMAT:
        raise _Bad(None, "This network was made by a newer version of Ithax-ML.")
    blocks = graph.get("blocks") or {} if isinstance(graph, dict) else {}
    steps: list[dict] = []

    def walk(part: dict, front: str, entry: str | None, top: str | None, changed: dict, depth: int) -> str:
        """Add the steps of one drawing and return the id of the last one."""
        nodes, sources = _structure(part, inside=top is not None)
        for key in changed:
            if key.partition(".")[0] not in nodes:
                raise _Bad(
                    top, f"There is no block {key.partition('.')[0]} inside {name_of(whole[top], blocks)}."
                )
        made: dict[str, str] = {}
        for key in _in_order(nodes, sources):
            node = nodes[key]
            own = {k.partition(".")[2]: v for k, v in changed.items() if k.partition(".")[0] == key}
            _count_arrows(node, len(sources[key]), blocks)
            reads = [made[s] for s in sources[key]]
            if node["kind"] == "entry":
                made[key] = entry
                continue
            if node["kind"] == "exit":
                made[key] = reads[0]
                continue
            if node["kind"] == "custom":
                inner = blocks.get(node.get("block"))
                if not isinstance(inner, dict):
                    raise _Bad(top or key, f"What is inside {name_of(node, blocks)} is missing.")
                if depth >= MAX_DEPTH:
                    raise _Bad(top or key, f"Blocks can be nested at most {MAX_DEPTH} deep.")
                direct = {k: v for k, v in own.items() if "." not in k}
                deeper = {**(node.get("set") or {}), **{k: v for k, v in own.items() if "." in k}}
                times = settings_of({**node, "settings": {**(node.get("settings") or {}), **direct}})[
                    "repeat"
                ]
                last = reads[0]
                for i in range(times):
                    name = f"{front}{key}" + (f"#{i + 1}" if times > 1 else "")
                    last = walk(inner, f"{name}.", last, top or key, deeper, depth + 1)
                made[key] = last
                continue
            settings = settings_of({**node, "settings": {**(node.get("settings") or {}), **own}})
            step = {
                "id": front + key,
                "kind": node["kind"],
                "settings": settings,
                "from": reads,
                "node": top or key,
            }
            if settings.get("like") == "block":
                if entry is None:
                    raise _Bad(
                        key,
                        "As wide as what comes into the block works only inside a block of your own.",
                        {
                            "do": "set",
                            "node": key,
                            "step": key,
                            "setting": "like",
                            "value": "units",
                            "words": "Use the number of units",
                        },
                    )
                step["block"] = entry
            steps.append(step)
            if len(steps) > MAX_STEPS:
                raise _Bad(top or key, f"The network has more than {MAX_STEPS} steps.")
            made[key] = step["id"]
        return made[key]

    whole = (
        {n["id"]: n for n in graph["nodes"] if isinstance(n, dict) and "id" in n}
        if isinstance(graph, dict) and isinstance(graph.get("nodes"), list)
        else {}
    )
    walk(graph, "", None, None, {}, 0)
    return steps


def with_settings(graph: dict, changes: dict[str, Any]) -> dict:
    """The same drawing with other values for some settings, named `block.setting`, such as `dense_1.units`. In a
    block of one's own the inner block comes in between: `residual_1.dense_1.units`."""
    nodes = {
        n["id"]: {**n, "settings": dict(n.get("settings") or {}), "set": dict(n.get("set") or {})}
        for n in graph["nodes"]
    }
    known = set(tunable(graph))
    for name, value in changes.items():
        if name not in known:
            block = [k for k in sorted(known) if k.startswith(f"{name.partition('.')[0]}.")]
            some = ", ".join((block or sorted(known))[:12])
            raise PipelineError(f"This network has no setting '{name}'. Settings: {some}.")
        key, _, rest = name.partition(".")
        nodes[key]["set" if "." in rest else "settings"][rest] = value
    changed = {**graph, "nodes": [{k: v for k, v in n.items() if k != "set" or v} for n in nodes.values()]}
    with plainly():
        take_apart(changed)
    return changed


def tunable(graph: dict) -> dict[str, dict]:
    """Every setting that can be changed from outside the drawing: its rule, its present value and what to call it."""
    blocks, out = graph.get("blocks") or {}, {}

    def look(nodes: list[dict], front: str, words: str, changed: dict, depth: int) -> None:
        for node in nodes:
            name = f"{words}{name_of(node, blocks)}"
            for key, rule in BLOCKS[node["kind"]]["settings"].items():
                if rule.get("columns"):
                    continue
                at = f"{node['id']}.{key}"
                value = changed.get(at, (node.get("settings") or {}).get(key, rule["standard"]))
                out[front + at] = {
                    **rule,
                    "value": value,
                    "block": name,
                    "setting": key,
                    "node": (front + at).partition(".")[0],
                }
                if (
                    key == "units" and "like" in BLOCKS[node["kind"]]["settings"]
                ):  # else its number says nothing
                    out[front + at]["like"] = changed.get(
                        f"{node['id']}.like", (node.get("settings") or {}).get("like", "units")
                    )
            if node["kind"] == "custom" and node.get("block") in blocks and depth < MAX_DEPTH:
                own = {
                    k[len(node["id"]) + 1 :]: v for k, v in changed.items() if k.startswith(f"{node['id']}.")
                }
                inner = {**(node.get("set") or {}), **{k: v for k, v in own.items() if "." in k}}
                look(blocks[node["block"]]["nodes"], f"{front}{node['id']}.", f"{name}, ", inner, depth + 1)

    look(graph["nodes"], "", "", {}, 0)
    return out


@contextlib.contextmanager
def plainly() -> Iterator[None]:
    """Problems of a drawing as errors that the user can read."""
    try:
        yield
    except _Bad as bad:
        raise PipelineError(str(bad), "network", [bad.problem]) from None


# ---------------------------------------------------------------- sizes


def matrix_inputs(state: list[dict]) -> list[dict]:
    """The columns of the matrix, as the first blocks see them. A label column is one place with a code in it."""
    out, place = [], 0
    for entry in state:
        names = core.prep_names([entry])
        if entry["kind"] == "codes":
            codes = [
                *range(2, len(entry["levels"]) + 2),
                *([0] if entry["other"] else []),
                *([1] if entry["missing"] else []),
            ]
            out.append(
                {
                    "name": entry["name"],
                    "of": [entry["name"]],
                    "label": True,
                    "at": place,
                    "codes": codes,
                    "levels": len(entry["levels"]) + 2,
                }
            )
            place += 1
            continue
        for i, name in enumerate(names):
            one = {"name": name, "of": entry.get("of") or [entry["name"]], "label": False, "at": place}
            if entry["kind"] == "number" and i == 0 and not entry.get("hidden"):  # the column itself
                one |= {"plain": True, "blank": place + 1 if entry.get("flag") else None}
            out.append(one)
            place += 1
    return out


def _chosen(step: dict, inputs: list[dict]) -> list[dict]:
    """The places in the matrix that a first block reads."""
    wanted, kind = step["settings"]["columns"], step["kind"]
    if isinstance(wanted, list):
        found = [i for i in inputs if set(i["of"]) & set(wanted)]
        known = {c for i in inputs for c in i["of"]}
        if lacking := [c for c in wanted if c not in known]:
            raise _Bad(
                step["node"],
                f"This block reads {', '.join(lacking)}, which is not among the inputs of the model.",
            )
    else:
        found = [i for i in inputs if wanted == "all" or i["label"] == (wanted == "labels")]
    if kind == "embedding":
        found = [i for i in found if i["label"]]
    if not found:
        what = {"labels": "columns with labels", "numbers": "columns with numbers"}.get(
            "labels" if kind == "embedding" else str(wanted), "columns"
        )
        fix = {"do": "remove", "node": step["node"], "words": "Remove the block"}
        raise _Bad(
            step["node"], f"There are no {what} among the inputs, so this block has nothing to read.", fix
        )
    return found


def series_in(names: list[str]) -> dict[str, dict[int, str]]:
    """Columns that hold the same thing several times: {"speed_back": {1: "speed_back_1", 2: ...}}."""
    out: dict[str, dict[int, str]] = {}
    for name in names:
        if found := _NUMBERED.fullmatch(name):
            out.setdefault(found[1], {}).setdefault(int(found[2]), name)
    return {stem: dict(sorted(places.items())) for stem, places in out.items() if len(places) > 1}


def _lines(step: dict, inputs: list[dict]) -> dict:
    """Where the readings stand in the matrix: for each moment, the oldest first, one place per series. `blanks` are the
    places that say whether a value was missing."""
    s, plain = step["settings"], {i["name"]: i for i in inputs if i.get("plain")}
    names, part = list(plain), s["part"]
    if isinstance(s["columns"], list):
        _chosen(step, inputs)  # it says which columns are not there
        names = [n for n in names if n in s["columns"]]
    found = series_in(names)
    if part != "all":
        ending = {"past": "_back", "ahead": "_ahead"}[part]
        found = {stem: places for stem, places in found.items() if stem.endswith(ending)}
        if not found:
            words = {"past": "past values", "ahead": "values that are known in advance"}[part]
            raise _Bad(
                step["node"],
                f"There are no {words} in a series among the inputs. This block is for forecasts over whole series.",
            )
    if not found:
        raise _Bad(
            step["node"],
            "This block reads columns that hold the same thing several times, such as speed_back_1 and speed_back_2. "
            'There are none among the inputs. "The last ones" on the page Combine tables makes them from a log.',
        )
    moments = sorted(
        {m for places in found.values() for m in places},
        reverse=part == "past" or (part == "all" and s["latest"] == "first"),
    )
    moments = moments[-s["longest"] :] if s["longest"] else moments
    cell = [[plain.get(places.get(m)) for places in found.values()] for m in moments]
    return {
        "series": list(found),
        "lines": [[one and one["at"] for one in line] for line in cell],
        "blanks": [[one and one["blank"] for one in line] for line in cell],
    }


def reads(spec: dict) -> dict:
    """What the first blocks cannot do without: columns by name, and whether they need any labels or numbers."""
    first = [s for s in take_apart(graph_of(spec)) if s["kind"] in STARTS]
    wanted = [(s["kind"], s["settings"]["columns"]) for s in first]
    return {
        "columns": {c for _, names in wanted if isinstance(names, list) for c in names},
        "labels": any(
            names == "labels" or (kind == "embedding" and names == "all") for kind, names in wanted
        ),
        "numbers": any(names == "numbers" or kind == "readings" for kind, names in wanted),
    }


def usual_size(levels: int) -> int:
    """How many learned numbers a column with this many labels gets when nobody says."""
    return max(1, min(50, round(1.6 * levels**0.56)))


def fixed(step: dict) -> set[str]:
    """The weights of a step that are not learned: measured ones, and those that the user does without. Those stay at
    zero, or one for a scale, so the answers need not know about them."""
    s, out = step["settings"], {"mean", "spread", "edges"}
    if s.get("bias") == "no":
        out |= {"shift", "ask_shift"}
    if s.get("learned") == "no":
        out |= {"scale", "shift"}
    return out


def _bend_of(settings: dict) -> str:
    """The activation that a step has, whether it is a layer with one or a block of its own."""
    return settings.get("activation") or settings.get("kind") or "none"


def _steep(settings: dict, own: dict) -> Any:
    """The one number that some activations need."""
    kind = _bend_of(settings)
    return own["bend"] if kind == "prelu" else settings.get("alpha" if kind == "elu" else "slope", 0.01)


def members_of(steps: list[dict]) -> int:
    """How many networks learn side by side in this drawing."""
    return steps[-1]["settings"].get("members", 1) if steps and steps[-1]["kind"] == "output" else 1


def shape_words(shape: tuple[int, ...]) -> str:
    return f"{shape[0]:,}" if len(shape) == 1 else f"{shape[0]:,} lines of {shape[1]:,}"


def measure(
    steps: list[dict],
    inputs: list[dict],
    outputs: int,
    known: dict[str, tuple[int, ...]] | None = None,
    members: int | None = None,
    ahead: bool = False,
) -> list[dict]:
    """Every step with the size of what comes in and goes out, and the sizes of its weights. `known` holds the
    sizes of sources that are not among these steps. With `ahead` the outputs are the periods of a forecast, one after
    the other."""
    members = members or members_of(steps)
    shapes: dict[str, tuple[int, ...]] = dict(known or {})
    out, total = [], 0
    for step in steps:
        kind, s, node = step["kind"], step["settings"], step["node"]
        got = [shapes[f] for f in step["from"]]
        reads: dict = {}
        weights: dict[str, tuple[int, ...]] = {}
        first = got[0] if got else ()
        if kind == "readings":
            reads = _lines(step, inputs)
            told = sum(
                any(line) for line in zip(*reads["blanks"], strict=True)
            )  # series that can be blank say so
            shape = (len(reads["lines"]), len(reads["series"]) + told)
            if members > 1:
                weights["apart"] = (members, *shape)
        elif kind in ("input", "embedding", "tokens"):
            found = _chosen(step, inputs)
            numbers = [i["at"] for i in found if not i["label"]]
            labels = [{k: i[k] for k in ("name", "at", "codes", "levels")} for i in found if i["label"]]
            reads = {"numbers": numbers, "labels": labels}
            if kind == "input":
                shape = (len(numbers) + sum(len(i["codes"]) for i in labels),)
                if shape[0] == 0:
                    raise _Bad(node, "This block has nothing to read.")
            elif kind == "embedding":
                sizes = [s["size"] or usual_size(len(i["codes"])) for i in labels]
                weights = {
                    f"table{i}": (one["levels"], size)
                    for i, (one, size) in enumerate(zip(labels, sizes, strict=True))
                }
                shape = (sum(sizes),)
            else:
                m, d = len(numbers), s["size"]
                if m:
                    weights = {"shift": (m, d)}
                    weights |= {
                        "straight": {"weights": (m, d)},
                        "waves": {"waves": (m, s["waves"]), "weights": (m, 2 * s["waves"], d)},
                        "ranges": {"edges": (m, s["ranges"] + 1), "weights": (m, s["ranges"], d)},
                    }[s["numbers"]]
                weights |= {f"table{i}": (one["levels"], d) for i, one in enumerate(labels)}
                shape = (m + len(labels), d)
            if members > 1:
                weights["apart"] = (members, *shape)
        elif kind in ("dense", "output"):
            if kind == "output":
                units = 3 if s["loss"] == "range" and outputs == 1 else outputs
            elif s["like"] == "units":
                units = s["units"] or first[-1]
            else:
                wide = shapes[step["block"]][-1] if s["like"] == "block" else first[-1]
                units = max(1, round(wide * s["times"]))
            by_line = kind == "output" and ahead and len(first) == 2 and first[0] == outputs
            units = 1 if by_line else units  # each line answers for its own period
            if kind == "output" and len(first) == 2 and not by_line:
                fix = {"do": "before", "node": node, "kind": "pool", "words": "Add Lines to one"}
                raise _Bad(
                    node, f"The answer needs one row of numbers, but {shape_words(first)} come in.", fix
                )
            each = (members,) if kind == "output" and members > 1 else ()
            weights = {"weights": (*each, first[-1], units), "shift": (*each, units)}
            shape = (outputs,) if by_line else (*first[:-1], units)
        elif kind == "per_step":
            if not ahead:
                raise _Bad(
                    node,
                    f"{BLOCKS[kind]['label']} is for forecasts over whole series. This model gives one answer per row, "
                    "so use Dense instead.",
                )
            if len(first) == 2:
                fix = {"do": "before", "node": node, "kind": "pool", "words": "Add Lines to one"}
                raise _Bad(
                    node, f"This block needs one row of numbers, but {shape_words(first)} come in.", fix
                )
            weights = {"weights": (first[0], outputs * s["size"]), "shift": (outputs * s["size"],)}
            shape = (outputs, s["size"])
        elif kind == "cut":
            whole, length = math.prod(first), s["length"]
            if whole % length:
                near = max(n for n in range(1, length + 1) if whole % n == 0)
                fix = {
                    "do": "set", "node": node, "step": step["id"], "setting": "length", "value": near,
                    "words": f"Use {near}",
                }  # fmt: skip
                raise _Bad(node, f"{whole:,} numbers cannot be cut into lines of {length}.", fix)
            shape = (whole // length, length)
        elif kind == "neighbours":
            if len(first) != 2:
                raise _Bad(
                    node,
                    f"{BLOCKS[kind]['label']} reads lines, but one row of {shape_words(first)} numbers comes in. Start "
                    "with past values or readings over time.",
                )
            shape = first
        elif (
            kind == "join"
            and s["how"] == "take_away"
            and len(first) == 2
            and {len(g) for g in got[1:]} == {1}
        ):
            if any(g != first[1:] for g in got[1:]):
                raise _Bad(
                    node,
                    f"Only a row as long as the lines can be taken away from each. These have "
                    f"{' and '.join(shape_words(g) for g in got)}.",
                )
            shape = first
        elif kind in ("recurrent", "window") and len(first) != 2:
            raise _Bad(
                node,
                f"{BLOCKS[kind]['label']} reads lines, but one row of {shape_words(first)} numbers comes in. Start with "
                "Readings over time.",
            )
        elif kind == "recurrent":
            size, both, wide = s["units"], 2 if s["direction"] == "both" else 1, first[1]
            gates = 3 if s["memory"] == "gru" else 4
            for i in range(s["layers"] * both):
                weights |= {
                    f"{i}_weights": (wide, gates * size),
                    f"{i}_keep": (size, gates * size),
                    f"{i}_shift": (gates * size,),
                }
                wide = both * size if (i + 1) % both == 0 else wide
            shape = (first[0], both * size) if s["gives"] == "every" else (both * size,)
        elif kind == "window":
            weights = {"weights": (s["window"] * first[1], s["units"]), "shift": (s["units"],)}
            shape = (first[0], s["units"])
        elif kind == "attention":
            if len(first) != 2:
                raise _Bad(
                    node,
                    f"Attention compares lines, but one row of {shape_words(first)} numbers comes in. Start with One line per column.",
                )
            d, heads = first[1], s["heads"]
            if d % heads:
                near = max(h for h in range(1, heads + 1) if d % h == 0)
                fix = {
                    "do": "set",
                    "node": node,
                    "step": step["id"],
                    "setting": "heads",
                    "value": near,
                    "words": f"Use {near}",
                }
                raise _Bad(node, f"The size of a line, {d}, must be a multiple of the heads, {heads}.", fix)
            weights = {"ask": (d, 3 * d), "ask_shift": (3 * d,), "weights": (d, d), "shift": (d,)}
            weights |= {"order": first} if s["order"] == "learned" else {}
            shape = first
        elif kind == "normalize":
            weights = {"scale": (first[-1],), "shift": (first[-1],)}
            if s["over"] == "rms":  # it moves nothing, so it has nothing to shift back
                del weights["shift"]
            weights |= {"mean": (first[-1],), "spread": (first[-1],)} if s["over"] == "batch" else {}
            shape = first
        elif kind == "join":
            if s["how"] == "likeness" and len(got) != 2:
                raise _Bad(node, f"Only two paths can be compared, and {len(got)} come in.")
            if len({len(g) for g in got}) > 1 or (len(first) == 2 and len({g[0] for g in got}) > 1):
                raise _Bad(
                    node, f"These paths do not fit together: {' and '.join(shape_words(g) for g in got)}."
                )
            if s["how"] == "beside":
                shape = (*first[:-1], sum(g[-1] for g in got))
            else:
                if len(set(got)) > 1:
                    fix = {
                        "do": "set",
                        "node": node,
                        "step": step["id"],
                        "setting": "how",
                        "value": "beside",
                        "words": "Put them side by side",
                    }
                    word = {"add": "added up", "multiply": "multiplied", "likeness": "compared"}.get(
                        s["how"], "taken away from each other"
                    )
                    raise _Bad(
                        node,
                        f"Only paths of the same size can be {word}. These have {' and '.join(shape_words(g) for g in got)}.",
                        fix,
                    )
                shape = first
            if s["how"] == "likeness":
                shape = (*first[:-1], 1)
        elif kind == "factor":
            weights, shape = {"scale": (first[-1],)}, first
        elif kind == "dropout" and s["hides"] == "lines" and len(first) != 2:
            raise _Bad(
                node,
                f"There are no whole lines to hide, because one row of {shape_words(first)} numbers comes in.",
                {
                    "do": "set",
                    "node": node,
                    "step": step["id"],
                    "setting": "hides",
                    "value": "numbers",
                    "words": "Hide single numbers",
                },
            )
        elif kind == "pool":
            if len(first) != 2:
                fix = {"do": "remove", "node": node, "words": "Remove the block"}
                raise _Bad(
                    node, "One row of numbers comes in already, so there are no lines to bring together.", fix
                )
            shape = (first[0] * first[1],) if s["how"] == "all" else (first[1],)
        else:  # activation, dropout
            shape = first
        if _bend_of(s) == "prelu":
            weights["bend"] = (1,)
        shapes[step["id"]] = shape
        count = sum(math.prod(w) for name, w in weights.items() if name not in fixed(step))
        total += count
        if total > MAX_WEIGHTS:
            raise _Bad(node, f"The network has more than {MAX_WEIGHTS:,} weights. Make its layers smaller.")
        out.append(
            {
                **step,
                "in": [list(g) for g in got],
                "out": list(shape),
                "weights": weights,
                "count": count,
                **({"reads": reads} if reads else {}),
            }
        )
    return out


def inspect(
    graph: dict,
    inputs: list[dict],
    outputs: int = 1,
    rows: int | None = None,
    task: str | None = None,
    ahead: bool = False,
) -> dict:
    """What there is to say about a drawing before it is trained: {steps, problems, weights}. An error among the
    problems means that it cannot be trained as it is."""
    try:
        steps = take_apart(graph)
        measured = measure(steps, inputs, outputs, ahead=ahead)
        if task:
            _suits(steps[-1], task)
    except _Bad as bad:
        return {"ready": False, "steps": [], "weights": 0, "problems": [bad.problem]}
    total = sum(s["count"] for s in measured)
    return {
        "ready": True,
        "steps": measured,
        "weights": total,
        "problems": _advice(graph, measured, total, rows),
    }


def inspect_block(block: dict, blocks: dict, entry: tuple[int, ...] = (64,)) -> dict:
    """The same for the drawing of one block, when it is given something of the size `entry`."""
    try:
        tail = {"id": "answer", "kind": "output"}
        around = {
            "nodes": [
                {"id": "start", "kind": "input"},
                {"id": "own", "kind": "custom", "block": "this"},
                tail,
            ],
            "edges": [["start", "own"], ["own", "answer"]],
            "blocks": {**blocks, "this": block},
        }
        steps = [
            {
                **s,
                "id": s["id"].removeprefix("own."),
                "from": ["entry" if f == "start" else f.removeprefix("own.") for f in s["from"]],
                **(
                    {"block": s["block"].removeprefix("own.").replace("start", "entry")}
                    if "block" in s
                    else {}
                ),
            }
            for s in take_apart(around)
            if s["id"] not in ("start", "answer")
        ]
        steps = [{**s, "node": s["id"].partition(".")[0].partition("#")[0]} for s in steps]
        measured = measure(steps, [], 1, {"entry": entry})
    except _Bad as bad:
        return {"ready": False, "steps": [], "weights": 0, "problems": [bad.problem]}
    return {"ready": True, "steps": measured, "weights": sum(s["count"] for s in measured), "problems": []}


def _advice(graph: dict, steps: list[dict], total: int, rows: int | None) -> list[dict]:
    """What would be unwise, though it works."""
    found = []

    def say(node: str | None, text: str, fix: dict | None = None) -> None:
        found.append({"node": node, "level": "warn", "text": text, **({"fix": fix} if fix else {})})

    by_id, used = {s["id"]: s for s in steps}, {s["node"] for s in steps}
    for node in graph["nodes"]:
        if node["id"] not in used and node["kind"] != "custom":
            name = name_of(node, graph.get("blocks"))
            say(
                node["id"],
                f"{name} does not lead to the answer, so it is left out.",
                {"do": "remove", "node": node["id"], "words": "Remove it"},
            )
    for step in steps:
        before = [by_id[f] for f in step["from"] if f in by_id]
        if step["kind"] == "output" and before and before[0]["kind"] == "dropout":
            say(
                before[0]["node"],
                "Dropout right before the answer makes it jump around while learning. Put it before the last layer.",
            )
        straight = [b for b in before if b["kind"] == "dense" and b["settings"]["activation"] == "none"]
        if step["kind"] == "dense" and straight and step["settings"]["activation"] == "none":
            say(
                step["node"],
                "Two straight layers in a row can do no more than one. Give the first an activation.",
            )
        if step["kind"] == "attention" and before and before[0]["out"][0] > MANY_LINES:
            wide = before[0]["out"][0]
            if not any("compares" in p["text"] for p in found):
                say(
                    step["node"],
                    f"Attention compares {wide} lines with each other, which takes long. Choose fewer columns, or let "
                    "One line per column read only the most important ones.",
                )
    calms = any(s["kind"] == "dropout" and s["settings"]["rate"] > 0 for s in steps)
    if rows and total > 10 * rows:
        more = "" if calms else ", or add Dropout"
        say(
            None,
            f"{total:,} weights learn from {rows:,} rows. A network this large can learn the rows by heart. Make the layers smaller{more}.",
        )
    return found


# ---------------------------------------------------------------- learning


def installed() -> str | None:
    """None when PyTorch is there, otherwise what to do."""
    import importlib.util

    if importlib.util.find_spec("torch"):
        return None
    return f"This needs PyTorch, which is not installed. {_how_to_install()}"


def _how_to_install(again: bool = False) -> str:
    return core.how_to_install("torch", "networks", again)


def probe_card() -> str | None:
    """None when PyTorch can calculate on an NVIDIA card, otherwise the reason it can't."""
    if why := installed():
        return why
    import torch

    if not torch.backends.cuda.is_built():
        return f"This PyTorch was installed without support for graphics cards. {_how_to_install(again=True)}"
    try:
        if not torch.cuda.is_available():
            return "No usable NVIDIA GPU was found."
        (torch.ones(8, 8, device="cuda") @ torch.ones(8, 8, device="cuda")).sum().item()
    except (RuntimeError, AssertionError) as error:
        return f"A test on the GPU failed: {str(error).splitlines()[0][:200]}"
    return None


def _device(wanted: str, work: float) -> tuple[str, str | None]:
    if wanted == "cpu":
        return "cpu", None
    if wanted == "auto" and work < CARD_WORK:
        return "cpu", "For a network and table of this size, the CPU is about as fast."
    reason = probe_card()
    if reason and wanted == "cuda":
        raise PipelineError(f"GPU training was required but is not possible. {reason}", "gpu_unavailable")
    return ("cpu", reason) if reason else ("cuda", None)


# Who wants to know how the learning goes: called with "learning" or "again", the round, the most rounds and the error.
WATCHER: ContextVar[Callable[[str, int, int, float], None] | None] = ContextVar("watcher", default=None)


@contextlib.contextmanager
def watched_by(watcher: Callable[[str, int, int, float], None] | None) -> Iterator[None]:
    token = WATCHER.set(watcher)
    try:
        yield
    finally:
        WATCHER.reset(token)


def graph_of(spec: dict) -> dict:
    """The drawing a run was trained with, with the settings of this trial."""
    params, drawn = spec["params"], spec["networks"]
    return with_settings(drawn[params["network"]], {k: v for k, v in params.items() if "." in k})


def _suits(answer: dict, task: str) -> None:
    """Refuse a loss that is for another kind of target."""
    loss = answer["settings"]["loss"]
    if loss == "auto" or loss in LOSSES[task]:
        return
    holds, other = ("classes", "numbers") if task == "classification" else ("numbers", "classes")
    raise _Bad(
        answer["node"],
        f"The loss {loss} is for {other}, and this target holds {holds}. Use auto, or one of: {', '.join(LOSSES[task])}.",
        {
            "do": "set",
            "node": answer["node"],
            "key": "loss",
            "value": "auto",
            "words": "Use the one that suits the target",
        },
    )


def loss_of(spec: dict) -> dict:
    """What a network learns to get right: {loss, level, extreme_from, focus}, with only what counts for this loss.

    It is in the Answer block. The goal of a run (`objective`) stands above it, unless that is "drawn"."""
    params, task = spec["params"], spec["task"]
    task = "regression" if task in ("forecasting", "steps") else task
    if task == "itself":
        return {"loss": "squared"}
    if params.get("objective", "drawn") != "drawn":
        said = {
            "loss": params["objective"],
            "level": params["quantile"],
            "extreme_from": params.get("extreme_from", 1.0),
        }
    else:
        with plainly():
            answer = take_apart(graph_of(spec))[-1]
            _suits(answer, task)
        said = answer["settings"]
    loss = LOSSES[task][0] if said["loss"] == "auto" else said["loss"]
    own = {k: float(said[k]) for k, rule in _LOSS.items() if loss in rule.get("when", {}).get("loss", ())}
    return {"loss": loss, **own}


def fit(
    spec: dict,
    x: np.ndarray,
    y: np.ndarray,
    state: list[dict],
    classes: int = 1,
    inner: Any = None,
    weight: np.ndarray | None = None,
    own: np.ndarray | None = None,
    odds: tuple[np.ndarray, int] | None = None,
) -> dict:
    """Train a drawn network and return it as plain data.

    It first learns with some training rows left out, which follow the split, and watches the error on those. The
    round with the lowest error counts. With few rows the network then learns again from all of them, for as many
    rounds; with many it stays as it was in the best round. `own` and `odds` are as in `portable.fit_model`.

    With the task "steps", `y` has one column for each period of a forecast. Values that are not known are NaN and do not
    count."""
    if why := installed():
        raise PipelineError(why, "missing_package")
    import torch

    params, classify, on_round = spec["params"], spec["task"] == "classification", WATCHER.get()
    ahead = spec["task"] == "steps"
    outputs = y.shape[1] if ahead else max(1, classes) if classify else 1
    with plainly():
        steps = measure(take_apart(graph_of(spec)), matrix_inputs(state), outputs, ahead=ahead)
    aim = loss_of(spec)
    if (
        aim["loss"] != "range" and steps[-1]["settings"]["loss"] == "range"
    ):  # the goal of the run stands above it
        with plainly():
            drawn = take_apart(graph_of(spec))
            drawn[-1]["settings"]["loss"] = aim["loss"]
            steps = measure(drawn, matrix_inputs(state), outputs, ahead=ahead)
    if ahead and aim["loss"] not in STEP_LOSSES:
        raise PipelineError(
            f"The loss {aim['loss']} does not work for whole series, because their values are moved to an average of 0. "
            f"Use one of: {', '.join(STEP_LOSSES)}."
        )
    if not classify:
        core._check_goal(aim["loss"], y)
    total = sum(s["count"] for s in steps)
    batch = int(params["batch_size"]) or max(32, min(1024, len(y) // 50))
    device, reason = _device(str(params["device"]), total * min(batch, len(y)) * members_of(steps))
    before = torch.get_num_threads()
    torch.set_num_threads(1)  # folds run side by side, and their number would change the last digits
    try:
        try:
            weights, curve = _learn(
                torch, spec, steps, x, y, classes, inner, weight, batch, device, on_round, own, odds
            )
        except torch.cuda.OutOfMemoryError as error:
            if params["device"] == "cuda":
                raise PipelineError(
                    "The graphics card has too little memory. Use a smaller batch_size.", "gpu_memory"
                ) from error
            device, reason = "cpu", "The graphics card has too little memory."
            weights, curve = _learn(
                torch, spec, steps, x, y, classes, inner, weight, batch, device, on_round, own, odds
            )
    finally:
        torch.set_num_threads(before)
    notes = (
        [f"Trained on the CPU instead of the GPU. {reason}"] if reason and params["device"] == "cuda" else []
    )
    if aim["loss"] == "focal":
        notes.append(
            "Focal loss lets rows count less that the network already gets right, so its chances lie closer to the "
            "middle than real shares. Use them to rank and to decide, not as probabilities."
        )
    if steps[-1]["settings"].get("smoothing") and aim["loss"] == "cross_entropy":
        notes.append(
            "It learned classes that are a little less sure than yes and no (smoothing). Its chances lie closer to the "
            "middle, and the order of the rows can suffer. Compare it with a run without."
        )
    kept = [
        {k: s[k] for k in ("id", "kind", "settings", "from", "node", "out", "reads", "block") if k in s}
        for s in steps
    ]
    for step, own in zip(kept, weights, strict=True):
        if step["kind"] in ("input", "embedding", "tokens"):
            step["reads"] = {**step["reads"], "labels": _average_labels(step, own, x)}
        step["weights"] = {name: _pack(value) for name, value in own.items()}
    model = {
        "kind": "graph",
        "link": "steps" if ahead else _link(classes, classify, aim["loss"]),
        "loss": aim,
        "width": x.shape[1],
        "steps": kept,
        "count": total,
        "learning": curve,
        "device": {
            "requested": params["device"],
            "actual": device,
            "reason": reason,
            "name": torch.cuda.get_device_name(0) if device == "cuda" else None,
        },
        "notes": notes,
    }
    return {**model, "inside": _inside(model, x, matrix_inputs(state), spec["seed"])}


def squeezed(middle: int, layers: list[int], series: bool = False) -> dict:
    """The ready-made network that rebuilds a row: smaller and smaller layers, the narrow middle, and back out again.
    With `series`, a memory reads the readings over time beside the other columns."""
    nodes: list[dict] = [{"id": "row", "kind": "input"}]
    edges = []
    if series:
        nodes += [
            {"id": "readings", "kind": "readings"},
            {"id": "memory", "kind": "recurrent", "settings": {"units": layers[0]}},
            {"id": "beside", "kind": "join", "settings": {"how": "beside"}},
        ]
        edges += [["readings", "memory"], ["memory", "beside"], ["row", "beside"]]
    behind = nodes[-1]["id"]
    sizes = [*(("in", n, "relu") for n in layers), ("middle", middle, "none")]
    sizes += [("out", n, "relu") for n in reversed(layers)]
    for i, (part, units, bend) in enumerate(sizes):
        key = "middle" if part == "middle" else f"{part}_{i + 1}"
        nodes.append({"id": key, "kind": "dense", "settings": {"units": units, "activation": bend}})
        edges.append([behind, key])
        behind = key
    nodes.append({"id": "output", "kind": "output"})
    return {"nodes": nodes, "edges": [*edges, [behind, "output"]]}


def narrowest(graph: dict, state: list[dict]) -> int | None:
    """How many numbers get through the narrowest place that every path to the answer passes."""
    inputs = matrix_inputs(state)
    with plainly():
        steps = measure(take_apart(graph), inputs, len(inputs))
    sizes = []
    for step in steps[:-1]:
        reached: set[str] = set()  # from a start block without going through this one
        for other in steps:
            if other["id"] != step["id"] and (not other["from"] or reached & set(other["from"])):
                reached.add(other["id"])
        if steps[-1]["id"] not in reached:
            sizes.append(math.prod(step["out"]))
    return min(sizes, default=None)


def rebuild(spec: dict, x: np.ndarray, state: list[dict], graph: dict) -> dict:
    """Train a network that gives each row back, from prepared rows. No target is involved.

    One row in five is left out to say when to stop. Its answers have one number for each prepared column."""
    if why := installed():
        raise PipelineError(why, "missing_package")
    import torch

    params = {
        "optimizer": "adamw",
        "gradient_limit": 1.0,
        "schedule": "careful",
        "refit": "no",
        **spec["params"],
    }
    own = {"task": "itself", "seed": spec["seed"], "params": params}
    x = np.ascontiguousarray(x, dtype=np.float32)
    left = np.random.default_rng(spec["seed"]).permutation(len(x)) % 5 == 0
    with plainly():
        steps = measure(take_apart(graph), matrix_inputs(state), x.shape[1])
    batch = int(params["batch_size"]) or max(32, min(1024, len(x) // 50))
    before = torch.get_num_threads()
    torch.set_num_threads(max(1, int(spec["threads"] or 1)))
    try:
        weights, curve = _learn(
            torch, own, steps, x, x, 1, lambda _: [(~left, left)], None, batch, "cpu", WATCHER.get()
        )
    finally:
        torch.set_num_threads(before)
    kept = [
        {k: s[k] for k in ("id", "kind", "settings", "from", "node", "out", "reads", "block") if k in s}
        for s in steps
    ]
    for step, values in zip(kept, weights, strict=True):
        step["weights"] = {name: _pack(value) for name, value in values.items()}
    return {
        "kind": "graph",
        "link": "itself",
        "width": x.shape[1],
        "steps": kept,
        "count": sum(s["count"] for s in steps),
        "learning": curve,
    }


def front(model: dict, last: str) -> list[dict]:
    """The dense layers of a ready-made network up to the one called `last`, as plain numbers."""
    out = []
    for step, own in zip(model["steps"], _weights(model), strict=True):
        if step["kind"] == "dense":
            out.append({name: own[name].tolist() for name in ("weights", "shift")})
        if step["id"] == last:
            break
    return out


def _average_labels(step: dict, own: dict, x: np.ndarray) -> list[dict]:
    """A new label, and a blank where there was none, had no row to learn from. In place of its random start it gets
    the average of what the network learned for the other labels, each counted as often as it occurs."""
    out = []
    for i, one in enumerate(step["reads"]["labels"]):
        found = np.bincount(x[:, one["at"]].astype(np.int64), minlength=one["levels"])[one["codes"]]
        share = found / max(1, found.sum())
        if f"table{i}" in own:
            table = own[f"table{i}"].copy()
            for code in {0, 1} - set(one["codes"]):
                table[code] = share @ table[one["codes"]]
            own[f"table{i}"] = table
        else:
            one = {**one, "shares": share.tolist()}
        out.append(one)
    return out


_GAINS = {"relu": 2.0, "gelu": 2.0, "silu": 2.0, "leaky_relu": 2.0, "mish": 2.0, "elu": 1.5, "prelu": 1.9}


def _bends(steps: list[dict]) -> dict[str, str]:
    """The activation that the numbers of each layer meet first: its own, or that of a block of its own right behind
    it. Two drawings that mean the same then begin with the same weights."""
    behind: dict[str, list[dict]] = {}
    for step in steps:
        for source in step["from"]:
            behind.setdefault(source, []).append(step)
    out = {}
    for step in steps:
        kind, key = step["settings"].get("activation", "none"), step["id"]
        while kind == "none" and len(after := behind.get(key, [])) == 1:
            if after[0]["kind"] == "activation":
                kind = after[0]["settings"]["kind"]
            elif after[0]["kind"] != "dropout":
                break
            key = after[0]["id"]
        out[step["id"]] = kind
    return out


def _start_weights(torch: Any, steps: list[dict], seed: int) -> list[dict]:
    """First values. How large they are follows from the activation behind them, so that signals keep their size."""
    dice = torch.Generator().manual_seed(seed % 2**63)
    bends, out = _bends(steps), []
    for step in steps:
        own, still, start = {}, fixed(step), step["settings"].get("start", "auto")
        for name, shape in step["weights"].items():
            if name in ("scale", "spread"):
                value = torch.ones(shape)
            elif name == "bend":
                value = torch.full(shape, FIRST_SLOPE)
            elif name == "apart":  # one draw for each line; signs keep plain columns on their scale
                over = step["kind"] == "readings"  # one draw for each series, the same at every moment
                each = (shape[0], 1, shape[2]) if over else shape[:-1] if len(shape) == 3 else shape
                value = torch.randn(each, generator=dice)
                value = value if over or len(shape) < 3 else value[..., None]
                value = value.expand(shape).clone()
                if step["kind"] in ("input", "readings"):
                    value = torch.where(value < 0, -1.0, 1.0)
            elif name in still or name == "order" or (name.endswith("shift") and step["kind"] != "tokens"):
                value = torch.zeros(shape)
                if name.endswith("_shift") and step["settings"].get("memory") == "lstm":
                    size = step["settings"]["units"]
                    value[size : 2 * size] = 1.0  # it begins by not forgetting
            elif name.endswith("_keep") and start == "auto":  # so that what is remembered keeps its size
                size = shape[0]
                parts = [torch.empty(size, size) for _ in range(shape[1] // size)]
                value = torch.cat([torch.nn.init.orthogonal_(p, generator=dice) for p in parts], dim=1)
            elif start != "auto":
                spread = {"he": 2 / shape[-2], "glorot": 2 / sum(shape[-2:])}[start]
                value = torch.randn(shape, generator=dice) * math.sqrt(spread)
            else:
                gain = (
                    _GAINS.get(bends[step["id"]], 1.0)
                    if step["kind"] in ("dense", "window", "per_step")
                    else 1.0
                )
                small = 0.1 if step["kind"] == "output" else 1.0
                layer = BLOCKS[step["kind"]]["group"] == "layer" or step["kind"] == "output"
                wide = shape[-2] if layer else shape[-1]
                spread = small * math.sqrt(gain / wide)
                if name == "waves":
                    spread = step["settings"]["frequency"]
                elif name == "weights" and "edges" in step["weights"]:  # about half of the ranges are full
                    spread *= math.sqrt(2 / shape[1])
                value = torch.randn(shape, generator=dice) * spread
                if name.startswith("table"):  # a label that was never there stays at zero
                    label = step["reads"]["labels"][int(name[5:])]
                    never = [c for c in range(label["levels"]) if c not in label["codes"]]
                    value[never] = 0
            own[name] = value
        out.append(own)
    return out


def _bend(torch: Any, x: Any, kind: str, slope: float = 0.01) -> Any:
    f = torch.nn.functional
    ways = {
        "relu": f.relu,
        "gelu": lambda v: f.gelu(v, approximate="tanh"),
        "silu": f.silu,
        "selu": f.selu,
        "leaky_relu": lambda v: f.leaky_relu(v, slope),
        "elu": lambda v: f.elu(v, slope),
        "mish": f.mish,
        "softplus": f.softplus,
        "prelu": lambda v: torch.where(v > 0, v, slope * v),
        "softmax": lambda v: torch.softmax(v, -1),
        "tanh": torch.tanh,
        "sigmoid": torch.sigmoid,
        "none": lambda v: v,
    }
    return ways[kind](x)


def _edges(values: np.ndarray, count: int) -> np.ndarray:
    """Cuts each column into ranges with about as many rows in each. A value that many rows share can take several
    cuts: they become one, and the last one is repeated, so that every column has as many."""
    out = np.empty((values.shape[1], count + 1), dtype=np.float32)
    for i, column in enumerate(values.T):
        cuts = np.unique(np.quantile(column, np.linspace(0, 1, count + 1)).astype(np.float32))
        out[i] = np.pad(cuts, (0, count + 1 - len(cuts)), mode="edge")
    return out


def _open_ends(real: Any) -> tuple[np.ndarray, np.ndarray]:
    """Which ranges are the first and the last of their column. They go on without end, so that values beyond those
    of the training still count."""
    real = np.asarray(real.cpu() if hasattr(real, "cpu") else real)
    lowest, highest = np.zeros_like(real), real.copy()
    lowest[:, 0] = True
    highest[:, :-1] &= ~real[:, 1:]
    return lowest, highest


def _forward(
    torch: Any, steps: list[dict], weights: list[dict], x: Any, learning: bool, dice: Any = None
) -> Any:
    """What the network says about these rows, before the link. With several members, the rows come once for each of
    them, one after the other: row 1 for all members, then row 2."""
    f, made, there = torch.nn.functional, {}, {}  # there: which lines of a step hold something
    for step, w in zip(steps, weights, strict=True):
        kind, s, got = step["kind"], step["settings"], [made[i] for i in step["from"]]
        v = got[0] if got else None
        full = _full(there, step)
        if kind == "readings":
            v, full = _moments(torch, step["reads"], x)
            if "apart" in w:
                v = (v.reshape(-1, *w["apart"].shape) * w["apart"]).flatten(0, 1)
        elif kind == "recurrent":
            v = _remember(torch, s, w, v, full, learning, dice)
        elif kind == "window":
            at, inside = _neighbours(s, v.shape[1])
            v = v if full is None else v * full[:, :, None]
            near = v[:, torch.as_tensor(at, device=v.device)]
            near = near * torch.as_tensor(inside, dtype=v.dtype, device=v.device)[:, :, None]
            v = _bend(torch, near.flatten(2) @ w["weights"] + w["shift"], s["activation"], _steep(s, w))
        elif kind in ("input", "embedding", "tokens"):
            numbers, labels = x[:, step["reads"]["numbers"]], step["reads"]["labels"]
            codes = [x[:, one["at"]].long() for one in labels]
            if kind == "input":
                hot = [
                    (x[:, one["at"], None] == torch.tensor(one["codes"], device=x.device)).to(x.dtype)
                    for one in labels
                ]
                v = torch.cat([numbers, *hot], dim=1)
            elif kind == "embedding":
                v = torch.cat([w[f"table{i}"][code] for i, code in enumerate(codes)], dim=1)
            else:
                lines = []
                if numbers.shape[1]:
                    if "waves" in w:
                        turns = 2 * math.pi * numbers[:, :, None] * w["waves"]
                        wave = torch.cat([torch.sin(turns), torch.cos(turns)], dim=2)
                        lines.append((wave[:, :, None, :] @ w["weights"])[:, :, 0] + w["shift"])
                    elif "edges" in w:
                        low, wide = w["edges"][:, :-1], w["edges"].diff(dim=1)
                        real = wide > 0  # equal edges stand at the end, and hold no range
                        part = (numbers[:, :, None] - low) / torch.where(real, wide, 1.0) * real
                        lowest, highest = _open_ends(real)
                        part = torch.where(torch.as_tensor(lowest, device=x.device), part, part.clamp(min=0))
                        part = torch.where(torch.as_tensor(highest, device=x.device), part, part.clamp(max=1))
                        lines.append((part[:, :, None, :] @ w["weights"])[:, :, 0] + w["shift"])
                    else:
                        lines.append(numbers[:, :, None] * w["weights"] + w["shift"])
                lines += [w[f"table{i}"][code][:, None] for i, code in enumerate(codes)]
                v = torch.cat(lines, dim=1)
            if "apart" in w:
                v = (v.reshape(-1, *w["apart"].shape) * w["apart"]).flatten(0, 1)
        elif kind == "per_step":
            v = _bend(torch, v @ w["weights"] + w["shift"], s["activation"], _steep(s, w))
            v = v.reshape(len(v), -1, s["size"])
        elif kind == "cut":
            v = v if full is None else v * full[:, :, None]
            v, full = v.reshape(len(v), -1, s["length"]), None
        elif kind == "neighbours":
            at = torch.as_tensor(_around(s, v.shape[1]), device=v.device)
            if full is None:
                v = v[:, at].mean(2)
            else:
                near = full[:, at, None]
                v = (v[:, at] * near).sum(2) / near.sum(2).clamp(min=1)
        elif kind == "output" and v.dim() == 3:  # a line for each period
            if w["weights"].dim() == 3:
                v = v.reshape(-1, len(w["weights"]), *v.shape[1:])
                v = (v @ w["weights"] + w["shift"][:, None]).flatten(0, 1)
            else:
                v = v @ w["weights"] + w["shift"]
            v = v[:, :, 0]
        elif kind == "output" and w["weights"].dim() == 3:
            v = v.reshape(-1, *w["weights"].shape[:2])
            v = (torch.einsum("nmd,mdo->nmo", v, w["weights"]) + w["shift"]).flatten(0, 1)
        elif kind in ("dense", "output"):
            v = _bend(torch, v @ w["weights"] + w["shift"], s.get("activation", "none"), _steep(s, w))
        elif kind == "activation":
            v = _bend(torch, v, s["kind"], _steep(s, w))
        elif kind == "dropout":
            if learning and s["rate"]:
                each = v.shape if s["hides"] == "numbers" else (*v.shape[:2], 1)
                keep = torch.rand(each, generator=dice, device=v.device) >= s["rate"]
                v = v * keep / (1 - s["rate"])
        elif kind == "normalize":
            if s["over"] == "rms":
                mean, spread = 0.0, (v * v).mean(-1, keepdim=True)
            elif s["over"] == "layer":
                mean, spread = v.mean(-1, keepdim=True), v.var(-1, keepdim=True, unbiased=False)
            elif learning:
                over = tuple(range(v.dim() - 1))
                mean, spread = v.mean(over), v.var(over, unbiased=False)
                n = math.prod(v.shape[:-1])
                with torch.no_grad():  # as PyTorch does it: what is kept for later is the spread of a sample
                    w["mean"].lerp_(mean, s["momentum"])
                    w["spread"].lerp_(spread * n / max(1, n - 1), s["momentum"])
            else:
                mean, spread = w["mean"], w["spread"]
            v = (v - mean) / torch.sqrt(spread + s["epsilon"]) * w["scale"] + w.get("shift", 0.0)
        elif kind == "attention":
            n, t, d = v.shape
            if s["order"] != "none":
                v = v + (w["order"] if "order" in w else torch.as_tensor(_waves(t, d)).to(v))
            hidden = None if full is None else (~full).to(v.dtype)[:, None, None, :] * FAR
            asked = (
                (v @ w["ask"] + w["ask_shift"])
                .reshape(n, t, 3, s["heads"], d // s["heads"])
                .permute(2, 0, 3, 1, 4)
            )
            if learning and s["dropout"]:  # by hand, because PyTorch's own takes no dice
                near = asked[0] @ asked[1].transpose(-1, -2) / math.sqrt(d // s["heads"])
                near = torch.softmax(near if hidden is None else near + hidden, -1)
                keep = torch.rand(near.shape, generator=dice, device=v.device) >= s["dropout"]
                seen = (near * keep / (1 - s["dropout"])) @ asked[2]
            else:
                seen = f.scaled_dot_product_attention(asked[0], asked[1], asked[2], attn_mask=hidden)
            v = seen.transpose(1, 2).reshape(n, t, d) @ w["weights"] + w["shift"]
        elif kind == "factor":
            v = v * w["scale"]
        elif kind == "join":
            if s["how"] == "beside":
                v = torch.cat(got, dim=-1)
            elif s["how"] == "likeness":
                v = f.cosine_similarity(got[0], got[1], dim=-1)[..., None]
            else:
                for other in got[1:]:
                    v = _combined(s["how"], v, other)
        elif kind == "pool" and full is not None:
            held, some = full[:, :, None], full.any(1, keepdim=True)
            if s["how"] == "average":
                v = (v * held).sum(1) / full.sum(1, keepdim=True).clamp(min=1)
            elif s["how"] == "largest":
                v = torch.where(held, v, FAR).amax(1) * some
            elif s["how"] == "last":
                v = v[torch.arange(len(v), device=v.device), _last(full)] * some
            else:
                v = (v * held).flatten(1)
        elif kind == "pool":
            if s["how"] in ("average", "largest"):
                v = v.mean(1) if s["how"] == "average" else v.amax(1)
            else:
                v = v[:, -1] if s["how"] == "last" else v.flatten(1)
        made[step["id"]] = v
        if full is not None and v.dim() == 3:
            there[step["id"]] = full
    return v


def _combined(how: str, v: Any, other: Any) -> Any:
    if how == "take_away":
        return v - (other[:, None] if other.ndim < v.ndim else other)
    return v + other if how == "add" else v * other


def _around(s: dict, lines: int) -> np.ndarray:
    """For each line, the places of the lines around it. Beyond an end, the last line there counts again."""
    at = np.arange(lines)[:, None] + np.arange(s["window"]) - (s["window"] - 1) // 2
    return np.clip(at, 0, lines - 1)


def _full(there: dict, step: dict) -> Any:
    """Which lines that come in hold something. None: all of them do."""
    found = [there.get(f) for f in step["from"]]
    if not found or any(one is None for one in found):
        return None
    out = found[0]
    for other in found[1:]:
        out = out | other
    return out


def _last(full: Any) -> Any:
    """The place of the last line that holds something."""
    count = full.shape[1]
    return count - 1 - full.flip(1).long().argmax(1)


def _spots(reads: dict, width: int) -> tuple[np.ndarray, np.ndarray]:
    """Where each value and its blank stand, if a column of zeros and one of ones follow the matrix. A moment without a
    column for a series is blank."""
    places = [[width if at is None else at for at in line] for line in reads["lines"]]
    blanks = [
        [width + 1 if at is None else width if flag is None else flag for at, flag in zip(*both, strict=True)]
        for both in zip(reads["lines"], reads["blanks"], strict=True)
    ]
    return np.array(places), np.array(blanks)


def _moments(torch: Any, reads: dict, x: Any) -> tuple[Any, Any]:
    """The readings as (rows, moments, series), and which moments hold any. A blank is 0, the usual value of a scaled
    column, and series that can be blank say so in a number of their own."""
    places, blanks = (torch.as_tensor(at, device=x.device) for at in _spots(reads, x.shape[1]))
    wide = torch.cat([x, x.new_zeros(len(x), 1), x.new_ones(len(x), 1)], 1)
    blank = wide[:, blanks]
    return torch.cat([wide[:, places] * (1 - blank), blank[:, :, _told(reads)]], 2), blank.amin(2) < 0.5


def _told(reads: dict) -> list[int]:
    """The series that say when they are blank."""
    return [i for i, flags in enumerate(zip(*reads["blanks"], strict=True)) if any(flags)]


def _neighbours(s: dict, lines: int) -> tuple[np.ndarray, np.ndarray]:
    """For each line, the places of the lines in its window, and which of those exist."""
    back = (s["window"] - 1) * s["gaps"]
    begin = -back if s["sees"] == "earlier" else -((s["window"] - 1) // 2) * s["gaps"]
    at = np.arange(lines)[:, None] + begin + np.arange(s["window"]) * s["gaps"]
    inside = (at >= 0) & (at < lines)
    return np.where(inside, at, 0), inside


def _waves(lines: int, size: int) -> np.ndarray:
    """A pattern for each place, counted back from the last line, so that near lines have similar ones."""
    back = np.arange(lines)[::-1, None]
    turns = back / 10_000 ** (np.arange(0, size, 2) / size)
    return np.stack([np.sin(turns), np.cos(turns)], 2).reshape(lines, -1)[:, :size]


def _remember(torch: Any, s: dict, w: dict, v: Any, full: Any, learning: bool, dice: Any) -> Any:
    """A GRU or LSTM. Lines that hold nothing are skipped: the others move together, so PyTorch reads them in one go,
    and move back afterwards."""
    n, lines, _ = v.shape
    both, size = 2 if s["direction"] == "both" else 1, s["units"]
    if full is None:
        full = torch.ones((n, lines), dtype=torch.bool, device=v.device)
    count = full.sum(1)
    place = torch.arange(lines, device=v.device).expand(n, lines)
    # Where the first, second, … line with something stands. The empty ones come after them.
    order = torch.argsort(torch.where(full, place, place + lines), 1)
    backwards = torch.where(place < count[:, None], count[:, None] - 1 - place, place)
    held = (place < count[:, None])[:, :, None]
    pick = lambda a, at: a.gather(1, at[:, :, None].expand(-1, -1, a.shape[2]))  # noqa: E731
    v = pick(v, order)
    for layer in range(s["layers"]):
        if layer and learning and s["dropout"]:
            keep = torch.rand(v.shape, generator=dice, device=v.device) >= s["dropout"]
            v = v * keep / (1 - s["dropout"])
        ways = []
        for way in range(both):
            i = layer * both + way
            own = [w[f"{i}_weights"].T, w[f"{i}_keep"].T, w[f"{i}_shift"]]
            own = [p.contiguous() for p in (*own, torch.zeros_like(own[2]))]
            start = v.new_zeros(1, n, size)
            come = pick(v, backwards) if way else v
            if s["memory"] == "gru":
                out = torch.gru(come, start, own, True, 1, 0.0, False, False, True)[0]
            else:
                out = torch.lstm(come, (start, start), own, True, 1, 0.0, False, False, True)[0]
            ways.append(out)
        ends = torch.cat([out[torch.arange(n, device=v.device), (count - 1).clamp(min=0)] for out in ways], 1)
        v = torch.cat([ways[0], *(pick(out, backwards) for out in ways[1:])], 2) * held
    if s["gives"] == "last":
        return ends * (count > 0)[:, None]
    return torch.zeros_like(v).scatter(1, order[:, :, None].expand(-1, -1, v.shape[2]), v)


def _together(torch: Any, said: Any, members: int, link: str) -> Any:
    """One answer from those of all members, before the link. The average is taken behind it: of chances or amounts."""
    if members == 1:
        return said
    f, each = torch.nn.functional, said.reshape(-1, members, said.shape[1])
    if link == "softmax":
        return torch.logsumexp(f.log_softmax(each, -1), 1) - math.log(members)
    if link == "logit":
        return torch.logsumexp(f.logsigmoid(each), 1) - torch.logsumexp(f.logsigmoid(-each), 1)
    return torch.logsumexp(each, 1) - math.log(members) if link == "log" else each.mean(1)


def _noisy(torch: Any, rows: Any, at: Any, params: dict, dice: Any) -> Any:
    """These rows with some values hidden, so that a network has to work them out from the others: taken from another
    row, or left at the average."""
    shown, share = rows[at], float(params["noise"])
    if not share:
        return shown
    hide = (torch.rand(shown.shape, generator=dice) < share).to(shown.device)
    if params["noise_kind"] == "blank":
        return shown.masked_fill(hide, 0.0)
    other = torch.randint(len(rows), shown.shape, generator=dice).to(shown.device)
    return torch.where(hide, rows.gather(0, other), shown)


def _rebuild_first(
    torch: Any, spec: dict, steps: list[dict], weights: list[dict], parts: dict, rows: Any, batch: int, rounds: int,
    on_round: Any,
) -> None:  # fmt: skip
    """Let everything before the answer learn to give the rows back, some of their values hidden. The target is not
    looked at. The weights then begin the real training from there, and the last step from its usual start."""
    params, seed, answer = spec["params"], spec["seed"], steps[-1]
    learned = [p for own in parts.values() for p in own if all(p is not v for v in weights[-1].values())]
    if not learned:
        return
    reads = [s["reads"] for s in steps if s.get("reads")]
    labels = {one["at"]: one["levels"] for r in reads for one in r.get("labels", [])}
    numbers = {at for r in reads for at in r.get("numbers", [])}
    numbers |= {at for r in reads for line in r.get("lines", []) for at in line if at is not None}
    truth = [rows[:, sorted(numbers)]]
    truth += [torch.nn.functional.one_hot(rows[:, at].long(), n).float() for at, n in sorted(labels.items())]
    wanted = torch.cat(truth, dim=1)
    wanted = (wanted - wanted.mean(0)) / torch.where((spread := wanted.std(0)) > 0, spread, 1.0)
    dice = torch.Generator().manual_seed((seed + 3) % 2**63)
    drops = torch.Generator(device=rows.device).manual_seed((seed + 4) % 2**63)
    size = math.prod(answer["in"][0])
    head = {
        "weights": (torch.randn(size, wanted.shape[1], generator=dice) * 0.1 / math.sqrt(size)).to(
            rows.device
        ),
        "shift": torch.zeros(wanted.shape[1], device=rows.device),
    }
    learned += [v.requires_grad_(True) for v in head.values()]
    rate = float(params["learning_rate"]) if params["optimizer"] == "adamw" else core.STEP_SIZES["adamw"]
    mover = torch.optim.AdamW(learned, lr=rate, weight_decay=0.0)
    for done in range(1, rounds + 1):
        wrong = 0.0
        for at in torch.randperm(len(rows), generator=dice).split(batch):
            if len(at) < min(len(rows), max(2, batch // 4)):
                continue
            at = at.to(rows.device).repeat_interleave(members_of(steps))
            shown = _noisy(torch, rows, at, {"noise": 0.2, "noise_kind": "swap", **params}, dice)
            said = _forward(torch, steps, [*weights[:-1], head], shown, True, drops)
            error = (said - wanted[at]).square().mean()
            mover.zero_grad(set_to_none=True)
            error.backward()
            torch.nn.utils.clip_grad_norm_(learned, 1.0)
            mover.step()
            wrong = float(error.detach())
        if on_round:
            on_round("rebuilding", done, rounds, wrong)
    for value in learned:
        value.grad = None


def _enough_rows(steps: list[dict], rows: int) -> None:
    """Normalize compares the rows of a step with each other. With a single one it would give nothing but zeros."""
    for step in steps:
        lines = step["out"][0] if len(step["out"]) == 2 else 1
        if step["kind"] == "normalize" and step["settings"]["over"] == "batch" and rows * lines < 2:
            raise PipelineError(
                "Normalize over the rows of a step needs at least 2 rows at a time, but it would get 1. Raise the "
                'rows per step (batch_size), or let Normalize work within each row ("layer").',
                "network",
            )


def _usual_range(y: np.ndarray) -> tuple[float, float]:
    """The middle and the spread of a target, which a few extreme values hardly move. For a normal distribution it is
    the standard deviation."""
    low, middle, high = np.quantile(y, [0.25, 0.5, 0.75])
    return (float(middle), float((high - low) / 1.349)) if high > low else core._middle(y)


def _begins(goal: str, y: np.ndarray) -> tuple[float, float]:
    """What an answer of 0 and of 1 stand for while the network learns. On a logarithm, 0 is the average."""
    if goal in core.LOG_OBJECTIVES:
        return float(np.log(np.mean(y))), 1.0
    if goal == "percentage":  # the best answer for all: the middle, where a row counts by 1 / its size
        order = np.argsort(y)
        share = np.cumsum(1 / np.abs(y[order]))
        return float(y[order][np.searchsorted(share, share[-1] / 2)]), _usual_range(y)[1]
    return _usual_range(y) if goal == "huber" else core._middle(y)


def _link(classes: int, classify: bool, loss: str) -> str:
    if classify:
        return "softmax" if classes > 1 else "logit"
    return "log" if loss in core.LOG_OBJECTIVES else "identity"


def _usual_answer(torch: Any, truth: Any, counts: Any, places: Any, classes: int) -> Any:
    """What a network that knows nothing would best say: the share of each class, as it counts while learning."""
    much = torch.ones(len(places), device=truth.device) if counts is None else counts[places]
    if classes > 1:
        share = torch.zeros(classes, device=truth.device).index_add_(0, truth, much) / much.sum()
        return share.clamp(min=1e-6).log()
    share = ((truth * much).sum() / much.sum()).clamp(1e-6, 1 - 1e-6)
    return torch.log(share / (1 - share))


_BETWEEN = ("dense", "attention", "recurrent", "window", "per_step")


class _Muon:
    """Muon (Keller Jordan, 2024), with numbers of 32 bits. `torch.optim.Muon` uses 16 bits, and PyTorch gives those to
    the matrix unit (AMX) of newer Intel server processors: on Windows that ended the process of the training."""

    def __init__(self, torch: Any, groups: list[dict], rate: float) -> None:
        self.torch, self.param_groups = torch, [{"lr": rate, **g} for g in groups]
        self.memory = {p: torch.zeros_like(p) for g in groups for p in g["params"]}

    def zero_grad(self, set_to_none: bool = True) -> None:
        for p in self.memory:
            p.grad = None

    def step(self) -> None:
        with self.torch.no_grad():
            for group in self.param_groups:
                for p in group["params"]:
                    if p.grad is None:
                        continue
                    moves = self.memory[p].lerp_(p.grad, 0.05)
                    way = self._evened(p.grad.lerp(moves, 0.95))
                    p.mul_(1 - group["lr"] * group["weight_decay"])
                    # So its steps are as long as those of AdamW, and the usual step size fits both.
                    p.add_(way, alpha=-group["lr"] * 0.2 * math.sqrt(max(p.shape)))

    def _evened(self, m: Any) -> Any:
        """The same directions with nearly the same length each, by five rounds of Newton and Schulz."""
        tall = m.shape[0] > m.shape[1]
        m = m.T if tall else m
        m = m / m.norm().clamp(min=1e-7)
        for _ in range(5):
            square = m @ m.T
            m = 3.4445 * m + (-4.7750 * square + 2.0315 * square @ square) @ m
        return m.T if tall else m


def _movers(torch: Any, params: dict, groups: list[dict], inside: set[int]) -> list[Any]:
    """What moves the weights. Muon is made for the weights between layers alone, so AdamW moves the others."""
    rate, memory = float(params["learning_rate"]), (0.9, float(params.get("second_memory", 0.999)))
    if params["optimizer"] == "sgd":
        momentum = float(params["momentum"])
        return [torch.optim.SGD(groups, lr=rate, momentum=momentum, nesterov=momentum > 0)]
    if params["optimizer"] != "muon":
        return [torch.optim.AdamW(groups, lr=rate, betas=memory)]
    between = [{**g, "params": [v for v in g["params"] if id(v) in inside]} for g in groups]
    others = [{**g, "params": [v for v in g["params"] if id(v) not in inside]} for g in groups]
    between, others = ([g for g in some if g["params"]] for some in (between, others))
    out = [torch.optim.AdamW(others, lr=rate, betas=memory)] if others else []
    return out + ([_Muon(torch, between, rate)] if between else [])


def _learn(torch, spec, steps, x, y, classes, inner, weight, batch, device, on_round, own=None, odds=None):
    params, classify, seed = spec["params"], spec["task"] == "classification", spec["seed"]
    aim, f = loss_of(spec), torch.nn.functional
    goal = aim["loss"]
    logs = goal in core.LOG_OBJECTIVES
    itself = spec["task"] == "itself"  # the row is its own target
    several = spec["task"] == "steps"  # one answer for each period, in units of the past of its series
    center, spread = (0.0, 1.0) if classify or several else _begins(goal, y)
    if itself:
        center, spread = y.mean(axis=0, dtype=np.float64), y.std(axis=0, dtype=np.float64)
        spread = np.where(spread > 0, spread, 1.0)
    if goal == "percentage":
        parts = 1 / np.abs(y)
        weight = parts / parts.mean() * (1.0 if weight is None else weight)
    rows = torch.as_tensor(np.ascontiguousarray(x, dtype=np.float32), device=device)
    if classes > 1:
        target = torch.as_tensor(y.astype(np.int64), device=device)
    else:
        target = torch.as_tensor(
            (y / math.exp(center) if logs else (y - center) / spread).astype(np.float32), device=device
        )
    held = target.isfinite() if several else None
    target = target.nan_to_num(0.0) if several else target
    counts = None if weight is None else torch.as_tensor(weight.astype(np.float32), device=device)
    level, extreme, focus = (aim.get(k, 0.0) for k in ("level", "extreme_from", "focus"))
    power = core.TWEEDIE_POWER
    if goal == "range":
        levels = torch.tensor([(1 - aim["share"]) / 2, 0.5, (1 + aim["share"]) / 2], device=device)
    limit = float(params["gradient_limit"]) or math.inf
    members, link = members_of(steps), _link(classes, classify, goal)

    apart = None if odds is None else torch.as_tensor(np.log(odds[0]).astype(np.float32), device=device)
    alone = None if own is None else torch.as_tensor(own.astype(np.float32), device=device)

    last = steps[-1]["settings"]
    soft = float(last.get("smoothing", 0)) if goal == "cross_entropy" else 0.0

    def loss(said: Any, at: Any, fairly: bool = False) -> Any:
        """The mean error of these rows, in what the network tries to get right. With `fairly`, after dividing out how
        much more often or strongly it sees an outcome."""
        truth, much = target[at], counts
        if fairly and apart is not None:
            said, much = said - (apart if classes > 1 else apart[1] - apart[0]), alone
        if classes > 1:  # the error that decides when to stop is that of the real classes
            each = f.cross_entropy(said, truth, reduction="none", label_smoothing=0.0 if fairly else soft)
        elif classify:
            truth = truth if fairly or not soft else truth * (1 - soft) + soft / 2
            each = f.binary_cross_entropy_with_logits(said[:, 0], truth, reduction="none")
        elif logs:
            log = said[:, 0].clamp(-50, 50)
            each = (
                log.exp() - truth * log
                if goal == "poisson"
                else ((2 - power) * log).exp() / (2 - power) - truth * ((1 - power) * log).exp() / (1 - power)
            )
        else:
            gap = (
                (truth[:, None] - said)
                if goal == "range"
                else truth - (said if itself or several else said[:, 0])
            )
            if goal == "range":
                each = torch.maximum(levels * gap, (levels - 1) * gap).mean(1)
            elif goal == "quantile":
                each = torch.maximum(level * gap, (level - 1) * gap)
            elif goal == "huber":  # squared up to `extreme`, and from there a straight line
                size = gap.abs()
                each = torch.where(size <= extreme, gap * gap, extreme * (2 * size - extreme))
            else:
                each = gap.abs() if goal in ("absolute", "percentage") else gap * gap
        if itself:
            each = each.mean(1)
        elif several:  # over the periods that are known
            each = (each * held[at]).sum(1) / held[at].sum(1).clamp(min=1)
        if goal == "focal":  # the surer the network is of the right class, the less a row counts
            each = (1 - torch.exp(-each)).clamp(min=1e-6) ** focus * each
        return (each if much is None else each * much[at]).mean()

    def begin(places: Any) -> tuple:
        """A network that has learned nothing yet. What it measures comes from the rows it will learn from."""
        weights = [{k: v.to(device) for k, v in own.items()} for own in _start_weights(torch, steps, seed)]
        for step, own in zip(steps, weights, strict=True):
            if "edges" in own:
                seen = x[places.cpu().numpy()][:, step["reads"]["numbers"]]
                own["edges"] = torch.as_tensor(_edges(seen, step["settings"]["ranges"]), device=device)
        if classify and last.get("starts_at") == "share" and last["bias"] == "yes":
            weights[-1]["shift"] += _usual_answer(torch, target[places], counts, places, classes)
        parts: dict[tuple[float, float], list] = {}  # by penalty and speed
        for step, own in zip(steps, weights, strict=True):
            s = step["settings"]
            for name, value in own.items():
                if name in fixed(step) or (s.get("learns") == "no" and name != "apart"):
                    continue
                large = name in ("weights", "ask") or (step["kind"] == "embedding" and name != "apart")
                key = (s.get("penalty", 0.0) if large else 0.0, s.get("speed", 1.0))
                parts.setdefault(key, []).append(value.requires_grad_(True))
        groups = [
            {"params": own, "weight_decay": float(params["weight_decay"]) * penalty, "speed": speed}
            for (penalty, speed), own in sorted(parts.items(), key=lambda p: p[0], reverse=True)
        ]
        if first := int(params.get("rebuild_first", 0)):
            _rebuild_first(torch, spec, steps, weights, parts, rows[places], batch, first, on_round)
        inside = [own for step, own in zip(steps, weights, strict=True) if step["kind"] in _BETWEEN]
        between = {id(v) for own in inside for k, v in own.items() if k.endswith(("weights", "keep", "ask"))}
        movers = _movers(torch, params, groups, between)
        # The average of about the last round. It changes little from step to step, where the weights still jump.
        mean = (
            [{k: v.detach().clone() for k, v in own.items()} for own in weights]
            if params.get("average_weights") == "yes"
            else None
        )
        order = torch.Generator().manual_seed((seed + 1) % 2**63)
        dice = torch.Generator(device=device).manual_seed((seed + 2) % 2**63)
        return weights, movers, order, dice, mean

    def one_round(run: tuple, places: Any, share: float, done: int) -> list[Any]:
        """Learn from these rows once. Gives the length of the gradient at each step, before the limit."""
        weights, movers, order, dice, mean = run
        lengths, slowly = [], int(params.get("warm_up", 0))
        moving = [group for mover in movers for group in mover.param_groups]
        # Each member learns from the same rows in an order of its own.
        orders = [torch.randperm(len(places), generator=order) for _ in range(members)]
        mixed = places[(orders[0] if members == 1 else torch.stack(orders, 1)).to(device)]
        ends = list(range(0, len(mixed), batch))
        if len(ends) > 1 and len(mixed) - ends[-1] < max(2, batch // 4):
            ends.pop()  # a very small last part would pull the network around, and says nothing to Normalize
        for i, (a, b) in enumerate(itertools.zip_longest(ends, ends[1:]), 1):
            gently = min(1.0, (done - 1 + i / len(ends)) / slowly) if slowly else 1.0
            for group in moving:
                group["lr"] = float(params["learning_rate"]) * share * gently * group["speed"]
            at = mixed[a:b].flatten()
            shown = _noisy(torch, rows, at, params, order) if itself else rows[at]
            wrong = loss(_forward(torch, steps, weights, shown, True, dice), at)
            for mover in movers:
                mover.zero_grad(set_to_none=True)
            wrong.backward()
            learned = [p for group in moving for p in group["params"]]
            lengths.append(torch.nn.utils.clip_grad_norm_(learned, limit).detach())
            for mover in movers:
                mover.step()
            if mean is not None:
                made = (done - 1) * len(ends) + i
                follow = max(1 / max(10, len(ends)), 1 - (1 + made) / (10 + made))
                with torch.no_grad():
                    for old, new in zip(mean, weights, strict=True):
                        for name, value in new.items():
                            old[name].lerp_(value, follow)
        return lengths

    def result(run: tuple) -> list[dict]:
        """The weights that answer: the present ones, or their average."""
        return run[0] if run[4] is None else run[4]

    def say(weights: list[dict], at: Any) -> Any:
        said = _forward(torch, steps, weights, rows[at.repeat_interleave(members)], False)
        return _together(torch, said, members, link)

    def error(weights: list[dict], places: Any) -> float:
        with torch.no_grad():
            parts = [
                (len(at), loss(say(weights, at), at, True)) for at in places.split(max(256, 8192 // members))
            ]
            return float(sum(n * v for n, v in parts) / len(places))

    learn, check = (torch.as_tensor(np.arange(len(x))[m], device=device) for m in inner(5)[-1])
    _enough_rows(steps, min(batch, len(learn)))
    some = learn if odds is None else learn[learn < odds[1]]
    some = some if len(some) <= 20_000 else some[:: len(some) // 20_000]
    rounds, patience = int(params["max_epochs"]), int(params["patience"])
    curve: dict[str, Any] = {"training": [], "validation": [], "step_size": [], "gradient": []}
    steps_made = limited = 0
    stopped = "rounds"  # or "patience", or "broken" when the numbers grew without end
    run, shares, share, best, calm = begin(learn), [], 1.0, 0, 0
    kept: list[dict] = []
    planned = (
        params["schedule"] == "falling"
    )  # its last rounds are the smallest steps, so they are all needed
    for done in range(1, rounds + 1):
        if planned:
            share = 0.5 * (1 + math.cos(math.pi * (done - 1) / rounds))
        shares.append(share)
        lengths = torch.stack(one_round(run, learn, share, done)).cpu().numpy()
        curve["training"].append(error(result(run), some))
        curve["validation"].append(error(result(run), check))
        now = curve["validation"][-1]
        if not math.isfinite(now) or not math.isfinite(curve["training"][-1]):
            curve["training"].pop()
            curve["validation"].pop()
            stopped = "broken"
            break
        steps_made += len(lengths)
        limited += int((lengths > limit).sum())
        curve["step_size"].append(float(params["learning_rate"]) * share)
        curve["gradient"].append(float(lengths.mean()))
        if on_round:
            on_round("learning", done, rounds, now)
        if not best or now < curve["validation"][best - 1]:
            best, calm = done, 0
            kept = [{k: v.detach().clone() for k, v in own.items()} for own in result(run)]
            continue
        calm += 1
        if params["schedule"] == "careful" and calm % max(2, patience // 3) == 0:
            share /= 2  # smaller steps when the error no longer falls
        if done - best >= patience and not planned:
            stopped = "patience"
            break
    if not best:
        raise PipelineError(
            "The network did not settle. Lower learning_rate, or scale the numbers.", "network"
        )
    again = params["refit"] == "yes" or (params["refit"] == "auto" and len(y) < REFIT_ROWS)
    if again:
        every = torch.arange(len(y), device=device)
        run = begin(every)
        for done, share in enumerate(shares[:best], 1):
            one_round(run, every, share, done)
            if on_round:
                on_round("again", done, best, curve["validation"][best - 1])
        kept = [{k: v.detach() for k, v in own.items()} for own in result(run)]
    curve |= {
        "best": best,
        "error": "log_loss" if goal == "cross_entropy" else "focal_loss" if classify else f"{goal}_error",
        "refitted": again,
    }
    curve |= {"stopped": stopped, "limited": limited / steps_made, "batch_size": batch}
    out = [{k: v.cpu().numpy().astype(np.float32) for k, v in own.items()} for own in kept]
    if not classify:
        out[-1] = {
            "weights": out[-1]["weights"] * np.float32(spread),
            "shift": (out[-1]["shift"].astype(np.float64) * spread + center),
        }
    if not all(np.isfinite(v).all() for own in out for v in own.values()):
        raise PipelineError(
            "The network did not settle. Lower learning_rate, or scale the numbers.", "network"
        )
    return out, curve


# ---------------------------------------------------------------- answering, with NumPy alone


def _pack(value: np.ndarray) -> dict:
    """Numbers as text without any loss. A list of digits would be three times as long."""
    kind = "f8" if value.dtype == np.float64 else "f4"
    data = base64.b64encode(np.ascontiguousarray(value, dtype=f"<{kind}").tobytes()).decode()
    return {"shape": list(value.shape), "type": kind, "data": data}


def _unpack(packed: dict) -> np.ndarray:
    if packed["type"] not in ("f4", "f8"):
        raise ValueError("weights of an unknown type")
    data = base64.b64decode(packed["data"], validate=True)
    return np.frombuffer(data, dtype=f"<{packed['type']}").reshape(packed["shape"]).astype(np.float64)


_READ: dict[tuple, list[dict]] = {}


def _filled(steps: list[dict]) -> list[dict]:
    """The steps of a stored network with the settings that are newer than it."""
    if all(len(s["settings"]) == len(BLOCKS[s["kind"]]["settings"]) for s in steps):
        return steps
    return [{**s, "settings": settings_of({**s, "settings": s["settings"]})} for s in steps]


def _weights(model: dict) -> list[dict]:
    """The weights of each step, read once and then kept."""
    key = tuple(p["data"] for s in model["steps"] for p in s["weights"].values())
    found = _READ.get(key)
    if found is None:
        found = [{k: _unpack(v) for k, v in s["weights"].items()} for s in model["steps"]]
        if len(_READ) > 8:
            _READ.clear()
        _READ[key] = found
    return found


def check(model: dict, width: int | None, outputs: int) -> None:
    """Refuse a stored network whose parts do not fit together. Raises ValueError."""
    if width is not None and model["width"] != width:
        raise ValueError("the network does not fit the prepared columns")
    known: dict[str, tuple] = {}
    if ahead := model["link"] == "steps":  # a forecast says how many periods it needs
        outputs = model["steps"][-1]["out"][0] if model["steps"] else 0
    members = members_of(model["steps"])
    if not isinstance(members, int) or not 1 <= members <= _MEMBERS["high"]:
        raise ValueError("the number of members is not a number from 1 to 64")
    for step, own in zip(model["steps"], _weights(model), strict=True):
        if (
            step["kind"] not in BLOCKS
            or step["kind"] in ("custom", "entry", "exit")
            or any(f not in known for f in step["from"])
        ):
            raise ValueError(f"step {step['id']} is unknown or reads from a later one")
        reads = {"numbers": [], "labels": [], "lines": [], "blanks": [], **step.get("reads", {})}
        places = [*reads["numbers"], *(one["at"] for one in reads["labels"])]
        for part in ("lines", "blanks"):
            places += [p for line in reads[part] for p in line if p is not None]
        if any(not isinstance(p, int) or not 0 <= p < model["width"] for p in places):
            raise ValueError(f"step {step['id']} reads a column that is not there")
        inputs = [{"name": "", "of": [""], "label": False, "at": p} for p in reads["numbers"]]
        inputs += [{**one, "of": [""], "label": True} for one in reads["labels"]]
        for m, (line, blanks) in enumerate(zip(reads["lines"], reads["blanks"], strict=True)):
            for c, (at, blank) in enumerate(zip(line, blanks, strict=True)):
                if at is not None:
                    inputs.append({"name": f"{c}_{m}", "of": [""], "plain": True, "at": at, "blank": blank})
        try:
            settings = settings_of({"id": "x", "kind": step["kind"], "settings": step["settings"]})
            settings |= {} if step["from"] else {"columns": "all"}
            settings |= {"part": "all", "latest": "last", "longest": 0} if step["kind"] == "readings" else {}
            [again] = measure([{**step, "settings": settings}], inputs, outputs, known, members, ahead)
        except _Bad as bad:
            raise ValueError(str(bad)) from None
        if {k: tuple(v.shape) for k, v in own.items()} != again["weights"] or list(again["out"]) != step[
            "out"
        ]:
            raise ValueError(f"the weights of {step['id']} have the wrong size")
        if not all(np.isfinite(v).all() for v in own.values()):
            raise ValueError(f"the weights of {step['id']} hold a value that is not a number")
        if "edges" in own and (np.diff(own["edges"], axis=1) < 0).any():
            raise ValueError(f"the ranges of {step['id']} are not in order")
        known[step["id"]] = tuple(step["out"])
    if not model["steps"] or model["steps"][-1]["kind"] != "output":
        raise ValueError("the network has no answer")


def _bent(x: np.ndarray, kind: str, slope: float = 0.01) -> np.ndarray:
    with np.errstate(over="ignore"):
        if kind == "relu":
            return np.maximum(x, 0.0)
        if kind == "gelu":
            return 0.5 * x * (1 + np.tanh(math.sqrt(2 / math.pi) * (x + 0.044715 * x * x * x)))
        if kind == "silu":
            return x / (1 + np.exp(-x))
        if kind == "selu":
            return 1.0507009873554805 * np.where(x > 0, x, 1.6732632423543772 * np.expm1(np.minimum(x, 0)))
        if kind == "leaky_relu":
            return np.where(x > 0, x, slope * x)
        if kind == "elu":
            return np.where(x > 0, x, slope * np.expm1(np.minimum(x, 0)))
        if kind == "prelu":
            return np.where(x > 0, x, slope * x)
        if kind == "softplus":
            return np.logaddexp(0, x)
        if kind == "mish":
            return x * np.tanh(np.logaddexp(0, x))
        if kind == "softmax":
            high = np.exp(x - x.max(axis=-1, keepdims=True))
            return high / high.sum(axis=-1, keepdims=True)
        if kind == "tanh":
            return np.tanh(x)
        return 1 / (1 + np.exp(-x)) if kind == "sigmoid" else x


def _times(x: np.ndarray, weights: np.ndarray, quick: bool) -> np.ndarray:
    """`x @ weights`. Not `quick`: every row is multiplied on its own, so it gets the same answer alone or among
    millions."""
    return x @ weights if quick or x.ndim > 2 else (x[:, None, :] @ weights)[:, 0]


def _inside(model: dict, x: np.ndarray, inputs: list[dict], seed: int) -> dict:
    """What goes on in a trained network, from some of the rows it learned from: {idle, looks}.

    `idle` holds the steps with units that give 0 for each of those rows. Nothing is learned through such a unit.
    `looks` holds, for each Attention, how much every line takes from every other one, on average over the rows: one
    square for each head, whose lines add up to 1."""
    some = np.random.default_rng(seed).permutation(len(x))[:MOST_WATCHED]
    seen: dict[str, np.ndarray] = {}
    _say(
        _filled(model["steps"]), _weights(model), np.asarray(x[np.sort(some)], dtype=np.float64), False, seen
    )
    names, idle, looks = {i["at"]: i["name"] for i in inputs}, [], []
    lines: dict[str, list[str] | None] = {}
    for step in model["steps"]:
        key, reads = step["id"], step.get("reads", {})
        if step["kind"] == "tokens":
            lines[key] = [names[at] for at in reads["numbers"]] + [one["name"] for one in reads["labels"]]
        elif step["kind"] not in ("cut", "per_step"):  # what stays in its line keeps the name of the line
            lines[key] = next((lines[f] for f in step["from"] if lines.get(f)), None)
        if key not in seen:
            continue
        if step["kind"] == "attention":
            if len(seen[key][0]) <= MOST_LOOKED:
                looks.append(
                    {
                        "step": key,
                        "node": step["node"],
                        "kind": "attention",
                        "lines": lines[key],
                        "heads": seen[key].round(4).tolist(),
                    }
                )
        elif not seen[key].all():
            dead = int((~seen[key]).sum())
            idle.append(
                {
                    "step": key,
                    "node": step["node"],
                    "kind": step["kind"],
                    "idle": dead,
                    "units": len(seen[key]),
                }
            )
    return {"rows": len(some), "idle": idle, "looks": looks}


def _say(
    steps: list[dict], weights: list[dict], x: np.ndarray, quick: bool, seen: dict | None = None
) -> np.ndarray:
    """The same as `_forward`, step by step, for rows that nothing is learned from. With `seen`, what `_inside` needs of
    each step is put there."""
    made: dict[str, np.ndarray] = {}
    there: dict[str, np.ndarray] = {}
    for step, w in zip(steps, weights, strict=True):
        kind, s, got = step["kind"], step["settings"], [made[i] for i in step["from"]]
        v = got[0] if got else x
        full = _full(there, step)
        if kind == "readings":
            v, full = _moments_of(step["reads"], x)
            if "apart" in w:
                v = (v[:, None] * w["apart"]).reshape(-1, *v.shape[1:])
                full = full.repeat(len(w["apart"]), axis=0)
        elif kind == "recurrent":
            v = _remembered(s, w, v, full, quick)
        elif kind == "window":
            at, inside = _neighbours(s, v.shape[1])
            v = v if full is None else v * full[:, :, None]
            near = (v[:, at] * inside[:, :, None]).reshape(*v.shape[:2], -1)
            v = _bent(near @ w["weights"] + w["shift"], s["activation"], _steep(s, w))
        elif kind in ("input", "embedding", "tokens"):
            numbers, labels = x[:, step["reads"]["numbers"]], step["reads"]["labels"]
            codes = [x[:, one["at"]].astype(np.int64) for one in labels]
            if kind == "input":
                hot = [(x[:, one["at"], None] == np.array(one["codes"])).astype(np.float64) for one in labels]
                for one, part in zip(labels, hot, strict=True):
                    if "shares" in one:
                        part[~part.any(axis=1)] = one["shares"]
                v = np.concatenate([numbers, *hot], axis=1)
            elif kind == "embedding":
                v = np.concatenate([w[f"table{i}"][code] for i, code in enumerate(codes)], axis=1)
            else:
                lines = []
                if numbers.shape[1]:
                    if "waves" in w:
                        turns = 2 * math.pi * numbers[:, :, None] * w["waves"]
                        wave = np.concatenate([np.sin(turns), np.cos(turns)], axis=2)
                        lines.append((wave[:, :, None, :] @ w["weights"])[:, :, 0] + w["shift"])
                    elif "edges" in w:
                        low, wide = w["edges"][:, :-1], np.diff(w["edges"], axis=1)
                        real = wide > 0
                        part = (numbers[:, :, None] - low) / np.where(real, wide, 1.0) * real
                        lowest, highest = _open_ends(real)
                        part = np.where(lowest, part, np.maximum(part, 0))
                        part = np.where(highest, part, np.minimum(part, 1))
                        lines.append((part[:, :, None, :] @ w["weights"])[:, :, 0] + w["shift"])
                    else:
                        lines.append(numbers[:, :, None] * w["weights"] + w["shift"])
                lines += [w[f"table{i}"][code][:, None] for i, code in enumerate(codes)]
                v = np.concatenate(lines, axis=1)
            if "apart" in w:
                v = (v[:, None] * w["apart"]).reshape(-1, *v.shape[1:])
        elif kind == "per_step":
            v = _bent(_times(v, w["weights"], quick) + w["shift"], s["activation"], _steep(s, w))
            v = v.reshape(len(v), -1, s["size"])
        elif kind == "cut":
            v = v if full is None else v * full[:, :, None]
            v, full = v.reshape(len(v), -1, s["length"]), None
        elif kind == "neighbours":
            at = _around(s, v.shape[1])
            near = np.ones((1, *at.shape, 1), dtype=bool) if full is None else full[:, at, None]
            v = (v[:, at] * near).sum(axis=2) / np.maximum(near.sum(axis=2), 1)
        elif kind == "output" and v.ndim == 3:
            if w["weights"].ndim == 3:
                v = v.reshape(-1, len(w["weights"]), *v.shape[1:])
                v = (v @ w["weights"] + w["shift"][:, None])[:, :, :, 0]
            else:
                v = (v @ w["weights"] + w["shift"])[:, :, 0]
        elif kind == "output" and w["weights"].ndim == 3:
            each = v.reshape(-1, len(w["weights"]), 1, v.shape[1])
            v = (each @ w["weights"])[:, :, 0] + w["shift"]
        elif kind in ("dense", "output"):
            v = _bent(_times(v, w["weights"], quick) + w["shift"], s.get("activation", "none"), _steep(s, w))
        elif kind == "activation":
            v = _bent(v, s["kind"], _steep(s, w))
        elif kind == "normalize":
            if s["over"] == "rms":
                mean, spread = 0.0, (v * v).mean(-1, keepdims=True)
            elif s["over"] == "layer":
                mean, spread = v.mean(-1, keepdims=True), v.var(-1, keepdims=True)
            else:
                mean, spread = w["mean"], w["spread"]
            v = (v - mean) / np.sqrt(spread + s["epsilon"]) * w["scale"] + w.get("shift", 0.0)
        elif kind == "attention":
            n, t, d = v.shape
            size = d // s["heads"]
            if s["order"] != "none":
                v = v + (w["order"] if "order" in w else _waves(t, d).astype(v.dtype))
            asked = (
                (v @ w["ask"] + w["ask_shift"]).reshape(n, t, 3, s["heads"], size).transpose(2, 0, 3, 1, 4)
            )
            asked = np.ascontiguousarray(asked)
            near = asked[0] @ asked[1].swapaxes(-1, -2) / math.sqrt(size)
            near = near if full is None else near + ~full[:, None, None, :] * FAR
            near = np.exp(near - near.max(axis=-1, keepdims=True))
            near /= near.sum(axis=-1, keepdims=True)
            if seen is not None:
                held = np.ones((n, t)) if full is None else full
                often = np.maximum(held.sum(axis=0), 1)[:, None]
                seen[step["id"]] = (near * held[:, None, :, None]).sum(axis=0) / often
            v = (
                np.ascontiguousarray((near @ asked[2]).transpose(0, 2, 1, 3)).reshape(n, t, d) @ w["weights"]
                + w["shift"]
            )
        elif kind == "factor":
            v = v * w["scale"]
        elif kind == "join":
            if s["how"] == "beside":
                v = np.concatenate(got, axis=-1)
            elif s["how"] == "likeness":
                long = [np.maximum(np.sqrt((g * g).sum(-1, keepdims=True)), 1e-8) for g in got]
                v = (got[0] / long[0] * (got[1] / long[1])).sum(-1, keepdims=True)
            else:
                for other in got[1:]:
                    v = _combined(s["how"], v, other)
        elif kind == "pool":
            full = np.ones(v.shape[:2], dtype=bool) if full is None else full
            held, some = full[:, :, None], full.any(axis=1, keepdims=True)
            if s["how"] == "average":
                v = (v * held).sum(axis=1) / np.maximum(full.sum(axis=1, keepdims=True), 1)
            elif s["how"] == "largest":
                v = np.where(held, v, FAR).max(axis=1) * some
            elif s["how"] == "last":
                v = v[np.arange(len(v)), v.shape[1] - 1 - full[:, ::-1].argmax(axis=1)] * some
            else:
                v = (v * held).reshape(len(v), -1)
        made[step["id"]] = v
        if seen is not None and _bend_of(s) in MAY_STOP and kind != "output":
            seen[step["id"]] = (v != 0).any(axis=tuple(range(v.ndim - 1)))
        if full is not None and v.ndim == 3:
            there[step["id"]] = full
    return v


def _moments_of(reads: dict, x: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """The same as `_moments`."""
    places, blanks = _spots(reads, x.shape[1])
    wide = np.concatenate([x, np.zeros((len(x), 1), x.dtype), np.ones((len(x), 1), x.dtype)], axis=1)
    blank = wide[:, blanks]
    held = blank.min(axis=2) < 0.5
    return np.concatenate([wide[:, places] * (1 - blank), blank[:, :, _told(reads)]], axis=2), held


def _remembered(s: dict, w: dict, v: np.ndarray, full: np.ndarray | None, quick: bool) -> np.ndarray:
    """The same as `_remember`: at a line that holds nothing, what is remembered stays as it was."""
    (n, lines, _), size, both = v.shape, s["units"], 2 if s["direction"] == "both" else 1
    full = np.ones((n, lines), dtype=bool) if full is None else full
    for layer in range(s["layers"]):
        outs, ends = [], []
        for way in range(both):
            own = [w[f"{layer * both + way}_{name}"] for name in ("weights", "keep", "shift")]
            come = v @ own[0] + own[2]
            kept, cell = np.zeros((n, size), v.dtype), np.zeros((n, size), v.dtype)
            out = (
                np.zeros((n, lines, size), v.dtype)
                if s["gives"] == "every" or layer + 1 < s["layers"]
                else None
            )
            for t in range(lines)[:: -1 if way else 1]:
                now, held = _times(kept, own[1], quick), full[:, t, None]
                if s["memory"] == "gru":
                    gates = _bent(come[:, t, : 2 * size] + now[:, : 2 * size], "sigmoid")
                    reset, fresh = gates[:, :size], gates[:, size:]
                    new = np.tanh(come[:, t, 2 * size :] + reset * now[:, 2 * size :])
                    new = new + fresh * (kept - new)
                else:
                    into, stay, new, give = np.split(come[:, t] + now, 4, axis=1)
                    into, stay, give = (_bent(gate, "sigmoid") for gate in (into, stay, give))
                    cell = np.where(held, stay * cell + into * np.tanh(new), cell)
                    new = give * np.tanh(cell)
                kept = np.where(held, new, kept)
                if out is not None:
                    out[:, t] = kept * held
            outs.append(out)
            ends.append(kept)
        v = v if outs[0] is None else np.concatenate(outs, axis=2)
    return np.concatenate(ends, axis=1) if s["gives"] == "last" else v


def _averaged(said: np.ndarray, link: str) -> np.ndarray:
    """The answers of the members, (rows, members, outputs), as one per row."""
    if said.ndim == 2:
        return core._linked(said, link)
    out = core._linked(said.reshape(-1, said.shape[2]), link)
    return out.reshape(said.shape).mean(axis=1)


def lines_read(steps: list[dict]) -> int:
    """How many readings in order the network goes through for each row. 0 when it reads none."""
    return max((s["out"][0] for s in steps if s["kind"] == "readings"), default=0)


def gives_range(model: dict) -> bool:
    return (model.get("loss") or {}).get("loss") == "range"


def predict(model: dict, x: np.ndarray, quick: bool = False, whole: bool = False) -> np.ndarray:
    """One number per row, or one chance per class. With `quick` the last digits can depend on the other rows.

    A network that gives a range answers with the middle of it. With `whole` it gives all three: low, middle, high."""
    from threadpoolctl import threadpool_limits

    steps, weights = _filled(model["steps"]), _weights(model)
    lines = lines_read(steps)
    exact = np.float32 if quick and lines else np.float64
    x = np.ascontiguousarray(x, dtype=exact)
    weights = (
        [{k: v.astype(exact, copy=False) for k, v in w.items()} for w in weights]
        if exact is np.float32
        else weights
    )
    widest = max(math.prod(s["out"]) * s["settings"].get("window", 1) for s in steps)
    # What a memory works out for all its lines at once. It is let through in larger pieces, which its steps need.
    units = max([s["settings"]["units"] for s in steps if s["kind"] == "recurrent"], default=0)
    # Attention looks from every line at every other one.
    heads = max([s["settings"]["heads"] for s in steps if s["kind"] == "attention"], default=0)
    widest = max(widest, lines * units * 2, lines * lines * heads)
    widest *= members_of(steps)
    size = max(1, min(4096, 4_000_000 // widest))
    parts = [x[i : i + size] for i in range(0, max(len(x), 1), size)]
    with threadpool_limits(1):
        if len(parts) > (1 if lines else 4):
            with ThreadPoolExecutor(core.asking_threads()) as pool:
                said = list(pool.map(lambda part: _say(steps, weights, part, quick), parts))
        else:
            said = [_say(steps, weights, part, quick) for part in parts]
    out = _averaged(np.concatenate(said), model["link"])
    if gives_range(model):  # each is learned by itself, so in a few rows they can stand in the wrong order
        out = np.sort(out, axis=1)
        return out if whole else out[:, 1]
    return out if model["link"] in ("softmax", "itself", "steps") else out[:, 0]
