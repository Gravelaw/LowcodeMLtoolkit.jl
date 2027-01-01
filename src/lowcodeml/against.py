"""Two versions of a model on the same rows: is a new one better than the one in use?

Both versions answer the same rows, and the range is that of the difference, so luck with the rows does not count for
one of them. The rows are the locked test rows of the new version, opened once for both, or a table with outcomes.
Rows that a version learned from are left out: by their place in the same file, by id, or by date. So are its locked
test rows, by the id together with the inputs, or by the date with everything else. When none of these
tells, the answer is "not known". What was found stands beside the versions, in `compared.json`.
"""

from __future__ import annotations

import contextlib
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl

from . import as_shown, counted, data, store_files, training
from . import portable as core
from .portable import ROW, PipelineError
from .project import Progress, Store, digest, file_lock, now, read_json, silent, write_json
from .scoring import Scorer
from .words import plural

ROWS = 500_000  # more rows change a range hardly at all
VERDICTS = {
    "better": "clearly better",
    "same": "no clear difference",
    "worse": "clearly worse",
    "unknown": "not known",
}
_LEFT_OUT = {
    "survival": "Two survival models are not compared here, because rows that were not followed to the end need their "
    "own way. Compare their concordance on the Model page.",
    "forecasting": "A forecast is compared on its own later periods: see Watch, or `ithax-ml drift`.",
}


def compare_versions(
    store: Store,
    first: str,
    second: str | None = None,
    source: str | None = None,
    key: str | None = None,
    actual: str | None = None,
    options: dict | None = None,
    by: str = "",
    progress: Progress = silent,
) -> dict:
    """Whether the version `first` is better than `second`, by default the one in production.

    `source` is a table or a file with the outcomes, `key` its column with the id of each row and `actual` the one with
    what happened. Without a source, the locked test rows of `first` are opened for both, and that is recorded."""
    from . import registry

    new, old = _version(store, first), _version(store, second or f"{first.partition('@')[0]}@production")
    _comparable(new, old)
    tested: dict[str, np.ndarray] = {}
    out: dict[str, Any] = {
        "first": new.name,
        "second": old.name,
        "source": source,
        "metric": (metric := _metric(new)),
        "higher": core.higher_is_better(metric, new.spec),
        "time": now(),
    }
    if source is None:
        progress("Reading the test rows", None)
        rows = _test_rows(store, new)
    else:
        progress(f"Reading {source}", None)
        with registry.open_rows(store, source, options, _wanted(new, key, actual), new) as lf:
            rows = _given_rows(store, new, lf, source, key, actual)
        progress("Looking for locked test rows", None)
        tested = {s.name: _locked(store, s, rows, source, key, options) for s in (new, old)}
    total = rows["row"].len()
    keep, counts, unknown = np.ones(total, dtype=bool), {}, None
    for one in {s.name: s for s in (new, old)}.values():
        seen = _learned(store, one, rows, own_test=source is None and one is new)
        if isinstance(seen, str):
            unknown = seen
            continue
        counts[one.name] = int((seen & keep).sum())
        keep &= ~seen
    locked = {}
    for name, held in tested.items():
        if many := int((held & keep).sum()):
            locked[name] = many
        keep &= ~held
    out |= {"rows": int(keep.sum()), "left_out": counts, "rows_sha256": _checksum(rows, keep)}
    if locked:
        out["locked"] = locked
    if unknown:
        out |= {"verdict": "unknown", "note": unknown}
    elif out["rows"] < core.LEAST_ROWS:
        out |= {
            "verdict": "unknown",
            "note": f"Only {plural(out['rows'], 'row')} remain that neither version learned from or keeps as test rows. It needs {core.LEAST_ROWS}.",
        }
    elif few := _few(store, new, rows, keep, source):
        out |= {"verdict": "unknown", "note": few}
    else:
        if source is None:  # its own score there comes first, and that records the look
            training.final_evaluation(store, new.run, by)
        progress("Comparing the answers", None)
        said = _answers(store, new, old, rows, source, options)
        out |= difference(
            new.spec, metric, old.spec["threshold"], rows, keep, *said, _blocks_by(store, new, rows)
        )
    out |= as_shown.said_of(store, source) if source else {}
    out["words"] = words(out, new.spec)
    _keep(store, new, old, out)
    store.audit(
        "versions compared",
        model=new.name.partition("@")[0],
        version=new.version,
        against=old.version,
        rows=out["rows"],
        test_rows=source is None and out["verdict"] != "unknown",
        by=by,
        verdict=VERDICTS[out["verdict"]],
    )
    return out


