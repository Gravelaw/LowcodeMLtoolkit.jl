"""Scoring new rows with a finished run or a registered model, from a file, a list of records or a stream."""

from __future__ import annotations

import hashlib
import math
import tempfile
from collections import Counter
from collections.abc import Callable, Container
from functools import cached_property
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np
import polars as pl

from . import data as tables
from . import each_row, live_rows, not_in_data, own_code, portable_network, pretrained, store_files, versions
from . import portable as core
from . import portable_forecast as pf
from .each_row import Each, in_one
from .portable import ROW, PipelineError
from .project import now, read_json, replace, write_json
from .renames import as_learned

if TYPE_CHECKING:
    from .watch import Recorder


FIRST_ROWS = 20  # of the predictions, for the page
NO_ANSWER, FAR = "no answer", "far above what was learned"  # counted beside the values the model never met
OUTSIDE = "far outside"  # and this for numbers in the rows themselves
EXPECTED = "expected"  # and this for listed categories that no training row had
NOT_KNOWN = (
    "Whether values lie far outside the training rows is not known, because this version was registered before the app "
    "kept that. Register its run again to have it checked."
)

TOLD = ("column", "message", "code", "expected")  # of a problem with one row; the row itself stands beside it


class Scorer:
    """A fitted pipeline in a folder: a run folder or a registered model version."""

    def __init__(self, folder: str | Path, name: str = "", *, allow_code: bool = False):
        self.folder = Path(folder)
        if not (self.folder / "model.json").is_file():
            raise PipelineError(f"No model found in {self.folder}.", "not_found")
        self.fitted = read_json(self.folder / "model.json")
        if self.fitted.get("format") not in (core.FORMAT, core.CORRECTED, core.MEANT, core.LISTED):
            raise PipelineError("This model was made by an incompatible version of Ithax-ML.", "integrity")
        check_fitted(self.fitted)
        self.spec = self.fitted["spec"]
        if pretrained.used_by(self.fitted["model"]):
            pretrained.look_here(self.folder)
        self.names_sha256 = None
        if (names := self.folder / "names.json").is_file():
            self.spec["group_names"] = {k: str(v["name"]) for k, v in read_json(names).items()}
            self.names_sha256 = core.sha256_file(names)
        self.name = name or self.folder.name
        self.sha256 = core.sha256_file(self.folder / "model.json")
        code = self.folder / "steps.py"
        self._code = code if code.is_file() and self.needs_code else None
        # Read once: what runs later is what was there when the user said yes to this model.
        self._read = self._code.read_bytes() if self._code and allow_code else None
        manifest = self.folder / "manifest.json"  # only registered versions have one
        self.manifest = read_json(manifest) if manifest.is_file() else {}
        numbered = self.folder.name if self.folder.name.isdigit() else None
        self.run = self.manifest.get("run", numbered)
        # A package has no folder with a number, so its manifest says which version it was.
        self.version = int(numbered) if self.manifest and numbered else self.manifest.get("version")

    def ask(self, since: str | None, ahead: float | None = None) -> Scorer:
        """The same model, asked about rows that have been there for a while. `since` is the column with that time."""
        if since:
            self.fitted = core.ask_under_way(self.fitted, since, ahead)
            self.spec = self.fitted["spec"]
        elif ahead is not None:
            raise PipelineError(
                "Say in `since` which column holds how long each row has been there.", "usage"
            )
        return self

    @property
    def under_way(self) -> dict | None:
        return self.spec.get("under_way")

    @cached_property
    def learned(self) -> each_row.Learned | None:
        """The lowest and highest number of each column in training, or None when that is not known. A registered
        version keeps them; for a run, whoever has the project works them out (`training.learned`)."""
        path = self.folder / "baseline.json"
        return read_json(path).get("learned") if self.manifest and path.is_file() else None

    @cached_property
    def codes(self) -> dict[str, dict]:
        """The names of the codes, as they were when the model learned. A version keeps them, and so does a run."""
        if self.manifest:
            return self.manifest.get("codes") or {}
        path = self.folder / "run.json"
        return (read_json(path).get("codes") or {}) if path.is_file() else {}

    @property
    def code(self) -> core.Code | None:
        """The steps.py of this model, when its steps need one and it may run here."""
        if self._code is None:
            return None
        if self._read is None:
            return core.Code(self._code, own_code.approved(self._code))
        kept = self.manifest.get("files", {}).get("steps.py")
        if kept and hashlib.sha256(self._read).hexdigest() != kept:
            raise PipelineError("steps.py is not the file that this model came with.", "integrity")
        return core.Code(self._code, self._read)

    @property
    def needs_code(self) -> bool:
        return any(s["op"] == "python" for s in self.spec["steps"])

    @property
    def forecasts(self) -> bool:
        """A forecaster takes a history and answers with the periods after it, not with one row per row."""
        return self.spec["task"] == "forecasting"

    def values(self, frame: pl.DataFrame) -> np.ndarray:
        """Plain predictions, to compare with known answers."""
        if self.forecasts:
            return pf.forecast_rows(self.fitted, frame, whole=False)[0][self.spec["target"]].to_numpy()
        return core.predict_pipeline(self.fitted, frame)[0]

    def frame(self, lf: pl.LazyFrame, from_rows: bool = True, refuse_unread: bool = True) -> pl.DataFrame:
        """The rows as the model wants them. Without `from_rows`, no blank is filled from the rows around it. Rows
        that the model has learned from need no `refuse_unread`: what could not be read was a blank there too."""
        if self.forecasts:
            return pf.prepare_history(lf, self.spec, self.code)
        return core.prepare_for_scoring(lf, self.spec, self.code, from_rows, refuse_unread)

    def left_blank(self, frame: pl.DataFrame) -> dict[str, int]:
        """Blanks that the table steps would have filled from the rows around them, by column."""
        filled = {c for s in self.spec["steps"] if core.reads_neighbours(s) for c in s["columns"]}
        return {c: n for c in sorted(filled) if c in frame.columns and (n := frame[c].null_count())}

    def table(
        self,
        frame: pl.DataFrame,
        output: str = "label",
        unseen_total: Counter | None = None,
        from_rows: bool = True,
        plan: dict | None = None,
        refuse: bool = True,
    ) -> tuple[pl.DataFrame, list[str]]:
        """Predictions and notes. `unseen_total` adds up values that were never seen in training, by column, blanks
        where there were none, as "column, blank", and answers that are missing or far too large. `from_rows` tells
        how the frame was made. `plan` is for a forecast: another value for columns that are known in advance.
        `refuse` is that of `core.predictions_table`."""
        if output not in core.OUTPUTS:
            raise PipelineError(f"output must be one of: {', '.join(core.OUTPUTS)}.")
        if output == "range" and self.spec["task"] not in ("regression", "forecasting", "classification"):
            raise PipelineError(
                "Only a predicted number has a range. Ask for the probability instead.", "usage"
            )
        if self.forecasts:
            result, _, notes = pf.forecast_rows(self.fitted, frame, plan)
            return result, notes
        if plan:
            raise PipelineError("Only a forecast can be made for another plan.", "usage")
        result, unseen = core.predictions_table(self.fitted, frame, output, refuse)
        if unseen_total is not None:
            unseen_total.update(unseen)
        notes = [
            f"{c}: {n:,} value(s) never seen in training were treated as unknown."
            + (
                " That is every value: check that the column still holds the same labels."
                if n > 1 and n == frame[c].count()
                else ""
            )
            for c, n in unseen.items()
        ]
        about, counts = not_in_data.notes(self.fitted, frame, self.codes)
        if unseen_total is not None:
            unseen_total.update({f"{c}, {EXPECTED}": n for c, n in counts.items()})
        notes = about + notes
        left = {} if from_rows else self.left_blank(frame)
        blanks = {c: n for c, n in core.new_blanks(self.fitted, frame).items() if c not in left}
        target = self.spec["target"]
        endless, far = core.answers_out_of_reach(self.fitted, result)
        if unseen_total is not None:
            unseen_total.update({f"{c}, blank": n for c, n in (left | blanks).items()})
            unseen_total.update({f"{target}, {k}": n for k, n in ((NO_ANSWER, endless), (FAR, far)) if n})
        notes += left_notes(left) + blank_notes(blanks, frame.height)
        if self.under_way:
            notes = [*self._from_here(frame, result), *notes]
        outside = each_row.far_rows(frame, self.learned or {})
        if unseen_total is not None:
            unseen_total.update({f"{c}, {OUTSIDE}": int(rows.sum()) for c, rows in outside.items()})
        notes += each_row.far_words(frame, self.learned or {}, outside)
        notes += self._beyond(frame, outside) + core.rule_notes(self.spec, frame)
        return result, notes + reach_notes(target, endless, far, self.fitted.get("largest"))

    def _from_here(self, frame: pl.DataFrame, result: pl.DataFrame) -> list[str]:
        """What the chance of rows already under way is about, and which rows have none."""
        since, ahead = self.under_way["since"], self.under_way["ahead"]
        so_far, longest = frame[since].cast(pl.Float64).fill_nan(None), core.longest_watched(self.fitted)
        notes = [
            f"The chance is about the next {ahead:g}, counted from the {since} that each row has reached. The other columns "
            "must say how the row was at its start."
        ]
        unknown, far = int((so_far.is_null() | (so_far < 0)).sum()), so_far.filter(so_far + ahead > longest)
        if unknown:
            notes.append(f"{unknown:,} row(s) have no usable '{since}', so their chance is blank.")
        if len(far):
            notes.append(
                f"{len(far):,} row(s) have no chance: nothing is known about {far.min() + ahead:g} or later, because no "
                f"training row was watched longer than {longest:g}."
            )
        return notes

    def plan_sha256(self, frame: pl.DataFrame, plan: dict | None = None) -> str | None:
        """A checksum of the plan that a forecast was made for. None for models that use no plan."""
        if not self.forecasts or not pf.used_ahead(self.spec):
            return None
        panel = pf.build_panel(frame, self.spec["split"], self.spec["target"])
        return pf.plan_checksum(pf.change_plan(panel, self.spec, plan or {}), self.spec)

    def _beyond(self, frame: pl.DataFrame, said: Container[str] = ()) -> list[str]:
        """Notes on values that no range of a network has seen, see `networks.ranges_read`, unless it is said."""
        notes = [
            f"{name}: {count:,} value(s) lie outside of the lowest to highest in training, so they are scaled below 0 or "
            "above 1."
            for name, count in core.beyond_the_scale(self.fitted, frame).items()
            if name not in said
        ]
        notes += [
            f"{name}: {count:,} date(s) lie outside of the first to last in training. The model has not seen that time."
            for name, count in core.dates_out_of_range(self.fitted, frame).items()
        ]
        for name, edges in (self.fitted["model"].get("ranges") or {}).items():
            if name in said:
                continue
            values = frame[name].cast(pl.Float64).fill_nan(None)
            if count := int(((values < edges[0]) | (values > edges[-1])).sum()):
                notes.append(
                    f"{name}: {count:,} value(s) lie outside of the {edges[0]:g} to {edges[-1]:g} in training. The "
                    "network goes on in a straight line there, so trust these predictions less."
                )
        return notes

    def records(
        self,
        rows: list[dict],
        output: str = "both",
        unseen_total: Counter | None = None,
        seen: Callable[[pl.DataFrame, pl.DataFrame], None] | None = None,
        from_rows: bool = False,
    ) -> tuple[list[dict], list[str]]:
        """Score JSON records. They go through the same text-to-type path as a CSV file. Each is answered on its own;
        `from_rows` also fills blanks from the rows around them, as a file does, when the records are a history.

        `seen` gets the rows as they came and the predictions, to keep a record of live use."""
        frame, notes = self.read_records(rows)
        result, more = self.table(self.frame(frame.lazy(), from_rows), output, unseen_total, from_rows)
        if seen:
            seen(frame, result)
        return self.as_json(result), notes + more

    def as_json(self, result: pl.DataFrame) -> list[dict]:
        """The answers as JSON. An id whose training rows needed text is text in each answer, whatever came with it."""
        text = [pl.col(c).cast(pl.String) for c in self.as_text if c in result.columns]
        if self.forecasts:  # its moments as in a file, with a T: programs find the real values by them
            moments = [c for c, kind in result.schema.items() if kind == pl.Datetime]
            text += [
                pl.col(c).dt.to_string("iso").str.replace(" ", "T").str.replace(r"([+-]\d\d):(\d\d)$", "$1$2")
                for c in moments
            ]
        return tables.json_rows(result.with_columns(text))

    @cached_property
    def as_text(self) -> set[str]:
        path = self.folder / "baseline.json"
        return set(read_json(path).get("as_text", []) if self.manifest and path.is_file() else [])

    @property
    def place(self) -> str | None:
        """The column with the place of a row in its list. It is right only when all rows of the list come together."""
        in_lists = self.spec.get("within") and not core.is_survival(self.spec)
        return f"{self.spec['target']}_place" if in_lists else None

    def _placed_again(self, answers: list[dict], output: str) -> bool:
        """Places among all the answers, because the rows may have been scored in several parts. With yes or no alone
        nobody can tell them, and then they are left out."""
        by, names = self.spec["target"], core.as_names(self.spec["within"])
        if self.spec["task"] == "classification" and output != "probability":
            by = f"{by}_probability"
        if not answers:
            return True
        if any(n not in answers[0] for n in (by, *names)):
            for a in answers:
                a.pop(self.place, None)
            return False
        known = [(i, a) for i, a in enumerate(answers) if a[by] is not None]
        if not known:
            return True
        lists = pl.DataFrame(
            {n: [None if a[n] is None else str(a[n]) for _, a in known] for n in names},
            dict.fromkeys(names, pl.String),
        )
        places = core.places_in_lists(
            np.array([a[by] for _, a in known], dtype=float), core.list_numbers(lists, self.spec)
        )
        for (_, a), place in zip(known, places.tolist(), strict=True):
            a[self.place] = place
        return True

    def each_record(
        self,
        rows: list[dict],
        output: str = "both",
        unseen_total: Counter | None = None,
        seen: Callable[[pl.DataFrame, pl.DataFrame, list[int]], None] | None = None,
        from_rows: bool = False,
        strict: bool = False,
        any_error: bool = False,
    ) -> Each:
        """The same with an answer or an error for each row, so that a bad one does not stop the others.

        `strict` refuses rows with columns the model does not use, labels it never met and numbers far outside what it
        learned from. `seen` also gets the places of its rows among `rows`. With `any_error`, a row that breaks the
        program is an error too, for a stream that must go on."""
        found: dict[int, list[dict]] = {}

        def note(place: int, **problem: str | None) -> None:
            found.setdefault(place, []).append(problem)

        def told(one: dict) -> dict:
            return {"column": None, **{k: v for k, v in one.items() if k in TOLD}}

        for one in live_rows.problems(rows, core.read_inputs(self.spec)):
            note(one["row"] - 1, **told(one))
        if strict:
            for i, row in enumerate(rows):
                for extra in (
                    sorted({_plain(k) for k in row} - set(core.read_inputs(self.spec)))
                    if i not in found
                    else ()
                ):
                    note(i, column=extra, message="is not used by the model", code="unused_column")

        answers: list[tuple[int, dict]] = []
        notes: list[str] = []

        def answer(places: list[int]) -> None:
            raw, about = self.read_records([rows[i] for i in places])
            misfits = each_row.misfits(raw.lazy(), core.read_inputs(self.spec))
            for at, wrong in misfits.items():
                found.setdefault(places[at], []).extend(wrong)
            if misfits:
                left = ~raw[ROW].is_in([*misfits])
                raw, places = raw.filter(left), pl.Series(places).filter(left).to_list()
            if not places:
                return
            counted: Counter = Counter()
            frame = self.frame(raw.lazy(), from_rows)
            if strict and (odd := each_row.strange(self.fitted, frame, self.learned)):
                for at, wrong in odd.items():
                    found.setdefault(places[at], []).extend(wrong)
                left = pl.Series([i not in odd for i in range(len(places))], dtype=pl.Boolean)
                raw, frame, places = (
                    raw.filter(left),
                    frame.filter(left),
                    pl.Series(places).filter(left).to_list(),
                )
                if not places:
                    return
            result, more = self.table(frame, output, counted, from_rows)
            if seen:
                seen(raw, result, places)
            if unseen_total is not None:
                unseen_total.update(counted)
            answers.extend(zip(places, self.as_json(result), strict=True))
            notes.extend(n for n in [*about, *more] if n not in notes)

        def part(places: list[int]) -> None:
            """What goes wrong further on often says in which rows, such as those that break a rule. When it does not, the
            rows are halved until the bad one stands alone."""
            try:
                answer(asked := places)
            except MemoryError:
                raise
            except Exception as error:
                if not (any_error or isinstance(error, PipelineError)):
                    raise
                places = [i for i in places if i not in found]  # what did not fit its type is known already
                if not places:
                    return
                named: dict[int, list[dict]] = {}
                for one in getattr(error, "details", ()):
                    if one.get("row") and asked[one["row"] - 1] not in found:
                        named.setdefault(asked[one["row"] - 1], []).append(told(one))
                if named:
                    found.update(named)
                    places = [i for i in places if i not in named]
                    if places:
                        part(places)
                    return
                if len(places) > 1:
                    half = len(places) // 2
                    part(places[:half])
                    part(places[half:])
                    return
                known = isinstance(error, PipelineError)
                said = str(error) if known else f"{type(error).__name__}: {error}"
                note(places[0], column=None, message=said, code=error.code if known else "failed")

        if self.forecasts:
            raise PipelineError(
                "A forecast needs its whole history, so no row can be left out. Correct the rows and send them again.",
                "usage",
            )
        if places := [i for i in range(len(rows)) if i not in found]:
            part(places)
        answers.sort(key=lambda pair: pair[0])
        errors = [in_one(i + 1, found[i]) for i in sorted(found)]
        if self.place and found:
            placed = self._placed_again([a for _, a in answers], output)
            notes = [
                *notes,
                f"Rows were left out, so {self.place} is the place among the other rows of a list."
                if placed
                else f"Rows were left out, so {self.place} is not told. Ask for the probability too, or send whole lists.",
            ]
        return Each([a for _, a in answers], [i for i, _ in answers], errors, notes)

    def read_records(self, rows: list[dict]) -> tuple[pl.DataFrame, list[str]]:
        named = core.names_of_rows(self.spec["steps"])
        return records_to_frame(rows, core.read_inputs(self.spec), self._truth_words, named)

    @cached_property
    def _truth_words(self) -> dict[str, dict[bool, str]]:
        """How the training rows wrote yes and no in columns of labels, such as "True" in a file from pandas.
        JSON has its own true and false, which must become the same label."""
        parts = core.members_of(self.fitted) if self.fitted["model"].get("kind") == "stack" else [self.fitted]
        words: dict[str, dict[bool, str]] = {}
        for state in (s for p in parts for s in p.get("prep") or []):
            for label in [*(state.get("levels") or []), state.get("reference")]:
                if isinstance(label, str) and label.lower() in ("true", "false"):
                    words.setdefault(state["name"], {}).setdefault(label.lower() == "true", label)
        return words


