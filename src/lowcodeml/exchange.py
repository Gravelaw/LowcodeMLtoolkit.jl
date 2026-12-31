"""Hand a trained network to other programs: as PyTorch code with its weights, or as an ONNX file."""

from __future__ import annotations

import importlib.util
import json
import math
import shutil
from pathlib import Path
from typing import Any

import numpy as np

from . import networks
from . import portable as core
from . import portable_network as pn
from .portable import PipelineError
from .project import read_json, write_json

FORMATS = {
    "project": "a Python project that repeats the run",
    "pytorch": "the network as PyTorch code with its weights",
    "onnx": "the network as an ONNX file, for programs in other languages",
}
CHECKED = 50  # made-up rows that show whether the network says the same elsewhere


# ---------------------------------------------------------------- the code and the names of its weights


def code_steps(model: dict) -> list[dict]:
    """The steps of a trained network as `networks.code_of` wants them, with sizes in place of weights."""
    out, sizes = [], {}
    for step, own in zip(pn._filled(model["steps"]), pn._weights(model), strict=True):
        settings = dict(step["settings"])
        if step["kind"] == "output":  # where the target lies is part of what it learned, also without a shift
            settings |= {**{k: v for k, v in model["loss"].items() if k in settings}, "bias": "yes"}
        sizes[step["id"]] = tuple(step["out"])
        sizes_in = [sizes[f] for f in step["from"]]
        shapes = {k: v.shape for k, v in own.items()}
        out.append(
            {**step, "settings": settings, "out": tuple(step["out"]), "in": sizes_in, "weights": shapes}
        )
    return out


def state_of(model: dict) -> dict[str, np.ndarray]:
    """The weights under the names they have in the PyTorch code."""
    steps, out = code_steps(model), {}
    names = networks.code_names(steps)
    for step, own in zip(steps, pn._weights(model), strict=True):
        me, kind, s = names[step["id"]], step["kind"], step["settings"]
        if "apart" in own:
            out[f"{me}_apart"] = own["apart"]
        if "bend" in own:
            out[f"{me}.weight" if kind == "activation" else f"{me}_bend.weight"] = own["bend"]
        for i in range(sum(k.startswith("table") for k in own)):
            out[f"{me}.{i}.weight"] = own[f"table{i}"]
        if kind == "tokens":
            told = ("waves", "weights", "edges", *(["shift"] if s["bias"] == "yes" else []))
            out |= {f"{me}_{k}": own[k] for k in told if k in own}
        elif kind == "output" and s["members"] > 1:
            shift = own["shift"]
            lines = len(step["in"][0]) == 2
            out[f"{me}_weights"] = own["weights"]
            out[f"{me}_shift"] = shift.reshape(-1, 1, 1) if lines else shift
        elif kind in ("dense", "output", "per_step"):
            out[f"{me}.weight"] = own["weights"].T
            if s["bias"] == "yes":
                out[f"{me}.bias"] = own["shift"]
        elif kind == "window":
            wide = own["weights"].reshape(s["window"], -1, own["weights"].shape[1])
            out[f"{me}.weight"] = wide.transpose(2, 1, 0)
            if s["bias"] == "yes":
                out[f"{me}.bias"] = own["shift"]
        elif kind == "normalize":
            if s["learned"] == "yes":
                out[f"{me}.weight"] = own["scale"]
                if s["over"] != "rms":
                    out[f"{me}.bias"] = own["shift"]
            if s["over"] == "batch":
                out |= {f"{me}.running_mean": own["mean"], f"{me}.running_var": own["spread"]}
                out[f"{me}.num_batches_tracked"] = np.array(1)
        elif kind == "recurrent":
            both = 2 if s["direction"] == "both" else 1
            for i in range(s["layers"] * both):
                way = f"{me}.ways.{i // both}.{i % both}"
                out[f"{way}.weight_ih_l0"] = own[f"{i}_weights"].T
                out[f"{way}.weight_hh_l0"] = own[f"{i}_keep"].T
                out[f"{way}.bias_ih_l0"] = own[f"{i}_shift"]
                out[f"{way}.bias_hh_l0"] = np.zeros_like(own[f"{i}_shift"])
        elif kind == "attention":
            out[f"{me}.in_proj_weight"] = own["ask"].T
            out[f"{me}.out_proj.weight"] = own["weights"].T
            if s["bias"] == "yes":
                out |= {f"{me}.in_proj_bias": own["ask_shift"], f"{me}.out_proj.bias": own["shift"]}
            if "order" in own:
                out[f"{me}_order"] = own["order"]
        elif kind == "factor":
            out[me] = own["scale"]
    return {name: np.ascontiguousarray(value) for name, value in out.items()}


