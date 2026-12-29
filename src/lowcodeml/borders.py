"""Maps on borders that the user brings: a GeoJSON file with outlines, kept in the project. The app ships no borders and
loads nothing from the net. The names in the file are matched with a column, and each place gets one of five colours."""

from __future__ import annotations

import difflib
import functools
import itertools
import json
import math
import re
import shutil
import unicodedata
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl

from . import amounts, charts, explore
from .portable import PipelineError
from .project import Store, digest, now, read_json, size_words, write_json
from .stats import show
from .words import plural

MOST_BYTES = 20 * 1024 * 1024
MOST_PLACES = 10_000
GRID = 4096  # the longer side of a map in steps. Borders are rounded to them, so that neighbours still touch
MOST_POINTS = 80_000  # of all outlines together; with more, the steps get coarser
FARTHEST = 1e9  # no map in metres reaches as far
STEPS = 5  # colours from pale to dark
FEW_ROWS = 20  # an average or a share of fewer rows jumps about
MOST_LOST = 60  # places without a match that a similar name is looked for
TOLD = 12  # places without a match that a note names
CLASSES = ("places", "width")


# ---- the file


def _folder(store: Store) -> Path:
    return store.path / "borders"


def _files(store: Store, name: str) -> tuple[Path, Path]:
    """The file as it was given, and what the app made of it."""
    plain = re.sub(r"[^a-z0-9]+", "-", name.casefold()).strip("-") or "borders"
    stem = f"{plain[:40]}-{digest(name.casefold(), 6)}"
    return _folder(store) / f"{stem}.geojson", _folder(store) / f"{stem}.json"


def borders(store: Store) -> list[dict]:
    """The files of borders in this project, with the columns of names in each and how many places it has."""
    found = [_kept(str(p), p.stat().st_mtime_ns) for p in _folder(store).glob("*.json")]
    keys = ("name", "file", "bytes", "added", "places")
    return sorted(
        ({k: f[k] for k in keys} | {"names": list(f["columns"])} for f in found),
        key=lambda f: f["name"].casefold(),
    )


def _polygons(shape: Any) -> list:
    """The polygons of a shape, each a list of rings. Points and lines have no area to colour."""
    if not isinstance(shape, dict):
        return []
    if shape.get("type") == "GeometryCollection":
        return [p for one in shape.get("geometries") or [] for p in _polygons(one)]
    held = shape.get("coordinates") or []
    return [held] if shape.get("type") == "Polygon" else held if shape.get("type") == "MultiPolygon" else []


def _rings(shape: Any) -> list[np.ndarray]:
    out = []
    for polygon in _polygons(shape):
        for ring in polygon:
            points = np.array([p[:2] for p in ring], dtype=float)
            if points.ndim != 2 or points.shape[1] != 2 or not (np.abs(points) < FARTHEST).all():
                raise ValueError("a point needs two numbers")
            if len(points) > 3:
                out.append(points)
    return out


def _turned(rings: list[np.ndarray]) -> list[np.ndarray]:
    """Degrees of longitude cut where the widest empty stretch is, so that a country on both sides of the date line
    stays in one piece."""
    spans = sorted((r[:, 0].min(), r[:, 0].max()) for r in rings)
    widest, cut, reach = 360 - (max(b for _, b in spans) - spans[0][0]), None, spans[0][1]
    for low, high in spans[1:]:
        if low - reach > widest:
            widest, cut = low - reach, (low + reach) / 2
        reach = max(reach, high)
    if cut is None:
        return rings
    return [r + np.array([360, 0]) if r[:, 0].max() < cut else r for r in rings]