def check_fitted(fitted: dict) -> None:
    """Refuse a model file whose parts do not fit together, before anything is calculated with it.

    LightGBM text has its own check, when it is loaded."""
    try:
        spec = fitted["spec"]
        members = fitted["model"].get("members")
        parts = [fitted] if members is None else members
        if members is not None:
            shares = _finite([m["share"] for m in members], (len(members),))
            if not len(members) or shares.min() < 0 or abs(shares.sum() - 1) > 1e-6:
                raise ValueError("the shares of a stack do not add up")
        for part in parts:
            width = None if spec["task"] == "forecasting" else len(core.prep_names(part["prep"]))
            for entry in part.get("prep") or []:
                for rule in entry.get("expected", {}).values():
                    if (
                        rule["do"] not in (*core.EXPECTED, "nearest")
                        or not 1 <= len(rule.get("like", "x")) <= 2
                    ):
                        raise ValueError("what to do with an expected category is unknown")
                    if "like" in rule and abs(_finite([*rule["like"].values()], (None,)).sum() - 1) > 1e-9:
                        raise ValueError("the shares of an expected category do not add up")
                if entry["kind"] in ("group", "unusual"):  # they hold a small model of their own
                    _check_model(entry["model"], len(core.prep_names(entry["inner"])))
                if entry["kind"] == "squeezed":
                    size = len(core.prep_names(entry["inner"]))
                    for layer in entry["layers"]:
                        size = _finite(layer["weights"], (size, None)).shape[1]
                        _finite(layer["shift"], (size,))
                    for name in ("center", "spread"):
                        _finite(entry[name], (size,))
                    if size != entry["columns"]:
                        raise ValueError("the squeezed columns do not fit")
                if entry["kind"] == "against":
                    _finite(entry["values"], (len(entry["levels"]) + 2,))
                    _finite([entry["center"], entry["spread"]], (2,))
                if entry["kind"] == "pieces":
                    _finite(core._unpack(entry["matrix"]), (len(entry["pieces"]), entry["columns"]))
                    _finite(entry["idf"], (len(entry["pieces"]),))
            _check_model(part["model"], width)
            if spec["task"] == "survival":
                _check_curve(part["model"]["curve"])
            if chances := part["model"].get("chances"):
                _check_chances(chances, max(2, len(part["model"].get("seen", []))))
        if target := fitted["model"].get("target"):
            _check_target(target)
        if "around" in fitted:
            _check_range(fitted["around"], spec)
        if fitted.get("format") != core.format_of(fitted):
            raise ValueError("its steps do not fit its format")
    except (KeyError, TypeError, ValueError, IndexError, AttributeError) as error:
        if isinstance(error, PipelineError):
            raise
        problem = f"{error} is missing" if isinstance(error, KeyError) else str(error)
        raise PipelineError(f"The model file is damaged: {problem}.", "integrity") from error