def code_for(fitted: dict) -> str:
    """The PyTorch code of the network in a trained model."""
    model = fitted["model"]
    if fitted.get("prep"):
        inputs = pn.matrix_inputs(fitted["prep"])
    else:  # a forecast prepares its columns by itself
        names = _names(fitted)
        inputs = [{"name": name, "at": i, "label": False} for i, name in enumerate(names)]
    task = "classification" if fitted["spec"]["task"] == "classification" else "regression"
    return networks.code_of(code_steps(model), inputs, task)


def module_of(torch: Any, fitted: dict, code: str) -> Any:
    """The code brought to life, with the weights of the model."""
    made: dict[str, Any] = {"__name__": "network"}
    exec(compile(code, "network.py", "exec"), made)  # written by this app
    net = made["Network"]().double()
    state = net.state_dict()
    given = {k: torch.tensor(v).reshape(state[k].shape) for k, v in state_of(fitted["model"]).items()}
    net.load_state_dict(given)
    return net.eval()


def made_up_rows(fitted: dict) -> np.ndarray:
    """Rows as the network gets them, by chance. Rows of the table would give away what is in it."""
    model, dice = fitted["model"], np.random.default_rng(0)
    x = dice.normal(size=(CHECKED, model["width"]))
    for step in model["steps"]:
        for one in (step.get("reads") or {}).get("labels", []):
            x[:, one["at"]] = dice.integers(0, one["levels"], CHECKED)
    return x


def answers_of(torch: Any, net: Any, model: dict) -> Any:
    """The network with what the app does behind it: one answer from all members, as chances or numbers."""
    members, units, link = pn.members_of(model["steps"]), model["steps"][-1]["out"][-1], model["link"]
    ordered = pn.gives_range(model)

    class Answers(torch.nn.Module):
        def __init__(self) -> None:
            super().__init__()
            self.net = net

        def forward(self, x: Any) -> Any:
            said = self.net(x)
            said = said.reshape(-1, members, units) if members > 1 else said
            if link == "logit":
                said = said.sigmoid()
            elif link == "log":
                said = said.exp()
            elif link == "softmax":
                said = said.softmax(-1)
            said = said.mean(dim=1) if members > 1 else said
            return said.sort(dim=1).values if ordered else said

    return Answers().eval()


def _network_of(folder: Path, run: dict) -> dict:
    fitted = read_json(folder / "model.json")
    if fitted["model"].get("kind") != "graph":
        raise PipelineError(
            f"Run {run['id']} is not a drawn network, so it can only be written as a Python project.", "usage"
        )
    if fitted["model"].get("others"):
        raise PipelineError(
            "This run averages several networks, so it can only be written as a Python project.", "usage"
        )
    return fitted


def _torch() -> Any:
    if why := pn.installed():
        raise PipelineError(why.replace("Training a network", "Writing a network"), "missing_package")
    import torch

    return torch


def _same(theirs: np.ndarray, ours: np.ndarray, limit: float) -> float:
    """The largest difference, as a share of how large the answers are. Refuses a file that answers otherwise."""
    ours = ours.reshape(theirs.shape)
    wide = max(float(np.abs(ours).max()), 1e-6)
    apart = float(np.abs(theirs - ours).max()) / wide
    if not math.isfinite(apart) or apart > limit:
        raise PipelineError(
            f"The written network does not answer like the run (difference {apart:.2g}), so nothing was kept. "
            "Please report this.",
            "export",
        )
    return apart


# ---------------------------------------------------------------- as PyTorch code

CHECK_SCRIPT = '''\
"""Shows that the network says here what it says in Ithax-ML, on rows that were made up.

    pip install numpy torch
    python check.py
"""

from pathlib import Path

import numpy as np
import torch

from network import Network

HERE = Path(__file__).resolve().parent


def load(weights=HERE / "weights.npz"):
    """The network with its weights. It counts with 64 bits, as the app does."""
    net = Network().double()
    with np.load(weights) as kept:
        net.load_state_dict({name: torch.tensor(kept[name]) for name in kept.files})
    return net.eval()


if __name__ == "__main__":
    with np.load(HERE / "check.npz") as kept, torch.no_grad():
        said = load()(torch.tensor(kept["x"])).numpy()
        apart = np.abs(said - kept["said"]).max() / max(1e-6, np.abs(kept["said"]).max())
    print(f"The largest difference is {apart:.1g} of the largest answer.")
    raise SystemExit(0 if apart < 1e-6 else "The network does NOT answer like the run.")
'''

