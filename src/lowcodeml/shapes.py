"""The numbers behind charts of shapes: density curves, violins, single rows in lanes, cumulative curves, trend lines
and contour lines.

All rows count. A browser gets a few hundred places of each curve, so a large table is as quick to draw as a small one.
"""

from __future__ import annotations

import math

import numpy as np
import polars as pl
import scipy

from . import charts
from .explore import doubts, filtered, groups_of, scatter, with_parts
from .portable import PipelineError
from .project import Store
from .stats import LEVEL, show

PLACES = 512  # of a curve while it is worked out
DRAWN = 128  # and when it is drawn
DIFFERENT = 5  # fewer different values make no curve
FEW = 20  # rows of a group below which its rows say more than a shape
RUG = 200
LANES = {"violin": 12, "ridges": 30, "strip": 15, "swarm": 15}
GRID = 100  # of the contour lines, along each side
ENCLOSED = (0.5, 0.8, 0.95)
MOST_SMOOTHED = 100_000


def _smoothing(value: float | None) -> float:
    value = 1.0 if value is None else value
    if not isinstance(value, int | float) or not 0.1 <= value <= 10:
        raise PipelineError("Smoothing must be a number from 0.1 to 10; 1 is the usual one.")
    return float(value)


def _width(values: np.ndarray, smoothing: float) -> float:
    """How far each row reaches: Silverman's rule, which a few far values cannot spoil."""
    sd = float(values.std(ddof=1))
    low, high = np.quantile(values, (0.25, 0.75))
    spread = min(sd, (high - low) / 1.34) or sd
    return 0.9 * spread * len(values) ** -0.2 * smoothing


def density_of(
    values: np.ndarray, low: float, high: float, smoothing: float = 1, mirrored: bool = True
) -> np.ndarray:
    """The density of the values at 512 places from `low` to `high`. What the smoothing carries beyond the first and
    the last value is mirrored back, because no row lies there."""
    step = (high - low) / (PLACES - 1)
    at = (values - low) / step
    left = np.clip(np.floor(at).astype(int), 0, PLACES - 2)
    part = at - left
    counts = np.bincount(left, 1 - part, PLACES) + np.bincount(left + 1, part, PLACES)
    width = max(_width(values, smoothing), step / 2)
    offsets = np.arange(-(PLACES - 1), PLACES) * step
    kernel = np.exp(-0.5 * (offsets / width) ** 2) / (width * math.sqrt(2 * math.pi) * len(values))
    wide = np.maximum(scipy.signal.fftconvolve(counts, kernel), 0)  # reaches as far again on both sides
    if not mirrored:
        return wide[PLACES - 1 : 2 * PLACES - 1]
    first, last = (PLACES - 1 + round((v - low) / step) for v in (values.min(), values.max()))
    out = np.zeros_like(wide)
    out[first : last + 1] = wide[first : last + 1]
    before, after = wide[:first][::-1], wide[last + 1 :]
    for tail, inwards in ((before, range(first + 1, last + 1)), (after, range(last - 1, first - 1, -1))):
        k = min(len(tail), len(inwards))
        out[list(inwards)[:k]] += tail[:k]
    out[[first, last]] *= 2  # each end is its own mirror image
    return out[PLACES - 1 : 2 * PLACES - 1]


def _numbers(store: Store, table: str, column: str, by: str | None, where: str | None):
    lf, scope = filtered(store, table, where, names=[by])
    lf = with_parts(lf, [by])
    schema = lf.collect_schema()
    charts._number(schema, column)
    if by == column:
        raise PipelineError("Choose another column for the groups than the one with the values.")
    names = [column, *([charts._label(schema, by)] if by else [])]
    lf, scope = groups_of(store, table, lf, scope, [by], column)
    df = lf.select(names).filter(charts._finite(schema, column)).collect(engine="streaming")
    if not df.height:
        raise PipelineError(f"{column} has no values in these rows.", "empty")
    out = {
        "column": column,
        "by": by,
        "used": df.height,
        "blank": scope["total"] - df.height,
        "notes": [],
        "scope": scope,
        "doubt": doubts(lf, names),
    }
    return df.with_columns(pl.col(column).cast(pl.Float64)), out