def _version(store: Store, reference: str) -> Scorer:
    from . import registry

    folder = registry.resolve(store, reference)
    registry.verify(folder)
    return Scorer(folder, f"{folder.parent.name}@{int(folder.name)}")


def _comparable(new: Scorer, old: Scorer) -> None:
    task = new.spec["task"]
    if task in core.PATTERN_TASKS:
        raise PipelineError("Groups and unusual rows have no right answer to compare with.", "no_target")
    if task in _LEFT_OUT:
        raise PipelineError(_LEFT_OUT[task], "usage")
    asked = [(s.spec["task"], s.spec["target"], sorted(_labels(s.spec))) for s in (new, old)]
    if asked[0] != asked[1]:
        raise PipelineError(f"{new.name} and {old.name} answer different questions.", "usage")


def _labels(spec: dict) -> list[str]:
    return spec.get("labels") or spec["classes"] or []


def _metric(new: Scorer) -> str:
    """The score that the new version was chosen by, unless it is Python, which a version does not carry."""
    metric = new.manifest["metric"]
    own = (new.spec.get("metrics") or {}).get(metric)
    return training.DEFAULT_METRIC[new.spec["task"]] if own and own["kind"] == "python" else metric


def _split(store: Store, scorer: Scorer) -> dict | None:
    """The split that a version learned from. None when it was made in another project."""
    from . import registry

    with contextlib.suppress(PipelineError):
        if registry.trained_here(store, scorer.folder, scorer.manifest):
            return training.get_split(store, scorer.manifest["lineage"]["split"])
    return None


# ---- the rows


def _test_rows(store: Store, new: Scorer) -> pl.DataFrame:
    """The locked test rows of the new version. Nothing is scored yet."""
    split = _split(store, new)
    if split is None or not split["rows"]["test"]:
        raise PipelineError(
            f"{new.name} has no test rows in this project. Compare the versions on a table with outcomes.",
            "no_test",
        )
    test = store_files.read(data.split_file(store, split["id"], "test"))
    return (
        test.rename({c: f"in {c}" for c in test.columns if c != ROW})
        .rename({ROW: "row"})
        .with_columns(
            of=pl.lit(_file_of(store, split["snapshot"])),
            real=pl.Series(core.real_values(test, {**new.spec, "log_target": False}), dtype=pl.Float64),
        )
    )


def _real(rows: pl.DataFrame, spec: dict) -> np.ndarray:
    """What really happened, with the list of each row where the rows of a list are compared with each other."""
    real, names = rows["real"].to_numpy(), {f"in {c}": c for c in core.as_names(spec.get("within"))}
    if not names or core.is_survival(spec) or not set(names) <= set(rows.columns):
        return real
    return core.in_lists(real, core.list_numbers(rows.select(*names).rename(names), spec), spec.get("top"))