ANSWERS_SCRIPT = '''\
"""Answers for the rows of a file, the same as in Ithax-ML.

    pip install numpy polars scikit-learn scipy threadpoolctl torch
    python answers.py new_rows.csv answers.csv
    python answers.py new_rows.csv answers.csv weights-new.npz     after learn.py

portable.py prepares the columns and writes the answers. The network in between is the one in network.py.
"""

import json
import sys
from pathlib import Path

import numpy as np
import torch

import network
import portable as pipeline
from check import HERE, load

MEMBERS, UNITS, LINK, RANGE = {members}, {units}, "{link}", {range}


class PyTorch:
    """Stands where the app has its own way of answering."""

    def __init__(self, weights):
        self.net = load(weights)

    def gives_range(self, model):
        return RANGE

    def predict(self, model, x, quick=False, whole=False):
        with torch.no_grad():
            said = torch.cat([self.net(part) for part in torch.tensor(np.array(x, dtype=float)).split(4096)])
        said = said.reshape(-1, MEMBERS, UNITS)
        said = {{"logit": torch.sigmoid, "log": torch.exp, "softmax": lambda s: s.softmax(-1)}}.get(LINK, lambda s: s)(said)
        said = said.mean(dim=1).numpy()
        if RANGE:
            said = np.sort(said, axis=1)
            return said if whole else said[:, 1]
        return said if LINK == "softmax" else said[:, 0]


if __name__ == "__main__":
    source, target = sys.argv[1:3]
    fitted = json.loads((HERE / "prepare.json").read_text(encoding="utf-8"))
    engine = PyTorch(sys.argv[3] if len(sys.argv) > 3 else HERE / "weights.npz")
    pipeline.network_engine = lambda: engine
    rows = pipeline.load_for_scoring(source, None, fitted["spec"], HERE / "steps.py")
    answers, _ = pipeline.predictions_table(fitted, rows, "both")
    pipeline.write_csv(answers, Path(target))
    print(f"{{answers.height:,}} answers are in {{target}}.")
'''

LEARN_SCRIPT = '''\
"""Goes on learning from the rows of a file that holds the target too, and keeps the new weights beside the old ones.

    python learn.py more_rows.csv

One row in five is left out to watch the error, and the weights of the best round are kept. This is a short script to
build on. When rows count differently, the file needs the column that says so, and rows are drawn as often as they count.
It leaves out what the app does more: folds, warm-up and a falling step size.
"""

import copy
import json
import sys

import numpy as np
import torch

import network
import portable as pipeline
from check import HERE, load

STEP_SIZE, DECAY, ROWS_AT_ONCE, ROUNDS, PATIENCE = {rate}, {decay}, {batch}, 100, 10

if __name__ == "__main__":
    fitted = json.loads((HERE / "prepare.json").read_text(encoding="utf-8"))
    spec, scale = fitted["spec"], fitted["model"].get("target")
    rows = pipeline.load_for_scoring(sys.argv[1], None, spec, HERE / "steps.py")
    source = pipeline.with_counts(pipeline.scan(sys.argv[1], None), spec)
    truth, counts = source.select(spec["target"]).collect()[spec["target"]], pipeline.weights_of(source, spec)
    if counts is None and spec.get("weight") and spec.get("learn_weight", True):
        needed = " and ".join(pipeline.counts_by(spec))
        sys.exit(f"The network learned rows by how much they count. The file needs {{needed}} for that.")
    counts = counts if spec.get("learn_weight", True) else None
    if len(truth) != rows.height:
        sys.exit("The table steps change the number of rows, so the target cannot be read beside them.")
    known = truth.is_not_null().to_numpy()
    y = pipeline.encode_target(truth.filter(truth.is_not_null()), spec)
    y = pipeline.to_scale(y, scale) if scale else y
    x = torch.tensor(np.array(pipeline.apply_prep(rows, fitted["prep"])[0], dtype=float)[known])
    y = torch.tensor(y, dtype={kind})
    counts = torch.ones(len(x)) if counts is None else torch.tensor(counts.to_numpy()[known])
    torch.manual_seed(1)
    places = torch.randperm(len(x))
    watched, learned = places[: len(x) // 5], places[len(x) // 5 :]

    net = load()
    change = torch.optim.AdamW([p for p in net.parameters() if p.requires_grad], lr=STEP_SIZE, weight_decay=DECAY)

    def error():
        net.eval()
        with torch.no_grad():
            said = net(x[watched])
            if len(counts.unique()) == 1:
                return network.loss(said, y[watched]).item()
            said = said.reshape(len(watched), -1, said.shape[1])  # the lines of each row, one for each member
            each = torch.stack([network.loss(one, y[at : at + 1]) for one, at in zip(said, watched, strict=True)])
            return ((each * counts[watched]).sum() / counts[watched].sum()).item()

    best, kept, waited = error(), copy.deepcopy(net.state_dict()), 0
    print(f"Before: {{best:.5g}}")
    for one in range(1, ROUNDS + 1):
        net.train()
        drawn = learned[torch.multinomial(counts[learned], len(learned), replacement=len(counts.unique()) > 1)]
        for part in drawn.split(ROWS_AT_ONCE):
            if len(part) > 1:
                change.zero_grad()
                network.loss(net(x[part]), y[part]).backward()
                torch.nn.utils.clip_grad_norm_(net.parameters(), 1.0)
                change.step()
        now, waited = error(), waited + 1
        if now < best:
            best, kept, waited = now, copy.deepcopy(net.state_dict()), 0
            print(f"Round {{one}}: {{best:.5g}}")
        if waited == PATIENCE:
            break
    np.savez(HERE / "weights-new.npz", **{{name: value.numpy() for name, value in kept.items()}})
    print("The new weights are in weights-new.npz.")
'''

