"""The overview next month: which findings are new, gone, changed, or the same within chance.

Both sides are overviews that were kept (overview.py). Nothing is worked out again on old rows, which may be gone."""

from __future__ import annotations

import math

import scipy  # its parts load when they are first used

from . import data as tables
from . import overview, samples
from .links import LIMIT
from .portable import PipelineError
from .project import Progress, Store, read_json, silent, write_json

ALPHA = 0.05
WIDTH = 2 * 1.96  # standard errors from the lower to the upper end of a range
WORDS = {"changed": "Changed", "new": "New", "gone": "Gone", "same": "The same within chance"}
_MONTHS = ("period", "period average")  # they compare two months of one table, and are other months each time
_SHAPES = ("many labels", "long tail")
_OWN_LIMIT = 1.2
FEW = 50  # persons, or rows; with fewer, false changes are common
_WEAK = "too weak to be listed"
_FEWER = "Findings about {target} are left out, because other rows are locked as test rows now."
_NOT_LOOKED = (
    "{table} may show locked test rows, so its overview did not look for findings. Nothing was compared. "
    "Answer the question of the overview first."
)


def _pair(link: dict) -> tuple:
    return (*sorted(link["columns"]), link.get("target"))


def _not_looked(kept: dict) -> bool:
    """An overview that only asks whether the table shows locked test rows. Its empty list does not mean "all gone"."""
    return any(q["kind"] == "unsure" for q in kept["questions"])


def _links(kept: dict) -> dict[tuple, dict]:
    """Every link that the overview kept, also those that were not strong enough for a finding."""
    found = {_pair(link): link for link in [*kept.get("links", []), *kept.get("with", [])]}
    return found | {_pair(f): f for f in kept["findings"] if f["kind"] == "link"}


def earlier(store: Store, table: str, understand: str | None = None, where: str | None = None) -> list[dict]:
    """The overviews of the table from before its last change that could be compared with, the latest first."""
    understand = overview._asked(store, table, understand)
    where, now_ = overview._only_where(store, table, where), tables.fingerprint(store, table)
    latest: dict[str, tuple[tuple, dict]] = {}
    for file in samples.folder(store).glob(f"{table}-*.json"):
        kept = read_json(file)
        if (kept["table"], kept["understand"], kept.get("where")) != (table, understand, where):
            continue
        if kept.get("rules") != overview.RULES:
            continue  # other rules find other things in the same rows
        if _not_looked(kept):
            continue
        when = (kept["made"], file.stat().st_mtime_ns)  # `made` counts seconds, and two can come within one
        if kept["made_of"] != now_ and (kept["made_of"] not in latest or when > latest[kept["made_of"]][0]):
            latest[kept["made_of"]] = (when, kept)
    return [kept for _, kept in sorted(latest.values(), key=lambda one: one[0], reverse=True)]


def _about(kept: dict) -> dict:
    return {"made": kept["made"], "made_of": kept["made_of"], "rows": kept["scope"]["total"]}


def _strength(link: dict) -> str:
    if "listed" in link:
        return _WEAK
    return f"{abs(link['strength']):.2f} (likely {link['low']:.2f} to {link['high']:.2f})"


def _known(link: dict) -> float | None:
    return None if "listed" in link else link["strength"]


def _chance(was: dict, now_: dict) -> float:
    """The chance (p-value) of two strengths this far apart when nothing changed. Rows that are in both files make this
    too careful, never too bold."""
    error = math.hypot(was["high"] - was["low"], now_["high"] - now_["low"]) / WIDTH
    apart = abs(now_["strength"] - was["strength"])
    if apart < 0.005:
        return 1.0  # both read the same, however sure the rows are
    return float(2 * scipy.stats.norm.sf(apart / error)) if error else float(apart == 0)


def _too_weak(link: dict, rows: int) -> dict:
    """The strongest that a link may have been which was looked at and not listed: its range began below the limit."""
    half = (link["high"] - link["low"]) / 2 * math.sqrt(link["rows"] / max(rows, 1))
    return {"strength": LIMIT + half, "low": LIMIT, "high": LIMIT + 2 * half, "listed": False}