def _flat(rings: list[np.ndarray]) -> tuple[list[np.ndarray], bool]:
    """Degrees on a flat sheet on which every area keeps its size: a cylinder that touches the middle of the map.
    Numbers that cannot be degrees are metres of a map that is flat already."""
    low, high = np.min([r.min(0) for r in rings], 0), np.max([r.max(0) for r in rings], 0)
    if low[0] < -360 or high[0] > 360 or low[1] < -90.001 or high[1] > 90.001:
        return [r * [1, -1] for r in rings], False
    turned = _turned(rings)
    middle = abs(low[1] + high[1]) / 2
    if high[1] - low[1] > 90:  # a map of the world, which would be very flat with its middle at the equator
        middle = max(middle, 37.5)
    middle = math.cos(math.radians(min(60.0, middle)))
    return [
        np.column_stack(
            (np.radians(r[:, 0]) * middle, -np.sin(np.radians(np.clip(r[:, 1], -90, 90))) / middle)
        )
        for r in turned
    ], True


def _thinned(ring: np.ndarray, step: float) -> np.ndarray | None:
    """The ring on a grid without points that repeat. Neighbours share their points, so they still touch."""
    at = np.round(ring / step).astype(int)
    kept = at[np.append(True, (np.diff(at, axis=0) != 0).any(1))]
    if len(kept) > 1 and (kept[0] == kept[-1]).all():
        kept = kept[:-1]
    return kept if len(kept) > 2 else None


def _outlines(shapes: list[list[np.ndarray]]) -> dict:
    """The rings of every place in whole steps from the upper left corner, and the size of the whole."""
    every, degrees = _flat([r for rings in shapes for r in rings])
    low = np.min([r.min(0) for r in every], 0)
    size = np.max([r.max(0) for r in every], 0) - low
    if not size.max() > 0:
        raise PipelineError("The outlines in this file have no area.", "unsupported")
    grid = GRID
    while True:
        step, done, places = size.max() / grid, iter(every), []
        for rings in shapes:
            own = [next(done) - low for _ in rings]
            kept = [t for r in own if (t := _thinned(r, step)) is not None]
            if not kept:  # an island smaller than a step is still a place
                largest = max(own, key=lambda r: np.ptp(r, 0).max())
                x, y = np.round(largest.mean(0) / step).astype(int)
                kept = [np.array([[x, y], [x + 1, y], [x + 1, y + 1], [x, y + 1]])]
            places.append(kept)
        if grid <= GRID / 8 or sum(len(r) for p in places for r in p) <= MOST_POINTS:
            break
        grid //= 2
    return {
        "wide": int(np.ceil(size[0] / step)) + 1,
        "high": int(np.ceil(size[1] / step)) + 1,
        "degrees": degrees,
        "rings": [[r.ravel().tolist() for r in p] for p in places],
    }


def _read(path: Path) -> dict:
    """What a file of borders holds, checked, or words on what is wrong with it."""
    if path.stat().st_size > MOST_BYTES:
        raise PipelineError(
            f"{path.name} has {size_words(path.stat().st_size)}. A file of borders can have up to "
            f"{size_words(MOST_BYTES)}. Take one with simpler outlines, often called 'generalised' or 'low resolution'.",
            "too_large",
        )
    try:
        held = json.loads(path.read_bytes().decode("utf-8-sig"))
    except (ValueError, RecursionError) as error:
        raise PipelineError(
            f"{path.name} is not a GeoJSON file. From a shapefile, a map program such as QGIS saves one.",
            "unsupported",
        ) from error
    kind = held.get("type") if isinstance(held, dict) else None
    if kind == "Topology":
        raise PipelineError(f"{path.name} is TopoJSON. Save it as GeoJSON first.", "unsupported")
    found = held.get("features") if kind == "FeatureCollection" else [held] if kind == "Feature" else None
    if not isinstance(found, list):
        raise PipelineError(
            f"{path.name} has no places with names. It needs a FeatureCollection.", "unsupported"
        )
    shapes, about = [], []
    try:
        for one in found:
            if rings := _rings(one.get("geometry")):
                shapes.append(rings)
                about.append(dict((one.get("properties") or {}).items()))
    except (ValueError, TypeError, AttributeError, KeyError, IndexError, OverflowError) as error:
        raise PipelineError(f"An outline in {path.name} cannot be read.", "unsupported") from error
    if not shapes:
        raise PipelineError(
            f"{path.name} has no areas, only points or lines. Colours need areas.", "unsupported"
        )
    if len(shapes) > MOST_PLACES:
        raise PipelineError(
            f"{path.name} has {len(shapes):,} places. The most is {MOST_PLACES:,}.", "too_large"
        )
    columns = {}
    for key in dict.fromkeys(k for a in about for k in a):
        values = [a.get(key) for a in about]
        if any(isinstance(v, dict | list | bool) for v in values):
            continue
        words = [None if v is None or str(v).strip() == "" else _word(v) for v in values]
        if len(set(words) - {None}) > (len(words) > 1):  # one word for all of them names nobody
            columns[_written(str(key))] = words
    if not columns:
        raise PipelineError(f"The places in {path.name} have no names.", "unsupported")
    return {"places": len(shapes), "columns": columns} | _outlines(shapes)