def _few(store: Store, new: Scorer, rows: pl.DataFrame, keep: np.ndarray, source: str | None) -> str | None:
    """For an assistant: whether the rows that neither version learned from are about too few people."""
    fewest = counted.least(store)
    if fewest is None:
        return None
    people = [c for c in core.as_names(_blocks_by(store, new, rows).get("group")) if c in rows.columns]
    left = rows.filter(pl.Series(keep))
    table = source if source is not None else (_split(store, new) or {}).get("table")
    if table in store.manifest()["tables"]:
        lf = data.scoped_scan(store, table)[0]
        names = [c for c in counted.people(store, table) if c in lf.collect_schema()]
        who = lf.select(pl.col(ROW).alias("row"), *(pl.col(c).alias(f"who {c}") for c in names))
        left = left.join(who.collect(), on="row", how="left")
        people += [f"who {c}" for c in names]
    if left.select(counted.size(people)).item() >= fewest:
        return None
    return "The rows that neither version learned from are about too few people to tell an assistant."


def _wanted(new: Scorer, key: str | None, actual: str | None) -> list[str]:
    named = [key or new.spec.get("id"), actual or new.spec["target"], *core.read_inputs(new.spec)]
    return [c for c in named if c]


def _given_rows(
    store: Store, new: Scorer, lf: pl.LazyFrame, source: str, key: str | None, actual: str | None
) -> pl.DataFrame:
    """The rows of a table or a file that say what happened. Locked test rows of the table stay out."""
    from .watch import outcome_rows

    found = outcome_rows(new, lf, key, actual, need_key=False)
    rows = pl.DataFrame({"row": found[ROW], "real": found["a"], "key": found["key"]})
    kinds, schema = _extra_columns(store, new), lf.collect_schema()
    if there := [c for c in kinds if c in schema]:
        cast = [core.cast_expr(c, kinds[c], schema[c]).alias(f"in {c}") for c in there]
        lf = lf if ROW in schema else lf.with_row_index(ROW)
        rows = rows.join(lf.select(pl.col(ROW).alias("row"), *cast).collect(), on="row", how="left")
    if source in store.manifest()["tables"]:
        known = rows.height
        if lock := data.lock_of(store, source):
            for file in data.locked_files(
                store, source, lock
            ):  # by the numbers that the rows have in this table
                test = store_files.scan(file).select(pl.col(ROW).alias("row")).collect()
                rows = rows.join(test, on="row", how="anti")
        if known and not rows.height:
            raise PipelineError(
                f"Every row of '{source}' that says what happened is a locked test row, so none is left to compare with. "
                "Use a table with other rows.",
                "empty",
            )
        rows = rows.with_columns(of=pl.lit(_file_of(store, store.table_entry(source)["snapshot"])))
    if not rows.height:
        raise PipelineError("No row says what happened. The outcome of each row is needed.", "empty")
    return rows


def _file_of(store: Store, snapshot: str) -> str:
    """The same for two imports in which row 5 is the same row."""
    meta = data.snapshot_meta(store, snapshot)
    return digest([meta["source"]["sha256"], meta["dialect"]])


def _extra_columns(store: Store, scorer: Scorer) -> dict[str, str]:
    """The columns with their kinds that say how sure a comparison is: time, groups of the split and weights."""
    split = _split(store, scorer)
    if split is None:
        return {}
    kinds = _kinds(store, split)
    more = [*core.as_names(split["settings"].get("group")), *core.as_names(scorer.spec.get("weight"))]
    more += core.as_names(scorer.spec.get("within"))
    return {**_time_columns(store, scorer), **{c: kinds[c] for c in more if c in kinds}}


def _time_columns(store: Store, scorer: Scorer) -> dict[str, str]:
    """The column that says when a row happened, by which later rows are told from those that were learned from."""
    split = _split(store, scorer)
    if split is None:
        return {}
    named = split["settings"].get("time")
    roles = store.manifest()["tables"].get(split["table"], {"roles": {}})["roles"]
    name = named or next((c for c, role in roles.items() if role == "time"), None)
    kinds = data.types_after(scorer.spec["steps"], scorer.spec["inputs"]) | _kinds(store, split)
    return {name: kinds.get(name, "date")} if name else {}


def _kinds(store: Store, split: dict) -> dict[str, str]:
    with contextlib.suppress(PipelineError):
        return data.table_types(store, split["table"])
    return {}


