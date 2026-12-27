"""A file with the parts of the pretrained forecaster, much smaller and full of random numbers.

It forecasts nothing sensible. It shows that every step of the app works, without downloading anything."""

import json
from pathlib import Path

import numpy as np

CONFIG = {
    "patch": 16, "width": 24, "heads": 2, "head_size": 8, "layers": 2, "small": 1e-6, "turns": 10_000.0,
    "time_scale": 8192, "usual_lines": 129, "usual_rows": 16, "levels": [0.01, 0.1, 0.25, 0.5, 0.75, 0.9, 0.99],
}  # fmt: skip


def parts(config: dict, seed: int = 0) -> dict[str, np.ndarray]:
    wide, size = config["width"], config["patch"]
    inner, ways = config["heads"] * config["head_size"], config["head_size"]
    draw = np.random.default_rng(seed)
    out = {
        "shared.weight": (2, wide),
        "text.sentinel.weight": (1, wide),
        "encoder.final_layer_norm.weight": (wide,),
    }
    blocks = (
        ("frame.mlp", 11, wide),
        ("input_patch_embedding", 3 * size, wide),
        ("output_patch_embedding", wide, len(config["levels"]) * size),
    )
    for name, into, to in blocks:
        for layer, a, b in (("hidden", into, 2 * wide), ("output", 2 * wide, to), ("residual", into, to)):
            out |= {f"{name}.{layer}_layer.weight": (b, a), f"{name}.{layer}_layer.bias": (b,)}
    for i in range(config["layers"]):
        for j in (0, 1):
            name = f"encoder.block.{i}.layer.{j}"
            out[f"{name}.layer_norm.weight"] = (wide,)
            out |= {f"{name}.self_attention.{k}.weight": (inner, wide) for k in "qkv"}
            out[f"{name}.self_attention.o.weight"] = (wide, inner)
            out |= {f"{name}.self_attention.{k}_norm.weight": (ways,) for k in "qk"}
            out[f"{name}.self_attention.logn_gain"] = (config["heads"],)
        out[f"encoder.block.{i}.layer.1.series_rope.signal"] = (config["heads"], wide)
        name = f"encoder.block.{i}.layer.2"
        out[f"{name}.layer_norm.weight"] = (wide,)
        out |= {f"{name}.mlp.wi.weight": (2 * wide, wide), f"{name}.mlp.wo.weight": (wide, 2 * wide)}
    loud = lambda name: 1 if "norm" in name or "gain" in name else 0  # noqa: E731
    return {k: draw.normal(loud(k), 0.15, shape).astype(np.float16) for k, shape in out.items()}


def write(path: Path, config: dict = CONFIG, seed: int = 0) -> Path:
    head, body = {}, b""
    for name, values in parts(config, seed).items():
        head[name] = {
            "dtype": "F16",
            "shape": values.shape,
            "data_offsets": [len(body), len(body) + values.nbytes],
        }
        body += values.tobytes()
    top = json.dumps(head).encode()
    path.write_bytes(len(top).to_bytes(8, "little") + top + body)
    return path
