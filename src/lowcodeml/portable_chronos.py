"""The answers of Chronos-3, a forecaster that learned from made-up series before it ever saw yours, with NumPy alone.

After chronos-forecasting 3.0.0, https://github.com/amazon-science/chronos-forecasting
Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved. Licensed under the Apache License, Version 2.0.
Changed: written anew in NumPy, only for forecasts of numbers. Descriptions in words, totals and the second pass with
turned signs are left out.

The weights are a file of plain numbers beside this one or in the folder of the app. A model that uses them holds their
checksum, and another file is refused. This file is copied into runs, so it must stand on its own."""

from __future__ import annotations

import hashlib
import json
import math
import threading
from pathlib import Path
from statistics import NormalDist
from typing import Any

import numpy as np

WEIGHTS, LICENCE = "chronos.safetensors", "chronos-licence.txt"
PLACES: list[Path] = [Path(__file__).resolve().parent]  # folders to look in; the app adds its own
MOST_AHEAD = 1024  # periods
ROWS = 25  # series at a time, which keeps the memory below about 0.5 GB
FRONT = 3  # the lines before the past: two for words, which stay empty, and one about the size of the numbers
SMALL = 1e-3
KINDS = {"F16": np.float16, "F32": np.float32}

_read: dict[str, dict[str, np.ndarray]] = {}
_lock = threading.Lock()


class NoWeights(ValueError):
    """The weights are not here, or they are not the ones that the model was made with."""