README = """\
# {label} (run {run}) as PyTorch code

- `network.py`: the network, as a PyTorch module, and its loss.
- `weights.npz`: what it learned. `python check.py` loads it and shows that it answers like the run.
{more}
Needs Python 3.11 or later and `pip install numpy torch{also}`.
"""
FULL = """\
- `answers.py`: answers for a file with new rows, the same as in Ithax-ML: `python answers.py new_rows.csv answers.csv`
- `learn.py`: goes on learning from more rows, as a start for your own training script.
- `prepare.json` and `portable.py`: how the columns are prepared and how the answers are written.
"""
ALONE = """\
- The network takes columns that are prepared already. A comment in `network.py` names them in order. To repeat the \
whole forecast, export the run as a Python project.
"""


def write_pytorch(store: Any, run: dict, out: Path) -> list[str]:
    """The folder with the code, the weights and the scripts around them."""
    source, torch = store.path / "runs" / run["id"], _torch()
    fitted = _network_of(source, run)
    model, spec, code = fitted["model"], fitted["spec"], code_for(fitted)
    net, x = module_of(torch, fitted, code), made_up_rows(fitted)
    with torch.no_grad():
        said = net(torch.tensor(x)).numpy()
        _same(answers_of(torch, net, model)(torch.tensor(x)).numpy(), _ours(model, x), 1e-6)
    out.mkdir(parents=True)
    _write(out / "network.py", code)
    np.savez(out / "weights.npz", **state_of(model))
    np.savez(out / "check.npz", x=x, said=said)
    _write(out / "check.py", CHECK_SCRIPT)
    whole = run["task"] != "forecasting"
    if whole:
        filled = {
            "members": pn.members_of(model["steps"]),
            "units": model["steps"][-1]["out"][-1],
            "link": model["link"],
            "range": pn.gives_range(model),
        }
        _write(out / "answers.py", ANSWERS_SCRIPT.format(**filled))
        rate = float(spec["params"]["learning_rate"]) / 10  # it knows most already
        batch = model["learning"].get("batch_size") or 256
        kind = "torch.long" if model["link"] == "softmax" else "torch.double"
        decay = spec["params"]["weight_decay"]
        _write(out / "learn.py", LEARN_SCRIPT.format(rate=rate, decay=decay, batch=batch, kind=kind))
        bare = {k: v for k, v in model.items() if k not in ("steps", "inside", "learning", "device")}
        write_json(out / "prepare.json", {**fitted, "model": bare})
        shutil.copyfile(source / "portable.py", out / "portable.py")
        if (source / "steps.py").is_file():
            shutil.copyfile(source / "steps.py", out / "steps.py")
    also = " polars scikit-learn scipy threadpoolctl" if whole else ""
    words = {"label": run["label"], "run": run["id"], "more": FULL if whole else ALONE, "also": also}
    _write(out / "README.md", README.format(**words))
    return sorted(p.name for p in out.iterdir())


def _ours(model: dict, x: np.ndarray) -> np.ndarray:
    return pn.predict(model, x, whole=pn.gives_range(model))


