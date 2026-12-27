"""Smooth curves for how long something lasts: Weibull and log-normal, by maximum likelihood.

Both say that the logarithm of the time has one fixed shape, moved and stretched. Rows that were only watched for a
while count with the chance of lasting longer than that, and rows that came into view later only from then on."""

from __future__ import annotations

import math

import numpy as np
import scipy

from .portable import PipelineError
from .stats import _check, show

KINDS = {"weibull": "Weibull", "lognormal": "log-normal"}
LEAST = 5  # events in a group for a curve of its own
SHARES = (0.1, 0.5)
AHEAD = 1.5  # how far the curve is drawn, in times of the longest time watched
MOST_AHEAD = 10  # and how far it may be asked


def _left(kind: str, z: np.ndarray) -> np.ndarray:
    """The logarithm of the share that is left."""
    return -np.exp(np.minimum(z, 700)) if kind == "weibull" else scipy.stats.norm.logsf(z)


def _falls(kind: str, z: np.ndarray) -> np.ndarray:
    """How fast `_left` falls."""
    if kind == "weibull":
        return -np.exp(np.minimum(z, 700))
    return -np.exp(scipy.stats.norm.logpdf(z) - scipy.stats.norm.logsf(z))


def fit(kind: str, time: np.ndarray, status: np.ndarray, came: np.ndarray | None = None) -> dict:
    """The middle and the width of the logarithm of the time, how sure they are, and how likely they make the rows."""
    logs, late = np.log(time), None
    if came is not None and (came > 0).any():
        late = np.log(came[came > 0])
    done = status == 1
    events = int(done.sum())

    def worth(p: np.ndarray) -> tuple[float, np.ndarray]:
        """Minus the log-likelihood, and its slopes."""
        middle, width = p[0], math.exp(p[1])
        z = (logs - middle) / width
        dense = z - np.exp(np.minimum(z, 700)) if kind == "weibull" else scipy.stats.norm.logpdf(z)
        value = dense[done].sum() - events * p[1] - logs[done].sum() + _left(kind, z[~done]).sum()
        slope = np.where(done, 1 - np.exp(np.minimum(z, 700)) if kind == "weibull" else -z, _falls(kind, z))
        by = np.array([-slope.sum() / width, -(slope * z).sum() - events])
        if late is not None:
            z = (late - middle) / width
            value -= _left(kind, z).sum()
            fall = _falls(kind, z)
            by += np.array([fall.sum() / width, (fall * z).sum()])
        return -float(value), -by

    begin = np.array([logs[done].mean(), math.log(max(float(logs[done].std()), 0.05))])
    found = scipy.optimize.minimize(worth, begin, jac=True, method="L-BFGS-B", options={"maxiter": 500})
    p = found.x
    for _ in range(20):  # a few exact steps to the top, so that the figures do not depend on where it began
        steps = 1e-5
        bend = np.array([(worth(p + d)[1] - worth(p - d)[1]) / (2 * steps) for d in np.eye(2) * steps])
        bend = (bend + bend.T) / 2
        if not np.isfinite(bend).all() or np.linalg.eigvalsh(bend)[0] <= 0:
            raise ValueError("no top")
        move = np.linalg.solve(bend, worth(p)[1])
        p = p - move
        if np.abs(move).max() < 1e-10:
            break
    return {"kind": kind, "p": p, "covariance": np.linalg.inv(bend), "likelihood": -worth(p)[0]}


def left_at(one: dict, times: np.ndarray, begin: float = 0.0) -> np.ndarray:
    """The share that is left at each time. With `begin`, of the rows that got that far."""
    middle, width = one["p"][0], math.exp(one["p"][1])
    with np.errstate(divide="ignore"):
        share = _left(one["kind"], (np.log(times) - middle) / width)
        if begin > 0:
            share = np.minimum(share - _left(one["kind"], np.array((math.log(begin) - middle) / width)), 0.0)
    return np.exp(share)


