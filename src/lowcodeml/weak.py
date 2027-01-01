"""Where a run is weakest: groups of rows for which its answers could be put right.

A group with a large error need not be a fault of the model, because some groups are harder to predict than others. So
two questions are asked, each of its own half of the validation rows. In the first half, all groups are ranked by their
error beside that of a simple guess for the same group, and the worst five are kept. A shift and a slope are learned
there too, for each of the five and for all rows together. The second half says whether the correction for the group
lowers the error by more than the one for all rows does, and by more than chance (Holm for the five).

Everything comes from the answers that a run gave while the rows were held out, so it works for every kind of model.
The test rows are never opened. The result is kept beside the runs, in `weak/`.
"""

from __future__ import annotations

from typing import Any

import numpy as np
import polars as pl

from . import counted, data, scores, store_files, training
from . import portable as core
from .describe import person_of
from .portable import FOLD, ROW, PipelineError
from .project import Progress, Store, now, read_json, silent, write_json
from .words import num, pct, plural

LEAST = 400  # validation rows
SMALLEST = 50  # rows of a group in each half
OUTCOMES = 5  # rows of each outcome in each half
KEPT = 5  # groups that are looked at in the second half
LEARN = 100_000  # rows of a group are enough to learn a shift and a slope
LABELS = 200  # different labels of a column that are looked at, the most common ones
SURE = 0.05
OFTEN, TRIES, DRAWN = (
    0.8,
    40,
    4_000,
)  # how often a mistake has to be found, tries for it, rows of a group in each
GROWS, STEPS = 1.12, 32  # sizes of mistakes that are tried, each 12% larger
_EDGE = 1e-4  # a chance of exactly 0 would make one row count more than all others


def weak_spots(store: Store, run_id: str | int, *args: Any, **options: Any) -> dict:
    """Look for groups for which the answers of a run could be put right, and keep what was found. An assistant hears
    only of groups of enough people."""
    found = _weak_spots(store, run_id, *args, **options)
    return found if counted.least(store) is None else _of_enough(store, found)


def _of_enough(store: Store, found: dict) -> dict:
    """The groups that enough people are in. What is kept holds all of them, for a person."""
    run, rows = training.get_model_run(store, found["run"]), None
    counted.note(run["table"])
    out = {**found}
    for kind in ("weak", "harder"):
        out[kind] = []
        for group in found[kind]:
            rows = rows or _Rows(store, run, found["asked"]["seed"])
            codes, names = rows.codes(group["column"])
            table = store_files.scan(rows.path)
            code = pl.DataFrame({ROW: rows.numbers, "__part": codes})
            table = table.join(code.lazy(), on=ROW)
            here = pl.col("__part") == names.index(group["value"])
            left = counted.enough(store, run["table"], table, ["__part"])
            if left.select(here.any()).collect(engine="streaming").item():
                out[kind].append(group)
    if found["rows"] >= LEAST:
        out["sentence"] = _how_many(out["weak"])
    return out


def _how_many(weak: list[dict]) -> str:
    return (
        f"{plural(len(weak), 'group')} could be predicted better."
        if weak
        else "No group stands out from chance."
    )


def _weak_spots(
    store: Store,
    run_id: str | int,
    smallest: int = SMALLEST,
    columns: list[str] | None = None,
    seed: int = 42,
    again: bool = False,
    progress: Progress = silent,
) -> dict:
    run = training.get_model_run(store, run_id)
    if run["task"] == "forecasting":
        raise PipelineError("A forecast has scores per series and per step instead: see its curves.", "usage")
    if run["task"] == "survival":
        raise PipelineError(
            "Rows that were not followed to the end make groups look better or worse than they are, so weak spots are "
            "not looked for here. Score it by a column instead.",
            "usage",
        )
    if smallest < 10:
        raise PipelineError("The smallest group must have at least 10 rows in each half.", "usage")
    asked = {"smallest": smallest, "columns": columns, "seed": seed}
    if not again and (old := kept(store, run["id"])) and old["asked"] == asked:
        return old
    rows = _Rows(store, run, seed)
    out: dict[str, Any] = {
        "run": run["id"],
        "asked": asked,
        "rows": rows.count,
        "columns": rows.columns(columns),
        "groups_tried": 0,
        "weak": [],
        "harder": [],
    }
    if rows.count < LEAST:
        out["sentence"] = (
            f"Too few rows remain to look for weak spots: {rows.count:,} validation rows, and it needs {LEAST}."
        )
        return out
    worst, tried = _rank(rows, out["columns"], smallest, progress)
    out["groups_tried"] = len(tried)
    bar = worst[-1]["first"] if len(worst) == KEPT else 0.0
    progress("Checking the worst groups on the other half", 0.95)
    _judge(rows, worst)
    whole = rows.relative(rows.second)
    for group in worst:
        group["sentence"] = _words(group, whole)
    out["relative"] = whole
    out["weak"] = [g for g in worst if g["weak"]]
    out["harder"] = [g for g in worst if g["harder"] and not g["weak"]]
    progress("Working out how small a weak spot it could have found", 0.97)
    out["findable"] = _findable(rows, tried, bar, seed)
    out["sentence"] = _how_many(out["weak"])
    out["findable_words"] = findable_words(out)
    out["made"] = now()
    (store.path / "weak").mkdir(exist_ok=True)
    write_json(_file(store, run["id"]), out)
    return out