def _locked(
    store: Store, scorer: Scorer, rows: pl.DataFrame, source: str, key: str | None, options: dict | None
) -> np.ndarray:
    """Which rows are locked test rows of a version. They are scored without a source, where that is recorded."""
    from . import collected, registry

    split = _split(store, scorer)
    if split is None or not split["rows"]["test"]:
        return np.zeros(rows.height, dtype=bool)
    if "of" in rows.columns and rows["of"][0] == _file_of(store, split["snapshot"]):
        test = store_files.scan(data.split_file(store, split["id"], "test")).select(ROW).collect()[ROW]
    else:
        real = rows.select(pl.col("row").alias(ROW), pl.col("real").cast(pl.Float64))
        day = next(iter(_time_columns(store, scorer)), None)
        with registry.rows_for(store, scorer, source, options) as lf:
            test = collected.locked_again(store, scorer, split, lf, real, key, day)
    return rows["row"].cast(pl.Int64).is_in(test.cast(pl.Int64).implode()).to_numpy()


def _learned(store: Store, scorer: Scorer, rows: pl.DataFrame, own_test: bool) -> np.ndarray | str:
    """Which rows a version learned from, or why that is not known."""
    if own_test:
        return np.zeros(rows.height, dtype=bool)
    split = _split(store, scorer)
    if split is None:
        return f"{scorer.name} was made in another project, so nobody can tell which rows it learned from."
    path = data.split_file(store, split["id"], "dev")
    dev = store_files.scan(path)
    names = dev.collect_schema().names()
    if "of" in rows.columns and rows["of"][0] == _file_of(store, split["snapshot"]):
        return rows["row"].is_in(dev.select(ROW).collect()[ROW].implode()).to_numpy()
    name = scorer.spec.get("id")
    ids = "key" if "key" in rows.columns else f"in {name}"
    if name in names and ids in rows.columns and rows[ids].null_count() < rows.height:
        known = dev.select(pl.col(name).cast(pl.String).alias("k")).unique().collect()["k"]
        # A row without an id could be any of them, so it stays out too.
        met = rows[ids].cast(pl.String).is_in(known.implode()).fill_null(True)
        for time in _time_columns(store, scorer):  # a customer who came back later is a new row
            if time in names and f"in {time}" in rows.columns and rows[f"in {time}"].dtype.is_temporal():
                last = dev.select(pl.col(time).max()).collect().item()
                met &= (rows[f"in {time}"] <= last).fill_null(True)
        return met.to_numpy()
    for time in _time_columns(store, scorer):
        if time in names and f"in {time}" in rows.columns and rows[f"in {time}"].dtype.is_temporal():
            last = dev.select(pl.col(time).max()).collect().item()
            return (rows[f"in {time}"] <= last).fill_null(True).to_numpy()
    return (
        f"Nobody can tell which of these rows {scorer.name} learned from: they need the id column of the model, or a date "
        "that says which rows are later."
    )


def _checksum(rows: pl.DataFrame, keep: np.ndarray) -> str:
    used = rows.filter(pl.Series(keep)).select("row", "real")
    return digest(used.write_csv())


# ---- the answers


def _answers(
    store: Store, new: Scorer, old: Scorer, rows: pl.DataFrame, source: str | None, options: dict | None
) -> tuple[np.ndarray, np.ndarray]:
    """What each version says about every row, with the outcomes in the order of the new version."""
    from . import registry

    said = []
    for scorer in (new, old):
        inputs = core.read_inputs(scorer.spec)
        if source is None:
            split = _split(store, new)
            raw = training.raw_inputs(
                store, split, inputs, rows["row"].alias(ROW), scorer.spec["steps"]
            ).lazy()
        else:
            raw = None
        with (
            contextlib.nullcontext(raw)
            if raw is not None
            else registry.rows_for(store, scorer, source, options) as lf
        ):
            frame = scorer.frame(_with_id(lf, scorer.spec))
        place = rows.select("row").join(
            pl.DataFrame({"row": frame[ROW], "at": np.arange(frame.height)}),
            on="row",
            how="left",
            maintain_order="left",
        )["at"]
        if place.null_count():
            raise PipelineError(f"{scorer.name} gives no answer for some of these rows.", "usage")
        answers = scorer.values(frame)[place.to_numpy()]
        said.append(_in_order(answers, scorer.spec, new.spec))
    return said[0], said[1]