def _time_of(one: dict, share: np.ndarray | float, begin: float = 0.0) -> np.ndarray:
    """The time by which it has happened for this share."""
    left = 1 - np.asarray(share, float)
    if begin > 0:
        left = left * left_at(one, np.array(begin))
    z = np.log(-np.log(left)) if one["kind"] == "weibull" else scipy.stats.norm.isf(left)
    return np.exp(one["p"][0] + math.exp(one["p"][1]) * z)


def _with_range(one: dict, value) -> dict:
    """A figure of the curve on the scale of its logarithm, with its 95% range."""
    p, tiny = one["p"], 1e-5
    middle = math.log(value(one))
    slope = np.array(
        [
            (math.log(value({**one, "p": p + d})) - math.log(value({**one, "p": p - d}))) / (2 * tiny)
            for d in np.eye(2) * tiny
        ]
    )
    error = math.sqrt(slope @ one["covariance"] @ slope)
    return {
        "value": math.exp(middle),
        "interval": [math.exp(middle - 1.96 * error), math.exp(min(middle + 1.96 * error, 700))],
    }


def smooth(
    kind: str,
    curves: list[dict],
    parts: list[tuple[np.ndarray, np.ndarray, np.ndarray | None]],
    at: float,
    begin: float = 0.0,
) -> tuple[dict, list[dict]]:
    """A smooth curve for each group, all of the same kind. `best` takes the one that makes the rows more likely.
    Gives what to add to the answer, and what to know."""
    if kind not in ("best", *KINDS):
        raise PipelineError(f"smooth must be best, {' or '.join(KINDS)}.", "usage")
    checks, ready = [], []
    for time, status, came in parts:
        if (zero := time <= 0).any():
            # The logarithm of 0 does not exist. Something that failed at once lasted less than the smallest step.
            small = float(time[time > 0].min()) / 2 if (time > 0).any() else 1.0
            time = np.where(zero, small, time)
            checks.append(
                _check(
                    "times of 0", False, f"{int(zero.sum()):,} rows with a time of 0 count as {show(small)}."
                )
            )
        ready.append((time, status, None if came is None else np.maximum(came, 0.0)))
    fits, why = {}, []
    for name in KINDS:
        fits[name] = []
        for curve, (time, status, came) in zip(curves, ready, strict=True):
            whose = f" of {curve['group']}" if curve["group"] else ""
            if curve["events"] < LEAST or len(np.unique(time[status == 1])) < 2:
                fits[name].append(None)
                why.append(f"The smooth curve{whose} needs at least {LEAST} rows where it happened.")
                continue
            try:
                fits[name].append(fit(name, time, status, came))
            except (ValueError, np.linalg.LinAlgError):
                fits[name].append(None)
                why.append(f"No {KINDS[name]} curve fits the rows{whose}.")
    worth = {n: sum(f["likelihood"] for f in found) if all(found) else -math.inf for n, found in fits.items()}
    if not any(any(found) for found in fits.values()):
        raise PipelineError(why[0], "too_few")
    checks += [_check("smooth curve", False, text) for text in dict.fromkeys(why)]
    chosen = max(worth, key=worth.get) if kind == "best" else kind
    if not any(fits[chosen]):
        raise PipelineError(why[-1], "too_few")
    other = next(n for n in KINDS if n != chosen)
    out = {"kind": chosen, "label": KINDS[chosen], "asked": kind, "at": at, "groups": []}
    for curve, mine, second in zip(curves, fits[chosen], fits[other], strict=True):
        if mine is None:
            out["groups"].append(None)
            continue
        longest = max(at, AHEAD * curve["until"])
        times = np.unique(np.append(np.linspace(begin, longest, 161), [curve["until"], at]))
        width = math.exp(mine["p"][1])
        one = {
            "group": curve["group"],
            "times": times.tolist(),
            "share": left_at(mine, times, begin).tolist(),
            "until": curve["until"],
            "likelihood": mine["likelihood"],
            "by": [{"share": s, **_with_range(mine, lambda f, s=s: _time_of(f, s, begin))} for s in SHARES],
            "at": 1 - float(left_at(mine, np.array([at]), begin)[0]),
            "other": None if second is None else 1 - float(left_at(second, np.array([at]), begin)[0]),
        }
        if chosen == "weibull":
            one["shape"] = _with_range(mine, lambda f: math.exp(-f["p"][1]))
            one["scale"] = _with_range(mine, lambda f: math.exp(f["p"][0]))
        else:
            one |= {"middle": float(mine["p"][0]), "width": width}
        steps, seen = np.array(curve["times"]), np.array(curve["share"])
        low, high = np.array(curve["low"]), np.array(curve["high"])
        said = left_at(mine, steps, begin)
        inner = (seen > 0) & (seen < 1)
        one["fits"] = {
            "said": _time_of(mine, 1 - seen[inner], begin).tolist(),
            "observed": steps[inner].tolist(),
        }
        out_of = inner & ((said < low) | (said > high))
        if out_of.sum() > 0.1 * max(inner.sum(), 1):
            whose = f" of {curve['group']}" if curve["group"] else ""
            first, last = steps[out_of][[0, -1]]
            checks.append(
                _check(
                    "the smooth curve fits",
                    False,
                    f"The smooth curve{whose} leaves the 95% range of the steps between {show(float(first))} and "
                    f"{show(float(last))}. Something else is going on there, so do not read figures from it.",
                )
            )
        out["groups"].append(one)
    beyond = [o for o in out["groups"] if o and at > o["until"]]
    apart = [o for o in beyond if o["other"] is not None and abs(o["other"] - o["at"]) >= 0.05]
    if beyond:
        text = f"Nobody was watched up to {show(at)}, so the share by then rests on the curve alone."
        if apart:
            one = max(apart, key=lambda o: abs(o["other"] - o["at"]))
            text += (
                f" A {KINDS[other]} curve says {one['other']:.0%} where this one says {one['at']:.0%}"
                f"{' for ' + one['group'] if one['group'] else ''}."
            )
        checks.append(_check("beyond the time watched", False, text))
    return out, checks