def _check_target(target: dict) -> None:
    """The scale that a target was learned on, see `portable.from_scale`."""
    if target["scale"] not in core.SCALES or target["answer"] not in core.ANSWERS:
        raise ValueError("the scale of the target is unknown")
    _finite([target["shift"]], (1,))
    if target["scale"] == "both_sides":
        if _finite([target["unit"]], (1,))[0] <= 0:
            raise ValueError("the unit of the target is not above 0")
        if target["least"] is not None:
            _finite([target["least"]], (1,))


def _check_range(found: dict, spec: dict) -> None:
    """The range around a predicted number, see `portable.learn_range`."""
    if spec["task"] == "classification":
        least = _finite(found["least"], (len(spec["classes"]),))
        if not 0.5 <= found["share"] <= 0.99 or (least < -1e-9).any() or (least > 1).any():
            raise ValueError("the limits of the likely classes cannot be")
        return
    learned = found["width"] == core.LEARNED
    if spec["task"] != "regression" or not (learned or found["width"] in core.WIDTHS):
        raise ValueError("the range does not fit the model")
    if learned:
        if spec["model"] != "custom_network" or core.goal_of(spec)[0] != "range":
            raise ValueError("the range does not fit the model")
        return
    share, level, least = _finite([found["share"], found["level"], found["least"]], (3,))
    if not 0.5 <= share <= 0.99 or level < 0 or least <= 0:
        raise ValueError("the range has a width that cannot be")
    if found["width"] == "row":
        part = found["size"]
        if part["model"]["kind"] != "lightgbm":
            raise ValueError("the range has an unknown kind of model")
        _check_model(part["model"], len(core.prep_names(part["prep"])))