def _fact(kept: dict, column: str) -> dict | None:
    return next((c for c in kept["columns"] if c["name"] == column), None)


def _counted(kept: dict, kind: str, columns: list[str], finding: dict | None) -> tuple[int, int] | None:
    """The rows that a finding is about, and out of how many. Without the finding the facts of the column may tell."""
    total = kept["scope"]["total"]
    if kind != "rare" and finding:
        return (finding["rows"], total) if "rows" in finding else None
    if kind == "repeated rows":
        return 0, total  # one is enough for a finding
    if not columns or not (fact := _fact(kept, columns[0])):
        return None
    if kind == "rare":
        if finding:
            return round((1 - finding["weight"]) * fact["count"]), fact["count"]
        return (min(t["count"] for t in fact["top"]), fact["count"]) if fact.get("top") else None
    if kind == "blanks":
        return fact["missing"], total
    return (0, total) if kind == "far values" and fact["kind"] == "number" else None


def _alike(before: dict, after: dict, kind: str, column: str | None) -> tuple[float, float, float]:
    """How many rows of a person count as one, before and now, and the degrees of freedom. A side without a measure, such
    as one without a blank, takes that of the other, and at last all rows of a person count as one."""
    sides = [k.get("alike") or {} for k in (before, after)]
    if not any(sides):
        return 1.0, 1.0, math.inf
    own = [k.get("each", {}).get(f"{kind} {column}") for k in sides]
    most = [k.get("rows") for k in sides]
    known = own if any(own) else most
    a, b = (one or other for one, other in (known, known[::-1]))
    persons = [k["persons"] for k in sides if k]
    return a, b, sum(persons) * 2 / len(persons) - 2


def _chance_of_counts(
    was: tuple[int, int],
    now_: tuple[int, int],
    kind: str,
    alike: tuple[float, float, float] = (1, 1, math.inf),
) -> float:
    """The chance (p-value) of two shares this far apart when nothing changed, with the correction for small counts.
    Rows of one person are alike, so there are fewer of them to count on than there seem to be."""
    (a, m), (b, n) = was, now_
    a, m, b, n = a / alike[0], m / alike[0], b / alike[1], n / alike[1]
    share = (a + b) / (m + n)
    if not 0 < share < 1:
        return 1.0
    apart = max(abs(a / m - b / n) - (1 / m + 1 / n) / 2, 0)
    # The limit of a far value comes from the rows themselves, so its count moves more than a plain one.
    wider = _OWN_LIMIT if kind == "far values" else 1.0
    error = wider * math.sqrt(share * (1 - share) * (1 / m + 1 / n))
    return float(2 * scipy.stats.t.sf(apart / error, alike[2]))


def _chance_of_clues(was: dict | None, now_: dict | None, before: int, after: int) -> float:
    """The same for what blanks go with. One that was not strong enough for a sentence can have been so weak at most."""
    a, b = (f and f.get("link") for f in (was, now_))
    if not a and not b:
        return 1.0
    a = a and {**a, "rows": before}
    b = b and {**b, "rows": after}
    return _chance(a or _too_weak(b, before), b or _too_weak(a, after))


def _lasting(kept: dict, kind: str, column: str) -> bool:
    """Whether a column is at least halfway to a finding about its shape, which no test is made for."""
    fact = _fact(kept, column) or {}
    if kind == "many labels":
        return (fact.get("unique") or 0) > overview.MANY_LABELS / 2
    return abs(fact.get("skew") or 0) > overview.LONG_TAIL / 2


def _changed(chances: dict[str, float]) -> set[str]:
    """Which of them differ by more than chance, by the method of Holm: one false alarm in twenty overviews."""
    found: set[str] = set()
    for i, (key, p) in enumerate(sorted(chances.items(), key=lambda one: one[1])):
        if p > ALPHA / (len(chances) - i):
            break
        found.add(key)
    return found