def in_words(found: dict) -> str:
    """Such as: It happens more often with time (shape 1.72, 95% range 1.0 to 3.0); 10% by 164."""
    known = [o for o in found["groups"] if o]
    said = []
    for one in known[:6]:
        front = f"For {one['group']}: it" if one["group"] else "It"
        if found["kind"] == "weibull":
            low, high = one["shape"]["interval"]
            how = f"{'more' if one['shape']['value'] >= 1 else 'less'} and "
            how += f"{'more' if one['shape']['value'] >= 1 else 'less'} often as time goes on"
            what = (
                f"happens {how}" if low > 1 or high < 1 else f"seems to happen {how}, but this can be chance"
            )
            what += f" (shape {one['shape']['value']:.3g}, {low:.3g} to {high:.3g})"
        else:
            what = "happens more often at first and less often later"
        tenth = show(float(f"{one['by'][0]['value']:.3g}"))
        said.append(f"{front} {what}. It has happened for 10% by {tenth}.")
        if one["at"] and found["at"] > one["until"]:
            said[-1] += f" By {show(found['at'])}, the smooth curve says {one['at']:.0%}."
    return " ".join(said)


def code(kind: str, late: bool) -> str:
    """Code that fits the same curve with SciPy. It uses `time` and `happened`, and `came` for rows that came later."""
    zero = "    time = np.where(time > 0, time, time[time > 0].min() / 2)\n"
    name = "weibull_min" if kind == "weibull" else "lognorm"
    if not late:
        return (
            f"def smooth(time, happened):  # {KINDS[kind]}: shape, 0, scale\n{zero}"
            "    data = stats.CensoredData.right_censored(time, happened == 0)\n"
            f"    return stats.{name}.fit(data, floc=0)\n"
        )
    return (
        f"def smooth(time, happened, came):  # {KINDS[kind]}: shape and scale\n{zero}"
        "    def worth(p):\n"
        f"        curve, late = stats.{name}(np.exp(p[0]), scale=np.exp(p[1])), came > 0\n"
        "        return -(np.where(happened == 1, curve.logpdf(time), curve.logsf(time)).sum() - curve.logsf(came[late]).sum())\n"
        "    begin = [0.0, np.log(time.mean())]\n"
        "    return np.exp(optimize.minimize(worth, begin, method='Nelder-Mead', options={'xatol': 1e-9, 'fatol': 1e-9}).x)\n"
    )