def _check_curve(curve: dict) -> None:
    """How the chance falls over time, see `portable._settle`."""
    times, hazard = _finite(curve["times"], (None,)), _finite(curve["hazard"], (None,))
    _finite([curve["center"], curve["slope"]], (2,))
    if len(times) != len(hazard) or (np.diff(times) <= 0).any():
        raise ValueError("the moments of the curve are not in order")
    if (np.diff(hazard, prepend=0.0) < 0).any():
        raise ValueError("the curve goes back up")


def _check_chances(chances: dict, count: int) -> None:
    """How chances are corrected, see `portable._correct_chances`."""
    _finite(chances["shifts"], (count,))
    if chances["way"] == "curve" and _finite(chances["slope"], ()) < 0:
        raise ValueError("the slope of the corrected chances is below 0")
    if "soften" in chances and _finite(chances["soften"], ()) <= 0:
        raise ValueError("the corrected chances have no rows behind them")


def _finite(values: object, shape: tuple) -> np.ndarray:
    """Numbers of this shape; None allows any size."""
    out = np.array(values, dtype=np.float64)
    fits = out.ndim == len(shape) and all(n in (None, m) for n, m in zip(shape, out.shape, strict=True))
    if not fits or not np.isfinite(out).all():
        raise ValueError("a list of numbers has the wrong size or a value that is not a number")
    return out