def _with_id(lf: pl.LazyFrame, spec: dict) -> pl.LazyFrame:
    """A file can call the id something else. No answer reads it, so it may as well be blank."""
    name = spec.get("id")
    if not name or name in spec["features"] or name in lf.collect_schema():
        return lf
    return lf.with_columns(pl.lit(None, dtype=pl.String).alias(name))


def _in_order(said: np.ndarray, own: dict, wanted: dict) -> np.ndarray:
    """Chances with the outcomes in another order, when an earlier version had them so."""
    if own["task"] != "classification" or (mine := _labels(own)) == (theirs := _labels(wanted)):
        return said
    return said[:, [mine.index(c) for c in theirs]] if said.ndim == 2 else 1 - said


def difference(
    spec: dict,
    metric: str,
    old_threshold: float,
    rows: pl.DataFrame,
    keep: np.ndarray,
    new_said: np.ndarray,
    old_said: np.ndarray,
    how: dict,
) -> dict:
    """The scores of both on the kept rows, and the range of the difference. Above 0, the new one is better."""
    at = np.flatnonzero(keep)
    at = at[core.some_rows(len(at), ROWS, 0)]
    real, mine, theirs = _real(rows, spec)[at], new_said[at], old_said[at]
    weight = _weights(rows, spec, at)
    kind, block = core.test_blocks(_apart(rows[at], how), how, weight, metric, real)
    own = core.own_scores(
        {**spec, "metrics": {n: m for n, m in (spec.get("metrics") or {}).items() if n == metric}}
    )
    limits = (spec["threshold"], old_threshold)

    def score(use: np.ndarray) -> list[float | None]:
        much = None if weight is None else weight[use]
        found = []
        with contextlib.suppress(ValueError):  # these rows hold one outcome only
            for said, limit in zip((mine, theirs), limits, strict=True):
                found.append(
                    core.score_metrics(
                        real[use], said[use], spec["task"], limit, own=own, only=metric, weight=much
                    ).get(metric)
                )
        if len(found) < 2 or None in found:
            return [None, None, None]
        return [*found, core.loss(metric, found[1], spec) - core.loss(metric, found[0], spec)]

    if metric in core.NO_RANGE or block is None:
        one, two, lead = score(np.arange(len(at)))
        note = (
            "This score hangs on a few rows, so no range is known."
            if metric in core.NO_RANGE
            else f"Too few for a range: that needs {core.BLOCKS if kind in ('groups', 'lists') else core.LEAST_ROWS} {kind}."
        )
        return {
            "score": one,
            "other": two,
            "lead": lead,
            "low": None,
            "high": None,
            "verdict": "unknown",
            "note": note,
        }
    one, two, lead = core.leave_out(score, block)
    out = {
        "score": one["score"],
        "other": two["score"],
        "lead": lead["score"],
        "low": lead.get("low"),
        "high": lead.get("high"),
    }
    if out["low"] is None:
        return out | {"verdict": "unknown", "note": "This score cannot be worked out on these rows."}
    if out["high"] - out["low"] <= 1e-12 and (limits[0] != limits[1] or not np.array_equal(mine, theirs)):
        # Every part of the rows gives the same distance. That is no proof that chance plays no role.
        note = "Every part of these rows gives the same difference, so no range is known."
        return out | {"low": None, "high": None, "verdict": "unknown", "note": note}
    out["verdict"] = "better" if out["low"] > 0 else "worse" if out["high"] < 0 else "same"
    return out | {
        "note": training.shaky(spec, metric, real, mine, weight).replace("of the test rows", "of the rows")
    }