def add_borders(store: Store, path: str | Path, name: str | None = None) -> dict:
    """Keep a GeoJSON file with outlines in the project. One of the same name is replaced."""
    path = Path(path).expanduser()
    if not path.is_file():
        raise PipelineError(f"There is no file {path.name}.", "not_found")
    name = _written((name or path.stem).strip())
    if not 1 <= len(name) <= 80:
        raise PipelineError("Give the borders a name of 1 to 80 characters.")
    held = {"name": name, "file": path.name, "bytes": path.stat().st_size, "added": now()} | _read(path)
    given, made = _files(store, name)
    given.parent.mkdir(exist_ok=True)
    write_json(made, held)  # first, so that nothing stays behind where it cannot be written
    shutil.copyfile(path, given)
    return next(b for b in borders(store) if b["name"] == name)


def from_upload(store: Store, upload: str, name: str | None = None) -> dict:
    """`add_borders` for a file that the browser sent."""
    folder = store.path / ".tmp" / f"upload-{upload}"
    files = list(folder.glob("*")) if re.fullmatch(r"[0-9a-f]{32}", upload) else []
    if not files:
        raise PipelineError("The uploaded file is gone. Add it again.", "not_found")
    try:
        return add_borders(store, files[0], name)
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def remove_borders(store: Store, name: str) -> dict:
    """Delete a file of borders from the project. Tables stay as they are; maps that use it say that it is gone."""
    given, made = _files(store, name)
    if not made.is_file():
        raise _unknown(store, name)
    made.unlink()
    given.unlink(missing_ok=True)
    return {"removed": name}


def _unknown(store: Store, name: str) -> PipelineError:
    there = ", ".join(b["name"] for b in borders(store)) or "none yet"
    return PipelineError(f"No borders named '{name}' in this project. There: {there}.", "borders_missing")


@functools.lru_cache(maxsize=16)
def _kept(path: str, _changed: int) -> dict:
    return read_json(Path(path))


def _every(store: Store) -> list[dict]:
    return [_held(store, b["name"]) for b in borders(store)]


def _held(store: Store, name: str | None) -> dict:
    if name is None:
        there = borders(store)
        if not there:
            raise PipelineError(
                "A map needs a file with borders. Add a GeoJSON file, such as one from a statistics office.",
                "borders_missing",
            )
        name = max(there, key=lambda b: b["added"])["name"]
    made = _files(store, name)[1]
    if not made.is_file():
        raise _unknown(store, name)
    return _kept(str(made), made.stat().st_mtime_ns)


# ---- names


def _written(text: str) -> str:
    """Half a character, which a broken program can leave in a file, cannot be stored."""
    return text.encode("utf-8", "replace").decode("utf-8")


def _word(value: Any) -> str:
    whole = isinstance(value, float) and value.is_integer()
    return str(int(value)) if whole else _written(str(value).strip())


# Letters that are no plain letter with a sign.
_LETTERS = str.maketrans(
    {
        "ё": "е",
        "ø": "o",
        "æ": "ae",
        "œ": "oe",
        "ł": "l",
        "đ": "d",
        "ð": "d",
        "þ": "th",
        "ı": "i",
        "'": "",
        "’": "",
    }
)