def _check_model(model: dict, width: int | None) -> None:
    kind, seen = model.get("kind"), model.get("seen")
    if kind is None and width is None:  # forecasters without a table model
        return
    many = seen is not None and len(seen) > 1
    if kind in ("linear", "kernel"):
        inside = width
        if kind == "kernel":
            inside = len(_finite(model["vectors"], (None, width)))
            if _finite(model["gamma"], ()) <= 0 or not inside:
                raise ValueError("gamma must be above 0")
        _finite(model["coef"], (len(seen), inside) if many else (inside,))
        _finite(model["intercept"], (len(seen),) if many else ())
    elif kind == "network":
        size = width
        for layer in model["layers"]:
            size = _finite(layer["weights"], (size, None)).shape[1]
            _finite(layer["start"], (size,))
        if not model["layers"] or size != (len(seen) if many else 1):
            raise ValueError("the last layer does not fit the answer")
    elif kind == "graph":
        portable_network.check(model, width, len(seen) if many else 1)
        for other in model.get("others", []):
            portable_network.check(other, model["width"], 1)
    elif kind == "random_forest":
        count = len(seen) if many else 1
        if not isinstance(model["trees"], int) or model["trees"] < 1 or len(model["texts"]) != count:
            raise ValueError("the number of trees does not fit")
        for name in ("prior", "center"):
            if model.get(name) is not None:
                _finite(model[name], (count,))
    elif kind == "steps":
        steps, codes = model["steps"], model["codes"]
        if (
            not isinstance(steps, int)
            or not 1 <= steps <= 1000
            or 1 not in codes
            or codes != sorted({0, *codes})
        ):
            raise ValueError("the steps of time do not fit the outcomes")
        _check_model(model["inside"], width + 1)
        _finite(model["shifts"], (steps, len(codes) - 1))
        if _finite(model["slope"], ()) < 0 or model["outcomes"] < codes[-1]:
            raise ValueError("the correction of the chances is wrong")
        if max(model["curve"]["hazard"]) > steps:
            raise ValueError("the curve goes beyond the last step")
    elif kind in core.BOOSTED:
        if not isinstance(model["text"], str):
            raise ValueError("the trees are missing")
        if kind == "catboost" and model["link"] not in ("identity", "log", "logit", "softmax"):
            raise ValueError("the scale of the trees is unknown")
    elif kind == "pretrained":
        config = model["config"]
        sizes = [
            config[k] for k in ("patch", "width", "heads", "head_size", "layers", "usual_lines", "usual_rows")
        ]
        if not all(isinstance(n, int) and 0 < n <= 100_000 for n in [*sizes, model["lags"]]):
            raise ValueError("the settings of the pretrained model are wrong")
        levels = _finite(config["levels"], (None,))
        if 0.5 not in config["levels"] or (np.diff(levels) <= 0).any():
            raise ValueError("the levels of the pretrained model are wrong")
    elif kind == "rebuilt":
        portable_network.check(model["network"], width, width)
        _finite(model["usual"], (width,))
    elif kind == "seeds":
        if model["of"] not in core.AVERAGED or model["link"] not in ("identity", "log", "logit", "softmax"):
            raise ValueError("the kind of the averaged models is unknown")
        texts = [m["text"] for m in model["models"]]
        if not texts or len(texts) != len(model["seeds"]) or not all(isinstance(t, str) for t in texts):
            raise ValueError("some of the averaged models are missing")
    elif kind == "distance":
        _finite(model["center"], (width,))
        _finite(model["whiten"], (width, width))
    elif kind == "centers":
        _finite(model["centers"], (None, width))
    elif kind in ("mixture", "density"):
        groups = len(_finite(model["weights"], (None,)))
        _finite(model["centers"], (groups, width))
        _finite(model["whiten"], (groups, width, width))
    elif kind == "neighbours":
        count = len(_finite(model["centers"], (None, width)))
        for name in ("reach", "density"):
            _finite(model[name], (count,))
        if not isinstance(model["neighbours"], int) or not 1 <= model["neighbours"] <= count:
            raise ValueError("the number of neighbours is wrong")
    elif kind == "tails":
        rows, fewest = model["rows"], model["fewest"]
        if len(model["columns"]) != width or min(rows, fewest) <= 0:
            raise ValueError("the tails do not fit the columns")
        for tail in (c[side] for c in model["columns"] for side in ("below", "above")):
            values = _finite(tail["values"], (None,))
            counts = _finite(tail["rows"], (len(values),))
            if (np.diff(values) <= 0).any() or (np.diff(counts) < 0).any() or (counts <= 0).any():
                raise ValueError("a tail is not in order")
            if (counts > rows).any():
                raise ValueError("a tail has more rows than the table")
    elif kind == "bins":
        edges = _finite(model["edges"], (width, None))
        _finite(model["scores"], (width, edges.shape[1] - 1))
        if edges.shape[1] < 3 or (np.diff(edges) <= 0).any() or _finite(model["margin"], ()) < 0:
            raise ValueError("the bars are not in order")
    elif kind == "forest":
        _finite(model["usual"], ())
        if not model["trees"]:
            raise ValueError("there are no trees")
    elif width is not None:
        raise ValueError(f"unknown kind of model '{kind}'")


def blank_notes(blanks: dict[str, int], rows: int) -> list[str]:
    """Said beside predictions and explanations when a column is blank that never was in training."""
    return [
        f"{c}: {'blank' if rows == 1 else f'{n:,} blank value' + ('s' if n > 1 else '')}, but it was never blank in "
        "training. The model has not learned what that means, so its answer there is a guess."
        for c, n in blanks.items()
    ]


def left_notes(left: dict[str, int]) -> list[str]:
    """Said when blanks were not filled from other rows, though the training rows were."""
    return [
        f"{c}: {n:,} blank value{'s' if n > 1 else ''} not filled from the rows around, because the answer would depend "
        "on which rows are sent together. The model treats them as blank. If the rows are a history in order, ask for "
        "the fill (fill_from_rows in a request, --fill-from-batch for a stream), or score them as a file."
        for c, n in left.items()
    ]