def _write(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8", newline="\n")


# ---------------------------------------------------------------- as an ONNX file


def onnx_missing() -> str | None:
    """None when an ONNX file can be written, otherwise what to do."""
    if why := pn.installed():
        return why
    if importlib.util.find_spec("onnxscript") and importlib.util.find_spec("onnx"):
        return None
    return f"Writing an ONNX file needs onnxscript, which is not installed. {pn._how_to_install()}"


def write_onnx(store: Any, run: dict, out: Path) -> list[str]:
    """The network as one file, and beside it in words what goes in and what comes out."""
    if why := onnx_missing():
        raise PipelineError(why, "missing_package")
    import warnings

    import onnx
    import torch
    from onnx.reference import ReferenceEvaluator

    fitted = _network_of(store.path / "runs" / run["id"], run)
    model = fitted["model"]
    net = answers_of(torch, module_of(torch, fitted, code_for(fitted)), model).float()
    x = made_up_rows(fitted).astype(np.float32)
    out.mkdir(parents=True)
    path = out / "network.onnx"
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        torch.onnx.export(
            net,
            (torch.tensor(x),),
            str(path),
            dynamo=True,
            external_data=False,
            verbose=False,
            input_names=["columns"],
            output_names=["answer"],
            dynamic_shapes={"x": {0: torch.export.Dim("rows", min=1)}},
        )
    onnx.checker.check_model(str(path))
    reader = ReferenceEvaluator(str(path))
    for rows in (x, x[:1]):  # many rows and one alone
        [said] = reader.run(None, {"columns": rows})
        _same(said, _ours(model, rows), 1e-3)
    if fitted.get("prep"):
        columns = [
            {"name": i["name"], **({"label": True, "codes": i["codes"]} if i["label"] else {})}
            for i in pn.matrix_inputs(fitted["prep"])
        ]
    else:
        columns = [{"name": name} for name in _names(fitted)]
    about = {
        "run": run["id"],
        "label": run["label"],
        "input": {"name": "columns", "type": "float32", "shape": ["rows", model["width"]]},
        "columns": columns,
        "preparation": fitted.get("prep"),
        "output": {"name": "answer", "type": "float32", "means": _meaning(fitted)},
        "after": _after(fitted),
    }
    write_json(out / "network.json", about)
    after = "".join(f"\n- {line}" for line in about["after"])
    _write(
        out / "README.md",
        f"# {run['label']} (run {run['id']}) as an ONNX file\n\n`network.onnx` can be read by ONNX Runtime and many other "
        "programs. It holds the network alone. The columns have to be prepared first, as `network.json` says, in the "
        f"order that stands there.\n\nIt gives {about['output']['means']}."
        + (f"\n\nWhat the app does after that:\n{after}\n" if after else "\n"),
    )
    return sorted(p.name for p in out.iterdir())


def _names(fitted: dict) -> list[str]:
    """The columns that the network of a forecast reads, which are scaled already."""
    from . import portable_forecast as pf

    model = fitted["model"]
    names = model.get("columns") or []
    names = pf.washed_names(names, model["wash"]) if "wash" in model else names
    return names if len(names) == model["width"] else [f"column {i}" for i in range(model["width"])]


def _meaning(fitted: dict) -> str:
    model, spec = fitted["model"], fitted["spec"]
    if model["link"] == "softmax":
        seen = model.get("seen") or range(len(spec["classes"]))
        return "a chance for each of " + ", ".join(str(spec["classes"][i]) for i in seen)
    if model["link"] == "logit":
        return f"the chance of {spec['classes'][1]}"
    if spec["task"] == "forecasting":
        return "the forecast on the scale it learned on, not yet turned back to the units of the target"
    if pn.gives_range(model):
        return f"three values of {spec['target']}: low, middle and high"
    return f"the value of {spec['target']}"


def _after(fitted: dict) -> list[str]:
    """What the app does with the answers of the network, which the file leaves out."""
    model, spec, out = fitted["model"], fitted["spec"], []
    if core.expected_of(fitted):
        out.append(
            "A row with a category that was expected but had no training rows is asked once for each category that stands "
            "in for it, and the answers are mixed by their shares: `expected` in the preparation says which"
            + (", on the scale of the log-odds" if model["link"] == "logit" else "")
            + "."
        )
    if model.get("chances"):
        out.append(f"It corrects the chances: {json.dumps(model['chances'])}")
    if spec.get("log_target"):
        out.append("The network learned log(1 + target). The app takes exp(answer) - 1.")
    if target := model.get("target"):
        words = core.SCALE_WORDS[target["scale"]]
        out.append(f"The network learned the target on another scale ({words}): {json.dumps(target)}")
    return out
