"""Groups of similar rows and unusual rows: patterns in a table that has nothing to predict.

A result is stored as a run, next to the trained models, so it can score new rows, be registered, served
and exported in the same way. Any table can be searched, in any kind of project. Rows set aside for a final
test stay out, as everywhere else.
"""

from __future__ import annotations

import math
import shutil
import time
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl

from . import codes, locked, networks, originals, own_code, portable_network, sql, store_files
from . import data as tables
from . import portable as core
from . import rules as table_rules
from .folds import usable_cores
from .portable import ROW, PipelineError
from .profile import suspects
from .project import Store, now, write_json
from .training import (
    GROUP_NAMES,
    SMALL_TABLE,
    PeakMemory,
    Progress,
    _check_scoring,
    _check_weights,
    _code_sha,
    environment,
    get_run,
    get_split,
    list_runs,
    scoring_plan,
    silent,
    trained,
)

FEWEST_ROWS = 20
MOST_TRIED = 10  # groups, when the number is chosen from the data
TRIAL_ROWS = 20_000
MAP_ROWS = 1_500
LISTED = 50  # unusual rows kept with their reasons
SHOWN_ROWS, SHOWN_COLUMNS = 20, 15  # of these, in the picture of rows by columns
SHUFFLES = 3
HANDLE = (10, 1000)  # rows that somebody can check, when nobody says how many
FEW_KNOWN, MANY_KNOWN = (
    10,
    50,
)  # known cases: below the first only counts, from the second a target is worth it
CLEAR = ("silhouette", "davies_bouldin", "calinski_harabasz")  # scores for how clear groups are
CLEARER = 0.03  # silhouette above that of one cloud; less than this is luck
STABLE = {"clustering": 0.6, "anomaly": 0.5}  # below this, a warning and a failed promotion gate
DOUBTFUL = (
    0.75  # a group that comes back by less may be there by chance; below STABLE nobody should rely on it
)
GROUP_PREP = {"transform": "auto", "outliers": "far"}  # else a few very large values make the groups
SKEWED = 1.0  # from here `transform=auto` pulls a tail in
SAME_GROUP = 0.75  # rows in both, out of rows in either, from which a name is offered to a new group
LONGEST_NAME, LONGEST_NOTE = 60, 500
APART_ROWS, APART_SHARE = 20, 0.005  # rows beyond a gap that may be a group of their own


def find_groups(
    store: Store,
    table: str,
    groups: int | None = None,
    *,
    method: str = "kmeans",
    metric: str | None = None,
    features: list[str] | None = None,
    prep: dict | str | None = None,
    learn_weight: bool = True,
    meanings: dict[str, str] | str | None = None,
    seed: int = 42,
    threads: int | None = None,
    label: str = "",
    progress: Progress = silent,
) -> dict:
    """Put similar rows together. Without `groups`, 2 to 10 are tried and the clearest number is used.

    Long tails are pulled in and far values limited first, unless `prep` says otherwise:
    `{"transform": "none", "outliers": "keep"}` compares the plain numbers.

    `metric` says what clear means: silhouette, davies_bouldin, calinski_harabasz, or for a mixture bic.

    When a column has the role weight, k-means counts each row by it, and shares and averages are those of the
    population. The other methods refuse it; `learn_weight` false goes on as if every row counted the same."""
    allowed = [*CLEAR, *(["bic"] if method == "gaussian_mixture" else [])]
    if metric is not None and metric not in allowed:
        raise PipelineError(f"Unknown metric '{metric}' for {method}. Use one of: {', '.join(allowed)}.")
    if metric is not None and groups is not None:
        raise PipelineError("A metric chooses the number of groups. Leave one of the two out.", "usage")
    params = {} if groups is None else {"groups": groups}
    settings = {"features": features, "prep": prep, "seed": seed, "threads": threads, "label": label}
    settings |= {"learn_weight": learn_weight, "meanings": meanings}
    return _find(store, table, "clustering", method, params, metric=metric, progress=progress, **settings)


def find_unusual(
    store: Store,
    table: str,
    share: float | None = None,
    *,
    handle: str | tuple[int, int] | None = None,
    known: str | dict | None = None,
    rest_checked: bool = False,
    method: str = "distance",
    params: dict | None = None,
    features: list[str] | None = None,
    prep: dict | str | None = None,
    learn_weight: bool = True,
    meanings: dict[str, str] | str | None = None,
    seed: int = 42,
    threads: int | None = None,
    label: str = "",
    progress: Progress = silent,
) -> dict:
    """Rank rows by how unusual they are and flag the top ones. How many is a choice, not a finding.

    `handle` says how many rows you can check, such as "20/1000": 20 out of every 1,000. Without it, 10 are. `share`
    says the same as a share. `known` names cases that are known to be wrong, such as "fraud=1". They never change
    the answer: after the ranking is done, they show how many of them it found. `rest_checked` says that all other
    rows were checked too and are fine; only then can the flags be called right or wrong.

    No method here can count rows by a weight. With a column of that role, `learn_weight` false goes on without."""
    if share is not None and handle is not None:
        raise PipelineError("Give either the rows you can check or a share, not both.", "usage")
    if share is None:
        handle = _handled(handle or HANDLE)
        share = handle[0] / handle[1]
    if isinstance(share, bool) or not isinstance(share, int | float) or not 0 < share < 0.5:
        raise PipelineError("The share of unusual rows must be above 0 and below 0.5, such as 0.01 for 1%.")
    if rest_checked and not known:
        raise PipelineError("Name the column with the known cases, such as fraud=1.", "usage")
    asked = {"handle": handle, "known": _known_named(known) if known else None, "rest_checked": rest_checked}
    settings = {"features": features, "prep": prep, "seed": seed, "threads": threads, "label": label}
    settings |= {"learn_weight": learn_weight, "meanings": meanings}
    return _find(
        store, table, "anomaly", method, params or {}, share=share, asked=asked, progress=progress, **settings
    )


def _handled(handle: Any) -> list[int]:
    """Rows to check, out of how many: "20/1000" becomes [20, 1000]."""
    parts = handle.split("/") if isinstance(handle, str) else handle
    try:
        few, many = (int(str(p).replace(",", "").strip()) for p in parts)
    except (TypeError, ValueError):
        raise PipelineError(
            f"Write the rows you can check as two whole numbers, such as 20/1000. Got: {handle!r}.", "usage"
        ) from None
    if not 0 < few < many / 2:
        raise PipelineError(
            "The rows you can check must be at least 1 and fewer than half of all rows, such as 20/1000."
        )
    return [few, many]


def _known_named(known: Any) -> dict:
    """The column and the value that mark a known case."""
    if isinstance(known, dict) and {"column", "value"} == set(known):
        return {"column": str(known["column"]), "value": str(known["value"])}
    column, sign, value = known.partition("=") if isinstance(known, str) else ("", "", "")
    if not sign or not column.strip() or not value.strip():
        raise PipelineError("Name known cases by a column and its value, such as fraud=1.", "usage")
    return {"column": column.strip(), "value": value.strip()}


# ---- what the search works on


def _weighed(source: dict, method: str, chosen: list[str], learn: bool, notes: list[str]) -> str | None:
    """The column that says how many cases a row stands for, if the search counts by it."""
    if (weight := source["weight"]) is None:
        return None
    named = f"The weights in '{weight}'"
    if source["once"]:
        named = f"The weights that let each '{source['once']}' count once"
    if weight in chosen:
        raise PipelineError(
            f"'{weight}' says how many cases a row stands for, so it cannot also be an input."
        )
    if not learn:
        notes.append(f"Every row counted the same. {named} were not used.")
        return None
    if method != "kmeans":
        label = core.PATTERNS[method]["label"]
        raise PipelineError(
            f"{label} cannot use {named[0].lower()}{named[1:]}. Groups with k-means can. To go on as if every row "
            "counted the same, turn off counting by weights (learn_weight=False, or --no-weight).",
            "no_weights",
        )
    return weight


def _columns(
    store: Store, table: str, schema: pl.Schema, features: list[str] | None
) -> tuple[list[str], list[str]]:
    """Columns to compare rows by, and notes on the ones that were left out."""
    names = [c for c in schema if c != ROW]
    roles, types = store.table_entry(table)["roles"], tables.table_types(store, table)
    if features:
        if unknown := [f for f in features if f not in names]:
            raise PipelineError(f"No column named {', '.join(unknown)}.", "column_missing")
        return list(dict.fromkeys(features)), []
    chosen, notes, out = [], [], tables.left_out(store, table)
    for name in names:
        role = roles.get(name)
        if role in ("target", "event"):
            notes.append(
                f"'{name}' is the column to predict and was left out. Name the inputs to include it."
            )
        elif role in ("id", "ignore", "group", "time", "weight"):
            continue
        elif role is None and out.get(name) == "empty":
            notes.append(f"'{name}' was left out: it has no value in any row.")
        elif role is None and tables.names_rows(name):
            notes.append(
                f"'{name}' only names the rows and was left out. Give it the role 'feature' to use it."
            )
        elif role is None and types.get(name) in core.TEXT_TYPES:
            notes.append(f"'{name}' is free text and was left out. Give it the role 'feature' to use it.")
        else:
            chosen.append(name)
    if not chosen:
        raise PipelineError("There are no columns left to compare rows by.", "no_features")
    return chosen, notes