def _largest(
    df: pl.DataFrame, column: str, by: str | None, most: int
) -> tuple[list[tuple[str, np.ndarray]], dict]:
    """The values of the largest groups with their names, and what is left out. Numbers and yes/no keep their order."""
    if not by:
        return [("All rows", df[column].to_numpy())], charts._left_out([], 0)
    ranked = df.group_by(by).agg(n=pl.len()).sort(["n", by], descending=[True, False], nulls_last=True)
    top, others = ranked.head(most), ranked[most:]
    if charts.has_order(top.schema[by]) or top.schema[by] == pl.Boolean:
        top = top.sort(by, nulls_last=True)
    groups = []
    for value, name in zip(top[by], charts._names(top[by]), strict=True):
        mask = df[by].is_null() if value is None else (df[by] == value).fill_null(False)
        groups.append((name, df.filter(mask)[column].to_numpy()))
    return groups, charts._left_out(charts._names(others[by]), int(others["n"].sum()))


def _quarters(values: np.ndarray) -> dict:
    q1, median, q3 = (float(v) for v in np.quantile(values, (0.25, 0.5, 0.75)))
    return {"q1": q1, "median": median, "q3": q3, "min": float(values.min()), "max": float(values.max())}


def _curved(values: np.ndarray) -> bool:
    return len(np.unique(values[: 10 * FEW])) >= DIFFERENT or len(np.unique(values)) >= DIFFERENT


def _sample(values: np.ndarray, most: int) -> list[float]:
    """Some of the values, the same ones each time, with the first and the last."""
    if len(values) <= most:
        return np.sort(values).tolist()
    some = np.random.default_rng(0).choice(values, most - 2, replace=False)
    return np.sort([*some, values.min(), values.max()]).tolist()


def _within(values: np.ndarray, low: float, high: float, every: np.ndarray) -> np.ndarray:
    """The places to draw between the first and the last of these values, both included."""
    ends = [round((v - low) / (high - low) * (PLACES - 1)) for v in (values.min(), values.max())]
    return np.union1d(every[(every > ends[0]) & (every < ends[1])], ends)


def _shaped(values: np.ndarray, places: np.ndarray, height: np.ndarray, at: np.ndarray) -> list[list[float]]:
    """Value, height of the curve, and the share of the rows up to there, which is what a reader can use."""
    share = np.searchsorted(np.sort(values), places[at], side="right") / len(values)
    return [[float(x), float(y), float(s)] for x, y, s in zip(places[at], height[at], share, strict=True)]


def _listed(groups: list[dict], by: str) -> str:
    said = [f"{show(g['median'])} for {by} = {g['name']}" for g in groups]
    return said[0] if len(said) == 1 else f"{', '.join(said[:-1])} and {said[-1]}"


def _quarters_sentence(one: dict) -> str:
    return (
        f"Half of the values lie between {show(one['q1'])} and {show(one['q3'])}, with {show(one['median'])} in the "
        "middle."
    )


def curves(
    store: Store,
    table: str,
    column: str,
    *,
    by: str | None = None,
    smoothing: float | None = None,
    where: str | None = None,
) -> dict:
    """Density curves of a number, for all rows or the three largest groups of `by`. Each curve has the area 1.
    `smoothing` above 1 makes them smoother, below 1 more detailed."""
    smoothing = _smoothing(smoothing)
    df, out = _numbers(store, table, column, by, where)
    groups, left_out = _largest(df, column, by, charts.SERIES)
    values = np.concatenate([v for _, v in groups])
    if not _curved(values):
        raise PipelineError(
            f"{column} has fewer than {DIFFERENT} different values, so there is no curve. Use bars."
        )
    low, high = float(values.min()), float(values.max())
    places = np.linspace(low, high, PLACES)
    every = np.unique(np.linspace(0, PLACES - 1, DRAWN).round().astype(int))
    drawn, flat = [], []
    for name, own in groups:
        if not _curved(own):
            flat.append(name)
            continue
        height = density_of(own, low, high, smoothing)
        drawn.append(
            {
                "name": name,
                "rows": len(own),
                **_quarters(own),
                "points": _shaped(own, places, height, _within(own, low, high, every)),
                "marks": np.sort(own).tolist() if len(own) <= RUG else [],
            }
        )
    if flat:
        out["notes"].append(
            f"No curve for {by} = {', '.join(flat)}: fewer than {DIFFERENT} different values."
        )
    out["notes"].append("A curve can hide two peaks that lie close together. Less smoothing shows them.")
    one = drawn[0]
    said = f"The middle value of {column} is {_listed(drawn, by)}." if by else _quarters_sentence(one)
    return out | {"groups": drawn, "smoothing": smoothing, "sentence": said} | left_out