def reach_notes(target: str, endless: int, far: int, largest: float | None) -> list[str]:
    """Said when the inputs lie so far from the training rows that the predicted number makes no sense."""
    notes = []
    if endless:
        notes.append(
            f"{target}: {endless:,} answer{'s' if endless > 1 else ''} left blank, because the number was too large to "
            "write. These rows are far from anything the model learned from."
        )
    if far:
        notes.append(
            f"{target}: {far:,} answer{'s are' if far > 1 else ' is'} more than 10 times the largest value in training "
            f"({largest:,.6g}). Do not trust {'them' if far > 1 else 'it'} without a look at the inputs."
        )
    return notes


def _plain(name: str) -> str:
    return name.encode(errors="replace").decode()


def _as_text(value: object, column: str, truth: dict[str, dict[bool, str]] | None, comma: bool) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return (truth or {}).get(column, {}).get(value, "true" if value else "false")
    if isinstance(value, float) and value.is_integer() and abs(value) < 2**53:
        return str(int(value))
    if comma and isinstance(value, float) and math.isfinite(value):
        return np.format_float_positional(value).replace(
            ".", ","
        )  # a real number, for a column written "1.200,50"
    return str(value)


def records_to_frame(
    rows: list[dict],
    inputs: dict[str, str],
    truth: dict[str, dict[bool, str]] | None = None,
    named: dict[str, str] | None = None,
) -> tuple[pl.DataFrame, list[str]]:
    """Rows as text, to be read like a file. `named` are columns that rows can have but need not: they say which row a
    corrected value belongs to."""
    if not rows or not all(isinstance(r, dict) for r in rows):
        raise PipelineError("Send at least one row, each as an object with column names.", "empty")
    broken = live_rows.problems(rows, inputs)
    if incomplete := [p for p in broken if p["code"] != "broken_text"]:
        raise PipelineError("Some rows are incomplete.", "column_missing", incomplete[:20])
    if broken:
        raise PipelineError("Some values are not valid text.", "encoding", broken[:20])
    also = [c for c in named or {} if c not in inputs and any(c in row for row in rows)]
    extra = sorted({_plain(k) for row in rows for k in row} - {*inputs, *also})
    notes = [f"Ignored columns the model does not use: {', '.join(extra)}."] if extra else []

    columns = {
        c: pl.Series(c, [_as_text(row[c], c, truth, k in core.COMMA_TYPES) for row in rows], dtype=pl.String)
        for c, k in inputs.items()
    }
    for c in also:  # a value that names no row corrects nothing
        comma = named[c] in core.COMMA_TYPES
        words = [
            None if isinstance(v := row.get(c), list | dict) else _as_text(v, c, truth, comma) for row in rows
        ]
        columns[c] = pl.Series(c, [w and w.encode(errors="ignore").decode() for w in words], dtype=pl.String)
    frame = pl.DataFrame({ROW: pl.Series(range(len(rows)), dtype=pl.Int64), **columns})
    return frame, notes


# What a request only holds when somebody asked for it. Left out now and given before, it is another request.
NOT_ALWAYS = ("read_as", "fixes", "plan", "under_way", "sources", "names_sha256")