def _apart(rows: pl.DataFrame, how: dict) -> pl.DataFrame:
    """Rows without an id do not belong together."""
    if how.get("blank") != "apart" or not rows[how["group"]].null_count():
        return rows
    own = pl.format("row {}", pl.int_range(pl.len()))
    return rows.with_columns(pl.col(how["group"]).cast(pl.String).fill_null(own))


def _weights(rows: pl.DataFrame, spec: dict, at: np.ndarray) -> np.ndarray | None:
    name = spec.get("weight")
    if not name or f"in {name}" not in rows.columns:
        return None
    return core.row_weights(rows[at].rename({f"in {name}": name}), {"weight": name})


def _blocks_by(store: Store, new: Scorer, rows: pl.DataFrame) -> dict:
    """Which rows leave together for the range: those of a group, neighbouring moments, or those with one id, such as a
    person with several rows."""
    how = (_split(store, new) or {}).get("settings", {})
    groups = [f"in {c}" for c in core.as_names(how.get("group"))]
    if how.get("strategy") == "group" and set(groups) <= set(rows.columns):
        return {"strategy": "group", "group": groups}
    if how.get("strategy") == "time" and f"in {how['time']}" in rows.columns:
        return {"strategy": "time", "time": f"in {how['time']}"}
    for name in ("key", f"in {new.spec.get('id')}"):
        if (
            name in rows.columns
            and 0 < rows[name].drop_nulls().n_unique() < rows.height - rows[name].null_count()
        ):
            return {"strategy": "group", "group": name, "blank": "apart"}
    return {"strategy": "random"}


# ---- words, and what is kept


def words(found: dict, spec: dict) -> str:
    """The answer in one or two sentences, the same on every page and in every command."""
    verdict, a, b = found["verdict"], found["first"], found["second"]
    out_of = sum(found["left_out"].values())
    left = (
        f" {plural(out_of, 'row')} that a version learned from {'was' if out_of == 1 else 'were'} left out."
        if out_of
        else ""
    )
    if held := found.get("locked"):
        which = " and ".join(
            f"{plural(n, 'row')} {'is a' if n == 1 else 'are'} locked test row{'s' * (n != 1)} of {v}"
            for v, n in held.items()
        )
        left += f" Left out, too: {which}. To use them, compare without a table; that is recorded."
    note = f" {found['note']}" if found.get("note") else ""
    left += f" {found['read']}" if found.get("read") else ""
    if verdict == "unknown":
        return f"Not known whether {a} is better than {b}.{note}{left}"
    metric, s = found["metric"], training.short_number
    name = training.score_words(metric, spec)
    head = {"better": f"{a} is clearly better than {b}", "worse": f"{a} is clearly worse than {b}"}.get(
        verdict, f"No clear difference between {a} and {b}"
    )
    up = core.higher_is_better(metric, spec)
    low, high = found["low"], found["high"]
    way = "higher" if (found["lead"] >= 0) == up else "lower"
    size, ends = abs(found["lead"]), (low, high) if found["lead"] >= 0 else (-high, -low)
    told = (
        f"{name} {way} by {s(size)}, between {s(ends[0])} and {s(ends[1])}" if size else f"{name} is the same"
    )
    return f"{head}: {told}, on {found['rows']:,} rows.{note}{left}"


