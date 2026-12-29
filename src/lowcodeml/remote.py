"""Tables of databases: looking round, and copies into the project. The work itself is done by `source_helper.py`.

Everything else in the app works on the copies. A copy is a table like any other, made through `data.add_table`.
"""

from __future__ import annotations

import atexit
import contextlib
import json
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Literal

import polars as pl

from . import by_place, connections, new_rows, passwords
from . import data as tables
from . import store_files as files
from .folds import kill_tree
from .portable import PipelineError
from .project import Progress, Store, silent, size_words
from .sources import KINDS, OPS, UNITS, Rule, in_words, is_value, looks_personal, meant, period

IDLE = 300  # seconds without work after which the helper of a connection ends
PREVIEW, ESTIMATE, COPY = 8, 60, 1800  # seconds
ASK_ROWS, ASK_BYTES = 10_000_000, 2_000_000_000  # above this, the user says yes first
PREVIEW_ROWS = 200


# ---- one helper process per connection


class _Helper:
    def __init__(self, connection: dict, password: str):
        self.name, self.mark = connection["name"], _mark(connection, password)
        self.lock = threading.Lock()  # one request at a time
        self.writing = threading.Lock()  # a stop is written while a request waits
        self.used = time.monotonic()
        self.number = 0
        self.stopping = False
        self.stops = 0  # how often somebody pressed stop
        self.folder = tempfile.mkdtemp(prefix="ithax-ml-")
        environment = {k: v for k, v in passwords.clean_environment().items() if not k.startswith("PG")}
        self.process = subprocess.Popen(
            [sys.executable, "-P", "-m", "lowcodeml.source_helper"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=environment,
            text=True,
            encoding="utf-8",
            cwd=self.folder,
        )
        self.answers: queue.Queue = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()
        self._write({"connection": connection, "password": password, "folder": self.folder})

    def _read(self) -> None:
        for line in self.process.stdout:
            with contextlib.suppress(ValueError):
                self.answers.put(json.loads(line))
        self.answers.put({"error": "helper", "text": "", "id": None})

    def _write(self, value: dict) -> None:
        try:
            with self.writing:
                self.process.stdin.write(json.dumps(value) + "\n")
                self.process.stdin.flush()
        except (OSError, ValueError):
            raise connections.problem(self.name, "helper") from None

    def ask(
        self,
        do: str,
        wait: float,
        told: Callable[[dict], None] | None = None,
        stops: int | None = None,
        **params: Any,
    ) -> dict:
        """Send one request and wait. A helper that doesn't answer in time is ended. `stops` is the count from when the work
        began that this request is a part of: a stop between two of its requests ends it, too."""
        with self.lock:
            self.number += 1
            self.stopping, mine = False, self.number
            self._write({"id": mine, "do": do, "with": params})
            if stops not in (None, self.stops):
                self.stop()
            until = (
                time.monotonic() + wait + 25
            )  # the server's own limit comes first; connecting may take a while
            try:
                while True:
                    try:
                        answer = self.answers.get(timeout=max(0.1, until - time.monotonic()))
                    except queue.Empty:
                        self.close()
                        raise connections.problem(self.name, "slow") from None
                    if answer.get("id") not in (mine, None):
                        continue
                    if "done" in answer:
                        if self.stopping:  # it was done a moment before, but nothing else should follow
                            raise connections.problem(self.name, "stopped")
                        return answer["done"]
                    if "error" in answer:
                        raise self._problem(answer)
                    if told:
                        told(answer)
            finally:
                self.used = time.monotonic()

    def _problem(self, answer: dict) -> PipelineError:
        code = "stopped" if self.stopping else answer["error"]
        if code == "refused_here":
            return PipelineError(answer["text"], answer["code"])
        if code in ("helper", "memory"):
            self.close()
        return connections.problem(self.name, code, answer.get("text", ""))

    def stop(self) -> None:
        """Stop what is running, on the server too."""
        self.stops += 1
        if self.lock.locked():
            self.stopping = True
            with contextlib.suppress(PipelineError):
                self._write({"id": self.number, "do": "stop"})

    def drop(self) -> None:
        """End it at once, also while it still connects. Only for a test, which leaves nothing running there."""
        self.stopping = True
        kill_tree(self.process.pid)

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self.process.stdin.close()  # it ends by itself, and first what runs on the server
        try:
            self.process.wait(3)
        except subprocess.TimeoutExpired:
            kill_tree(self.process.pid)
            self.process.wait()
        shutil.rmtree(self.folder, ignore_errors=True)


_helpers: dict[str, _Helper] = {}
_HELPERS = threading.Lock()
_sweeping = False


def _mark(connection: dict, password: str) -> int:
    """Differs when the connection or its password changed. Only in memory."""
    return hash(json.dumps([connection, password], sort_keys=True))


def _helper(connection: dict) -> _Helper:
    global _sweeping
    password, _, _ = passwords.find(connection)
    with _HELPERS:
        held = _helpers.get(connection["name"])
        if held and held.mark == _mark(connection, password) and held.process.poll() is None:
            return held
        if held:
            held.stop()
            threading.Thread(target=held.close, daemon=True).start()
        made = _helpers[connection["name"]] = _Helper(connection, password)
        if not _sweeping:
            _sweeping = True
            threading.Thread(target=_sweep, daemon=True).start()
        return made


def _sweep() -> None:
    while True:
        time.sleep(15)
        with _HELPERS:
            old = [n for n, h in _helpers.items() if not h.lock.locked() and time.monotonic() - h.used > IDLE]
            gone = [_helpers.pop(n) for n in old]
        for helper in gone:
            helper.close()


def close_all() -> None:
    with _HELPERS:
        gone = list(_helpers.values())
        _helpers.clear()
    for helper in gone:
        helper.close()


atexit.register(close_all)


def stop(name: str) -> dict:
    """Stop what is being asked of a connection right now."""
    if helper := _helpers.get(name):
        helper.stop()
    if helper := _helpers.get(f"test {name}"):
        helper.drop()
    return {"stopped": name}


# ---- looking round


def test(connection: dict | str, password: str | None = None) -> dict:
    """Connect and say what was found. Writes nothing, there or here."""
    kept = isinstance(connection, str)
    connection = connections.get(connection) if kept else connections.checked(connection)
    if password is None:
        password = passwords.find(connection, note=kept)[0]
    helper = _Helper(connection, password)  # one of its own, because this connection may not be saved
    with _HELPERS:
        key = f"test {connection['name']}"
        older, _helpers[key] = _helpers.get(key), helper
    if older:
        older.drop()
    try:
        return connections.tested(connection["name"], helper.ask("about", 30))
    finally:
        with _HELPERS:
            if _helpers.get(key) is helper:
                del _helpers[key]
        helper.close()


def list_tables(name: str) -> dict:
    connection = connections.get(name)
    found = _helper(connection).ask("tables", 30)["tables"]
    return {"connection": name, "kind": connection["kind"], "tables": found}


def list_columns(name: str, table: str) -> dict:
    """The columns of a table on the server. Those that look personal by their name start without a tick."""
    return {k: v for k, v in _listed(name, split_name(name, table)).items() if k != "places"}


def _listed(name: str, place: dict) -> dict:
    """The same, with what the table is recognised by."""
    found = _helper(connections.get(name)).ask("columns", 30, table=place)
    for column in found["columns"]:
        column["personal"] = looks_personal(column["name"])
        column["usable"] = bool(column["target"])
    # A name that is a value is told by its place, also in what is said about the copy.
    by_place.note([c["name"] if is_value(c["name"]) else "" for c in found["columns"]])
    known = {k: found.pop(k, None) for k in ("whose", "behind", "parts", "place")}
    known_as = connections.places(connections.get(name), place, known)
    return {"connection": name, "table": place, **found, "places": known_as}


def by_name(name: str, table: str | dict, asked: list) -> list:
    """What an assistant says about columns, with their names where it says "column 3": lists of columns, conditions, a
    period. The place counts all columns of the table on the server."""
    if "column " not in json.dumps(asked, default=str):
        return asked
    names = [c["name"] for c in list_columns(name, table)["columns"]]

    def meant(one: Any) -> Any:
        if isinstance(one, dict) and "column" in one:
            return {**one, "column": by_place.meant([one["column"]], names)[0]}
        if isinstance(one, list) and one and isinstance(one[0], dict):
            return [meant(rule) for rule in one]
        return by_place.meant(one, names)

    return [meant(one) for one in asked]


def split_name(name: str, table: str | dict, version: int | None = None) -> dict:
    """`public.orders` as {"schema", "name"}. A name with a dot in it is looked up in the list of tables."""
    if version is not None:
        return _at_version(name, split_name(name, table), version)
    if isinstance(table, dict):
        out = {"schema": str(table["schema"]), "name": str(table["name"])}
        return _at_version(name, out, table.get("version"))
    schema, dot, rest = table.partition(".")
    if dot and "." not in rest:
        return {"schema": schema, "name": rest}
    found = [t for t in list_tables(name)["tables"] if table in (t["name"], f"{t['schema']}.{t['name']}")]
    if len(found) == 1:
        return {"schema": found[0]["schema"], "name": found[0]["name"]}
    if found:
        raise PipelineError(f"{name} has more than one table {table}. Write {found[0]['schema']}.{table}.")
    raise connections.problem(name, "no_table")


def _at_version(name: str, place: dict, version: Any) -> dict:
    """The table as it was at one version. Only some kinds of source know their older versions."""
    if version is None or version == "":
        return place
    if not KINDS[connections.get(name)["kind"]].get("versions"):
        raise PipelineError(f"{name} keeps no older versions of its tables.", "usage")
    try:
        number = int(version)
        if number < 0:
            raise ValueError
    except (TypeError, ValueError):
        raise PipelineError("A version is a number, such as 12.", "usage") from None
    return {**place, "version": number}


def _need_period(name: str, table: dict, where: list[dict]) -> None:
    """InfluxDB doesn't say how much there is, and stops when it is too much. So a range of time comes first."""
    if not KINDS[connections.get(name)["kind"]].get("period"):
        return
    found = _helper(connections.get(name)).ask("columns", 30, table=table)["columns"]
    times = [c["name"] for c in found if c["target"] == "moment"]
    if not any(w["column"] in times and w["op"] in (">", ">=", "=", "in") for w in where):
        raise PipelineError(
            f"Choose a period by {times[0] if times else 'time'} first, such as the last 30 days. {name} does not say how "
            "much there is before it reads it.",
            "period",
        )


def _where(name: str, table: dict, where: list[dict] | None, since: dict | None, today: date) -> list[dict]:
    """The conditions with the period worked out, so that all steps of one copy mean the same days."""
    out = list(where or [])
    if since:
        found = _helper(connections.get(name)).ask("columns", 30, table=table)["columns"]
        column = next((c for c in found if c["name"] == since.get("column")), None)
        if column is None:
            raise PipelineError(
                f"There is no column '{since.get('column')}' to choose a period by.", "column_missing"
            )
        out += period(Rule(column["name"], column["type"], column["target"], ""), since, today)
    return out


def _today() -> date:
    return datetime.now(UTC).date()


def estimate(
    name: str,
    table: str | dict,
    columns: list[str] | None = None,
    where: list[dict] | None = None,
    since: dict | None = None,
) -> dict:
    """About how many rows would be copied, from the server's own notes. No row is read or counted."""
    place = split_name(name, table)
    asked = _where(name, place, where, since, _today())
    _need_period(name, place, asked)
    found = _helper(connections.get(name)).ask(
        "estimate", ESTIMATE, table=place, columns=columns, where=asked
    )
    rows, size = found["rows"], found["bytes"]
    large = rows is None or rows > ASK_ROWS or (size or 0) > ASK_BYTES
    if rows is None:
        says = "How many rows will be copied is not known."
    else:
        says = f"About {_about(rows)} rows will be copied" + (
            f", {size_words(size)}." if size and size > 5e7 else "."
        )
        if not found["exact"]:
            says = f"Up to {_about(rows)} rows will be read. Not all conditions can be checked by {name}, so fewer may stay."
    return {**found, "large": large, "says": says, "from": place}


def _about(rows: int) -> str:
    """Two digits are honest enough for an estimate."""
    if rows < 100:
        return f"{rows}"
    if rows >= 1_000_000:
        return f"{rows / 1e6:.2g} million" if rows < 100e6 else f"{rows / 1e6:,.0f} million"
    digits = 10 ** (len(str(rows)) - 2)
    return f"{round(rows / digits) * digits:,}"


def preview(
    name: str,
    table: str | dict,
    columns: list[str] | None = None,
    where: list[dict] | None = None,
    since: dict | None = None,
    limit: int = PREVIEW_ROWS,
) -> dict:
    """The first rows that the server sends. On a view this can be heavy, so it is only done when somebody asks."""
    place = split_name(name, table)
    asked = _where(name, place, where, since, _today())
    with tempfile.TemporaryDirectory(prefix="ithax-ml-", ignore_cleanup_errors=True) as folder:
        to = Path(folder) / "rows.parquet"
        done = _helper(connections.get(name)).ask(
            "fetch",
            PREVIEW,
            table=place,
            to=str(to),
            columns=columns,
            where=asked,
            limit=min(max(limit, 1), 1000),
            seconds=PREVIEW,
        )
        df = pl.read_parquet(to, glob=False, memory_map=False)
    return {
        "columns": df.columns,
        "rows": tables.json_rows(df),
        "types": done["types"],
        "notes": done["notes"],
    }


# ---- copies


def copy_table(
    store: Store,
    connection: str,
    table: str | dict,
    name: str | None = None,
    *,
    columns: list[str] | Literal["all"] | None = None,
    where: list[dict] | None = None,
    since: dict | None = None,
    large: bool = False,
    version: int | None = None,
    like: str | None = None,
    accept_blanks: bool | list[str] = False,
    own_types: bool | list[str] = False,
    consent: bool = True,
    only: list[str] | None = None,
    changed_only: dict | None = None,
    progress: Progress = silent,
) -> dict:
    """Copy a table of a database into the project: the ticked columns, the wanted rows, from one moment.

    `where` is a list of conditions such as {"column": "amount", "op": ">", "value": 0}, and `since` a period such as
    {"column": "day", "last": 24, "unit": "months"}. Without `columns`, those whose names suggest a person (e-mail,
    address, date of birth) are left out; "all" takes them, too. More than 10 million rows or 2 GB are a question (`large`).
    `version` is an older state of a Delta Lake table. Without it, each copy takes the newest.

    `consent` says that the user chose this table for this project just now. Without it, the project needs a yes from
    before, see `connections.require`. `only` copies fewer columns than the recipe asks for, such as "all" of an earlier day.

    `changed_only` copies no more than what changed since the copy that the project has: {"changed": the column with the
    time of change, "id": columns that name a row, "back": days, "until": how far that copy reaches}. Without "until",
    everything is copied. What comes back then says under "remote" how far the new copy reaches.
    """
    place = split_name(connection, table, version)
    full = f"{place['schema']}.{place['name']}"
    if consent:
        connections.allow(store, connection, [full])
    connections.require(store, connection, [full])
    server = connections.get(connection)
    helper = _helper(server)
    stops = helper.stops
    left_out: list[str] = []
    listed = _listed(connection, place)
    listed_, known_as = listed["columns"], listed["places"]
    offered = [c["name"] for c in listed_]
    if columns is None:
        found = [c for c in listed_ if c["usable"]]
        left_out = [c["name"] for c in found if c["personal"]]
        columns = [c["name"] for c in found if not c["personal"]]
    elif columns == "all":
        columns = None
    asked = _where(connection, place, where, since, _today())
    _need_period(connection, place, asked)
    progress(f"Asking {connection} how much there is")
    if not large:
        about = estimate(connection, place, columns, asked)
        if about["rows"] is not None and about["large"]:
            raise PipelineError(
                f"{about['says']} This can take long and needs much space. Copy all the same, or choose fewer rows?",
                "large",
                [{"rows": about["rows"], "bytes": about["bytes"] or 0}],
            )
        expected = about["bytes"] or 0
    else:
        about = {"rows": None}
        try:
            about = estimate(connection, place, columns, asked)
        except PipelineError as error:  # a copy can go on without an estimate, but not after a stop
            if error.code == "stopped":
                raise
        expected = about.get("bytes") or 0
    (store.path / ".tmp").mkdir(exist_ok=True)
    free = shutil.disk_usage(store.path).free
    if free < 2 * expected + 2e8:
        raise PipelineError(
            f"The copy needs about {size_words(int(2 * expected + 2e8))} of free space on this disk, and there are "
            f"{size_words(free)}. Free some space, or choose fewer rows.",
            "disk",
        )

    def told(news: dict) -> None:
        if "arrived" in news:
            progress(f"Copying {full} from {connection}: {size_words(news['arrived'])}")
        elif "stage" in news:
            progress(news["stage"])

    way, old, facts = changed_only or {}, None, {}
    if name and name in store.manifest()["tables"]:
        with contextlib.suppress(PipelineError):  # the rows may have been deleted to free space
            old = tables.source_file(store, store.table_entry(name)["snapshot"])

    def fetch(work: Path) -> tuple[Path, dict]:
        to, begun = work / "source.parquet", time.monotonic()
        asking = {
            "table": place,
            "to": str(to),
            "columns": only or columns,
            "where": asked,
            "seconds": COPY,
            "most": None if large else ASK_BYTES,
            "ids": way.get("id") or [],
            "stops": stops,
        }
        done: dict = {"full": None}
        if way.get("until") and old:
            since_ = new_rows.after(way["until"], way["back"])
            done = helper.ask(
                "refresh", COPY, told, **asking, old=str(old), changed=way["changed"], after=since_
            )
        partly = "full" not in done
        if not partly:
            facts["why"] = done["full"]
            done = helper.ask("fetch", COPY, told, **asking, old=str(old) if old else None, clock=bool(way))
        facts.update(way="changed" if partly else "all", read=done.get("read", done["rows"]))
        facts.update(done.get("counts") or {}, seconds=round(time.monotonic() - begun, 1))
        if not done["rows"]:
            raise PipelineError(f"{connection} has no rows like this in {full}.", "empty")
        if way:
            facts["until"] = new_rows.until(to, way["changed"], done["clock"])
            if facts["until"] is None:
                facts["why"] = f"{way['changed']} holds no dates or times"
        progress(f"Counting {done['rows']:,} rows")
        notes = done["notes"]
        if partly:  # what was said of the rows that stay is still true
            before = tables.table_meta(store, name)["source"]["remote"].get("notes", [])
            notes = list(dict.fromkeys([*before, *notes]))
        if left_out:
            many = "a column that looks" if len(left_out) == 1 else f"{len(left_out)} columns that look"
            notes = [*notes, f"Left out: {many} personal by name: {', '.join(left_out[:20])}."]
        kinds = meant(server["kind"], done["types"])
        # The import says what it made of these columns, and asks for a zone that nobody knows.
        told_there = {f"'{c}': the times are in UTC." for c in done["types"]}
        told_there |= {f"'{c}': the type {done['types'][c]} is written as text." for c in kinds}
        notes = [n for n in notes if n not in told_there]
        meta = tables.new_meta(f"{connection}: {full}", files.rows_sha256(to), to.stat().st_size, {}, notes)
        # A table can be called "sales.parquet". This says that the checksum is one of rows, not of a file somebody gave.
        meta["kinds"] = kinds
        meta["source"]["rows_sha256"] = meta["source"]["sha256"]
        meta["source"]["remote"] = {
            "connection": connection,
            "kind": server["kind"],
            "table": full,
            "query": done["query"],
            "where": in_words(asked),
            "started": datetime.fromtimestamp(done["started"], UTC).isoformat(timespec="seconds"),
            "version": done["version"],
            "types": done["types"],
            "key": done["key"],
            **({"named": done["named"]} if done["named"] else {}),
            **({"table_version": v} if (v := done.get("table_version")) is not None else {}),
            "offered": offered,
            "places": known_as,
            "notes": notes,
        }
        if partly:
            meta["source"]["remote"]["changed_since"] = since_
        return to, meta

    recipe = {
        "connection": connection,
        "table": place,
        "columns": columns,
        "where": where or None,
        "since": since,
    }
    made = tables.add_table(
        store,
        name or _free_name(place["name"]),
        fetch,
        like=like,
        options={"remote": {k: v for k, v in recipe.items() if v is not None}},
        accept_blanks=accept_blanks,
        own_types=own_types,
        as_text=True,
        progress=progress,
    )
    return made | {"remote": facts}


def update(
    store: Store, table: str, *, large: bool = False, progress: Progress = silent, **fits: Any
) -> dict:
    """Copy a table once more, as it was asked for the first time, with the rows that the database has now.

    Its fixes, types and uses stay. A period such as "the last 24 months" counts from today."""
    recipe = tables.table_meta(store, table)["options"].get("remote")
    if not recipe:
        raise PipelineError(f"'{table}' does not come from a database.")
    recipe = dict(recipe)
    return copy_table(
        store,
        recipe.pop("connection"),
        recipe.pop("table"),
        table,
        **{"columns": "all", **recipe},
        large=large,
        consent=False,
        progress=progress,
        **fits,
    )


def _free_name(name: str) -> str:
    kept = "".join(c if c.isascii() and (c.isalnum() or c in " _-") else "_" for c in name)[:64].lstrip(" _-")
    return kept or "table"


# ---- how the other doors ask


def named(text: str) -> tuple[str, str] | None:
    """`shop:public.orders` as connection and table, or None when this is not the name of a connection."""
    name, colon, table = text.partition(":")
    if not colon or not table or name not in connections.load() or Path(text).exists():
        return None
    return name, table


def about(store: Store) -> dict:
    """What the page needs to know before anything is connected."""
    return {
        "connections": connections.listed(),
        "kinds": KINDS,
        "ops": OPS,
        "units": UNITS,
        "encryption": connections.ENCRYPTION,
        "store": passwords.store_name(),
        "messages": {kind: connections.message(kind) for kind in KINDS},
    }


def folder_of(connection: dict | str) -> Path | None:
    """The folder that a page wants to read, when this is one that no connection names yet."""
    folder = connection.get("folder") if isinstance(connection, dict) else None
    if not folder or folder in {c.get("folder") for c in connections.load().values()}:
        return None
    return Path(str(folder)).expanduser()


def page_test(connection: dict | str, password: str | None = None) -> dict:
    return test(connection if isinstance(connection, str) else connections.from_page(connection), password)


def page_save(connection: dict, password: str | None = None, before: str | None = None) -> dict:
    return connections.save(connections.from_page(connection), password, before)


def forget(name: str) -> dict:
    """Remove a connection with its password, and end what is still open."""
    done = connections.remove(name)
    with _HELPERS:
        helper = _helpers.pop(name, None)
    if helper:
        helper.stop()
        threading.Thread(target=helper.close, daemon=True).start()
    return done
