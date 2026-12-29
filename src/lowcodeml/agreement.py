"""Do raters or instruments agree? For labels it is kappa: Cohen for two raters, with weights where the labels have an
order, and Fleiss for three or more. For numbers it is Bland and Altman: how far two readings of the same thing lie apart.
That two columns go together, as a high correlation says, is not the same as agreement."""

from __future__ import annotations

import math
from collections.abc import Sequence
from itertools import combinations
from statistics import NormalDist

import numpy as np
import polars as pl
import scipy

from . import codes, counted, stats
from .kinds import steps_of
from .portable import PipelineError
from .project import Store
from .testlog import logged, record

ALPHA = round(1 - stats.LEVEL, 6)
WEIGHTS = ("linear", "squared")
MOST_RATERS, MOST_LABELS = 10, 20
FEW = 30  # below this many rows the range of kappa is rough
WITHIN = NormalDist().inv_cdf(0.975)  # 95% of single differences; SciPy would load at every start
DRAWN = 2_000


@logged
def check_agreement(
    store: Store,
    table: str,
    columns: Sequence[str],
    *,
    kind: str | None = None,
    weights: str | None = None,
    order: Sequence[str] | None = None,
    where: str | None = None,
    family: str = "",
) -> dict:
    """Do two or more columns say the same about the same row? `columns` hold one rater or instrument each.

    `kind` is "labels" (kappa) or "numbers" (two instruments, Bland-Altman). Without it, columns of numbers are read as
    numbers. With `weights`, "linear" or "squared", labels that are further apart count as a larger disagreement. They then
    need an order: numbers have one, and `order` gives that of words, the lowest first."""
    columns = list(columns)
    if len(columns) < 2 or len(set(columns)) < len(columns):
        raise PipelineError("Choose two or more different columns, one for each rater or instrument.")
    if len(columns) > MOST_RATERS:
        raise PipelineError(f"Choose at most {MOST_RATERS} columns.")
    if kind not in (None, "labels", "numbers"):
        raise PipelineError("kind must be labels or numbers.")
    if weights not in (None, *WEIGHTS):
        raise PipelineError("weights must be linear or squared.")
    if order and not weights:
        raise PipelineError("An order is only used with weights. Choose linear or squared.")
    schema = stats.filtered(store, table, where)[0].collect_schema()
    numeric = all(schema[c].is_numeric() for c in columns if c in schema)
    if kind == "numbers" and not numeric:
        text = "Not every column holds numbers. Compare them as labels."
        raise PipelineError(text)
    numbers = kind != "labels" and weights is None and numeric
    if numbers and len(columns) > 2:
        raise PipelineError(
            "Numbers are compared for two instruments at a time. Choose two columns, or say that the numbers are labels, "
            "such as grades."
        )
    if weights and len(columns) > 2:
        raise PipelineError(
            "Weights are for two raters. With three or more every disagreement counts the same."
        )
    df, n, checks, scope = stats._rows(store, table, columns, where, counts=[] if numbers else columns)
    checks += stats._repeated_check(store, table, columns, where)
    if numbers:
        result, more = _of_numbers(
            stats._numeric(df, columns[0]), stats._numeric(df, columns[1]), columns, counted.least(store)
        )
        call = f"print(agreement.of_numbers(*(df[c].cast(pl.Float64).to_numpy() for c in {columns!r})))\n"
    else:
        result, more, names = _of_labels(store, table, df, columns, weights, order)
        call = (
            f"places = { ({name: i for i, name in enumerate(names)})!r}\n"
            f"given = df.select(agreement.as_text(pl.col({columns!r})).replace_strict(places, return_dtype=pl.Int64)).to_numpy()\n"
            f"print(agreement.of_labels(given, {len(names)}, {weights!r}))\n"
        )
    result |= {
        "question": f"Do {_and(columns)} agree?",
        "n": n,
        "checks": checks + more,
        "scope": scope,
        "code": stats._load(store, table, columns, where) + "\nfrom lowcodeml import agreement\n\n" + call,
    }
    variables = {
        "columns": columns,
        "kind": kind,
        "weights": weights,
        "order": list(order) if order else None,
        "where": where,
    }
    return record(store, table, result, variables, family)


