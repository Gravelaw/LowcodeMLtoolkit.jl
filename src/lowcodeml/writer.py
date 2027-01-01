"""The report from Python: what is in it, and everything that can be done with it.

    r = p.report()
    r.heading("Who leaves")
    r.text("People who leave earn {2: estimate} less.")
    r.update()          # work results out again after the data changed
    r.take()            # and put them in the place of the old ones
    p.report("findings.html")

Results are called 1, 2, 3 in the order of the report, and headings and texts a, b, c.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import blocks, counted, editions, figures, holds, methods, renewal, report, several
from .report_page import usual_title

if TYPE_CHECKING:
    from .project import Store


# What is left of a result whose numbers may not be sent.
_OUTSIDE = ("id", "title", "changed", "about", "why_not", "updated", "made", "created")


def contents(
    store: Store,
    numbers: bool = False,
    careful: bool = False,
    closed: Callable[[dict], bool] | None = None,
) -> dict:
    """What is in the open report. With `numbers`, also the sentence of each result and its numbers that a text can take
    in. `careful`: without single rows and small groups, whatever was chosen for the file. `closed` says of a result whether
    it was made with a column that may not be told: then nothing of it is, not in the texts either."""
    words, shown = report.words(store), report.shown(store)
    if careful or closed:
        least = holds.settings_of(words)["smallest"]
        hide = {"rows": "hide", "groups": "hide"}
        results = []
        for f in blocks.results(shown):
            why = holds.why_not_sent(f, least) if careful else None
            if careful and counted.of_finding(store, f):
                why = "Not sent: nobody counted the people behind it."
            if closed and closed(f):
                why = "Not sent: it was made with a column that is closed to assistants."
            kept = {k: v for k, v in f.items() if k in _OUTSIDE}
            results.append({**kept, "text": why} if why else holds.without(f, hide, least) if careful else f)
        by_id = {f["id"]: f for f in results}
        shown = [by_id.get(e["id"]) or {**e, "plain": _reads(e, results)} for e in shown]
    results, all_of_them = [], []
    for ref, one in zip(report.refs(shown), shown, strict=True):
        if blocks.is_block(one):
            entry = {"ref": ref, "is": one["block"], "text": one["text"], "reads": one["plain"]}
            entry |= {"level": one["level"]} if "level" in one else {}
            for name in ("outdated", "by_assistant"):
                entry |= {name: True} if one.get(name) else {}
        else:
            about = {
                "number": int(ref),
                "title": one.get("title"),
                "changed": one["changed"],
                "about": one["about"],
            }
            for name in ("why_not", "update", "updated"):
                about |= {name: one[name]} if one.get(name) else {}
            results.append(about)
            entry = {"ref": ref, "is": "result", "title": one.get("title"), "changed": one["changed"]}
            entry |= {"sentence": one.get("text")} if numbers else {}
        if numbers and not blocks.is_block(one):
            entry["numbers"] = [{k: n[k] for k in ("name", "said")} for n in figures.of_result(one)]
        all_of_them.append(entry)
    return {
        "title": words.get("title") or usual_title(store),
        "summary": words.get("summary", ""),
        "results": results,
        "entries": all_of_them,
        "reports": several.reports(store),
    }


def _reads(block: dict, results: list[dict]) -> str:
    return blocks.plain(block["text"], blocks.fill(block, results))


class Report(dict):
    """What is in the report, as a dictionary, with ways to write in it, update it and copy it."""

    def __init__(self, store: Store, file: str | Path | None = None):
        super().__init__(contents(store), file=str(file) if file else None, holds=holds.holds(store))
        self.store = store

    def _again(self, done: Any = None) -> Any:
        super().update(contents(self.store), holds=holds.holds(self.store))
        return done

    # ---- writing

    def heading(self, text: str, level: int = 1, after: int | str | None = None) -> str:
        """Add a heading, of level 1 or 2, at the end or `after` an entry. Returns its letter."""
        return self._block("heading", text, after, level=level)

    def text(self, text: str, after: int | str | None = None) -> str:
        """Add a text, at the end or `after` an entry. It knows **bold**, lists and [links](https://…). A number of a
        result stands in braces, such as {2: p}, and follows its result. `numbers()` lists them."""
        return self._block("text", text, after)

    def _block(self, kind: str, text: str, after: int | str | None, **more: Any) -> str:
        at = None
        if after is not None:
            wanted = report.at_ref(self.store, after)["id"]
            at = [e["id"] for e in report.entries(self.store)].index(wanted) + 1
        done = report.write_block(self.store, kind, text, at=at, **more)
        items = report.entries(self.store)
        ref = dict(zip((e["id"] for e in items), report.refs(items), strict=True))[done["id"]]
        return self._again(ref)

    def rewrite(self, ref: str, text: str) -> None:
        """Put another text in the place of a heading or text."""
        entry = report.at_ref(self.store, ref)
        kind, level = entry.get("block", "text"), entry.get("level", 1)
        self._again(report.write_block(self.store, kind, text, key=entry["id"], level=level))

    def remove(self, ref: int | str) -> None:
        self._again(report.drop(self.store, report.at_ref(self.store, ref)["id"]))

    def numbers(self) -> dict[str, dict[str, str]]:
        """The numbers of each result that a text can take in, by its number."""
        found = contents(self.store, numbers=True)["entries"]
        return {e["ref"]: {n["name"]: n["said"] for n in e["numbers"]} for e in found if "numbers" in e}

    # ---- keeping it right

    def update(self, results: list[int] | None = None) -> dict:  # type: ignore[override]
        """Work out again the results whose table has changed, or these ones. The report stays as it is until you call
        `take()`. The answer says what is different, and which results have no update and why."""
        return self._again(renewal.prepare_all(self.store, results))

    def take(self, results: list[int] | None = None) -> list[dict]:
        """Put the new results in the place of the old ones, all of them or those of these numbers."""
        return self._again(renewal.settle(self.store, True, results))

    def keep_old(self, results: list[int] | None = None) -> list[dict]:
        """Throw the new results away."""
        return self._again(renewal.settle(self.store, False, results))

    # ---- sending it

    def methods(
        self,
        length: str | None = None,
        leave_out: list[str] | None = None,
        answers: dict[str, str] | None = None,
    ) -> dict:
        """How the results were made, in sentences from the records. `length` is "short" or "paper". What you choose
        is saved for the file, and `answers` fill what no record holds, by the `key` of the gap."""
        if length is not None or leave_out is not None or answers:
            methods.choose(self.store, length, leave_out, answers)
        return methods.methods(self.store)

    def editions(self) -> list[dict]:
        """The files that were saved, the newest first."""
        return editions.editions(self.store)

    def pack(self, folder: str | Path) -> dict:
        """A folder for a colleague with the same files: the report, the code of every result, the versions of all
        packages and the checksums of the files, without the data. One command works every number out again."""
        from .pack import pack

        return pack(self.store, folder)

    # ---- several reports

    def copy(self, title: str, results: bool = True) -> dict:
        """A copy in this project, which is then the open one. Results are shared, so an update shows in both."""
        return self._again(several.copy(self.store, title, results=results))

    def template(self, texts: str | list[str] | None = None) -> dict:
        """This report as the pattern for another project: title, headings, texts and questions, without a number or a
        row of this one. Give it to `from_template` there. A title or text that holds a number or a label of a table
        stays behind: `written` lists them all. `texts` takes "all", or the keys of those that go along."""
        return several.template(self.store, texts)

    def from_template(self, pattern: dict, tables: dict[str, str] | None = None) -> dict:
        """A new report from the pattern of another project. Every question is asked of the tables of this one.
        `tables` says which table takes the place of which, such as {"people": "customers"}."""
        return self._again(several.from_template(self.store, pattern, tables))

    def from_saved(self, name: str, tables: dict[str, str] | None = None) -> dict:
        """The same from a pattern that you keep for all projects, as name or name@version. Save the open report as one
        with `p.save_for_all("report", name)`."""
        return self._again(several.from_saved(self.store, name, tables))

    def open(self, name: str) -> list[dict]:
        """Work on another report of the project, by its title."""
        return self._again(several.open_report(self.store, name))

    def delete(self, name: str) -> list[dict]:
        """Remove a report. Results that no other report has go with it."""
        return self._again(several.delete(self.store, name))