def _file(store: Store, run_id: str) -> Any:
    return store.path / "weak" / f"{run_id}.json"


def kept(store: Store, run_id: str | int) -> dict | None:
    """What was found for a run before, if anybody asked."""
    path = _file(store, training.get_run(store, run_id)["id"])
    return read_json(path) if path.is_file() else None


# ---- the rows


class _Rows:
    """The validation rows of a run: the real values, the answers, the error of each row, and its half."""

    def __init__(self, store: Store, run: dict, seed: int):
        self.run, self.spec = run, run["spec"]
        self.store, self.path = store, data.split_file(store, run["split"], "dev")
        oof = store_files.read(store.path / "runs" / run["id"] / "oof")
        oof = oof.filter(pl.col("actual").is_not_null())
        numbers = store_files.read(self.path, [ROW])[ROW]
        # Where each answer stands in the table: columns are read one after the other, so that a large table fits.
        self.at = None
        if not numbers.equals(oof[ROW]):
            places = pl.DataFrame({ROW: numbers, "at": np.arange(len(numbers), dtype=np.uint32)})
            self.at = oof.select(ROW).join(places, on=ROW, how="left", maintain_order="left")["at"]
        self.weight = core.row_weights(oof, {"weight": "weight" if self.spec.get("weight") else None})
        self.actual, said = scores.from_oof(oof, self.spec)
        self.count, self.numbers = len(self.actual), oof[ROW]
        del oof
        self.cluster = self._clusters(run)
        self.prepare(said, seed)

    def prepare(self, said: np.ndarray, seed: int) -> None:
        """The halves, and the answers in the form in which they are corrected: chances as log-odds."""
        self.kind, self.level = _goal(self.spec)
        self.x = said
        if self.kind == "chance":
            self.actual = self.actual.astype(np.int64)
            wide = said if said.ndim == 2 else np.column_stack([1 - said, said])
            wide = np.clip(wide, _EDGE, 1)
            self.x = np.log(wide / wide.sum(axis=1, keepdims=True))
            if said.ndim == 1:
                self.x = self.x[:, 1] - self.x[:, 0]
        rng = np.random.default_rng(seed)
        if self.cluster is None:
            self.first = rng.random(self.count) < 0.5
        else:
            self.first = (rng.random(int(self.cluster.max()) + 1) < 0.5)[self.cluster]
        self.second = ~self.first
        self.mark = rng.random(self.count)  # tells whether two groups hold the same rows
        self.error = self.loss(self.actual, self.x)

    def _clusters(self, run: dict) -> np.ndarray | None:
        """Rows of one person stay in one half and count together: those that the split kept together, and else those
        with the same value in a column that says whose rows they are."""
        how = training.get_split(self.store, run["split"])["settings"]
        if how["strategy"] == "group":
            names = [how["group"]] if isinstance(how["group"], str) else list(how["group"])
        else:
            entry = self.store.manifest()["tables"].get(run["table"], {"roles": {}})
            person = person_of(store_files.scan(self.path), entry["roles"], None)
            if not person:
                return None
            names = [person]
        rows = store_files.read(self.path, names)
        codes = rows.select(pl.struct(names).rank("dense")).to_series().to_numpy().astype(np.int64) - 1
        return codes if self.at is None else codes[self.at.to_numpy()]

    def columns(self, asked: list[str] | None) -> list[str]:
        """The columns whose groups are looked at: all that do not name single rows."""
        spec, schema = self.spec, store_files.scan(self.path).collect_schema()
        if asked:
            if gone := [c for c in asked if c not in schema]:
                raise PipelineError(f"No column named '{gone[0]}'.", "column_missing")
            return list(asked)
        away = {ROW, FOLD, *core.answer_columns(spec), spec["id"], spec.get("weight")}
        entry = self.store.manifest()["tables"].get(self.run["table"], {"roles": {}})
        away |= {c for c, role in entry["roles"].items() if role == "id"}
        # Columns that hold the answer in other words, such as the count behind a count per year.
        away |= {*(spec.get("counted") or {}).values()}
        if self.run["table"] in self.store.manifest()["tables"]:
            away |= {
                c
                for c, by in data.found_columns(self.store, self.run["table"]).items()
                if spec["target"] in by
            }
            away |= {*data.from_same_rows(self.store, self.run["table"], spec["target"])}
        inputs = set(spec["features"])
        found = [
            c
            for c, kind in schema.items()
            if c not in away and not kind.is_nested() and (c in inputs or not data.names_rows(c))
        ]
        return sorted(found, key=lambda c: c not in inputs)

    def codes(self, name: str) -> tuple[np.ndarray, list[str]]:
        """The group of each row by one column, as a number, and the names of the groups. -1: in none of them."""
        column = store_files.read(self.path, [name]).to_series()
        column = column if self.at is None else column[self.at]
        kind = column.dtype
        numeric = kind.is_float() or (kind.is_numeric() and column.n_unique() > 30)
        if kind.is_temporal():
            moments = column.to_physical()
            codes, names = training.fifths(moments)
            if names is None:
                return np.full(self.count, -1), []
            names = _between(moments, codes, len(names), kind)
        elif numeric:
            codes, names = training.fifths(column)
            if names is None:
                return np.full(self.count, -1), []
        else:
            labels = column.cast(pl.String)
            common = labels.drop_nulls().value_counts(sort=True, name="__rows").head(LABELS)
            names = common.to_series(0).to_list()
            order = pl.DataFrame(
                {"label": names, "code": np.arange(len(names))}, schema_overrides={"label": pl.String}
            )
            found = labels.to_frame("label").join(order, on="label", how="left", maintain_order="left")[
                "code"
            ]
            blank = labels.is_null()
            codes = found.fill_null(-1).to_numpy().copy()
            codes[blank.to_numpy()] = len(names)
        return codes, [*names, "(missing)"]

    # ---- errors

    def loss(self, actual: np.ndarray, x: np.ndarray) -> np.ndarray:
        """The error of each row, from answers in the form of `self.x`."""
        if self.kind == "chance":
            if x.ndim == 1:
                return np.logaddexp(0, np.where(actual == 1, -x, x))
            top = x.max(axis=1)
            total = top + np.log(np.exp(x - top[:, None]).sum(axis=1))
            return total - np.take_along_axis(x, actual[:, None], axis=1)[:, 0]
        gap = actual - x
        if self.kind == "level":
            return np.maximum(self.level * gap, (self.level - 1) * gap)
        if self.kind == "share":
            return np.abs(gap) / np.maximum(np.abs(actual), 1e-12)
        return gap**2

    def much(self, rows: np.ndarray) -> np.ndarray | None:
        return None if self.weight is None else self.weight[rows]

    def telling(self, codes: np.ndarray, rows: np.ndarray, count: int) -> np.ndarray:
        """How many equal rows would tell as much as those of each code: with uneven weights, a few rows decide."""
        if self.weight is None:
            return np.bincount(codes, minlength=count)
        weight = self.weight[rows]
        total, squares = (np.bincount(codes, weights=w, minlength=count) for w in (weight, weight**2))
        return np.divide(total**2, squares, out=np.zeros(count), where=squares > 0)

    def simple(self, rows: np.ndarray) -> Any:
        """The best single answer for these rows, in the form of `self.x`."""
        actual, weight = self.actual[rows], self.much(rows)
        if self.kind == "chance":
            many = self.x.shape[1] if self.x.ndim == 2 else 2
            share = np.bincount(actual, weights=weight, minlength=many) + 0.5
            share = np.log(share / share.sum())
            return share[1] - share[0] if self.x.ndim == 1 else share
        if self.kind == "mean":
            return core._mean(actual, weight)
        if self.kind == "share":
            much = (1.0 if weight is None else weight) / np.maximum(np.abs(actual), 1e-12)
            return core.weighted_level(actual, much, 0.5)
        if weight is None:
            return float(np.quantile(actual, self.level))
        return core.weighted_level(actual, weight, self.level)

    def simple_error(self, rows: np.ndarray, answer: Any) -> np.ndarray:
        shape = (len(rows), *self.x.shape[1:])
        return self.loss(self.actual[rows], np.broadcast_to(answer, shape))

    def mean(self, values: np.ndarray, rows: np.ndarray) -> float:
        return core._mean(values, self.much(rows))

    def relative(self, half: np.ndarray) -> float:
        """The error of the run beside that of one simple answer for all rows."""
        rows, other = np.flatnonzero(half), np.flatnonzero(~half)
        simple = self.mean(self.simple_error(rows, self.simple(other)), rows)
        return self.mean(self.error[rows], rows) / simple if simple else 1.0