def since(
    store: Store,
    table: str,
    understand: str | None = None,
    where: str | None = None,
    against: str | None = None,
    *,
    progress: Progress = silent,
) -> dict | None:
    """The findings of a table beside those from before its rows changed. `against` is the `made_of` of an earlier
    overview; without it the last one is taken. None when there is none from before."""
    choice = earlier(store, table, understand, where)
    if not choice:
        if against:
            raise PipelineError(f"There is no overview of {table} from before.", "not_found")
        return None
    before = choice[0] if against is None else next((k for k in choice if k["made_of"] == against), None)
    if before is None:
        raise PipelineError("That overview is no longer there. Compare with the last one.", "not_found")
    overview.overview(store, table, understand, where, progress=progress)  # made now, unless it is there
    place = overview._place(
        store, table, overview._asked(store, table, understand), overview._only_where(store, table, where)
    )
    after = read_json(place)
    if "alike" not in after:  # kept by a version that did not measure it, and its rows are still here
        with tables.only_rows(table, overview._only_where(store, table, where)):
            rows = tables.scoped_scan(store, table)[0]
            after["alike"] = overview.alike_within(rows, after["looked"]["person"], after["columns"])
        write_json(place, after)
    return _compared(store, before, after) | {"choice": [_about(k) for k in choice]}


def _same_blanks(was: dict[str, dict], now_: dict[str, dict]) -> dict[str, dict]:
    """Columns that are blank together are one finding, and next month a column more or less may be among them. The
    finding stays the same one when most of the columns do."""
    free = {k: f for k, f in now_.items() if k not in was and f["kind"] == "blanks"}
    out = {}
    for key, f in was.items():
        if key not in now_ and f["kind"] == "blanks":
            alike = {k: _overlap(f, g) for k, g in free.items()}
            best = max(alike, key=alike.get, default=None)
            if best and alike[best] > 0.5:
                del free[best]
                key = best
        out[key] = f
    return out


def _overlap(one: dict, other: dict) -> float:
    a, b = set(one["columns"]), set(other["columns"])
    return len(a & b) / len(a | b)


