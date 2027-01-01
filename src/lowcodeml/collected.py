"""Training a live model again, with the rows whose outcome has become known since.

The record of use holds what happened to the rows that were asked about, but only a checksum of their ids and none of
their values. So a table or a file with the same rows brings the values, and the ids tell which outcome belongs to
which row. The new rows go under the ones that the live version learned from, in a table of their own. A new split and
a run with the same settings follow, registered as the next version. Whether it goes live stays with a person.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import polars as pl

from . import (
    counted,
    data,
    portable_network,
    record_keys,
    registry,
    store_files,
    training,
    versions,
    watch,
)
from . import portable as core
from .portable import ROW, PipelineError
from .project import Store, check_name, read_json
from .scoring import Scorer
from .training import Progress, silent
from .words import listed, plural

ENDING = "_with_outcomes"
UNEVEN = (
    2  # outcomes that are known this many times as often for one answer as for another are worth a warning
)
FEWEST = 30  # answers of one kind before a share of them says anything


def known_outcomes(store: Store, model: str) -> pl.DataFrame:
    """The rows that any version of a model answered, once per day: `k`, the checksum of an id, `at` the day, `t` the
    first moment of it, and `what`, the outcome in the words of the model, or blank. The one that was told last counts."""
    parts = []
    for path in _versions(store, model):
        folder = watch.live_folder(path)
        if not folder.is_dir():
            continue
        scorer, lines = Scorer(path, f"{model}@{path.name}"), watch.with_silence(store, model, path)
        if lines.height:
            what = _in_words(lines["real"].cast(pl.Float64), scorer.spec)
            when = pl.coalesce("told", pl.lit(0.0))
            parts.append(lines.select("k", "at", "t", when.alias("told")).with_columns(what.alias("what")))
    if not parts:
        texts = dict.fromkeys(("k", "at", "what"), pl.String)
        return pl.DataFrame(schema={**texts, "t": pl.Float64, "told": pl.Float64})
    return _once_a_day(pl.concat(parts), "k")


def _once_a_day(lines: pl.DataFrame, by: str) -> pl.DataFrame:
    lines = lines.with_columns(pl.col("t").min().over(by, "at"))
    lines = lines.sort(pl.col("what").is_not_null(), "told", maintain_order=True)
    return lines.unique([by, "at"], keep="last", maintain_order=True)


def _versions(store: Store, model: str) -> list[Path]:
    model = model.partition("@")[0]
    home = store.path / "models" / model
    return sorted(p.parent for p in home.glob("*/manifest.json") if not versions.deleted(p.parent))


def _in_words(numbers: pl.Series, spec: dict) -> pl.Series:
    if spec["task"] != "classification":
        return numbers.cast(pl.String)
    names = {float(i): c for i, c in enumerate(spec.get("labels") or spec["classes"])}
    return numbers.replace_strict(names, default=None, return_dtype=pl.String)


def one_sided(store: Store, model: str) -> str | None:
    """Outcomes that are known mostly for one kind of answer, such as customers who were called because the model said
    yes. A model that learns from them sees a picked sample."""
    path = registry.resolve(store, model)
    spec = Scorer(path, model).spec
    if not watch.live_folder(path).is_dir():
        return None
    lines = watch.with_silence(store, model.partition("@")[0], path)
    if counted.least(store) is not None:
        return None  # nobody knows how many people the answered rows are about
    heard = lines["real"].drop_nulls()
    if spec["task"] == "classification" and FEWEST <= len(heard) < lines.height and heard.n_unique() == 1:
        return (
            f"Every known outcome is {_in_words(heard.cast(pl.Float64), spec)[0]}, and for {lines.height - len(heard):,} "
            "answered rows nothing is known. The new model takes it for more common than it is. First say under Watch what "
            "it means when nothing was heard."
        )
    if spec["task"] == "classification" and not core.is_multiclass(spec):
        yes = lines["a"].cast(pl.Float64) >= spec["threshold"]
        no, sure = spec.get("labels") or spec["classes"]
        kind = yes.replace_strict({True: sure, False: no}, return_dtype=pl.String)
    elif spec["task"] == "classification":
        kind = lines["a"]
    else:
        said = lines["a"].cast(pl.Float64)
        high = said > said.median()
        kind = high.replace_strict({True: "a high value", False: "a low value"}, return_dtype=pl.String)
    shares = (
        lines.with_columns(kind.alias("kind"))
        .group_by("kind")
        .agg(pl.len().alias("n"), pl.col("real").is_not_null().mean().alias("known"))
        .filter(pl.col("n") >= FEWEST)
        .sort("known", "kind")
    )
    if shares.height < 2 or not shares["known"][-1]:
        return None
    low, high = shares.row(0, named=True), shares.row(-1, named=True)
    if high["known"] < UNEVEN * low["known"]:
        return None
    return (
        f"The outcome is known for {high['known']:.0%} of the rows where the model said {high['kind']}, and for "
        f"{low['known']:.0%} where it said {low['kind']}. The new model learns mostly from rows that the old one "
        "picked, so its scores may not hold for all rows. Outcomes of some rows picked at random would help."
    )


def train_again(
    store: Store,
    model: str,
    source: str,
    key: str | None = None,
    actual: str | None = None,
    options: dict | None = None,
    save: str | None = None,
    by: str = "",
    progress: Progress = silent,
    asked_on: str | None = None,
) -> dict:
    """Train a registered model again, with the rows of `source` whose outcome is known.

    `source` is a table or a file with the inputs and the id of each row. The outcome comes from the column
    `actual` of the source, or from its target, where a row has one, and otherwise from the record of use. When the same
    id was asked about on several days, `asked_on` is the column with the day of each row, or one day for all. Rows that
    the model has learned from are not added twice. `save` names the table with all rows. The result is a new version,
    not in production."""
    path, name = registry.resolve(store, model), model.partition("@")[0]
    scorer = Scorer(path, model)
    run, split = _origin(store, scorer, name)
    progress("Looking for the known outcomes", None)
    known = known_outcomes(store, name)
    base = _learned_rows(store, split)
    with registry.rows_for(store, scorer, source, options) as lf:
        fresh, counts = _new_rows(store, scorer, split, base, lf, known, key, actual, asked_on)
    if not fresh.height:
        raise PipelineError(_none(counts, known["what"].count(), source, name), "empty")
    table = _free_name(store, save, split["table"])
    progress(f"Adding {plural(fresh.height, 'row')} to those of {split['table']}", None)
    learns_from = store.manifest().get("active_split")
    table = _kept(store, save, table, split, base, fresh, name, source)
    if not save and (twin := _twin(store, table)):
        store.update(lambda manifest: manifest["tables"].pop(table))  # made just now, and nobody has used it
        table = twin
    notes, ids = [], _role(store, split, "id")
    if split["settings"]["strategy"] in ("random", "stratified") and (
        again := _ids_again(split, ids, base, fresh)
    ):
        split = {**split, "settings": {**split["settings"], "strategy": "group"}}
        notes.append(
            f"{again:,} of the new rows have an id that another row has as well, such as a customer who came back. So "
            f"the split keeps all rows of one {ids} together: they are either to learn from or test rows."
        )
    made, _ = training.repeat_split(store, table, split)
    from .renewal import training_again

    def put_back(manifest: dict) -> None:
        """What `train` learns from is for the person to choose, so it stays what it was."""
        if (manifest.get("active_split") or {}).get("id") == made["id"]:
            manifest.pop("active_split")
            if learns_from:
                manifest["active_split"] = learns_from

    store.update(put_back)
    new = training_again(store, run, progress, training.get_split(store, made["id"]))
    if not save and (there := _registered(store, name, new)) is not None:
        return _unchanged(store, there, new, table, name, scorer, fresh.height, counts)
    progress("Registering the new version", None)
    version = registry.register(store, new, name)
    notes += [n for n in (one_sided(store, model),) if n]
    out = {
        "model": f"{name}@{version['version']}",
        "version": version["version"],
        "like": f"{name}@{scorer.version}",
        "run": new,
        "table": table,
        "added": fresh.height,
        "rows": made["rows"]["dev"] + made["rows"]["test"],
        "left_out": counts,
        "notes": notes,
    }
    out["words"] = _words(out)
    store.audit(
        "live model trained again",
        model=name,
        version=out["version"],
        like=scorer.version,
        added=fresh.height,
        source=Path(source).name,
        **({"by": by} if by else {}),
    )
    return out


def _kept(store: Store, save: str | None, table: str, *about: Any) -> str:
    """The name under which the rows were kept. Another program can take a free name first; then it is the next one."""
    for _ in range(10):
        try:
            _keep_table(store, table, *about)
            return table
        except PipelineError as error:
            if save or error.code != "taken":
                raise
            table = _free_name(store, None, about[0]["table"])
    raise PipelineError("Other programs add tables all the time. Try again.", "taken")


def _twin(store: Store, table: str) -> str | None:
    """A table from an earlier renewal with exactly these rows: the same command ran before."""
    tables, mine = store.manifest()["tables"], store.table_entry(table)
    if not data.table_meta(store, table)["source"].get("collected"):
        return None
    alike = (
        n
        for n, e in tables.items()
        if n != table and all(e[k] == mine[k] for k in ("snapshot", "steps", "types"))
    )
    return next(alike, None)


def _registered(store: Store, name: str, run: str) -> int | None:
    """The newest version in use that is this very run. A run is the same only if its rows, kind of model and settings
    are, and not because its table has the same name."""
    for path in reversed(_versions(store, name)):
        manifest = read_json(path / "manifest.json")
        if (
            manifest["run"] == run
            and not versions.withdrawn(path)
            and registry.trained_here(store, path, manifest)
        ):
            return int(path.name)
    return None


def _unchanged(
    store: Store, version: int, run: str, table: str, name: str, scorer: Scorer, added: int, counts: dict
) -> dict:
    rows = training.get_split(store, training.get_run(store, run)["split"])["rows"]
    return {
        "model": f"{name}@{version}",
        "version": version,
        "like": f"{name}@{scorer.version}",
        "run": run,
        "table": table,
        "added": added,
        "rows": rows["dev"] + rows["test"],
        "left_out": counts,
        "notes": [],
        "unchanged": True,
        "words": f"{name}@{version} has learned from exactly these rows with the same settings already, so nothing was "
        "made again.",
    }


def _ids_again(split: dict, ids: str, base: pl.LazyFrame, fresh: pl.DataFrame) -> int:
    """How many new rows share their id with another row."""
    ids, target = _in_file(split, ids), _answer_in_file(split)
    there = (
        base.filter(pl.col(target).is_not_null()).select(pl.col(ids).cast(fresh.schema[ids])).collect()[ids]
    )
    return int((fresh[ids].is_duplicated() | fresh[ids].is_in(there.implode())).sum())


def _origin(store: Store, scorer: Scorer, name: str) -> tuple[dict, dict]:
    """The run and the split behind a version, or why it cannot be trained again here."""
    task = scorer.spec["task"]
    if task in core.PATTERN_TASKS:
        raise PipelineError(
            "Groups and unusual rows have no outcome to learn from. Look for them again.", "usage"
        )
    if task in ("survival", "forecasting"):
        raise PipelineError(
            "This kind of model learns from the whole history. Add the newer file in place of its table, then train "
            "again on the Model page.",
            "usage",
        )
    if scorer.spec.get("id") is None:
        raise PipelineError(
            f"{name} has no column that names each row, so outcomes cannot find their rows. Use a column as identifier "
            "on the Data page and train once by hand.",
            "no_id",
        )
    try:
        if not registry.trained_here(
            store, scorer.folder, scorer.manifest
        ):  # another run can have its number
            raise PipelineError("It came from a file.", "not_found")
        run = training.get_model_run(store, scorer.run)
        split = training.get_split(store, scorer.manifest["lineage"]["split"])
    except PipelineError as error:
        raise PipelineError(
            f"{scorer.name} was not made in this project, so its settings and rows are not here.", "not_found"
        ) from error
    if split["table"] not in store.manifest()["tables"]:
        raise PipelineError(f"The table {split['table']} is no longer in the project.", "not_found")
    if run["model"] == "custom_network" and (missing := portable_network.installed()):
        raise PipelineError(missing, "no_torch")
    return run, split


def _learned_rows(store: Store, split: dict) -> pl.LazyFrame:
    """All rows of the table behind a version as they were imported, in the types they had then."""
    lf = data.source_rows(store, split["snapshot"])
    schema, types = lf.collect_schema(), split["types"]
    return lf.select(ROW, *(_as_kept(c, k, schema[c]) for c, k in types.items()))


def _as_kept(column: str, kind: str, dtype: pl.DataType) -> pl.Expr:
    """A value in its type. Yes and no stay as they were written, because the model gives its answers in those words."""
    return (
        core.clean_text(column).alias(column)
        if kind in core.YES_NO_TYPES
        else core.cast_expr(column, kind, dtype)
    )


def _in_file(split: dict, column: str | None) -> str | None:
    return core.names_before(split["steps"], split["types"]).get(column, column) if column else None


def _from_file(split: dict, column: str) -> list[str]:
    """The columns of the file that a column of the table comes from: more than one, or another one, when a step works
    it out, such as a date read from a text."""
    if (name := _in_file(split, column)) in split["types"]:
        return [name]
    return [*training.scoring_plan(split["steps"], {column}, split["types"], split["target"])[0]]


def _answer_in_file(split: dict) -> str | None:
    """The column of the file with the outcome: the count itself, where it is learned for one of a time or size."""
    return _in_file(split, (split.get("counted") or {}).get("count", split["target"]))


def _new_rows(
    store: Store,
    scorer: Scorer,
    split: dict,
    base: pl.LazyFrame,
    lf: pl.LazyFrame,
    known: pl.DataFrame,
    key: str | None,
    actual: str | None,
    asked_on: str | None = None,
) -> tuple[pl.DataFrame, dict[str, int]]:
    """The rows with a known outcome that the version has not seen, in the columns and types of its table, and how many
    were left out for which reason."""
    spec, types = scorer.spec, split["types"]
    schema = lf.collect_schema()
    lf = lf if ROW in schema else lf.with_row_index(ROW)
    per = split.get("counted")
    ids, target = _in_file(split, spec["id"]), _answer_in_file(split)
    over = _in_file(split, per["over"]) if per else None
    if target not in types or (
        spec["task"] == "regression"
        and not per
        and any(
            s["op"] not in ("rename", "cell") and split["target"] in (s.get("name"), s.get("column"))
            for s in split["steps"]
        )
    ):
        raise PipelineError(
            f"{split['target']} is worked out by a step of the table, so an outcome cannot be put in its place. Add the "
            "new rows to the file and import it again.",
            "usage",
        )
    if ids not in types:
        raise PipelineError(
            f"{spec['id']} is worked out by a step of the table, so new rows cannot be told from those that are there. Use "
            "a column of the file as identifier on the Data page, and train once by hand.",
            "no_id",
        )
    key = next((k for k in (key, ids, spec["id"]) if k and k in schema), key or ids)
    needed = [split["settings"].get(k) for k in ("group", "time")]
    needed = [f for n in needed for c in core.as_names(n) for f in _from_file(split, c)] + [
        _in_file(split, c) for c in (() if spec.get("once") else core.counts_by(spec))
    ]
    wanted = {*core.read_inputs(spec), *filter(None, needed)} - {target}
    if missing := sorted(c for c in {key, *wanted} if c not in schema):
        raise PipelineError(
            f"The rows have no column {listed(missing)}. They need the id and all columns that the model reads.",
            "column_missing",
        )
    day = watch.day_said(lf, asked_on, split["steps"]) if asked_on else pl.lit(None, pl.String)
    named = lf.select(
        ROW, core.cast_expr(key, types[ids], schema[key]).cast(pl.String).alias("id"), day.alias("on")
    ).collect()
    counts = {"without an id": named["id"].null_count()}
    named = named.filter(pl.col("id").is_not_null())
    told = named.join(_told(store, scorer, named, known), on=ROW, how="left", maintain_order="left")
    of_file = next((c for c in (actual, target, split["target"]) if c and c in schema), None)
    if actual and of_file != actual:
        raise PipelineError(f"The rows have no column {actual}.", "column_missing")
    if of_file:
        strange: dict[str, int] = {}
        own = watch.outcome_rows(scorer, lf, key, of_file, strange)
        own = own.select(ROW, _in_words(own["a"], spec).alias("own"))
        told = told.join(own, on=ROW, how="left", maintain_order="left")
        # What the file says about a row is about that very row. The record can only go by the id.
        told = told.with_columns(what=pl.coalesce("own", "what")).drop("own")
        counts["with an outcome the model does not know"] = sum(strange.values())
    unclear = pl.col("what").is_null() & pl.col("unclear").fill_null(False)
    counts[
        "with an id that was asked about on several days, so that nobody knows which outcome is meant (say the day of "
        "the question: --asked-on)"
    ] = told.filter(unclear).height
    told = told.filter(~unclear)
    counts["without a known outcome"] = told["what"].null_count()
    told = told.filter(pl.col("what").is_not_null())
    once = told.unique(["id", "on"], keep="last", maintain_order=True)
    counts["with an id that comes again later"] = told.height - once.height
    there = {c: types[c] for c in types if c in schema and c not in (target, ids)}
    # A row was learned from when its id and all that the model reads are the same: a customer can come back.
    read = [c for c in there if c in wanted]
    seen = base.filter(pl.col(target).is_not_null()).select(pl.col(ids).cast(pl.String).alias("id"), *read)
    now_ = lf.join(once.lazy().select(ROW, "id"), on=ROW, how="inner")
    now_ = now_.select(ROW, "id", *(_as_kept(c, there[c], schema[c]).alias(c) for c in read)).collect()
    new = once.filter(~pl.col(ROW).is_in(came_again(now_, seen, ["id"], read).implode()))
    counts["that the model has learned from or was tested on"] = once.height - new.height

    picked = lf.join(new.lazy().select(ROW), on=ROW, how="semi", maintain_order="left")
    lost = core.cast_failures(picked, {c: t for c, t in there.items() if c in wanted})
    columns = [_as_kept(c, t, schema[c]) for c, t in there.items()]
    rows = picked.select(ROW, core.cast_expr(key, types[ids], schema[key]).alias(ids), *columns).collect()
    rows = rows.join(new.select(ROW, "what"), on=ROW, how="left", maintain_order="left")
    if lost:  # a value that is there but cannot be read is not the same as a blank
        had = picked.select(
            ROW, *(core.clean_text(c).is_not_null().alias(c) for c in lost if schema[c] == pl.String)
        ).collect()
        bad = [rows[c].is_null() & had[c] for c in had.columns if c != ROW]
        keep = (
            ~pl.DataFrame({str(i): b for i, b in enumerate(bad)})
            .select(pl.any_horizontal(pl.all()))
            .to_series()
        )
        counts["with a value that does not fit its column"] = int((~keep).sum())
        rows = rows.filter(keep)
    if per:  # the outcome is for one day, and the file holds the count
        size = pl.col(over).cast(pl.Float64)
        left = rows.filter(size > 0)
        counts[f"where {over} is blank, 0 or less"] = rows.height - left.height
        rows = left.with_columns(what=pl.col("what").cast(pl.Float64) * size)
        if types[target] in core.WHOLE_TYPES:
            rows = rows.with_columns(pl.col("what").round())
    kind = "text" if types[target] in core.YES_NO_TYPES else types[target]
    answer = (
        pl.col("what").cast(pl.Float64)
        if kind in core.NUMERIC_TYPES
        else core.cast_expr("what", kind, pl.String)
    )
    rows = rows.with_columns(answer.alias(target))
    if rows[target].null_count():
        raise PipelineError(f"The outcomes cannot be written in the form of {target}.", "type_mismatch")
    return rows.drop(ROW, "what"), {k: n for k, n in counts.items() if n}


def came_again(now: pl.DataFrame, before: pl.LazyFrame, names: list[str], read: list[str]) -> pl.Series:
    """The numbers of the rows that were there `before`: what `names` them and all that is `read` are the same."""
    held = before.join(now.lazy().select(names).unique(), on=names, how="semi", nulls_equal=True).collect()
    on = [*names, *(c for c in read if c not in names)]
    return _alike(now).join(_alike(held), on=on, how="semi", nulls_equal=True)[ROW]


def locked_again(
    store: Store,
    scorer: Scorer,
    split: dict,
    lf: pl.LazyFrame,
    real: pl.DataFrame,
    key: str | None,
    day: str | None,
) -> pl.Series:
    """The numbers of the rows that are locked test rows of a version, in a file or in a table from another file. By the
    id together with all inputs that are there and the `day`, because a customer can come back. Without an id by
    the day, the inputs and the outcome. `real` has the outcome of each row."""
    types, schema = split["types"], lf.collect_schema()
    none = pl.Series(ROW, [], dtype=pl.Int64)
    if not split["rows"]["test"]:
        return none
    lf = lf if ROW in schema else lf.with_row_index(ROW)
    test = store_files.scan(data.split_file(store, split["id"], "test"))
    base = _learned_rows(store, split).join(test.select(ROW), on=ROW, how="semi")
    target = _answer_in_file(split)
    days = _from_file(split, day) if day else []
    days = days if all(c in types and c in schema for c in days) else []
    read = dict.fromkeys([*core.read_inputs(scorer.spec), *days])  # another day is another visit
    read = [c for c in read if c in types and c in schema and c != target]
    now_ = [_as_kept(c, types[c], schema[c]).alias(c) for c in read]
    ids = _from_file(split, scorer.spec["id"]) if scorer.spec.get("id") else []
    there = {c: key if key in schema and len(ids) == 1 else c for c in ids}
    if ids and all(c in types for c in ids) and all(k in schema for k in there.values()):
        names = [f"id {c}" for c in ids]
        now_ += [
            core.cast_expr(k, types[c], schema[k]).cast(pl.String).alias(f"id {c}") for c, k in there.items()
        ]
        rows = lf.select(ROW, *now_).collect().drop_nulls(names)
        return came_again(
            rows, base.with_columns(pl.col(c).cast(pl.String).alias(f"id {c}") for c in ids), names, read
        )
    if not days:
        return none
    rows = lf.select(ROW, *now_).collect().join(real, on=ROW, how="inner").drop_nulls(days)
    held = test.collect()
    spec = {**scorer.spec, "log_target": False}
    was = held.select(ROW, real=pl.Series(core.real_values(held, spec), dtype=pl.Float64))
    return came_again(rows, base.join(was.lazy(), on=ROW, how="inner"), days, [*read, "real"])


def _alike(rows: pl.DataFrame) -> pl.DataFrame:
    """Decimals as other programs write them, so that the same row is not taken for a new one."""
    return rows.with_columns(pl.col(pl.Float32, pl.Float64).cast(pl.Float64).round_sig_figs(6))


def _told(store: Store, scorer: Scorer, named: pl.DataFrame, known: pl.DataFrame) -> pl.DataFrame:
    """What is known about the rows, by their place. Each id is tried under every secret of the record, because a row can
    have been answered on another computer. `unclear` is a row whose id was asked about on several days, without a word on
    which day is meant."""
    lines = named.select(ROW, "on", record_keys.plain(named["id"]))
    secrets = record_keys.of(watch.live_folder(scorer.folder)) if known.height else []
    under = [lines.with_columns(record_keys.sealed(lines["k"], secret)) for secret in secrets]
    found = _once_a_day(pl.concat([lines, *under]).join(known, on="k", how="inner"), ROW)
    ends = {d: watch.day_ends(d) for d in found["on"].unique() if d}
    until = pl.col("on").replace_strict(ends, default=None, return_dtype=pl.Float64)
    # With a day, the last question up to its end is meant.
    found = found.filter(until.is_null() | (pl.col("t") < until)).sort("t", maintain_order=True)
    several = pl.col("on").is_null() & (pl.len().over(ROW) > 1)
    found = found.with_columns(unclear=several, what=pl.when(~several).then("what"))
    return found.unique(ROW, keep="last", maintain_order=True).select(ROW, "what", "unclear")


def _keep_table(
    store: Store, table: str, split: dict, base: pl.LazyFrame, fresh: pl.DataFrame, model: str, source: str
) -> None:
    """The rows of the table behind the version, with the new ones under them, under a name of their own."""
    ids, target = _in_file(split, _role(store, split, "id")), _answer_in_file(split)

    def fetch(work: Path) -> tuple[Path, dict]:
        schema = base.collect_schema()
        again = fresh.lazy().select(ids).unique()  # rows that waited for their outcome come once
        waiting = base.filter(pl.col(target).is_null()).join(again, on=ids, how="semi").select(ROW)
        new = fresh.lazy().select(
            pl.col(c).cast(t) if c in fresh.columns else pl.lit(None, dtype=t).alias(c)
            for c, t in schema.items()
            if c != ROW
        )
        old = base.join(waiting, on=ROW, how="anti", maintain_order="left").drop(ROW)
        file = store_files.write(store, pl.concat([old, new]), work / "source")
        label = f"{split['table']} with outcomes of {model}"
        meta = data.new_meta(label, store_files.rows_sha256(file), file.stat().st_size, {}, [])
        meta["source"]["origins"] = data.origins(data.snapshot_meta(store, split["snapshot"]))
        meta["source"]["collected"] = {
            "table": split["table"],
            "model": model,
            "rows": fresh.height,
            "from": source,
        }
        return file, meta

    data.add_table(store, table, fetch, like=split["table"], options={})
    entry = store.table_entry(table)
    if (
        entry["steps"] != split["steps"]
    ):  # the table was cleaned further since, and the model knows it as it was
        data.set_steps(store, table, split["steps"])


def _role(store: Store, split: dict, role: str) -> str:
    return next(c for c, r in store.table_entry(split["table"])["roles"].items() if r == role)


def _free_name(store: Store, asked: str | None, table: str) -> str:
    known = store.manifest()["tables"]
    if asked:
        if check_name(asked, "table name") in known:
            raise PipelineError(f"There is already a table named '{asked}'. Choose another name.", "exists")
        return asked
    first = table.partition(ENDING)[0] + ENDING
    names = (first if n == 1 else f"{first}_{n}" for n in range(1, len(known) + 2))
    return next(n for n in names if n not in known)


def _none(counts: dict[str, int], known: int, source: str, name: str) -> str:
    said = "; ".join(f"{n:,} {why}" for why, n in counts.items())
    text = f"No row of {Path(source).name} can be added" + (f": {said}." if said else ".")
    if not known:
        text += (
            f" The record of {name} holds no outcomes yet. Add what really happened first, or give rows that have a "
            "column with it."
        )
    return text


def _words(out: dict) -> str:
    left = "".join(f" {n:,} left out {why}." for why, n in out["left_out"].items())
    return (
        f"{out['model']} learned from {plural(out['added'], 'new row')} with a known outcome beside the rows of "
        f"{out['like']}, {out['rows']:,} in all.{left} It is not in production. Compare it with the live version on "
        "rows that neither has learned from."
    )