def _plain(name: str) -> str:
    """A name without capitals, accents and points, and a code without zeros in front. Only Latin and Greek letters lose
    their accents: in other scripts such signs are vowels. Signs with a meaning, as in C+ and C#, stay."""
    name, out, plain = unicodedata.normalize("NFC", name.casefold()).translate(_LETTERS), [], False
    for c in unicodedata.normalize("NFKD", name):
        kind = unicodedata.category(c)
        if kind[0] == "M":
            if not plain:
                out.append(c)
            continue
        plain = unicodedata.name(c, "").startswith(("LATIN", "GREEK"))
        out.append(c if kind[0] in "LNS" or c in "#&*%@" else " ")
    bare = " ".join(unicodedata.normalize("NFC", "".join(out)).split())
    return bare.lstrip("0") or "0" if bare.isdecimal() else bare


def _fitting(held: dict, *ways: list[str]) -> int:
    """How many names have a place in a file."""
    found = 0
    for labels in ways:
        at = _matched(held, labels, None)[1]
        found = max(found, sum(at.key(v) in at for v in labels))
    return found


class Places(dict):
    """The places of each name in a file. Names are compared as `_plain` writes them, but where the file has two names
    that differ only in an accent, only the exact one fits."""

    def __init__(self, words: list[str | None]):
        super().__init__()
        alike: dict[str, set[str]] = {}
        for word in filter(None, words):
            alike.setdefault(_plain(word), set()).add(word.casefold())
        self.exact = {k for k, names in alike.items() if len(names) > 1 and len(set(map(_bare, names))) > 1}
        for i, word in enumerate(words):
            if word:
                self.setdefault(self.key(word), []).append(i)

    def key(self, word: str) -> str:
        plain = _plain(word)
        return _bare(word) if plain in self.exact else plain


def _bare(word: str) -> str:
    """A name with its accents, but without capitals, points and spaces that somebody typed twice."""
    return " ".join(re.sub(r"[.,'’\-]+", " ", unicodedata.normalize("NFC", word.casefold())).split())


def _matched(held: dict, labels: list[str], names_in: str | None) -> tuple[str, Places]:
    """The column of names that fits most labels, and the places of each name in it."""
    if names_in is not None and names_in not in held["columns"]:
        raise PipelineError(
            f"The borders '{held['name']}' have no '{names_in}'. There: {', '.join(held['columns'])}.",
            "usage",
        )
    best = None
    for key in [names_in] if names_in else held["columns"]:
        at = Places(held["columns"][key])
        # Of two that fit alike, the one that tells more places apart: a region has the names of its parts, too.
        fits = (len({k for v in labels if (k := at.key(v)) in at}), len(at))
        if best is None or fits > best[0]:
            best = (fits, key, at)
    return best[1], best[2]


# ---- the map


def _parts(values: list[float], count: int) -> list[float]:
    """The ends between `count` groups of as many values each, or fewer: each end lies between two different values."""
    each, ordered, out = sorted(set(values)), sorted(values), []
    if len(each) <= count:
        return [(a + b) / 2 for a, b in itertools.pairwise(each)]
    for k in range(1, count):
        after = ordered[min(len(ordered) - 1, round(k * len(ordered) / count))]
        before = max((v for v in each if v < after), default=None)
        if before is not None and (not out or (before + after) / 2 > out[-1]):
            out.append((before + after) / 2)
    return out


def _limits(values: list[float], classes: str) -> list[float]:
    """The ends between the colours, at most four of them. Where values lie on both sides of zero, one of them is zero,
    and each side gets its share of the steps."""
    low, high = min(values), max(values)
    if low < 0 < high:
        below, above = [v for v in values if v < 0], [v for v in values if v >= 0]
        part = -low / (high - low) if classes == "width" else len(below) / len(values)
        steps = min(STEPS - 1, max(1, round(STEPS * part)))
        if classes == "width":
            return [low * k / steps for k in range(steps - 1, 0, -1)] + [
                high * k / (STEPS - steps) for k in range(STEPS - steps)
            ]
        return [*_parts(below, steps), 0.0, *_parts(above, STEPS - steps)]
    if classes == "width" and len(set(values)) > STEPS:
        return [low + (high - low) * k / STEPS for k in range(1, STEPS)]
    return _parts(values, STEPS)