# ---- the numbers


def as_text(column: pl.Expr) -> pl.Expr:
    """Labels as text, in which 1 and 1.0 are the same."""
    return column.cast(pl.String).str.replace(r"^(-?\d+)\.0+$", "$1")


def of_labels(given: np.ndarray, labels: int, weights: str | None = None) -> dict:
    """Kappa of raters that each gave every row a label, one column for each rater. Cohen for two and Fleiss for more.

    The range follows from how much each row adds, on the scale of log(1 - kappa), so that it stays below 1 and holds
    better in small tables than one of the same length to both sides."""
    n, raters = given.shape
    places = np.arange(labels)
    if raters == 2:
        apart = np.abs(np.subtract.outer(places, places)) / max(labels - 1, 1)
        alike = 1 - (apart if weights == "linear" else apart**2 if weights == "squared" else (apart > 0))
        first, second = (np.bincount(given[:, i], minlength=labels) / n for i in (0, 1))
        by_first, by_second = alike @ second, first @ alike
        same = alike[given[:, 0], given[:, 1]].astype(float)
        chance = float(first @ alike @ second)
        moves = by_first[given[:, 0]] + by_second[given[:, 1]]
    else:
        counts = (given[:, :, None] == places).sum(axis=1).astype(float)
        share = counts.mean(axis=0) / raters
        same = ((counts**2).sum(axis=1) - raters) / (raters * (raters - 1))
        chance = float(share @ share)
        moves = 2 * counts @ share / raters
    seen = float(same.mean())
    if chance >= 1 - 1e-12:
        return {"kappa": None, "interval": None, "seen": seen, "chance": chance}
    kappa = (seen - chance) / (1 - chance)
    if kappa >= 1 - 1e-12:
        # All the same: at most so many rows could differ, by the exact range of a share.
        return {
            "kappa": 1.0,
            "interval": [1 - (1 - (ALPHA / 2) ** (1 / n)) / (1 - chance), 1.0],
            "seen": seen,
            "chance": chance,
        }
    adds = (same - (1 - kappa) * moves) / (1 - chance)
    error = math.sqrt(float(adds.var(ddof=1)) / n)
    if error <= 1e-12:  # one rater gave every row the same label, or no two rows differ in what they add
        return {"kappa": float(kappa), "interval": None, "se": None, "seen": seen, "chance": chance}
    reach = scipy.stats.t.isf(ALPHA / 2, n - 1) * error / (1 - kappa)
    return {
        "kappa": float(kappa),
        "interval": [
            max(-1.0, 1 - (1 - kappa) * math.exp(min(reach, 50))),
            1 - (1 - kappa) * math.exp(-reach),
        ],
        "se": error,
        "seen": seen,
        "chance": chance,
    }


def of_numbers(first: np.ndarray, second: np.ndarray) -> dict:
    """The average difference of two readings, and the limits between which 95% of single differences are expected. Their
    ranges are exact for differences with a normal shape (noncentral t)."""
    gap = first - second
    n, middle, sd = len(gap), float(gap.mean()), float(gap.std(ddof=1))
    error = sd / math.sqrt(n)
    half = scipy.stats.t.isf(ALPHA / 2, n - 1) * error
    if n <= 1_000:
        far = [
            float(scipy.stats.nct.ppf(q, n - 1, WITHIN * math.sqrt(n))) for q in (ALPHA / 2, 1 - ALPHA / 2)
        ]
        inner, outer = (f * error for f in far)
    else:
        wide = scipy.stats.t.isf(ALPHA / 2, n - 1) * sd * math.sqrt(1 / n + WITHIN**2 / (2 * (n - 1)))
        inner, outer = WITHIN * sd - wide, WITHIN * sd + wide
    return {
        "difference": middle,
        "interval": [middle - half, middle + half],
        "p": float(scipy.stats.ttest_1samp(gap, 0).pvalue) if sd else None,
        "sd": sd,
        "statistic": middle / error if error else None,
        "limits": [
            {"value": middle - WITHIN * sd, "interval": [middle - outer, middle - inner]},
            {"value": middle + WITHIN * sd, "interval": [middle + inner, middle + outer]},
        ],
    }