def checksum(path: Path) -> str:
    with open(path, "rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def find(sha256: str) -> Path | None:
    """The file with these weights. The checksum is worked out anew for each program that starts."""
    return next((p for f in PLACES if (p := f / WEIGHTS).is_file() and checksum(p) == sha256), None)


def weights(sha256: str) -> dict[str, np.ndarray]:
    with _lock:
        if sha256 not in _read:
            path = find(sha256)
            if path is None:
                there = [str(f / WEIGHTS) for f in PLACES if (f / WEIGHTS).is_file()]
                raise NoWeights(
                    f"{there[0]} was changed, so it is not used. Remove it and get it again."
                    if there
                    else f"The weights of the pretrained model are missing ({WEIGHTS})."
                )
            _read[sha256] = load(path)
        return _read[sha256]


def load(path: Path) -> dict[str, np.ndarray]:
    """Read a safetensors file: 8 bytes of length, a JSON header, then plain numbers. Nothing in it can run."""
    out, size = {}, path.stat().st_size
    with open(path, "rb") as handle:
        length = int.from_bytes(handle.read(8), "little")
        if not 0 < length < min(size, 10_000_000):
            raise NoWeights(f"{path} is not a file with weights.")
        head = json.loads(handle.read(length))
        start = handle.tell()
        for name, at in head.items():
            if name == "__metadata__" or name.startswith("aggregation_head."):
                continue
            first, last = at["data_offsets"]
            handle.seek(start + first)
            values = np.frombuffer(handle.read(last - first), KINDS[at["dtype"]])
            out[name] = values.reshape(at["shape"]).astype(np.float32)
    return out


# ---------------------------------------------------------------- the parts of the network


def _silu(x: np.ndarray) -> np.ndarray:
    return x / (1 + np.exp(-np.clip(x, -80, 80)))


def _scaled(x: np.ndarray, gain: np.ndarray, small: float) -> np.ndarray:
    return x / np.sqrt((x * x).mean(-1, keepdims=True) + small) * gain


def _layer(w: dict, name: str, x: np.ndarray) -> np.ndarray:
    return x @ w[f"{name}.weight"].T + w[f"{name}.bias"]


def _block(w: dict, name: str, x: np.ndarray) -> np.ndarray:
    bent = _silu(_layer(w, f"{name}.hidden_layer", x))
    return _layer(w, f"{name}.output_layer", bent) + _layer(w, f"{name}.residual_layer", x)


def _turn(x: np.ndarray, cos: np.ndarray, sin: np.ndarray) -> np.ndarray:
    a, b = np.split(x, 2, axis=-1)
    return np.concatenate([a * cos - b * sin, b * cos + a * sin], -1)


def _look(q: np.ndarray, k: np.ndarray, v: np.ndarray, hidden: np.ndarray) -> np.ndarray:
    near = np.where(hidden, -np.inf, q @ np.swapaxes(k, -1, -2))
    near = np.exp(near - near.max(-1, keepdims=True))
    return near / near.sum(-1, keepdims=True) @ v


def _about(loc: np.ndarray, scale: np.ndarray, x: np.ndarray) -> np.ndarray:
    """What the size of the numbers was: level, spread, and the spread of the latest half, quarter and eighth."""
    unit = np.maximum(scale, SMALL)
    spreads = np.zeros((len(x), 7), np.float32)
    for row, line in enumerate(x):
        known = np.isfinite(line)
        length = len(line) - int(known.argmax()) if known.any() else 0
        at = 0
        for share in (1.0, 0.5, 0.25, 0.125):
            count = math.floor(length * share)
            part = line[len(line) - count :]
            part = part[np.isfinite(part)]
            if len(part) > 1:
                low, high = np.quantile(part, [0.25, 0.75])
                found = [high - low] if share == 1 else [part.std(), high - low]
                spreads[row, at : at + len(found)] = found
            at += 1 if share == 1 else 2
    parts = [
        np.arcsinh(loc / unit),
        np.sign(loc) * np.log1p(np.abs(loc)),
        np.log(unit),
        (scale < SMALL).astype(np.float32),
        np.log(np.maximum(spreads / unit, SMALL)),
    ]
    return np.concatenate(parts, -1)


def _gain(count: np.ndarray, usual: float) -> np.ndarray:
    """Attention over more lines is made sharper."""
    return 1 + np.log(np.maximum(count, 1) / usual) / math.log(usual)


# ---------------------------------------------------------------- the network


def quantiles(
    w: dict,
    config: dict,
    past: np.ndarray,
    patches: int,
    ahead: np.ndarray | None = None,
    together: bool = False,
) -> np.ndarray:
    """Every level for each series and period: (series, levels, patches x periods in a patch).

    `past` has a line per series, with NaN where nothing is known, `ahead` what is known in advance of the same lines.
    With `together` the lines read each other: a series and the columns that go with it."""
    size, small = config["patch"], config["small"]
    heads, wide, layers = config["heads"], config["head_size"], config["layers"]
    x = past.astype(np.float32)
    rows, seen = len(x), ~np.isnan(x)

    # Each line is moved to average 0 and spread 1, and large values are pulled in.
    count = np.maximum(seen.sum(1, keepdims=True), 1)
    loc = np.where(seen, x, 0).sum(1, keepdims=True) / count
    scale = np.sqrt((np.where(seen, x - loc, 0) ** 2).sum(1, keepdims=True) / count)
    scale = np.where(seen.any(1, keepdims=True), scale, 1)
    high = np.where(seen, x, -np.inf).max(1, keepdims=True)
    still = high == np.where(seen, x, np.inf).min(1, keepdims=True)
    loc = np.where(still, high, loc)
    scale = np.where(still | (scale == 0), 1e-5, scale)

    # The past and the periods ahead, cut into patches: when, how much, and whether it is known.
    pad = -x.shape[1] % size
    values = np.pad(np.where(seen, np.arcsinh((np.nan_to_num(x) - loc) / scale), 0), ((0, 0), (pad, 0)))
    known = np.pad(seen, ((0, 0), (pad, 0))).astype(np.float32)
    lines = values.shape[1] // size

    def when(first: int, number: int) -> np.ndarray:
        moments = (np.arange(first, first + number * size) / config["time_scale"]).reshape(number, size)
        return np.broadcast_to(moments, (rows, number, size))

    later, told = np.zeros((2, rows, patches * size), np.float32)
    if ahead is not None:
        there = ~np.isnan(ahead)
        later[:, : ahead.shape[1]] = np.where(there, np.arcsinh((np.nan_to_num(ahead) - loc) / scale), 0)
        told[:, : ahead.shape[1]] = there
    cut = lambda a, number: a.reshape(rows, number, size)  # noqa: E731
    before = np.concatenate([when(-lines * size, lines), cut(values, lines), cut(known, lines)], -1)
    after = np.concatenate([when(0, patches), cut(later, patches), cut(told, patches)], -1)

    used = cut(known, lines).sum(-1) > 0
    one = (rows, 1, config["width"])
    no_words = np.broadcast_to(w["text.sentinel.weight"][None], one)
    h = np.concatenate(
        [
            no_words,
            no_words,
            _block(w, "frame.mlp", _about(loc, scale, x).astype(np.float32))[:, None],
            _block(w, "input_patch_embedding", before.astype(np.float32)),
            np.broadcast_to(w["shared.weight"][1], one),
            _block(w, "input_patch_embedding", after.astype(np.float32)),
        ],
        1,
    )
    total = h.shape[1]
    keep = np.concatenate([np.ones((rows, FRONT), bool), used, np.ones((rows, 1 + patches), bool)], 1)

    # Attention tells places apart by turning the numbers. The lines in front count as one place before the past.
    first = np.where(used.any(1), used.argmax(1), lines - 1 if not together or not used.any() else 10**9)
    if together:
        first = np.full(rows, first.min())
    place = np.concatenate(
        [
            np.repeat((first - 1)[:, None], FRONT, 1),
            np.broadcast_to(np.arange(total - FRONT), (rows, total - FRONT)),
        ],
        1,
    )
    speed = 1.0 / config["turns"] ** (np.arange(0, wide, 2) / wide)
    on_time = speed.copy()
    on_time[1::2] = 0
    angle = place[:, None, :, None] * on_time
    cos, sin = np.cos(angle).astype(np.float32), np.sin(angle).astype(np.float32)
    over_time = _gain(keep[:, : total - patches].sum(1), config["usual_lines"])
    over_rows = _gain(keep.sum(0), config["usual_rows"])

    def split(a: np.ndarray) -> np.ndarray:
        return a.reshape(*a.shape[:-1], heads, wide).swapaxes(-2, -3)

    def join(a: np.ndarray) -> np.ndarray:
        a = a.swapaxes(1, 2)
        return a.reshape(*a.shape[:2], heads * wide)

    for i in range(layers):
        final, entry = i == layers - 1, h  # the last layer only works out the periods ahead
        # Every line looks along its own time.
        name = f"encoder.block.{i}.layer.0"
        s = f"{name}.self_attention"
        u = _scaled(h, w[f"{name}.layer_norm.weight"], small)
        q = _scaled(split(u @ w[f"{s}.q.weight"].T), w[f"{s}.q_norm.weight"], small)
        q = q * (over_time[:, None] * w[f"{s}.logn_gain"])[:, :, None, None]
        k = _scaled(split(u @ w[f"{s}.k.weight"].T), w[f"{s}.k_norm.weight"], small)
        q, k = _turn(q, cos, sin), _turn(k, cos, sin)
        if final:
            q, h = q[:, :, -patches:], h[:, -patches:]
        seen_ = _look(q, k, split(u @ w[f"{s}.v.weight"].T), ~keep[:, None, None, :])
        h = h + join(seen_) @ w[f"{s}.o.weight"].T

        # Then the lines look at each other, or each at itself alone.
        name = f"encoder.block.{i}.layer.1"
        s = f"{name}.self_attention"
        u = _scaled(h, w[f"{name}.layer_norm.weight"], small)
        if together:
            source = (entry if final else h)[:, FRONT : FRONT + lines]
            turned = _apart(w[f"{name}.series_rope.signal"], source, used, speed, small)
            across = u.swapaxes(0, 1)  # time, lines, numbers
            q = _scaled(split(across @ w[f"{s}.q.weight"].T), w[f"{s}.q_norm.weight"], small)
            q = (
                q
                * ((over_rows[-patches:] if final else over_rows)[:, None] * w[f"{s}.logn_gain"])[
                    :, :, None, None
                ]
            )
            k = _scaled(split(across @ w[f"{s}.k.weight"].T), w[f"{s}.k_norm.weight"], small)
            of_q, of_k = _turn(q, *turned), _turn(k, *turned)
            if not final:
                of_q[:FRONT], of_k[:FRONT] = q[:FRONT], k[:FRONT]
            hidden = ~(keep[:, -patches:] if final else keep).T[:, None, None, :]
            seen_ = _look(of_q, of_k, split(across @ w[f"{s}.v.weight"].T), hidden)
            h = h + (join(seen_) @ w[f"{s}.o.weight"].T).swapaxes(0, 1)
        else:
            h = h + u @ w[f"{s}.v.weight"].T @ w[f"{s}.o.weight"].T

        name = f"encoder.block.{i}.layer.2"
        u = _scaled(h, w[f"{name}.layer_norm.weight"], small)
        h = h + _silu(u @ w[f"{name}.mlp.wi.weight"].T) @ w[f"{name}.mlp.wo.weight"].T

    h = _scaled(h, w["encoder.final_layer_norm.weight"], small)
    out = _levels(_block(w, "output_patch_embedding", h), config["levels"], rows, patches, size)
    return np.maximum.accumulate(np.sinh(out) * scale[:, :, None] + loc[:, :, None], axis=1)


def _apart(
    signal: np.ndarray, source: np.ndarray, used: np.ndarray, speed: np.ndarray, small: float
) -> tuple[np.ndarray, np.ndarray]:
    """The turns that tell one line from another, found from what is in it, so that their order does not count."""
    loud = source @ signal.T / np.sqrt((source**2).mean(-1, keepdims=True) + small) * used[:, :, None]
    lines = source.shape[1]
    clock = (np.arange(lines) - lines)[:, None] * speed
    count = np.maximum(used.sum(1), 1)[:, None, None]
    real = 1 + loud.swapaxes(1, 2) @ np.cos(clock) / count
    other = -(loud.swapaxes(1, 2) @ np.sin(clock)) / count
    size = np.sqrt(real**2 + other**2)
    cos = np.where(size > 0, real / np.maximum(size, 1e-30), 1)
    sin = other / np.maximum(size, 1e-30)
    cos[..., 0::2], sin[..., 0::2] = 1, 0
    return tuple(a.swapaxes(0, 1)[None].astype(np.float32) for a in (cos, sin))


def _levels(raw: np.ndarray, levels: list[float], rows: int, patches: int, size: int) -> np.ndarray:
    """The network gives the middle, and how far each level lies from the one next to it, never below 0."""
    raw = raw.reshape(rows, patches, len(levels), size)
    middle = levels.index(0.5)
    gaps = np.diff([NormalDist().inv_cdf(q) for q in levels]) / math.log(2)
    step = np.logaddexp(0, raw)
    out = np.zeros_like(raw)
    out[:, :, middle] = raw[:, :, middle]
    for j in range(middle + 1, len(levels)):
        out[:, :, j] = out[:, :, j - 1] + step[:, :, j] * gaps[j - 1]
    for j in range(middle - 1, -1, -1):
        out[:, :, j] = out[:, :, j + 1] - step[:, :, j] * gaps[j]
    return out.transpose(0, 2, 1, 3).reshape(rows, len(levels), -1)


# ---------------------------------------------------------------- forecasts


def at_level(values: np.ndarray, levels: list[float], level: float) -> np.ndarray:
    """One level of `quantiles`. Between two levels that the network knows, a straight line."""
    upper = int(np.searchsorted(levels, level))
    if upper == 0 or abs(levels[min(upper, len(levels) - 1)] - level) < 1e-12 or upper == len(levels):
        return values[:, min(upper, len(levels) - 1)]
    share = (level - levels[upper - 1]) / (levels[upper] - levels[upper - 1])
    return (1 - share) * values[:, upper - 1] + share * values[:, upper]


def forecast(model: dict, y: np.ndarray, horizon: int, level: float, beside: Any = None) -> np.ndarray:
    """The next periods of each series. `beside(i)` gives the columns that go with series i, as lines over the past and the
    periods ahead, or None. A series without any is read together with nothing, so other series never change its answer."""
    w, config = weights(model["sha256"]), model["config"]
    patches = -(-horizon // config["patch"])
    past = y[:, -model["lags"] :]
    out = np.empty((len(y), horizon))
    alone = []
    for i in range(len(y)):
        lines = beside(i) if beside else None
        if lines is None or not len(lines):
            alone.append(i)
            continue
        there = past.shape[1]
        both = np.vstack([past[i : i + 1], lines[:, -there - horizon : -horizon]])
        ahead = np.vstack([np.full((1, horizon), np.nan), lines[:, -horizon:]])
        found = quantiles(w, config, both, patches, ahead, together=True)[:1]
        out[i] = at_level(found, config["levels"], level)[:, :horizon]
    for first in range(0, len(alone), ROWS):
        some = alone[first : first + ROWS]
        found = quantiles(w, config, past[some], patches)
        out[some] = at_level(found, config["levels"], level)[:, :horizon]
    return out