def score_file(
    scorer: Scorer,
    source: str | Path,
    out: str | Path,
    *,
    output: str = "label",
    contract: str | Path | None = None,
    reasons: int = 0,
    run_key: str | None = None,
    options: dict | None = None,
    recorder: Recorder | None = None,
    with_ids: bool = False,
    known_rows: Callable[[str], list[str]] | None = None,
    plan: dict | None = None,
    since: str | None = None,
    ahead: float | None = None,
    rejects: str | Path | None = None,
    rename: dict[str, str] | Callable[[list[str]], dict[str, str]] | None = None,
    originals: Callable[[Path], tuple[pl.LazyFrame, dict]] | None = None,
) -> dict:
    """Score a file and write predictions in one step: either the complete file appears or nothing does.

    `contract` is an example of the expected output, such as a Kaggle sample submission. With `run_key`,
    repeating the same request returns the earlier result instead of scoring again. `reasons` adds that many
    columns with what pushed each prediction most. A `recorder` counts the rows as live use of the model.
    `with_ids` puts the columns that name the rows in front, for a model without an id column. `known_rows` gets the
    checksum of the input and returns notes when the model has learned from these rows. `plan` gives columns that a
    forecast knows in advance another value. `since` is for a model of the time until something happens: the column with
    how long each row has been there already. The answer is then the chance that it happens within the next `ahead`.
    One value that does not fit refuses the file; with `rejects`, a .csv file, such rows go there with their number and
    the reason, and the others are scored. `rename` says which columns the model knows under another name: {name in the
    file: name of the model}, or a function that gets the columns.
    `originals` puts the rows together from the original tables, see `originals.open_originals`; `source` only names them.
    """
    scorer.ask(since, ahead)
    source, out = Path(source), Path(out)
    if out.suffix.lower() not in (".csv", ".parquet"):
        raise PipelineError("Write predictions to a .csv or .parquet file.")
    if not 0 <= reasons <= 20:
        raise PipelineError("Ask for 0 to 20 reasons.", "usage")
    if reasons and contract:
        raise PipelineError(
            "Reasons are extra columns, so they cannot go into a file with a fixed layout.", "usage"
        )
    if contract and not Path(contract).is_file():
        raise PipelineError(f"File not found: {contract}", "not_found")
    refuse_same_file(out, source, *([contract] if contract else []))
    if rejects:
        rejects = Path(rejects)
        if scorer.forecasts:
            raise PipelineError("A forecast needs its whole history, so no row can be left out.", "usage")
        if rejects.suffix.lower() != ".csv":
            raise PipelineError("Write the rows that cannot be scored to a .csv file.", "usage")
        refuse_same_file(rejects, out, source, *([contract] if contract else []))
    manifest_path = out.with_name(out.name + ".manifest.json")
    with tempfile.TemporaryDirectory(prefix="lowcodeml-") as folder:
        lf, origin = (
            originals(Path(folder)) if originals else open_source(source, Path(folder), options or {})
        )
        request = {"input_sha256": origin["sha256"], "model_sha256": scorer.sha256, "output": output}
        request["contract_sha256"] = core.sha256_file(contract) if contract else None
        if callable(rename):
            rename = rename(lf.collect_schema().names())
        if rename:
            request["read_as"] = rename
        if "sources" in origin:
            request["sources"] = origin["sources"]
        if "fixes" in origin:
            request["fixes"] = origin["fixes"]
        if scorer.names_sha256:  # other names are another answer
            request["names_sha256"] = scorer.names_sha256
        if plan:
            request["plan"] = plan
        if scorer.under_way:
            request["under_way"] = scorer.under_way
        if run_key and out.is_file() and manifest_path.is_file():
            earlier = read_json(manifest_path)
            asked = {**dict.fromkeys(NOT_ALWAYS), **request, "run_key": run_key}
            same = all(earlier.get(k) == v for k, v in asked.items())
            same = same and earlier.get("reasons", 0) == reasons
            same = same and earlier.get("with_ids", False) == with_ids
            same = same and (earlier.get("rejected") is not None) == bool(rejects)
            same = same and (not rejects or rejects.is_file())
            if same and earlier["output_sha256"] == core.sha256_file(out):
                return {**earlier, "unchanged": True}
        lf = as_learned(lf, rename, core.read_inputs(scorer.spec))
        refused = None
        if rejects:
            lf, refused = _set_apart(lf, core.read_inputs(scorer.spec))
        frame = scorer.frame(lf)
        if rejects and (new := core.rows_with_new_labels(scorer.fitted, frame, refused=True)):
            lf, frame, refused = _set_apart_new(lf, frame, refused, new, core.NEW_LABEL)
        if rejects and (away := core.refused_expected(scorer.fitted, frame)):
            lf, frame, refused = _set_apart_new(lf, frame, refused, away, core.EXPECTED_LABEL)
        result, notes = scorer.table(frame, output, plan=plan)
        highest = None
        if scorer.under_way:
            chance = result[core.survival_columns(scorer.spec)["chance"]]
            highest = chance.arg_sort(descending=True, nulls_last=True)
        if (sha := scorer.plan_sha256(frame, plan)) is not None:
            request["plan_sha256"] = sha
        if scorer.manifest and scorer.learned is None and not scorer.forecasts:
            notes.append(NOT_KNOWN)
        if refused is not None and refused.height:
            many = refused.height > 1
            text = f"{refused.height:,} row{'s' if many else ''} could not be scored. {'They are' if many else 'It is'}"
            notes = [f"{text} in {rejects.name}, with the reason.", *notes]
        if scorer.spec["task"] == "anomaly" and result.height:
            notes = [_flagged(scorer.spec, result, output), *notes]
        notes = [*(f"{a} was used as {b}." for a, b in (rename or {}).items()), *notes]
        if recorder:
            both = result if output == "both" else scorer.table(frame, "both")[0]
            rows, weight = (
                core.typed_inputs(lf, scorer.spec).collect(),
                core.weights_of(lf, scorer.spec),
            )
            live = rows if weight is None else rows.with_columns(weight), both
        if reasons:
            from .insight import add_reasons

            result = add_reasons(scorer, frame, result, reasons)
        if with_ids and not contract and not scorer.forecasts and not scorer.spec.get("id"):
            result = _named(lf, result, scorer.spec["target"])
        if known_rows:
            notes = [*known_rows(origin["sha256"]), *notes]
        notes = [*origin.get("notes", []), *notes]
    id_column = scorer.spec.get("id")
    if id_column:
        _check_ids(result[id_column])
    renamed: dict[str, str] = {}
    if contract and scorer.forecasts:
        raise PipelineError("A forecast has its own columns, so it cannot follow an example file.", "usage")
    if contract:
        result, renamed = apply_contract(result, contract, id_column, scorer.spec)
    out.parent.mkdir(parents=True, exist_ok=True)
    replaced = out.exists()
    temporary = out.with_name(f".{out.name}.part")
    try:
        if out.suffix.lower() == ".csv":
            sha = core.write_csv(result, temporary)
        else:
            result.write_parquet(temporary)
            sha = core.sha256_file(temporary)
        if rejects:
            rejects.parent.mkdir(parents=True, exist_ok=True)
            core.write_csv(refused, aside := rejects.with_name(f".{rejects.name}.part"))
            replace(aside, rejects)
        replace(temporary, out)
    except PermissionError as error:
        raise PipelineError(
            f"{out.name} cannot be written. Close it in other programs, such as Excel, and try again.",
            "file_open",
        ) from error
    finally:
        temporary.unlink(missing_ok=True)
    manifest = {
        "created": now(),
        "model": scorer.name,
        "model_name": versions.name_of(scorer.folder, scorer.manifest) if scorer.manifest else None,
        "model_version": scorer.version,
        "run_id": scorer.run,
        **request,
        "reasons": reasons,
        "with_ids": with_ids,
        "input": origin["name"],
        "rows": result.height,
        **({"rejected": refused.height, "rejects": str(rejects)} if rejects else {}),
        "output_sha256": sha,
        "columns": result.columns,
        "renamed": renamed,
        "run_key": run_key,
        "notes": notes,
    }
    write_json(manifest_path, manifest)
    if recorder:  # only now, so a file that was not written does not count
        recorder.add(*live)
    shown = result if highest is None else result[highest.head(FIRST_ROWS)]  # who is most likely to be next
    first = tables.json_rows(shown.head(FIRST_ROWS)) if with_ids else None
    return {**manifest, "path": str(out), "unchanged": False, "replaced": replaced, "first": first}


def _set_apart(lf: pl.LazyFrame, inputs: dict[str, str]) -> tuple[pl.LazyFrame, pl.DataFrame]:
    """The rows whose values fit, and the others as they came, with their number and the reason in front."""
    core.require_columns(lf.collect_schema(), inputs)
    bad = {
        row: "; ".join(f"{one['column']}: {one['message']}" for one in found)
        for row, found in each_row.misfits(lf, inputs).items()
    }
    front = {}
    for name in ("row", "reason"):
        while name in lf.collect_schema():
            name += "_"
        front[len(front)] = name
    told = pl.DataFrame({ROW: [*bad], front[1]: [*bad.values()]}, schema={ROW: pl.Int64, front[1]: pl.String})
    refused = lf.join(told.lazy(), on=ROW, how="inner").sort(ROW).collect()
    order = [pl.col(ROW).add(1).alias(front[0]), front[1], pl.exclude(ROW, front[1])]
    left = lf.filter(~pl.col(ROW).is_in([*bad])) if bad else lf
    if bad and not left.select(pl.len()).collect().item():
        raise PipelineError(f"No row can be scored. The first one: {told[front[1]][0]}.", "type_mismatch")
    return left, refused.select(order)