# ---- the words


def _and(names: Sequence[str]) -> str:
    return f"{', '.join(names[:-1])} and {names[-1]}"


def _most(share: float) -> str:
    """A share that never says all where it is only nearly all."""
    return f"{share:.0%}" if share == 1 or round(share, 2) < 1 else f"{math.floor(share * 1000) / 10:.1f}%"


def _of_labels(store: Store, table: str, df: pl.DataFrame, columns: list[str], weights, order):
    text = df.select(as_text(stats._label(c, df.schema[c])).alias(c) for c in columns)
    every = pl.concat([text[c].alias("all") for c in columns])
    there = set(every.unique())
    if not set.intersection(*(set(text[c]) for c in columns)):
        raise PipelineError(
            "The columns share no label, so they can't agree. Make the spellings the same on the Data page first."
        )
    if weights:
        numeric = all(df.schema[c].is_numeric() for c in columns)
        if order or not numeric:
            enum = df.schema[columns[0]] if len({df.schema[c] for c in columns}) == 1 else pl.String
            both = pl.concat([df[c].cast(enum).alias("all") for c in columns])
            names = steps_of(store, table, columns[0], both, order)
        else:
            names = sorted(there, key=float)
    else:
        names = sorted(there)
    if len(names) > MOST_LABELS:
        raise PipelineError(
            f"The columns hold {len(names)} different labels, and this is for up to {MOST_LABELS}. Compare amounts as numbers, "
            "or group the labels first."
        )
    if len(names) < 2:
        raise PipelineError("Every rater gave every row the same label, so kappa says nothing.")
    if weights and len(names) < 3:
        raise PipelineError(
            "With two labels there is only one step, so weights change nothing. Leave them out."
        )
    places = {name: i for i, name in enumerate(names)}
    given = text.select(pl.all().replace_strict(places, return_dtype=pl.Int64)).to_numpy()
    _enough(store, table, df, given)
    found = of_labels(given, len(names), weights)
    if found["kappa"] is None:
        raise PipelineError("Every rater gave every row the same label, so kappa says nothing.")
    said = codes.say(codes.codes_of(store, table), columns[0], names)
    rows, two = len(given), len(columns) == 2
    kappa, span = found["kappa"], found["interval"]
    fewest = counted.least(store)
    checks = []
    if rows < FEW:
        text_ = f"{rows} rows are few for kappa. Its range is rough below {FEW}."
        checks.append(stats._check("rows", False, text_))
    if two:
        shares = [np.bincount(given[:, i], minlength=len(names)) / rows for i in (0, 1)]
        most = float(max(((a + b) / 2) for a, b in zip(*shares, strict=True)))
    else:
        most = float(np.bincount(given.ravel(), minlength=len(names)).max() / given.size)
    if most > 0.8:
        text_ = (
            f"One label makes up {most:.0%} of the answers. Raters then agree often by chance alone, and kappa can be low "
            "although they rarely differ. Read the share of equal labels beside it."
        )
        checks.append(stats._check("one common label", False, text_))
    if two:
        gone = np.zeros((len(names), len(names)), dtype=int)
        np.add.at(gone, (given[:, 0], given[:, 1]), 1)
        off = gone - gone.T
        lean = float(
            (
                (off**2)[np.triu_indices(len(names), 1)]
                / np.maximum(gone + gone.T, 1)[np.triu_indices(len(names), 1)]
            ).sum()
        )
        pairs_seen = int((gone + gone.T)[np.triu_indices(len(names), 1)].astype(bool).sum())
        if pairs_seen:
            p = float(scipy.stats.chi2.sf(lean, pairs_seen))
            if p < ALPHA:
                how = f"{stats._p_text(p)}, Bowker's test" if fewest is None else "Bowker's test"
                text_ = f"The raters differ in one direction more than in the other ({how}). One of them gives some labels more often."
                checks.append(stats._check("one-sided differences", False, text_))
    equal = float((given == given[:, :1]).all(axis=1).mean())
    sentence = (
        f"{'Both raters' if two else f'All {len(columns)} raters'} gave {_most(equal)} of the rows the same label. "
        + (
            f"Allowing for the agreement that chance gives, kappa is {kappa:.2f} "
            + (
                f"(95% range {span[0]:.2f} to {span[1]:.2f}): "
                if span
                else "(no range, because every row says the same about it): "
            )
            + "0 is no better than chance and 1 is always the same label."
            + (" Labels that are close count in part." if weights else "")
        )
    )
    result = {
        "method": (
            f"Cohen's kappa{f' with {weights} weights' if weights else ''}"
            if two
            else f"Fleiss' kappa for {len(columns)} raters"
        ),
        "estimand": "How much of the agreement that chance leaves open the raters reach",
        "estimate": kappa,
        "interval": span,
        "statistic": None,
        "df": None,
        "p": None,
        "null_value": 0.0,
        "effect": None,
        "same_share": equal,
        # For an assistant these two would give away the small cells of the table.
        **({"seen": found["seen"], "chance": found["chance"]} if fewest is None else {}),
        "labels": said,
        "sentence": sentence,
    }
    if two:
        result["table"] = {"rows": said, "columns": said, "counts": gone.tolist()}
    else:
        result["raters"] = []
        for i, j in combinations(range(len(columns)), 2):
            one = of_labels(given[:, [i, j]], len(names))
            result["raters"].append(
                {
                    "first": columns[i],
                    "second": columns[j],
                    "kappa": one["kappa"],
                    "interval": one["interval"],
                    "same": float((given[:, i] == given[:, j]).mean()),
                }
            )
        if weights is None and any(df.schema[c].is_numeric() for c in columns):
            text_ = "The labels are numbers. Here 1 and 5 differ no more than 1 and 2. For two raters, weights allow for that."
            checks.append(stats._check("steps", True, text_))
    return result, checks, names