def _goal(spec: dict) -> tuple[str, float]:
    """What the answers of a run stand for. A model that aims for the middle is not wrong because it misses the
    average."""
    if spec["task"] == "classification":
        return "chance", 0.0
    goal, level = core.goal_of(spec)
    if goal == "quantile":
        return "level", float(level)
    if goal == "percentage":
        return "share", 0.5
    middle = spec.get("log_target") or (spec.get("target_scale") or {}).get("answer") == "middle"
    return ("level", 0.5) if goal in ("absolute", "huber") or middle else ("mean", 0.0)


def _between(moments: pl.Series, codes: np.ndarray, parts: int, kind: pl.DataType) -> list[str]:
    """Names for parts of a time: from the first to the last moment in each."""
    names = []
    for part in range(parts):
        inside = moments.filter(pl.Series(codes == part))
        ends = pl.Series([inside.min(), inside.max()], dtype=moments.dtype).cast(kind).cast(pl.String)
        names.append(f"{ends[0]} to {ends[1]}")
    return names


# ---- first half: which groups are worst


def _rank(rows: _Rows, columns: list[str], smallest: int, progress: Progress) -> tuple[list[dict], list[int]]:
    """The five groups with the largest error beside a simple guess for the same group, from the first half. And how
    many rows each group has that was looked at."""
    found, tried = [], []
    for i, column in enumerate(columns):
        progress(f"Looking at the groups of {column}", 0.9 * i / len(columns))
        codes, names = rows.codes(column)
        inside = codes >= 0
        counts, telling = [], []
        for half in (rows.first, rows.second):
            at = inside & half
            counts.append(np.bincount(codes[at], minlength=len(names)))
            telling.append(rows.telling(codes[at], np.flatnonzero(at), len(names)))
        for code in np.flatnonzero((telling[0] >= smallest) & (telling[1] >= smallest)):
            member = codes == code
            if member.all():
                continue
            one = np.flatnonzero(member & rows.first)
            if not _enough_outcomes(rows, one, np.flatnonzero(member & rows.second)):
                continue
            tried.append(int(counts[0][code] + counts[1][code]))
            simple = rows.mean(rows.simple_error(one, rows.simple(one)), one)
            if not simple:
                continue
            group = {"column": column, "value": names[code], "rows": int(counts[0][code] + counts[1][code])}
            group |= {"first": rows.mean(rows.error[one], one) / simple, "same": float(rows.mark[one].sum())}
            if any(abs(g["same"] - group["same"]) < 1e-6 for g in found):
                continue  # another column names the same rows
            found = sorted([*found, group], key=lambda g: -g["first"])[:KEPT]
            if group in found:
                group["member"] = member
    inputs = set(rows.spec.get("features", columns))
    for group in found:
        del group["same"]
        group["input"] = group["column"] in inputs
    return found, tried


