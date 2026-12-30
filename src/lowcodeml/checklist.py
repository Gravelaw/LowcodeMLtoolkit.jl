"""From flagged rows to a model with a target: a list that a person checks, and what comes back.

The list holds flagged rows and, unmarked among them, random rows of the rest. Checking only flagged rows would say
nothing about the cases the search missed. Each random row stands for many others, so a share worked out with these
weights holds for the whole table.

Lists are kept in the folder `lists/`: `list.json` says how the list was drawn and what was found, and the file `rows`
which rows are on it. The table and the run are never changed.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl

from . import data as tables
from . import patterns, registry
from . import portable as core
from . import store_files as files
from .portable import ROW, PipelineError
from .project import Store, now, read_json, replace, write_json
from .training import Progress, get_run, raw_inputs, silent

MOST = 500  # flagged rows on a list, when nobody says how many
OTHERS = 0.2  # random rows, as a share of the flagged ones
KINDS = (".xlsx", ".csv")  # the first one, if nobody chooses
_FORMULA = r"^[=+\-@\t\r]"  # what a spreadsheet takes for a formula when it opens a CSV file
TELLING = 20  # columns that are compared to see that a verdict stands in its own row
LONGEST_NUMBER = 15  # digits that Excel keeps
YES = ("yes", "y", "true", "1", "real", "x")
NO = ("no", "n", "false", "0", "not real")
VERDICT, STANDS_FOR, NUMBER, CHECKSUM = "verdict", "stands_for", "row", "table_checksum"


def make_list(
    store: Store,
    run_id: str | int,
    rows: int | None = None,
    *,
    others: float = OTHERS,
    seed: int = 42,
    file: str | None = None,
    kind: str | None = None,
    progress: Progress = silent,
) -> dict:
    """Write flagged rows and random others to a file with an empty column "verdict", for a person to fill in.

    `rows` is how many flagged rows go on it, the most unusual first; without it all, at most 500. `others` is the
    number of random rows as a share of that. The order is shuffled, and nothing says which rows were flagged.

    The file is an Excel file, or CSV with `kind="csv"` or a `file` that ends so. An Excel file keeps every text and id
    as it is and offers yes and no in each cell of the verdict. A CSV file for other programs also keeps them, but a
    spreadsheet that opens it can run a text such as =1+1 as a formula; the notes say when there is such a text."""
    run = get_run(store, run_id)
    if run["task"] != "anomaly":
        raise PipelineError("A list to check is made from a search for unusual rows.", "usage")
    if isinstance(others, bool) or not isinstance(others, int | float) or not 0 < others <= 1:
        raise PipelineError(
            "The random others must be more than 0 and at most 1 of the flagged rows, such as 0.2. Without them "
            "nothing can be said about the rows that were not flagged.",
            "usage",
        )
    learned = patterns.learned_rows(store, run)
    scores = learned["answer"].to_numpy()
    flagged = int((scores >= run["spec"]["threshold"]).sum())
    count = min(flagged, MOST) if rows is None else rows
    if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= flagged:
        raise PipelineError(
            f"The list can hold 1 to {flagged:,} flagged rows. To check more, search again and say that you can "
            "check more rows.",
            "usage",
        )
    out = _target_file(store, file, kind, f"{run['table']} to check")
    excel = out.suffix.lower() == ".xlsx"
    progress("Choosing the rows")
    order = np.argsort(-scores, kind="stable")
    rest = np.sort(order[count:])
    drawn = min(max(1, round(count * others)), len(rest))
    rng = np.random.default_rng([seed, 19])
    chosen = np.concatenate([order[:count], rng.choice(rest, drawn, replace=False)])
    random = np.arange(len(chosen)) >= count
    mixed = rng.permutation(len(chosen))

    progress("Loading the rows")
    df = _as_searched(store, run, learned[ROW])
    id_column, notes = run["spec"]["id"], []
    if id_column:
        _check_ids(df[id_column], id_column)
        notes += [] if excel else _ids_at_risk(df[id_column], id_column)
    hidden = _answers_already(store, run, df)
    if hidden:
        notes.append(
            f"{patterns.listed(hidden)} {'is' if len(hidden) == 1 else 'are'} left out of the list, so that nobody "
            "copies an answer that is already there."
        )
    places = pl.DataFrame({ROW: learned[ROW].gather(chosen[mixed]), "random": random[mixed]})
    listed = places.join(df, on=ROW, how="left", maintain_order="left")
    verdict = _fresh(VERDICT, df.columns)
    asked = listed.drop(ROW, "random", *hidden)
    if id_column:
        asked = asked.select(id_column, pl.exclude(id_column))
        keys = {"id": id_column}
    else:
        keys = {"number": _fresh(NUMBER, df.columns), "checksum": _fresh(CHECKSUM, df.columns)}
        # The letter in front keeps Excel from reading a checksum such as 12e45678 as a number.
        asked = asked.select(
            (listed[ROW] + 1).alias(keys["number"]),
            pl.lit(_checksum(run)).alias(keys["checksum"]),
            pl.all(),
        )
    asked = asked.with_columns(pl.lit(None, dtype=pl.String).alias(verdict))
    notes += [] if excel else _formulas(asked)

    progress("Writing the list")
    # Written out of sight first: a list whose file could not be written would be of no use.
    temporary = store.work_folder() / f"{uuid.uuid4().hex}{out.suffix.lower()}"
    try:
        if excel:
            said = _about_sheet(run, id_column or keys["number"], verdict)
            notes += tables.write_excel(asked.lazy(), temporary, said, run["table"], yes_or_no=verdict)
        else:
            asked.write_csv(temporary, include_bom=True)  # without the mark, Excel misreads letters such as ø
        about = {
            "created": now(),
            "run": run["id"],
            "table": run["table"],
            "method": run["model"],
            "label": run["label"],
            "file": out.name,
            "rows": count,
            "others": drawn,
            "others_share": others,
            "flagged": flagged,
            "rest": len(rest),
            "chance": drawn / len(rest),  # of a row that is not on the list by its score
            "seed": seed,
            "verdict": verdict,
            **keys,
            "notes": notes,
            "checked": [],
        }
        with store.new_folder("lists") as work:
            files.write(store, places, work / "rows")
            write_json(work / "list.json", about)
        number = store.last_folder
        replace(temporary, out)
    finally:
        temporary.unlink(missing_ok=True)
    store.audit("list to check made", list=number, run=run["id"], rows=count, others=drawn, file=out.name)
    return {"list": number, "path": str(out), **about}


def lists(store: Store, run_id: str | int | None = None) -> list[dict]:
    """The lists that were made, the newest first, each with what was found on it."""
    folder = store.path / "lists"
    wanted = None if run_id is None else get_run(store, run_id)["id"]
    found = (
        [_about(store, p.name) for p in sorted(folder.glob("[0-9]*"), reverse=True)]
        if folder.is_dir()
        else []
    )
    return [one for one in found if wanted in (None, one["run"])]


def read_list(
    store: Store,
    list_id: str | int,
    path: str,
    name: str | None = None,
    *,
    judge: str = "",
    options: dict | None = None,
    progress: Progress = silent,
) -> dict:
    """Take a checked list back: what it says about the search, and a new table to train a model on.

    `path` is the file, or a table of the project that holds it. Rows without a verdict are left out, never counted
    as "no". The new table has the verdict as target, and a weight: how many rows of the searched table each row
    stands for. Scores count by it. Learning does not, unless asked: one random row can stand for a thousand."""
    about = _about(store, list_id)
    run, table = get_run(store, about["run"]), name or _free_name(store, f"{about['table'][:55]} checked")
    tables.check_name(table, "table name")
    if table in store.manifest()["tables"]:
        raise PipelineError(f"There is already a table named '{table}'. Choose another name.", "exists")
    places = files.read(files.find(store.path / "lists" / about["list"] / "rows"))
    progress("Reading the verdicts")
    df = _as_searched(store, run, patterns.learned_rows(store, run)[ROW])
    listed = places.join(df, on=ROW, how="left", maintain_order="left")
    said = _verdicts(store, about, listed, str(path), options)

    checked = said.is_not_null()
    real, random = said.fill_null(False), listed["random"]
    top = {
        "listed": about["rows"],
        "checked": int((checked & ~random).sum()),
        "real": int((real & ~random).sum()),
    }
    low = {
        "listed": about["others"],
        "checked": int((checked & random).sum()),
        "real": int((real & random).sum()),
    }
    if low["checked"]:
        low |= dict(zip(("low", "high"), patterns.share_range(low["real"], low["checked"]), strict=True))
    # A row that nobody judged hands its weight to the others of its kind. The order was shuffled, so what is left
    # when somebody stops early is still a fair part.
    each_top = about["rows"] / top["checked"] if top["checked"] else 0.0
    each_low = about["rest"] / low["checked"] if low["checked"] else 0.0
    found: dict[str, Any] = {
        "when": now(),
        "judge": judge.strip()[:80],
        "from": Path(str(path)).name,
        "flagged": top,
        "others": low,
        "unchecked": int((~checked).sum()),
        "all_rows": about["rows"] + about["rest"],
        "share": (top["real"] * each_top + low["real"] * each_low) / (about["rows"] + about["rest"])
        if top["checked"] and low["checked"]
        else None,
    }
    found["words"], found["notes"] = _words(found), _notes(found, each_low)

    both = 0 < int(real.sum()) < int(checked.sum())
    if both:
        progress("Making the table")
        weight = pl.Series(np.where(random.to_numpy(), each_low, each_top))
        if (before := run_weight(store, run, df)) is not None:
            weight = weight * listed[before]
            found["notes"].append(f"The weights in '{before}' go into the new ones.")
        stands_for = _fresh(STANDS_FOR, df.columns)
        kept = listed.with_columns(
            pl.when(said).then(pl.lit("yes")).otherwise(pl.lit("no")).alias(about["verdict"]),
            weight.alias(stands_for),
        )
        kept = kept.filter(checked).drop(ROW, "random")
        roles = {c: "ignore" for c in (*_answers_already(store, run, df), *filter(None, [before]))}
        roles |= {about["verdict"]: "target", stands_for: "weight"}
        source = {
            "judged": {
                about["verdict"]: f"written on list {about['list']}, which a person checked",
                stands_for: f"how many rows of {run['table']} each row of list {about['list']} stands for",
            }
        }
        patterns.keep_rows(store, run, table, kept, source, roles)
        found["table"] = table
    else:
        found["table"] = None
        found["notes"].append(
            "Every checked row has the same verdict, so no table was made: a model needs rows of both kinds."
        )
    at = store.path / "lists" / about["list"] / "list.json"
    kept_about = read_json(at)
    kept_about["checked"].append(found)
    write_json(at, kept_about)
    # Who judged is a person's name, so it stays out of the log.
    store.audit(
        "checked list read", list=about["list"], run=run["id"], table=found["table"],
        rows=int(checked.sum()), real=int(real.sum()),
    )  # fmt: skip
    return {"list": about["list"], "run": run["id"], "rows": int(checked.sum()), **found}


# ---- the parts


def _about(store: Store, list_id: str | int) -> dict:
    number = f"{int(list_id):04d}" if str(list_id).isdigit() else str(list_id)
    path = store.path / "lists" / number / "list.json"
    if not number.isdigit() or not path.is_file():
        raise PipelineError(f"There is no list {number}.", "not_found")
    return {"list": number, **read_json(path)}


def _as_searched(store: Store, run: dict, rows: pl.Series) -> pl.DataFrame:
    """The rows as the search saw them, also when the table has changed since."""
    code = store.path / "runs" / run["id"] / "steps.py"
    raw = raw_inputs(store, run, run["types"], rows)
    return core.apply_steps(raw, run["steps"], scoring=True, code=code)[0]


def _checksum(run: dict) -> str:
    return f"t{run['source_sha256'][:12]}"


def _fresh(name: str, taken: list[str]) -> str:
    while name in taken:
        name += "_checked"
    return name


def _free_name(store: Store, name: str) -> str:
    known, number, free = store.manifest()["tables"], 1, name
    while free in known:
        number += 1
        free = f"{name} {number}"
    return free


def _about_sheet(run: dict, key: str, verdict: str) -> list[tuple[str, str]]:
    """What the last sheet of an Excel file says. It tells how to fill the list in, and nothing about the flags."""
    return [
        ("Table", run["table"]),
        ("What to do", f"Write yes or no in the column {verdict}. Leave it blank when nobody knows."),
        (
            "Sorting",
            f"Sort by the headings, so that every row stays together. Do not change the column {key}.",
        ),
        ("When done", f"Save the file and read it back in Ithax-ML, on Explore, at the search {run['id']}."),
        ("Written", now()),
        ("Written by", "Ithax-ML"),
    ]


def _target_file(store: Store, name: str | None, kind: str | None, usual: str) -> Path:
    ending = KINDS[0] if kind is None else f".{str(kind).lower().removeprefix('.')}"
    if ending not in KINDS:
        raise PipelineError(
            f"The list is written as {' or '.join(k[1:] for k in KINDS)}, not {kind}.", "usage"
        )
    folder = store.path / "exports"
    folder.mkdir(exist_ok=True)
    if name is None:
        number, out = 1, folder / f"{usual}{ending}"
        while out.exists():
            number += 1
            out = folder / f"{usual} {number}{ending}"
        return out
    if Path(name.replace("\\", "/")).name != name or name.startswith("."):
        raise PipelineError("The file needs a plain name, without a folder.", "usage")
    tables.check_name(Path(name).stem, "file name")
    if Path(name).suffix.lower() not in KINDS:
        raise PipelineError(f"The name must end in {' or '.join(KINDS)}.", "usage")
    if kind is not None and Path(name).suffix.lower() != ending:
        raise PipelineError(f"The name {name} does not end in {ending}.", "usage")
    if (folder / name).exists():
        raise PipelineError(f"There is already a file {folder / name}. Choose another name.", "exists")
    return folder / name


def _check_ids(ids: pl.Series, column: str) -> None:
    if blank := ids.null_count():
        raise PipelineError(
            f"'{column}' is blank in {blank:,} rows, so a verdict could not find its row again. Take the role id "
            "away and search again: the list then carries row numbers.",
            "ids",
        )
    if ids.n_unique() < ids.len():
        twice = ids.filter(ids.is_duplicated())[0]
        raise PipelineError(
            f"'{column}' repeats: {twice} stands in several rows, so a verdict could belong to any of them. Take the "
            "role id away and search again: the list then carries row numbers.",
            "ids",
        )


def _formulas(rows: pl.DataFrame) -> list[str]:
    """Names and texts that a spreadsheet would run when it opens a CSV file. A number with a sign is only a number."""
    named = pl.Series(rows.columns, dtype=pl.String).str.contains(_FORMULA)
    texts = rows.select(pl.col(pl.String, pl.Categorical, pl.Enum).cast(pl.String))
    risky = pl.all().str.contains(_FORMULA) & pl.all().cast(pl.Float64, strict=False).is_null()
    found = [c for c in texts.columns if texts.select(risky).get_column(c).any()] if texts.height else []
    found = list(dict.fromkeys([*(c for c, at in zip(rows.columns, named, strict=True) if at), *found]))
    if not found:
        return []
    return [
        f"{patterns.listed(found)} {'has' if len(found) == 1 else 'have'} text that begins like a formula. A "
        "spreadsheet can run it when it opens this CSV file. Make an Excel file for that, where every text stays text."
    ]


def _ids_at_risk(ids: pl.Series, column: str) -> list[str]:
    """Ids that Excel changes when it opens a CSV file."""
    text = ids.cast(pl.String)
    digits = text.str.contains(r"^\d+$")
    if not (digits & (text.str.contains(r"^0\d") | (text.str.len_chars() > LONGEST_NUMBER))).any():
        return []
    return [
        f"Excel changes some ids in '{column}': it drops zeros in front and digits after the 15th. Open the file "
        "there with Data, From Text/CSV, and give this column the type Text."
    ]


def _answers_already(store: Store, run: dict, df: pl.DataFrame) -> list[str]:
    """Columns that may hold the answer: the known cases of the search, and what the table predicts."""
    roles = store.manifest()["tables"].get(run["table"], {}).get("roles", {})
    names = [(run.get("known") or {}).get("column"), run["target"]]
    names += [c for c, r in roles.items() if r in ("target", "event")]
    return [c for c in dict.fromkeys(filter(None, names)) if c in df.columns]


def run_weight(store: Store, run: dict, df: pl.DataFrame) -> str | None:
    """The column of a survey weight in the searched table."""
    roles = store.manifest()["tables"].get(run["table"], {}).get("roles", {})
    return next((c for c, r in roles.items() if r == "weight" and c in df.columns), None)


def _verdicts(
    store: Store, about: dict, listed: pl.DataFrame, source: str, options: dict | None
) -> pl.Series:
    """Yes, no or nothing for each row of the list. Refuses rows that are not on it."""
    key, verdict, run = about.get("id") or about["number"], about["verdict"], get_run(store, about["run"])
    kind = tables.types_after(run["steps"], run["types"]).get(key, "text") if about.get("id") else "integer"
    with registry.open_rows(store, source, options, [key, verdict]) as lf:
        schema = lf.collect_schema()
        for column in filter(None, [key, about.get("checksum"), verdict]):
            if column not in schema:
                raise PipelineError(
                    f"The checked list has no column '{column}'. Found: "
                    f"{', '.join(c for c in schema if c != ROW)}.",
                    "column_missing",
                )
        given = lf.select(
            core.cast_expr(key, kind, schema[key]).alias("key"),
            core.clean_text(verdict).str.to_lowercase().alias("said"),
            *([core.clean_text(about["checksum"]).alias("sum")] if about.get("checksum") else []),
            *(core.clean_text(c).alias(f"cell {c}") for c in listed.columns if c in schema and c != key),
        ).collect()
    # Lines below the list, such as a total, have neither a key nor a verdict.
    given = given.filter(~(pl.col("key").is_null() & pl.col("said").is_null()))
    if "sum" in given.columns and (given["sum"].drop_nulls() != _checksum(run)).any():
        raise PipelineError(
            f"This list was made from another table than {about['table']} as it was searched. Choose the list that "
            "belongs to it.",
            "other_table",
        )
    own = listed[about["id"]] if about.get("id") else listed[ROW] + 1
    given = given.with_columns(pl.col("key").cast(own.dtype))
    changed = given.filter(pl.col("key").is_null() | ~pl.col("key").is_in(own.to_list()))
    if changed.height:
        shown = ", ".join("blank" if v is None else str(v) for v in changed["key"].head(3))
        raise PipelineError(
            f"{changed.height:,} row{'s' if changed.height != 1 else ''} in this file "
            f"{'are' if changed.height != 1 else 'is'} not on list {about['list']}, by '{key}': {shown}. Excel may "
            "have changed them, or this is another list. Nothing was read.",
            "ids",
        )
    if given["key"].is_duplicated().any():
        twice = given.filter(pl.col("key").is_duplicated())["key"][0]
        raise PipelineError(f"'{key}' {twice} stands in this file more than once. Nothing was read.", "ids")
    if moved := _moved(given, listed, own, key):
        shown = ", ".join(map(str, moved[:3]))
        raise PipelineError(
            f"In {len(moved):,} row{'s' if len(moved) != 1 else ''} of this file the other columns belong to another "
            f"row of the list, by '{key}': {shown}. Perhaps one column was sorted or moved without the others. "
            "Nothing was read.",
            "ids",
        )
    words = given["said"].drop_nulls()
    if len(strange := words.filter(~words.is_in([*YES, *NO])).unique(maintain_order=True)):
        raise PipelineError(
            f"A verdict is yes or no, and blank when nobody knows. Found: {', '.join(strange.head(5))}.",
            "verdicts",
        )
    if not len(words):
        raise PipelineError(f"No row has a verdict yet. Write yes or no in the column '{verdict}'.", "empty")
    answers = given.select("key", yes=pl.col("said").is_in(YES))
    return pl.DataFrame({"key": own}).join(answers, on="key", how="left", maintain_order="left")["yes"]


def _moved(given: pl.DataFrame, listed: pl.DataFrame, own: pl.Series, key: str) -> list:
    """Keys in the file whose cells fit another row of the list better than their own.

    A row is only compared with rows of the list, so a corrected cell or a column that Excel shows in its own way is no
    reason to refuse: no other row fits better then."""
    names = [c for c in listed.columns if f"cell {c}" in given.columns and c not in (key, ROW, "random")]
    # Columns with many values tell rows apart best, and a few of them are enough.
    names = sorted(names, key=lambda c: -listed[c].n_unique())[:TELLING]
    if not names:
        return []
    cells = [(_as_text(listed[c]), _as_text(given[f"cell {c}"])) for c in names]
    told = [(*_codes(a, b), _numbers(a), _numbers(b), _rounding(b)) for a, b in cells]
    at = dict(zip(own.to_list(), range(own.len()), strict=True))
    mine = np.array([at[k] for k in given["key"]])
    moved: list = []
    for start in range(0, given.height, 500):
        rows = slice(start, start + 500)
        fits = np.zeros((len(mine[rows]), own.len()), dtype=np.int16)
        for code, code_given, number, number_given, off in told:
            same = code_given[rows, None] == code
            with np.errstate(invalid="ignore"):
                same |= np.abs(number_given[rows, None] - number) <= off[rows, None]
            fits += same
        worse = fits[np.arange(len(fits)), mine[rows]] < fits.max(axis=1)
        moved += given["key"][rows].filter(pl.Series(worse)).to_list()
    return moved


def _as_text(column: pl.Series) -> pl.Series:
    """Cells as text, with dates and times written in one way."""
    text = column.cast(pl.String).str.strip_chars().str.to_lowercase()
    dates = text.str.replace(r"^(\d{4}-\d\d-\d\d)t", "${1} ").str.replace(r"(:\d\d)\.0+$", "${1}")
    return dates.str.replace(r"^(\d{4}-\d\d-\d\d) 00:00(:00)?$", "${1}")


def _codes(ours: pl.Series, theirs: pl.Series) -> tuple[np.ndarray, np.ndarray]:
    """The same number for the same text. Blank cells of the file fit nothing."""
    codes = pl.concat([ours.rename("t"), theirs.rename("t")]).rank("dense").cast(pl.Int64)
    return codes[: ours.len()].fill_null(-1).to_numpy(), codes[ours.len() :].fill_null(-2).to_numpy()


def _numbers(text: pl.Series) -> np.ndarray:
    """The cells that hold a number, also with a decimal comma."""
    return (
        text.str.replace(r"^([+-]?\d+),(\d+)$", "${1}.${2}")
        .cast(pl.Float64, strict=False)
        .fill_null(np.nan)
        .to_numpy()
    )


def _rounding(text: pl.Series) -> np.ndarray:
    """How far a number may be off because a program shows fewer digits: half of the last one
    that is not zero."""
    parts = text.str.extract_groups(r"^[+-]?\d+(?:[.,](\d+))?(?:e([+-]?\d+))?$").struct.unnest()
    digits = parts["1"].str.strip_chars_end("0").str.len_chars().fill_null(0).cast(pl.Float64)
    power = parts["2"].cast(pl.Float64, strict=False).fill_null(0.0)
    return 0.5000001 * 10.0 ** np.clip((power - digits).to_numpy(), -300, 300)


def _words(found: dict) -> str:
    """What the list says, in two or three sentences."""
    top, low = found["flagged"], found["others"]
    were = "was" if top["real"] == 1 else "were"
    said = f"{top['real']:,} of {top['checked']:,} flagged rows {were} real"
    if not low["checked"]:
        return f"{said}. No random row was checked, so nothing is known about the other rows."
    said += f", and {low['real']:,} of {low['checked']:,} random ones. "
    if low["real"]:
        return f"{said}Between {low['low']:.0%} and {low['high']:.0%} of the other rows may be real."
    return f"{said}Up to {low['high']:.0%} of the other rows may still be real."


def _notes(found: dict, each: float) -> list[str]:
    notes, left = [], found["unchecked"]
    if left:
        notes.append(
            f"{left:,} row{'s have' if left != 1 else ' has'} no verdict and {'were' if left != 1 else 'was'} left "
            "out. The checked rows stand for them. If the hard cases were left blank, the shares are off."
        )
    if each:
        notes.append(
            f"Each random row stands for {each:,.0f} rows. Scores count by that. Models learn from every row the "
            "same, unless you choose to learn with the weights."
        )
    return notes