def _check_prep(prep: dict | None, task: str) -> dict:
    """Limits, curves and bins work without a target. The rest needs one, or would hide the columns that the
    reasons and descriptions name."""
    usual = {"text": "labels", **(GROUP_PREP if task == "clustering" else {})}
    prep = core.check_prep({**usual, **(prep or {})})
    for settings in (prep, *prep["columns"].values()):
        for name in (
            "categories",
            "text",
            "interactions",
            "select",
            "pca",
            "groups",
            "unusual",
            "dates",
            "squeeze",
        ):
            if settings.get(name, "labels") not in ("labels", "all", "number", 0):
                raise PipelineError(
                    f"The preparation setting {name} only works when a model learns a target. Leave it out here."
                )
    return prep


def _source(store: Store, table: str) -> dict:
    """Where the rows come from, in the form that scoring, export and lineage need."""
    lock = tables.locks(store.manifest()).get(table)
    if lock:
        split = get_split(store, lock)
        if split["stale"]:
            raise PipelineError(
                "The table changed after its test rows were set aside. Create a new split first.",
                "stale_split",
            )
        keys = ("snapshot", "source_sha256", "types", "steps", "code_sha256", "settings", "target")
        return {
            **{k: split[k] for k in keys},
            "weight": split.get("weight"),
            "once": split.get("once"),
            "split": split["id"],
            "split_checksum": split["checksum"],
        }
    entry, once = store.table_entry(table), tables.counts_once(store, table)
    weight = next((c for c, r in entry["roles"].items() if r == "weight"), None)
    return {
        "snapshot": entry["snapshot"],
        "source_sha256": tables.table_meta(store, table)["source"]["sha256"],
        "types": tables.file_types(store, table),
        "steps": entry["steps"],
        "code_sha256": _code_sha(store, entry["steps"]),
        "settings": None,
        "target": next((c for c, r in entry["roles"].items() if r == "target"), None),
        "weight": f"1 / rows of {once}" if once else weight,
        "once": once,
        "split": None,
        "split_checksum": None,
    }


# ---- the search


def _find(
    store: Store,
    table: str,
    task: str,
    method: str,
    params: dict,
    *,
    share: float | None = None,
    asked: dict | None = None,
    metric: str | None = None,
    features: list[str] | None,
    prep: dict | str | None,
    learn_weight: bool,
    meanings: dict[str, str] | str | None,
    seed: int,
    threads: int | None,
    label: str,
    progress: Progress,
) -> dict:
    from . import (
        insight,  # it explains unusual rows, so it imports this module
        reuse,
    )

    started, clock = now(), time.perf_counter()
    params, drawn = core.check_pattern(method, task, params), None
    if method == "autoencoder":
        if why := portable_network.installed():
            raise PipelineError(why, "missing_package")
        if params["network"]:
            drawn = networks.get_network(store, params["network"])
            params["network"] = f"{drawn['name']}@{drawn['version']}"
    if core.PATTERNS[method].get("needs") == "pyod" and (why := core.pyod_missing()):
        raise PipelineError(why, "missing_package")
    prep, mark = reuse.split_prep(prep)
    prep = dict(core.AUTO_PREP) if prep == "auto" else prep
    locked.may_learn(store, table)
    source = _source(store, table)
    tables.wait_for_yes(store, table)
    lf, scope = tables.scoped_scan(store, table)
    made_from = {table: tables.fingerprint(store, table)}
    if source["once"]:  # rows that were set aside with a split have this weight as a column
        lf = lf.drop(source["weight"], strict=False)
    schema, asked = lf.collect_schema(), asked or {}
    chosen, notes = _columns(store, table, schema, features)
    if case := asked.get("known"):
        chosen = _without_known(store, table, schema, source, case["column"], chosen, features, notes)
    notes += tables.outdated_note(store, table)
    if mark:
        prep, said = reuse.for_columns(prep, mark, chosen, table, list(schema))
        notes += said
        # It names every setting. Those left as they are for models are left as they are here.
        prep = {k: v for k, v in prep.items() if v != core.DEFAULT_PREP.get(k)}
    meant, said = codes.for_models(store, table, lf, chosen, meanings, distances=True)
    notes += said
    prep = _check_prep(codes.add_to(prep or {}, meant), task)
    if "keep" in [s.get("numeric_missing") for s in (prep, *prep["columns"].values())]:
        raise PipelineError(
            "Rows with gaps cannot be compared. Fill missing numbers with median, mean or zero."
        )
    weight = _weighed(source, method, chosen, learn_weight, notes)
    once = source["once"] if weight else None
    core.check_prep(prep, chosen)
    core.check_compared(schema, chosen, prep)
    [prep], chosen = core.read_groups([prep], chosen)
    id_column = next((c for c, r in store.table_entry(table)["roles"].items() if r == "id"), None)
    inputs, steps = scoring_plan(
        source["steps"], {*chosen, *filter(None, [id_column])}, source["types"], source["target"] or ""
    )
    progress("Loading rows", None)
    read = list(dict.fromkeys([ROW, *filter(None, [id_column, once or weight]), *chosen]))
    df = lf.select(read).collect()
    if once:
        df = df.with_columns(core.once_each(once).alias(weight))
        notes.append(
            f"Each '{once}' counts once, however many rows it has, also in shares and averages. "
            f"{df.height:,} rows of {df[once].n_unique():,}."
        )
    elif weight:
        notes += _check_weights(df[weight])
        much = core.effective_rows(df[weight].cast(pl.Float64).to_numpy())
        notes.append(
            f"Each row counts by '{weight}', so shares and averages are those of the population. "
            f"{df.height:,} rows tell about as much as {much:,.0f} equal ones."
        )
    if df.height < FEWEST_ROWS:
        raise PipelineError(f"{df.height} rows are too few. At least {FEWEST_ROWS} are needed.")
    if (params.get("groups") or 2) * 5 > df.height:
        raise PipelineError(f"{df.height} rows are too few for {params['groups']} groups. Use fewer groups.")
    if threads is None:
        # Many short fits: with more threads they wait for each other, above all on a busy computer.
        threads = 1 if df.height < SMALL_TABLE else min(2, usable_cores())
    name = "group" if task == "clustering" else "unusual"
    spec = {
        "task": task,
        "target": f"{name}_found" if id_column and id_column.startswith(name) else name,
        "target_type": "integer" if task == "clustering" else "boolean",
        "classes": None,
        "labels": None,
        "id": id_column,
        "features": chosen,
        "inputs": inputs,
        "steps": steps,
        "prep": prep,
        **({"prep_from": mark} if mark else {}),
        "model": method,
        "params": params,
        "share": share,
        "log_target": False,
        "threshold": None,
        "split": source["settings"],
        "seed": seed,
        "threads": threads,
        **({"networks": {params["network"]: drawn["graph"]}} if drawn else {}),
        **table_rules.for_model(store, table, source["steps"], inputs, steps),
        **table_rules.learned_signs(store, table, inputs, steps),
        **({"weight": weight} if weight else {}),
        **({"once": once} if once else {}),
    }
    code = own_code.require(store.path / "steps.py").read_bytes() if source["code_sha256"] else None
    with PeakMemory() as memory:
        trials, usual, chosen_by = [], None, None
        if task == "clustering" and params["groups"] is None:
            chosen_by = metric or ("bic" if method == "gaussian_mixture" else "silhouette")
            trials = _try_numbers(df, spec, chosen_by, progress)
            spec["params"] = {"groups": next(t["groups"] for t in trials if t["chosen"])}
        progress("Learning from all rows", None)
        fitted = core.fit_pipeline(df, spec)
        if method == "gmm":  # the checks below learn as many kinds
            spec["params"] = fitted["spec"]["params"]
        if steps:
            progress("Checking that raw rows can be scored", None)
            _check_scoring(store, source, df, fitted, code)
        progress("Answering every row", None)
        values, _ = core.predict_pipeline(fitted, df)
        returned: list[list] = []
        rounds = core.check_patterns(
            df,
            spec,
            fitted,
            lambda done, of: progress(f"Check {done} of {of} on half of the rows", done / of),
            returned,
        )
        summary = core.summarize(rounds)
        progress("Describing the result", None)
        view = _view(df, fitted, values)
        if task == "clustering":
            answers = core.group_numbers(values)
            view |= _describe_groups(df, chosen, answers, values, fitted)
            view |= {"prepared": _prepared(fitted["prep"]), **_unseen(df, fitted)}
            for group, back in zip(view["groups"], zip(*returned, strict=True), strict=True):
                known = [b for b in back if b is not None]
                group["comes_back"] = float(np.mean(known)) if known else None
                group["comes_back_lowest"] = min(known, default=None)
            _suggest_names(view)
            _offer_names(store, table, source["snapshot"], df[ROW], answers, view["groups"])
            view["shuffled_silhouette"] = _shuffled(df, spec)
            view["one_cloud_silhouette"] = _one_cloud(df, fitted)
            notes += _group_notes(view, summary, trials)
        else:
            answers = values
            usual = _usual(df, fitted)
            view |= _describe_unusual(df, fitted, values, usual)
            if method == "neighbours" and df.height < core.SMALL:
                notes.append(
                    f"With fewer than {core.SMALL:,} rows this method mostly misses rows that lie between two groups."
                )
            if method == "gmm":
                view["kinds"] = _kinds(df, chosen, fitted)
            notes += _unusual_notes(view, summary, share, asked.get("handle"))
            if case:  # only now, when nothing can change any more
                case = _check_known(store, table, lf, df, fitted, values, case, asked["rest_checked"])
                notes += _known_notes(case)
            if method == "autoencoder":
                progress("Asking two simpler methods", None)
                view["beside"] = _simpler(df, spec, values >= fitted["spec"]["threshold"], lf, case)
                notes += _beside_notes(view, case)
                view["learning"], view["rebuilt"] = fitted["model"]["network"]["learning"], _rebuilt(fitted)
    notes += fitted["model"]["notes"]

    with store.new_folder("runs") as work:
        engine = Path(core.__file__).read_bytes()
        (work / "portable.py").write_bytes(engine)
        if method == "autoencoder":
            shutil.copyfile(portable_network.__file__, work / "portable_network.py")
        if code is not None:
            (work / "steps.py").write_bytes(code)
        write_json(work / "model.json", fitted)
        if usual:
            write_json(work / insight.CENTER, {"usual": usual})
        kept = {ROW: df[ROW], "answer": answers, **({"weight": df[weight]} if weight else {})}
        store_files.write(store, pl.DataFrame(kept), work / "rows")
        run = {
            "created": started,
            "label": label or core.PATTERNS[method]["label"],
            "task": task,
            "model": method,
            "metric": "silhouette" if task == "clustering" else "stability",
            "table": table,
            "scope": scope["note"],
            **{k: source[k] for k in ("snapshot", "source_sha256", "split", "split_checksum", "types")},
            "steps": source["steps"],
            "origins": sql._origins(store, [table]),
            "made_from": made_from,
            "target": source["target"],
            "strategy": None,
            "spec": fitted["spec"],
            "summary": summary,
            "folds": rounds,
            "baseline": None,
            "trials": trials,
            "best_trial": None,
            "chosen_by": chosen_by,
            "result": view,
            **({"handle": asked["handle"], "known": case} if task == "anomaly" else {}),
            "rows": df.height,
            "rows_checksum": core.folds_checksum(df[ROW].to_numpy(), np.zeros(df.height)),
            "test_exposed": False,
            "device": {"requested": "cpu", "actual": "cpu", "reason": None},
            "seconds": round(time.perf_counter() - clock, 2),
            "peak_memory_mb": round(memory.peak / 2**20),
            "environment": environment(),
            "portable_sha256": core.hashlib.sha256(engine).hexdigest(),
            "notes": notes,
        }
        run |= originals.remember(store, source["snapshot"], fitted["spec"], work)
        write_json(work / "run.json", run)
    return trained(store, "groups found" if task == "clustering" else "unusual rows found")