def _enough_outcomes(rows: _Rows, *halves: np.ndarray) -> bool:
    if rows.kind != "chance":
        return True
    for half in halves:
        held = rows.telling(rows.actual[half], half, int(rows.actual[half].max()) + 1)
        if (held >= OUTCOMES).sum() < 2:
            return False
    return True


# ---- how small a weak spot could have been found?


def _findable(rows: _Rows, tried: list[int], bar: float, seed: int) -> dict | None:
    """The smallest mistake that would mostly be found, for a group of usual size: all its answers off by the same
    amount. Such a mistake is put into rows drawn from all, and the same two halves judge it. `bar` is what the
    fifth-worst group reached in the first half."""
    if not tried:
        return None
    size, here = sorted(tried)[len(tried) // 2], np.arange(rows.count)
    rng, used = np.random.default_rng(seed), min(size, DRAWN)
    everywhere = _correct(rows, np.flatnonzero(rows.first))
    chance, wide = rows.kind == "chance", rows.x.ndim == 2
    common = int(np.bincount(rows.actual[here]).argmax()) if wide else 0
    most = 5.0 if chance else 5 * float(np.sqrt(np.mean((rows.actual[here] - rows.x[here]) ** 2)))
    draws = [rng.choice(here, used, replace=False) for _ in range(TRIES)]

    def found(shift: float) -> bool:
        times = 0
        for at in draws:
            one, two = at[: used // 2], at[used // 2 :]
            by = np.zeros(rows.x.shape[1]) if wide else shift
            if wide:
                by[common] = shift
            part = by * size / rows.count  # one correction for all rows takes up some of it
            before = rows.loss(rows.actual[one], rows.x[one] - by)
            simple = rows.mean(rows.simple_error(one, rows.simple(one)), one)
            if not simple or rows.mean(before, one) / simple < bar:
                continue
            actual, x = rows.actual[two], rows.x[two] - by
            own = rows.loss(actual, _turned(x, _correct(rows, one, rows.x[one] - by)))
            now_, general = (
                rows.loss(actual, x),
                rows.loss(actual, _turned(x, (everywhere[0] + part, everywhere[1]))),
            )
            p = max(_above_zero(rows, d, two) for d in (now_ - own, general - own))
            times += p <= SURE / KEPT
        return times >= OFTEN * TRIES

    out: dict[str, Any] = {"rows": size}
    # From small to large: a correction that is held back cannot follow a very large mistake in chances either.
    sizes = [most * GROWS**-i for i in range(STEPS, -1, -1)]
    smallest = next((s for s in sizes if s and found(s)), None)
    if smallest is None:
        return out | {"shift": None}
    shift = smallest * float(np.sqrt(used / size))
    if not chance:
        return out | {"shift": shift}
    share = float(np.mean(rows.actual[here] == (common if wide else 1)))
    said = float(np.clip(share, 0.02, 0.98))
    right = 1 / (1 + np.exp(-(np.log(said / (1 - said)) - shift)))
    names = rows.spec.get("labels") or rows.spec["classes"]
    return out | {"shift": shift, "outcome": names[common if wide else 1], "real": said, "said": float(right)}


def findable_words(found: dict) -> str | None:
    """How small a weak spot could have been found, in a sentence."""
    one = found.get("findable")
    if not one:
        return None
    size = f"In a group of usual size ({num(one['rows'])} rows)"
    if one["shift"] is None:
        return f"{size}, not even very large mistakes would be found with so few rows."
    if "said" in one:
        way = (
            f"the model says {pct(one['said'], 0)} for {one['outcome']} where {pct(one['real'], 0)} is right"
        )
    else:
        way = f"all answers are off by {num(one['shift'], 2)}"
    return f"{size}, a mistake is found about 3 times in 4 when {way}. A smaller one is found less often."


# ---- second half: could it be put right?


def _judge(rows: _Rows, groups: list[dict]) -> None:
    """Whether a correction for a group lowers its error, and whether the group is harder than the others. Both are
    told from the second half alone, with corrections that were learned in the first."""
    everywhere = _correct(rows, np.flatnonzero(rows.first))
    whole = rows.relative(rows.second)
    right, hard = [], []
    for group in groups:
        member = group.pop("member")
        learn, check = np.flatnonzero(member & rows.first), np.flatnonzero(member & rows.second)
        actual, x = rows.actual[check], rows.x[check]
        own = rows.loss(actual, _turned(x, _correct(rows, learn)))
        general, now_ = rows.loss(actual, _turned(x, everywhere)), rows.error[check]
        simple = rows.simple_error(check, rows.simple(learn))
        # It has to beat both the answers as they are and those with one correction for all rows: a model that is too
        # bold everywhere has no weak spot.
        right.append(max(_above_zero(rows, d, check) for d in (now_ - own, general - own)))
        hard.append(_above_zero(rows, now_ - whole * simple, check))
        before, after = rows.mean(now_, check), rows.mean(own, check)
        guess = rows.mean(simple, check)
        group |= {
            "relative": before / guess if guess else 1.0,
            "lowered": 1 - after / before if before else 0.0,
        }
    for group, p, q in zip(groups, _holm(right), _holm(hard), strict=True):
        group |= {"p": p, "weak": p <= SURE, "harder": q <= SURE}


def _holm(p: list[float]) -> list[float]:
    from statsmodels.stats.multitest import multipletests

    # Five are kept at most. Fewer count as five, so that a small table is judged as strictly as a large one.
    return (
        [float(v) for v in multipletests([*p, *[1.0] * (KEPT - len(p))], method="holm")[1][: len(p)]]
        if p
        else []
    )


def _above_zero(rows: _Rows, values: np.ndarray, at: np.ndarray) -> float:
    """The chance (one-sided p-value) of an average this far above 0 when it is 0. Rows of one person count as one.

    When a few rows decide the average, because they weigh much or are far off, the range is as wide as so few rows
    make it: the degrees of freedom count how many parts the spread rests on."""
    from scipy.stats import t

    weight = np.ones(len(at)) if rows.weight is None else rows.weight[at]
    mean = float(weight @ values / weight.sum())
    parts = weight * (values - mean)
    if rows.cluster is not None:
        parts = np.bincount(np.unique(rows.cluster[at], return_inverse=True)[1], weights=parts)
    count = len(parts)
    if count < OUTCOMES:
        return 1.0
    squares = parts**2
    error = float(np.sqrt(count / (count - 1) * squares.sum())) / weight.sum()
    if error == 0:
        return 0.0 if mean > 1e-12 else 1.0
    deciding = float(squares.sum() ** 2 / (squares**2).sum())
    return float(t.sf(mean / error, deciding - 1)) if deciding > 2 else 1.0


def _turned(x: np.ndarray, how: tuple[Any, float]) -> np.ndarray:
    shift, slope = how
    return shift + slope * x


def _correct(rows: _Rows, at: np.ndarray, x: np.ndarray | None = None) -> tuple[Any, float]:
    """The shift and the slope that lower the error of the answers of these rows most. `x`: other answers for them."""
    x = rows.x[at] if x is None else x
    if len(at) > LEARN:
        step = len(at) // LEARN + 1
        at, x = at[::step], x[::step]
    actual, weight = rows.actual[at], rows.much(at)
    weight = np.ones(len(at)) if weight is None else weight
    if rows.kind == "mean":
        center, middle = float(weight @ x / weight.sum()), float(weight @ actual / weight.sum())
        spread = float(weight @ (x - center) ** 2)
        slope = float(weight @ ((x - center) * (actual - middle))) / spread if spread > 0 else 1.0
        return middle - slope * center, slope
    if rows.kind == "chance":
        return _of_chances(actual, x, weight)
    return _of_levels(
        actual, x, weight * (1 / np.maximum(np.abs(actual), 1e-12) if rows.kind == "share" else 1), rows.level
    )


def _of_chances(actual: np.ndarray, x: np.ndarray, weight: np.ndarray) -> tuple[Any, float]:
    """A shift per outcome and one slope on the log-odds, by Newton for two outcomes. It is held back a little towards
    no change, so that a few rows cannot ask for an endless one."""
    if x.ndim == 1:
        shift, slope = 0.0, 1.0
        for _ in range(50):
            p = 1 / (1 + np.exp(-np.clip(shift + slope * x, -30, 30)))
            gap, bend = weight * (p - actual), weight * p * (1 - p)
            down = np.array([gap.sum() + shift, gap @ x + slope - 1])
            curve = np.array([[bend.sum() + 1, bend @ x], [bend @ x, bend @ x**2 + 1]])
            step = np.linalg.solve(curve, down)
            step *= min(1.0, 2 / max(np.abs(step).max(), 1e-12))
            shift, slope = shift - step[0], slope - step[1]
            if np.abs(step).max() < 1e-8:
                break
        return float(shift), float(slope)
    from scipy.optimize import minimize

    real = np.eye(x.shape[1])[actual]

    def cost(way: np.ndarray) -> tuple[float, np.ndarray]:
        shift, slope = way[:-1], way[-1]
        z = shift + slope * x
        z = z - z.max(axis=1, keepdims=True)
        p = np.exp(z)
        total = p.sum(axis=1, keepdims=True)
        p /= total
        value = -weight @ ((real * z).sum(axis=1) - np.log(total[:, 0]))
        gap = weight[:, None] * (p - real)
        value += 0.5 * ((shift**2).sum() + (slope - 1) ** 2)
        return value, np.append(gap.sum(axis=0) + shift, (gap * x).sum() + slope - 1)

    found = minimize(cost, np.append(np.zeros(x.shape[1]), 1.0), jac=True, method="L-BFGS-B").x
    return found[:-1], float(found[-1])


def _of_levels(actual: np.ndarray, x: np.ndarray, weight: np.ndarray, level: float) -> tuple[float, float]:
    """The same for answers that stand for a level, such as the middle: for each slope the best shift is a level of
    what is left, and the slope is searched."""
    from scipy.optimize import minimize_scalar

    def shift(slope: float) -> float:
        return core.weighted_level(actual - slope * x, weight, level)

    def cost(slope: float) -> float:
        gap = actual - slope * x - shift(slope)
        return float(weight @ np.maximum(level * gap, (level - 1) * gap))

    slope = float(minimize_scalar(cost, bounds=(-2, 3), method="bounded", options={"maxiter": 25}).x)
    return shift(slope), slope


# ---- words


def _named(group: dict) -> str:
    """A model cannot know a column that is no input, such as one that is filled in later."""
    said = f"{group['column']} = {group['value']}"
    return said if group.get("input", True) else f"{said} ({group['column']} is not an input)"


def _words(group: dict, whole: float) -> str:
    r = group["relative"]
    said = (
        "no better than a simple guess"
        if r >= 1
        else "little better than a simple guess"
        if r >= 0.9
        else f"its error is {pct(r, 0)} of that of a simple guess, for all rows {pct(whole, 0)}"
    )
    text = f"{_named(group)}, {plural(group['rows'], 'row')}: {said}"
    if group["weak"]:
        return f"{text}, and a correction for this group would lower the error."
    return f"{text}."


CAREFUL = (
    "That none is found does not mean that there is none. A group that is harder to predict proves neither a mistake nor "
    "unfairness."
)


def lines(found: dict) -> list[str]:
    """What was found, as people read it."""
    out = [found["sentence"], *(f"  {g['sentence']}" for g in found["weak"])]
    if found["harder"]:
        out += ["Only harder to predict:", *(f"  {g['sentence']}" for g in found["harder"])]
    if found["rows"] >= LEAST:
        out.append(
            f"Looked at {plural(found['groups_tried'], 'group')} of {plural(len(found['columns']), 'column')}, with at "
            f"least {num(found['asked']['smallest'])} rows in each half of {num(found['rows'])} validation rows. {CAREFUL}"
        )
        if words := findable_words(found):
            out.append(words)
    return out


def finding(store: Store, run: str | int, **options: Any) -> dict:
    """Weak spots in the form the report keeps."""
    found, run = weak_spots(store, run, **options), training.get_run(store, run)
    out = {
        "title": f"Where run {run['id']} is weakest",
        "table": run["table"],
        "run": run["id"],
        **part(found),
        "scope": f"Validation rows of split {run['split'][:8]}",
        "method": run["label"],
    }
    return {k: v for k, v in out.items() if v not in (None, [])}


def part(found: dict) -> dict:
    """The same as a part of the whole result."""
    rows = [
        {
            "group": _named(g),
            "rows": g["rows"],
            "relative": g["relative"],
            "said": "a correction would help" if g["weak"] else "only harder to predict",
        }
        for g in [*found["weak"], *found["harder"]]
    ]
    out: dict[str, Any] = {
        "text": " ".join([found["sentence"], *(g["sentence"] for g in found["weak"])]),
        "note": CAREFUL,
    }
    if rows:
        out |= {
            "columns": [
                {"key": "group", "label": "Group", "num": False},
                {"key": "rows", "label": "Rows", "num": True},
                {"key": "relative", "label": "Error beside a simple guess (1 is the same)", "num": True},
                {"key": "said", "label": "What it means", "num": False},
            ],
            "rows": rows,
        }
    return out