def _named(names: list[str]) -> str:
    more = len(names) - TOLD
    return ", ".join(names[:TOLD]) + (f" and {more:,} more" if more > 0 else "")


def places_map(
    store: Store,
    table: str,
    by: str,
    *,
    how: str = "rows",
    value: str | None = None,
    where: str | None = None,
    borders: str | None = None,
    names_in: str | None = None,
    classes: str = "places",
) -> dict:
    """One figure for each place, as a colour inside its borders. `by` has the names or codes of the places, `borders`
    is a file that `add_borders` kept, `names_in` the column of names in it. The colours have the same number of places
    each, or with `classes="width"` the same width."""
    if classes not in CLASSES:
        raise PipelineError(f"classes must be one of: {', '.join(CLASSES)}.", "usage")
    there = _every(store) if borders is None else []
    held = _held(store, borders)
    lf, scope = explore.filtered(store, table, where, names=[by])
    schema = lf.collect_schema()
    charts._label(schema, by)
    figure, measure = amounts._figure(schema, how, value)
    lf, scope = explore.groups_of(store, table, lf, scope, [by], value if how != "rows" else None)
    known = pl.len() if how == "rows" else pl.col(value).count()
    sizes = lf.group_by(a=pl.col(by)).agg(known.alias("n")).collect(engine="streaming")
    blank = int(sizes.filter(pl.col("a").is_null())["n"].sum())
    sizes = sizes.drop_nulls("a").sort(["n", "a"], descending=[True, False])
    names, raw = charts._names(sizes["a"]), [_word(v) for v in sizes["a"]]
    if (
        len(there) > 1
    ):  # nobody chose one: the file that fits the most names, and of equals the one added last
        held = max(there, key=lambda f: (_fitting(f, raw, names), f["added"]))
    column, at = _matched(held, raw, names_in)
    if names != raw and not any(at.key(r) in at for r in raw):  # codes that have names in this project
        column, at = _matched(held, names, names_in)
        raw = names
    # Two spellings of a place are one place. It goes by the one that most rows have.
    spelled: dict[str, str] = {}
    for name, word in zip(names, raw, strict=True):
        spelled.setdefault(at.key(word) if at.key(word) in at else word, name)
    one_place = [spelled[at.key(w) if at.key(w) in at else w] for w in raw]
    where_is = {n: at.get(at.key(w)) for n, w in zip(names, raw, strict=True)}
    of_name = pl.DataFrame(
        {"__a": sizes["a"], "__place_name": one_place}, schema_overrides={"__place_name": pl.String}
    )
    df = (
        lf.join(of_name.lazy(), left_on=by, right_on="__a", how="inner")
        .group_by(a=pl.col("__place_name"))
        .agg(figure.alias("figure"), known.alias("rows"))
        .collect(engine="streaming")
        .filter(pl.col("figure").is_finite() & (pl.col("rows") > 0))
        .sort(["figure", "a"], descending=[True, False])
    )
    if not df.height:
        raise PipelineError("No place has a value.", "empty")
    found: list[dict[str, Any]] = []
    lost: list[dict[str, Any]] = []
    for name, amount, rows in df.iter_rows():
        one = {"name": name, "value": amount, "rows": rows}
        if there := where_is[name]:
            found.append(one | {"at": there})
        else:
            lost.append(one)
    if not found:
        some = [w for w in held["columns"][column] if w][:3]
        raise PipelineError(
            f"No value of {by} is a place in '{held['name']}'. {by} has {', '.join(raw[:3])}; "
            f"the borders have {', '.join(some)}.",
            "no_match",
        )
    seen = {i for one in found for i in one["at"]}
    spare = {_plain(w): w for i, w in enumerate(held["columns"][column]) if w and i not in seen}
    for one in lost[:MOST_LOST]:
        near = difflib.get_close_matches(_plain(one["name"]), list(spare), 1, 0.8)
        if near and not near[0].isdecimal():
            one["near"] = spare[near[0]]
    limits = _limits([f["value"] for f in found], classes)
    for one in found:
        one["step"] = sum(one["value"] > limit or one["value"] == limit == 0 for limit in limits)
    share = value is not None and schema[value] == pl.Boolean and how == "mean"
    called = f"share of {value}" if share else amounts._called(how, value)
    say = (lambda v: f"{v:.1%}") if share else show
    top, low = found[0], found[-1]
    # A bare code reads like an amount. Of several places with the same figure, none is the highest alone.
    called_place = f"{by} " if top["name"].isdecimal() else ""

    def at_end(one: dict) -> str:
        same = sum(f["value"] == one["value"] for f in found) - 1
        return f"{called_place}{one['name']}" + (f" and {plural(same, 'other place')}" if same else "")

    sentence = (
        f"The {called} is {say(top['value'])} everywhere."
        if top["value"] == low["value"]
        else f"The {called} is highest in {at_end(top)} ({say(top['value'])}) and lowest in {at_end(low)} ({say(low['value'])})."
    )
    notes = []
    if lost:
        rows = sum(one["rows"] for one in lost)
        near = [f"{one['name']} may be {one['near']}" for one in lost if "near" in one][:3]
        notes.append(
            f"{plural(len(lost), 'place')} with {plural(rows, 'row')} {'is' if len(lost) == 1 else 'are'} not in the borders, "
            f"so not on the map: {_named([one['name'] for one in lost])}."
            + (f" {'; '.join(near)}." if near else "")
        )
    if twice := [[n for n, o in zip(names, one_place, strict=True) if o == p["name"]] for p in found]:
        twice = [" and ".join(spellings) for spellings in twice if len(spellings) > 1]
        if twice:
            notes.append(f"Taken as one place: {_named(twice)}.")
    if several := [one for one in found if len(one["at"]) > 1]:
        said = [f"{one['name']} ({len(one['at'])})" for one in several]
        notes.append(
            f"The borders have more than one area with this name, and all of them show the same figure: {_named(said)}. If they are "
            "different places, use a column with a name or code of its own for each."
        )
    if spare:
        notes.append(
            f"{plural(len(spare), 'place')} of the borders {'has' if len(spare) == 1 else 'have'} no value and {'stays' if len(spare) == 1 else 'stay'} empty."
        )
    if how in ("rows", "sum"):
        notes.append(
            "Totals are large where many rows are, so such a map mostly shows where the rows are. "
            "An average or a share compares places."
        )
    else:
        few = sum(one["rows"] < FEW_ROWS for one in found)
        if few:
            notes.append(
                f"{plural(few, 'place')} {'has' if few == 1 else 'have'} fewer than {FEW_ROWS} rows, "
                f"so {'its figure says' if few == 1 else 'their figures say'} little."
            )
    if blank:
        notes.append(f"{plural(blank, 'row')} without a {by} {'is' if blank == 1 else 'are'} not on the map.")
    if text := explore.doubts(lf, [c for c in (value if how != "rows" else None, by) if c]):
        doubt = {"doubt": text}
    else:
        doubt = {}
    return {
        "by": by,
        "how": how,
        "measure": measure,
        "share": share,
        "borders": held["name"],
        "names_in": column,
        "names": [k for k in held["columns"]],
        "places": found,
        "without": lost,
        "empty": len(spare),
        "limits": limits,
        "turns": found[-1]["value"] < 0 < found[0]["value"],
        "classes": classes,
        "outlines": {
            "wide": held["wide"],
            "high": held["high"],
            "rings": held["rings"],
            "names": [w or "" for w in held["columns"][column]],
        },
        "sentence": sentence,
        "notes": notes,
        "scope": scope,
    } | doubt