def finding(store: Store, model: str, against: str | None = None) -> dict:
    """The latest comparison of a version in the form the report keeps. Nothing is scored again."""
    from . import registry

    name, version = model.partition("@")[0], int(registry.resolve(store, model).name)
    other = int(registry.resolve(store, against or f"{name}@production").name)
    if (found := latest(store, name, version, other)) is None:
        raise PipelineError(f"{model} was not compared with version {other} yet.", "not_found")
    folder = registry.version_folder(store, name, version)
    manifest = read_json(folder / "manifest.json")
    out = {
        "title": f"{found['first']} beside {found['second']}",
        "table": manifest["lineage"]["table"],
        "run": manifest["run"] if registry.trained_here(store, folder, manifest) else None,
        "text": found["words"],
        "scope": f"{found['rows']:,} rows of {found['source'] or 'the locked test rows'}, {found['time'][:10]}",
        "method": "95% range of the difference on the same rows, by leaving out one of 20 blocks at a time",
    }
    if found.get("low") is None:
        return out
    sign = 1 if found["higher"] else -1
    ends = sorted((sign * found["low"], sign * found["high"]))
    heads = {"what": "Version", "score": found["metric"], "low": "From", "high": "To"}
    return out | {
        "columns": [{"key": k, "label": v, "num": k != "what", "each": True} for k, v in heads.items()],
        "rows": [
            {"what": found["first"], "score": found["score"], "low": None, "high": None},
            {"what": found["second"], "score": found["other"], "low": None, "high": None},
            {"what": "Difference", "score": sign * found["lead"], "low": ends[0], "high": ends[1]},
        ],
    }


def _file(store: Store, name: str) -> Path:
    return store.path / "models" / name / "compared.json"


def _keep(store: Store, new: Scorer, old: Scorer, found: dict) -> None:
    path = _file(store, new.name.partition("@")[0])
    with file_lock(path.with_name(".compared.lock")):
        write_json(
            path,
            [*compared(store, path.parent.name), {**found, "version": new.version, "against": old.version}],
        )


def compared(store: Store, name: str) -> list[dict]:
    """All comparisons of the versions of a model, the latest last."""
    path = _file(store, name)
    return read_json(path) if path.is_file() else []


def latest(store: Store, name: str, version: int, against: int) -> dict | None:
    return next(
        (c for c in reversed(compared(store, name)) if (c["version"], c["against"]) == (version, against)),
        None,
    )


def on_validation(store: Store, new: Scorer, old: Scorer) -> dict | None:
    """The same comparison on the validation rows of two runs from one split: both answered them while they were held
    out. None: the files of a run are gone."""
    from . import scores

    runs = [store_files.find(store.path / "runs" / s.run / "oof") for s in (new, old)]
    if not all(runs):
        return None
    ours, theirs = (store_files.read(p).sort(ROW) for p in runs)
    rows = ours.select(pl.col(ROW).alias("row"))
    if not rows["row"].equals(theirs[ROW].alias("row")):
        return None
    real, said = scores.from_oof(ours, new.spec)
    there = _in_order(scores.from_oof(theirs, old.spec)[1], old.spec, new.spec)
    how = training.get_split(store, new.manifest["lineage"]["split"])["settings"]
    path = data.split_file(store, new.manifest["lineage"]["split"], "dev")
    more = dict.fromkeys(
        c for c in (*core.as_names(how.get("group")), how.get("time"), new.spec.get("id")) if c
    ) | dict.fromkeys(core.as_names(new.spec.get("within")))
    more = [c for c in more if c in store_files.schema(path)]
    dev = store_files.read(path, [ROW, *more])
    rows = rows.join(
        dev.rename({ROW: "row", **{c: f"in {c}" for c in more}}), on="row", how="left", maintain_order="left"
    )
    rows = rows.with_columns(real=pl.Series(real, dtype=pl.Float64))
    if name := new.spec.get("weight"):
        rows = rows.with_columns(ours["weight"].alias(f"in {name}"))
    found = difference(
        new.spec,
        _metric(new),
        old.spec["threshold"],
        rows,
        np.ones(rows.height, dtype=bool),
        said,
        there,
        _blocks_by(store, new, rows),
    )
    base = {
        "first": new.name,
        "second": old.name,
        "metric": _metric(new),
        "rows": rows.height,
        "left_out": {},
    }
    out = {**base, **found}
    return {**out, "words": words(out, new.spec)}