def _enough(store: Store, table: str, df: pl.DataFrame, given: np.ndarray) -> None:
    """An assistant isn't told when a few people are the only ones on whom the raters agree, or differ."""
    fewest = counted.least(store)
    if fewest is None:
        return
    differ = int((given != given[:, :1]).any(axis=1).sum())
    if any(0 < part < fewest for part in (differ, len(given) - differ)):
        raise PipelineError(
            f"The raters agree, or differ, on fewer than {fewest} people, so the answer is not sent. A person can see it on "
            "Explore.",
            "not_sent",
        )


def _of_numbers(
    a: np.ndarray, b: np.ndarray, columns: list[str], fewest: int | None = None
) -> tuple[dict, list[dict]]:
    first, second = columns
    found = of_numbers(a, b)
    gap, sd, p = found["difference"], found["sd"], found["p"]
    if not sd:
        raise PipelineError(
            f"{first} and {second} are the same in every row."
            if not gap
            else f"{first} and {second} differ by {stats.show(abs(gap))} in every row, so there is no spread to describe."
        )
    middle = (a + b) / 2
    low, high = (one["value"] for one in found["limits"])
    say = stats.show
    checks = []
    level = scipy.stats.linregress(middle, a - b) if np.ptp(middle) > 0 else None
    if level is not None and level.pvalue < ALPHA:
        text = (
            f"The difference changes with the size of the value ({stats._p_text(float(level.pvalue))}), so one average "
            "difference and one pair of limits don't fit small and large values alike. Look at the picture."
        )
        checks.append(stats._check("same difference at every size", False, text))
        away = np.abs(a - b - (level.intercept + level.slope * middle))
    else:
        away = np.abs(a - b - gap)
    if np.ptp(middle) > 0 and np.ptp(away) > 0:
        wider = scipy.stats.spearmanr(middle, away)
        if wider.pvalue < ALPHA:
            more = wider.statistic > 0
            text = (
                f"The differences spread {'more' if more else 'less'} for large values ({stats._p_text(float(wider.pvalue))}). "
                f"The limits are then too {'wide' if more else 'narrow'} for small values and too {'narrow' if more else 'wide'} for large ones."
                + (" Comparing the logarithms often helps." if more and min(a.min(), b.min()) > 0 else "")
            )
            checks.append(stats._check("same spread at every size", False, text))
    if len(a) >= 8:
        gaps = a - b
        shape = float(scipy.stats.shapiro(gaps[:5_000]).pvalue)
        beyond = (gaps < low) | (gaps > high)
        outside = float(beyond.mean())
        few = fewest is not None and beyond.sum() < fewest
        text = (
            f"{f'Fewer than {fewest}' if few else f'{outside:.1%}'} of the differences lie outside the limits; about 5% are expected. "
            + (
                "Their shape fits a normal one."
                if shape >= ALPHA
                else "Their shape is not normal, so the limits are rough."
            )
        )
        checks.append(
            stats._check(
                "shape of the differences", shape >= ALPHA or (len(a) > 200 and 0.03 <= outside <= 0.07), text
            )
        )
    if len(a) < FEW:
        checks.append(
            stats._check(
                "rows",
                False,
                f"{len(a)} rows are few, so the limits themselves are uncertain. See their ranges.",
            )
        )
    together = float(np.corrcoef(a, b)[0, 1]) if np.ptp(a) > 0 and np.ptp(b) > 0 else None
    if together is not None:
        text = f"The correlation is {together:.2f}. It says how well the two rise together, not whether they agree."
        checks.append(stats._check("correlation is not agreement", True, text))
    if np.unique(np.concatenate([a, b])).size <= 10 and (a == a.round()).all() and (b == b.round()).all():
        text = "The columns hold a few whole numbers. If they are grades or steps, compare them as labels with weights."
        checks.append(stats._check("numbers or grades", False, text))
    more = "more" if gap >= 0 else "less"
    clear = p is not None and p < ALPHA
    span = stats.ranged(*found["interval"], gap, "less", "more")
    sentence = (
        f"{first} gives on average {say(abs(gap))} {more} than {second} ({span}, {stats._p_text(p)})"
        + ("." if clear else ", which could be chance.")
        + f" For a single row, expect {first} minus {second} to lie between {say(low)} and {say(high)} in 95% of cases. "
        "Whether that is close enough is for you to say, not for a p-value."
    )
    pick = np.arange(len(a))
    if len(a) > DRAWN:
        pick = np.sort(np.random.default_rng(0).choice(len(a), DRAWN, replace=False))
    return {
        "method": "Bland-Altman limits of agreement",
        "estimand": f"Average of {first} minus {second}",
        "estimate": gap,
        "interval": found["interval"],
        "statistic": found["statistic"],
        "df": len(a) - 1,
        "p": p,
        "null_value": 0.0,
        "effect": None,
        "spread": sd,
        "limits": found["limits"],
        "correlation": together,
        "points": [[float(middle[i]), float(a[i] - b[i])] for i in pick],
        "sentence": sentence,
    }, checks


__all__ = ["as_text", "check_agreement", "of_labels", "of_numbers"]