def _set_apart_new(
    lf: pl.LazyFrame, frame: pl.DataFrame, refused: pl.DataFrame, new: dict[str, np.ndarray], why: str
) -> tuple[pl.LazyFrame, pl.DataFrame, pl.DataFrame]:
    """The same for rows with a label that the model refuses, which only its preparation can tell."""
    place, reason = refused.columns[:2]
    rows = frame.select(
        ROW,
        pl.concat_str(
            [pl.when(pl.Series(marks)).then(pl.lit(f"{name}: {why}")) for name, marks in new.items()],
            separator="; ",
            ignore_nulls=True,
        ).alias(reason),
    ).filter(pl.any_horizontal(pl.Series(name, marks) for name, marks in new.items()))
    more = lf.join(rows.lazy(), on=ROW, how="inner").sort(ROW).collect()
    more = more.select(pl.col(ROW).add(1).alias(place), reason, pl.exclude(ROW, reason))
    apart = rows[ROW].implode()
    if rows.height == frame.height:
        raise PipelineError(f"No row can be scored. The first one: {rows[reason][0]}.", "new_label")
    return (
        lf.filter(~pl.col(ROW).is_in(apart)),
        frame.filter(~pl.col(ROW).is_in(apart)),
        pl.concat([refused, more]).sort(place),
    )


def _named(lf: pl.LazyFrame, result: pl.DataFrame, target: str | None) -> pl.DataFrame:
    """The predictions with the columns of the input that name its rows in front, such as customer_id. An id may
    occur twice here: nobody said that it must not."""
    names = [
        c for c in lf.collect_schema() if tables.names_rows(c) and c not in (ROW, target, *result.columns)
    ]
    if not names:
        return result
    rows = lf.select(ROW, *names).sort(ROW).drop(ROW).collect()
    return rows.hstack(result) if rows.height == result.height else result


def _flagged(spec: dict, result: pl.DataFrame, output: str) -> str:
    """How many rows to check there are now, beside how many somebody planned for."""
    if output == "probability":
        count = int((result[result.columns[-1]] >= spec["threshold"]).sum())
    else:
        count = int(result[spec["target"]].sum())
    planned = max(1, round(result.height * spec["share"]))
    return f"Flagged {count:,} of {result.height:,} rows; you planned {planned:,}."


def refuse_same_file(out: str | Path, *inputs: str | Path) -> None:
    for path in map(Path, inputs):
        if path.resolve() == Path(out).resolve():
            raise PipelineError(f"{path.name} is also the input. Write to another file.", "usage")


def open_source(source: Path, folder: Path, options: dict) -> tuple[pl.LazyFrame, dict]:
    """Open any supported file for reading. Parquet is read in place; other formats are copied first.

    With `dialect` in the options the file is a copy Ithax-ML made at import, so nothing is detected again.
    """
    if "dialect" in options:
        sha = options.get("sha256") or core.sha256_file(source)
        return store_files.scan_source(source, options["dialect"]), {"name": source.name, "sha256": sha}
    if source.suffix.lower() == ".parquet" and source.is_file() and not options.get("sql"):
        try:
            lf = core.scan(source)
            lf.collect_schema()
        except (pl.exceptions.PolarsError, OSError) as error:
            raise PipelineError(
                f"{source.name} is not a Parquet file, or it is damaged.", "unreadable"
            ) from error
        return lf, {"name": source.name, "sha256": core.sha256_file(source)}
    defaults = {"sheet": None, "header_row": 1, "separator": None, "encoding": None, "sql": None}
    options = {k: v for k, v in options.items() if v is not None}
    copy, meta = tables._copy_in(source, folder, {**defaults, **options})
    return core.scan(copy, meta["dialect"]), meta["source"]


def _check_ids(ids: pl.Series) -> None:
    if ids.null_count():
        raise PipelineError(f"{ids.null_count():,} row(s) have no id.", "contract")
    repeated = ids.filter(ids.is_duplicated())
    if repeated.len():
        examples = ", ".join(map(str, repeated.unique().head(5).to_list()))
        raise PipelineError(
            f"{repeated.n_unique():,} id(s) appear more than once, for example {examples}.", "contract"
        )


def apply_contract(result: pl.DataFrame, contract: str | Path, id_column: str | None, spec: dict):
    """Make the output match an example file: same columns, same order, and exactly the same ids.

    One probability per class may be named after the class alone (`gold`) or with the target (`medal_gold`).
    """
    with tempfile.TemporaryDirectory(prefix="lowcodeml-") as folder:
        lf, _ = open_source(Path(contract), Path(folder), {})
        example = lf.drop(ROW).collect()
    if not id_column or id_column not in example.columns:
        raise PipelineError(
            f"The output contract needs the id column '{id_column or 'none set'}'.", "contract"
        )
    renamed: dict[str, str] = {}
    wanted = [c for c in example.columns if c not in result.columns]
    spare = [c for c in result.columns if c not in example.columns]
    by_class = {}
    if core.is_multiclass(spec):
        for label, column in zip(spec["classes"], core.probability_columns(spec), strict=True):
            named = [n for n in (label, f"{spec['target']}_{label}") if n in wanted]
            if column in spare and named:
                by_class[column] = named[0]
    if len(wanted) == 1 and len(spare) == 1:
        renamed = {spare[0]: wanted[0]}
    elif wanted and set(by_class.values()) == set(wanted):
        renamed = by_class
    elif wanted:
        raise PipelineError(
            f"The output contract expects columns that are not produced: {', '.join(wanted)}.", "contract"
        )
    expected = example[id_column].cast(pl.String).str.strip_chars()
    actual = result[id_column].cast(pl.String)
    missing, extra = set(expected) - set(actual), set(actual) - set(expected)
    if missing or extra:
        details = [{"id": i, "message": "missing from the predictions"} for i in sorted(missing)[:10]]
        details += [{"id": i, "message": "not in the contract"} for i in sorted(extra)[:10]]
        raise PipelineError(
            f"The ids do not match the contract: {len(missing):,} missing, {len(extra):,} unexpected.",
            "contract",
            details,
        )
    return result.rename(renamed).select(example.columns), renamed