def _try_numbers(df: pl.DataFrame, spec: dict, metric: str, progress: Progress) -> list[dict]:
    """Fit 2 to 10 groups on a sample, and choose the number with the best score."""
    sample = df[core.some_rows(df.height, TRIAL_ROWS, spec["seed"])]
    few = core.some_rows(sample.height, core.CHECK_ROWS, spec["seed"])
    numbers = range(2, min(MOST_TRIED, sample.height // 10) + 1)
    trials = []
    for k in numbers:
        progress(f"Trying {k} groups", (k - 2) / len(numbers))
        try:
            fitted = core.fit_patterns(sample, {**spec, "params": {"groups": k}})
        except PipelineError:
            if trials:  # fewer different rows than groups
                break
            raise
        x, _ = core.apply_prep(sample[few], fitted["prep"])
        found = core.group_numbers(core.predict_patterns(fitted["model"], x))
        blank = dict.fromkeys(CLEAR)
        scores = {**blank, **core.group_scores(x, found), "bic": fitted["model"].get("bic")}
        trials.append({"groups": k, **scores})
    known = [t for t in trials if t[metric] is not None] or trials[:1]
    best = min(known, key=lambda t: 0 if t[metric] is None else core.loss(metric, t[metric]))
    return [{**t, "chosen": t is best} for t in trials]


def _shuffled(df: pl.DataFrame, spec: dict) -> float:
    """The silhouette after each column was shuffled on its own. That breaks every link between columns, so
    groups that are no clearer than these come from single columns or from nothing."""
    from sklearn.metrics import silhouette_score

    sample = df[core.some_rows(df.height, core.CHECK_ROWS, spec["seed"])]
    scores = []
    for number in range(SHUFFLES):
        rng = np.random.default_rng([spec["seed"], 1000 + number])
        mixed = sample.with_columns(sample[c][rng.permutation(sample.height)] for c in spec["features"])
        fitted = core.fit_patterns(mixed, spec)
        x, _ = core.apply_prep(mixed, fitted["prep"])
        found = core.group_numbers(core.predict_patterns(fitted["model"], x))
        several = 1 < len(np.unique(found)) < len(found)
        scores.append(float(silhouette_score(x, found)) if several else 0.0)
    return float(np.mean(scores))


def _one_cloud(df: pl.DataFrame, fitted: dict) -> float:
    """The silhouette in one cloud without groups, whose columns go together as strongly as the real ones.

    Shuffling breaks those links, so related columns alone already look clearer than shuffled data."""
    from sklearn.metrics import silhouette_score

    spec = fitted["spec"]
    sample = df[core.some_rows(df.height, core.CHECK_ROWS, spec["seed"])]
    x, weight = core.apply_prep(sample, fitted["prep"])[0], core.row_weights(sample, spec)
    x, scores = x.astype(np.float64), []
    _, sizes, ways = np.linalg.svd(x - x.mean(axis=0), full_matrices=False)
    shape = sizes[:, None] * ways / math.sqrt(max(len(x) - 1, 1))
    for number in range(SHUFFLES):
        rng = np.random.default_rng([spec["seed"], 2000 + number])
        cloud = x.mean(axis=0) + rng.standard_normal((len(x), len(shape))) @ shape
        model = core._fit_pattern(spec["model"], spec["params"], cloud, spec["seed"], spec["threads"], weight)
        found = core.group_numbers(core.predict_patterns(model, cloud))
        several = 1 < len(np.unique(found)) < len(found)
        scores.append(float(silhouette_score(cloud, found)) if several else 0.0)
    return float(np.mean(scores))


# ---- describing the result


def _view(df: pl.DataFrame, fitted: dict, values: np.ndarray) -> dict:
    """The rows on a flat map: the two directions in which they differ most (principal components)."""
    rows = core.some_rows(df.height, MAP_ROWS, fitted["spec"]["seed"])
    many = fitted["spec"]["task"] == "clustering"
    if not many:  # a random sample would miss most of the flagged rows
        rows = np.union1d(rows, np.argsort(-values, kind="stable")[:LISTED])
    learn = core.apply_prep(df[core.some_rows(df.height, TRIAL_ROWS, 0)], fitted["prep"])[0].astype(float)
    x = core.apply_prep(df[rows], fitted["prep"])[0].astype(float)
    middle = learn.mean(axis=0)
    _, sizes, ways = np.linalg.svd(learn - middle, full_matrices=False)
    ways = ways[:2] * np.sign(ways[:2][np.arange(len(ways[:2])), np.abs(ways[:2]).argmax(axis=1)])[:, None]
    places, names = (x - middle) @ ways.T, core.prep_names(fitted["prep"])
    if places.shape[1] < 2:
        places = np.column_stack([places, np.zeros(len(places))])
    share = (sizes**2 / np.sum(sizes**2))[:2].tolist()
    answers = core.group_numbers(values)[rows] if many else values[rows] >= fitted["spec"]["threshold"]
    return {
        "map": {
            "row": (df[ROW].to_numpy()[rows] + 1).tolist(),
            "x": np.round(places[:, 0], 4).tolist(),
            "y": np.round(places[:, 1], 4).tolist(),
            "answer": answers.tolist(),
            "share": [*share, 0.0][:2],
            "axes": [[names[i] for i in np.argsort(-np.abs(w), kind="stable")[:2]] for w in ways],
        }
    }


def _plain(value: Any, dtype: pl.DataType) -> Any:
    """One value in a form that JSON can hold."""
    return tables.json_rows(pl.DataFrame({"v": pl.Series([value], dtype=dtype)}))[0]["v"]


def _describe_groups(
    df: pl.DataFrame, features: list[str], answers: np.ndarray, values: np.ndarray, fitted: dict
) -> dict:
    """Size of each group and how each column differs in it from all rows, in standard deviations. With weights,
    shares and averages count each row by them."""
    k, columns = values.shape[1], []
    weight = core.row_weights(df, fitted["spec"])
    much = None if weight is None else pl.Series(weight)
    sizes = np.bincount(answers, minlength=k + 1)[1:]
    inside = [pl.Series(answers == g + 1) for g in range(k)]
    for name in features:
        column = df[name]
        if column.null_count() == column.len():
            continue
        if core._is_numeric(column.dtype):
            numbers = pl.Series(core._as_float(column)).fill_nan(None)
            spread, overall = _spread(numbers, much), _mean(numbers, much)
            entry = {"column": name, "kind": "yes" if column.dtype == pl.Boolean else "number"}
            entry["overall"] = _average(column, much)
            entry["groups"] = []
            for rows in inside:
                mean = _mean(numbers, much, rows)
                shift = (mean - overall) / spread if spread and mean is not None else 0.0
                entry["groups"].append({"value": _average(column, much, rows), "difference": shift})
        else:
            text = column.cast(pl.String).fill_null(core.MISSING)
            shares = _label_shares(text, much)
            top = max(shares, key=lambda v: (shares[v], v))
            entry = {"column": name, "kind": "label", "overall": {"label": top, "share": shares[top]}}
            entry["groups"] = []
            for rows in inside:
                mine = _label_shares(text, much, rows) or {top: 0.0}
                common = max(mine, key=lambda v: (mine[v], v))
                usual = shares[common]
                shift = (mine[common] - usual) / max((usual * (1 - usual)) ** 0.5, 1e-9)
                telling = {"label": common, "share": mine[common], "usual": usual}
                entry["groups"].append({"value": telling, "difference": shift})
            # Every group has its own most common label. To compare groups, they must be asked about the same one.
            telling = max(entry["groups"], key=lambda g: abs(g["difference"]))["value"]["label"]
            usual = shares[telling]
            mine = [float(_mean(text == telling, much, rows) or 0.0) for rows in inside]
            spread = max((usual * (1 - usual)) ** 0.5, 1e-9)
            entry["compared"] = {
                "label": telling,
                "shares": mine,
                "usual": usual,
                "differences": [(share - usual) / spread for share in mine],
            }
        columns.append(entry)
    groups, sums = [], sizes if weight is None else np.bincount(answers, weight, minlength=k + 1)[1:]
    for g in range(k):
        ranked = sorted(columns, key=lambda c: -abs(c["groups"][g]["difference"]))
        close = np.abs(values[answers == g + 1, g])
        groups.append(
            {
                "group": g + 1,
                "rows": int(sizes[g]),
                "share": float(sums[g] / (df.height if weight is None else sums.sum())),
                "sure": float(close.mean()) if len(close) and fitted["model"]["kind"] == "mixture" else None,
                "traits": [_trait(c, g) for c in ranked[:3] if abs(c["groups"][g]["difference"]) >= 0.2],
            }
        )
    return {"groups": groups, "columns": columns}


def _mean(column: pl.Series, weight: pl.Series | None, rows: pl.Series | None = None) -> float | None:
    """The average of the values that are not blank, each counted by its weight."""
    if rows is not None:
        column, weight = column.filter(rows), None if weight is None else weight.filter(rows)
    if weight is None:
        return column.mean()
    known = weight.filter(column.is_not_null()).sum()
    return float((column.cast(pl.Float64) * weight).sum() / known) if known else None


def _spread(numbers: pl.Series, weight: pl.Series | None) -> float:
    if weight is None:
        return numbers.std(ddof=0) or 0.0
    return math.sqrt(_mean((numbers - _mean(numbers, weight)) ** 2, weight) or 0.0)


def _label_shares(
    text: pl.Series, weight: pl.Series | None, rows: pl.Series | None = None
) -> dict[str, float]:
    if rows is not None:
        text, weight = text.filter(rows), None if weight is None else weight.filter(rows)
    if weight is None:
        return dict(text.value_counts(normalize=True, name="__rows").iter_rows())
    sums = pl.DataFrame({"v": text, "w": weight}).group_by("v").agg(pl.col("w").sum() / weight.sum())
    return dict(sums.iter_rows())


def _average(column: pl.Series, weight: pl.Series | None = None, rows: pl.Series | None = None) -> Any:
    if rows is not None:
        column, weight = column.filter(rows), None if weight is None else weight.filter(rows)
    if column.null_count() == column.len():
        return None
    if column.dtype.is_temporal():
        moments = column.cast(pl.Datetime("us"))
        if weight is None:
            return str(moments.mean())[:10]
        return str(pl.Series([round(_mean(moments.cast(pl.Int64), weight))]).cast(pl.Datetime("us"))[0])[:10]
    return float(_mean(column.cast(pl.Float64), weight))


def _trait(entry: dict, g: int) -> str:
    """What sets a group apart in one column, in words."""
    mine = entry["groups"][g]
    if entry["kind"] == "label":
        v = mine["value"]
        return f"{entry['column']} is {v['label']} in {v['share']:.0%} (all rows: {v['usual']:.0%})"
    if entry["kind"] == "yes":
        return f"{entry['column']} is yes in {mine['value']:.0%} (all rows: {entry['overall']:.0%})"
    if isinstance(mine["value"], str) or isinstance(entry["overall"], str) or mine["value"] is None:
        side = "later" if mine["difference"] > 0 else "earlier"
        return f"{entry['column']} is {side}: {mine['value']} on average (all rows: {entry['overall']})"
    side = "high" if mine["difference"] > 0 else "low"
    return f"{entry['column']} is {side}: {mine['value']:.4g} on average (all rows: {entry['overall']:.4g})"


# ---- names


def called(group: dict) -> str:
    """The number of a group, and its name when somebody gave it one."""
    return f"Group {group['group']}" + (f", {group['name']}" if group.get("name") else "")


def _suggest_names(view: dict) -> None:
    """A name for each group from the columns that stand out, such as "high money, low days"."""
    taken = set()
    for g, group in enumerate(view["groups"]):
        parts, name = [], None
        for entry in sorted(view["columns"], key=lambda c: -abs(c["groups"][g]["difference"]))[:4]:
            value, up = entry["groups"][g]["value"], entry["groups"][g]["difference"] > 0
            if abs(entry["groups"][g]["difference"]) < 0.5:
                break
            if entry["kind"] == "label":
                parts.append(f"{entry['column']} {value['label']}")
            elif entry["kind"] == "yes":
                parts.append(entry["column"] if up else f"not {entry['column']}")
            else:
                side = ("later", "earlier") if isinstance(value, str) else ("high", "low")
                parts.append(f"{side[0] if up else side[1]} {entry['column']}")
            if len(parts) >= 2 and ", ".join(parts) not in taken:
                break
        if parts and len(", ".join(parts)) <= LONGEST_NAME and ", ".join(parts) not in taken:
            name = ", ".join(parts)
            taken.add(name)
        group["suggested"] = name


def _offer_names(
    store: Store, table: str, snapshot: str, rows: pl.Series, answers: np.ndarray, groups: list[dict]
) -> None:
    """Offer the names of the last search of this table that has some, to groups with nearly the same rows."""
    for run in reversed(list_runs(store)):
        if run["task"] != "clustering" or run["table"] != table or run["snapshot"] != snapshot:
            continue
        if not any(g.get("name") for g in run["result"]["groups"]):
            continue
        earlier = store_files.read(store.path / "runs" / run["id"] / "rows")
        both = pl.DataFrame({ROW: rows, "now": answers}).join(earlier, on=ROW, how="full", coalesce=True)
        now_, before = both["now"].fill_null(0).to_numpy(), both["answer"].fill_null(0).to_numpy()
        for group in groups:
            mine = now_ == group["group"]
            for old in run["result"]["groups"]:
                theirs = before == old["group"]
                shared = float((mine & theirs).sum() / max((mine | theirs).sum(), 1))
                if old.get("name") and shared >= SAME_GROUP:
                    group["offered"] = {"name": old["name"], "note": old.get("note", "")}
                    group["offered"] |= {"run": run["id"], "group": old["group"], "shared": shared}
        return


def name_groups(
    store: Store,
    run_id: str | int,
    names: dict | None = None,
    notes: dict | None = None,
    *,
    offered: bool = False,
) -> dict:
    """Name the groups of a run. Versions that are registered already keep the names they have."""
    run = get_run(store, run_id)
    if run["task"] != "clustering":
        raise PipelineError("Only groups can have names.", "usage")
    groups = {str(g["group"]): g for g in run["result"]["groups"]}
    names = {str(k): v for k, v in (names or {}).items()}
    notes = {str(k): v for k, v in (notes or {}).items()}
    if offered:
        found = {k: g["offered"] for k, g in groups.items() if g.get("offered")}
        if not found:
            raise PipelineError("No group resembles one that was named before.", "usage")
        names = {k: o["name"] for k, o in found.items()} | names
        notes = {k: o["note"] for k, o in found.items()} | notes
    if not names and not notes:
        raise PipelineError("Give a group number with a name, such as 2=big spenders.", "usage")
    if strange := sorted({*names, *notes} - set(groups)):
        raise PipelineError(
            f"There is no group {', '.join(strange)}. The groups are 1 to {len(groups)}.", "usage"
        )
    given = {}
    for number, group in groups.items():
        name = " ".join(str(names.get(number, group.get("name")) or "").split())
        note = str(notes.get(number, group.get("note")) or "").strip()
        if len(name) > LONGEST_NAME or len(note) > LONGEST_NOTE:
            raise PipelineError(
                f"A name has at most {LONGEST_NAME} letters and a note {LONGEST_NOTE:,}.", "usage"
            )
        if note and not name:
            if number in notes:
                raise PipelineError(f"Give group {number} a name first, then a note.", "usage")
            note = ""
        if name:
            given[number] = {"name": name, "note": note}
    said: dict[str, str] = {}
    for number, entry in given.items():
        # "Group 3" is what a group without a name is called in the answers.
        if entry["name"].casefold() in {f"group {k}" for k in groups if k != number}:
            raise PipelineError(f"'{entry['name']}' is another group. Choose another name.", "usage")
        if (twin := said.setdefault(entry["name"].casefold(), number)) != number:
            raise PipelineError(
                f"Groups {twin} and {number} cannot both be named '{entry['name']}'.", "usage"
            )
    path = store.path / "runs" / run["id"] / GROUP_NAMES
    if given:
        write_json(path, given)
    else:
        path.unlink(missing_ok=True)
    store.audit("groups named", run=run["id"], names={k: v["name"] for k, v in given.items()})
    return {"run": run["id"], "groups": {k: given.get(k, {"name": "", "note": ""}) for k in groups}}


def _prepared(state: list[dict]) -> dict:
    """The columns whose numbers were changed before rows were compared."""
    return {
        "tails": [s["name"] for s in state if s.get("power")],
        "limited": [s["name"] for s in state if s.get("clip")],
    }


def _unseen(df: pl.DataFrame, fitted: dict) -> dict:
    """What the preparation may hide or let through: columns whose long tails were left alone, and rows that lie
    apart in a column whose far values were limited."""
    settings, tails, apart = fitted["spec"]["prep"], [], []
    for state in fitted["prep"]:
        if state["kind"] != "number" or not state["plain"]:
            continue
        name = state["name"]
        values = core._as_float(df[name].drop_nulls())
        if state["clip"] and (rows := _rows_apart(values, state["clip"])):
            apart.append({"column": name, "rows": rows, "share": rows / df.height})
        if {**settings, **settings["columns"].get(name, {})}["transform"] == "none":
            limited = np.clip(values, *state["clip"]) if state["clip"] else values
            far = core._limits(values, "far")
            group = (
                far and not state["clip"] and _rows_apart(values, far)
            )  # then the "tail" is a group to keep
            if not group and abs(core.skewness(limited)) > SKEWED:
                tails.append(name)
    return {"long_tails": tails, "apart": apart}


def _rows_apart(values: np.ndarray, limits: list[float]) -> int:
    """How many rows lie beyond a wide gap at one end of a column and were pulled in to its limit.

    The gap must be wider than the middle half of the values and lie in the outer quarter. A few odd rows do not
    count, and neither does a long tail, which thins out without a gap."""
    first, third = np.quantile(values, [0.25, 0.75])
    fewest, most = max(APART_ROWS, math.ceil(APART_SHARE * len(values))), len(values) // 4
    if most < fewest:
        return 0
    found = 0
    for ends, limit in ((np.sort(-values), -limits[0]), (np.sort(values), limits[1])):
        outer = ends[len(ends) - most - 1 :]
        steps = np.diff(outer)[: most - fewest + 1]  # the gap before the last `most`, ..., `fewest` rows
        at = int(steps.argmax())
        beyond = outer[at + 1 :]
        if steps[at] > third - first and np.median(beyond) > limit:
            found += len(beyond)
    return found


def changed(view: dict) -> str | None:
    """What the preparation did to the numbers before the rows were compared, in words."""
    prepared = view.get("prepared") or {}  # older runs do not have it
    said = (("Long tails pulled in for", "tails"), ("Far values limited in", "limited"))
    return " ".join(f"{t}: {listed(prepared[k], 10)}." for t, k in said if prepared.get(k)) or None


def listed(names: list[str], most: int = 5) -> str:
    """Names in a sentence: a, b and c."""
    shown = names if len(names) <= most else [*names[:most], f"{len(names) - most} more"]
    return shown[0] if len(shown) == 1 else f"{', '.join(shown[:-1])} and {shown[-1]}"


def _group_notes(view: dict, summary: dict, trials: list[dict]) -> list[str]:
    notes, clear, mixed = [], summary["silhouette"]["mean"], view["shuffled_silhouette"]
    if view["long_tails"]:
        notes.append(
            f"A few very large or very small values in {listed(view['long_tails'])} may decide the groups. Try "
            "pulling in long tails."
        )
    for found in view["apart"]:
        notes.append(
            f"{found['rows']:,} rows ({found['share']:.1%}) lie apart in {found['column']}. They may be a group of "
            "their own. To see it, keep far values and do not pull in long tails."
        )
    if clear <= mixed:
        notes.append(
            f"These groups are no clearer than in shuffled data (silhouette {clear:.2f} against {mixed:.2f}), where "
            "every link between the columns is broken. They may not be real kinds of rows."
        )
    elif clear < view["one_cloud_silhouette"] + CLEARER:
        notes.append(
            f"The columns are related, but the rows may be one continuous cloud: one without any groups looks as "
            f"clear (silhouette {clear:.2f} against {view['one_cloud_silhouette']:.2f}). Read the groups as a "
            "way to cut it into parts, not as separate kinds of rows."
        )
    if summary["stability"]["mean"] < STABLE["clustering"]:
        notes.append(
            f"The groups change when other rows are used (stability {summary['stability']['mean']:.2f}; 1 is "
            "identical). Do not build on them before trying fewer groups or other inputs."
        )
    weak = [g for g in view["groups"] if g["comes_back"] is not None and g["comes_back"] < DOUBTFUL]
    if weak:
        said = [f"group {g['group']} ({returns(g)})" for g in weak]
        notes.append(
            f"Not every group comes back when other rows are used: {listed(said)}. A group that does come back is "
            "still no proof of a real kind."
        )
    if trials and trials[-1]["chosen"] and len(trials) == MOST_TRIED - 1:
        notes.append(f"The largest number tried, {MOST_TRIED}, was the best. Try more groups yourself.")
    small = [str(g["group"]) for g in view["groups"] if g["share"] < 0.01]
    if small:
        notes.append(f"Fewer than 1% of the rows are in group {', '.join(small)}. These may be unusual rows.")
    return notes


def returns(group: dict) -> str:
    """How much of a group comes back when it is learned from other rows, in words."""
    share = group["comes_back"]
    if share is None:
        return "too few rows to tell"
    verdict = (
        "" if share >= DOUBTFUL else ", doubtful" if share >= STABLE["clustering"] else ", do not rely on it"
    )
    return f"{share:.0%}{verdict}"


# ---- reasons


def _usual(df: pl.DataFrame, fitted: dict) -> dict:
    """A usual row: the middle number and the most common label of every column, as matrix and in words."""
    x, _ = core.apply_prep(df[core.some_rows(df.height, TRIAL_ROWS, 0)], fitted["prep"])
    blocks, words, place = [], {}, 0
    for state in fitted["prep"]:
        width = len(core.prep_names([state]))
        part, place, name = x[:, place : place + width], place + width, state["name"]
        if state["kind"] in ("onehot", "bins"):
            blocks += np.eye(width)[int(part.mean(axis=0).argmax())].tolist()
            words[name] = core.prep_names([state])[blocks[-width:].index(1.0)].removeprefix(f"{name} = ")
        elif width:
            blocks += np.median(part, axis=0).tolist()
            present = df[name].drop_nulls().sort()
            words[name] = _plain(present[(present.len() - 1) // 2], present.dtype)
    return {"matrix": blocks, "values": words}


def _falls(fitted: dict, rows: pl.DataFrame, usual: dict) -> tuple[list[str], np.ndarray, list[list]]:
    """How much the score of each row falls when one column gets its usual value: rows by columns. Also gives the
    usual values, a list for each column. Among neighbours, usual is what the nearest averages have. Among several
    kinds of rows, it is what goes best with the other columns of the row."""
    if (nearest := core._mixed_rows(fitted, rows, most=0)) is not None:  # for steps that no training row had
        rows = rows.with_row_index("_at").update(
            nearest.frame.with_columns(_at=pl.Series(nearest.rows[nearest.back], dtype=pl.UInt32)), on="_at"
        )
    x, _ = core.apply_prep(rows, fitted["prep"])
    model = fitted["model"]
    before = core.predict_patterns(model, x)
    local = _around(model, x) if model["kind"] == "neighbours" else None
    names, falls, said, place = [], [], [], 0
    for state in fitted["prep"]:
        width = len(core.prep_names([state]))
        if not width:
            continue
        at, name = slice(place, place + width), state["name"]
        kept = x[:, at].copy()
        if model["kind"] == "density":
            fitting = _fitting(model, x, at, state["kind"] in ("onehot", "bins"))
        else:
            fitting = None if local is None else local[:, at]
        x[:, at] = usual["matrix"][at] if fitting is None else fitting
        falls.append(before - core.predict_patterns(model, x))
        x[:, at] = kept
        names.append(name)
        constant = [usual["values"][name]] * rows.height
        said.append(constant if fitting is None else _in_words(state, fitting, rows.schema[name]))
        place += width
    return names, np.column_stack(falls), said


def _around(model: dict, x: np.ndarray) -> np.ndarray:
    """The average of the nearest averages of each row."""
    centers, out = np.array(model["centers"]), np.empty(x.shape)
    for i in range(0, len(x), 1024):
        near = core._nearest(x[i : i + 1024].astype(np.float64), centers, model["neighbours"])[1]
        out[i : i + 1024] = centers[near].mean(axis=1)
    return out


def _fitting(model: dict, x: np.ndarray, at: slice, labels: bool) -> np.ndarray:
    """What one column would have in a usual row whose other columns are those of this row. Each kind of row expects
    its own value; the one that makes the row most usual counts. The middle of all kinds may itself fit none."""
    own, rest = range(at.start, at.stop), [j for j in range(x.shape[1]) if not at.start <= j < at.stop]
    x = x.astype(np.float64)
    tried, best, out = x.copy(), np.full(len(x), np.inf), x[:, at].copy()
    for center, whiten in zip(model["centers"], model["whiten"], strict=True):
        links = np.array(whiten) @ np.array(whiten).T
        pull = np.linalg.solve(links[np.ix_(own, own)], links[np.ix_(own, rest)])
        for i, j in enumerate(own):  # column by column, so a row gets the same answer alone and in a batch
            tried[:, j] = center[j]
            for k, other in enumerate(rest):
                tried[:, j] -= pull[i, k] * (x[:, other] - center[other])
        if labels:
            tried[:, at] = np.eye(len(own))[tried[:, at].argmax(axis=1)]
        score = core.predict_patterns(model, tried)
        better = score < best
        out[better], best[better] = tried[better][:, at], score[better]
    return out


def _in_words(state: dict, part: np.ndarray, dtype: pl.DataType) -> list:
    """Prepared values of one column as they were before the preparation."""
    if state["kind"] in ("onehot", "bins"):
        names = [n.removeprefix(f"{state['name']} = ") for n in core.prep_names([state])]
        return [names[i] for i in part.argmax(axis=1)]
    values = part[:, 0] * state["spread"] + state["center"]
    if state.get("power"):
        values = core._unbend(values, state["power"])
    if dtype == pl.Boolean:
        return (values >= 0.5).tolist()
    if dtype.is_temporal():
        days = pl.Series(values * 86_400_000_000).cast(pl.Int64).cast(pl.Datetime("us"))
        return [str(d)[:10] for d in days]
    return values.tolist()


def reasons(fitted: dict, rows: pl.DataFrame, usual: dict) -> list[list[dict]]:
    """For each row, how much its score falls when one column gets its usual value. Largest first."""
    names, falls, said = _falls(fitted, rows, usual)
    values = tables.json_rows(rows.select(names))
    return [
        [
            {
                "column": names[j],
                "value": values[i][names[j]],
                "usual": said[j][i],
                "contribution": float(falls[i, j]),
            }
            for j in np.argsort(-falls[i], kind="stable")
        ]
        for i in range(rows.height)
    ]


def reason_columns(fitted: dict, rows: pl.DataFrame, usual: dict, count: int) -> list[pl.Series]:
    """The strongest reasons of every row as text columns. Empty where no column makes the row stand out. With
    neighbours or kinds, a large file gets them for the flagged rows only, because each takes a new search."""
    if fitted["model"]["kind"] in ("neighbours", "density") and rows.height > core.SMALL:
        flagged = core.predict_pipeline(fitted, rows)[0] >= fitted["spec"]["threshold"]
        at = np.flatnonzero(flagged)
        found = reason_columns(fitted, rows[at], usual, count) if 0 < len(at) <= core.SMALL else []
        blank = pl.Series([None] * rows.height, dtype=pl.String)
        return [blank.scatter(at, c).alias(c.name) for c in found] or [
            blank.alias(f"reason_{k + 1}") for k in range(min(count, len(usual["values"])))
        ]
    names, falls, said = _falls(fitted, rows, usual)
    words = [rows[c].cast(pl.String).fill_null("missing").to_list() for c in names]
    top = np.argsort(-falls, axis=1, kind="stable")[:, :count]
    return [
        pl.Series(
            f"reason_{k + 1}",
            [
                f"{names[j]} = {words[j][i]} (usual: {_short(said[j][i])})" if falls[i, j] > 0 else None
                for i, j in enumerate(top[:, k].tolist())
            ],
            dtype=pl.String,
        )
        for k in range(top.shape[1])
    ]


def _short(value: Any) -> str:
    return f"{value:.4g}" if isinstance(value, float) else str(value)


def compare_unusual(store: Store, run_ids: list) -> dict:
    """Two or three searches for unusual rows of the same table, side by side: what they agree on, and the place of
    each row in every one. It does not say which is right; only known cases can."""
    chosen = [get_run(store, r) for r in run_ids]
    if not 2 <= len({r["id"] for r in chosen}) == len(chosen) <= 3:
        raise PipelineError("Choose two or three different results.", "usage")
    for run in chosen:
        if run["task"] != "anomaly":
            raise PipelineError(f"Run {run['id']} did not look for unusual rows.", "usage")
    if len({(r["table"], r["rows_checksum"], str(r.get("made_from"))) for r in chosen}) > 1:
        raise PipelineError(
            "These results are not about the same rows. Search the table again first.", "usage"
        )
    found = [learned_rows(store, r) for r in chosen]
    scores = np.column_stack([f["answer"].to_numpy() for f in found])
    limits = np.array([r["spec"]["threshold"] for r in chosen])
    flagged = scores >= limits
    # Equal scores share the best place, so an order of rows means nothing here.
    places = np.column_stack([pl.Series(-s).rank("min").to_numpy() for s in scores.T]).astype(int)
    votes = flagged.sum(axis=1)
    order = np.lexsort((places.mean(axis=1), -votes))
    top = [int(i) for i in order[:LISTED] if votes[i]]
    ids = [None] * len(top)
    if (name := chosen[0]["spec"]["id"]) and len({r["spec"]["id"] for r in chosen}) == 1:
        lf, _ = tables.scoped_scan(store, chosen[0]["table"])
        wanted = pl.DataFrame({ROW: found[0][ROW][top]})
        ids = tables.json_rows(
            wanted.join(lf.select(ROW, name).collect(), on=ROW, how="left", maintain_order="left")
        )
        ids = [r[name] for r in ids]
    return {
        "table": chosen[0]["table"],
        "rows": len(scores),
        "id": name,
        "runs": [
            {"run": r["id"], "label": r["label"], "flagged": int(flagged[:, i].sum())}
            | {"alone": int((flagged[:, i] & (votes == 1)).sum())}
            for i, r in enumerate(chosen)
        ],
        "flagged_by_all": int((votes == len(chosen)).sum()),
        "flagged_by_any": int((votes > 0).sum()),
        "top": [
            {"row": int(found[0][ROW][i]) + 1, "id": ids[n], "places": places[i].tolist()}
            | {"flagged": flagged[i].tolist()}
            for n, i in enumerate(top)
        ],
        "notes": [
            "Rows that all results flag are a good place to begin. A row that only one flags is not wrong: every "
            "method looks for another kind of unusual."
        ],
    }


def _describe_unusual(df: pl.DataFrame, fitted: dict, scores: np.ndarray, usual: dict) -> dict:
    spec = fitted["spec"]
    flagged = np.flatnonzero(scores >= spec["threshold"])
    top = flagged[np.argsort(-scores[flagged], kind="stable")][:200]
    why = reasons(fitted, df[top], usual)
    totals = {
        c: float(np.mean([next(r["contribution"] for r in w if r["column"] == c) for w in why]))
        for c in usual["values"]
    }
    ids = tables.json_rows(df[top[:LISTED]].select(spec["id"])) if spec["id"] else [{}] * len(top)
    most = sorted(totals, key=lambda c: -totals[c])[:SHOWN_COLUMNS]
    listed = [
        {
            "row": int(df[ROW][int(i)]) + 1,
            "id": ids[n].get(spec["id"]),
            "score": float(scores[i]),
            "reasons": [r for r in why[n][:3] if r["contribution"] > 0],
        }
        for n, i in enumerate(top[:LISTED])
    ]
    # The limit is the edge of a bar, so no bar mixes flagged and other rows.
    limit, low, high = spec["threshold"], float(scores.min()), float(scores.max())
    width = (high - low) / 40 or 1.0
    below, above = math.ceil((limit - low) / width), max(1, math.ceil((high - limit) / width))
    edges = limit + width * np.arange(-below, above + 1)
    edges[0], edges[-1] = min(edges[0], low), max(edges[-1], high)
    counts, _ = np.histogram(scores, bins=edges)
    return {
        "flagged": len(flagged),
        "flagged_share": len(flagged) / df.height,
        "threshold": spec["threshold"],
        "scores": {"counts": counts.tolist(), "edges": edges.tolist()},
        "columns": sorted(
            ({"column": c, "contribution": v} for c, v in totals.items()), key=lambda r: -r["contribution"]
        ),
        "top": listed,
        "stands_out": {
            "columns": most,
            "rows": [r["row"] for r in listed[:SHOWN_ROWS]],
            "ids": [r["id"] for r in listed[:SHOWN_ROWS]],
            "values": [
                [next(r["contribution"] for r in w if r["column"] == c) for c in most]
                for w in why[: min(SHOWN_ROWS, len(listed))]
            ],
        },
    }


def _kinds(df: pl.DataFrame, chosen: list[str], fitted: dict) -> dict:
    """The kinds of usual rows that a mixture found: how large each is and what sets it apart."""
    mixture = {**fitted["model"], "kind": "mixture"}
    values, _ = core.predict_pipeline({**fitted, "model": mixture}, df)
    found = _describe_groups(df, chosen, core.group_numbers(values), values, {**fitted, "model": mixture})
    return {
        "found": [
            {"kind": g["group"], **{k: g[k] for k in ("rows", "share", "traits")}} for g in found["groups"]
        ],
        "tried": fitted["model"]["tried"],
    }


# ---- known cases


def _without_known(
    store: Store,
    table: str,
    schema: pl.Schema,
    source: dict,
    column: str,
    chosen: list[str],
    asked: list[str] | None,
    notes: list[str],
) -> list[str]:
    """The columns to compare by, without the one that holds the known cases and without any made from it."""
    if column not in schema or column == ROW:
        raise PipelineError(f"No column named {column}.", "column_missing")
    out = []
    for name in chosen:
        needs = {name}
        if source["steps"] and name != column:
            needs = set(scoring_plan(source["steps"], {name}, source["types"], "")[0])
        if column in needs:
            out.append(name)
    if not out:  # left out by its role already, so there is nothing to add
        return chosen
    if len(out) == len(chosen):
        raise PipelineError("There are no columns left to compare rows by.", "no_features")
    made = [c for c in out if c != column]
    if asked and column in out:
        notes.append(f"'{column}' holds the known cases and was left out, or it would find them by itself.")
    if made:
        notes.append(f"{listed(made)} {'is' if len(made) == 1 else 'are'} made from '{column}' and left out.")
    return [c for c in chosen if c not in out]


def _simpler(
    df: pl.DataFrame, spec: dict, flagged: np.ndarray, lf: pl.LazyFrame, case: dict | None
) -> list[dict]:
    """What the distance and the isolation forest flag among the same rows, with the same preparation and share."""
    known, out = None, []
    if case:
        column = df.select(ROW).join(
            lf.select(ROW, case["column"]).collect(), on=ROW, how="left", maintain_order="left"
        )
        known = _is_known(column[case["column"]], case["value"])
    for method in ("distance", "isolation_forest"):
        one = {"method": method, "label": core.PATTERNS[method]["label"]}
        try:
            fitted = core.fit_patterns(df, {**spec, "model": method, "params": {}})
        except PipelineError as error:  # such as too many columns for the distance
            out.append({**one, "why": str(error)})
            continue
        own = core.predict_pipeline(fitted, df)[0] >= fitted["spec"]["threshold"]
        one |= {"flagged": int(own.sum()), "both": int((own & flagged).sum())}
        out.append({**one, **({} if known is None else {"found": int((own & known).sum())})})
    return out


def _rebuilt(fitted: dict) -> list[dict]:
    """How much of the differences between rows comes back, for each input. A column that hangs on no other comes back
    badly in every row, so it says little about a single one."""
    told, out, place = fitted["model"]["told"], [], 0
    for state in fitted["prep"]:
        if width := len(core.prep_names([state])):
            share = float(np.mean(told[place : place + width]))
            out.append({"column": state["name"], "share": min(1.0, max(0.0, share))})
        place += width
    return sorted(out, key=lambda c: -c["share"])


def _beside_notes(view: dict, case: dict | None) -> list[str]:
    """A network has to be worth it: no method that learns without a target is best everywhere."""
    asked = [b for b in view["beside"] if "flagged" in b]
    if not asked:
        return []
    said = [f"{b['both']:,} are also flagged by: {b['label']}" for b in asked]
    notes = [
        f"Of the {view['flagged']:,} flagged rows, "
        + "; ".join(said)
        + ". No method is best on every table, and simple "
        "ones often do as well."
    ]
    if case:
        best = max(asked, key=lambda b: b["found"])
        if best["found"] >= case["found"]:
            more = "more" if best["found"] > case["found"] else "as many"
            notes.append(
                f"{best['label']} finds {more} of your known cases ({best['found']:,} against {case['found']:,}), is "
                "quicker and easier to explain. Prefer it here."
            )
    return notes


def _is_known(column: pl.Series, value: str) -> np.ndarray:
    """Which rows hold the value that marks a known case. A blank does not."""
    if column.dtype == pl.Boolean and value.lower() in ("yes", "no", "1", "0"):
        value = "true" if value.lower() in ("yes", "1") else "false"
    if column.dtype.is_numeric():
        try:
            return (column == float(value)).fill_null(False).to_numpy()
        except ValueError:
            return np.zeros(column.len(), dtype=bool)
    return (column.cast(pl.String).str.strip_chars() == value).fill_null(False).to_numpy()


def share_range(found: int, of: int) -> tuple[float, float]:
    """The share that a count stands for, with 95% certainty (Wilson)."""
    z, share = 1.959963984540054, found / of
    middle, spread = share + z * z / (2 * of), z * math.sqrt(share * (1 - share) / of + (z / (2 * of)) ** 2)
    return max(0.0, (middle - spread) / (1 + z * z / of)), min(1.0, (middle + spread) / (1 + z * z / of))


def _check_known(
    store: Store,
    table: str,
    lf: pl.LazyFrame,
    df: pl.DataFrame,
    fitted: dict,
    scores: np.ndarray,
    case: dict,
    rest_checked: bool,
) -> dict:
    """How many known cases are among the flagged rows. Rows set aside for a test are not looked at."""
    column = lf.select(ROW, case["column"]).collect()
    column = df.select(ROW).join(column, on=ROW, how="left", maintain_order="left")[case["column"]]
    known, flagged = _is_known(column, case["value"]), scores >= fitted["spec"]["threshold"]
    count, found = int(known.sum()), int((known & flagged).sum())
    if not count:
        raise PipelineError(f"No row has {case['column']} = {case['value']}.", "usage")
    if count == len(known):
        raise PipelineError(
            f"Every row has {case['column']} = {case['value']}, so nothing is left to compare."
        )
    out = {
        **case,
        "rest_checked": rest_checked,
        "known": count,
        "found": found,
        "flagged": int(flagged.sum()),
    }
    out |= {"by_chance": count * float(flagged.mean())}
    if count >= FEW_KNOWN:
        low, high = share_range(found, count)
        out |= {"share_found": found / count, "low": low, "high": high}
        if rest_checked:
            from sklearn.metrics import average_precision_score

            out |= {
                "precision": found / out["flagged"],
                "pr_auc": float(average_precision_score(known, scores)),
            }
    # All known cases and a sample of the others, because a sample of everything would hold few cases.
    others = np.flatnonzero(~known)
    some = np.sort(
        np.r_[np.flatnonzero(known)[:TRIAL_ROWS], others[core.some_rows(len(others), TRIAL_ROWS, 0)]]
    )
    mark = "known case"
    while mark in df.columns:
        mark += "_"
    looked = df[some].with_columns(pl.Series(mark, known[some]))
    out["gives_away"] = [s["column"] for s in suspects(looked, [mark], fitted["spec"]["features"])]
    same = [r.get("known") for r in list_runs(store) if r["task"] == "anomaly" and r["table"] == table]
    out["result_number"] = 1 + sum(k is not None and all(k[c] == case[c] for c in case) for k in same)
    return out


def known_words(case: dict) -> str:
    """What the known cases say about the flagged rows, in one or two sentences."""
    count, found = case["known"], case["found"]
    said = (
        f"{found:,} of your {count:,} known case{'s' if count != 1 else ''} ({case['column']} = {case['value']}) "
        f"{'is' if found == 1 else 'are'} among the {case['flagged']:,} flagged row{'s' if case['flagged'] != 1 else ''}"
    )
    if "share_found" in case:
        said += f" ({case['share_found']:.0%}, between {case['low']:.0%} and {case['high']:.0%})"
    said += f". By chance it would be about {case['by_chance']:.2g}."
    if "precision" in case:
        said += f" {case['precision']:.0%} of the flagged rows are known cases. PR AUC {case['pr_auc']:.2f}."
    return said


def _known_notes(case: dict) -> list[str]:
    notes, count = [], case["known"]
    if case["gives_away"]:
        names = listed(case["gives_away"])
        notes.append(
            f"{names} almost tell{'s' if len(case['gives_away']) == 1 else ''} the known cases apart alone. If "
            "you only learn it after a case is found, leave it out: the check looks too good."
        )
    if count < FEW_KNOWN:
        notes.append(
            f"{count} known case{'s are' if count != 1 else ' is'} too few for a share. Read the count only."
        )
    notes.append(
        "Known cases that an older rule found favour methods that work like that rule. Kinds nobody has found yet "
        "are not counted."
    )
    if case["result_number"] > 1:
        notes.append(
            f"This is result {case['result_number']} checked against these cases. The best of several looks a "
            "little better than it is."
        )
    if count >= MANY_KNOWN:
        notes.append(
            f"With {count:,} known cases, a model that learns from them usually finds more. "
            + (
                f"Choose '{case['column']}' as the column to predict."
                if case["rest_checked"]
                else "It needs rows that were checked and are fine, because unknown does not mean no."
            )
        )
    return notes


def _unusual_notes(view: dict, summary: dict, share: float, handle: list[int] | None) -> list[str]:
    asked = (
        f"{handle[0]:,} out of every {handle[1]:,} rows"
        if handle
        else f"the {100 * share:.3g}% most unusual rows"
    )
    notes = [
        f"You asked for {asked}, so some are flagged even when nothing is wrong. "
        "Unusual does not mean faulty."
    ]
    if view["flagged_share"] > 1.5 * share and view["flagged"] > 1:
        notes.append(
            f"{view['flagged']:,} rows are flagged, more than asked for, because their scores are equal."
        )
    if summary["stability"]["mean"] < STABLE["anomaly"]:
        notes.append(
            f"Which rows are flagged depends on the rows used to learn (stability "
            f"{summary['stability']['mean']:.2f}; 1 is identical). Trust the top of the list more than its end."
        )
    return notes


# ---- using a finished result


def explain_unusual(fitted: dict, rows: pl.DataFrame, usual: dict) -> list[dict]:
    """Why rows got their score. The falls do not add up: a row can be unusual by a combination."""
    spec, scores = fitted["spec"], core.predict_pipeline(fitted, rows)[0]
    own = tables.json_rows(rows.select(spec["id"])) if spec["id"] else [{}] * rows.height
    return [
        {
            "id": own[i].get(spec["id"]),
            "score": float(score),
            "threshold": spec["threshold"],
            "unusual": bool(score >= spec["threshold"]),
            "reasons": why,
        }
        for i, (score, why) in enumerate(zip(scores, reasons(fitted, rows, usual), strict=True))
    ]


def learned_rows(store: Store, run: dict) -> pl.DataFrame:
    """Number and answer of every row the run learned from."""
    return store_files.read(store.path / "runs" / run["id"] / "rows")


def save_result(store: Store, run_id: str | int, name: str) -> dict:
    """Keep the rows with their group or score as a new table, to chart, test and query like any other."""
    from .scoring import Scorer
    from .training import raw_inputs

    run = get_run(store, run_id)
    if run["task"] not in core.PATTERN_TASKS:
        raise PipelineError("Only groups and unusual rows can be kept as a table.", "usage")
    if name in store.manifest()["tables"]:
        raise PipelineError(f"There is already a table named '{name}'. Choose another name.", "exists")
    scorer, rows = Scorer(store.path / "runs" / run["id"]), learned_rows(store, run)
    raw = raw_inputs(store, run, run["types"], rows[ROW])
    df, _ = core.apply_steps(raw, run["steps"], scoring=True, code=scorer.code)
    answers, _ = core.predictions_table(scorer.fitted, df, "both")
    taken, added = set(df.columns), []
    for column in answers.drop(scorer.spec["id"] or [], strict=False):
        fresh = column.name
        while fresh in taken:
            fresh += "_found"
        taken.add(fresh)
        added.append(column.alias(fresh))
    found = {c.name: run["spec"]["features"] for c in added}
    # A group number is a name, not an amount.
    names = [c.name for c in added if run["task"] == "clustering" and c.dtype != pl.Float64]
    made = keep_rows(
        store,
        run,
        name,
        df.drop(ROW).with_columns(added),
        {"found": found},
        types=dict.fromkeys(names, "category"),
    )
    return {"table": name, "rows": made["rows"], "added": [c.name for c in added]}


def keep_rows(
    store: Store,
    run: dict,
    name: str,
    kept: pl.DataFrame,
    source: dict,
    roles: dict[str, str] | None = None,
    types: dict[str, str] | None = None,
) -> dict:
    """Store rows of the table a run searched, with new columns, as a table that knows where it comes from. Columns
    keep their types and roles, unless `types` or `roles` say otherwise."""

    was = tables.types_after(run["steps"], run["types"])
    kept = core.as_kept(kept, was)

    def fetch(work: Path) -> tuple[Path, dict]:
        file = store_files.write(store, kept, work / "source")
        title = f"run {run['id']} on {run['table']}"
        meta = tables.new_meta(title, store_files.rows_sha256(file), file.stat().st_size, {}, [])
        meta["source"]["origins"] = run["origins"]
        filled = tables.fills_ahead(run["steps"], "regression", now=True)
        known = run["table"] in store.manifest()["tables"]
        meta["source"]["guessed"] = {
            **(tables.guessed(store, run["table"]) if known else {}),
            **{c: s["how"] for s in filled for c in s["columns"]},
        }
        meta["source"] |= source
        meta["source"]["of_run"] = {"run": run["id"], "table": run["table"], "steps": run["steps"]}
        if "made_from" in run:
            meta["source"]["made_from"] = run["made_from"]
        return file, meta

    before = store.manifest()["tables"].get(run["table"], {}).get("roles", {})
    made = tables.add_table(store, name, fetch, options={})
    # Labels stay labels, also when they are written as numbers, and lengths of time keep their unit.
    types = {
        c: t
        for c, t in was.items()
        if t in core.WORD_TYPES | core.YES_NO_TYPES | {*core.LENGTHS} and c in made["columns"]
    } | (types or {})
    if types:
        tables.set_types(store, name, types)
    if present := {c: r for c, r in (before | (roles or {})).items() if c in made["columns"]}:
        tables.set_roles(store, name, present)
    return made