def _compared(store: Store, before: dict, after: dict) -> dict:
    table, notes = after["table"], []
    if _not_looked(after):
        return {
            "table": table,
            "understand": after["understand"],
            "where": after.get("where"),
            "before": _about(before),
            "after": _about(after),
            "since": [],
            "counts": dict.fromkeys(WORDS, 0),
            "columns_new": [],
            "columns_gone": [],
            "words": _NOT_LOOKED.format(table=table),
            "notes": [],
        }
    here = {c["name"] for c in after["columns"]}
    there = {c["name"] for c in before["columns"]}
    was = {f["id"]: f for f in before["findings"]}
    now_ = {f["id"]: f for f in after["findings"]}
    was = _same_blanks(was, now_)
    aside = store.table_entry(table).get("aside", {})
    hidden: set[str] = set()
    if before["split"] != after["split"]:
        hidden = {t for t in (before["target"], after["target"]) if t}
        if hidden:
            notes.append(_FEWER.format(target=" and ".join(sorted(hidden))))
    old_links, new_links = _links(before), _links(after)

    lines, chances, pairs, counts_ = [], {}, {}, {}
    for key in dict.fromkeys([*now_, *was]):
        new, old = now_.get(key), was.get(key)
        one = new or old
        if one["kind"] in _MONTHS:
            continue
        if hidden & {*one["columns"], one.get("target")} or (
            new and overview._still_aside(aside.get(key), new, after["made_of"])
        ):
            continue
        if not new and key in aside:
            continue
        line = {
            "id": key,
            "kind": one["kind"],
            "columns": one["columns"],
            "now": new and new["sentence"],
            "was": old and old["sentence"],
            "chart": new and new.get("chart"),
            "why": None,
        }
        if one["kind"] == "link":
            a, b = old or old_links.get(_pair(one)), new or new_links.get(_pair(one))
            if set(one["columns"]) <= here & there:
                a = a or (
                    _too_weak(b, before["scope"]["total"]) if len(old_links) < overview.KEPT_LINKS else None
                )
                b = b or (
                    _too_weak(a, after["scope"]["total"])
                    if a and len(new_links) < overview.KEPT_LINKS
                    else None
                )
            if a and b:  # both are known, also where one side was too weak for a finding
                chances[key], pairs[key] = _chance(a, b), (a, b)
        else:
            a, b = (
                _counted(before, one["kind"], one["columns"], old),
                _counted(after, one["kind"], one["columns"], new),
            )
            if a and b:
                alike = _alike(before, after, one["kind"], next(iter(one["columns"]), None))
                chances[key], counts_[key] = _chance_of_counts(a, b, one["kind"], alike), (a, b)
                if one["kind"] == "blanks":  # two looks at one finding, so either must be twice as sure
                    clue = _chance_of_clues(old, new, a[1], b[1])
                    chances[key] = min(1.0, 2 * min(chances[key], clue))
        lines.append(line)
    real = _changed(chances)

    for line in lines:
        key, missing = (
            line["id"],
            [c for c in line["columns"] if c not in (here if line["was"] and not line["now"] else there)],
        )
        if key in counts_:
            (a, m), (b, n) = counts_[key]
            unlisted = "changed" if line["now"] and line["was"] else "new" if line["now"] else "gone"
            line["status"] = unlisted if key in real else "same"
            line["why"] = f"{b:,} of {n:,} rows, before {a:,} of {m:,}."
        elif key in pairs:
            a, b = pairs[key]
            unlisted = "new" if "listed" in a else "gone" if "listed" in b else "changed"
            line["status"] = unlisted if key in real else "same"
            line["strength"] = {"was": _known(a), "now": _known(b), "p": chances[key]}
            line["why"] = f"Strength {_strength(b)}, was {_strength(a)}."
        elif line["kind"] in _SHAPES and all(
            _lasting(k, line["kind"], line["columns"][0]) for k in (before, after)
        ):
            line["status"] = "same"
        elif line["now"] and line["was"]:
            line["status"] = "same" if line["now"] == line["was"] else "changed"
        elif line["now"]:
            line["status"] = "new"
            line["why"] = f"The column {missing[0]} is new." if missing else None
        else:
            line["status"] = "gone"
            line["why"] = f"The column {missing[0]} is no longer there." if missing else None
    if any(
        line["kind"] != "link" and line["id"] not in counts_ and line["status"] == "changed" for line in lines
    ):
        notes.append("Some findings are compared by their words, without a test.")
    persons = [k["alike"]["persons"] for k in (before, after) if k.get("alike")]
    if min([*persons, before["scope"]["total"], after["scope"]["total"]]) < FEW:
        what = "persons" if persons else "rows"
        notes.append(f"Fewer than {FEW} {what} are behind an overview, so what changed is uncertain.")
    order = [*WORDS]
    lines.sort(key=lambda line: order.index(line["status"]))
    counts = {s: sum(line["status"] == s for line in lines) for s in order}
    return {
        "table": table,
        "understand": after["understand"],
        "where": after.get("where"),
        "before": _about(before),
        "after": _about(after),
        "since": lines,
        "counts": counts,
        "columns_new": sorted(here - there),
        "columns_gone": sorted(there - here),
        "words": in_words(table, before, after, counts),
        "notes": notes,
    }


def in_words(table: str, before: dict, after: dict, counts: dict[str, int]) -> str:
    """One sentence for the head of the list."""
    rows = f"{table} has {after['scope']['total']:,} rows, {before['scope']['total']:,} at the last overview."
    if not any(counts.values()):
        return f"{rows} Nothing stands out, then or now."
    said = [
        f"{counts[k]} {w}" for k, w in (("changed", "changed"), ("new", "new"), ("gone", "gone")) if counts[k]
    ]
    same = f"{counts['same']} the same within chance" if counts["same"] else ""
    return f"{rows} Findings: {', '.join([*said, *([same] if same else [])])}."