def cumulative(
    store: Store, table: str, column: str, *, by: str | None = None, where: str | None = None
) -> dict:
    """Which share of the rows lies at or below each value, for all rows or the three largest groups of `by`, with the
    range that holds the whole curve 95% of the time."""
    df, out = _numbers(store, table, column, by, where)
    groups, left_out = _largest(df, column, by, charts.SERIES)
    values = np.concatenate([v for _, v in groups])
    known = np.unique(values)
    places = known if len(known) <= PLACES else np.linspace(known[0], known[-1], PLACES)
    drawn = []
    for name, own in groups:
        share = np.searchsorted(np.sort(own), places, side="right") / len(own)
        reach = math.sqrt(math.log(2 / (1 - LEVEL)) / (2 * len(own)))
        points = [
            [float(x), float(s), max(0.0, float(s) - reach), min(1.0, float(s) + reach)]
            for x, s in zip(places, share, strict=True)
        ]
        drawn.append({"name": name, "rows": len(own), **_quarters(own), "points": points})
    # A round number near the middle, as people would ask for it.
    middle, whole = float(np.median(values)), bool(np.all(known == np.round(known)))
    if known[0] == known[-1]:
        at = middle
    else:
        edges = charts.class_edges(values, whole, None) + (0.5 if whole else 0)
        at = float(min(edges, key=lambda e: abs(e - middle)))
        if not 0.2 <= (known <= at).mean() <= 0.8:  # a long tail: the nearest round number says nothing
            at = middle
    shares = [f"{(own <= at).mean():.0%}{f' for {by} = {name}' if by else ''}" for name, own in groups]
    listed = shares[0] if len(shares) == 1 else f"{', '.join(shares[:-1])} and {shares[-1]}"
    of = "" if by else " of the values"
    return (
        out
        | {
            "groups": drawn,
            "at": at,
            "sentence": f"At {show(at)} or less: {listed}{of}.",
        }
        | left_out
    )


def lanes(
    store: Store,
    table: str,
    column: str,
    by: str | None = None,
    *,
    form: str = "violin",
    smoothing: float | None = None,
    where: str | None = None,
) -> dict:
    """The values of a number in one lane per group. `form`: violin and ridges show the shape of each group, strip and
    swarm its rows, at most 200 for each and fewer when there are many groups. Groups with few rows show their rows in every form."""
    if form not in LANES:
        raise PipelineError(f"form must be one of {', '.join(LANES)}.")
    smoothing = _smoothing(smoothing)
    df, out = _numbers(store, table, column, by, where)
    groups, left_out = _largest(df, column, by, LANES[form])
    shaped, drawn, sampled = form in ("violin", "ridges"), [], False
    most = min(charts.DOTS, charts.MARKS // max(len(groups), 1))
    for name, own in groups:
        one: dict = {"name": name, "rows": len(own), **_quarters(own), "shape": [], "points": []}
        if shaped and len(own) >= FEW and _curved(own):
            low, high = float(own.min()), float(own.max())
            height, places = density_of(own, low, high, smoothing), np.linspace(low, high, PLACES)
            every = np.unique(np.linspace(0, PLACES - 1, DRAWN).round().astype(int))
            one["shape"] = _shaped(own, places, height / height.max(), every)
        else:
            one["points"] = _sample(own, most)
            sampled |= len(own) > most
        drawn.append(one)
    if by and not charts.has_order(df.schema[by]) and df.schema[by] != pl.Boolean:
        drawn.sort(key=lambda g: -g["median"])
    if shaped:
        out["notes"].append(
            "Each shape is as high as the others at its fullest place, so shapes compare and numbers of rows do not. "
            "The line in it is the middle value, and the short ones hold the middle half."
        )
        if any(g["points"] for g in drawn):
            out["notes"].append(
                f"Groups with fewer than {FEW} rows, or with few different values, show their rows."
            )
    if sampled:
        out["notes"].append(f"At most {most} rows are drawn per group, chosen at random.")
    said = _quarters_sentence(drawn[0])
    if by and len([g for g in drawn if g["rows"] >= charts.SMALL]) != 1:
        said = charts._box_sentence(column, by, [g | {"few": g["rows"] < charts.SMALL} for g in drawn])
    return out | {"groups": drawn, "form": form, "smoothing": smoothing, "sentence": said} | left_out


def trend(
    store: Store, table: str, x: str, y: str, *, smooth: bool = False, where: str | None = None
) -> dict:
    """The points of two numbers with a line through them: straight with its 95% range, or `smooth`, which follows the
    points and has no range. The line rests on all rows and ends where they end."""
    out = scatter(store, table, x, y, where=where)
    lf, _ = filtered(store, table, where)
    schema = lf.collect_schema()
    rows = lf.filter(charts._finite(schema, x) & charts._finite(schema, y)).select(
        x=pl.col(x).cast(pl.Float64), y=pl.col(y).cast(pl.Float64)
    )
    a, b = pl.col("x"), pl.col("y")
    n, mx, my, low, high = (
        rows.select(
            pl.len(), a.mean().alias("mx"), b.mean().alias("my"), a.min().alias("low"), a.max().alias("high")
        )
        .collect(engine="streaming")
        .row(0)
    )
    if n < 3 or low == high:
        raise PipelineError(f"A trend needs at least 3 rows with different values of {x}.", "empty")
    sxx, sxy, syy = (
        rows.select(
            ((a - mx) ** 2).sum().alias("xx"),
            ((a - mx) * (b - my)).sum().alias("xy"),
            ((b - my) ** 2).sum().alias("yy"),
        )
        .collect(engine="streaming")
        .row(0)
    )
    slope = sxy / sxx
    if smooth:
        line, notes = _smooth(rows, n, high - low)
        out.setdefault("notes", []).extend(notes)
        top, bottom = max(line, key=lambda p: p["y"]), min(line, key=lambda p: p["y"])
        said = (
            f"The smooth line of {y} is highest near {x} = {show(top['x'])} ({show(top['y'])}) and lowest near "
            f"{show(bottom['x'])} ({show(bottom['y'])})."
        )
    else:
        left = max(syy - slope * sxy, 0.0) / (n - 2)
        reach = scipy.stats.t.ppf((1 + LEVEL) / 2, n - 2)
        line = []
        for place in np.linspace(low, high, DRAWN // 2):
            value = my + slope * (place - mx)
            margin = reach * math.sqrt(left * (1 / n + (place - mx) ** 2 / sxx))
            line.append({"x": float(place), "y": value, "low": value - margin, "high": value + margin})
        error = reach * math.sqrt(left / sxx)
        if slope - error <= 0 <= slope + error:
            said = f"A straight line finds no clear rise or fall of {y} with {x}."
        else:
            said = f"{y} {'rises' if slope > 0 else 'falls'} by {show(abs(slope))} for each 1 more of {x}, on a straight line."
        out |= {"slope": slope, "intercept": my - slope * mx, "slope_range": [slope - error, slope + error]}
    return out | {"trend": line, "smooth": smooth, "sentence": said}


def _smooth(rows: pl.LazyFrame, n: int, width: float) -> tuple[list[dict], list[str]]:
    """A line that follows `y` along `x`, and what has to be said about it."""
    from statsmodels.nonparametric.smoothers_lowess import lowess

    some, notes = rows.collect(engine="streaming"), []
    if n > MOST_SMOOTHED:
        some = some.sample(MOST_SMOOTHED, seed=0)
        notes.append(f"The line rests on {MOST_SMOOTHED:,} of the {n:,} rows.")
    fitted = lowess(some["y"].to_numpy(), some["x"].to_numpy(), delta=0.01 * width)
    places, first = np.unique(fitted[:, 0], return_index=True)
    every = np.unique(np.linspace(0, len(places) - 1, min(len(places), 2 * DRAWN)).round().astype(int))
    return [{"x": float(places[i]), "y": float(fitted[first[i], 1])} for i in every], notes


def distance(store: Store, table: str, x: str, y: str, *, where: str | None = None) -> dict:
    """How far each row lies above or below the straight line of two numbers, and a smooth line through these
    distances. Where that line leaves zero, a straight line does not fit."""
    out = trend(store, table, x, y, where=where)
    slope, start = out["slope"], out["intercept"]
    lf, _ = filtered(store, table, where)
    schema = lf.collect_schema()
    a, b = pl.col(x).cast(pl.Float64), pl.col(y).cast(pl.Float64)
    rows = lf.filter(charts._finite(schema, x) & charts._finite(schema, y)).select(
        x=a, y=b - (start + slope * a)
    )
    off = pl.col("y")
    n, low, high, half, *far = (
        rows.select(
            pl.len().alias("n"),
            pl.col("x").min().alias("low"),
            pl.col("x").max().alias("high"),
            off.abs().median().alias("half"),
            off.get(off.abs().arg_max()).alias("off"),
            pl.col("x").get(off.abs().arg_max()).alias("at"),
        )
        .collect(engine="streaming")
        .row(0)
    )
    line, notes = _smooth(rows, n, high - low)
    points = [
        p | {"distance": p[y] - (start + slope * p[x])}
        for p in out["points"]
        if p[x] is not None and p[y] is not None and math.isfinite(p[x]) and math.isfinite(p[y])
    ]
    said = (
        f"Half of the rows lie within {show(half)} of the straight line. The farthest is {show(abs(far[0]))} "
        f"{'above' if far[0] > 0 else 'below'} it, at {x} = {show(far[1])}."
    )
    if abs(far[0]) <= 1e-9 * max(abs(start), abs(slope * high), abs(slope * low)):
        said = "Every row lies on the straight line."
    return out | {"points": points, "trend": line, "sentence": said, "notes": [*out.get("notes", []), *notes]}


def contours(store: Store, table: str, x: str, y: str, *, where: str | None = None) -> dict:
    """Lines around the fullest places of two numbers. They hold 50%, 80% and 95% of the rows."""
    lf, scope = filtered(store, table, where)
    schema = lf.collect_schema()
    for c in (x, y):
        charts._number(schema, c)
    df = (
        lf.filter(charts._finite(schema, x) & charts._finite(schema, y))
        .select(x=pl.col(x).cast(pl.Float64), y=pl.col(y).cast(pl.Float64))
        .collect(engine="streaming")
    )
    pairs = [df["x"].to_numpy(), df["y"].to_numpy()]
    if df.height < FEW or any(not _curved(v) for v in pairs):
        raise PipelineError(
            f"Contour lines need at least {FEW} rows and {DIFFERENT} different values of each number. Use points."
        )
    # One far value makes the fields wider than the hills, and then the fullest place is wrong. So the picture leaves
    # out the ends that need it, and says how many rows lie there.
    whole = pairs
    for share in (1.0, 0.99, 0.95):
        frame = [np.quantile(v, ((1 - share) / 2, (1 + share) / 2)) for v in whole]
        inside = np.all(
            [(v >= low) & (v <= high) for v, (low, high) in zip(whole, frame, strict=True)], axis=0
        )
        pairs, ends, sigmas = [v[inside] for v in whole], [], []
        if any(not _curved(v) for v in pairs):
            break
        for v in pairs:
            width = _width(v, 1) * len(v) ** (1 / 5 - 1 / 6)  # two numbers need a little more smoothing
            ends.append((float(v.min()) - 3 * width, float(v.max()) + 3 * width))
            sigmas.append(width / ((ends[-1][1] - ends[-1][0]) / GRID))
        if min(sigmas) >= 0.5:
            break
    if len(sigmas) < 2 or min(sigmas) < 0.5:
        raise PipelineError(
            f"A few values of {x} or {y} are so far from the others that contour lines would show a wrong place. "
            "Use the 2D histogram, or filter the far values out."
        )
    used = len(pairs[0])
    outside = df.height - used
    counts, across, up = np.histogram2d(*pairs, bins=GRID, range=ends)
    height = scipy.ndimage.gaussian_filter(counts, sigmas, mode="constant")
    # A line passes where the rows in the fullest fields add up to its share. The smooth hills themselves are wider.
    order = np.argsort(-height, axis=None)
    ranked, held = height.ravel()[order], np.cumsum(counts.ravel()[order]) / used
    middles = [(e[:-1] + e[1:]) / 2 for e in (across, up)]
    rings = []
    for share in ENCLOSED:
        level = float(ranked[np.searchsorted(held, share)])
        rings.append({"share": share, "lines": outline(height, level, *middles)})
    place = np.unravel_index(height.argmax(), height.shape)
    top = [float(middles[0][place[0]]), float(middles[1][place[1]])]
    shown = []  # the axes reach a little further than the outermost line
    for k in (0, 1):
        reached = [point[k] for line in rings[-1]["lines"] for point in line]
        shown.append(
            [1.06 * a - 0.06 * b for a, b in ((min(reached), max(reached)), (max(reached), min(reached)))]
        )
    peaks = len(rings[0]["lines"])
    said = f"Rows are densest near {x} = {show(top[0])} and {y} = {show(top[1])}."
    if peaks > 1:
        said += f" The innermost line has {peaks} parts, so there may be several clusters."
    return {
        "x": x,
        "y": y,
        "rings": rings,
        "top": top,
        "x_ends": shown[0],
        "y_ends": shown[1],
        "used": used,
        "blank": scope["total"] - df.height,
        "sentence": said,
        "notes": [
            "From the inside out, the lines hold 50%, 80% and 95% of the rows"
            + (
                f" that are drawn. {charts._rows(outside)} with far lower or higher values "
                f"{'lies' if outside == 1 else 'lie'} outside the picture."
                if outside
                else "."
            )
        ],
        "scope": scope,
        "doubt": doubts(lf, [x, y]),
    }


# Corners of a field: 1 left low, 2 right low, 4 right high, 8 left high. Sides: 0 low, 1 right, 2 high, 3 left.
_CUTS = {
    1: [(3, 0)], 2: [(0, 1)], 3: [(3, 1)], 4: [(1, 2)], 6: [(0, 2)], 7: [(3, 2)], 8: [(2, 3)], 9: [(2, 0)],
    11: [(2, 1)], 12: [(1, 3)], 13: [(1, 0)], 14: [(0, 3)],
}  # fmt: skip


def outline(height: np.ndarray, level: float, across: np.ndarray, up: np.ndarray) -> list[list[list[float]]]:
    """The lines where a grid passes `level`, each as a list of places (marching squares)."""
    above = height > level
    kinds = above[:-1, :-1] + 2 * above[1:, :-1] + 4 * above[1:, 1:] + 8 * above[:-1, 1:]
    follows: dict[tuple, list[tuple]] = {}

    def side(i: int, j: int, k: int) -> tuple:
        """The same name for a side from both fields it belongs to."""
        return ((i, j, "h"), (i + 1, j, "v"), (i, j + 1, "h"), (i, j, "v"))[k]

    for i, j in np.argwhere((kinds > 0) & (kinds < 15)).tolist():
        kind = int(kinds[i, j])
        if kind in (5, 10):  # two opposite corners: the middle says whether they belong together
            joined = height[i : i + 2, j : j + 2].mean() > level
            cuts = [(3, 2), (1, 0)] if (kind == 5) == joined else [(3, 0), (1, 2)]
        else:
            cuts = _CUTS[kind]
        for a, b in cuts:
            one, two = side(i, j, a), side(i, j, b)
            follows.setdefault(one, []).append(two)
            follows.setdefault(two, []).append(one)

    def place(name: tuple) -> list[float]:
        i, j, way = name
        other = (i + 1, j) if way == "h" else (i, j + 1)
        a, b = height[i, j], height[other]
        t = (level - a) / (b - a) if b != a else 0.5
        if way == "h":
            return [float(across[i] + t * (across[i + 1] - across[i])), float(up[j])]
        return [float(across[i]), float(up[j] + t * (up[j + 1] - up[j]))]

    lines = []
    while follows:
        # Open lines begin at an end, closed ones anywhere.
        start = next((k for k, v in follows.items() if len(v) == 1), None) or next(iter(follows))
        walk, at = [start], start
        while follows.get(at):
            onward = follows[at].pop()
            follows[onward].remove(at)
            if not follows[at]:
                del follows[at]
            walk.append(onward)
            at = onward
        follows.pop(at, None)
        follows = {k: v for k, v in follows.items() if v}
        lines.append([place(name) for name in walk])
    return sorted(lines, key=len, reverse=True)
