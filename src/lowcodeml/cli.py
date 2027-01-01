"""Command line. Results go to standard output, messages to standard error.

Exit codes: 0 done, 1 unexpected problem, 2 wrong usage, 3 the data does not fit, 4 a gate failed or the
version was taken out of use, 5 drift alert, 6 a model file is damaged or changed, 7 out of memory, 8 project busy (try again),
production changed meanwhile, or test rows in the way, 9 a file or a database could not be reached, or it refused.
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import difflib
import errno
import fnmatch
import getpass
import inspect
import io
import json
import os
import re
import signal
import sys
import tempfile
import threading
import time
import zipfile
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from typing import Any, NoReturn

import polars as pl

from . import (
    Project,
    __version__,
    alerts,
    answer_rules,
    card,
    kept,
    more_rows,
    notes,
    outcomes,
    overview_again,
    passwords,
    report,
    report_words,
    storage,
    summary,
    training,
    weak,
)
from . import portable as core
from .connections import ENCRYPTION
from .data import table_name
from .jobs import limited
from .portable import (
    ANSWERS,
    AUTO_PREP,
    CALIBRATE,
    MODELS,
    OUTPUTS,
    PATTERNS,
    SCALES,
    STRATEGIES,
    WIDTHS,
    PipelineError,
)
from .portable_forecast import COMBINE, EVERY, FORECASTERS
from .project import ROLES, TASKS, Store, fit_name, held, is_in_the_way, no_place, size_words
from .project import replace as replace_file
from .sources import KINDS
from .typed import command as command_line
from .typed import word
from .watched import UNITS
from .words import listed, plural

SYSTEMS = ("systemd", "task", "winsw")

REPLACE = "with --out: write over a file there that Ithax-ML did not write"
ASKED_ON = "the day of the question, for ids that were asked about on several days: a column, or one day such as 2025-01-31"
EXIT = {
    "usage": 2,
    "gate": 4,
    "withdrawn": 4,
    "integrity": 6,
    "code": 6,
    "memory": 7,
    "locked": 8,
    "stale": 8,
    "taken": 8,
    "changed": 8,
    "file_open": 8,
    "source": 9,
    "password_refused": 9,
    "password_needed": 9,
    "password_file": 9,
    "not_reached": 9,
    "being_written": 9,
    "disk": 9,
    "port": 9,
    "cannot_write": 9,
}


COSTS = {
    "missed": "two classes: it was yes, the model said no (default: 1)",
    "false_alarm": "two classes: it was no, the model said yes (default: 1)",
    "found": "two classes: a yes that was found; below 0 when it earns something (default: 0)",
    "cleared": "two classes: a no that was right (default: 0)",
    "too_low": "numbers and forecasts: each unit that the answer is too low (default: 1)",
    "too_high": "numbers and forecasts: each unit that the answer is too high (default: 1)",
}


def _say(stage: str, _share: float | None = None) -> None:
    print(stage, file=sys.stderr)


HOW_TO_ADD = "Add one with --add, such as: ithax-ml test groups TABLE NUMBER GROUP --add, or ithax-ml summary RUN --add"
TO_REPORT = "put the result in the report, too"


class _Asked:
    """A project that remembers the last question put to it, for `--add`: the report keeps what was asked, so that it can
    ask again when a table changes."""

    def __init__(self, project: Project):
        self._project, self.tool, self.given = project, "", {}

    def __getattr__(self, name: str) -> Any:
        method = getattr(self._project, name)
        if not callable(method):
            return method

        def ask(*args: Any, **more: Any) -> Any:
            bound = inspect.signature(method).bind(*args, **more).arguments
            given = {**bound, **bound.get("options", {})}
            given.pop("options", None)
            self.tool = "relate_columns" if name == "relate" else name
            self.given = {k: v for k, v in given.items() if v not in (None, "")}
            return method(*args, **more)

        return ask

    def keep(self, result: dict) -> None:
        from . import report

        if self.tool == "importance":
            found = report.finding_of(self._project.store, self.tool, {"run": str(self.given["run"])})
        else:
            found = report.finding_from(self.tool, self.given, result)
        _kept_in_report(report.keep_finding(self._project.store, None, found, name=(self.tool, self.given)))


def _reported(project: Any, result: dict) -> dict:
    if isinstance(project, _Asked):
        project.keep(result)
    return result


def _kept_in_report(kept: dict) -> None:
    said = "It is in the report already." if kept["again"] else "Added to the report."
    print(f"{said} See it with: ithax-ml report", file=sys.stderr)


class Told(dict):
    """What a command did: a sentence for people, and with `--json` the facts beside it."""

    def __init__(self, text: str, facts: dict | None = None):
        super().__init__({"said": text, **(facts or {})})
        self.text = text


def _file_text(file: str | Path, encoding: str = "utf-8") -> str:
    """The text of a file that somebody named on the command line."""
    try:
        return Path(file).read_text(encoding=encoding)
    except OSError as error:
        raise PipelineError(f"Cannot read {file}: {error.strerror}.", "not_found") from error
    except UnicodeDecodeError as error:
        raise PipelineError(f"{file} is not a text file in UTF-8.") from error


def _file_json(file: str | Path, of: str = "") -> Any:
    """What a JSON file holds. `of` names the things of which it has to be a list, such as steps."""
    text = _file_text(file)
    try:
        found = json.loads(text)
    except ValueError as error:
        raise PipelineError(f"{file} is not JSON: {error}.") from error
    if of and not (isinstance(found, list) and all(isinstance(one, dict) for one in found)):
        raise PipelineError(f"{file} does not hold a list of {of}.")
    return found


def _value(text: str) -> Any:
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


def _search(args: argparse.Namespace) -> dict | None:
    """What `train` was asked to search, or None when it is about one setting or a grid."""
    space = {}
    for name, text in args.range:
        low, dots, high = text.partition("..")
        space[name] = (
            {"from": _value(low), "to": _value(high)} if dots else [_value(v) for v in text.split(",")]
        )
    wanted = {
        "trials": args.trials,
        "minutes": args.minutes,
        "trial_seconds": args.trial_seconds,
        "no_better": args.no_better,
        "start_from": args.start_from,
        "models": args.models,
        "together": args.together,
        "prefer": args.prefer,
    }
    wanted |= {"space": space or None, "stack": args.stack or None}
    wanted = {k: v for k, v in wanted.items() if v is not None}
    if getattr(args, "search_from", None):
        wanted["saved"] = args.search_from
    return wanted if wanted or args.search or args.model == "auto" else None


def _prep(args: argparse.Namespace) -> dict | None:
    """`--prep bins=5` for every column, `--prep age:bins=5` for one, on top of `--auto-prep`. None of them:
    the settings kept with the table. `--prep-from` starts from a saved preparation."""
    if args.auto_prep and args.prep_from:
        raise PipelineError("Choose either --auto-prep or --prep-from.", "usage")
    prep: dict = dict(AUTO_PREP) if args.auto_prep else {}
    if args.prep_from:
        prep["saved"] = args.prep_from
    for key, text in args.prep:
        column, colon, name = key.rpartition(":")
        if colon:
            prep.setdefault("columns", {}).setdefault(column, {})[name] = _value(text)
        else:
            prep[name] = _value(text)
    return prep or None


def _condition(text: str) -> dict:
    """A condition on the rows of a database, such as "amount > 0", "state in open,paid" or "day is not blank"."""
    if found := re.fullmatch(r"\s*(.+?)\s+is\s+(not\s+)?blank\s*", text, re.I):
        return {"column": found[1], "op": "not_blank" if found[2] else "blank"}
    found = re.fullmatch(r"\s*(.+?)\s*(<=|>=|!=|=|<|>)\s*(.*?)\s*", text) or re.fullmatch(
        r"\s*(.+?)\s+(in)\s+(.+?)\s*", text, re.I
    )
    if not found:
        raise argparse.ArgumentTypeError(
            f'write it as "amount > 0", "state in open,paid" or "day is not blank", not \'{text}\''
        )
    return {"column": found[1], "op": found[2].lower(), "value": found[3]}


def _period(text: str) -> dict:
    """A period: `day=24 months`, or `day=2024-01-01..2024-12-31` with one end that can be left out."""
    column, equals, when = text.partition("=")
    if found := re.fullmatch(r"\s*(\d+)\s*(day|week|month|year)s?\s*", when):
        return {"column": column.strip(), "last": int(found[1]), "unit": f"{found[2]}s"}
    first, dots, last = when.partition("..")
    if not equals or not dots:
        raise argparse.ArgumentTypeError(
            f"write it as \"day=24 months\" or day=2024-01-01..2024-12-31, not '{text}'"
        )
    return {"column": column.strip(), "from": first.strip() or None, "to": last.strip() or None}


ENDED_BY = "survival: values of the event column that end it for good, such as death before a relapse; remembered for the table"


def _average(text: str) -> str:
    """Charts and periods say mean and sum, tables that are put together say average and total. Both are understood."""
    return {"average": "mean", "total": "sum"}.get(text, text)


def _measures(asked: list[tuple[str, str]]) -> dict[str, list[str]]:
    said = {"mean": "average", "sum": "total"}
    return {column: [said.get(m, m) for m in measures.split(",")] for column, measures in asked}


def _days(text: str) -> int | str:
    if text == "always" or (text.isdigit() and int(text)):
        return text if text == "always" else int(text)
    raise argparse.ArgumentTypeError(f"write a number of days, or always, not '{text}'")


def _names(text: str) -> list[str]:
    return [name.strip() for name in text.split(",") if name.strip()]


def _span(text: str | None) -> str | float | None:
    """A length of time in words, or a bare number."""
    try:
        return None if text is None else float(text)
    except ValueError:
        return text


def _rename_option(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--rename",
        action="append",
        default=[],
        type=_pair,
        metavar="COLUMN=INPUT",
        help="this column of the file is that input of the model, such as Income=income",
    )


def _tables_option(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--table",
        dest="tables",
        action="append",
        default=[],
        type=_pair,
        metavar="NAME=FILE",
        help="for a model of tables that were put together: new rows of one of them (may be given again). One that is "
        "left out is the table in the project",
    )


def _pair(text: str) -> tuple[str, str]:
    key, equals, value = text.partition("=")
    if not equals or not key:
        raise argparse.ArgumentTypeError(f"write it as name=value, not '{text}'")
    return key, value


def _refs(text: str) -> list[str]:
    if refs := re.findall(r"[A-Za-z]+|\d+", text):
        return refs
    raise argparse.ArgumentTypeError(f"write numbers and letters such as a,2,1, not '{text}'")


def _numbers(text: str) -> list[int]:
    try:
        return [int(n) for n in text.replace(",", " ").split()]
    except ValueError:
        raise argparse.ArgumentTypeError(f"write numbers such as 2,1,3, not '{text}'") from None


def _limits(text: str) -> float | list[float]:
    try:
        found = [float(n) for n in text.replace(",", " ").split()]
    except ValueError:
        found = []
    if len(found) not in (1, 2):
        raise argparse.ArgumentTypeError(f"write one number, or two such as -2,5, not '{text}'")
    return found[0] if len(found) == 1 else found


def _only_from(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--from",
        dest="expected",
        type=int,
        metavar="VERSION",
        help="only when this version is in production at that moment (0: none)",
    )


# The commands that most work is done with, as the guide lists them too.
OFTEN = {
    "look": "tables, overview, profile, about, chart, query",
    "bring in and clean": "add, connect, clean, types, names, blanks, rules",
    "put together": "combine, reshape, query --save",
    "test": "test, describe, survival",
    "predict": "roles, split, train, compare, explain, evaluate",
    "use a model": "model, score, serve, stream, live",
    "repeat": "refresh, pipeline, again",
    "pass on": "report, export, save",
    "look after the project": "log, space, rename, delete",
}


class _Parser(argparse.ArgumentParser):
    """Says what a mistyped word is close to, and with `--json` says it as JSON, like every other error."""

    as_json = False
    typed: Sequence[str] = ()

    def error(self, message: str) -> NoReturn:
        if found := re.search(
            r"argument (.+?): invalid choice: '(.*?)' \(choose from (.*)\)$", message, re.S
        ):
            what, word, choices = found.groups()
            known = [c.strip(" '") for c in choices.split(",")]
            close = difflib.get_close_matches(word, known, 3, 0.6)
            said = f" Did you mean {' or '.join(close)}?" if close else ""
            first = self.typed[0] if self.typed else ""
            if what == "command" and first.startswith(("-p", "--project")):
                message = "Put -p behind the command, such as: ithax-ml runs -p shop"
            elif what == "command":
                message = f"There is no command '{word}'.{said} `ithax-ml --help` lists them all."
            elif close:
                message += f".{said}"
        if self.as_json:
            print(json.dumps({"error": message, "code": "usage", "details": []}), flush=True)
            self.exit(2)
        super().error(message)


def build_parser() -> argparse.ArgumentParser:
    often = "\n".join(f"  {to:<24}{names}" for to, names in OFTEN.items())
    parser = _Parser(
        prog="ithax-ml",
        description=f"{__doc__}\nWhich command?\n{often}\n\n`ithax-ml train --help` explains one.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True, metavar="command")

    def command(name: str, help: str, parent=sub, project: bool = True) -> argparse.ArgumentParser:
        p = parent.add_parser(name, help=help, description=help)
        if project:
            p.add_argument("-p", "--project", default=".", help="project folder (default: here)")
        p.add_argument("--json", action="store_true", help="print the full result as JSON")
        return p

    def watch_option(p: argparse.ArgumentParser) -> None:
        text = "keep a record of live use for `ithax-ml live`: in the project, or in FOLDER"
        p.add_argument("--watch", nargs="?", const=True, default=False, metavar="FOLDER", help=text)

    def tell_option(p: argparse.ArgumentParser) -> None:
        p.add_argument(
            "--on-alert",
            metavar="COMMAND",
            help="start this at the first failure, and once when all is well again, with what happened as JSON on its "
            'standard input, such as "python tell.py"',
        )

    def under_way_options(p: argparse.ArgumentParser) -> None:
        text = "time until something happens: column with how long each row has been there already"
        p.add_argument("--since", metavar="COLUMN", help=text)
        text = "with --since: the chance that it happens within this time from now (default: the time of the model)"
        p.add_argument("--ahead", type=float, metavar="TIME", help=text)

    def fit_options(p: argparse.ArgumentParser, when: str = "") -> None:
        text = f"{when}when values of COLUMN do not fit the table before: "
        for name, act in (
            ("--accept-blanks", "make them blank"),
            ("--own-type", "give it the type of the new rows"),
        ):
            more = " (may be given again; 'all' for every column)"
            p.add_argument(name, action="append", default=[], metavar="COLUMN", help=text + act + more)

    def file_options(p: argparse.ArgumentParser) -> None:
        group = p.add_argument_group("how to read the file")
        group.add_argument(
            "--sheet", help="Excel sheet (default: the first), table of a database or file in a zip"
        )
        group.add_argument(
            "--header-row", type=int, help="row with the column names; 0 when the file has none"
        )
        group.add_argument(
            "--short-lines",
            choices=["keep", "leave_out"],
            help="lines of a CSV file with fewer values than names",
        )
        group.add_argument(
            "--long-lines", choices=["leave_out"], help="lines of a CSV file with too many values"
        )
        group.add_argument(
            "--name-rows",
            type=int,
            choices=[1, 2],
            help="2 when the names stand in two rows, such as 2023 over Q1",
        )
        group.add_argument("--skip-below", type=int, metavar="ROWS", help="rows below the names without data")
        group.add_argument("--separator", help="the sign between values")
        group.add_argument("--encoding", help="how letters are written, such as utf-8, cp1252 or cp1251")
        group.add_argument("--quote", choices=['"', "'", "none"], help="the sign around values")
        group.add_argument(
            "--escape",
            action=argparse.BooleanOptionalAction,
            default=None,
            help="a backslash before a quote belongs to the value",
        )
        group.add_argument(
            "--missing-codes",
            choices=("blank", "keep"),
            help="codes that an SPSS file marks as missing: make them blank (usual) or keep them",
        )
        group.add_argument(
            "--catalog", metavar="FILE", help="the .sas7bcat file with the names of a SAS file"
        )
        group.add_argument("--comment", metavar="SIGN", help="leave out lines that begin with this sign")
        group.add_argument("--sql", help="query to read from a SQLite or DuckDB file")

    p = command(
        "again", "Do everything again that was made from a table, with a new file such as next month's"
    )
    p.add_argument("table", help="the table that the file belongs to")
    p.add_argument("file", nargs="?", help="the new file; without it, what is out of date is made again")
    p.add_argument("--look", action="store_true", help="only say what differs and what would be made again")
    p.add_argument("--runs", action="store_true", help="also train its models again, on new test rows")
    p.add_argument("--run", dest="only", action="append", metavar="ID", help="train only this run again")
    p.add_argument("--no-results", action="store_true", help="leave the results of the report as they are")
    p.add_argument(
        "--same-report", action="store_true", help="replace the old results; default: a new report"
    )
    p.add_argument("--title", help="title of the new report")
    p.add_argument(
        "--accept-repeats",
        action="store_true",
        help="go on when a combination repeats rows that it did not repeat with the file before",
    )
    p.add_argument(
        "--new-columns",
        choices=["fold", "leave"],
        help="a new numbered column such as visit_4: make rows of it like of the others, or leave it a column",
    )
    fit_options(p)
    file_options(p)

    p = command("ui", "Open the workbench in your browser", project=False)
    p.add_argument("workspace", nargs="?", default=".", help="folder that holds your projects")
    p.add_argument("--root", action="append", default=[], help="another folder whose files the app may open")
    p.add_argument("--port", type=int, default=8765, help="port to listen on (default: 8765)")
    p.add_argument("--no-browser", action="store_true", help="print the address, open no browser")

    p = command(
        "mcp", "Let an AI assistant such as Claude work with your projects (MCP server)", project=False
    )
    p.add_argument("workspace", nargs="?", default=".", help="folder that holds your projects")
    p.add_argument("--root", action="append", default=[], help="another folder whose files may be imported")
    p.add_argument("--setup", action="store_true", help="show how to connect Claude and other apps")
    p.add_argument(
        "--read-only", action="store_true", help="offer only tools that change no table, model or report"
    )
    p.add_argument(
        "--tools", metavar="GROUPS", help="offer only these groups of tools, such as data,explore,report"
    )

    p = command("assistants", "What AI assistants may receive from this project, and how to change it")
    p.add_argument(
        "--send",
        choices=["results", "rows"],
        help="results: totals and scores only (default). rows: single rows as well",
    )
    p.add_argument(
        "--never",
        nargs="*",
        metavar="COLUMN",
        help="columns to keep from assistants, even their names. The list replaces the one before; none ends it",
    )
    p.add_argument(
        "--allow",
        nargs="*",
        metavar="TABLE",
        help="tables that do not show how many people are behind them, and whose numbers may be sent. Answers about them can show values of one person. The list replaces the one before",
    )
    p.add_argument(
        "--people",
        nargs="+",
        metavar="TABLE.COLUMN",
        help="columns that name people. Say it once for each imported table: until then no number about it is sent. "
        "The name of a table alone says that none of its columns does",
    )
    p.add_argument(
        "--things",
        nargs="+",
        metavar="TABLE.COLUMN",
        help="columns that stand for things, such as shops, not for people. The answer goes along into copies and "
        "joins of the table, and adds to earlier ones. --people takes it back",
    )
    p.add_argument(
        "--keep-days", type=int, metavar="DAYS", help="how long to keep what assistants did (default: 90)"
    )

    p = command("log", "The main events of the project, or what AI assistants did")
    p.add_argument("--assistant", action="store_true", help="every call of an assistant, also refused ones")

    p = command("create", "Start a project in a new folder", project=False)
    p.add_argument("path")
    p.add_argument(
        "--task", choices=TASKS, default="analysis", help="what the project is for (default: analysis)"
    )
    p.add_argument("--name", help="name of the project (default: the name of the folder)")

    p = command("practice", "Start or open a project with made-up customers and orders", project=False)
    p.add_argument("path", nargs="?", default="practice")

    p = command("add", "Import files, or tables of a database such as shop:public.orders, each as a table")
    p.add_argument(
        "files",
        nargs="+",
        metavar="file",
        help="a file, or CONNECTION:TABLE of a database (see `ithax-ml connect`)",
    )
    p.add_argument("--look", action="store_true", help="only show what would be read, and what is in doubt")
    p.add_argument(
        "--type",
        action="append",
        default=[],
        type=_pair,
        metavar="COLUMN=TYPE",
        help="type of a column by its name in the file, or leave_out (may be given again)",
    )
    p.add_argument("--name", help="name of the table, for one file (default: the name of the file)")
    p.add_argument("--like", help="reuse types, roles and steps of this table, and compare the file with it")
    fit_options(p)
    file_options(p)
    group = p.add_argument_group("several sheets, tables or files")
    group.add_argument("--all-sheets", action="store_true", help="take all sheets, tables or files in a zip")
    group.add_argument(
        "--part",
        action="append",
        metavar="NAME",
        help="take this sheet, table or file in a zip (may be given again)",
    )
    group.add_argument("--as-one", action="store_true", help="one table from all of them, or from a folder")
    group.add_argument("--match", metavar="PATTERN", help="with a folder: only files such as '*.csv'")
    group.add_argument(
        "--source-column", metavar="NAME", help="column that names the part (default: from_file)"
    )
    group.add_argument(
        "--differ", choices=["keep", "refuse"], help="put parts with other columns together all the same"
    )
    group.add_argument(
        "--same",
        action="append",
        default=[],
        type=_pair,
        metavar="THERE=HERE",
        help="a column that some parts call otherwise (may be given again)",
    )

    group = p.add_argument_group("which part of a table of a database")
    group.add_argument(
        "--columns",
        metavar="A,B",
        help="only these; 'all' for every one (default: all but those that look personal by name)",
    )
    group.add_argument(
        "--where",
        action="append",
        default=[],
        type=_condition,
        metavar="CONDITION",
        help='only rows like "amount > 0", "state in open,paid" or "day is not blank" (may be given again)',
    )
    group.add_argument(
        "--since",
        type=_period,
        metavar="COLUMN=PERIOD",
        help='only rows of a period: "day=24 months" or day=2024-01-01..2024-12-31',
    )
    group.add_argument("--large", action="store_true", help="also more than 10 million rows or 2 GB")
    group.add_argument(
        "--version",
        type=int,
        metavar="N",
        help="an older version of a Delta Lake table (default: the newest)",
    )

    p = command(
        "refresh",
        "Update pipelines, or single tables of a file, a folder or a database, with the rows of now",
    )
    p.add_argument(
        "names",
        nargs="+",
        metavar="name",
        help="a pipeline, the table that it ends in, or a table that was added from a file, a folder or a database",
    )
    p.add_argument("--large", action="store_true", help="also more than 10 million rows or 2 GB")
    p.add_argument("--allow", action="store_true", help="let this project read these tables on this computer")
    p.add_argument(
        "--anyway", metavar="REASON", help="use the rows that broke a rule in the last run, and say why"
    )
    p.add_argument("--scheduled", action="store_true", help="for a schedule: try again when a server is away")
    p.add_argument(
        "--with",
        dest="given",
        action="append",
        type=passwords.place,
        metavar="NAME=PATH",
        help="for a schedule: ITHAX_ML_HOME or a variable that names a password file, only for this run",
    )
    p.add_argument(
        "--everything",
        action="store_true",
        help="copy all rows, also where only what changed is copied otherwise",
    )
    tell_option(p)
    fit_options(p, "a single table: ")

    p = sub.add_parser("pipeline", help="All that leads to a finished table, updated as a whole")
    actions = p.add_subparsers(dest="action", required=True, metavar="action")
    p = command("make", "Keep a finished table up to date", actions)
    p.add_argument("table", help="the finished table")
    p.add_argument("--name", help="name of the pipeline (default: the name of the table)")
    p.add_argument(
        "--once", action="store_true", help="add the rule that ids are not repeated, where none is today"
    )
    change = command("change", "Change the settings of a pipeline", actions)
    change.add_argument("name")
    for p in (p, change):  # noqa: B020
        p.add_argument("--keep", type=int, metavar="N", help="versions to keep (default: 3)")
        p.add_argument(
            "--least", type=int, metavar="PERCENT", help="stop when fewer of the last rows come (default: 50)"
        )
        p.add_argument(
            "--expected",
            metavar="AGE",
            help='late when no good run is younger, such as "1 day"; "" for never',
        )
        p.add_argument(
            "--settle",
            type=int,
            metavar="SECONDS",
            help="how long a file has to rest before a run reads it (default: 10); more for a program that writes with pauses",
        )
        p.add_argument(
            "--answers",
            metavar="MODEL",
            help='let a registered model answer for the finished table after each run, such as "churn"; "" for none',
        )
        p.add_argument(
            "--changed-only",
            action="append",
            default=[],
            metavar="TABLE=COLUMN",
            help="copy only what changed in this table; the column says when a row last changed",
        )
        p.add_argument(
            "--id",
            action="append",
            default=[],
            metavar="TABLE=COLUMN[,COLUMN]",
            help="needed with --changed-only: what names a row, so that late, changed and deleted rows are found",
        )
        p.add_argument("--back", type=int, metavar="DAYS", help="with --changed-only: how far to look back")
        p.add_argument(
            "--full", type=int, metavar="DAYS", help="with --changed-only: copy everything after so many days"
        )
        p.add_argument(
            "--all-rows",
            action="append",
            default=[],
            metavar="TABLE",
            help="copy everything of this table each time",
        )
    command("list", "The pipelines of the project", actions)
    for action, help in (
        ("show", "What a run does, step by step"),
        ("status", "The last run and the versions; ends with 5 when the table is older than expected"),
        ("history", "The runs, the last one first"),
        ("back", "Use an earlier version again; a schedule waits then"),
        ("remove", "Forget the pipeline and its earlier versions; its tables stay"),
    ):
        p = command(action, help, actions)
        p.add_argument("name")
        if action == "back":
            p.add_argument("--version", type=int, metavar="N", help="default: the one before")
        if action == "status":
            tell_option(p)
    p = command(
        "schedule", "The text that runs a pipeline every day, for the scheduler of this computer", actions
    )
    p.add_argument("name")
    p.add_argument(
        "--at", default="09:00", metavar="HH:MM", help="when, in the time of this computer (default: 09:00)"
    )
    p.add_argument("--system", choices=("windows", "systemd", "cron"), help="default: that of this computer")
    p.add_argument(
        "--create", action="store_true", help="show it, ask, and hand it to the system for your account"
    )
    p.add_argument("--remove", action="store_true", help="take the schedule out of the system again")
    tell_option(p)

    p = sub.add_parser(
        "connect",
        help="Connections to databases (PostgreSQL, TimescaleDB, ClickHouse, InfluxDB, Oracle, Delta Lake)",
    )
    actions = p.add_subparsers(dest="action", required=True, metavar="action")
    p = command("add", "Keep a connection for all projects; asks for what is missing", actions, project=False)
    p.add_argument("name", help="what you want to call it, such as shop")
    p.add_argument("--kind", choices=KINDS, help="which database it is")
    p.add_argument("--address", help="name of the server, such as db.example.org")
    p.add_argument("--port", type=int, help="its port (default: the usual one of the database)")
    p.add_argument("--database", help="name of the database on the server, for Oracle that of the service")
    p.add_argument("--folder", help="for Delta Lake: the folder with the tables")
    p.add_argument("--user", help="account to read with, best one that may only read")
    p.add_argument(
        "--encryption",
        choices=ENCRYPTION,
        default="checked",
        help="checked: the server proves who it is; unchecked; off: only on this computer (default: checked)",
    )
    p.add_argument("--certificate", metavar="FILE", help="the certificate file of the server's owner")
    p.add_argument("--certificate-name", metavar="NAME", help="the name on it, when you reach it by another")
    p.add_argument(
        "--proxy", metavar="URL", help="web proxy, for ClickHouse and InfluxDB: http://proxy.example.org:8080"
    )
    p.add_argument("--ask", action="store_true", help="ask for the password each time instead of keeping it")
    p = command("list", "The connections of this computer", actions, project=False)
    p = command("message", "A text that asks the owner of a database for access", actions, project=False)
    p.add_argument("kind", nargs="?", choices=KINDS, default="postgresql")
    for action, help in (
        ("test", "Connect, and say what the account may do"),
        ("password", "Type a new password for a connection"),
        ("remove", "Forget a connection and its password; copied tables stay"),
    ):
        command(action, help, actions, project=False).add_argument("name")
    p = command("tables", "The tables of a database", actions, project=False)
    p.add_argument("name")
    p.add_argument("--find", metavar="TEXT", help="only tables whose name or explanation has this text")
    p = command("columns", "The columns of a table", actions, project=False)
    p.add_argument("table", metavar="CONNECTION:TABLE", help="such as shop:public.orders")

    p = command("query", "Run SQL over the tables of the project and of connected databases")
    p.add_argument(
        "sql",
        help="a SELECT, or - to read it from standard input; a table of a connection is shop.public.orders",
    )
    p.add_argument("--save", metavar="NAME", help="keep the result as a table")
    p.add_argument("--like", help="with --save: reuse types, roles and steps of this table")
    fit_options(p, "with --save: ")
    p.add_argument("--limit", type=int, default=20, help="rows to show, up to 1000 (default: 20)")
    p.add_argument(
        "--large", action="store_true", help="read more than 10 million rows or 2 GB of a database"
    )
    p.add_argument("--fresh", action="store_true", help="ask databases again for rows that are here already")

    p = command("chart", "The numbers of a chart that fits the columns you name, or a saved chart")
    p.add_argument("--add", action="store_true", help=TO_REPORT)
    p.add_argument("table", nargs="?", help="the table; leave it out with --open or --list")
    p.add_argument("--across", metavar="COLUMN", help="a label, a number, or a date such as signup:month")
    p.add_argument("--up", metavar="COLUMN", help="a number (default: the number of rows)")
    p.add_argument(
        "--also", metavar="COLUMN", help="a second number: the size of bubbles, or the other of two dots"
    )
    p.add_argument("--colour", "--color", metavar="COLUMN", help="split by this label")
    p.add_argument("--panels", metavar="COLUMN", help="the same chart for each value of this label")
    p.add_argument(
        "--summary",
        type=_average,
        choices=("sum", "mean", "median", "min", "max", "unique"),
        help="what the height shows of the numbers",
    )
    p.add_argument("--kind", help="another kind than the suggested one, such as averages or share")
    p.add_argument("--columns", nargs="+", metavar="COLUMN", help="for the kinds together, groups and matrix")
    p.add_argument(
        "--parts", choices=("amount", "share"), help="for the kind area: share makes each period 100%%"
    )
    p.add_argument("--middle", metavar="ANSWER", help="for the kind lean: the answer in the middle")
    p.add_argument(
        "--dots", nargs=2, metavar="VALUE", help="for the kind gaps: the two values of --colour to compare"
    )
    p.add_argument(
        "--week", choices=("monday", "sunday"), help="for the kind calendar: the first day of a week"
    )
    p.add_argument("--where", metavar="FILTER", help='only these rows, such as "age > 18"')
    p.add_argument("--order", choices=("size", "name"), help="order of the groups (default: size)")
    p.add_argument("--groups", type=int, metavar="N", help="draw at most N groups (default and most: 30)")
    p.add_argument(
        "--without-rows",
        action="store_true",
        default=None,
        help="also show listed categories that no row has",
    )
    p.add_argument(
        "--smoothing", type=float, metavar="N", help="for curves: above 1 smoother, below 1 more detail"
    )
    p.add_argument("--borders", metavar="NAME", help="for the kind map: borders added with `borders --add`")
    p.add_argument(
        "--names-in", metavar="NAME", help="for the kind map: the names or codes of the borders to match"
    )
    p.add_argument(
        "--classes",
        choices=("places", "width"),
        help="for the kind map: colours with as many places each, or of the same width",
    )
    p.add_argument(
        "--note",
        action="append",
        metavar="PLACE: TEXT",
        help="a text on the chart, such as 'x=2024-03: Strike', 'x=3..5: ...', 'x=3,y=4: ...' or 'mark=Norway: ...'",
    )
    p.add_argument("--find", metavar="NAME", help="find a kind by its name in Plotly, Seaborn or Altair")
    p.add_argument("--save", metavar="NAME", help="save the settings of this chart under a name")
    p.add_argument("--open", metavar="NAME", help="draw a saved chart from the table as it is now")
    p.add_argument("--list", action="store_true", help="list the saved charts")

    p = command("borders", "The files with borders for maps in a project; the app ships none")
    p.add_argument(
        "--add", metavar="FILE", help="keep a GeoJSON file with borders in the project, up to 20 MB"
    )
    p.add_argument("--name", help="its name in the project (default: the name of the file)")
    p.add_argument("--remove", metavar="NAME", help="delete borders from the project")

    p = command("dashboard", "Several charts with shared filters, in words; without a name, the list of them")
    p.add_argument("name", nargs="?", help="name of the dashboard")
    p.add_argument("--add", metavar="CHART", help="put a saved chart on it; a new name makes a new dashboard")
    p.add_argument(
        "--filter",
        action="append",
        metavar="COLUMN=CHOICE",
        help="for this once: city=Rome,Oslo or age=18..65 (either end may be left out)",
    )

    p = command("combine", "Put tables together: add columns from another table, or stack rows")
    p.add_argument(
        "tables",
        nargs="+",
        metavar="table",
        help="the table to start from, then what to add; the same table twice adds figures from its earlier rows",
    )
    p.add_argument("--stack", action="store_true", help="put the tables under each other instead")
    p.add_argument(
        "--on",
        action="append",
        metavar="COLUMN",
        help="match on this column, or column=other (default: suggested)",
    )
    p.add_argument("--matching", action="store_true", help="leave out rows without a match")
    p.add_argument("--every-row", action="store_true", help="repeat rows for every match, do not summarize")
    p.add_argument(
        "--measure",
        action="append",
        default=[],
        type=_pair,
        metavar="column=average,highest",
        help="how to summarize a column when several rows match: average, total, lowest, highest, median, spread, "
        "different, most_common, range, iqr, filled, share_blank, days_between, percentile=90, share_above=100, "
        "share_below=100, share, ever and never (of yes) or share=LABEL and so on; in their order last, first, slope, change "
        "and first_to_last; by time also average_of, rows_back and days_since",
    )
    p.add_argument(
        "--order",
        metavar="COLUMN",
        help="the date or number that says which row came first (default: suggested)",
    )
    p.add_argument(
        "--own",
        action="append",
        default=[],
        type=_pair,
        metavar="NAME=SQL",
        help="a summary of your own in DuckDB SQL, such as 'swing=max(hb) - min(hb)'",
    )
    p.add_argument(
        "--equation",
        action="append",
        default=[],
        type=_pair,
        metavar="NAME=FORMULA",
        help="a new column of the result, such as 'bmi=weight / height ** 2'",
    )
    p.add_argument(
        "--rename",
        action="append",
        default=[],
        type=_pair,
        metavar="TABLE.COLUMN=NAME",
        help="with --stack: this column has the name NAME in the other tables",
    )
    p.add_argument(
        "--read",
        action="append",
        default=[],
        type=_pair,
        metavar="COLUMN=number",
        help="with --stack: numbers in one table and text in another; read as number, or keep as text",
    )
    p.add_argument("--ignore-case", action="store_true", help="ignore capitals and spaces when matching")
    p.add_argument(
        "--same",
        action="append",
        default=[],
        type=_pair,
        metavar="NAME=NAME",
        help="a name of the first table and the one it stands for in the other",
    )
    p.add_argument(
        "--suggest-names",
        action="store_true",
        help="names without a match that are nearly the same as others",
    )
    p.add_argument("--accept-time", action="store_true", help="with --suggest-names: also compare very many")
    p.add_argument(
        "--unmatched",
        choices=["first", "other"],
        help="the rows of this table that find no match; --save keeps them as a table",
    )
    p.add_argument(
        "--in-time",
        choices=["latest", "nearest", "period", "before"],
        help="which rows count: the last one known by then, the nearest, the period around the row, or a summary "
        "of the time before it",
    )
    p.add_argument("--time-only", action="store_true", help="match by time alone, without another column")
    p.add_argument("--known-by", metavar="COLUMN", help="the moment of each row of the first table")
    p.add_argument(
        "--dated", metavar="COLUMN", help="the moment of the rows to add, or the start of a period"
    )
    p.add_argument("--until", metavar="COLUMN", help="the end of a period")
    p.add_argument("--back", metavar="LENGTH", help='how old a value may be, such as "8 hours"')
    p.add_argument(
        "--back-of",
        action="append",
        default=[],
        type=_pair,
        metavar="column=LENGTH",
        help="how old the values of this column may be",
    )
    p.add_argument("--delay", metavar="LENGTH", help="how long after its moment a value was known")
    p.add_argument(
        "--rows-back",
        type=int,
        metavar="N",
        help="put the last N rows before each row side by side, as speed_back_1",
    )
    p.add_argument(
        "--average-of",
        type=int,
        metavar="N",
        help="for the measure average_of: the average over the last N rows before each row (default: 3)",
    )
    p.add_argument(
        "--same-day",
        action="store_true",
        help="a value of the same day counts too, and in a summary one of the same moment (never the target)",
    )
    p.add_argument(
        "--fill", action="append", metavar="COLUMN", help="fill the blanks of a column that both tables have"
    )
    p.add_argument("--like", metavar="TABLE", help="do it as for this saved table, with new tables")
    p.add_argument(
        "--alike",
        action="store_true",
        help="put all added tables under each other first, though columns differ",
    )
    p.add_argument("--rows", type=int, help="rows of the preview, up to 10000 (default: 20)")
    p.add_argument("--random", action="store_true", help="preview random rows, not the first ones")
    p.add_argument(
        "--where", type=_pair, metavar="column=value,value", help="preview the rows with these values"
    )
    p.add_argument("--save", metavar="NAME", help="keep the result as a table")
    fit_options(p, "with --save: ")

    p = command("group-by", "Summarize one table: one row for each value, range of a number or step of time")
    p.add_argument("table")
    p.add_argument(
        "by",
        nargs="*",
        metavar="column=HOW",
        help="what one row stands for; several give one row for each combination. HOW: each, 'width 10', 'equal 4', limits "
        "such as 18,40,65, a length of time such as '15 minutes' or week, weekday, 'hour of the day' (default: suggested)",
    )
    p.add_argument(
        "--keep-empty",
        action="append",
        default=[],
        metavar="COLUMN",
        help="also steps or ranges of this column without rows, with blanks",
    )
    p.add_argument(
        "--leave-blanks",
        action="append",
        default=[],
        metavar="COLUMN",
        help="leave out rows without a value in this column (default: they are a group)",
    )
    p.add_argument(
        "--measure",
        action="append",
        default=[],
        type=_pair,
        metavar="column=average,last",
        help="how to summarize a column, as for combine (default: suggested)",
    )
    p.add_argument(
        "--order",
        metavar="COLUMN",
        help="the date or number that says which row came first (default: suggested)",
    )
    p.add_argument(
        "--own",
        action="append",
        default=[],
        type=_pair,
        metavar="NAME=SQL",
        help="a summary of your own in DuckDB SQL, such as 'swing=max(speed) - min(speed)'",
    )
    p.add_argument(
        "--equation",
        action="append",
        default=[],
        type=_pair,
        metavar="NAME=FORMULA",
        help="a new column of the result, such as 'per_row=total_cost / rows'",
    )
    p.add_argument("--like", metavar="TABLE", help="do it as for this saved table, with a new table")
    p.add_argument("--rows", type=int, help="rows of the preview, up to 10000 (default: 20)")
    p.add_argument("--save", metavar="NAME", help="keep the result as a table")
    fit_options(p, "with --save: ")

    p = command("reshape", "Columns to rows (visit_1 to visit_40), one column per value, swap, open lists")
    p.add_argument("table")
    p.add_argument(
        "families", nargs="*", metavar="family", help="numbered columns to put in rows, or name=column,column"
    )
    p.add_argument("--counter", metavar="NAME", help="name of the column with the number (default: number)")
    p.add_argument("--drop-blank", action="store_true", help="leave out rows where all of them are blank")
    p.add_argument("--names", metavar="COLUMN", help="the other way: one new column per value of this column")
    p.add_argument("--values", type=_words, metavar="column,column", help="with --names: what fills them")
    p.add_argument("--row", type=_words, metavar="column,column", help="with --names: what names one row")
    p.add_argument(
        "--summary",
        metavar="WHICH",
        help="with --names, when several values fall together: first, average, total, lowest or highest",
    )
    p.add_argument("--entries", metavar="COLUMN", help='one row per entry of its lists, such as ["a", "b"]')
    p.add_argument(
        "--swap", metavar="COLUMN", help="turn the table on its side; this column names the new columns"
    )
    p.add_argument("--as-text", action="store_true", help="with --swap: numbers beside text become text")
    p.add_argument("--most", type=int, help="with --names: new columns allowed, up to 1000 (default: 200)")
    p.add_argument("--save", metavar="NAME", help="keep the result as a table")
    fit_options(p, "with --save: ")

    p = command("types", "Show or change column types")
    p.add_argument("table")
    usual = "integer, number, amount, boolean, date, date_dmy, date_mdy, datetime, time, category, text, decimal_2"
    text = f"such as age=integer. Types: {usual}, and others for exact sizes and lengths of time"
    p.add_argument("types", nargs="*", type=_pair, metavar="column=type", help=text)
    p.add_argument("--accept-blanks", action="store_true", help="turn values that do not fit into blanks")

    p = command("roles", "Show or change column roles")
    p.add_argument("table")
    p.add_argument(
        "roles",
        nargs="*",
        type=_pair,
        metavar="column=role",
        help=f"such as left=target. Roles: {', '.join(ROLES)}. Forecasts also know ahead, until_now and fixed: when the "
        "value of a column is known",
    )
    p.add_argument(
        "--known-before",
        action="append",
        metavar="COLUMN",
        help="this column is known before the outcome, so do not ask again whether it gives the answer away",
    )
    p.add_argument(
        "--not-known-before", action="append", metavar="COLUMN", help="take that answer back, so ask again"
    )
    p.add_argument(
        "--each-id-once",
        action=argparse.BooleanOptionalAction,
        help="each ID of the group column counts once in models and scores, however many rows it has",
    )
    p.add_argument(
        "--counted-over",
        metavar="COLUMN",
        help='the time or size that the target was counted over, such as days: predict the count for one of it; "" goes back',
    )

    p.add_argument(
        "--independent",
        action="append",
        metavar="COLUMN",
        help="rows with the same value of this column, or later ones by it, have nothing to do with each other",
    )
    p.add_argument(
        "--not-independent", action="append", metavar="COLUMN", help="take that answer back, so ask again"
    )

    p = command("outcomes", "Show the outcomes of the target, and rename or join them before the split")
    p.add_argument("table")
    p.add_argument(
        "--name",
        action="append",
        default=[],
        type=_pair,
        metavar="old=new",
        help="call an outcome otherwise; two with the same new name are joined",
    )
    p.add_argument(
        "--unknown",
        action="append",
        default=[],
        metavar="OUTCOME",
        help="treat it as a blank: its rows are not used",
    )
    p.add_argument("--reset", action="store_true", help="take earlier names back first")

    p = command("names", "Show or give names for codes, such as 3 = Phase III")
    p.add_argument("table")
    p.add_argument("column", nargs="?")
    p.add_argument("names", nargs="*", type=_pair, metavar="code=name")
    p.add_argument("--title", help="what the column is called in full")
    p.add_argument(
        "--kind",
        choices=["steps", "labels", "yes_no", "amounts", "counts"],
        help="what the values mean. New models, charts and tests follow it",
    )
    p.add_argument(
        "--order",
        nargs="+",
        metavar="VALUE",
        help="the steps from the lowest to the highest, or the no and then the yes",
    )
    p.add_argument(
        "--from",
        dest="names_file",
        metavar="FILE",
        help="a table with column, code and name, or a data dictionary of REDCap",
    )
    p.add_argument("--clear", action="store_true", help="take the names of this column away")

    p.add_argument(
        "--blank",
        nargs="+",
        type=_pair,
        metavar="VALUE=REASON",
        help="values that stand for a blank: not_known, refused or not_applicable, such as 9=not_known",
    )
    p.add_argument("--middle", metavar="VALUE", help="the step that a chart of answers puts in the middle")
    p.add_argument(
        "--compared-with", metavar="VALUE", help="the label that regressions compare the others with"
    )

    p.add_argument(
        "--without-rows",
        nargs="+",
        metavar="VALUE[=RULE]",
        help="categories that no row has. RULE says what a model does with one: between, average, refuse, or same:3 for the "
        "same as 3 (default: between its neighbours for steps, the average effect for labels)",
    )
    p.add_argument("--why", help="with --without-rows: why, as the run and the model card say it")
    p.add_argument("--by", help="with --without-rows: who says so")
    p.add_argument(
        "--complete",
        action=argparse.BooleanOptionalAction,
        help="the list is complete, so every other value is a mistake",
    )
    p.add_argument(
        "--keep",
        nargs="*",
        metavar="CODE",
        help="with --from: names given before that stay although the file has others; without codes all of them",
    )

    p = command("measures", "Say that a column holds something else for each label of another")
    p.add_argument("table")
    p.add_argument(
        "columns",
        nargs="*",
        type=_pair,
        metavar="column=by",
        help="such as value=test; value=no for one measure",
    )

    p = command("steps", "Show the table steps, or replace them or add to them from a JSON file")
    p.add_argument("table")
    p.add_argument("file", nargs="?", help="JSON file with a list of steps; without it they are shown")
    p.add_argument(
        "--add",
        action="store_true",
        help="keep the steps that are there, and put those of the file after them",
    )

    p = command("near", "Find rows that are nearly the same, such as a person who is there twice")
    p.add_argument("table")
    p.add_argument(
        "--compare",
        nargs="+",
        type=_pair,
        metavar="COLUMN=KIND",
        help="columns to compare, each as name, date, code or number (default: found)",
    )
    p.add_argument(
        "--together",
        type=_words,
        metavar="COLUMN,COLUMN:4",
        help="only compare rows with the same value in one of these, or the same first letters",
    )
    p.add_argument("--id", metavar="COLUMN", help="the column that names each row")
    p.add_argument("--shown", type=int, default=20, help="pairs to show (default: 20)")
    p.add_argument(
        "--answers",
        metavar="FILE.csv",
        help="save your answers: a file with two IDs and same, different or unsure in each line",
    )

    p = command("split-column", "Split a column of text into several")
    p.add_argument("table")
    p.add_argument("column")
    way = p.add_mutually_exclusive_group()
    way.add_argument(
        "--at", metavar="MARK", help='what stands between the parts, such as ", " (default: found)'
    )
    way.add_argument("--pattern", metavar="REGEX", help="a pattern that finds what stands between them")
    way.add_argument("--after", metavar="LETTERS", help="cut after so many letters, such as 3,5")
    way.add_argument("--entries", action="store_true", help='the column holds lists such as ["a", "b"]')
    p.add_argument("--into", metavar="COLUMNS", help="how many columns, or their names with commas")
    p.add_argument("--save", action="store_true", help="add the new columns to the table")

    p = command("change", "One new column for each of many: its change against a base column")
    p.add_argument("table")
    p.add_argument("base", help="the column that the others are compared with, such as hb_v1")
    p.add_argument(
        "columns", nargs="+", metavar="column", help="such as hb_v2 hb_v3; hb_v* takes all of these"
    )
    p.add_argument("--percent", action="store_true", help="in percent of the base; a base of 0 gives a blank")
    p.add_argument("--many", action="store_true", help="allow more than 200 new columns")
    p.add_argument("--save", action="store_true", help="keep them as steps of the table")

    p = command("origin", "Say where a column comes from, and what uses it")
    p.add_argument("table")
    p.add_argument("column", nargs="?", help="without it: one sentence for each column")

    p = command("formula", "Try a formula on the first rows, or list the functions")
    p.add_argument("table")
    p.add_argument(
        "formula", nargs="?", help='such as "years_between(born, admitted)"; without it: all functions'
    )

    p = command("rules", "Check the rules of a table, or replace them from a JSON file")
    p.add_argument("table")
    p.add_argument("file", nargs="?", help='such as [{"formula": "end >= start", "level": "stop"}]')

    p = command("save", "Keep a cleaned table as a table of its own, or write it to a file")
    p.add_argument("table")
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--as", dest="new_name", metavar="NAME", help="name of the new table")
    group.add_argument(
        "--file", metavar="NAME", help="a .xlsx, .csv, .parquet or .duckdb file in the exports folder"
    )
    p.add_argument("--restore", action="store_true", help="with --as: undo the steps on the first table")

    p = command("clean", "Show what may need cleaning, with a ready step for each finding")
    p.add_argument("table")
    p.add_argument(
        "--similar", metavar="COLUMN", help="values of this column that may be spellings of the same"
    )
    p.add_argument(
        "--alike", choices=("normal", "strict", "loose"), help="with --similar: how alike (default: normal)"
    )
    p.add_argument(
        "--times",
        type=float,
        help="with --similar: rows of the common one per row of the rare one (default: 10)",
    )
    p.add_argument("--accept-time", action="store_true", help="with --similar: also compare very many values")
    p.add_argument(
        "--rename",
        action="append",
        default=[],
        type=_pair,
        metavar="OLD=NEW",
        help="give a column a new name",
    )
    p.add_argument(
        "--tidy-names", action="store_true", help="small letters, no spaces and signs, in all names"
    )
    p.add_argument("--dry-run", action="store_true", help="with new names: only say what they would touch")

    p = command("overview", "What stands out in a table, and where to look next")
    p.add_argument("table")
    p.add_argument("--understand", metavar="COLUMN", help="show first what goes with this column")
    p.add_argument("--where", metavar="FORMULA", help="only rows where this is true")
    p.add_argument("--all", action="store_true", help="show all findings, not only the first five")
    p.add_argument(
        "--even-so", action="store_true", help="also when it can show locked test rows of another table"
    )
    p.add_argument(
        "--since",
        action="store_true",
        help="what is new, gone or changed since the overview before the rows changed",
    )

    p = command("about", "What there is to know about a column, or how strongly two go together")
    p.add_argument("table")
    p.add_argument("column")
    p.add_argument("second", nargs="?", help="a second column")
    p.add_argument("--where", metavar="FORMULA", help="only rows where this is true")

    p = command("stands-out", "What moved a number, how it changed, and its largest groups")
    p.add_argument("table")
    p.add_argument("value", nargs="?", help="a number column, or nothing for the number of rows")
    p.add_argument(
        "--how", type=_average, choices=["sum", "mean"], default="sum", help="its total or its average"
    )
    p.add_argument("--months", type=int, choices=[1, 3, 6, 12], help="the last full months to look at")
    p.add_argument(
        "--against", choices=["before", "year"], default="before", help="the months before, or a year ago"
    )
    p.add_argument("--where", metavar="FORMULA", help="only rows where this is true")

    p = command("blanks", "Which columns are blank in the same rows, and what goes with it")
    p.add_argument("table")

    p = command("compare-tables", "What is different in a table since another one, such as last month")
    p.add_argument("table")
    p.add_argument("other", help="the older table")
    p.add_argument(
        "--by",
        action="append",
        metavar="COLUMN",
        help="a column that names the row, found if left out; repeatable",
    )
    p.add_argument(
        "--keep",
        nargs=2,
        metavar=("WHICH", "NAME"),
        help="keep the rows that are new, gone or changed as a table",
    )

    p = command("fills", "Suggest how models should fill the blanks of each column, and why")
    p.add_argument("table")

    p = command("profile", "Describe every column and warn about leakage")
    p.add_argument("table")
    p.add_argument("--scoring-table", help="also compare with this table of new rows")

    p = command("storage", "Show or choose how the project keeps its tables: DuckDB or Parquet files")
    p.add_argument(
        "form", nargs="?", choices=list(storage.NAMES), help="for everything that is stored from now on"
    )
    p.add_argument("--convert", action="store_true", help="also move the tables that are stored already")

    p = command("save-all", "Write every table to a file of its own in the exports folder")
    p.add_argument("--kind", choices=storage.KINDS, default="parquet", help="kind of file (default: parquet)")

    p = command("tables", "List the tables of the project, or take one out of it")
    p.add_argument("--remove", metavar="TABLE", help="take this one out; its files stay until ithax-ml space")
    p.add_argument(
        "--accept-losses", action="store_true", help="with --remove: yes, also if something uses it"
    )

    p = command("space", "Show what can be deleted to free disk space, and delete it")
    p.add_argument("--delete", nargs="+", metavar="ID", help="delete these for good (ids are in the list)")
    p.add_argument("--safe", action="store_true", help="delete everything that can be made again")
    p.add_argument("--accept-losses", action="store_true", help="also delete rows that runs still need")

    p = command("rename", "Give a project and its folder another name. Everything in it stays")
    p.add_argument("name", help="the new name")
    p.add_argument(
        "--accept-losses", action="store_true", help="also while a model is live or a schedule runs"
    )

    p = command("delete", "Delete a whole project for good, after showing what goes and asking for its name")
    p.add_argument("--keep-exports", action="store_true", help="leave the exports folder where it is")
    p.add_argument(
        "--accept-losses", action="store_true", help="also while a model is live or a schedule runs"
    )
    p.add_argument("--name", help="the name of the project, instead of typing it when asked")

    p = command("clustermap", "Show which columns move together, or how groups differ")
    p.add_argument("table")
    p.add_argument("columns", nargs="*", help="default: every column that fits")
    p.add_argument("--by", help="compare the groups of this column on the averages of the others")
    p.add_argument(
        "--method",
        choices=["spearman", "pearson", "strength"],
        default="spearman",
        help="strength also takes labels",
    )
    p.add_argument("--where", help="only rows where this formula holds")

    p = command("describe", "Describe columns side by side for each group: the first table of a study")
    p.add_argument("table")
    p.add_argument("columns", nargs="*", help="default: the first 15 that do not only name rows")
    p.add_argument("--by", metavar="COLUMN", help="one figure for each group of this column, at most 6")
    p.add_argument(
        "--figures", type=_average, choices=("median", "mean", "both"), default="median", help="for numbers"
    )
    p.add_argument("--no-difference", action="store_true", help="leave out the standardized difference")
    p.add_argument("--p-values", action="store_true", help="test each column; the tests are logged")
    p.add_argument(
        "--one-row", choices=("first", "last", "all"), help="which row counts for a person with several"
    )
    p.add_argument("--visit", type=_pair, metavar="COLUMN=VALUE", help="or the row of this visit")
    p.add_argument("--where", metavar="FILTER", help="only rows where this formula holds")

    p.add_argument("--add", action="store_true", help=TO_REPORT)
    test = sub.add_parser("test", help="Statistical tests, and the record of all tests done")
    kinds = test.add_subparsers(dest="test", required=True, metavar="kind")

    def belongs(p: argparse.ArgumentParser) -> None:
        p.add_argument("--where", metavar="FILTER", help="only rows where this formula holds")
        text = "the question this test belongs to; its tests are adjusted together"
        p.add_argument("--question", "--family", dest="family", default="", metavar="NAME", help=text)
        p.add_argument("--add", action="store_true", help=TO_REPORT)

    p = command("groups", "Is a number different between groups?", kinds)
    p.add_argument("table")
    p.add_argument("value", help="column with the number")
    p.add_argument("group", help="column with the groups")
    p.add_argument("--only", type=_names, metavar="a,b", help="only these groups")
    p.add_argument(
        "--pair", type=_names, metavar="a,b", help="columns that link two measurements of one case"
    )
    p.add_argument("--rank", action="store_true", help="compare typical values by rank instead of averages")
    p.add_argument(
        "--shuffle", action="store_true", help="a p-value from shuffled groups, for averages or with --rank"
    )
    text = "with --rank: which row stands for a person who has several"
    p.add_argument("--one-row", choices=["first", "last", "average"], help=text)
    p.add_argument("--smallest", type=float, metavar="SIZE", help="the smallest difference that matters")
    text = "compare every group with this one only (Dunnett)"
    p.add_argument("--control", metavar="GROUP", help=text)
    text = "column with the value from before, which is then held equal"
    p.add_argument("--baseline", metavar="COLUMN", help=text)
    text = "is the difference small enough to ignore? The largest one that does not matter, or two limits: --equal-within=-2,5"
    p.add_argument("--equal-within", type=_limits, metavar="LIMIT", help=text)
    text = "answer with the chance that one average is larger, instead of a p-value"
    p.add_argument("--chances", action="store_true", help=text)
    belongs(p)

    p = command("columns", "Do two columns go together?", kinds)
    p.add_argument("table")
    p.add_argument("first")
    p.add_argument("second")
    text = "for two numbers: a straight line (pearson, the default) or any steady rise or fall"
    p.add_argument("--method", choices=["pearson", "spearman", "kendall"], help=text)
    text = "for two numbers: hold these columns equal (a partial correlation)"
    p.add_argument("--equal", type=_names, metavar="a,b", help=text)
    text = "for labels: Fisher's exact test, which also holds with few rows"
    p.add_argument("--exact", action="store_true", help=text)
    text = "for two columns with two labels each: compare inside each layer of this column, such as the site"
    p.add_argument("--within", metavar="COLUMN", help=text)
    belongs(p)

    p = command("ab", "Which of two versions does better (A/B test)?", kinds)
    p.add_argument("table")
    p.add_argument("version", help="column that says which version somebody saw")
    p.add_argument("outcome", help="a number, or answers such as yes and no")
    p.add_argument("--control", metavar="VERSION", help="the version that was there before")
    p.add_argument(
        "--only", type=_names, metavar="a,b", help="the two versions to compare, if there are more"
    )
    p.add_argument("--label", help="the answer whose share is meant (default: yes)")
    p.add_argument("--planned", type=int, metavar="N", help="visitors per version, as decided beforehand")
    text = "the part of the visitors that the control should get (default: 0.5)"
    p.add_argument("--control-share", type=float, default=0.5, metavar="SHARE", help=text)
    text = "the smallest difference that matters; for a share 0.02 means 2 points"
    p.add_argument("--smallest", type=float, metavar="SIZE", help=text)
    text = "answer with the chance that one version is better, instead of a p-value"
    p.add_argument("--chances", action="store_true", help=text)
    belongs(p)

    p = command("plan", "How many rows does a test need, or what can so many show?", kinds)
    p.add_argument("kind", choices=["average", "share", "time"], help="what is compared between two groups")
    text = "the smallest difference that matters; for a share 0.05 means 5 points"
    p.add_argument("--smallest", type=float, metavar="SIZE", help=text)
    p.add_argument("--rows", type=int, metavar="N", help="instead: what do so many rows per group show?")
    p.add_argument("--spread", type=float, metavar="SD", help="for averages: the standard deviation")
    text = "for a share, or the share to whom it happens: how large it is in the first group, such as 0.1"
    p.add_argument("--base", type=float, metavar="SHARE", help=text)
    p.add_argument("--power", type=float, default=0.8, help="how often it should be found (default: 0.8)")

    p = command("shares", "How large is a share, and is it different?", kinds)
    p.add_argument("table")
    p.add_argument("outcome", help="column with the answers, such as yes and no")
    p.add_argument("--label", help="the answer whose share is meant (default: yes)")
    p.add_argument("--expected", type=float, metavar="SHARE", help="compare with this share, such as 0.3")
    p.add_argument("--person", type=_names, metavar="a,b", help="with --moment: who answered")
    text = "column with two or more moments at which the same people answered"
    p.add_argument("--moment", metavar="COLUMN", help=text)
    p.add_argument("--only", type=_names, metavar="a,b", help="only these moments, in this order")
    belongs(p)

    p = command("regression", "What goes with an outcome, all else equal?", kinds)
    p.add_argument("table")
    p.add_argument("outcome")
    p.add_argument("factors", nargs="+", metavar="factor")
    text = "rows that share a value of these columns are alike"
    p.add_argument("--cluster", type=_names, metavar="a,b", help=text)
    text = "compare the labels of a factor with this one, such as arm=placebo (repeat for more)"
    p.add_argument("--reference", action="append", default=[], metavar="FACTOR=LABEL", help=text)
    text = "the effect of one factor may depend on the other, such as arm,sex (repeat for more)"
    p.add_argument("--product", type=_names, action="append", default=[], metavar="a,b", help=text)
    text = "also the average outcome for each label of this factor, with the others held equal"
    p.add_argument("--averages", metavar="FACTOR", help=text)
    text = "in averages the labels of other factors count the same, or as often as they are in the rows"
    p.add_argument("--weights", choices=["equal", "data"], default="equal", help=text)
    text = "counts (poisson, negative_binomial), steps in an order (ordered), or far rows count less (huber)"
    p.add_argument("--model", choices=["poisson", "negative_binomial", "ordered", "huber"], help=text)
    p.add_argument(
        "--exposure", metavar="COLUMN", help="for counts: what each is out of, such as days or people"
    )
    p.add_argument("--order", type=_names, metavar="a,b,c", help="for ordered: the steps, the lowest first")
    text = "with --cluster: rows of a cluster resemble each other in the calculation, too (GEE)"
    p.add_argument("--alike", action="store_true", help=text)
    text = "keep rows whose factors have blanks: fill them 20 times (multiple imputation)"
    p.add_argument("--fill-blanks", action="store_true", help=text)
    belongs(p)

    p = command("agreement", "Do raters or instruments, one column each, agree?", kinds)
    p.add_argument("table")
    p.add_argument("columns", nargs="+", metavar="column", help="one for each rater or instrument")
    p.add_argument("--kind", choices=["labels", "numbers"], help="default: numbers if all are numbers")
    text = "two raters and labels in an order: labels further apart count as a larger difference"
    p.add_argument("--weights", choices=["linear", "squared"], help=text)
    p.add_argument(
        "--order", type=_names, metavar="a,b,c", help="with --weights: the labels, the lowest first"
    )
    belongs(p)

    p = command("survey", "What does a sample with weights say about everybody it stands for?", kinds)
    p.add_argument("table")
    p.add_argument("outcome", help="a number, or answers such as yes and no")
    p.add_argument("factors", nargs="*", metavar="factor", help="for a regression")
    p.add_argument("--weight", metavar="COLUMN", help="default: the column with the role weight")
    p.add_argument("--layers", metavar="COLUMN", help="the layers (strata) in which the sample was drawn")
    p.add_argument(
        "--units", metavar="COLUMN", help="the first units drawn, such as villages (default: rows)"
    )
    p.add_argument("--label", help="the answer whose share is meant (default: yes)")
    p.add_argument("--by", metavar="COLUMN", help="groups to compare")
    p.add_argument("--join-single", action="store_true", help="join layers that have a single unit")
    belongs(p)

    p = command("trend", "Does a number rise or fall over time?", kinds)
    p.add_argument("table")
    p.add_argument("value")
    p.add_argument("time", help="date column")
    p.add_argument("--every", choices=EVERY, help="length of a period (default: found from the dates)")
    p.add_argument(
        "--combine", type=_average, choices=["mean", "sum", "last"], default="mean", help="rows of a period"
    )
    p.add_argument("--series", type=_pair, metavar="COLUMN=NAME", help="one series, such as shop=North")
    belongs(p)

    p = command("steps", "Does something rise or fall from step to step, such as with the dose?", kinds)
    p.add_argument("table")
    p.add_argument("outcome", help="a number, or answers such as yes and no")
    p.add_argument("steps", help="column with the steps: numbers, or words with an order")
    p.add_argument("--label", help="the answer whose share is meant (default: yes)")
    p.add_argument("--order", type=_names, metavar="a,b,c", help="the steps, the lowest first")
    belongs(p)

    p = command("log", "Every test done so far, with p-values that allow for how many there were", kinds)
    p.add_argument("question", nargs="?", help="only the tests of this question")
    p = command("again", "Do a test of the log again, with the same settings", kinds)
    p.add_argument("number", type=int, help="its number in the log")
    p = command("question", "Close the list of tests of a question, and choose how it is adjusted", kinds)
    p.add_argument("name")
    opened = p.add_mutually_exclusive_group()
    opened.add_argument("--close", action="store_true", help="no new tests belong to it from now on")
    opened.add_argument("--open", action="store_true", help="tests may be added again (Holm)")
    text = "holm: no false finding at all, at 5%%. fdr: few of the findings false, only for a closed list"
    p.add_argument("--adjust", choices=["holm", "fdr"], help=text)

    p = command("visits", "Do two arms differ at each of several visits? (mixed model)", kinds)
    p.add_argument("table")
    p.add_argument("outcome", help="column with the number that was measured")
    p.add_argument("--patient", required=True, metavar="COLUMN", help="who was measured")
    p.add_argument("--arm", required=True, metavar="COLUMN", help="column with the two arms")
    p.add_argument("--visit", required=True, metavar="COLUMN", help="column with the visits, at most 10")
    p.add_argument("--main", metavar="VISIT", help="the visit whose p-value counts (default: the last)")
    p.add_argument("--reference", metavar="ARM", help="compare with this arm (default: placebo or control)")
    p.add_argument("--baseline", metavar="COLUMN", help="the number before the treatment")
    p.add_argument("--factor", action="append", metavar="COLUMN", help="hold this equal too")
    belongs(p)

    p = command("watched", "Work out how long each row was watched, and whether it had happened, from dates")
    p.add_argument("table")
    p.add_argument("--start", required=True, metavar="COLUMN", help="the date on which it began")
    p.add_argument(
        "--end", required=True, metavar="COLUMN", help="the date on which it happened, blank when not yet"
    )
    p.add_argument(
        "--until",
        metavar="DATE",
        help="until when you know about the others: a date such as 2025-01-01, or the column with the day each was last seen",
    )
    p.add_argument("--unit", choices=UNITS, default="days", help="what to count in (default: days)")
    p.add_argument(
        "--entry",
        metavar="DATE",
        help="for rows that were there before the records begin: the first day of the records, or a column",
    )
    p.add_argument(
        "--from-start", action="store_true", help="every row was watched from its start, also old ones"
    )
    p.add_argument("--visits", type=float, metavar="DAYS", help="rows are only seen at visits this far apart")
    p.add_argument("--dry-run", action="store_true", help="only say what would come out")

    p = command("survival", "How long until something happens: curves by group, or hazard ratios of factors")
    p.add_argument("table")
    p.add_argument("time", help="column with how long each row was watched")
    p.add_argument("event", help="column that says if it had happened by then")
    p.add_argument("--happened", help="the value of the event column that means it happened")
    p.add_argument("--ended-by", type=_names, metavar="a,b", help=ENDED_BY)
    p.add_argument("--by", help="compare the groups of this column")
    p.add_argument(
        "--factors", type=lambda text: text.split(","), help="a,b,c: hazard ratios, all else equal"
    )
    p.add_argument(
        "--within", type=_names, metavar="a,b", help="compare only rows that share a value of these columns"
    )
    p.add_argument("--at", type=float, help="a moment to read the curves at")
    p.add_argument(
        "--table",
        dest="paper",
        action="store_true",
        help="one row per group of --by, as papers show it; --factors are then held equal",
    )
    p.add_argument(
        "--moments",
        type=lambda text: [float(v) for v in text.split(",")],
        metavar="a,b,c",
        help="with --table: the share by up to three moments",
    )
    p.add_argument(
        "--entry",
        metavar="COLUMN",
        help="the time at which each row came into view, for rows that were there before the records begin",
    )
    p.add_argument("--upto", type=float, help="count the average time up to this moment")
    p.add_argument(
        "--smooth",
        nargs="?",
        const="best",
        choices=["best", "weibull", "lognormal"],
        help="add a smooth curve; with it, --at may lie beyond the time watched",
    )
    p.add_argument("--after", type=float, help="begin the curves at this moment, for rows that got that far")
    p.add_argument("--where", help="only rows where this formula holds")

    p = command(
        "accept-rows", "Use a table although some of its old test rows were not found again, and say why"
    )
    p.add_argument("table")
    p.add_argument("reason", help="why its rows can be used; it is kept in the log of the project")

    p = command("split", "Set test rows aside and make validation folds")
    p.add_argument("table")
    p.add_argument(
        "--strategy", choices=STRATEGIES, help="how the test rows are chosen (default: what fits the columns)"
    )
    p.add_argument(
        "--folds", type=int, help="folds, or starts of a forecast (default: 5, or up to 10 for a forecast)"
    )
    p.add_argument("--test-size", type=float, default=0.2, help="share of rows to set aside (default: 0.2)")
    p.add_argument(
        "--seed",
        type=int,
        default=42,
        help="start of the random numbers: the same seed gives the same result (default: 42)",
    )
    p.add_argument(
        "--positive",
        help="with two classes: the one to predict the probability of; survival: the value that means it happened",
    )
    p.add_argument(
        "--ended-by",
        type=_names,
        metavar="a,b",
        help=ENDED_BY,
    )
    p.add_argument(
        "--keep",
        metavar="TABLE",
        help="keep the test rows of another table with the same rows, such as an older version of the file",
    )
    p.add_argument(
        "--move-fills",
        action="store_true",
        help="undo blanks filled from all rows and let the preparation fill them from training rows",
    )
    group = p.add_argument_group("forecasting projects")
    group.add_argument(
        "--horizon", type=int, help="how many periods to forecast: with --every hour, 24 is one day"
    )
    group.add_argument(
        "--every", choices=EVERY, help="length of a period (default: the usual gap between the dates)"
    )
    group.add_argument(
        "--combine", type=_average, choices=COMBINE, help="how to join several rows of one period"
    )
    group.add_argument("--gaps", choices=["missing", "zero"], default="missing", help="periods without rows")
    group.add_argument(
        "--season",
        help="periods in a season, or in two, such as 24,168; 1 for none (default: from the period)",
    )
    group.add_argument("--step", type=int, help="periods between two starts (default: found)")
    group.add_argument("--delay", type=int, default=0, help="how many periods late the data arrives")
    group.add_argument(
        "--level", type=float, help="share of values the range should hold, 0.5 to 0.95 (default: 0.8)"
    )
    group.add_argument(
        "--events", metavar="FILE", help="holidays and other days, one per line: 2024-12-25 Christmas"
    )
    group.add_argument("--before-events", type=int, default=0, help="count this many days before each")
    group.add_argument("--after-events", type=int, default=0, help="count this many days after each")
    group.add_argument(
        "--levels", type=_names, metavar="a,b", help="also show totals by these columns, such as region,shop"
    )

    p = command("prepare", "Show what preparation settings would do to each column, without training")
    p.add_argument("model", choices=[m for m in MODELS if m != "baseline"])
    p.add_argument(
        "--prep", action="append", default=[], type=_pair, metavar="name=value", help="or column:name=value"
    )
    p.add_argument("--auto-prep", action="store_true", help="let the training rows decide for each column")
    p.add_argument("--prep-from", metavar="NAME", help="start from a saved preparation, such as customers@3")
    p.add_argument(
        "--feature",
        action="append",
        default=None,
        dest="features",
        help="use only this column; can be given more than once",
    )

    command("target", "Show a target of numbers as it is and on other scales, and whether one may help")

    p = command("train", "Train a model, or find good settings with --search or --grid")
    p.add_argument("model", nargs="?", choices=list(dict.fromkeys([*MODELS, *FORECASTERS, "auto"])))
    p.add_argument(
        "--from-trial",
        metavar="RUN:TRIAL",
        help="train one trial of an earlier run as a model of its own, such as 12:7; everything else stays as it was",
    )
    p.add_argument(
        "--param",
        action="append",
        default=[],
        type=_pair,
        metavar="name=value",
        help="a setting of the model; can be given more than once",
    )
    p.add_argument(
        "--grid",
        action="append",
        default=[],
        type=_pair,
        metavar="name=v1,v2",
        help="try every combination; prep.groups=0,4 tries preparation settings",
    )
    p.add_argument(
        "--stop-weak",
        action="store_true",
        default=None,
        help="stop weak trials after the first fold; a search does so by itself from 10,000 rows",
    )
    p.add_argument(
        "--advice-from",
        metavar="RUN",
        help="the run whose advice on training this one follows; its reason is kept with the new run",
    )
    p.add_argument(
        "--beside",
        action="append",
        default=[],
        metavar="WHAT",
        help="compare with this on the same rows, trained first if needed: tree (a boosted tree), weights (with --smote), a run, or network@1",
    )
    hunt = p.add_argument_group("search", "try settings that the app picks, and learn from each trial")
    hunt.add_argument("--search", action="store_true", help="search; the options below and `auto` do so too")
    hunt.add_argument(
        "--continue",
        dest="continue_from",
        metavar="RUN",
        help="go on with the search of a run, or with a file that `runs` names after a search was cut off; --trials "
        "(default: what was left, or 20) and --minutes say how much more, --range tries other values",
    )
    hunt.add_argument("--trials", type=int, help="at most this many (default: 40, or 60 with auto)")
    hunt.add_argument(
        "--minutes", type=float, help="when the model has to be ready; trials that still run are stopped"
    )
    hunt.add_argument(
        "--trial-seconds", type=float, help="stop a trial whose folds together take longer than this"
    )
    hunt.add_argument(
        "--no-better",
        type=int,
        metavar="TRIALS",
        help="end the search after this many trials without a better one, such as 30",
    )
    hunt.add_argument(
        "--start-from",
        metavar="RUN",
        help="try the best settings of an earlier run first, up to 5 for each kind of model",
    )
    hunt.add_argument(
        "--range",
        action="append",
        default=[],
        type=_pair,
        metavar="name=low..high",
        help="try only the settings named like this; name=a,b,c tries just these values",
    )
    hunt.add_argument(
        "--models", type=lambda text: text.split(","), help="with auto: the kinds to try, a,b,c"
    )
    hunt.add_argument("--search-from", metavar="NAME", help="start from saved values to try, such as wide@2")
    hunt.add_argument("--stack", action="store_true", help="with auto: also try the best ones together")
    hunt.add_argument(
        "--together",
        type=int,
        metavar="TRIALS",
        help="with one kind of model: also try so many of the best trials together, each with a learned share: 2 to 10",
    )
    hunt.add_argument(
        "--prefer",
        choices=["score", "fast"],
        help="fast: take the fastest trial that is about as good as the best one (score)",
    )
    p.add_argument(
        "--prep", action="append", default=[], type=_pair, metavar="name=value", help="or column:name=value"
    )
    p.add_argument("--auto-prep", action="store_true", help="let the training rows decide for each column")
    p.add_argument("--prep-from", metavar="NAME", help="start from a saved preparation, such as customers@3")
    p.add_argument(
        "--feature",
        action="append",
        default=None,
        dest="features",
        help="use only this column; can be given more than once",
    )
    p.add_argument("--metric", help="the score to choose by; `metric list` shows them all")
    p.add_argument(
        "--target-scale",
        choices=SCALES,
        help="learn a target of numbers on another scale: log for a long tail above 0, both_sides with zeros or values "
        "below 0, share between 0 and 1, lists for only the differences within each list (--within). --grid "
        "target.scale=none,log tries both",
    )
    p.add_argument(
        "--within",
        type=_names,
        metavar="a,b",
        help="put rows in order within the lists that these columns name, such as the products of one search: adds scores "
        "within lists and the place of each row. Survival projects: also compare rows only within these groups",
    )
    p.add_argument(
        "--top", type=int, metavar="N", help="how many first places of each list count for its scores (5)"
    )
    p.add_argument(
        "--answer-range",
        metavar="PERCENT",
        help="how many of the real values should lie in the range around a predicted number: 50 to 99, or off (80). For "
        "outcomes: how often the likely classes should hold the real one (off)",
    )
    p.add_argument(
        "--answer-range-width",
        choices=WIDTHS,
        help="row: rows that are hard to predict get a wider range (usual); same: all get the same",
    )
    p.add_argument(
        "--answer",
        choices=ANSWERS,
        help="what the answers stand for: average (sums are right; usual for rmse and r2) or middle",
    )
    p.add_argument(
        "--log-target", action="store_true", help="for forecasts: learn the logarithm of 1 + the value"
    )
    p.add_argument(
        "--threshold",
        type=_value,
        help="from which chance the answer is yes: a number, or best: the best one for the chosen score "
        "(default: 0.5, or where the weights of the outcomes balance). With three or more classes, cheapest: the class "
        "whose mistakes should cost least",
    )
    p.add_argument(
        "--handle",
        metavar="SHARE",
        help="how many rows you can look at, such as 20/1000: the answer is yes for about as many",
    )
    p.add_argument(
        "--calibrate",
        choices=CALIBRATE,
        default="auto",
        help="make chances real shares again; auto: when outcomes were weighted",
    )
    p.add_argument(
        "--direction",
        action="append",
        default=[],
        metavar="COLUMN=WAY",
        help="a column that may push the answer only `up` or only `down`, such as price=down; may be repeated",
    )
    p.add_argument(
        "--meaning",
        action="append",
        default=[],
        metavar="COLUMN=WAY",
        help="how this model reads a column: `labels`, `steps`, `place` (1, 2, 3 as one number) or `number`; or `off` "
        "for all of them. Left out, it follows what was said with `names`",
    )
    p.add_argument(
        "--smote",
        nargs="?",
        const="100%",
        metavar="SHARE",
        help="add made-up rows of a rare outcome while learning, up to this share of the most common one (default: 100%%)",
    )
    p.add_argument(
        "--neighbours", type=int, default=5, help="with --smote: how many neighbours a row looks at"
    )
    weights = p.add_mutually_exclusive_group()
    weights.add_argument(
        "--no-weight",
        action="store_true",
        help="learn as if every row counted the same; the scores still use the column with the role weight",
    )
    weights.add_argument(
        "--with-weight",
        action="store_true",
        help="learn with the weights, also from a list that was checked, where that is not the usual way",
    )
    p.add_argument(
        "--seeds",
        type=int,
        default=1,
        metavar="N",
        help="LightGBM, XGBoost and CatBoost: average N models with other seeds (2 to 20); takes N times as long",
    )
    p.add_argument(
        "--seed",
        type=int,
        default=42,
        help="start of the random numbers: the same seed gives the same result (default: 42)",
    )
    p.add_argument("--threads", type=int, help="processor cores to use")
    p.add_argument("--label", default="", help="a name for the run")
    group = p.add_argument_group("survival projects")
    group.add_argument("--at", type=float, help="the time that chances are about, such as 365")

    for name, task, text in (
        ("groups", "clustering", "Put similar rows together. No target is needed"),
        ("unusual", "anomaly", "Find the most unusual rows. No target is needed"),
    ):
        p = command(name, text)
        p.add_argument("table")
        methods = [k for k, m in PATTERNS.items() if m["task"] == task]
        p.add_argument("--method", choices=methods, default=methods[0], help="how it is worked out")
        if name == "groups":
            p.add_argument("--groups", type=int, help="how many (default: 2 to 10 are tried)")
            p.add_argument(
                "--metric",
                choices=["silhouette", "davies_bouldin", "calinski_harabasz", "bic"],
                help="which score chooses how many",
            )
        else:
            many = p.add_mutually_exclusive_group()
            many.add_argument(
                "--handle", metavar="ROWS/OF", help="how many rows you can check (default: 10/1000)"
            )
            many.add_argument("--share", type=float, help="the same as a share, such as 0.01")
            p.add_argument(
                "--known",
                metavar="COLUMN=VALUE",
                help="known cases, to see how many are found, such as fraud=1",
            )
            p.add_argument(
                "--rest-checked", action="store_true", help="all other rows were checked too, and are fine"
            )
            p.add_argument(
                "--param",
                action="append",
                default=[],
                type=_pair,
                metavar="name=value",
                help="a setting of the model; can be given more than once",
            )
        p.add_argument(
            "--prep",
            action="append",
            default=[],
            type=_pair,
            metavar="name=value",
            help="a setting of the preparation; can be given more than once",
        )
        p.add_argument(
            "--feature",
            action="append",
            default=None,
            dest="features",
            help="use only this column; can be given more than once",
        )
        p.add_argument(
            "--no-weight",
            action="store_true",
            help="count every row the same, also with a column of the role weight",
        )
        p.add_argument(
            "--seed",
            type=int,
            default=42,
            help="start of the random numbers: the same seed gives the same result (default: 42)",
        )
        p.add_argument("--threads", type=int, help="processor cores to use")
        p.add_argument("--label", default="", help="a name for the run")
        p.add_argument("--save", metavar="NAME", help="also keep the rows with their answer as a table")

    p = command("unusual-side-by-side", "What two or three searches for unusual rows agree on")
    p.add_argument("runs", nargs="+")
    p = command("make-list", "Write flagged rows and random others to a file, for a person to check")
    p.add_argument("run")
    p.add_argument(
        "--rows", type=int, help="flagged rows, the most unusual first; all, at most 500, if left out"
    )
    p.add_argument("--others", type=float, default=0.2, help="random rows, as a share of the flagged ones")
    p.add_argument(
        "--seed",
        type=int,
        default=42,
        help="start of the random numbers: the same seed gives the same result (default: 42)",
    )
    p.add_argument("--file", help="name of a new .csv or .xlsx file in the exports folder")
    p.add_argument(
        "--kind",
        choices=("csv", "xlsx"),
        help="kind of file; xlsx, if left out. csv is for other programs: a spreadsheet can run its texts as formulas",
    )
    p = command("lists", "Lists that were made to be checked, and what was found on them")
    p.add_argument("run", nargs="?")
    p = command("read-list", "Take a checked list back, as a table with the verdict as target")
    p.add_argument("number")
    p.add_argument("path", metavar="FILE", help="the checked file, or a table that holds it")
    p.add_argument("--name", help="name of the new table")
    p.add_argument("--judge", default="", help="who checked the rows")
    p = command("name-groups", "Give groups a name. It goes along into answers, versions and exports")
    p.add_argument("run")
    p.add_argument("names", nargs="*", type=_pair, metavar="NUMBER=NAME", help='such as 2="big spenders"')
    p.add_argument(
        "--note",
        action="append",
        default=[],
        type=_pair,
        metavar="NUMBER=TEXT",
        help="a sentence about a group; can be given more than once",
    )
    p.add_argument(
        "--offered", action="store_true", help="take the names of the earlier groups they resemble"
    )

    metric = sub.add_parser("metric", help="List scores, and make your own: costs, a formula or Python")
    actions = metric.add_subparsers(dest="action", required=True, metavar="action")
    command("list", "List the scores that fit this project, and your own", actions)
    p = command("add", "Make a score of your own and work it out for the runs there are", actions)
    p.add_argument("name")
    costs = p.add_argument_group("what mistakes cost")
    for cost, text in COSTS.items():
        costs.add_argument(f"--{cost.replace('_', '-')}", type=float, metavar="COST", help=text)
    costs.add_argument(
        *("--class", "--pair"),
        action="append",
        default=[],
        type=_pair,
        dest="classes",
        metavar="REAL=COST",
        help="three or more classes: cost of missing a class, or of one mix-up as REAL:SAID=COST",
    )
    other = p.add_argument_group("or a formula, or Python")
    other.add_argument("--formula", help='such as "mean(abs(actual - predicted))"')
    other.add_argument("--function", help="a function in metrics.py in the project folder")
    other.add_argument("--higher", action="store_true", help="a higher score is better")
    other.add_argument("--chances", action="store_true", help="Python: give it chances, not answers")
    other.add_argument("--allow-code", action="store_true", help="I have read metrics.py; let it run here")
    p = command("remove", "Take a score of your own off the list", actions)
    p.add_argument("name")
    command("score", "Work out all scores for earlier runs that do not have them", actions)
    command("code", "Show metrics.py and whether it may run here", actions)
    command("allow", "Let metrics.py run on this computer, after you have read it", actions)

    models = sub.add_parser("models", help="The pretrained forecaster: download it once, look, remove")
    actions = models.add_subparsers(dest="action", required=True, metavar="action")
    command("list", "Say which pretrained models are on this computer", actions, project=False)
    p = command("get", "Download a pretrained model, after a yes", actions, project=False)
    p.add_argument("name", nargs="?", default="chronos-3-synth-tiny")
    p.add_argument("--yes", action="store_true", help="agree to the download without being asked")
    p = command("add", "Use a file that you downloaded in another way", actions, project=False)
    p.add_argument("file", type=Path)
    p = command("remove", "Delete the pretrained model from this computer", actions, project=False)
    p.add_argument("name", nargs="?", default="chronos-3-synth-tiny")
    command("licence", "Show the licence of the pretrained model", actions, project=False)

    network = sub.add_parser("network", help="Networks of your own: start from a ready-made one, check, save")
    actions = network.add_subparsers(dest="action", required=True, metavar="action")
    command("list", "List the networks of this project, the ready-made ones and the blocks", actions)
    p = command("start", "Save a ready-made network under a name of your own", actions)
    p.add_argument("template")
    p.add_argument("name")
    p = command("show", "Write a network as JSON, to change it with an editor", actions)
    p.add_argument("network", help="name, or name@version")
    p = command("check", "Show the layers, their sizes, and what to change before training", actions)
    p.add_argument("network")
    p = command("save", "Save a JSON file as the next version of a network", actions)
    p.add_argument("name")
    p.add_argument("file", type=Path)
    p.add_argument("--note", default="", help="what is new in this version")
    p = command("code", "Write a network as PyTorch code", actions)
    p.add_argument("network")
    p = command("delete", "Delete all versions of a network. Runs keep their copy", actions)
    p.add_argument("name")
    p.add_argument("--yes", action="store_true", help="do not ask")

    own = sub.add_parser(
        "saved",
        help="What you keep for all projects: fixes, preparations, summaries, values to try, network blocks and reports",
    )
    actions = own.add_subparsers(dest="action", required=True, metavar="action")
    kinds = ["fixes", "preparation", "search", "block", "report", "summary"]

    def saved_command(name: str, help: str, kind: bool = True) -> argparse.ArgumentParser:
        p = command(name, help, actions, project=False)
        if kind:
            p.add_argument("kind", choices=kinds)
            p.add_argument("name", help="name, or name@version" if name in ("show", "file") else None)
        return p

    p = saved_command("list", "List what is saved", kind=False)
    p.add_argument("--kind", choices=kinds, help="only this kind")
    p = saved_command("show", "Show what one holds, the columns it needs and values that were typed into it")
    p = saved_command("file", "Write one to a file, for another computer")
    p.add_argument("out", type=Path)
    p.add_argument("--replace", action="store_true", help=REPLACE.removeprefix("with --out: "))
    p = saved_command("add", "Add a file from another computer", kind=False)
    p.add_argument("file", type=Path)
    p.add_argument("--name", help="another name than the one in the file")
    p = saved_command("delete", "Delete all versions. Projects that use it keep their copy")
    p.add_argument("--yes", action="store_true", help="do not ask")

    def keep_options(p: argparse.ArgumentParser) -> None:
        p.add_argument("--note", default="", help="what it is for, or what is new")
        p.add_argument(
            "--yes", action="store_true", help="keep values from the table too, after you saw them"
        )

    p = command("fixes", "Save fixes and new columns of a table for all projects", actions)
    p.add_argument("name")
    p.add_argument("table")
    p.add_argument("--only", metavar="1,3", help="only the fixes with these numbers; default: all")
    keep_options(p)
    p = command("preparation", "Save the preparation of a table for all projects", actions)
    p.add_argument("name")
    p.add_argument("table")
    keep_options(p)
    p = command("summary", "Save a summary in DuckDB SQL for all projects", actions)
    p.add_argument("name")
    p.add_argument("table", help="a table with the columns that it reads")
    p.add_argument("sql", help="such as 'max(hb) - min(hb)'")
    keep_options(p)
    p = command("search", "Save the values that a run tried for all projects", actions)
    p.add_argument("name")
    p.add_argument("run", help="a run that was trained with --search")
    keep_options(p)
    p = command(
        "report", "Save the open report as a pattern for other projects, without its numbers", actions
    )
    p.add_argument("name")
    p.add_argument(
        "--with-texts",
        action="store_true",
        help="also titles and texts that hold a number or a label of a table; without it they stay behind",
    )
    keep_options(p)
    p = command("use", "Put a copy of saved fixes behind those of a table", actions)
    p.add_argument("name", help="name, or name@version")
    p.add_argument("table")
    p.add_argument(
        "--column",
        action="append",
        default=[],
        type=_pair,
        metavar="NEEDED=HERE",
        help="what a column is called in this table, or what a new one is to be called",
    )
    p.add_argument("--instead", action="store_true", help="replace the ones that came from it before")
    p.add_argument("--try", dest="only_try", action="store_true", help="only show what some rows become")

    plan = sub.add_parser(
        "corrections", help="Correct a forecast by hand, and see later if that made it better"
    )
    actions = plan.add_subparsers(dest="action", required=True, metavar="action")
    p = command("list", "List the kept forecasts, and how their corrections did", actions)
    p = command("keep", "Make a forecast and keep it, so that it can be corrected", actions)
    p.add_argument("source", help="table or file with the history")
    which = p.add_mutually_exclusive_group(required=True)
    which.add_argument("--run", help="number of the run")
    which.add_argument("--model", help="name@version or name@production")
    file_options(p)
    p = command("show", "Show a kept forecast with your numbers", actions)
    p.add_argument("forecast")
    p.add_argument("--series", help="one series")
    p = command("set", "Put your number in the place of one forecast value", actions)
    p.add_argument("forecast")
    p.add_argument("time", help="the period, such as 2024-05-01")
    p.add_argument("value", help='your number, or "none" to take a correction back')
    p.add_argument("--series", help="one series")
    p.add_argument("--reason", default="", help="why, for the record")
    p.add_argument("--by", required=True, help="your name")
    p = command("write", "Write it as a CSV file with a column your_number, to fill in with Excel", actions)
    p.add_argument("forecast")
    p.add_argument("--out", type=Path, help="file to write to")
    p.add_argument("--replace", action="store_true", help=REPLACE)
    p = command("read", "Take over the numbers of the filled-in file", actions)
    p.add_argument("forecast")
    p.add_argument("source")
    p.add_argument("--reason", default="", help="for rows that give none")
    p.add_argument("--by", required=True, help="your name")
    file_options(p)
    p = command("compare", "Compare it with what happened: the history again, with the new periods", actions)
    p.add_argument("forecast")
    p.add_argument("source")
    file_options(p)
    p = command("delete", "Delete a kept forecast and its corrections", actions)
    p.add_argument("forecast")
    p.add_argument("--yes", action="store_true", help="do not ask")

    p = command("code", "Show or allow the project's own Python: steps.py and metrics.py")
    p.add_argument("action", choices=["show", "allow"])
    p.add_argument("file", nargs="?", default="steps.py", help="steps.py, metrics.py or the copy of a run")

    p = command("runs", "List training runs")
    p.add_argument("words", nargs="*", help="only runs with these words in their name, tags or note")
    p.add_argument("--tag", help="only runs with this tag")
    p.add_argument("--stars", action="store_true", help="only favourites")
    p.add_argument("--hidden", action="store_true", help="also those that were put out of sight")
    p = command("note", "Write a note about a run, or show it")
    p.add_argument("run")
    p.add_argument("text", nargs="?", help='the note; "" removes it')
    p.add_argument("--name", help='takes the place of the label; "" gives the label back')
    p.add_argument("--tag", action="append", default=[], help="add a tag; can be given more than once")
    p.add_argument("--untag", action="append", default=[], metavar="TAG", help="take a tag away")
    p.add_argument("--star", action=argparse.BooleanOptionalAction, help="mark it as a favourite")
    p.add_argument("--hide", action=argparse.BooleanOptionalAction, help="put it out of sight in the list")
    p = command("compare", "Compare runs fold by fold")
    p.add_argument("runs", nargs="+")
    p.add_argument("--metric", help="the score to compare by (default: as trained)")
    p.add_argument(
        "--detail", action="store_true", help="two runs: what was set otherwise, and errors in common"
    )
    p.add_argument(
        "--matters",
        type=float,
        help="the smallest difference that is worth something, in the unit of the score",
    )
    p = command("weak", "Look for groups of rows for which a run could be put right")
    p.add_argument("run")
    p.add_argument("--smallest", type=int, default=50, help="rows a group needs in each half (default: 50)")
    p.add_argument("--columns", nargs="+", help="only groups of these columns (default: all)")
    p.add_argument(
        "--seed",
        type=int,
        default=42,
        help="start of the random numbers: the same seed gives the same result (default: 42)",
    )
    p.add_argument("--again", action="store_true", help="work it out anew, even if it is kept")
    p = command("try-step", "Try the rule for categories without rows on steps that are known")
    p.add_argument("run")
    p.add_argument("column", help="a column with steps in an order")
    p = command("more-rows", "Would more rows help? Learn again from parts of the rows and compare")
    p.add_argument("run")
    p.add_argument(
        "--seed",
        type=int,
        default=42,
        help="start of the random numbers: the same seed gives the same result (default: 42)",
    )
    p.add_argument("--again", action="store_true", help="work it out anew, even if it is kept")
    p = command("answer-rules", "Rules that answers must meet: check a run, or set them for a table")
    p.add_argument("run", nargs="?", help="the run to check against the rules of its table")
    p.add_argument("--table", help="with a file: the table whose rules are set")
    p.add_argument(
        "--file", help='JSON with all rules, such as [{"when": "age < 18", "answer": "no", "share": 95}]'
    )
    p = command("slices", "Show the scores of a run for each value of a column")
    p.add_argument("run")
    p.add_argument("column")
    p = command("errors", "Show the validation rows that a run got most wrong")
    p.add_argument("run")
    p.add_argument("--rows", type=int, default=10, help="how many (default: 10)")
    p = command("evaluate", "Score a run on the test rows. This is recorded")
    p.add_argument("run")
    p.add_argument(
        "--by",
        default=os.environ.get("USER", os.environ.get("USERNAME", "")),
        help="your name, for the record (default: your name on this computer)",
    )
    p = command("prepared", "Show or save the table that a model gets, after the preparation")
    p.add_argument("run")
    p.add_argument("--out", help="write all learning rows to this .csv or .parquet file")
    p.add_argument("--rows", type=int, default=10, help="rows to show (default 10)")
    p.add_argument("--member", help="for a stack: which of its models, such as lightgbm")
    p = command("explain", "Show why a run gives its predictions, over many rows or for one")
    p.add_argument("run", help="run number, or a registered model such as churn@2")
    which = p.add_mutually_exclusive_group()
    which.add_argument("--id", help="value in the id column")
    which.add_argument("--row", type=int, help="row number; 1 is the first data row")
    p.add_argument("--table", help="table with the row (default: the one the run learned from)")
    p.add_argument("--class", dest="outcome", help="class to explain, with three or more classes")
    p.add_argument("--out", help="write the SHAP values of all rows to this .csv or .parquet file")
    p.add_argument("--replace", action="store_true", help=REPLACE)
    p = command("try", "Change values of a row by hand and see what the model says then")
    p.add_argument("run", help="run number, or a registered model such as churn@2")
    which = p.add_mutually_exclusive_group()
    which.add_argument("--id", help="start from the row with this id (default: a typical row)")
    which.add_argument("--row", type=int, help="or from this row number; 1 is the first data row")
    p.add_argument(
        "--set", action="append", default=[], metavar="COLUMN=VALUE", help="nothing after = is a blank"
    )
    p.add_argument("--class", dest="outcome", help="class to follow, with three or more classes")
    p = command("backtest", "Show what a forecasting run said for each window beside what happened")
    p.add_argument("run")
    p.add_argument("--series", help="one series")
    p = command("pattern", "Show the trend, season and autocorrelation of a number over time")
    p.add_argument("table")
    p.add_argument("value")
    p.add_argument("time")
    p.add_argument("--group", help="column that names the series")
    p.add_argument("--series", help="one series (default: all together)")
    p.add_argument("--every", choices=EVERY, help="put the rows of each period together")
    p.add_argument(
        "--combine",
        type=_average,
        choices=COMBINE,
        default="mean",
        help="how the numbers of a period become one (default: mean)",
    )
    p.add_argument(
        "--gaps",
        choices=["missing", "zero"],
        default="missing",
        help="periods without a row stay missing, or count as zero",
    )
    p.add_argument("--where", help="only rows for which this formula is true")
    p = command("limit", "Show what a model would find if you can handle so many rows")
    p.add_argument("run")
    p.add_argument("--handle", metavar="SHARE", help="such as 10/1000 or 1%% (default: as trained, or 1%%)")
    p.add_argument("--threshold", type=float, help="or the chance from which the answer is yes")
    p = command("importance", "Show what a run relies on, measured in several ways")
    p.add_argument("run")
    p.add_argument("--add", action="store_true", help=TO_REPORT)
    p = command("curves", "Show what each column adds, for a model with one curve per column")
    p.add_argument("run")
    p.add_argument("--outcome", help="with three or more classes: the class to follow")
    p = command("effect", "Show how the average prediction changes with one column")
    p.add_argument("run")
    p.add_argument("column")
    p.add_argument("--class", dest="outcome", help="class to follow, with three or more classes")
    p = command("export", "Write a run as a standalone Python project, or a drawn network for other programs")
    p.add_argument("run")
    p.add_argument(
        "--as",
        dest="format",
        choices=["project", "pytorch", "onnx"],
        default="project",
        help="a drawn network also as PyTorch code with its weights, or as an ONNX file",
    )
    p.add_argument("--out", help="folder to write to (default: exports/run-0001 in the project)")
    p.add_argument("--score-table", help="also write the predictions for this table")
    under_way_options(p)
    p.add_argument("--contract", help="TOML file with the data contract")
    p.add_argument(
        "--output",
        choices=OUTPUTS,
        default="label",
        help="range adds the two ends of the range around a predicted number",
    )

    p = command("score", "Score a file with a run, a registered model or a bundle")
    source = p.add_mutually_exclusive_group(required=True)
    source.add_argument("--run", help="number of the run")
    source.add_argument("--model", help="name@version, name@production, or a bundle file or folder")
    p.add_argument(
        "--in",
        dest="source",
        help="CSV, Excel or Parquet file, a Parquet folder or pattern, or a table of the project",
    )
    _tables_option(p)
    p.add_argument(
        "--inbox",
        metavar="FOLDER",
        help="wait for subfolders with a file for every table, such as patients.csv and visits.csv, and score each "
        "one once; --out is then a folder",
    )
    p.add_argument("--once", action="store_true", help="with --inbox: score what is there, then stop")
    p.add_argument(
        "--settle",
        type=float,
        default=10,
        metavar="SECONDS",
        help="with --inbox: how long the files of a folder must stay the same before they are read (default 10)",
    )
    p.add_argument("--out", required=True, help=".csv or .parquet file")
    p.add_argument("--replace", action="store_true", help=REPLACE)
    p.add_argument(
        "--output",
        choices=OUTPUTS,
        default="label",
        help="range adds the two ends of the range around a predicted number",
    )
    p.add_argument("--example", "--contract", dest="contract", help="example of the expected output file")
    p.add_argument("--reasons", type=int, default=0, help="add this many columns with the largest pushes")
    under_way_options(p)
    p.add_argument(
        "--with-ids",
        action="store_true",
        help="put columns that name the rows, such as customer_id, in front",
    )
    p.add_argument(
        "--plan",
        action="append",
        default=[],
        type=_pair,
        metavar="column=value",
        help="forecasts: another value for a column known in advance",
    )
    text = "score the good rows, and write those with a value that does not fit to this .csv file, with the reason"
    p.add_argument("--rejects", metavar="FILE", help=f"{text} (default: one bad row refuses the file)")
    p.add_argument("--data-contract", help="TOML contract the input must pass first")
    _rename_option(p)
    p.add_argument("--run-key", help="repeat the same key safely: finished work is not redone")
    watch_option(p)
    file_options(p)
    p.add_argument(
        "--allow-code",
        action="store_true",
        help="run Python code that came with the model; only for models from people you trust",
    )

    p = command("stream", "Score JSON lines from a growing file or standard input")
    p.add_argument("--model", required=True, help="name@version or name@production")
    p.add_argument(
        "--in",
        dest="source",
        default="-",
        help='JSONL file, a pattern such as "events-*.jsonl" for a new file per day, or - for standard input',
    )
    p.add_argument("--out", required=True, help="file for the answers, one JSON line each")
    p.add_argument("--rejects", help="file for records that cannot be scored (default: OUT.rejects.jsonl)")
    p.add_argument("--checkpoint", help="where the position is kept (default: OUT.checkpoint.json)")
    p.add_argument("--once", action="store_true", help="stop at the end of the file")
    text = (
        "fill blanks from the other rows of a batch, for a history in order; answers then depend on the batch"
    )
    p.add_argument("--fill-from-batch", action="store_true", help=text)
    under_way_options(p)
    watch_option(p)
    p.add_argument(
        "--allow-code",
        action="store_true",
        help="run Python code that came with the model; only for models from people you trust",
    )

    p = command("check", "Check a file against a data contract", project=False)
    p.add_argument("file")
    p.add_argument("--contract", required=True, help="TOML file with the data contract")
    file_options(p)
    p = command("contract", "Print a starting data contract for a table")
    p.add_argument("table")

    p = command("drift", "Compare new rows with a model's training data, or check a forecaster's accuracy")
    p.add_argument("--model", required=True, help="name@version or name@production")
    p.add_argument("--in", dest="source", help="table or file with the new rows")
    _tables_option(p)
    p.add_argument(
        "--warn",
        type=float,
        default=0.1,
        help="the shift (PSI) from which a column gets a warning (default: 0.1)",
    )
    p.add_argument(
        "--alert",
        type=float,
        default=0.25,
        help="the shift (PSI) from which a column counts as changed (default: 0.25)",
    )
    p.add_argument(
        "--min-rows", type=int, default=1000, help="with fewer rows there is no verdict (default: 1000)"
    )
    p.add_argument("--allow-code", action="store_true", help="for a packaged model with its own steps.py")
    _rename_option(p)
    file_options(p)
    p = command("live", "Show drift and accuracy over time of a model that is watched")
    p.add_argument("--model", required=True, help="name@version or name@production")
    p.add_argument("--every", choices=["day", "week", "month"], help="show one line per day, week or month")
    p.add_argument(
        "--warn",
        type=float,
        default=0.1,
        help="the shift (PSI) from which a column gets a warning (default: 0.1)",
    )
    p.add_argument(
        "--alert",
        type=float,
        default=0.25,
        help="the shift (PSI) from which a column counts as changed (default: 0.25)",
    )
    p.add_argument(
        "--min-rows", type=int, default=1000, help="with fewer rows there is no verdict (default: 1000)"
    )
    p.add_argument("--outcomes", help="first add what really happened, from this table or file")
    p.add_argument("--key", help="column with the ids in the outcomes (default: the id column of the model)")
    p.add_argument("--actual", help="column with the real outcome (default: the target)")
    p.add_argument("--time", help="for the time until something happens: column with how long it took")
    p.add_argument("--asked-on", metavar="DAY", help=ASKED_ON)
    p.add_argument(
        "--complete-until",
        dest="complete",
        metavar="DAY",
        help="for the time until something happens: the day up to which the outcomes are complete, such as 2025-01-31",
    )
    p.add_argument(
        "--unit", choices=["hours", "days", "weeks", "months", "years"], help="what that time is counted in"
    )
    p.add_argument(
        "--arrive",
        choices=["all", "random", "some"],
        help="say how outcomes arrive: for all rows sooner or later (usual), for rows picked at random, or for some rows",
    )
    p.add_argument(
        "--silence",
        choices=["ask", "no", "unknown"],
        help="what it means when nothing is heard: ask (usual), no (it did not happen) or unknown",
    )
    p.add_argument("--after", type=int, metavar="DAYS", help="how long to wait before that (usual: 30)")
    p.add_argument(
        "--on-alert",
        metavar="COMMAND",
        help='start this once per alert, with the verdict as JSON on its standard input, such as "python tell.py"',
    )
    p.add_argument(
        "--quiet-days", type=int, metavar="DAYS", help="also an alert when nobody asked the model for so long"
    )
    text = "delete what was recorded more than so many days ago, for all versions; it cannot be brought back"
    p.add_argument("--forget", type=int, metavar="DAYS", help=text)
    text = "from now on keep the record of this model so many days, or always; what is older goes now and cannot be brought back"
    p.add_argument("--keep", type=_days, metavar="DAYS", help=text)
    p.add_argument("--collect", metavar="FOLDER", help="first bring in a record kept on another computer")
    file_options(p)
    p = command("summary", "The whole result of a run in words, for you or for the report")
    p.add_argument("run")
    p.add_argument("--add", action="store_true", help="put it in the report")
    p.add_argument("--comment", default="", help="with --add: your comment on it")
    p.add_argument(
        "--parts",
        nargs="+",
        choices=summary.PARTS,
        help="only these parts; the verdict and cautions always show",
    )

    p = command("report", "Show what is in the report, or write it as one HTML file")
    p.add_argument(
        "do",
        nargs="?",
        choices=report_words.DOES,
        metavar="WHAT",
        help="what to do with it: " + "; ".join(f"{k}: {v}" for k, v in report_words.DOES.items()),
    )
    p.add_argument("words", nargs="*", metavar="WORDS", help="the text, numbers, title or folder for it")
    p.add_argument("--level", type=int, choices=(1, 2), default=1, help="with heading: its level")
    p.add_argument("--after", metavar="REF", help="with heading and text: the number or letter it follows")
    p.add_argument("--change", metavar="REF", help="with heading and text: the letter of the one to replace")
    p.add_argument("--empty", action="store_true", help="with copy: a new report without results")
    p.add_argument(
        "--table",
        action="append",
        default=[],
        type=_pair,
        metavar="THERE=HERE",
        help="with from: which table takes the place of which, where the names differ",
    )
    p.add_argument("--of", metavar="TITLE", help="work on this report, and leave the open one as it is")
    p.add_argument("--length", choices=("short", "paper"), help="with methods: how much it says; saved")
    p.add_argument("--leave-out", nargs="*", metavar="PART", help="with methods: parts to leave out; saved")
    p.add_argument(
        "--former-numbers",
        choices=("show", "hide"),
        help="list the numbers from before an update in the file",
    )
    p.add_argument("--out", metavar="FILE", help="write the report to this .html file, as in the workbench")
    p.add_argument("--replace", action="store_true", help=REPLACE)
    p.add_argument("--title", help="change the title")
    p.add_argument("--summary", help="change the summary at the top")
    p.add_argument(
        "--order",
        metavar="2,1,3",
        type=_refs,
        help="change the order: the numbers and letters as they are now",
    )
    for flag, what in (
        ("--single-rows", "values of single rows, in results without a choice so far"),
        ("--small-groups", "groups with few rows, in results without a choice so far"),
        ("--steps", "the values typed in table steps and filters"),
        ("--sql", "the text of SQL queries"),
    ):
        p.add_argument(flag, choices=("hide", "keep"), help=f"{what}; saved for the next time")
    p.add_argument(
        "--style", choices=("plain", "paper"), help="how numbers are written; paper: as journals do"
    )
    p.add_argument(
        "--smallest", metavar="N", type=int, help="the smallest group that is shown (default: 5 rows)"
    )

    p = command(
        "repeat",
        "Work every number of a report out again, from the folder that somebody packed",
        project=False,
    )
    p.add_argument("pack", help="the folder from: ithax-ml report pack")
    p.add_argument("--files", required=True, metavar="FOLDER", help="the folder with the same data files")
    p.add_argument("--keep", metavar="FOLDER", help="keep the project that this makes, in this new folder")

    p = command("lineage", "Trace a prediction file back to its training data")
    p.add_argument("file")

    model = sub.add_parser("model", help="Register, check, promote and roll back models")
    actions = model.add_subparsers(dest="action", required=True, metavar="action")
    p = command("register", "Package a run as the next version of a model", actions)
    p.add_argument("run")
    p.add_argument("name")
    _card_options(p)
    command("list", "List registered models", actions)
    p = command("verify", "Check that a model or bundle is intact and predicts as it should", actions)
    p.add_argument("model")
    p.add_argument(
        "--allow-code",
        action="store_true",
        help="run Python code that came with the model; only for models from people you trust",
    )
    p = command("card", "Show the card of a version, or complete it", actions)
    p.add_argument("model", help="name@version or name@production")
    _card_options(p)
    text = "Print the description for programmers (OpenAPI): columns, types, answers and a row to try"
    p = command("describe", text, actions)
    p.add_argument("model", help="name@version, name@production, or a bundle file or folder")
    p.add_argument(
        "--allow-code",
        action="store_true",
        help="run Python code that came with the model; only for models from people you trust",
    )
    p = command("check", "Show the promotion gates for a version", actions)
    p.add_argument("model", help="name@version")
    p = command("compare", "Is a version better than the live one, on rows neither learned from?", actions)
    p.add_argument("model", help="name@version")
    p.add_argument("other", nargs="?", help="another version (default: the one in production)")
    p.add_argument("--in", dest="source", help="table or file with outcomes (default: the locked test rows)")
    p.add_argument("--key", help="column with the id of each row (default: as in training)")
    p.add_argument("--actual", help="column with what happened (default: the target)")
    p.add_argument(
        "--by",
        default=os.environ.get("USER", os.environ.get("USERNAME", "")),
        help="your name, for the record (default: your name on this computer)",
    )
    file_options(p)
    p = command("renew", "Train a model again with the rows whose outcome is known by now", actions)
    p.add_argument("model", help="name, or name@version (default: the one in production)")
    p.add_argument("--rows", dest="source", required=True, help="table or file with the ids and the inputs")
    p.add_argument("--key", help="column with the id of each row (default: as in training)")
    p.add_argument(
        "--actual", help="column with what happened; rows where it is blank take it from the record of use"
    )
    p.add_argument("--asked-on", metavar="DAY", help=ASKED_ON)
    p.add_argument("--save", help="name of the table with the old and the new rows")
    p.add_argument(
        "--compare",
        action="store_true",
        help="then compare it with the live version on its locked test rows, which opens them",
    )
    p.add_argument(
        "--by",
        default=os.environ.get("USER", os.environ.get("USERNAME", "")),
        help="your name, for the record (default: your name on this computer)",
    )
    file_options(p)
    p = command("promote", "Make a version the production version", actions)
    p.add_argument("model", help="name@version")
    p.add_argument("--by", required=True, help="your name, for the record")
    p.add_argument("--reason", required=True, help="why, for the record")
    p.add_argument(
        "--waive", action="store_true", help="promote although a check failed; recorded in the audit log"
    )
    text = (
        'the same for this check alone, such as "final evaluation"; any other still stops it. Can be repeated'
    )
    p.add_argument("--waive-check", action="append", metavar="CHECK", help=text)
    _only_from(p)
    p = command("rollback", "Return to an earlier production version", actions)
    p.add_argument("model", help="name")
    p.add_argument("--to", type=int, help="this version, instead of the one that was live before")
    _only_from(p)
    p.add_argument("--by", required=True, help="your name, for the record")
    p.add_argument("--reason", required=True, help="why, for the record")
    p = command("add", "Take in a model file (.lcml) from another project or computer", actions)
    p.add_argument("file", help="the .lcml file")
    p.add_argument("--name", help="another name for it here (default: the name in the file)")
    text = "for a model with its author's Python code (steps.py), once you have read that file"
    p.add_argument("--allow-code", action="store_true", help=text)
    text = "Take a version out of use: services and streams of this project stop answering with it"
    p = command("withdraw", text, actions)
    p.add_argument("model", help="name@version, or name for the version in production")
    _only_from(p)
    p.add_argument("--by", required=True, help="your name, for the record")
    p.add_argument("--reason", required=True, help="why, for the record")
    p = command("putback", "Put a version back into use that was taken out", actions)
    p.add_argument("model", help="name@version")
    p.add_argument("--by", required=True, help="your name, for the record")
    p.add_argument("--reason", required=True, help="why, for the record")
    p = command("package", "Write a version as one .lcml file", actions)
    p.add_argument("model", help="name@version or name@production")
    p.add_argument("--out", required=True, help="file to write to, such as shop.lcml")
    p.add_argument("--replace", action="store_true", help=REPLACE)
    text = "Print what keeps a service or stream running on this computer, also after a restart"
    p = command("autostart", text, actions)
    p.add_argument("model", help="name (goes along with production) or name@version")
    p.add_argument("--stream", action="store_true", help="a stream instead of a service")
    text = (
        "systemd (Linux), task (Windows Task Scheduler) or winsw (Windows service); default: this computer's"
    )
    p.add_argument("--system", choices=SYSTEMS, help=text)
    p.add_argument("--user", help="the user it runs as (default: you)")
    p.add_argument("--by-hand", action="store_true", help="do not start it with the computer")
    p.add_argument("--port", type=int, default=8080, help="port of the service")
    text = (
        "address of the service; 0.0.0.0 lets other computers in, and the text then says where the key goes"
    )
    p.add_argument("--host", default="127.0.0.1", help=text)
    p.add_argument("--certificate", metavar="FILE", help="answer over HTTPS with this certificate (PEM)")
    p.add_argument("--certificate-key", metavar="FILE", help="its private key, if it is not in the same file")
    p.add_argument(
        "--in", dest="source", help='with --stream: the file, or a pattern such as "events-*.jsonl"'
    )
    p.add_argument("--out", help="with --stream: the file for the answers")
    p = command("dockerfile", "Print a Dockerfile that serves a bundle", actions)
    p.add_argument("--model", help="no longer needed: the image can run every model")

    p = command("serve", "Answer prediction requests over HTTP for one model")
    p.add_argument(
        "--model",
        required=True,
        help="name (goes along with production), name@version (never changes), or a bundle file or folder",
    )
    p.add_argument(
        "--host",
        default="127.0.0.1",
        help="address to listen on; 0.0.0.0 lets other computers in and needs ITHAX_ML_API_KEY",
    )
    p.add_argument(
        "--certificate",
        metavar="FILE",
        help="answer over HTTPS with this certificate (PEM, with those above it)",
    )
    p.add_argument(
        "--certificate-key", metavar="FILE", help="its private key (PEM), if it is not in the same file"
    )
    p.add_argument("--port", type=int, default=8080, help="port to listen on (default: 8080)")
    p.add_argument(
        "--allow-code",
        action="store_true",
        help="run Python code that came with the model; only for models from people you trust",
    )
    under_way_options(p)
    watch_option(p)
    command("gpu", "Test whether XGBoost and PyTorch can really train on this machine's GPU", project=False)
    return parser


def _file_options(args: argparse.Namespace) -> dict:
    """Only what was set, so that defaults stay in one place."""
    from .reading import SETTINGS as names

    return {k: v for k in names if (v := getattr(args, k)) is not None}


def _fits(args: argparse.Namespace) -> dict:
    """What to do with values that do not fit the types of the table before."""
    given = {"accept_blanks": args.accept_blanks, "own_types": args.own_type}
    return {k: True if v == ["all"] else v for k, v in given.items() if v}


def _model_path(project: str, reference: str, to_serve: bool = False) -> Path:
    path = Path(reference)
    if path.exists() and (path.is_file() or (path / "manifest.json").is_file()):
        return path
    from . import registry

    return (registry.to_serve if to_serve else registry.resolve)(Store(project), reference)


def _follows(path: Path, reference: str) -> bool:
    """Whether a service goes along with production: for `churn` and `churn@production`, not for `churn@3` or a file."""
    return path.is_dir() and not Path(reference).exists() and not reference.partition("@")[2].isdigit()


def _served(path: Path, reference: str) -> str:
    """Which version answers: a plain name says nothing about it."""
    if not path.name.isdigit() or not path.is_dir():
        return reference
    live = "; it follows production" if _follows(path, reference) else ""
    return f"{path.parent.name} version {int(path.name)}{live}"


def _name_version(reference: str) -> tuple[str, int]:
    name, _, version = reference.partition("@")
    if not version.isdigit():
        raise PipelineError(f"Write the model as name@version, not '{reference}'.", "usage")
    return name, int(version)


DOCKERFILE = """\
# Build with the bundle next to this file:  docker build --build-arg BUNDLE=churn.lcml -t churn .
FROM python:3.13-slim
ARG BUNDLE
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir "ithax-ml==VERSION" && useradd --create-home app
COPY ${BUNDLE} /model.lcml
USER app
EXPOSE 8080
HEALTHCHECK CMD python -c "import urllib.request as u; u.urlopen('http://127.0.0.1:8080/health')"
# Set ITHAX_ML_API_KEY when starting the container. It answers over HTTP, so publish the port to a proxy with HTTPS
# alone, such as with -p 127.0.0.1:8080:8080, or mount a certificate and add --certificate and --certificate-key. The
# check above then needs https:// and context=ssl._create_unverified_context(), with import ssl.
CMD ["ithax-ml", "serve", "--model", "/model.lcml", "--host", "0.0.0.0"]
"""


def run(args: argparse.Namespace) -> tuple[Any, int]:
    """Do what was asked. Returns the result and the exit code."""
    from . import beside, data, registry, related
    from . import rules as table_rules

    name = args.command
    if name == "ui":
        from .api import open_ui

        open_ui(args.workspace, args.root, args.port, not args.no_browser)
        return None, 0
    if name == "mcp":
        return _run_mcp(args), 0
    if name == "models":
        return _run_pretrained(args), 0
    if name == "repeat":
        from . import pack

        found = pack.repeat(args.pack, args.files, args.keep, progress=_say)
        return (found if args.json else pack.in_words(found)), 0 if found["ok"] else 3
    if name == "create":
        store = Store.create(args.path, args.task, args.name)
        called = {"name": n} if (n := store.manifest()["name"]) != store.path.name else {}
        return {"project": str(store.path), **called, "task": args.task}, 0
    if name == "practice":
        from .made_up import start

        store, made = start(args.path)
        return {"project": str(store.path), "made": made, "tables": list(store.manifest()["tables"])}, 0
    if name == "check":
        from .check import check_file

        result = check_file(args.file, args.contract, _file_options(args))
        return result, 3 if result["status"] == "fail" else 0
    if name == "connect":
        return _run_connect(args), 0
    if name == "gpu":
        from .portable import probe_cuda
        from .portable_network import probe_card

        reason, networks = probe_cuda(), probe_card()
        return {"usable": reason is None, "reason": reason, "networks": networks or "usable"}, 0
    if name == "model":
        return _run_model(args)
    if name == "serve":
        from .serve import serve

        path, key = _model_path(args.project, args.model, to_serve=True), os.environ.get("ITHAX_ML_API_KEY")
        key = key or os.environ.get("LOWCODEML_API_KEY")  # the name before the app was renamed
        scheme = "https" if args.certificate else "http"
        said = f"Serving on {scheme}://{args.host}:{args.port}: {_served(path, args.model)}"
        options = {
            "ready": lambda: print(said, file=sys.stderr, flush=True),
            "allow_code": args.allow_code,
            "watch": args.watch,
            "follow": _follows(path, args.model),
        }
        options |= {"since": args.since, "ahead": args.ahead}
        options |= {"certificate": args.certificate, "certificate_key": args.certificate_key}
        serve(path, args.host, args.port, api_key=key, **options)
        return None, 0
    if name == "stream":
        return _run_stream(args), 0
    if name == "drift":
        if bool(args.source) == bool(args.tables):
            raise PipelineError("Give the rows with --in, or each table with --table NAME=FILE.", "usage")
        path = Path(args.model)
        if path.is_file() or (path / "manifest.json").is_file():  # a packaged model needs no project
            result = _drift_of_bundle(path, args)
            return result, 5 if result["status"] == "alert" else 0
    if name == "score":
        return _run_score(args)

    if name == "saved" and "project" not in args:
        return _run_saved(args), 0

    project = Project(args.project)
    if name in ("test", "describe", "importance") and getattr(args, "add", False):
        project = _Asked(project)
    store = project.store
    if name == "saved":
        return _save_for_all(store, args), 0
    if name == "add":
        return _add_files(project, args), 0
    if name == "refresh":
        return _run_refresh_all(project, args), 0
    if name == "pipeline":
        return _run_pipeline(store, args)
    if name == "again":
        from . import again

        asked = {"options": _file_options(args), **_fits(args)}
        if args.look:
            return again.look(store, args.table, args.file, **asked), 0
        asked |= {"runs": args.only or args.runs, "results_too": not args.no_results}
        asked |= {"accept_repeats": args.accept_repeats, "new_columns": args.new_columns}
        done = again.again(
            store, args.table, args.file, **asked, same_report=args.same_report, title=args.title
        )
        return done, 4 if done["runs_failed"] else 0
    if name == "query":
        from . import across, sql

        text = sys.stdin.read() if args.sql == "-" else args.sql
        for connection in across.connections_in(text):
            _password(connection)
        asked = {"large": args.large, "fresh": args.fresh, "consent": True, "progress": _Noted()}
        if args.save:
            return sql.save_query(store, text, args.save, args.like, **_fits(args), **asked), 0
        if args.like or any(_fits(args).values()):
            raise PipelineError("--like, --accept-blanks and --own-type only work with --save.", "usage")
        return sql.query(store, text, args.limit, **asked), 0
    if name == "chart":
        drawn = _run_chart(store, args)
        if args.add:
            _add_chart(store, args, drawn)
        return drawn, 0
    if name == "borders":
        return _run_borders(store, args), 0
    if name == "dashboard":
        return _run_dashboard(store, args), 0
    if name == "combine":
        from . import alone, combine

        recipe = {"how": "rows", "tables": args.tables, **_stacking(args)}
        if not args.stack and (args.rename or args.read):
            raise PipelineError("--rename and --read are for --stack.", "usage")
        if not args.stack:
            recipe = {
                "base": args.tables[0],
                "tables": args.tables[1:],
                "on": [list(c.split("=", 1)) if "=" in c else [c, c] for c in args.on or []] or None,
                "keep": "matching" if args.matching else "all",
                "repeats": "each" if args.every_row else None,
                "measures": _measures(args.measure) or None,
                "loose": args.ignore_case,
                "alike": args.alike or None,
                "fill": args.fill,
                "same": dict(args.same) or None,
                "order": args.order,
                "own": [{"name": n, "sql": text} for n, text in args.own] or None,
                "equations": [{"name": n, "formula": text} for n, text in args.equation] or None,
            }
            time = {k: _span(getattr(args, k)) for k in ("back", "delay")}
            time |= {
                k: getattr(args, k) for k in ("known_by", "dated", "until", "rows_back", "average_of")
            } | {"same_day": args.same_day}
            time["back_of"] = {c: _span(v) for c, v in args.back_of} or None
            if args.in_time:
                recipe["repeats"] = "summary" if args.in_time == "before" else args.in_time
            if args.time_only:
                recipe["on"] = []
                recipe["repeats"] = recipe["repeats"] or "latest"
            counted = ("rows_back", "average_of", "delay")  # a 0 says something there
            asked = {k: v for k, v in time.items() if v or (k in counted and v is not None)}
            if args.like:
                others = [v for k, v in recipe.items() if k not in ("base", "tables", "keep")]
                if any(others) or asked or args.matching or args.time_only:
                    raise PipelineError(
                        "With --like, the settings come from the saved table. Leave out the others.", "usage"
                    )
                recipe = combine.again(store, args.like, args.tables[0], args.tables[1:])
            else:
                recipe |= asked
        elif (
            args.on
            or args.matching
            or args.every_row
            or args.measure
            or args.order
            or args.own
            or args.equation
            or args.ignore_case
            or args.alike
            or args.in_time
            or args.time_only
            or args.known_by
            or args.dated
            or args.until
            or args.back
            or args.back_of
            or args.delay
            or args.same_day
            or args.rows_back is not None
            or args.average_of is not None
            or args.like
            or args.fill
            or args.same
            or args.suggest_names
            or args.unmatched
        ):
            raise PipelineError(
                "--stack only takes tables, --rename, --read, --save and the rows of the preview.", "usage"
            )
        if args.random and args.where:
            raise PipelineError("Choose either --random or --where.", "usage")
        sample: dict = {"rows": args.rows, "how": "random" if args.random else None}
        if args.where:
            sample |= {"column": args.where[0], "values": args.where[1].split(",")}
        sample = {k: v for k, v in sample.items() if v is not None}
        if args.suggest_names and (args.save or args.unmatched or sample):
            raise PipelineError("--suggest-names only proposes. Give the right pairs with --same.", "usage")
        if args.suggest_names:
            return alone.suggest_names(store, accept_time=args.accept_time, **recipe), 0
        if args.unmatched and not args.save:
            if sample.keys() - {"rows"}:
                raise PipelineError("With --unmatched, the first rows are shown.", "usage")
            return alone.rows(store, args.unmatched, **sample, **recipe), 0
        if args.save:
            if sample:
                raise PipelineError(
                    "A saved table has all rows. Leave out --rows, --random and --where.", "usage"
                )
            if args.unmatched:
                return alone.save(store, args.save, side=args.unmatched, **_fits(args), **recipe), 0
            return combine.save(store, args.save, **_fits(args), **recipe), 0
        return combine.check(store, **recipe, sample=sample), 0
    if name == "group-by":
        return _group(store, args), 0
    if name == "reshape":
        return _reshape(store, args), 0
    if name == "types":
        if args.types:
            data.set_types(store, args.table, dict(args.types), accept_blanks=args.accept_blanks)
            for column, count in data.hour_twice(store, args.table).items():
                if column in dict(args.types):
                    print(data.said_twice(column, count), file=sys.stderr)
        return data.table_types(store, args.table), 0
    if name == "roles":
        if args.roles:
            data.set_roles(store, args.table, dict(args.roles))
        if args.known_before:
            data.set_known_before(store, args.table, args.known_before)
        if args.not_known_before:
            data.set_known_before(store, args.table, args.not_known_before, known=False)
        if args.independent:
            related.set_independent(store, args.table, args.independent)
        if args.not_independent:
            related.set_independent(store, args.table, args.not_independent, independent=False)
        if args.counted_over is not None:
            data.set_counted_over(store, args.table, args.counted_over or None)
        if args.each_id_once is not None:
            data.set_counts_once(store, args.table, args.each_id_once)
        return store.table_entry(args.table)["roles"], 0
    if name == "names":
        from . import codes

        if args.names_file:
            keep = {args.column: args.keep} if args.keep and args.column else args.keep is not None
            return codes.from_file(store, args.table, args.names_file, column=args.column, keep=keep), 0
        more = {k: v for k, v in (("middle", args.middle), ("compared", args.compared_with)) if v is not None}
        said = args.names or args.title is not None or args.kind or args.order or args.blank or more
        said = said or args.without_rows or args.complete is not None
        if (said or args.clear) and not args.column:
            raise PipelineError("Say which column the names are for.", "usage")
        if args.clear:
            codes.set_names(store, args.table, {args.column: None})
        elif said:
            old = codes.codes_of(store, args.table).get(args.column, {"names": {}})
            given = {"names": old["names"] | dict(args.names)}
            given |= {
                k: v
                for k, v in (("title", args.title), ("kind", args.kind or (args.order and "steps")))
                if v is not None
            }
            given |= {"order": args.order} if args.order else {}
            given |= {"reasons": dict(args.blank)} if args.blank else {}
            given |= more | ({} if args.complete is None else {"complete": args.complete})
            if args.without_rows:
                given["expected"] = old.get("expected", {}) | _without_rows(
                    args.without_rows, args.why, args.by
                )
            for note in codes.set_names(store, args.table, {args.column: given}).get("notes", []):
                print(note, file=sys.stderr)
        if args.column:
            return codes.to_name(store, args.table, args.column), 0
        return {"codes": codes.codes_of(store, args.table)}, 0
    if name == "measures":
        from . import measures

        if args.columns:
            given = {c: False if by.lower() == "no" else by or None for c, by in args.columns}
            measures.set_measures(store, args.table, given)
        return measures.facts(store, args.table), 0
    if name == "outcomes":
        given = {**dict(args.name), **dict.fromkeys(args.unknown)}
        if args.reset or given:
            kept = (
                {} if args.reset else {k: v or None for k, v in outcomes.names_of(store, args.table).items()}
            )
            return outcomes.rename(store, args.table, {**kept, **given}), 0
        return outcomes.look(store, args.table), 0
    if name == "steps":
        if args.add and not args.file:
            raise PipelineError("--add needs a file with the steps to add.", "usage")
        if args.file:
            before = store.table_entry(args.table)["steps"]
            new = _file_json(args.file, "steps")
            done = data.set_steps(store, args.table, [*before, *new] if args.add else new)
            kept = store.table_entry(args.table)["steps"]
            if gone := [report.step_words(s) for s in before if s not in kept]:
                text = f"{plural(len(gone), 'step')} that {args.table} had {'are' if len(gone) > 1 else 'is'} gone: "
                print(f"{text}{'; '.join(gone)}. To keep them, use --add.", file=sys.stderr)
            return done, 0
        return store.table_entry(args.table)["steps"], 0
    if name == "near":
        return _near(store, args), 0
    if name == "split-column":
        into, after = args.into, args.after
        try:
            after = [int(n) for n in after.split(",")] if after else None
        except ValueError as error:
            raise PipelineError("--after takes whole numbers with commas, such as 3,5.", "usage") from error
        if into:
            into = int(into) if into.isdigit() else [n.strip() for n in into.split(",")]
        found = project.split_column(
            args.table, args.column, args.at, pattern=args.pattern, at=after, entries=args.entries, into=into
        )
        if args.save:
            data.set_steps(store, args.table, [*store.table_entry(args.table)["steps"], *found["steps"]])
        return {**found, "saved": args.save}, 0
    if name == "change":
        from . import from_base

        there = [c for c in data.scoped_scan(store, args.table)[0].collect_schema() if c != data.ROW]
        made = tuple(
            name.format("") for name in from_base.NAMES.values()
        )  # hb_v* means the visits, not their changes
        fresh = [c for c in there if not c.endswith(made)]
        columns = [c for asked in args.columns for c in (fnmatch.filter(fresh, asked) or [asked])]
        more = {"percent": args.percent, "many": args.many, "save": args.save}
        return from_base.change_columns(store, args.table, args.base, columns, **more), 0
    if name == "origin":
        from . import origin

        if args.column:
            return origin.origin(store, args.table, args.column), 0
        return {c: o["sentence"] for c, o in origin.origins(store, args.table).items()}, 0
    if name == "formula":
        from . import formulas

        if not args.formula:
            return formulas.functions(store, args.table), 0
        result = formulas.check_formula(store, args.table, args.formula)
        return result, 2 if "wrong" in result else 0
    if name == "rules":
        if args.file:
            table_rules.set_rules(store, args.table, _file_json(args.file, "rules"))
        result = table_rules.check_table(store, args.table)
        return result, 3 if result["status"] == "fail" else 0
    if name == "save":
        if args.file and args.restore:
            raise PipelineError("--restore only works together with --as.", "usage")
        if args.file:
            return data.save_file(store, args.table, args.file), 0
        return data.save_copy(store, args.table, args.new_name, args.restore), 0
    if name == "storage":
        if args.convert:
            told = [] if args.json else [_say]
            result = storage.convert_storage(store, *told, form=args.form)
            return result, 1 if result["failed"] else 0
        return storage.set_storage(store, args.form) if args.form else storage.storage(store), 0
    if name == "save-all":
        return storage.save_tables(store, args.kind), 0
    if name == "rename":
        from . import renaming

        renaming.no_link(Path(args.project))
        done = renaming.rename_project(store, args.name, accept_losses=args.accept_losses)
        return done if args.json else show_renamed(done), 0
    if name == "delete":
        return _run_delete(store, args), 0
    if name == "tables":
        return _run_tables(project, args), 0
    if name == "space":
        wanted = list(args.delete or [])
        if args.safe:
            wanted += [i["id"] for i in project.disk_space()["items"] if i["safe"]]
        if args.delete or wanted:
            return project.free_space(wanted, args.accept_losses), 0
        return project.disk_space(), 0
    if name == "clean":
        chosen = {"alike": args.alike, "times": args.times, "accept_time": args.accept_time or None}
        chosen = {k: v for k, v in chosen.items() if v is not None}
        if args.rename or args.tidy_names:
            if args.similar or chosen:
                raise PipelineError("Give new names on their own, without --similar.", "usage")
            return project.rename(args.table, dict(args.rename), args.tidy_names, save=not args.dry_run), 0
        if args.dry_run:
            raise PipelineError("--dry-run needs --rename or --tidy-names.", "usage")
        if args.similar:
            return project.similar_spellings(args.table, args.similar, **chosen), 0
        if chosen:
            raise PipelineError("--alike, --times and --accept-time need --similar.", "usage")
        return project.suggest_cleaning(args.table), 0
    if name == "stands-out":
        chosen = {"how": args.how, "months": args.months, "against": args.against, "where": args.where}
        return project.stands_out(args.table, args.value, **chosen), 0
    if name == "about":
        return project.about(args.table, args.column, args.second, args.where), 0
    if name == "blanks":
        return project.blanks(args.table), 0
    if name == "compare-tables":
        if args.keep:
            return project.keep_differences(args.table, args.other, *args.keep, by=args.by), 0
        return project.compare_tables(args.table, args.other, args.by), 0
    if name == "overview" and args.even_so:
        project.may_explore(args.table)
    if name == "overview" and args.since:
        found = project.overview_since(args.table, args.understand, args.where)
        none = f"There is no overview of {args.table} from before its last change."
        return found or Told(none, {"table": args.table, "found": False}), 0
    if name == "overview":
        return project.overview(args.table, args.understand, args.where) | {"all": args.all}, 0
    if name == "fills":
        return project.suggest_fills(args.table), 0
    if name == "profile":
        return project.profile(args.table, scoring_table=args.scoring_table), 0
    if name == "accept-rows":
        done = project.accept_rows(args.table, args.reason)
        said = f"Models can learn from {done['accepted']} again. The reason is kept in the log."
        return Told(said, done), 0
    if name == "split":
        names = (
            "folds",
            "test_size",
            "seed",
            "positive",
            "ended_by",
            "horizon",
            "every",
            "combine",
            "gaps",
            "season",
        )
        names += ("step", "delay", "level", "before_events", "after_events", "levels", "move_fills", "keep")
        options = {k: getattr(args, k) for k in names}
        if args.events:
            options["events"] = _file_text(args.events, "utf-8-sig")
        return project.split(args.table, args.strategy, **options), 0
    if name == "prepare":
        return project.preview_prep(args.model, _prep(args), features=args.features), 0
    if name == "target":
        return project.look_at_target(), 0
    if name == "train":
        grid = {k: [_value(v) for v in text.split(",")] for k, text in args.grid}
        with _patiently(bool(grid or args.continue_from or _search(args))) as progress:
            result = training.train(
                store,
                args.model,
                params={k: _value(v) for k, v in args.param},
                grid=grid or None,
                prep=_prep(args),
                features=args.features,
                metric=args.metric,
                log_target=args.log_target,
                target_scale=_target_scale(args),
                threshold=args.threshold,
                handle=args.handle,
                calibrate=args.calibrate,
                learn_weight=False if args.no_weight else True if args.with_weight else None,
                smote=_smote(args),
                directions=_directions(args.direction),
                meanings=_meanings(args.meaning),
                seeds=args.seeds,
                range=_range(args),
                seed=args.seed,
                threads=args.threads,
                label=args.label,
                stop_weak=args.stop_weak,
                search=_search(args),
                at=args.at,
                within=args.within,
                top=args.top,
                beside=args.beside,
                advice_from=args.advice_from,
                from_trial=args.from_trial,
                continue_from=args.continue_from,
                progress=progress,
            )
        if result.get("beside"):
            result["compared"] = beside.show(store, result["id"])
        return result, 0
    if name in ("groups", "unusual"):
        options = {k: getattr(args, k) for k in ("method", "features", "seed", "threads", "label")}
        options["prep"] = {k: _value(v) for k, v in args.prep}
        options["learn_weight"] = not args.no_weight
        options["progress"] = _say
        if name == "groups":
            result = project.find_groups(args.table, args.groups, metric=args.metric, **options)
        else:
            params = {k: _value(v) for k, v in args.param}
            options |= {k: getattr(args, k) for k in ("handle", "known", "rest_checked")}
            result = project.find_unusual(args.table, args.share, params=params, **options)
        if args.save:
            result["saved"] = project.save_result(result, args.save)
        return result, 0
    if name == "unusual-side-by-side":
        return project.compare_unusual(*args.runs), 0
    if name == "make-list":
        options = {"others": args.others, "seed": args.seed, "file": args.file, "kind": args.kind}
        return project.make_list(args.run, args.rows, **options), 0
    if name == "lists":
        return project.lists(args.run), 0
    if name == "read-list":
        return project.read_list(args.number, args.path, args.name, judge=args.judge), 0
    if name == "name-groups":
        return project.name_groups(args.run, dict(args.names), dict(args.note), offered=args.offered), 0
    if name == "code":
        from .own_code import show_file, visible

        if args.action == "allow":
            done = project.allow_code(args.file)
            return Told(f"{done['path']} may run on this computer until it changes.", done), 0
        code = show_file(project.store, args.file)
        allowed = "allowed" if code["allowed"] else "not allowed"
        return Told(f"{visible(code['text'])}\n# {allowed} on this computer", code), 0
    if name == "metric":
        return _run_metric(project, args), 0
    if name == "network":
        return _run_network(project.store, args), 0
    if name == "corrections":
        return _run_corrections(project.store, args), 0
    if name == "runs":
        _tell_unfinished(args.project)
        asked = {"tag": args.tag, "favourites": args.stars}
        found = project.runs(" ".join(args.words), **asked)
        seen = found if args.hidden else [r for r in found if not r["about"]["hidden"]]
        if len(seen) < len(found):
            print(f"{len(found) - len(seen)} hidden. Show them with --hidden.", file=sys.stderr)
        return seen, 0
    if name == "note":
        given = {"name": args.name, "favourite": args.star, "hidden": args.hide}
        if args.tag or args.untag:
            gone = {t.strip().casefold() for t in args.untag}
            have = project.note(args.run)["tags"]
            given["tags"] = [t for t in [*have, *args.tag] if t.strip().casefold() not in gone]
        project.note(args.run, args.text, **given)
        run = training.get_run(project.store, args.run)
        return {k: run[k] for k in ("id", "label", "trained_as", "about")}, 0
    if name == "compare" and args.detail:
        if len(args.runs) > 2:
            raise PipelineError("--detail is for two runs, or for one beside the best other one.", "usage")
        return project.side_by_side(*args.runs, metric=args.metric), 0
    if name == "compare":
        return project.compare(*args.runs, metric=args.metric, matters=args.matters), 0
    if name == "weak":
        asked = {k: getattr(args, k) for k in ("smallest", "columns", "seed", "again")}
        return project.weak_spots(args.run, **asked), 0
    if name == "try-step":
        return project.try_known_step(args.run, args.column), 0
    if name == "answer-rules":
        rules = _file_json(args.file, "rules") if args.file else None
        if args.table:
            if args.run or not args.file:
                raise PipelineError("Use --table together with --file, and without a run.", "usage")
            return project.answer_rules(args.table, rules), 0
        if not args.run:
            raise PipelineError("Name a run to check, or --table and --file to set rules.", "usage")
        found = project.check_answers(args.run, rules)
        return found, 3 if any(r["state"] != "met" for r in found["rules"]) else 0
    if name == "more-rows":
        return project.more_rows(args.run, seed=args.seed, again=args.again), 0
    if name == "slices":
        return project.slices(args.run, args.column), 0
    if name == "errors":
        if args.rows < 1:
            raise PipelineError("--rows must be at least 1.", "usage")
        return project.largest_errors(args.run, args.rows), 0
    if name == "limit":
        return project.limit(args.run, args.handle, args.threshold), 0
    if name == "evaluate":
        return project.final_evaluation(args.run, args.by), 0
    if name == "clustermap":
        options = {"by": args.by, "method": args.method, "where": args.where}
        return project.clustermap(args.table, args.columns or None, **options), 0
    if name == "describe":
        if args.visit and args.one_row:
            raise PipelineError("Choose either --one-row or --visit.", "usage")
        options = {
            "figures": args.figures,
            "p_values": args.p_values,
            "one_row": args.one_row,
            "where": args.where,
        }
        if args.no_difference:
            options["difference"] = False
        if args.visit:
            options |= dict(zip(("visit_column", "visit"), args.visit, strict=True), one_row="visit")
        found = project.describe_groups(args.table, args.columns or None, args.by, **options)
        return _reported(project, found), 0
    if name == "test" and args.test != "visits":
        return _reported(project, _test(project, args)), 0
    if name == "test":
        options = {"main_visit": args.main, "reference": args.reference, "baseline": args.baseline}
        options |= {"factors": args.factor, "where": args.where, "family": args.family}
        columns = (args.outcome, args.patient, args.arm, args.visit)
        return _reported(project, project.compare_visits(args.table, *columns, **options)), 0
    if name == "watched":
        dates = (args.table, args.start, args.end, args.until)
        options = {"unit": args.unit, "entry": args.entry, "visits": args.visits, "save": not args.dry_run}
        options["from_start"] = args.from_start
        found = project.watched(*dates, **options)
        lines = [found["says"], *(f"note: {p['rows']:,} rows have {p['what']}" for p in found["problems"])]
        if records := found["records"]:
            lines.append(
                f"question: {records['rows']:,} rows started before {records['begin']}, the earliest end. Were they "
                f"there before the records begin? Then add --entry {records['begin']}, otherwise --from-start"
            )
        if found["asks_visits"]:
            lines.append(f"question: {found['asks_visits']}")
        made = ", ".join(found[k] for k in ("time", "event", "entry") if k in found)
        return "\n".join([*lines, f"New columns: {made}" if args.dry_run is False else ""]).strip(), 0
    if name == "survival":
        shared = {k: getattr(args, k) for k in ("happened", "within", "where", "entry", "ended_by")}
        asked = (args.table, args.time, args.event)
        if args.paper:
            if not args.by or any(v is not None for v in (args.at, args.after, args.upto, args.smooth)):
                raise PipelineError("--table needs --by, and no --at, --upto, --smooth or --after.", "usage")
            more = {"moments": args.moments, "adjust": args.factors}
            found = project.survival_table(*asked, args.by, **shared, **more)
            return found if args.json else _paper_lines(found), 0
        if args.moments:
            raise PipelineError("--moments goes with --table.", "usage")
        if args.factors:
            if args.by or any(v is not None for v in (args.at, args.after, args.upto, args.smooth)):
                raise PipelineError(
                    "With --factors, leave --by, --at, --upto, --smooth and --after out.", "usage"
                )
            return project.survival_factors(*asked, args.factors, **shared), 0
        shared |= {
            "group": args.by,
            "at": args.at,
            "after": args.after,
            "upto": args.upto,
            "smooth": args.smooth,
        }
        return project.survival_curves(*asked, **shared), 0
    if name == "importance":
        return _reported(project, project.importance(args.run)), 0
    if name == "prepared":
        from . import prepared

        if args.out:
            return prepared.save_prepared(store, args.run, args.out, args.member), 0
        return prepared.prepared(store, args.run, args.member, args.rows), 0
    if name == "explain" and args.out:
        return _write_shap(project, args), 0
    if name == "explain" and args.id is None and args.row is None:
        return project.explain_rows(args.run, table=args.table, outcome=args.outcome), 0
    if name == "explain":
        return project.explain_row(
            args.run, id=args.id, row=args.row, table=args.table, outcome=args.outcome
        ), 0
    if name == "try":
        if wrong := next((s for s in args.set if "=" not in s), None):
            raise PipelineError(f"--set needs column=value, not '{wrong}'.", "usage")
        values = {k.strip(): v for k, _, v in (s.partition("=") for s in args.set)}
        return project.try_row(args.run, values, id=args.id, row=args.row, outcome=args.outcome), 0
    if name == "backtest":
        return project.backtest(args.run, args.series), 0
    if name == "pattern":
        names = ("group", "series", "every", "combine", "gaps", "where")
        return project.time_pattern(
            args.table, args.value, args.time, **{k: getattr(args, k) for k in names}
        ), 0
    if name == "curves":
        return project.curves(args.run, args.outcome), 0
    if name == "effect":
        return project.partial_dependence(args.run, args.column, outcome=args.outcome), 0
    if name == "export":
        return project.export(
            args.run,
            args.out,
            format=args.format,
            score_table=args.score_table,
            output=args.output,
            contract=args.contract,
            since=args.since,
            ahead=args.ahead,
        ), 0
    if name == "contract":
        from .check import draft_contract

        return draft_contract(store, args.table), 0
    if name == "drift":
        options = _file_options(args)
        more = ({"options": options} if options else {}) | (
            {"rename": dict(args.rename)} if args.rename else {}
        )
        result = project.drift(args.model, dict(args.tables) or args.source, **_drift_limits(args), **more)
        return result, 5 if result["status"] == "alert" else 0
    if name == "live":
        if args.forget is not None:
            from .watch import forget

            gone = forget(store, args.model, args.forget)
            words = f"{gone['deleted_days']:,} older days were deleted ({size_words(gone['bytes'])})."
            print(words if gone["bytes"] else "Nothing is that old.", file=sys.stderr)
        if args.collect:
            project.collect_live_use(args.model, args.collect)
        if args.outcomes:
            told = {"key": args.key, "actual": args.actual, "time": args.time, "options": _file_options(args)}
            told["asked_on"] = args.asked_on
            added = project.add_outcomes(args.model, args.outcomes, **told)
            print(
                f"{added['added']:,} outcomes matched, {added['not_answered']:,} belong to no answer.",
                file=sys.stderr,
            )
            if "note" in added:
                print(f"warning: {added['note']}", file=sys.stderr)
        ways = ("arrive", "silence", "after", "complete", "unit")
        told = {k: getattr(args, k) for k in ways if getattr(args, k) is not None}
        if told:
            project.outcomes_arrive(args.model, **told)
        if args.keep is not None:
            kept = project.keep_live_use(args.model, None if args.keep == "always" else args.keep)
            long = f"for {args.keep:,} days" if kept["keep"] else "for ever"
            gone = f" {kept['deleted_days']:,} older days were deleted." if kept["deleted_days"] else ""
            print(f"The record of {args.model.partition('@')[0]} is kept {long}.{gone}", file=sys.stderr)
        if args.quiet_days is not None and args.quiet_days < 1:
            raise PipelineError("--quiet-days must be at least 1.", "usage")
        result = project.live_use(args.model, every=args.every, **_drift_limits(args))
        found = alerts.found_in(result, args.quiet_days)
        for one in found:
            if one["kind"] == "quiet":  # the others are in the result
                print(one["text"], file=sys.stderr)
        if args.on_alert is not None:
            done = alerts.tell(store, result, args.on_alert, args.quiet_days)
            if done["problem"]:
                text = f"The command of --on-alert did not work: {done['problem']}. It is started again next time."
                print(text, file=sys.stderr)
        return result, 5 if found else 0
    if name == "summary":
        if args.comment and not args.add:
            raise PipelineError("--comment only works together with --add.", "usage")
        return project.summary(args.run, add=args.add, parts=args.parts, comment=args.comment), 0
    if name == "assistants":
        chosen = {"send": args.send, "never": args.never, "keep_days": args.keep_days, "allow": args.allow}
        chosen |= {"things": args.things, "people": args.people}
        found = project.assistants(**chosen)
        return (found if args.json else _assistant_words(found)), 0
    if name == "log":
        if not args.assistant and not store.audit_intact():
            print("warning: the log was changed by hand: a line is not as it was written.", file=sys.stderr)
        return project.log(by="assistant" if args.assistant else None), 0
    if name == "report":
        names = (
            "title",
            "summary",
            "order",
            "single_rows",
            "small_groups",
            "smallest",
            "steps",
            "sql",
            "style",
            "former_numbers",
        )
        options = {k: getattr(args, k) for k in names}
        with report.using(store, args.of):
            if args.do:
                return report_words.do(project, args), 0
            _may_replace(args.out, _is_report, args.replace)
            return project.report(args.out, **options), 0
    return registry.lineage(store, args.file), 0


def _card_options(p: argparse.ArgumentParser) -> None:
    """What only people know about a model."""
    p.add_argument("--meant-for", metavar="TEXT", help="what the model is for, for its card")
    p.add_argument("--not-meant-for", metavar="TEXT", help="what it must not be used for")
    p.add_argument("--contact", metavar="WHO", help="whom to ask about it")


def _assistant_words(found: dict) -> str:
    from .assistants import in_words

    return in_words(found)


def _drift_limits(args: argparse.Namespace) -> dict:
    return {"warn": args.warn, "alert": args.alert, "min_rows": args.min_rows}


def _drift_of_bundle(path: Path, args: argparse.Namespace) -> dict:
    from .registry import OpenBundle, drift
    from .renames import as_learned
    from .scoring import open_source

    bundle = OpenBundle(path, allow_code=args.allow_code)
    if args.tables:
        from .originals import rows_of

        with rows_of(None, bundle.folder, dict(args.tables), _file_options(args)) as (lf, said):
            return drift(bundle.scorer, bundle.baseline, lf, **_drift_limits(args), unusual=said["unusual"])
    with tempfile.TemporaryDirectory(prefix="lowcodeml-") as work:
        lf, _ = open_source(Path(args.source), Path(work), _file_options(args))
        lf = as_learned(lf, dict(args.rename), core.read_inputs(bundle.scorer.spec))
        return drift(bundle.scorer, bundle.baseline, lf, **_drift_limits(args))


def _paper_lines(found: dict) -> str:
    """The table of a paper as Markdown, to paste."""
    ends = lambda pair: " to ".join("?" if v is None else f"{v:.3g}" for v in pair)  # noqa: E731
    ratio = lambda r: f"{r['value']:.2f} ({r['interval'][0]:.2f} to {r['interval'][1]:.2f})" if r else "1"  # noqa: E731
    head = ["Group", "Rows", "Events", "Watched for", "Half by (95% range)"]
    head += [f"By {m:g} (95% range)" for m in found["moments"]] + ["Hazard ratio (95% range)"]
    head += [f"Adjusted for {', '.join(found['adjust'])}"] if found["adjust"] else []
    lines = [head, ["---"] * len(head)]
    for r in found["rows"]:
        half = (
            "not by the end" if r["median"] is None else f"{r['median']:.3g} ({ends(r['median_interval'])})"
        )
        line = [r["group"], str(r["rows"]), str(r["events"])]
        line += ["" if r["usual_watch"] is None else f"{r['usual_watch']:.3g}", half]
        line += [
            "not watched so long"
            if b["share"] is None
            else f"{b['share']:.0%} ({b['low']:.0%} to {b['high']:.0%})"
            for b in r["by"]
        ]
        line += [ratio(r["ratio"])] + ([ratio(r["adjusted"])] if found["adjust"] else [])
        lines.append(line)
    text = "\n".join(f"| {' | '.join(line)} |" for line in lines)
    return f"{text}\n\n{found['method']}."


def _run_pretrained(args: argparse.Namespace) -> Any:
    from . import pretrained

    if args.action == "licence":
        return pretrained.licence()
    if args.action == "remove":
        return pretrained.remove(args.name)
    if args.action == "list":
        found = pretrained.state()
        if args.json:
            return found
        where = lambda m: f"on this computer, in {m['folder']}" if m["here"] else "not on this computer"  # noqa: E731
        return "\n".join(
            f"{m['name']}  {m['label']}, by {m['by']}, {m['licence']}: {where(m)}" for m in found
        )
    if args.action == "add":
        found = pretrained.add_file(args.file)
    else:
        yes = args.yes
        if not yes and sys.stdin.isatty() and not args.json:
            yes = input(f"{pretrained.question(args.name)} Go on? [y/N] ").strip().lower() in ("y", "yes")
        found = pretrained.get(args.name, yes, _say_share())
    return found if args.json else f"{found['label']} is ready, in {found['folder']}."


def _say_share() -> Callable[[str, float | None], None]:
    """Tell how far a download is, at every tenth."""
    said = [-1]

    def say(stage: str, share: float | None = None) -> None:
        tenth = int(10 * (share or 0))
        if tenth > said[0]:
            said[0] = tenth
            print(f"{stage}: {10 * tenth}%", file=sys.stderr)

    return say


def _run_mcp(args: argparse.Namespace) -> str | None:
    from . import assistants, doors

    tools = doors.groups(args.tools)
    if args.setup:
        return assistants.how_to_connect(args.workspace, args.root, args.read_only, tools)
    try:
        from .mcp_server import serve
    except ModuleNotFoundError as error:
        if (error.name or "").partition(".")[0] != "mcp":
            raise
        raise PipelineError(assistants.missing(), "usage") from error
    serve(args.workspace, args.root, args.read_only, tools)
    return None


def _may_replace(out: str | Path | None, ours: Callable[[Path], bool], asked: bool) -> None:
    """A script may write its own file again each month. A file that Ithax-ML did not write belongs to somebody."""
    if out is not None and Path(out).is_dir():
        raise IsADirectoryError(errno.EISDIR, os.strerror(errno.EISDIR), str(out))
    if asked or out is None or not (path := Path(out)).is_file():
        return
    unlike = (OSError, ValueError, LookupError, TypeError, PipelineError)
    with contextlib.suppress(*unlike, pl.exceptions.PolarsError, zipfile.BadZipFile):
        if ours(path):
            return
    raise PipelineError(
        f"{path} is there already, and it doesn't look like a file that this command wrote. Choose another name, or add "
        "--replace.",
        "exists",
    )


def _is_scored(path: Path) -> bool:
    return path.with_name(f"{path.name}.manifest.json").is_file()


def _is_rejects(path: Path) -> bool:
    row, reason = pl.scan_csv(path).collect_schema().names()[:2]
    return row.rstrip("_") == "row" and reason.rstrip("_") == "reason"


def _is_package(path: Path) -> bool:
    with zipfile.ZipFile(path) as archive:
        return {"manifest.json", "model.json"} <= set(archive.namelist())


def _is_report(path: Path) -> bool:
    with open(path, "rb") as handle:
        return b"default-src 'none'; style-src 'unsafe-inline'" in handle.read(600)


def _write_shap(project: Any, args: argparse.Namespace) -> Told:
    out = Path(args.out)
    if args.id is not None or args.row is not None:
        raise PipelineError("--out writes all rows. Leave out --id and --row.", "usage")
    if out.suffix.lower() not in (".csv", ".parquet"):
        raise PipelineError("Write SHAP values to a .csv or .parquet file.", "usage")
    values = project.shap_values(args.run, table=args.table, outcome=args.outcome, rows=None)
    csv_, part = out.suffix.lower() == ".csv", out.with_name(f".{out.name}.part")
    read = pl.scan_csv if csv_ else pl.scan_parquet
    _may_replace(out, lambda file: read(file).collect_schema().names() == values.columns, args.replace)
    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        if csv_:
            values.write_csv(part)
        else:
            values.write_parquet(part)
        replace_file(part, out)
    finally:
        part.unlink(missing_ok=True)
    said = f"Wrote the SHAP values of {values.height:,} rows to {out}."
    return Told(said, {"path": str(out), "rows": values.height, "columns": values.columns})


def _run_metric(project: Project, args: argparse.Namespace) -> Any:
    from . import scores

    store = project.store
    if args.action == "list":
        return _metric_lines(store)
    if args.action == "remove":
        return project.remove_metric(args.name)
    if args.action == "score":
        found = scores.score_runs(store, progress=_say)
        said = f"Scored: {', '.join(found['runs'])}." if found["runs"] else "Every run has all its scores."
        return Told(said, found)
    if args.action in ("code", "allow"):
        from .own_code import visible

        code = scores.metric_code(store, text=True)
        if not code["exists"]:
            raise PipelineError(f"There is no metrics.py in {store.path}.", "not_found")
        if args.action == "allow":
            scores.allow_code(store, code["sha256"])
            facts = {"path": code["path"], "sha256": code["sha256"], "allowed": True}
            return Told(f"{code['path']} may run on this computer until it changes.", facts)
        allowed = "allowed" if code["allowed"] else "not allowed"
        return Told(f"{visible(code['text'])}\n# {allowed} on this computer", code)
    costs = {k: v for k in COSTS if (v := getattr(args, k)) is not None}
    for place, cost in args.classes:
        real, pair, said = place.partition(":")
        if pair:
            costs.setdefault("pairs", {}).setdefault(real, {})[said] = _value(cost)
        else:
            costs.setdefault("classes", {})[real] = _value(cost)
    return project.add_metric(
        args.name,
        costs=costs or None,
        formula=args.formula,
        function=args.function,
        better="higher" if args.higher else "lower",
        uses="chances" if args.chances else "answers",
        allow_code=args.allow_code,
    )


def _run_network(store: Store, args: argparse.Namespace) -> Any:
    from . import networks

    if args.action == "list":
        found = networks.options(store)
        return {
            "networks": found["networks"],
            "ready-made": {t["name"]: f"{t['label']}. {t['about']}" for t in found["templates"]},
            "recommended": f"{found['recommended']['name']}. {found['recommended']['why']}",
            "blocks": {b["name"]: b["about"] for b in found["blocks"]},
            "settings": networks.settings_in_words(),
            "pytorch": found["pytorch"] or "installed",
        }
    if args.action == "start":
        made = networks.save_network(store, args.name, networks.template(args.template))
        said = f"Saved {made['name']}@{made['version']}. Train it: train custom_network --param network={made['name']}"
        return Told(said, _which(made))
    if args.action == "show":
        return networks.get_network(store, args.network)["graph"]
    if args.action == "check":
        said = networks.check_network(store, args.network, places=True)
        keys = ("ready", "weights", "problems", "layers", "ranges", "other_ranges")
        return {k: said[k] for k in keys if k in said}
    if args.action == "save":
        made = networks.save_network(store, args.name, _file_json(args.file), args.note)
        same = ". It is the same as before" if made.get("unchanged") else ""
        return Told(f"Saved {made['name']}@{made['version']}{same}.", _which(made))
    if args.action == "code":
        return networks.network_code(store, args.network)
    if not args.yes:
        raise PipelineError("This deletes all versions of the network. Add --yes to go on.", "confirm")
    return networks.delete_network(store, args.name)


def _run_saved(args: argparse.Namespace) -> Any:
    """What needs no project: look at saved things, carry them to another computer, delete them."""
    from . import library, reuse

    if args.action == "list":
        return reuse.listed(args.kind)
    if args.action == "show":
        return reuse.entry(args.kind, args.name)
    if args.action == "file":
        _may_replace(args.out, lambda file: json.loads(_file_text(file))["ithax-ml"] == "saved", args.replace)
        args.out.write_text(library.as_file(args.kind, args.name)["text"], encoding="utf-8", newline="")
        return Told(f"Wrote {args.out}.", {"path": str(args.out)})
    if args.action == "add":
        return _kept(library.from_file(_file_text(args.file), args.name))
    if not args.yes:
        raise PipelineError(
            f"This deletes all versions of {args.name}. Projects that use it keep their copy. Add --yes to go on.",
            "confirm",
        )
    done = library.delete(args.kind, args.name)
    return Told(f"Deleted {done['deleted']}.", done)


def _which(made: dict) -> dict:
    """What a program needs to go on with a thing that was saved."""
    return {"name": made["name"], "version": made["version"], "unchanged": bool(made.get("unchanged"))}


def _kept(made: dict) -> Told:
    same = ". It is the same as before" if made.get("unchanged") else ""
    return Told(f"Saved {made['name']}@{made['version']} for all projects{same}.", _which(made))


def _save_for_all(store: Store, args: argparse.Namespace) -> Any:
    from . import reuse

    if args.action == "use":
        options = {"instead": args.instead, "save": not args.only_try}
        done = reuse.use_fixes(store, args.table, args.name, dict(args.column), **options)
        if args.only_try:
            return done
        mark = done["saved"]
        said = f"Added {done['added']} from {mark['name']}, version {mark['version']}, to {args.table}."
        return Told(said, {"table": args.table, "added": done["added"], **mark})
    if args.action == "search":
        given = reuse.search_of_run(store, args.run)
    elif args.action == "report":
        given = {"texts": "all"} if args.with_texts else {}
    elif args.action == "summary":
        given = {"table": args.table, "sql": args.sql}
    else:
        given = {"table": args.table}
        if args.action == "fixes" and args.only:
            try:
                given["which"] = [int(n) for n in args.only.split(",")]
            except ValueError as error:
                raise PipelineError("--only takes the numbers of fixes, such as 1,3.", "usage") from error
    seen = reuse.look(store, args.action, **given)
    if seen["values"] and not args.yes:
        lines = "".join(f"\n  {v['where']}: {', '.join(map(str, v['values']))}" for v in seen["values"])
        raise PipelineError(
            f"These values go along to other projects, and may come from the table:{lines}\nAdd --yes to save them.",
            "confirm",
        )
    kept = _kept(reuse.save(store, args.action, args.name, args.note, **given))
    said = kept.text
    left = seen.get("left_out", [])
    written = seen.get("written", [])
    said += "".join(f"\nGoes along. {w['where']}: {w['text']}" for w in written if w["goes"])
    if back := [w for w in written if not w["goes"]]:
        said += "".join(f"\nStays here. {w['where']}: {w['text']}" for w in back)
        said += "\nThese hold a number or a label of a table. To save them too, add --with-texts."
    said += "".join(f"\nNot in it, because it belongs to this project alone: {one}." for one in left)
    return Told(said, {k: v for k, v in kept.items() if k != "said"} | {"written": written, "left_out": left})


def _run_corrections(store: Store, args: argparse.Namespace) -> Any:
    from . import corrections

    if args.action == "list":
        found = corrections.kept(store)
        lines = [
            f"{f['forecast']}  {f['target']}, {f['from'][:10]} to {f['to'][:10]}, by {f['model'] or 'run ' + f['run']}: "
            + (f["result"].get("words") or f"{f['result']['corrections']:,} corrections")
            for f in found["forecasts"]
        ]
        lines += [f"Together: {found['together']['words']}"] if found["together"] else []
        return Told("\n".join(lines) or "No forecast was kept yet.", found)
    if args.action == "keep":
        given = {"run": args.run, "model": args.model, "options": _file_options(args) or None}
        return _show_kept(corrections.keep(store, args.source, **given))
    if args.action == "show":
        return _show_kept(corrections.view(store, args.forecast, args.series))
    if args.action == "set":
        try:
            value = None if args.value.lower() == "none" else float(args.value)
        except ValueError:
            raise PipelineError(f"'{args.value}' is not a number.", "usage") from None
        change = {"time": args.time, "value": value, "series": args.series}
        made = corrections.correct(store, args.forecast, [change], args.by, args.reason)
        said = f"{_count(made['changed'], 'correction')} saved, {made['taken_back']} taken back."
        return Told(said, made)
    if args.action == "write":
        _may_replace(
            args.out,
            lambda file: corrections.YOURS in pl.scan_csv(file).collect_schema().names(),
            args.replace,
        )
        made = corrections.write(store, args.forecast, args.out)
        said = f"Wrote {made['path']}. Fill in your_number and reason, then: corrections read {args.forecast} FILE --by NAME"
        return Told(said, made)
    if args.action == "read":
        options = _file_options(args) or None
        made = corrections.read(store, args.forecast, args.source, args.by, args.reason, options)
        return Told(f"{_count(made['changed'], 'correction')} saved.", made)
    if args.action == "compare":
        return _show_kept(corrections.compare(store, args.forecast, args.source, _file_options(args) or None))
    if not args.yes:
        raise PipelineError(
            "This deletes the kept forecast and its corrections. Add --yes to go on.", "confirm"
        )
    return corrections.delete(store, args.forecast)


def _count(n: int, what: str) -> str:
    return f"{n:,} {what}{'' if n == 1 else 's'}"


def _show_kept(result: dict) -> Told:
    """A kept forecast as lines of text: one series, and how the corrections did."""
    head = f"Forecast {result['forecast']} of {result['target']}" + (
        f", {result['series']} (one of {len(result['names'])} series)" if result["names"] else ""
    )
    lines = [head, f"  {'':20} {'forecast':>12} {'yours':>12} {'happened':>12}"]
    short = lambda v: "" if v is None else f"{v:,.6g}"  # noqa: E731
    for r in result["rows"]:
        why = f"  {r['reason']} ({r['by']})" if r["yours"] is not None else ""
        lines.append(
            f"  {r['time']!s:20} {short(r['forecast']):>12} {short(r['yours']):>12} {short(r['happened']):>12}{why}"
        )
    lines += [result["result"]["words"]] if "words" in result["result"] else []
    return Told("\n".join([*lines, *(f"note: {n}" for n in result["notes"])]), result)


def _metric_lines(store: Store) -> dict:
    from . import scores
    from .training import get_split

    manifest = store.manifest()
    task = manifest["task"]
    if task == "classification" and manifest.get("active_split") and len(get_split(store)["classes"]) > 2:
        task = "multiclass"
    return {
        "task": task,
        "metrics": scores.METRICS.get(task, []),
        "own": scores.list_metrics(store)["metrics"],
    }


def _run_model(args: argparse.Namespace) -> tuple[Any, int]:
    from . import keep_running, registry

    action = args.action
    if action == "dockerfile":
        return DOCKERFILE.replace("VERSION", __version__), 0
    if action == "describe":
        from .serve import create_app

        return create_app(_model_path(args.project, args.model), allow_code=args.allow_code).openapi(), 0
    if action == "verify":
        bundle = registry.OpenBundle(_model_path(args.project, args.model), allow_code=args.allow_code)
        return registry.verify(bundle.folder, allow_code=args.allow_code), 0
    store = Store(args.project)
    if action == "register":
        return registry.register(
            store, args.run, args.name, args.meant_for, args.not_meant_for, args.contact
        ), 0
    if action == "card":
        answers = {k: getattr(args, k) for k in card.USES}
        return registry.model_card(store, args.model, **answers), 0
    if action == "list":
        return registry.list_models(store), 0
    if action == "check":
        gates = registry.gates(store, *_name_version(args.model))
        return gates, 0 if all(g["passed"] for g in gates) else 4
    if action == "renew":
        from .collected import train_again

        asked = {"key": args.key, "actual": args.actual, "options": _file_options(args), "save": args.save}
        asked["asked_on"] = args.asked_on
        made = train_again(store, args.model, args.source, **asked, by=args.by)
        if not args.compare:
            return made, 0
        from .against import compare_versions

        made["beside"] = compare_versions(store, made["model"], made["like"], by=args.by)
        return made, 0 if made["beside"]["verdict"] in ("better", "same") else 4
    if action == "compare":
        from .against import compare_versions

        asked = {"key": args.key, "actual": args.actual, "options": _file_options(args), "by": args.by}
        found = compare_versions(store, args.model, args.other, args.source, **asked)
        return found, 0 if found["verdict"] in ("better", "same") else 4
    if action == "promote":
        name, version = _name_version(args.model)
        try:
            options = {"waive": args.waive or args.waive_check or False, "expected": args.expected}
            done = registry.promote(store, name, version, by=args.by, reason=args.reason, **options)
        except PipelineError as error:
            if error.code == "gate" and error.details and all(c["waivable"] for c in error.details):
                each = " ".join(f'--waive-check "{c["gate"]}"' for c in error.details)
                text = f"{error} Add {each} to promote anyway, or --waive for all. This is recorded."
                raise PipelineError(text, error.code, error.details) from error
            raise
        return done, 0
    if action == "rollback":
        options = {"to": args.to, "expected": args.expected}
        done = registry.rollback(store, args.model, by=args.by, reason=args.reason, **options)
        return done, 0
    if action == "autostart":
        options = {"system": args.system, "user": args.user, "with_computer": not args.by_hand}
        options |= {"port": args.port, "source": args.source, "out": args.out, "host": args.host}
        options |= {"certificate": args.certificate, "certificate_key": args.certificate_key}
        job = "stream" if args.stream else "service"
        return keep_running.text_for(store, args.model, job, **options), 0
    if action == "add":
        return registry.add_model(store, args.file, args.name, allow_code=args.allow_code), 0
    if action == "withdraw":
        options = {"by": args.by, "reason": args.reason, "expected": args.expected}
        return registry.withdraw(store, args.model, **options), 0
    if action == "putback":
        return registry.put_back(store, args.model, by=args.by, reason=args.reason), 0
    _may_replace(args.out, _is_package, args.replace)
    return {"file": str(registry.package(store, args.model, args.out))}, 0


def _scorer(args: argparse.Namespace):
    from .registry import OpenBundle
    from .scoring import Scorer
    from .training import get_run, learned
    from .versions import refuse_withdrawn

    if getattr(args, "run", None):
        store = Store(args.project)
        run = get_run(store, args.run)
        scorer = Scorer(store.path / "runs" / run["id"], f"run {run['id']}")
        scorer.learned = learned(store, run, scorer)
        return scorer, None
    path = _model_path(args.project, args.model)
    refuse_withdrawn(path)
    bundle = OpenBundle(path, allow_code=args.allow_code)
    bundle.scorer.name = args.model if "@" in args.model else bundle.scorer.name
    return bundle.scorer, bundle


def _recorder(args: argparse.Namespace, bundle: Any) -> Any:
    """What `--watch` asks for: a context that is a recorder, or None."""
    if not args.watch:
        return contextlib.nullcontext()
    if bundle is None:
        raise PipelineError("Only a registered model has a record of its use. Use --model.", "usage")
    from .watch import recorder_for

    path = _model_path(args.project, args.model)
    return recorder_for(path, None if args.watch is True else args.watch, bundle)


def _tables_of(args: argparse.Namespace) -> dict:
    """The recipe of the tables that were put together for the model."""
    from .originals import recipe_of

    scorer, _bundle = _scorer(args)  # an unpacked file is there as long as the bundle
    return recipe_of(scorer.folder)


def _score_tables(args: argparse.Namespace, given: dict[str, str], out: Path, run_key: str | None) -> dict:
    """Score new files of the tables that were put together for the model."""
    from .export import note_scoring, score_originals

    store = Store(args.project) if (Path(args.project) / "project.toml").is_file() else None
    scorer, bundle = _scorer(args)
    with _recorder(args, bundle) as recorder:
        result = score_originals(
            store,
            scorer,
            given,
            out,
            file_options=_file_options(args),
            output=args.output,
            contract=args.contract,
            reasons=args.reasons,
            run_key=run_key,
            recorder=recorder,
            with_ids=args.with_ids,
            plan=dict(args.plan) or None,
            since=args.since,
            ahead=args.ahead,
            rejects=args.rejects,
            rename=dict(args.rename),
        )
    if store:
        note_scoring(store, scorer, ", ".join(Path(p).name for p in given.values()), result)
    return result


def _score_inbox(args: argparse.Namespace) -> tuple[Any, int]:
    """Score every subfolder that holds a file for each table, once. A folder whose files change is scored again."""
    import duckdb
    import polars as pl

    from .originals import recipe_of
    from .portable import sha256_file

    inbox, out = Path(args.inbox), Path(args.out)
    if not inbox.is_dir():
        raise PipelineError(f"There is no folder {inbox}.", "not_found")
    if out.suffix.lower() in (".csv", ".parquet"):
        raise PipelineError(
            "With --inbox, --out is a folder: each subfolder gets a file with its name.", "usage"
        )
    scorer, _bundle = _scorer(args)  # an unpacked file is there as long as the bundle
    names = list(recipe_of(scorer.folder)["tables"])
    asked = {"model_sha256": scorer.sha256, "output": args.output, "reasons": args.reasons}
    asked |= {"with_ids": args.with_ids, "names_sha256": scorer.names_sha256}
    fixed, seen, done, scored, failed = dict(args.tables), {}, {}, [], []

    def files_of(folder: Path) -> dict[str, Path] | None:
        found: dict[str, list[Path]] = {}
        for path in sorted(folder.iterdir()):
            if path.is_file() and path.name[0] != ".":
                found.setdefault(path.stem.casefold(), []).append(path)
        given = {n: [Path(fixed[n])] if n in fixed else found.get(n.casefold(), []) for n in names}
        if not all(given.values()):
            return None
        if several := [[p.name for p in paths] for paths in given.values() if len(paths) > 1]:
            if folder.name not in failed:
                refuse(folder, f"{' and '.join(several[0])} are for the same table. Leave one of them.")
            return None
        return {n: paths[0] for n, paths in given.items()}

    def refuse(folder: Path, why: object) -> None:
        failed.append(folder.name)
        print(f"{folder.name}: {why}", file=sys.stderr)

    def look(folder: Path) -> bool:
        """Whether something still has to be waited for: files that are being copied."""
        if not (given := files_of(folder)):
            return False
        now = {n: (p.stat().st_size, p.stat().st_mtime_ns) for n, p in given.items()}
        if done.get(folder) == now:
            return False
        if seen.get(folder, (None,))[0] != now:
            seen[folder] = now, time.monotonic()
        rest = min(time.time() - max(changed for _, changed in now.values()) / 1e9, 1e9)
        if max(rest, time.monotonic() - seen[folder][1]) < args.settle:
            return True
        done[folder] = now
        target = out / f"{folder.name}.csv"
        manifest = target.with_name(f"{target.name}.manifest.json")
        if target.is_file() and manifest.is_file():
            before = json.loads(manifest.read_text(encoding="utf-8"))
            files = {n: s["sha256"] for n, s in before.get("sources", {}).items()}
            if all(before.get(k) == v for k, v in asked.items()) and files == {
                n: sha256_file(p) for n, p in given.items()
            }:
                return False
        try:
            result = _score_tables(args, {n: str(p) for n, p in given.items()}, target, None)
        except (PipelineError, pl.exceptions.PolarsError, duckdb.Error, OSError) as error:
            refuse(folder, str(error).splitlines()[0])  # the other folders are scored all the same
            return False
        for note in result["notes"]:
            print(f"{folder.name}: {note}", file=sys.stderr)
        scored.append({"folder": folder.name, "rows": result["rows"], "path": result["path"]})
        print(f"{folder.name}: {result['rows']:,} predictions in {result['path']}", file=sys.stderr)
        return False

    with _stop_signals() as stop:
        while not stop.is_set():
            waiting = [look(p) for p in sorted(inbox.iterdir()) if p.is_dir() and p.name[0] != "."]
            if args.once and not any(waiting):
                break
            stop.wait(1 if any(waiting) else 5)
    return {"scored": scored, "failed": failed}, 3 if failed else 0


def _table_named(project: str, name: str) -> str | None:
    with contextlib.suppress(PipelineError):  # a model can also be used away from its project
        return name if name in Store(project).manifest()["tables"] else None
    return None


def _run_score(args: argparse.Namespace) -> tuple[Any, int]:
    if args.inbox:
        single = ("source", "run_key", "contract", "data_contract", "rejects", "plan", "since", "ahead")
        if any(getattr(args, k) for k in single):
            raise PipelineError(
                "Leave out --in, --run-key, --example, --data-contract, --rejects, --plan, --since and --ahead with "
                "--inbox.",
                "usage",
            )
        return _score_inbox(args)
    if args.once:
        raise PipelineError("--once belongs to --inbox.", "usage")
    _may_replace(args.out, _is_scored, args.replace)
    _may_replace(args.rejects, _is_rejects, args.replace)
    if args.tables:
        if args.data_contract:
            raise PipelineError(
                "Check each file with `ithax-ml check` first, without --data-contract.", "usage"
            )
        given = dict(args.tables)
        if args.source:
            first = _tables_of(args)["first"]
            if first in given:
                raise PipelineError(f"{first} is given twice, with --in and --table.", "usage")
            given = {first: args.source, **given}
        return _score_tables(args, given, Path(args.out), args.run_key), 0
    if not args.source:
        raise PipelineError("Give the rows with --in, or each table with --table NAME=FILE.", "usage")
    from . import renames
    from .check import check_file
    from .export import note_scoring, score_table_file
    from .scoring import score_file

    # A file of this name comes first: a script that reads one must not read something else one day.
    table = None if Path(args.source).exists() else _table_named(args.project, args.source)
    if table and (args.data_contract or any(v is not None for v in _file_options(args).values())):
        raise PipelineError(
            f"{table} is a table of this project, so it has no settings of a file and no contract for one. "
            "`ithax-ml rules` checks a table.",
            "usage",
        )

    if args.data_contract:
        checked = check_file(args.source, args.data_contract, _file_options(args))
        if checked["status"] == "fail":
            print("The input does not meet its contract, so nothing was scored.", file=sys.stderr)
            return checked, 3
    scorer, bundle = _scorer(args)
    model, columns = _kept_model(args, scorer), []

    def names(found: list[str]) -> dict[str, str]:
        columns[:] = found
        said = dict(args.rename)
        return said or (renames.remembered(Store(args.project), model, found) if model else {})

    with _recorder(args, bundle) as recorder:
        asked = {k: getattr(args, k) for k in ("output", "contract", "reasons", "run_key", "with_ids")}
        asked |= {"recorder": recorder, "plan": dict(args.plan) or None, "rejects": args.rejects}
        asked |= {"since": args.since, "ahead": args.ahead}
        if table:
            given = dict(args.rename) or None
            result = score_table_file(
                Store(args.project), scorer, table, Path(args.out), rename=given, **asked
            )
        else:
            known = lambda sha: _rows_known(args.project, scorer, sha)  # noqa: E731
            options = _file_options(args)
            result = score_file(
                scorer, args.source, args.out, options=options, known_rows=known, rename=names, **asked
            )
    if model and args.rename and not table:  # files with the same columns are read the same way from now on
        renames.remember(Store(args.project), model, columns, dict(args.rename))
    if (Path(args.project) / "project.toml").is_file():  # a model can also be used away from its project
        note_scoring(Store(args.project), scorer, Path(args.source).name, result)
    return result, 0


def _kept_model(args: argparse.Namespace, scorer: Any) -> str | None:
    """The version as this project knows it. Only for one that lies in it, answers about names are kept."""
    from .renames import key_of

    home = (Path(args.project) / "models").resolve()
    return None if args.run or home not in scorer.folder.resolve().parents else key_of(scorer.folder)


def _rows_known(project: str, scorer: Any, sha256: str) -> list[str]:
    from .training import rows_known_to

    with contextlib.suppress(PipelineError):  # a bundle needs no project
        return rows_known_to(Store(project), scorer.run, sha256, model=scorer.sha256)
    return []


def _run_stream(args: argparse.Namespace) -> dict:
    from .follow import Follower
    from .scoring import refuse_same_file
    from .stream import FileSource, FolderSource, JsonlSink, StdinSource, is_pattern, run_stream

    checkpoint = args.checkpoint or f"{args.out}.checkpoint.json"
    refused = args.rejects or f"{args.out}.rejects.jsonl"
    if Path(args.out).resolve() == Path(refused).resolve():
        raise PipelineError("--rejects must be another file than --out.", "usage")
    pattern = is_pattern(args.source)
    for written in map(Path, (args.out, refused, checkpoint)):
        refuse_same_file(written, args.source)
        same_place = written.resolve().parent == Path(args.source).resolve().parent
        if pattern and same_place and fnmatch.fnmatch(written.name, Path(args.source).name):
            text = f"{written} fits the pattern {args.source}, so the stream would read what it writes."
            raise PipelineError(f"{text} Choose another folder or name.", "usage")
    path = _model_path(args.project, args.model, to_serve=True)
    options = {"allow_code": args.allow_code, "watch": args.watch, "follow": _follows(path, args.model)}
    options |= {"since": args.since, "ahead": args.ahead}
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    busy = f"Another stream writes to {args.out} at the moment. Stop it first, or choose another --out."
    with held(Path(f"{args.out}.lock"), busy), _stop_signals() as stop:
        if args.source == "-":
            source = StdinSource(stop)
        else:
            source = (FolderSource if pattern else FileSource)(args.source, checkpoint)
        with contextlib.closing(Follower(path, **options)) as follower:
            sinks = JsonlSink(args.out), JsonlSink(refused)
            settings = {"follow": not args.once, "from_rows": args.fill_from_batch, "stop": stop}
            totals = run_stream(follower.now.scorer, source, *sinks, follower=follower, **settings)
    if stop.is_set():
        return {**totals, "stopped": True}
    if totals["unfinished_bytes"]:
        print("The last line has no line end, so it was not scored.", file=sys.stderr)
    return totals


@contextlib.contextmanager
def _stop_signals() -> Iterator[threading.Event]:
    """An event that is set by Ctrl+C, by the signal with which systemd, Docker and others stop a program, and by a
    terminal that is closed. So the batch at hand is finished and the record of use is written. A second signal stops
    at once. A signal that was ignored from the start stays ignored: that is what nohup is for."""
    stop, before = threading.Event(), {}
    kinds = [
        s for n in ("SIGINT", "SIGTERM", "SIGBREAK", "SIGHUP") if (s := getattr(signal, n, None)) is not None
    ]

    def asked(number: int, _frame: Any) -> None:
        stop.set()
        signal.signal(number, before[number])

    if threading.current_thread() is threading.main_thread():
        for kind in kinds:
            if signal.getsignal(kind) is not signal.SIG_IGN:
                before[kind] = signal.getsignal(kind)
                signal.signal(kind, asked)
    try:
        yield stop
    finally:
        for kind, handler in before.items():
            signal.signal(kind, handler)


ONE_NAME = "--name is for one file. Several files are named after their files."


def _same_name(files: list[str]) -> str | None:
    """What to say when two files would get one name, so that one of them would be lost."""
    from . import remote

    names: dict[str, str] = {}
    for file in files:
        there = remote.named(file)
        name = fit_name(there[1].rpartition(".")[2]) if there else table_name(file)
        if first := names.get(name.lower()):
            return f"{first} and {file} would both become the table '{name}'. Add one of them with --name."
        names[name.lower()] = file
    return None


def _look_into(project: Project, args: argparse.Namespace, of_file: dict) -> dict | list[dict]:
    """What each file holds, the tables that would be made, and why a name would be refused."""
    seen, name, parts = [], args.name, args.part or (True if args.all_sheets else None)
    if name and len(args.files) > 1 and not args.as_one:
        raise PipelineError(ONE_NAME)
    for file in args.files:
        seen.append(project.look(file, name, parts=parts, as_one=args.as_one, **of_file))
        if args.as_one:  # the first file names the table of all
            name = name or table_name(file)
    if not args.as_one and (clash := _same_name(args.files)):
        seen[0]["warnings"].append(clash)
    return seen[0] if len(seen) == 1 else seen


def _add_files(project: Project, args: argparse.Namespace) -> dict | list[dict]:
    """One table per file. A file that cannot be read stops the rest, and the message says how far it came."""
    from . import remote

    of_file = {k: v for k, v in _file_options(args).items() if v is not None}
    if args.type:
        of_file["types"] = dict(args.type)
    if args.look:
        return _look_into(project, args, of_file)
    fits = {"like": args.like, **_fits(args)}
    of_table = {"where": args.where or None, "since": args.since, "large": args.large or None}
    of_table["columns"] = "all" if args.columns == "all" else _names(args.columns or "") or None
    of_table = {k: v for k, v in of_table.items() if v}
    if args.version is not None:
        of_table["version"] = args.version

    def add(source: str, name: str | None = None) -> dict:
        if not (found := remote.named(source)):
            if of_table:
                raise PipelineError(
                    f"--{', --'.join(of_table)} is for tables of a database, and {source} names no connection "
                    "of this computer. List them with: ithax-ml connect list",
                    "usage",
                )
            return project.add(source, name, **fits, **of_file)
        if of_file:
            raise PipelineError("How to read a file says nothing about a table of a database.", "usage")
        _password(found[0])
        return project.add(source, name, **fits, **of_table)

    options = {**of_file, **fits}
    if args.as_one:
        more = {"source_column": args.source_column, "differ": args.differ, "same": dict(args.same)}
        files = args.files if len(args.files) > 1 else args.files[0]
        return project.add(
            files, args.name, parts=args.part, as_one=True, files=args.match, **more, **options
        )
    if args.match or args.source_column or args.differ or args.same:
        raise PipelineError("--match, --source-column, --differ and --same go with --as-one.", "usage")
    if args.all_sheets or args.part:
        if len(args.files) > 1:
            raise PipelineError(
                "--all-sheets and --part are for one file. Or put all together with --as-one.", "usage"
            )
        return project.add(args.files[0], args.name, parts=args.part or True, **options)
    if len(args.files) == 1:
        return add(args.files[0], args.name)
    if args.name:
        raise PipelineError(ONE_NAME)
    if clash := _same_name(args.files):
        raise PipelineError(clash)
    for file in args.files:  # before the first one is added
        if not remote.named(file):
            project._names(file, sheet=args.sheet)
    added = []
    for file in args.files:
        try:
            added.append(add(file))
        except PipelineError as error:
            tables = ", ".join(a["table"] for a in added) or "none"
            raise PipelineError(
                f"{file}: {error} Added before it: {tables}.", error.code, error.details
            ) from error
    return added


def _password(connection: str) -> None:
    """Ask for the password of a connection when it is not known, without showing it."""
    from . import connections, passwords

    known = connections.get(connection)
    try:
        for warning in passwords.find(known)[2]:
            print(f"warning: {warning}", file=sys.stderr)
    except PipelineError as error:
        if error.code != "password_needed" or not sys.stdin.isatty():
            raise
        print(error, file=sys.stderr)
        connections.give_password(connection, getpass.getpass(f"{KINDS[known['kind']]['secret']}: "))


def _run_refresh_all(project: Project, args: argparse.Namespace) -> dict | list[dict]:
    """One after another. The first that fails stops the rest, and the message says what was done before it."""
    done: list[dict] = []
    names = list(dict.fromkeys(args.names))
    for number, name in enumerate(names):
        try:
            done.append(_run_refresh(project, name, args))
        except PipelineError as error:
            if not done:
                raise
            before = " ".join(d.get("said") or d.get("says") or f"Updated {d['table']}." for d in done)
            left = f" Not started: {', '.join(names[number + 1 :])}." if names[number + 1 :] else ""
            raise PipelineError(
                f"{name}: {error} Already done, and it stays: {before}{left}", error.code, error.details
            ) from error
    return done[0] if len(done) == 1 else done


def _known_files(store: Store, tables: list[str], args: argparse.Namespace) -> None:
    """Ask before a file is read only because a project says so: a project can come from somebody else. Where nobody is
    there to answer, the line goes on and names the file."""
    from . import places

    for table in tables:
        place = store.table_entry(table).get("place")
        if not place or not (files := places.strange(place)):
            continue
        said = f"The project says that '{table}' comes from {', '.join(files)}. This computer doesn't know yet that you added it."
        if args.scheduled or args.json or not sys.stdin.isatty():
            print(f"note: {said}", file=sys.stderr)
            continue
        if input(f"{said} Is it yours, and may it be read? [y/N] ").strip().lower() not in ("y", "yes"):
            raise PipelineError(
                f"Nothing was read. Add the file of '{table}' yourself to use another one.", "confirm"
            )
        places.remember(place)


def _run_refresh(project: Project, asked: str, args: argparse.Namespace) -> dict:
    from . import connections, pipelines, remote
    from .data import table_meta
    from .refresh import refresh

    store, who = project.store, "schedule" if args.scheduled else "user"
    try:
        kind, name = "refresh_pipeline", pipelines.find(store, asked)
    except PipelineError:
        # A single table that came from a database needs no pipeline.
        if asked not in store.manifest()["tables"] or args.anyway:
            raise
        kind, name = "update_copy", asked
        if "live" in table_meta(store, asked)["source"]:
            return _run_query_again(store, asked, args)
        if "remote" not in table_meta(store, asked)["options"]:
            _known_files(store, [asked], args)
            return refresh(store, asked, progress=_Noted(), **_fits(args))
    if kind == "refresh_pipeline" and not args.anyway:
        _known_files(store, pipelines.watched(store, name), args)
    if not args.scheduled:  # nobody is there to answer, and the run itself says so in its history
        for connection in connections.needed(store, kind, {"name": name, "table": name}):
            _password(connection)
    noted = _Noted()

    def run() -> dict:
        if kind == "update_copy":
            return remote.update(store, name, large=args.large, progress=noted, **_fits(args))
        try:
            return pipelines.refresh(
                store,
                name,
                who=who,
                anyway=args.anyway,
                large=args.large,
                everything=args.everything,
                progress=noted,
            )
        finally:
            _tell_command(store, name, args)

    try:
        return run()
    except PipelineError as error:
        if error.code != "connection_consent" or not args.allow:
            raise
        connections.consent(store, error.details)
        return run()


def _run_query_again(store: Store, table: str, args: argparse.Namespace) -> dict:
    """Update a table whose query reads databases itself."""
    from . import across, connections, sql
    from .data import table_meta

    text = table_meta(store, table)["options"]["sql"]
    for connection in across.connections_in(text) if not args.scheduled else ():
        _password(connection)
    asked = {"large": args.large, "fresh": True, "again": True, "progress": _Noted(), **_fits(args)}
    try:
        return sql.save_query(store, text, table, **asked)
    except PipelineError as error:
        if error.code != "connection_consent" or not args.allow:
            raise
        connections.consent(store, error.details)
        return sql.save_query(store, text, table, **asked)


class _Noted:
    """Says each new stage of a run once, for the log of a schedule."""

    last = ""

    def __call__(self, stage: str, share: float | None = None) -> None:
        words = stage.split(":")[0]
        if words != self.last:
            self.last = words
            print(stage, file=sys.stderr, flush=True)


def _run_pipeline(store: Store, args: argparse.Namespace) -> tuple[Any, int]:
    from . import pipelines

    settings = {k: getattr(args, k, None) for k in ("keep", "least", "expected", "answers", "settle")}
    if args.action in ("make", "change"):
        settings["changed_only"] = _changed_only(args)
    if args.action == "schedule":
        return _run_schedule(store, args), 0
    if args.action == "make":
        once = pipelines.proposal(store, args.table)["once"] if args.once else None
        return pipelines.save(store, args.name or args.table, args.table, **settings, once=once), 0
    if args.action == "list":
        return pipelines.overview(store), 0
    if args.action == "change":
        return pipelines.save(store, pipelines.find(store, args.name), **settings), 0
    if args.action == "history":
        return {"runs": pipelines.history(store, args.name, pipelines.RUNS)}, 0
    if args.action == "back":
        return pipelines.back(store, args.name, args.version), 0
    if args.action == "remove":
        done = pipelines.remove(store, args.name)
        return Told(f"Forgot the pipeline {done['removed']}. Its tables stay.", done), 0
    found = pipelines.status(store, args.name)
    if args.action == "show":
        return "\n".join(f"{i}  {s}" for i, s in enumerate(found["steps"], 1)) if not args.json else found, 0
    _tell_command(store, args.name, args)
    from . import schedule

    found["schedule"] = schedule.standing(store, args.name)
    failed = (found["last"] or {}).get("result") in pipelines.TROUBLE
    return found, 5 if found["late"] or failed else 0


def _changed_only(args: argparse.Namespace) -> dict[str, dict | None]:
    def parts(given: list[str], option: str) -> dict[str, str]:
        if wrong := [g for g in given if not all(g.partition("=")[::2])]:
            raise PipelineError(f"{option} needs TABLE=COLUMN, not '{wrong[0]}'.", "usage")
        return dict(g.split("=", 1) for g in given)

    changed, ids = parts(args.changed_only, "--changed-only"), parts(args.id, "--id")
    if (loose := ids.keys() - changed.keys()) or (
        not changed and (args.back is not None or args.full is not None)
    ):
        raise PipelineError(f"Add --changed-only {next(iter(loose), 'TABLE')}=COLUMN, too.", "usage")
    ways: dict[str, dict | None] = dict.fromkeys(args.all_rows)
    for table, column in changed.items():
        names = [c.strip() for c in ids.get(table, "").split(",") if c.strip()]
        ways[table] = {"changed": column, "id": names, "back": args.back, "full": args.full}
    return ways


def _run_tables(project: Project, args: argparse.Namespace) -> Any:
    from .lineage import effects

    if not args.remove:
        if args.accept_losses:
            raise PipelineError("--accept-losses needs --remove.", "usage")
        found = project.tables()
        return found if args.json else show_tables(found)
    if not args.accept_losses:
        project.store.table_entry(args.remove)
        one = next(t for t in project.tables() if t["table"] == args.remove)
        used = effects(one.get("used_by", {}))
        if not sys.stdin.isatty():
            words = [
                *used,
                "Removing a table needs your yes in a terminal, or --accept-losses. Nothing was removed.",
            ]
            raise PipelineError(" ".join(words), "usage")
        back = "make it again" if one.get("made_from") else "add its file again"
        lines = [f"Its {one['rows']:,} rows leave the project, with the column types, uses and steps.", *used]
        lines.append(f"To get {args.remove} back, {back}.")
        print("\n".join(lines), file=sys.stderr)
        print(f"Remove {args.remove}? [y/N] ", end="", file=sys.stderr, flush=True)
        if sys.stdin.readline().strip().lower() not in ("y", "yes"):
            return Told("Nothing was removed.", {"table": args.remove, "removed": False})
    project.remove_table(args.remove, accept_losses=True)
    said = f"{args.remove} is removed. Its files still take up disk space, see: {command_line(project.store, 'space')}"
    return Told(said, {"table": args.remove, "removed": True})


def show_tables(found: list[dict]) -> str:
    lines = []
    for one in found:
        used, line = (
            one.get("used_by", {}),
            f"{one['table']}  {one['rows']:,} rows, {plural(one['columns'], 'column')}",
        )
        said = [
            *([f"made from {listed(one['made_from'])}"] if one.get("made_from") else []),
            *(["new models learn from it"] if used.get("split") else []),
            *([f"used by {plural(used['runs'], 'run')}"] if used.get("runs") else []),
            *([f"live: {listed(used['live_models'])}"] if used.get("live_models") else []),
        ]
        lines.append("; ".join([line, *said]))
    return "\n".join(lines) or "No tables yet. Add one with: ithax-ml add FILE"


def _run_delete(store: Store, args: argparse.Namespace) -> Any:
    from . import removal

    found, name = removal.before_deleting(store), args.name
    if not name:
        if not sys.stdin.isatty():
            raise PipelineError(
                "Deleting a project needs its name, typed in a terminal or given with --name. Nothing was deleted.",
                "usage",
            )
        print(show_deletion(found, args.keep_exports), file=sys.stderr)
        if found["in_the_way"]:
            raise PipelineError("Nothing was deleted, because a model of this project is running.", "locked")
        print("Type the name of the project to delete it: ", end="", file=sys.stderr, flush=True)
        name = sys.stdin.readline().strip()
        if not name:
            return "Nothing was deleted."
    done = removal.delete_project(
        store,
        name,
        created=found["created"],
        accept_losses=args.accept_losses,
        keep_exports=args.keep_exports,
    )
    return done if args.json else show_deleted(done)


def show_deletion(found: dict, keep_exports: bool) -> str:
    exports = found["exports"]
    lines = [
        f"{found['name']} in {found['folder']}",
        f"Goes for good, {size_words(found['bytes'])}: {plural(found['tables'], 'table')}, "
        f"{plural(found['runs'], 'run')}, {plural(found['models'], 'model')}, the charts, the report, the test rows set "
        "aside and the log. A file that you put inside the folder of a single table or run goes, too.",
    ]
    if exports["files"]:
        word = "Stays" if keep_exports else "Goes, too, unless you add --keep-exports"
        lines.append(f"{word}: the exports folder with {plural(exports['files'], 'file')}.")
    if found["stays"]:
        lines.append(f"Stays, as Ithax-ML did not make it: {', '.join(found['stays'][:20])}")
    for one in found["in_the_way"]:
        lines += [one["text"], *(f"  {line}" for line in one["commands"].splitlines())]
    if found["loses"]:
        lines += ["Still in use (needs --accept-losses):", *(f"  {line}" for line in found["loses"])]
    return "\n".join([*lines, "This cannot be undone. Your original files are not touched."])


def show_renamed(done: dict) -> str:
    lines = [f"{done['before']} is now {done['name']}, in {done['folder']}."]
    for one in done["schedules"]:
        if not one["removed"]:
            lines += [f"The old schedule of {one['pipeline']} is still there. Take it away with:", one["off"]]
        lines += [f"{one['pipeline']} is no longer updated every day. To go on with that, run:", one["again"]]
    return "\n".join(lines)


def show_deleted(done: dict) -> str:
    text = f"Deleted {done['deleted']}, {size_words(done['freed'])}."
    if done["stays"]:
        text += f" Still in {done['folder']}: {', '.join(done['stays'][:20])}."
    if done["waits"]:
        text += " Another program holds some of its files open. They go at the next start of ithax-ml ui."
    for one in done["schedules"]:
        if not one["removed"]:
            text += f"\nThe schedule of {one['pipeline']} is still there. Take it away with:\n{one['off']}"
    return text


def _run_schedule(store: Store, args: argparse.Namespace) -> Any:
    from . import schedule

    found = schedule.plan(store, args.name, args.at, args.system, args.on_alert)
    found["standing"] = schedule.in_words(schedule.standing(store, args.name))
    if args.remove:
        schedule.remove(found)
        said = f"Removed the schedule of {found['name']}. The pipeline stays."
        return Told(said, {"name": found["name"], "removed": True})
    if not args.create:
        return found
    print(show_schedule(found), file=sys.stderr)
    if not sys.stdin.isatty():
        raise PipelineError("Creating a schedule needs your yes in a terminal. Nothing was created.", "usage")
    print("\nHand this to the system, for your own account? [y/N] ", end="", file=sys.stderr, flush=True)
    if sys.stdin.readline().strip().lower() not in ("y", "yes"):
        return Told("Nothing was created.", {"name": found["name"], "created": False})
    schedule.create(found)
    said = f"{found['name']} is updated every day at {found['at']}. Take it away with: ithax-ml pipeline schedule --remove"
    return Told(said, {"name": found["name"], "created": True, "at": found["at"]})


def _tell_command(store: Store, name: str, args: argparse.Namespace) -> None:
    """What `--on-alert` asks for. The result of the command stays what it was."""
    from . import pipelines

    if args.on_alert is None:
        return
    if problem := pipelines.tell(store, name, args.on_alert)["problem"]:
        text = f"The command of --on-alert did not work: {problem}. It is started again after the next run."
        print(text, file=sys.stderr)


def _nobody_to_type(secret: str, name: str) -> PipelineError:
    from . import passwords

    return PipelineError(
        f"Nobody is here to type the {secret.lower()}. Put it into a file, and name the file in the variable "
        f"{passwords.FILE}{passwords.variable(name)}.",
        "password_needed",
    )


def _run_connect(args: argparse.Namespace) -> Any:
    from . import connections, remote

    if args.action == "list":
        return connections.listed()
    if args.action == "message":
        return connections.message(args.kind)
    if args.action == "add":
        return _add_connection(args)
    if args.action == "remove":
        return remote.forget(args.name)
    if args.action == "password":
        connection = connections.get(args.name)
        if not (secret := KINDS[connection["kind"]]["secret"]):
            raise PipelineError(f"{args.name} is a folder and needs no password.", "usage")
        if not sys.stdin.isatty():
            raise _nobody_to_type(secret, args.name)
        whom = f" of {connection['user']}" if connection.get("user") else ""
        connections.give_password(args.name, getpass.getpass(f"{secret}{whom}: "))
        return remote.test(args.name)
    if args.action == "columns":
        if not (found := remote.named(args.table)):
            raise PipelineError(f"Write it as shop:public.orders, not '{args.table}'.", "usage")
        _password(found[0])
        return remote.list_columns(*found)
    _password(args.name)
    if args.action == "test":
        return remote.test(args.name)
    found, wanted = remote.list_tables(args.name), (args.find or "").lower()
    found["tables"] = [
        t for t in found["tables"] if wanted in f"{t['schema']}.{t['name']} {t.get('about') or ''}".lower()
    ]
    return found


def _ask_server(args: argparse.Namespace, wanted: dict, ask: Callable) -> None:
    from . import connections

    ask("address", "Address of the server")
    if "://" in (wanted["address"] or ""):
        found = connections.parse_address(wanted["address"])
        if found.pop("password", None):
            print("The password in this address was left out. Type it below.", file=sys.stderr)
        wanted |= {k: v for k, v in found.items() if not (k == "port" and args.port)}
    kind = KINDS.get(wanted["kind"], {})
    ask("port", "Port", str(kind.get("port", "")))
    ask("database", "Name of the service" if wanted["kind"] == "oracle" else "Name of the database")
    if kind.get("secret") != "Token":
        ask("user", "User")


def _add_connection(args: argparse.Namespace) -> dict:
    """What is not on the command line is asked, the password always, because a command line can be read by others."""
    from . import connections, passwords, remote

    fields = (
        "kind",
        "address",
        "port",
        "database",
        "folder",
        "user",
        "encryption",
        "certificate",
        "certificate_name",
    )
    wanted: dict = {k: getattr(args, k) for k in (*fields, "proxy")} | {"name": args.name}
    wanted["keep"] = "ask" if args.ask else "store"
    if args.certificate:
        wanted["certificate"] = str(Path(args.certificate).absolute())
    if args.folder:
        wanted |= {"folder": str(Path(args.folder).expanduser().absolute()), "kind": args.kind or "delta"}
    person = sys.stdin.isatty()

    def ask(field: str, question: str, usual: str = "") -> None:
        if not wanted[field] and person:
            print(f"{question}{f' [{usual}]' if usual else ''}: ", end="", file=sys.stderr, flush=True)
            wanted[field] = sys.stdin.readline().strip() or usual

    ask("kind", f"Kind of database ({', '.join(KINDS)})", "postgresql")
    kind = KINDS.get(wanted["kind"], {})
    if "folder" in kind.get("fields", ()):
        ask("folder", "Folder with the tables")
    else:
        _ask_server(args, wanted, ask)
    connection = connections.checked(wanted)
    try:
        password = passwords.find(connection, note=False)[0]  # from a file or a variable
        given = None
    except PipelineError as error:
        if error.code != "password_needed":
            raise
        if not person:
            raise _nobody_to_type(kind["secret"], args.name) from None
        given = password = getpass.getpass(f"{kind.get('secret', 'Password')}: ")
    tested = remote.test(connection, password)
    if tested["admin"]:
        print(f"warning: {tested['warns'][0]}", file=sys.stderr)
        if person:
            print("Use it all the same? [y/N] ", end="", file=sys.stderr, flush=True)
            if sys.stdin.readline().strip().lower() not in ("y", "yes"):
                raise PipelineError("Nothing was kept.", "stopped")
    connections.save(connection, given)
    return tested


def _range(args: argparse.Namespace) -> dict | str | None:
    if args.answer_range_width and args.answer_range != "off":
        return {"share": args.answer_range or 0.8, "width": args.answer_range_width}
    return args.answer_range


def _target_scale(args: argparse.Namespace) -> dict | None:
    asked = {"scale": args.target_scale, "answer": args.answer}
    return {k: v for k, v in asked.items() if v} or None


def _directions(asked: list[str]) -> dict[str, str]:
    out = {}
    for one in asked:
        name, _, way = one.rpartition("=")
        if not name or way not in ("up", "down"):
            raise PipelineError(f"'{one}' is not a direction. Write price=down or age=up.")
        out[name] = way
    return out


def _meanings(asked: list[str]) -> dict[str, str] | str | None:
    if asked == ["off"]:
        return "off"
    out = {}
    for one in asked:
        name, _, way = one.rpartition("=")
        if not name:
            raise PipelineError(f"'{one}' names no column. Write severity=steps, or off alone.", "usage")
        out[name] = way
    return out or None


def meaning_words(entry: dict) -> list[str]:
    """What somebody said that a column means, for one line."""
    if not entry.get("said"):
        return []
    order = f" ({' < '.join(entry['order'])})" if entry.get("order") else ""
    return [f"{entry['kind'].replace('_', ' ')}{order}"]


def _smote(args: argparse.Namespace) -> dict | None:
    if args.smote is None:
        return None
    try:
        share = float(args.smote[:-1]) / 100 if args.smote.endswith("%") else float(args.smote)
    except ValueError as error:
        raise PipelineError(f"'{args.smote}' is not a share. Write 50% or 0.5.") from error
    return {"neighbours": args.neighbours, "share": share}


def _add_chart(store: Store, args: argparse.Namespace, drawn: dict) -> None:
    from . import report

    if args.open:
        asked = {"saved": args.open}
    elif args.find or args.list:
        raise PipelineError("--add is for a chart. Name a table, or use --open.", "usage")
    else:
        inputs = inspect.signature(report._chart).parameters
        asked = {k: v for k, v in drawn["settings"].items() if k in inputs and v not in (None, [], {})}
        asked["table"] = args.table
    found = report.finding_of(store, "chart", asked)
    _kept_in_report(report.keep_finding(store, None, found, name=("chart", asked)))


def _run_chart(store: Store, args: argparse.Namespace) -> Any:
    from . import chartmaker, chartnotes

    if args.find:
        return chartmaker.find_kind(args.find)
    if args.list:
        return chartmaker.saved_charts(store)["charts"]
    if args.open:
        return chartmaker.with_unused(chartmaker.open_chart(store, args.open))
    if not args.table:
        raise PipelineError("Name a table, or use --open, --list or --find.", "usage")
    names = ("across", "up", "also", "colour", "panels", "summary", "kind", "where", "columns")
    chosen = {
        n: getattr(args, n)
        for n in (
            *("order", "groups", "without_rows", "smoothing", "parts", "middle", "week", "dots"),
            *("borders", "names_in", "classes"),
        )
    }
    drawn = chartmaker.with_unused(
        chartmaker.chart(
            store,
            args.table,
            **{n: getattr(args, n) for n in names},
            options=chosen,
            notes=[chartnotes.parsed(n) for n in args.note or []],
        )
    )
    if args.save:
        saved = chartmaker.save_chart(store, args.save, args.table, drawn["settings"])
        drawn |= {"id": saved["id"], "name": saved["name"]}
    return drawn


def _run_borders(store: Store, args: argparse.Namespace) -> Any:
    from . import borders

    if args.remove:
        return borders.remove_borders(store, args.remove)
    if args.add:
        return borders.add_borders(store, args.add, args.name)
    return borders.borders(store)


def _run_dashboard(store: Store, args: argparse.Namespace) -> Any:
    from . import chartmaker, dashboards

    if not args.name:
        return dashboards.dashboards(store)
    if args.add:
        found = chartmaker.open_chart(store, args.add)
        dashboards.add_to_dashboard(store, args.name, found["table"], found["settings"])
    filters = []
    for text in args.filter or []:
        column, equals, choice = text.partition("=")
        if not equals:
            raise PipelineError(f"Write a filter as column=choice, not '{text}'.", "usage")
        low, dots, high = choice.partition("..")
        ends = {"from": low or None, "to": high or None}
        filters.append({"column": column, **(ends if dots else {"values": choice.split(",")})})
    return dashboards.in_words(dashboards.dashboard(store, args.name, filters or None))


def show_dashboard(shown: dict) -> str:
    lines = [shown["name"], *shown["rows"]]
    for f in shown["filters"]:
        ends = f"{f.get('from', '')}..{f.get('to', '')}" if "from" in f or "to" in f else "all"
        lines.append(f"filter: {f['column']} = {', '.join(f['values']) if f.get('values') else ends}")
    for c in shown["charts"]:
        lines += ["", c["sentence"], *(f"  note: {n}" for n in c["notes"])]
    return "\n".join(lines)


def show_chart(drawn: dict) -> str:
    """A chart in words: its kind, its sentence and its first lines. A browser draws the picture."""
    r = drawn["result"]
    others = [title for kind, title in drawn["kinds"].items() if kind != drawn["kind"]]
    lines = [f"{drawn['title']}: {r['sentence']}"]
    rows = r.get("rows")
    if isinstance(rows, list) and rows and isinstance(rows[0], dict):
        lines += ["", *("  ".join(f"{k}={v}" for k, v in row.items()) for row in rows[:20])]
        lines += [f"... {len(rows) - 20:,} more"] if len(rows) > 20 else []
    elif "outlines" in r:
        lines += ["", *(f"{p['name']}  {p['value']:.4g}  rows={p['rows']}" for p in r["places"][:20])]
        lines += [f"... {len(r['places']) - 20:,} more"] if len(r["places"]) > 20 else []
    elif isinstance(r.get("groups"), list):
        keys = ("name", "rows", "values", "low", "q1", "median", "q3", "mean", "high")
        lines += ["", *("  ".join(f"{k}={g[k]}" for k in keys if k in g) for g in r["groups"])]
    if panels := r.get("panels"):
        lines = [lines[0], "", *(f"{r['panels_of']} = {p['name']}: {p['sentence']}" for p in panels)]
    lines += ["", f"note: {r['scope']['note']}", *(f"note: {n}" for n in r["notes"])]
    lines += [f"note: {r['doubt']}"] if r.get("doubt") else []
    lines += [f"other kinds: {', '.join(others)}"] if others else []
    lines += [f"saved as {drawn['name']}"] if drawn.get("name") else []
    return "\n".join(lines)


def show_refreshed(result: dict) -> str:
    lines = [result["says"]]
    lines += [f"  {t}: {b:,} rows, {a:,} before" for t, (a, b) in result.get("rows", {}).items()]
    lines += [f"warning: {w['table']}: {w['rule']} ({w['says']})" for w in result.get("warnings", [])]
    lines += [f"note: {n}" for n in result.get("news", [])]
    lines += [f"question: {q}" for q in result.get("question", [])]
    if late := result.get("now_outdated"):
        lines.append(f"Now out of date: {', '.join(late)}.")
    return "\n".join(lines)


def _local(time: str | None) -> str:
    from datetime import datetime

    return f"{datetime.fromisoformat(time).astimezone():%Y-%m-%d %H:%M}" if time else "never"


def show_past_run(run: dict) -> str:
    said = run.get("says") or run.get("error") or ""
    asks = ", with a question" if run.get("question") else ""
    news = [n for n in run.get("news") or [] if n not in said]  # such as a column that is gone
    head = f"{_local(run['started'])}  {run['result']}{asks}  by {run['who']}" + (f"  {said}" if said else "")
    return "\n".join([head, *(f"  {n}" for n in news)])


def show_schedule(found: dict) -> str:
    needs = "\n".join(f"- {n}" for n in found["needs"])
    return f"{found['standing']}\n{found['how']}\n\n{found['text']}\nWhat this needs:\n{needs}\n\nTo take it away again:\n{found['off']}"


def show_pipeline(found: dict) -> str:
    late = ", LATE" if found["late"] else ""
    lines = [
        f"{found['name']}: {found['table']}, last good run {_local(found['last_good'])}{late}"
        + (", with a question about its test rows" if found["question"] else "")
    ]
    if found["last"]:
        lines.append(f"Last run: {show_past_run(found['last'])}")
    if found["waits"]:
        lines.append("An earlier version is in use. A schedule waits until you run it by hand.")
    lines += [
        f"Question: {q['says']} Nothing learns from {q['table']} until you set test rows aside again, or run: "
        f'{command_line(None, "accept-rows", q["table"])} "REASON"'
        for q in found["question"]
    ]
    if found.get("broken"):
        lines.append(found["broken"])
    if "schedule" in found:
        from .schedule import in_words

        last = found["schedule"]["last"]
        lines.append(
            in_words(found["schedule"]) + (f" It last ran {_local(last['started'])}." if last else "")
        )
    lines += [
        f"Version {v['version']}: {_local(v['time'])}" + (f", {v['rows']:,} rows" if v["rows"] is not None else "")
        + (", in use" if v["in_use"] else "")
        for v in found["versions"]
    ]  # fmt: skip
    return "\n".join(lines)


def show_storage(result: dict) -> str:
    """How the project keeps its tables, and what came of moving them."""
    name, other = storage.NAMES[result["form"]], result["other_form"]
    lines = [f"New tables are stored as {name}."]
    size = f"{size_words(result['bytes'])} in {result['files']} files."
    if "converted" in result:
        lines += [
            f"{result['converted']} files converted. Before: {size_words(result['before'])}. Now: {size}"
        ]
        for key, why in (
            ("cannot", "stays a Parquet file, because a DuckDB file cannot hold it exactly"),
            ("still_open", "converted; its old file goes next time, because another program has it open"),
            ("failed", "NOT converted, its file cannot be read or written. It stays as it was"),
        ):
            lines += [f"  {title}: {why}." for title in result[key]]
    else:
        lines += [f"Stored: {size}"]
        if other:
            lines += [
                f"{other} files still have the other form and work as before. Move them with --convert."
            ]
    if result["given"]:
        lines += [
            f"Imported Parquet files stay as they were given: {plural(result['given'], 'file')}, "
            f"{size_words(result['given_bytes'])}."
        ]
    if not result["older_apps"]:
        lines += ["Versions of the app from before DuckDB files cannot open this project."]
    return "\n".join(lines)


def show_list(result: dict) -> str:
    """A list to check, or what came back on it."""
    notes = [f"  note: {n}" for n in result["notes"]]
    if "words" in result:
        made = f"Made table '{result['table']}' to train on." if result["table"] else ""
        return "\n".join([f"List {result['list']}: {result['words']}", *notes, *filter(None, [made])])
    head = f"List {result['list']}: {result['rows']:,} flagged rows and {result['others']:,} random ones"
    if "path" not in result:  # one of several
        return "\n".join(
            [
                f"{head}, run {result['run']}, {result['file']}",
                *(f"  {c['words']}" for c in result["checked"]),
            ]
        )
    ask = f"Write yes or no in the column '{result['verdict']}', and leave it blank when nobody knows."
    back = f"Then: ithax-ml read-list {int(result['list'])} FILE"
    return "\n".join([head, f"  {result['path']}", *notes, ask, back])


def show(result: Any) -> str:
    """Short text for people. `--json` prints everything."""
    if isinstance(result, Told):
        return result.text
    if isinstance(result, str):
        return result
    if isinstance(result, list):
        return "\n".join(show_line(r) for r in result) or "Nothing yet."
    if "systems" in result:
        return show_schedule(result)
    if "found" in result and "fixed" in result and "limits" in result:
        return show_cleaning(result)
    if "removed" in result and len(result) == 1:
        return f"Forgot {result['removed']} and its password."
    if "connection" in result:
        return show_remote(result)
    if "pipelines" in result:
        return "\n".join(show_pipeline(p).split("\n")[0] for p in result["pipelines"]) or "No pipelines yet."
    if "pipeline" in result and "says" in result:
        return show_refreshed(result)
    if "versions" in result and "least" in result:
        return show_pipeline(result)
    if result.keys() == {"runs"} and all("who" in r for r in result["runs"]):
        return "\n".join(map(show_past_run, result["runs"])) or "It did not run yet."
    if "rows_in_file" in result:
        return show_found(result)
    if "fresh" in result or ("imported" in result and "types" in result):
        return show_line(result)
    if "hangs" in result:
        return show_look(result)
    if "same_report" in result and "tables" in result:
        return show_again(result)
    if "checksum" in result and "needs" in result:
        return show_saved(result)
    if "looked_at" in result and "words" in result:
        return show_fixes_tried(result)
    if "list" in result and "flagged" in result:
        return show_list(result)
    if "by_hand" in result and "names" in result:
        return show_names(result)
    if "base_zero" in result:
        return show_changes(result)
    if "made_from" in result and "suggested" in result:
        return show_chart(result)
    if "charts" in result and "filters" in result:
        return show_dashboard(result)
    if "own" in result and "metrics" in result:
        return show_metrics(result)
    if "times" in result and "groups" in result:
        return show_similar(result)
    if ("compare" in result and "ways" in result) or ("answered" in result and "groups" in result):
        return show_near(result)
    if "fewer" in result and "more" in result and "parts" in result:
        return show_parts(result)
    if "columns_before" in result:
        return show_reshaped(result)
    if "called" in result and "asked" in result:
        said = [f"Yes from a chance of {result['threshold']:.2%}. {result['words']}"]
        return "\n".join([*said, *(f"note: {n}" for n in result["notes"])])
    if "range" in result and "validation" in result:
        scores = ", ".join(f"{k} {v:.4g}" for k, v in result["scores"].items())
        said = [result["range"]["words"], f"{result['rows']:,} test rows: {scores}"]
        return "\n".join([*said, *([f"warning: {result['warning']}"] if "warning" in result else [])])
    if "alike" in result and "after" in result:
        return show_outcomes(result)
    if "scales" in result and "suggested" in result:
        return show_target(result)
    if "commands" in result and "remove" in result:
        return show_autostart(result)
    if "about" in result and "summary" not in result:
        return show_note(result)
    if "saved" in result and "cautions" in result:
        return show_summary(result)
    if "results" in result and "title" in result:
        return show_report(result)
    if "pairs" in result and "without" in result:
        return show_nearly(result)
    if "side" in result and "preview" in result:
        shown = {
            **result["preview"],
            "more": False,
            "notes": [],
            "note": "Add --save NAME to keep them as a table.",
        }
        return "\n".join([result["sentence"], show_rows(shown)])
    if "recipe" in result and "sentence" in result:
        return show_combined(result)
    if "periods" in result and "missed" in result:
        return show_live(result)
    if "outcome_rows" in result and "settings" in result:
        return show_split(result)
    if "can_be_freed" in result:
        return show_space(result)
    if "other_form" in result:
        return show_storage(result)
    if "still_open" in result:
        text = f"Freed {size_words(result['freed'])}."
        still = ", ".join(result["still_open"])
        return text + (f" Not deleted, because another program has it open: {still}." if still else "")
    if "rules" in result and "status" in result:
        lines = [
            f"  {r['level']:4} {r['rule']}: "
            + (
                f"not checked, {r['not_checked']}"
                if "not_checked" in r
                else f"{r['rows']:,} of {r['of']:,} rows break this"
                + (f", {r['share']:g}% may" if r["share"] else "")
                + (f" (row {', '.join(str(e['row']) for e in r['examples'][:5])})" if r["rows"] else "")
            )
            for r in result["rules"]
        ]
        return "\n".join([f"{result['status'].upper()}: {result['table']}, {result['note']}", *lines])
    if "checks" in result and "status" in result:
        lines = [
            f"{c['status']:5} {c['check']}: expected {c['expected']}, found {c['actual']}"
            + (f"  (renamed? {c['looks_renamed']})" if "looks_renamed" in c else "")
            for c in result["checks"]
            if c["status"] != "pass"
        ]
        return "\n".join([f"{result['status'].upper()}: {result['rows']:,} rows", *lines])
    if "explanation" in result:
        scores = ", ".join(f"{k} {v['mean']:.4g} ± {v['sd']:.2g}" for k, v in result["summary"].items())
        notes = [f"note: {n}" for n in result["notes"]]
        notes += [
            f"question: is {s['column']} known before {result['spec']['target']}? {s['evidence']}"
            for s in result.get("suspects") or []
        ]
        notes.insert(0, f"learned from: {result['table']}")
        if around := summary.range_words(result):
            notes.append(f"range: {around}")
        if asked := result.get("relies"):
            goal = result["spec"]["target"]
            notes.append(
                f"question: it relies most on {', '.join(asked)}. Do you know {'it' if len(asked) == 1 else 'these'} "
                f"before {goal}? Say so with: "
                + command_line(
                    None, "roles", result["table"], *(w for c in asked for w in ("--known-before", c))
                )
            )
        for other in result.get("compared", {}).get("beside", []):
            margin = (
                f" ({other['interval'][0]:.4g} to {other['interval'][1]:.4g})" if "interval" in other else ""
            )
            verdict = "a clear difference" if other.get("clear") else "no clear difference"
            verdict = (
                "it won a search on these rows, so the lead may be luck"
                if "chosen_here" in other
                else verdict
            )
            notes.append(
                f"beside run {other['run']}, {other['label']}: {result['compared']['metric']} {other['their_score']['mean']:.4g}, "
                f"difference {other['difference']:+.4g}{margin}, {verdict}, {other['their_seconds']} s"
            )
        if (advice := result.get("training_advice")) and advice["case"]:
            plain = lambda v: v if isinstance(v, str) else f"{v:g}"  # noqa: E731
            tries = [
                f" Try {k}={plain(v)} instead of {plain(advice['now'][k])}."
                for k, v in advice["change"].items()
            ]
            notes.append(f"training: {advice['said']}{''.join(tries)}")
        return "\n".join([f"Run {result['id']} · {result['label']} · {result['seconds']} s", scores, *notes])
    if "result" in result and "summary" in result:
        return show_pattern(result)
    if "reasons" in result and "threshold" in result:
        verdict = "unusual" if result["unusual"] else "not flagged"
        head = f"Row {result['row']}: score {result['score']:.4g}, {verdict} (from {result['threshold']:.4g})"
        lines = [
            f"  {r['contribution']:+10.4g}  {r['column']} = {short(r['value'])} (usual: {short(r['usual'])})"
            for r in result["reasons"]
        ]
        return "\n".join([head, "How much the score falls when one column gets its usual value:", *lines])
    if "windows" in result:
        lines = [f"{result['target']}, {result['series']}" if result["names"] else result["target"]]
        parts = [(f"window {w['window']}", w["points"]) for w in result["windows"]]
        for title, points in [*parts, *([("test", result["test"])] if result["test"] else [])]:
            lines.append(title)
            lines += [
                f"  {p['time']!s:20} forecast {short(p['predicted']):>10}  range {short(p['low'])} to {short(p['high'])}"
                f"  actual {short(p['actual'])}"
                for p in points
            ]
        return "\n".join(lines)
    if "autocorrelation" in result:
        lines = [result["sentence"], *(f"  {e['place']:12} {e['effect']:+.4g}" for e in result["effects"])]
        strong = [a for a in result["autocorrelation"] if abs(a["value"]) > result["chance_limit"]]
        strong = sorted(strong, key=lambda a: -abs(a["value"]))[:5]
        lines += [f"  {a['lag']} periods apart: correlation {a['value']:+.2f}" for a in strong]
        return "\n".join([*lines, *(f"note: {n}" for n in result["notes"])])
    if result.get("kind") == "forecast":
        if "scores" not in result:
            return f"{result['status'].upper()}: {result['message']}"
        held = result["in_range"]
        lines = [
            f"{result['status'].upper()}: {result['from']} to {result['to']}",
            f"  error {result['scores']['mase']:.3g} times the usual change; in validation {result['usual']:.3g}, at worst "
            f"{result['worst']:.3g}",
        ]
        lines += (
            [f"  {held:.0%} of the values were in the {result['range_level']:.0%} range"]
            if held is not None
            else []
        )
        return "\n".join([*lines, *(f"note: {n}" for n in result["notes"])])
    if "happened" in result and "checks" in result:
        lines = [result["sentence"]]
        for c in result.get("curves", []):
            by = "not half" if c["median"] is None else f"{c['median']:g}"
            at = f"   by {c['at']['time']:g}: {1 - c['at']['share']:.1%}" if c["at"] else ""
            lines.append(
                f"  {c['group'] or 'all rows':24} {c['rows']:>7,} rows {c['events']:>7,} events   half by {by}{at}"
            )
            if c.get("average"):
                low, high = c["average"]["interval"]
                mean = f"{c['average']['value']:.4g} ({low:.4g} to {high:.4g})"
                lines.append(f"  {'':24} up to {result['upto']:g}, on average {mean}")
            if ends := [o for o in c.get("outcomes", []) if o["at"]]:
                said = ", ".join(f"{o['outcome']} {o['at']['share']:.1%}" for o in ends)
                left = max(0.0, 1 - sum(o["at"]["share"] for o in ends))
                lines.append(f"  {'':24} {said}, nothing yet {left:.1%}")
        for q in result.get("pairs", []):
            lines.append(f"  {q['first']} and {q['second']}: p {q['adjusted']:.2g}, adjusted for all pairs")
        if result.get("usual_watch") is not None:
            lines.append(f"  watched for {result['usual_watch']:.4g} in the middle case")
        for t in result.get("terms", []):
            low, high = t["hazard_interval"]
            lines.append(
                f"  {t['term']:28} {t['hazard_ratio']:7.3g} times as often ({low:.3g} to {high:.3g})  p {t['p']:.2g}"
            )
        checks = [f"look: {c['check']}: {c['detail']}" for c in result["checks"] if not c["ok"]]
        return "\n".join([*lines, *checks, result["scope"]["note"]])
    if "careful" in result:
        return show_tried(result)
    if "contributions" in result:
        what = _said(result)
        lines = [
            f"Row {result['row']}: {what} {result['prediction']:.4g}, starting from {result['start_prediction']:.4g}",
            f"Pushes up (+) or down (-), in {_units(result)}:",
        ]
        if curve := result.get("curve"):
            lines.insert(1, f"Chance that it has happened by {curve['at']:g}: {curve['chance']:.1%}")
        lines += [
            f"  {p['contribution']:+10.4g}  {p['feature']} = {p['value']}" for p in result["contributions"]
        ]
        return "\n".join([*lines, *(f"note: {n}" for n in result["notes"])])
    if "choose_one_row" in result and "parts" in result:
        return show_groups(result)
    if "visit_covariance" in result:
        return show_visits(result)
    if "tests" in result and "questions" in result:
        return show_tests(result)
    if "adjustment" in result and "closed" in result:
        how = "Holm" if result["adjustment"] == "holm" else "false discovery rate"
        return f"{result['name']}: {result['tests']} tests, {'closed' if result['closed'] else 'open'}, {how}"
    if "curve" in result and "others" in result and "power" in result:
        return show_plan(result)
    if "estimand" in result and "checks" in result and "number" in result:
        return show_test(result)
    if "steps" in result and "left_out" in result and "fewest" in result:
        return show_known_steps(result)
    if "codes" in result and "alike" in result:
        lines = [result["title"] or result["column"]]
        lines += [
            f"  {c['code']:>8}  {c['name'] or '(no name)':40} {c['rows']:>9,} rows" for c in result["codes"]
        ]
        same = result["alike"]
        if away := result["outside"]:
            told = "a mistake" if result["complete"] else "not in the list"
            lines += [
                f"{told}: {one['value']}, {one['rows']:,} rows"
                + (f", close to {one['closest']}" if one["closest"] else "")
                for one in away[:10]
            ]
        return "\n".join([*lines, *([f"The same codes are in {', '.join(same)}."] if same else [])])
    if "left_out" in result and "named" in result:
        lines = [f"left out: {i['why']}" for i in result["left_out"]]
        lines += [
            f"another name: {column} {one['code']} was {one['before']}, the file says {one['now']}"
            for column, changed in result["differs"].items()
            for one in changed
        ]
        lines += [f"no rows: {column} {', '.join(codes)}" for column, codes in result["without_rows"].items()]
        lines += [f"note: {note}" for note in result["notes"]]
        return "\n".join([*lines, f"Names were given to {len(result['named']):,} columns."])
    if result.keys() == {"codes"}:
        names = result["codes"].items()
        return "\n".join(
            f"{c}: {', '.join([*meaning_words(e), *(f'{k} = {n}' for k, n in e['names'].items())])}"
            for c, e in names
        ) or ("No column has a meaning or names for its codes.")
    if result.keys() == {"measures", "facts"}:
        return show_measures(result)
    if {"table", "groups", "note", "scope"} == result.keys():
        return show_blanks(result)
    if "sentences" in result and "largest" in result:
        return "\n".join([*result["sentences"], result["scope"]["note"]])
    if "columns" in result and ("odd" in result or "inside" in result):
        return show_about(result)
    if "scopes" in result and "other" in result:
        return show_versus(result)
    if "maybe_codes" in result and "findings" in result:
        return show_overview(result)
    if "since" in result:
        return show_since(result)
    if "column_tree" in result:
        return show_clustermap(result)
    if "start_prediction" in result and "features" in result:
        what = _said(result)
        lines = [
            f"Average push on the {what}, in {_units(result)}, over {len(result['rows']):,} of {result['total']:,} rows:"
        ]
        for f in result["features"]:
            way = f["direction"] or 0
            words = "higher values raise it" if way > 0.3 else "higher values lower it" if way < -0.3 else ""
            lines.append(f"  {f['average_push']:10.4g}  {f['feature']:24} {words}".rstrip())
        return "\n".join([*lines, *(f"note: {n}" for n in result["notes"])])
    if "features" in result and "groups" in result:
        lines = [f"{'':24} {'shuffled':>10} {'push':>7} {'gain':>7}"]
        for f in result["features"]:
            gain = "" if f["gain_share"] is None else f"{f['gain_share']:7.1%}"
            together = f"  moves with {', '.join(f['moves_with'])}" if f["moves_with"] else ""
            lines.append(
                f"{f['feature']:24} {f['shuffled']:10.4g} {f['push_share']:7.1%} {gain}{together}".rstrip()
            )
        lines += [
            f"Shuffled together: {', '.join(g['features'])}: {g['importance']:.4g}"
            for g in result["groups"] or []
        ]
        return "\n".join([*lines, f"shuffled: how much worse {result['metric']} gets on validation rows"])
    if "usual_range" in result:
        what = f"chance of {result['outcome']}" if result["outcome"] else "prediction"
        what = f"chance that it has happened by {result['by']:g}" if result.get("by") is not None else what
        points = [(p["value"], p["prediction"]) for p in result["points"]]
        points += [("(missing)", result["missing"])] if result["missing"] is not None else []
        lines = [f"  {value!s:24} {prediction:.4g}" for value, prediction in points]
        if beside := result.get("linked"):
            lines.append(
                f"note: {listed(beside)} move together with {result['column']} and keep their values here, so the line can "
                f"look flatter than {result['column']} matters."
            )
        return "\n".join(
            [f"Average {what} for each {result['column']}, over {result['rows']:,} rows", *lines]
        )
    if "matrix_columns" in result:
        lines = [f"  {c['column']:24} {c['did']}" for c in result["columns"]]
        lines += [f"  {p['name']:24} added, strength {p['strength']:.2f}" for p in result["products"]]
        lines += [
            f"  {c['name']:24} {c['share']:.1%} of the variation, mostly "
            + ", ".join(w["column"] for w in c["weights"][:3])
            for c in result["components"]
        ]
        head = f"{len(result['columns'])} inputs become {result['matrix_columns']} columns for the model"
        for one in result.get("suggested", []):
            [(key, value)] = one["prep"].items()
            lines.append(f"{one['text']} Say yes with --prep '{one['column']}:{key}={value}'")
        return "\n".join([head, *lines, *(f"note: {n}" for n in result["notes"])])
    if "columns" in result and "warnings" in result and "total" in result:
        lines = [f"{result['note']}"]
        lines += [
            f"  {c['name']:24} {c['type']:10} missing {c['missing_pct']:.1f}%  unique {c['unique']:,}"
            for c in result["columns"]
        ]
        lines += [f"warning: {w['column']}: {w['evidence']}" for w in result["warnings"]]
        return "\n".join(lines)
    if "uses" in result and "text" in result:
        return result["text"]
    if "audit_log_intact" in result:
        return show_origin(result)
    if "words" in result and "left_out" in result:
        lines = [result["words"], *result.get("notes", [])]
        return "\n".join(lines + ([result["beside"]["words"]] if "beside" in result else []))
    if "steps" in result and "verdict" in result and "metric" in result:
        return "\n".join(more_rows.lines(result))
    if "met" in result and "given" in result:
        return "\n".join(answer_rules.lines(result))
    if "answer_rules" in result and "words" in result:
        return "\n".join(result["words"]) or "No rules are set for the answers of this table."
    if "curves" in result and "scale" in result:
        return show_curves(result)
    if "groups_tried" in result:
        return "\n".join(weak.lines(result))
    if "groups" in result and "all" in result:
        return show_slices(result)
    if "agreement" in result:
        return show_side_by_side(result)
    if "runs" in result and "reference" in result:
        lines = [result["message"]] if result["message"] else []
        for r in result["runs"]:
            score = f"{r['score']['mean']:.4g} ± {r['score']['sd']:.2g}" if r["score"] else "n/a"
            score += f", expect {r['expected']:.4g} without luck" if "expected" in r else ""
            extra = (
                f"  difference {r['difference']:+.4g}, better in {r['better_folds']}"
                if "difference" in r
                else ""
            )
            if "clear" in r:
                extra += ", clear" if r["clear"] else ", within noise" if "chosen_here" not in r else ""
                extra += f", among {r['many']} comparisons" if "many" in r and "chosen_here" not in r else ""
                extra += ", too small to matter" if r.get("small") else ""
                extra += ", but one of them won a search on these rows" if "chosen_here" in r else ""
            lines.append(f"{r['run']}  {r['label']:36} {result['metric']} {score}{extra}")
        return "\n".join(lines)
    if "more" in result:
        return show_rows(result)
    if "columns" in result and "prediction" in result:
        rows = [result["prediction"], *result["columns"]]
        return "\n".join(
            [
                f"{result['status'].upper()}: {result['rows']:,} rows",
                *([result["read"]] if "read" in result else []),
                *(
                    f"  {c['status']:8} {c['column']:24} PSI {c['psi'] if c['psi'] is None else round(c['psi'], 3)}  missing {'-' if c['missing_now'] is None else format(c['missing_now'], '.1%')}"
                    + (f"  {c['note']}" if c.get("note") else "")
                    for c in rows
                ),
            ]
        )
    return "\n".join(
        f"{k}: {json.dumps(v, ensure_ascii=False, default=str) if isinstance(v, dict | list) else v}"
        for k, v in result.items()
        if k not in ("options", "dialect")
    )


def show_cleaning(result: dict) -> str:
    """What may need cleaning, each with its reason and the step that repairs it."""
    found, ready = result["found"], False
    lines = [f"{result['table']}, {result['note']}"]
    for i, f in enumerate(found, 1):
        lines += [f"{i}. {f['text']}", f"   {f['why']}"]
        ways = [("step", f["steps"])] if f.get("steps") else []
        ways += [(f"step, {c['label']}", c["steps"]) for c in f.get("choices", ()) if c.get("steps")]
        for what, steps in ways:
            ready = True
            for step in steps:
                text = json.dumps(step, ensure_ascii=False, default=str)
                lines.append(f"   {what}: {text if len(text) <= 400 else text[:400] + '…'}")
    lines += [] if found else ["Nothing found."]
    if ready:
        lines.append(
            f"To use steps, write them as a list into a file, then: {command_line(None, 'steps', result['table'])} FILE --add. "
            "Long ones are cut here and whole with --json."
        )
    return "\n".join([*lines, f"note: {result['limits']}"])


def show_origin(result: dict) -> str:
    """Where a prediction file comes from."""
    split, tests = result["split"], len(result["test_evaluations"])
    lines = [result["sentence"], f"  made on {result['predictions']['created']}, unchanged since"]
    lines.append(
        f"  training file {result['training_data']['sha256'][:16]}, {len(result['steps'])} steps on the table"
    )
    if split:
        lines.append(f"  test rows by {split['strategy']}, seed {split['seed']}, opened {tests} times")
    lines += [f"  {e['event']} on {e['time']} by {e.get('by', 'nobody named')}" for e in result["approvals"]]
    lines += [] if result["audit_log_intact"] else ["warning: the audit log was changed by hand"]
    return "\n".join(lines)


def show_curves(result: dict) -> str:
    """How far each column moves the answer, and between which of its values."""
    lines = [f"Run {result['run']}: every answer starts at {result['start']:.4g} ({result['scale']})."]
    for one in result["curves"]:
        told = f"  {one['column']:24} ±{one['size']:<8.3g}"
        if one["points"] and one["size"]:
            low, high = (f(one["points"], key=lambda p: p["adds"]) for f in (min, max))
            said = [f"{p.get('label', p['value'])} ({p['adds']:+.3g})" for p in (low, high)]
            told += f" from {said[0]} to {said[1]}"
        lines.append(told)
    lines += [f"  {' and '.join(p['columns']):24} ±{p['size']:<8.3g} together" for p in result["pairs"]]
    return "\n".join(lines)


def show_slices(result: dict) -> str:
    """The score of a run in each group, with its range."""
    name, lines = result["metric"], []
    for g in [*result["groups"], {"value": "all rows", "rows": None, "range": result["all"]}]:
        near = g["range"]
        count = "" if g["rows"] is None else f"{g['rows']:,}"
        about = (
            f"{short(near['low'])} to {short(near['high'])}" if near.get("low") is not None else near["note"]
        )
        lines.append(f"  {g['value']:28} {count:>10}  {short(near['score']):>9}  {about}")
    head = f"  {result['column']:28} {'rows':>10}  {'score':>9}  95% range"
    return "\n".join([f"{name} by {result['column']}, on validation rows", head, *lines])


def show_side_by_side(result: dict) -> str:
    """Two runs: the sentence, what differs, the scores and the errors in common."""
    lines = [result["sentence"], "", "What differs:"]
    lines += [f"  {s['setting']}: {s['first']} | {s['second']}" for s in result["settings"] if not s["same"]]
    if len(lines) == 3:
        lines.append("  nothing")
    if result["scores"]:
        lines += [
            "",
            f"{'Scores':28} {'run ' + result['runs'][0]['id']:>12} {'run ' + result['runs'][1]['id']:>12}",
        ]
        lines += [
            f"  {s['name']:26} {short(s['first']['mean']):>12} {short(s['second']['mean']):>12}"
            for s in result["scores"]
        ]
    if same := result["agreement"]:
        lines += ["", same["sentence"], same["rule"]]
    return "\n".join(lines)


def show_look(result: dict) -> str:
    """What a new file changes and what was made from the table."""
    hangs, lines = result["hangs"], []
    if result["file"]:
        before = result["before"]
        lines += [
            f"{result['file']}: {result['rows']:,} rows. {result['table']} has {before['rows']:,} now, "
            f"from {before['file']}."
        ]
        lines += ["  the same file, so no number would change"] if result["same_file"] else []
        lines += [f"  {s}" for s in [*result["says"], *result["units"]]]
    lines.append(f"Made from {result['table']}:")
    for t in hangs["tables"]:
        lines += [f"  {t['table']}, a {t['kind']}", *(f"    {f}" for f in t["fixed"])]
    lines += [f"  saved chart {c}" for c in hangs["charts"]] + [
        f"  dashboard {d}" for d in hangs["dashboards"]
    ]
    for r in hangs["results"]:
        why = "only with its run" if r["run"] else f"stays: {r['stays']}" if r["stays"] else None
        lines.append(f"  result {r['place']}, {r['title']}" + (f" ({why})" if why else ""))
    lines += [f"  run {r['run']}, {r['model']}, with --runs" for r in hangs["runs"]]
    lines += [f"  test rows of {t} are set aside again" for t in hangs["test_rows"]]
    return (
        "\n".join(lines) if len(lines) > 1 or result["file"] else f"Nothing was made from {result['table']}."
    )


def show_again(result: dict) -> str:
    """What was made again, with the numbers from before."""
    lines = [result["words"]]
    for t in result["tables"]:
        lines.append(f"  {t['table']}: {t['rows']:,} rows, before {t['rows_before']:,}")
        lines += [f"    {s}" for s in t["says"]]
    for r in result["results"]:
        lines.append(f"  {r['title']}")
        lines += [f"    {line}" for line in r["lines"] or ["no number changed"]]
    lines += [f"  filter moved: {m['was']} is now {m['now']} ({m['what']})" for m in result["moved"]]
    lines += [f"  run {r['run']} is run {r['like']} trained again" for r in result["runs"]]
    lines += [f"note: {r['note']}" for r in result["runs"] if r["note"]]
    lines += [f"warning: {f}" for f in result["fixed"]]
    lines += [f"warning: {k['table']} stayed as it was. {k['why']}" for k in result["kept"]]
    lines += [f"warning: {t['table']}: {t['says']}" for t in result["beside"]]
    lines += [f"warning: {r['title']} stayed as it was. {r['why']}" for r in result["left"]]
    lines += [
        f"warning: run {f['run']} could not be trained again. {f['why']}" for f in result["runs_failed"]
    ]
    return "\n".join(lines)


def short(value: Any) -> str:
    return f"{value:.4g}" if isinstance(value, float) else str(value)


def show_pattern(run: dict) -> str:
    """Groups with what sets them apart, or the most unusual rows with their reasons."""
    from .patterns import called, changed, known_words, returns

    found = run["result"]
    scores = ", ".join(f"{k} {v['mean']:.2f}" for k, v in run["summary"].items())
    lines = [f"Run {run['id']} · {run['label']} · {run['rows']:,} rows · {scores}"]
    if run["task"] == "clustering":
        lines += [
            f"  {called(g)}: {g['rows']:,} row{'s' if g['rows'] != 1 else ''} ({g['share']:.0%}), comes back {returns(g)}. {'; '.join(g['traits']) or 'Close to the average row'}"
            for g in found["groups"]
        ]
        lines += filter(None, [changed(found)])
        if offers := [g for g in found["groups"] if g.get("offered")]:
            said = ", ".join(f"group {g['group']} = {g['offered']['name']}" for g in offers)
            lines.append(
                f"These look like groups named before: {said}. To take the names: ithax-ml name-groups {int(run['id'])} --offered"
            )
    else:
        if run.get("known"):
            lines.append(known_words(run["known"]))
        lines.append(f"{found['flagged']:,} rows flagged. The most unusual ones:")
        for r in found["top"][:10]:
            why = "; ".join(
                f"{x['column']} = {short(x['value'])} (usual: {short(x['usual'])})" for x in r["reasons"]
            )
            which = f"row {r['row']}" if r["id"] is None else f"{run['spec']['id']} {r['id']}"
            lines.append(f"  {r['score']:.3f}  {which}: {why or 'unusual only as a combination'}")
    if "saved" in run:
        lines.append(f"Kept as table '{run['saved']['table']}'.")
    return "\n".join([*lines, *(f"note: {n}" for n in run["notes"])])


def show_groups(result: dict) -> str:
    """The table of groups in columns of even width, with the numbers to the right."""
    heads = result["columns"]
    lines = [[h["label"] for h in heads], *([row[h["key"]] for h in heads] for row in result["rows"])]
    wide = [max(len(line[i]) for line in lines) for i in range(len(heads))]
    text = [
        "  ".join(
            v.rjust(w) if i else v.ljust(w) for i, (v, w) in enumerate(zip(line, wide, strict=True))
        ).rstrip()
        for line in lines
    ]
    checks = [f"look: {c['check']}: {c['detail']}" for c in result["checks"] if not c["ok"]]
    return "\n".join([result["sentence"], "", *text, "", result["method"], *checks, result["scope"]["note"]])


def show_visits(result: dict) -> str:
    lines = [
        result["sentence"],
        "",
        f"'{result['arms'][0]}' minus '{result['arms'][1]}', not adjusted for the visits:",
    ]
    for v in result["visits"]:
        low, high = v["interval"]
        mark = "  (main)" if v["visit"] == result["main_visit"] else ""
        lines.append(f"  {v['visit'][:24]:24} {v['estimate']:+10.4g}  ({low:.4g} to {high:.4g}){mark}")
    checks = [f"look: {c['check']}: {c['detail']}" for c in result["checks"] if not c["ok"]]
    return "\n".join([*lines, "", result["method"], *checks, result["scope"]["note"]])


def _test(project: Project, args: argparse.Namespace) -> Any:
    if args.test == "log":
        return {"tests": project.test_log(args.question), "questions": project.test_questions()}
    if args.test == "again":
        return project.test_again(args.number)
    if args.test == "question":
        closed = True if args.close else False if args.open else None
        if closed is None and args.adjust is None:
            raise PipelineError("Say what to change: --close, --open or --adjust.", "usage")
        return project.set_question(args.name, closed, args.adjust)
    if args.test == "plan":
        given = {k: getattr(args, k) for k in ("smallest", "rows", "spread", "base", "power")}
        return project.plan_rows(args.kind, **given)
    shared = {"where": args.where, "family": args.family}
    if args.test == "ab":
        shared |= {k: getattr(args, k) for k in ("control", "label", "planned", "control_share", "chances")}
        shared |= {"versions": args.only, "smallest_effect": args.smallest}
        return project.compare_ab(args.table, args.version, args.outcome, **shared)
    if args.test == "groups":
        shared |= {"groups": args.only, "pair": args.pair, "one_row": args.one_row}
        shared |= {"method": "rank" if args.rank else None, "permutation": args.shuffle}
        shared |= {"control": args.control, "baseline": args.baseline, "chances": args.chances}
        shared |= {"equal_within": args.equal_within}
        return project.compare_groups(
            args.table, args.value, args.group, smallest_effect=args.smallest, **shared
        )
    if args.test == "columns":
        given = {
            "method": args.method,
            "factors": args.equal,
            "exact": args.exact or None,
            "within": args.within,
        }
        shared |= {k: v for k, v in given.items() if v}
        return project.relate(args.table, args.first, args.second, **shared)
    if args.test == "shares":
        shared |= {k: getattr(args, k) for k in ("label", "expected", "person", "moment")}
        return project.compare_shares(args.table, args.outcome, moments=args.only, **shared)
    if args.test == "agreement":
        shared |= {k: getattr(args, k) for k in ("kind", "weights", "order")}
        return project.check_agreement(args.table, args.columns, **shared)
    if args.test == "survey":
        shared |= {k: getattr(args, k) for k in ("weight", "layers", "units", "label", "by", "join_single")}
        return project.survey_estimates(args.table, args.outcome, factors=args.factors or None, **shared)
    if args.test == "trend":
        group, series = args.series or (None, None)
        shared |= {"every": args.every, "combine": args.combine, "group": group, "series": series}
        return project.time_trend(args.table, args.value, args.time, **shared)
    if args.test == "steps":
        return project.compare_steps(
            args.table, args.outcome, args.steps, label=args.label, order=args.order, **shared
        )
    pairs = [r.partition("=") for r in args.reference]
    if wrong := next((r for r, (_, sign, _) in zip(args.reference, pairs, strict=True) if not sign), None):
        raise PipelineError(f"'{wrong}' is not a reference. Write arm=placebo.", "usage")
    references = {factor: label for factor, _, label in pairs}
    shared |= {"products": args.product or None, "averages": args.averages, "weights": args.weights}
    shared |= {k: getattr(args, k) for k in ("model", "exposure", "order", "alike", "fill_blanks")}
    return project.regression(
        args.table, args.outcome, args.factors, cluster=args.cluster, references=references or None, **shared
    )


def show_test(result: dict) -> str:
    """One test: the answer, its numbers and what to check."""
    lines = [result["sentence"], *([result["verdict"]] if result.get("verdict") else []), ""]
    for t in result.get("terms", []):
        low, high = t["interval"]
        said = "" if t["p"] is None else f"  p {t['p']:.3g}"
        lines.append(f"  {t['term'][:32]:32} {t['estimate']:+10.4g}  ({low:.4g} to {high:.4g}){said}")
    for one in result.get("averages", []):
        name = one["group"] + (f", {one['within']}" if one.get("within") else "")
        if one["estimate"] is None:
            lines.append(f"  {name[:32]:32}  no rows to tell")
        else:
            low, high = one["interval"]
            lines.append(f"  {name[:32]:32} {one['estimate']:10.4g}  ({low:.4g} to {high:.4g})")
    for one in result.get("pairs", []):
        name = f"{one['first']} - {one['second']}" + (f", {one['within']}" if one.get("within") else "")
        size = next(
            (one[k] for k in ("difference", "odds_ratio", "rate_ratio", "estimate", "chance") if k in one),
            None,
        )
        span = "({:.4g} to {:.4g})".format(*one["interval"]) if one["interval"] else ""
        said = "" if one["p"] is None else f"  adjusted p {one['p']:.3g}"
        lines.append(f"  {name[:32]:32} {size:+10.4g}  {span}{said}")
    for one in result.get("layers", []):
        size = "nothing to compare" if one["odds_ratio"] is None else f"{one['odds_ratio']:10.3g}"
        span = "({:.3g} to {:.3g})".format(*one["interval"]) if one["interval"] else ""
        lines.append(f"  {str(one['layer'])[:32]:32} {size}  {span}  {one['n']:,} rows")
    for name, one in zip(("lower limit", "upper limit"), result.get("limits") or [], strict=False):
        if isinstance(one, dict):
            low, high = one["interval"]
            lines.append(f"  {name:32} {one['value']:10.4g}  ({low:.4g} to {high:.4g})")
    for one in result.get("raters", []):
        size = "" if one["kappa"] is None else f"kappa {one['kappa']:.2f}"
        lines.append(f"  {one['first']} and {one['second']}: {one['same']:.0%} the same, {size}")
    effect = result.get("effect") or {}
    if effect.get("value") is not None:
        lines.append(f"{effect['name']} {effect['value']:.3g}")
    checks = [f"look: {c['check']}: {c['detail']}" for c in result["checks"] if not c["ok"]]
    before = [result["earlier"]["text"]] if result.get("earlier") else []
    logged = f"Test {result['number']} in the log."
    return "\n".join([*lines, result["method"], *checks, result["scope"]["note"], *before, logged])


def show_plan(result: dict) -> str:
    """How many rows a test needs, also for smaller and larger differences."""
    unit = "" if result["kind"] == "average" else " points"
    lines = [result["sentence"], "", f"  {'Smallest difference':>20}  {'Rows per group':>15}"]
    for one in result["others"]:
        rows = "over 10,000,000" if one["rows"] is None else f"{one['rows']:,}"
        said = f"{one['smallest'] * (100 if unit else 1):.4g}{unit}"
        lines.append(f"  {said:>20}  {rows:>15}")
    return "\n".join([*lines, "", result["method"], *(f"note: {n}" for n in result["notes"])])


def show_tests(result: dict) -> str:
    """The log, with the tests of each question together."""
    asked = {q["name"]: q for q in result["questions"]}
    lines = []
    for name in dict.fromkeys(t["family"] for t in result["tests"]):
        those, q = [t for t in result["tests"] if t["family"] == name], asked.get(name, {})
        closed = ", closed" if q.get("closed") else ""
        lines.append(f"{name or 'No question of their own'} ({those[0]['adjusted_by']}{closed})")
        for t in those:
            numbers = [f"{k} {'' if t[v] is None else format(t[v], '.3g'):8}" for k, v in _P_VALUES]
            said = [v if isinstance(v, list) else [v] for k, v in t["variables"].items() if k in _WHO]
            columns = ", ".join(str(v) for one in said for v in one)
            lines.append(
                f"  {t['number']:>4}  {'  '.join(numbers)}  {t['table']}: {columns}  {t['note'] or ''}".rstrip()
            )
        lines += [f"  {c['time'][:10]}  {c['text']}" for c in q.get("changes", [])]
    return "\n".join(lines) or "No test was done yet."


_P_VALUES = (("p", "p"), ("adjusted", "p_adjusted"))
_WHO = ("columns", "value", "group", "version", "first", "second", "outcome", "factors", "time", "event")


def show_since(result: dict) -> str:
    """The findings of an overview beside those from before."""
    lines, last = [result["words"]], None
    for one in result["since"]:
        if one["status"] != last:
            last = one["status"]
            lines.append(f"{overview_again.WORDS[last]}:")
        lines.append(f"  {one['now'] or one['was']}")
        if one["now"] and one["was"] and one["now"] != one["was"]:
            lines.append(f"    before: {one['was']}")
        lines += [f"    {one['why']}"] if one["why"] else []
    return "\n".join([*lines, *(f"note: {n}" for n in result["notes"])])


def show_overview(result: dict) -> str:
    found = result["findings"] if result["all"] else result["findings"][:5]
    head = f"What stands out in {result['table']}"
    lines = [head + (f", with a look at {result['understand']}" if result["understand"] else "")]
    for number, f in enumerate(found, 1):
        lines.append(f"{number}. {f['sentence']}")
        if f.get("hint"):
            lines.append(f"   {f['word']}: {f['hint']}")
        if f.get("inside"):
            lines.append(f"   {f['inside']['text']}")
    lines += [result["nothing"]] if result["nothing"] else []
    if len(found) < len(result["findings"]):
        lines.append(f"{len(result['findings']) - len(found)} more with --all.")
    lines += [f"question: {q['text']} {q['why']}" for q in result["questions"][:1]]
    if result.get("could_predict"):
        lines.append("What you could predict:")
        lines += [f"  {c['column']}: {c['why']}" for c in result["could_predict"]]
    if result["asleep"]:
        lines.append(f"Set test rows aside, then see what goes with {result['target']}.")
    return "\n".join([*lines, *(f"note: {n}" for n in result["notes"]), result["scope"]["note"]])


def show_blanks(result: dict) -> str:
    lines = []
    for g in result["groups"]:
        lines.append(f"{g['text']} {g['clue'] or ''}".strip())
        lines += [f"  {g['why']}"] if g["why"] else []
    return "\n".join([*lines, *([f"note: {result['note']}"] if result["note"] else []), result["scope"]])


def show_about(result: dict) -> str:
    if len(result["columns"]) == 2:
        sure = (
            f"{result['word'].capitalize()}. Strength {result['hint']}, from 0 to 1."
            if result["link"]
            else None
        )
        lines = [result.get("text"), sure, (result.get("inside") or {}).get("text"), result["note"]]
    else:
        lines = [result["blanks"] or "No blanks.", *result["odd"]]
        lines += [f"Goes with {k['column']}: {k['word']}, {abs(k['strength']):.2f}" for k in result["with"]]
        lines += [result["note"], (result["time"] or {}).get("text")]
    return "\n".join([*filter(None, lines), result["scope"]["note"]])


def show_versus(result: dict) -> str:
    lines = [result["text"]]
    lines += [
        f"  {c['column']:24} {c['status']:8} {c['text']}"
        for c in result["columns"]
        if c["status"] in ("changed", "new", "gone")
    ]
    scopes = [f"{t}: {note}" for t, note in result["scopes"].items()]
    return "\n".join([*lines, *(f"note: {n}" for n in result["notes"]), *scopes])


def show_measures(result: dict) -> str:
    lines = [f"{c}: one measure" for c, by in result["measures"].items() if not by]
    for m in result["facts"]:
        lines.append(f"{m['column']}, by {m['by']}:")
        lines.append(f"  {'':24} {'rows':>9} {'smallest':>10} {'median':>10} {'largest':>10}")
        for p in m["parts"]:
            numbers = " ".join(
                f"{'' if p[k] is None else f'{p[k]:.4g}':>10}" for k in ("min", "median", "max")
            )
            lines.append(f"  {p['label'][:24]:24} {p['rows']:>9,} {numbers}")
        lines += [f"  {r['text']}" for r in m["repeats"]]
        if m["repeated"] > len(m["repeats"]):
            lines.append(f"  {m['repeated'] - len(m['repeats']):,} more were entered twice.")
    return "\n".join(lines) or "Nobody said yet that a column holds several measures."


def show_clustermap(result: dict) -> str:
    lines = []
    if result["by"]:
        lines.append("Standard deviations from the average of all rows:")
        head = [f"{c[:11]:>11}" for c in result["columns"]]
        lines.append(f"{result['by'][:24]:24} " + " ".join(head))
        for name, row in zip(result["rows"], result["values"], strict=True):
            lines.append(
                f"{name[:24]:24} " + " ".join(f"{'' if v is None else f'{v:+.2f}':>11}" for v in row)
            )
    else:
        lines.append(f"Columns, alike ones together: {', '.join(result['columns'])}")
        part = f" among the first {result['looked_at']} of {result['of_columns']} columns"
        part = part if result["of_columns"] > result["looked_at"] else ""
        lines.append(f"Strongest pairs{part} ({result['method']}):")
        lines += [
            f"  {p['value']:+.2f}  {p['first']} and {p['second']}" for p in result["pairs"][:15] if p["value"]
        ]
    notes = [*filter(None, [result["doubt"]]), *result["notes"]]
    return "\n".join([*lines, *(f"note: {n}" for n in notes), result["scope"]["note"]])


def show_split(split: dict) -> str:
    """How many rows are where, and what is still to be answered."""
    rows, settings, found = split["rows"], split["settings"], split.get("related") or {}
    lines = [
        f"split {split['id'][:8]} of {split['table']}: {rows['test']:,} test rows, locked; {rows['dev']:,} rows to "
        f"learn from in {settings['folds']} folds ({settings['strategy']}, seed {settings['seed']})"
    ]
    if split.get("ahead"):
        lines.append(split["ahead"])
    if settings.get("keep"):
        lines.append(f"The test rows are those of {settings['keep']}.")
    if outcomes := split["outcome_rows"]:
        names = split["labels"] or split["classes"]
        rarest = min(
            range(len(names)), key=lambda i: outcomes["test"][i] + sum(f[i] for f in outcomes["folds"])
        )
        shares = [f"{f[rarest] / sum(f):.1%}" for f in [outcomes["test"], *outcomes["folds"]] if sum(f)]
        first = "test rows, then per fold" if rows["test"] else "per fold"
        lines.append(f"'{names[rarest]}' in the {first}: {', '.join(shares)}")
    lines += [f"note: {w}" for w in split["warnings"]]
    for q in found.get("questions", [])[:1]:
        lines.append(f"question: {q['question']} {q['text']}")
        yes, no = [f"{q['column']}={q['use']}"], ["--independent", q["column"]]
        lines.append(f"  yes: {command_line(None, 'roles', split['table'], *yes)}, then split again")
        lines.append(f"  no:  {command_line(None, 'roles', split['table'], *no)}")
    if copies := found.get("copies"):
        beside = found.get("beside")
        if found.get("unsure"):
            what = f"{'row is' if copies == 1 else 'rows are'} the same as another row"
        else:
            what = f"{'row is an exact copy' if copies == 1 else 'rows are exact copies'} of another row"
        lines.append(
            f"note: {copies:,} {what}{f', apart from {listed(beside)}' if beside else ''}. See: ithax-ml clean"
        )
    return "\n".join(lines)


def show_combined(result: dict) -> str:
    """What a combination would give: how rows match, what to watch and the first rows."""
    recipe, lines = result["recipe"], [result["sentence"]]
    lines += [f"{b['column']}: {b['says']}" for b in result.get("groups", {}).get("by", []) if b["says"]]
    if fewest := result.get("groups", {}).get("fewest"):
        few = "; ".join(f"{g['group']} ({g['rows']:,})" for g in fewest)
        lines.append(f"Smallest groups: {few}")
    several = "links" in recipe
    for link, facts in zip(recipe.get("links", [recipe]), result.get("links", []), strict=False):
        if several and "sentence" in facts:
            lines += ["", facts["sentence"]]
        if link.get("on"):
            pairs = ", ".join(a if a == b else f"{a} = {b}" for a, b in link["on"])
            lines.append(f"Matched on: {pairs}{', as last time' if facts.get('before') else ''}")
        for side in filter(None, (facts.get("left"), facts.get("right"))):
            if side["examples"]:
                lines.append(f"Only in {side['table']}, for example: {', '.join(side['examples'])}")
    lines += [f"note: {w}" for w in result["warnings"]]
    for one in result.get("equations", []):
        if one.get("wrong"):
            lines.append(f"note: {one['name']} can't be worked out. {one['wrong']}")
        elif one.get("blank"):
            lines.append(f"note: {one['name']} is blank in {one['blank']} of these {one['looked_at']} rows.")
    if result["ready"]:
        shown = {
            **result["preview"],
            "more": False,
            "note": "Add --save NAME to keep the table with all its rows.",
        }
        lines += ["", result["preview"]["about"], show_rows(shown)]
    return "\n".join(lines)


def show_remote(result: dict) -> str:
    """What a database answered: its test, its tables, or the columns of one."""
    name = result["connection"]
    if "says" in result:
        return "\n".join([f"{name}: {result['says']}", *(f"warning: {w}" for w in result["warns"])])
    lines = []
    if "columns" in result:
        for c in result["columns"]:
            words = [c["type"], c.get("about"), c.get("note"), "looks personal" if c["personal"] else None]
            words += [] if c["usable"] else ["can't be copied"]
            lines.append(f"  {c['name']}: {', '.join(filter(None, words))}")
        for one in result.get("history", [])[:20]:
            words = [f"version {one['version']}", (one["time"] or "")[:16].replace("T", " "), one["what"]]
            lines.append(f"  {', '.join(filter(None, words))}")
        return "\n".join([f"{name}:{result['table']['schema']}.{result['table']['name']}", *lines])
    for t in result["tables"]:
        rows = "rows not known" if t.get("rows") is None else f"about {t['rows']:,} rows"
        lines.append(
            f"  {name}:{t['schema']}.{t['name']}  {rows}" + (f"  {t['about']}" if t.get("about") else "")
        )
    return "\n".join(lines) or "No table like this."


def _group(store: Store, args: argparse.Namespace) -> dict:
    """What a summary of one table would give, or the saved one."""
    from . import combine, grouping

    if args.like:
        if any(v for k, v in vars(args).items() if k in ("by", "keep_empty", "leave_blanks", "measure", "order", "own", "equation")):  # fmt: skip
            raise PipelineError(
                "With --like, the settings come from the saved table. Leave out the others.", "usage"
            )
        recipe = combine.again(store, args.like, args.table, [])
    else:
        by = [
            one
            for text in args.by
            for one in grouping.written(dict([text.split("=", 1)]) if "=" in text else text)
        ]
        for column in (*args.keep_empty, *args.leave_blanks):
            if column not in [k["column"] for k in by]:
                raise PipelineError(f"Name {column} among the columns to group by, too.", "usage")
        for key in by:
            key |= {"empty": True} if key["column"] in args.keep_empty else {}
            key |= {"blanks": False} if key["column"] in args.leave_blanks else {}
        recipe = {
            "how": "groups",
            "base": args.table,
            "by": by,
            "measures": _measures(args.measure) or None,
            "order": args.order,
            "own": [{"name": n, "sql": text} for n, text in args.own] or None,
            "equations": [{"name": n, "formula": text} for n, text in args.equation] or None,
        }
    if not args.save:
        return combine.check(store, **recipe, sample={"rows": args.rows} if args.rows else None)
    if args.rows:
        raise PipelineError("A saved table has all rows. Leave out --rows.", "usage")
    return combine.save(store, args.save, **_fits(args), **recipe)


def _stacking(args: argparse.Namespace) -> dict:
    """The names and the way of reading for tables under each other."""
    names: dict[str, dict[str, str]] = {}
    for column, name in args.rename:
        table = next((t for t in args.tables if column.startswith(f"{t}.")), None)
        if table is None:
            raise PipelineError(f"Write --rename as TABLE.COLUMN=NAME, not {column}={name}.", "usage")
        names.setdefault(table, {})[column[len(table) + 1 :]] = name
    return {"rename": names or None, "read": dict(args.read) or None}


def show_nearly(result: dict) -> str:
    """Names without a match, and those of the other table that are nearly the same."""
    mine, other = result["column"][0], result["other"]
    lines = [f"{result['values']:,} names of {mine} in {result['table']} have no match in {other}."]
    if "asks" in result:
        return f"{lines[0]} Comparing them takes about {result['asks']['seconds']} seconds or longer. Add --accept-time."
    for pair in result["pairs"]:
        rows = f"{pair['value']} ({pair['rows']:,} row{'s' * (pair['rows'] != 1)})"
        if pair["to"]:
            lines.append(f"  {rows} is perhaps {pair['to']}")
        else:
            lines.append(f"  {rows} could be {' or '.join(c['value'] for c in pair['candidates'])}")
    if result["without"]:
        lines.append(f"Nothing similar: {', '.join(w['value'] for w in result['without'][:10])}")
    if result["pairs"]:
        first = result["pairs"][0]
        there = first["to"] or first["candidates"][0]["value"]
        lines.append(f'If a pair is right, combine with --same "{first["value"]}={there}".')
    return "\n".join(lines)


def _near(store, args) -> dict:
    from . import near

    if args.answers:
        if not args.id:
            raise PipelineError("Say with --id which column the IDs in your file are from.", "usage")
        rows = csv.reader(io.StringIO(_file_text(args.answers, "utf-8-sig"), newline=""))
        lines = [[w.strip() for w in line] for line in rows if any(line)]
        lines = lines[1:] if lines and lines[0][-1].lower() == "answer" else lines  # names of columns
        if wrong := [n for n, w in enumerate(lines, 1) if len(w) != 3 or w[2].lower() not in near.ANSWERS]:
            raise PipelineError(
                f"Answer {wrong[0]} needs two IDs and one of: {', '.join(near.ANSWERS)}.", "usage"
            )
        said = {kind: [w[:2] for w in lines if w[2].lower() == kind] for kind in near.ANSWERS}
        return near.answer(store, args.table, args.id, **said)
    ways = []
    for way in args.together or []:
        column, sign, letters = way.rpartition(":")
        ways.append({"column": column, "letters": int(letters)} if sign and letters.isdigit() else way)
    compare = dict(args.compare) if args.compare else None
    return near.near(store, args.table, compare, ways or None, args.id, args.shown)


def show_near(result: dict) -> str:
    """Pairs that may be the same, one below the other, or what was saved."""
    from . import near

    if "pairs" not in result:
        kept = ", ".join(f"{n:,} {kind}" for kind, n in result["answered"].items())
        lines = [f"Saved: {kept}."]
        if result["name"]:
            use = " It keeps these rows together in a split." if result["group"] else ""
            lines.append(
                f"{result['name']} is the same for {plural(result['rows'], 'row')} in {plural(result['groups'], 'group')}.{use}"
            )
        return "\n".join([*lines, *([result["note"]] if result["note"] else [])])
    lines = [
        f"Are these the same? {result['likely']:,} pairs are very alike and {result['perhaps']:,} perhaps the same, of "
        f"{result['compared']:,} compared. Looked at {result['note']}."
    ]
    if n := result["equal"]:
        lines.append(
            f"{plural(n, 'row')} {'is' if n == 1 else 'are'} the same as an earlier one in everything but "
            f"{result['id']}, so {'it is' if n == 1 else 'they are'} not among the pairs. A step that removes repeated rows "
            "takes them away, with the other columns as its columns."
        )
    if result["hidden"]:
        lines.append(near.HIDDEN)
    for number, pair in enumerate(result["pairs"], 1):
        if pair["alike"] == "little" and number > 5:
            lines.append("The other pairs are little alike.")
            break
        lines += [
            "",
            f"{number}. {' and '.join(map(str, pair['ids'])) if pair['ids'] else 'A pair'}, {pair['alike']} alike",
        ]
        for one in pair["values"]:
            a, b = ("blank" if v is None else v for v in one["values"])
            lines.append(f"   {one['column']}: {a}" + ("" if a == b else f"  |  {b}"))
    if result["naming"]:
        return "\n".join([*lines, "", f"Save your answers with --id {result['id']} --answers FILE.csv."])
    return "\n".join([*lines, "", "No column is different in every row, so answers cannot be saved."])


def show_similar(result: dict) -> str:
    """Values that may be the same, with a step that a person can shorten."""
    if asks := result.get("asks"):
        return (
            f"{result['column']} has {result['values']:,} different values. Comparing them takes about "
            f"{asks['seconds']} seconds or longer. Add --accept-time to go on."
        )
    if not result["groups"]:
        return f"No spellings of {result['column']} look alike. Looked at {result['note']}."
    lines, pairs = [f"Are these the same? Looked at {result['note']}."], {}
    for group in result["groups"]:
        others = ", ".join(f"{v['value']} {v['rows']:,}" for v in group["values"])
        maybe = "  (perhaps a typing error)" if group["kind"] == "perhaps" else ""
        lines.append(f"  {group['to']} {group['rows']:,}: {others}{maybe}")
        pairs |= group["replace"]
    if result["more"]:
        lines.append(f"  and {result['more']:,} more")
    step = [{"op": "replace", "column": result["column"], "values": pairs}]
    lines += [
        "To replace them, keep what is right of this in a file, such as same.json, and add it to the other steps with "
        "ithax-ml steps TABLE same.json --add:"
    ]
    return "\n".join([*lines, json.dumps(step, ensure_ascii=False)])


def show_parts(result: dict) -> str:
    """The new columns, and the rows that do not have as many parts."""
    names = [s["name"] for s in result["steps"]]
    lines = [
        f"{result['column']} {'is split' if result['saved'] else 'can be split'} into {', '.join(names)}."
    ]
    lines += [f"  {s['name']} = {s['formula']}" for s in result["steps"]]
    if result["more"]:
        kept = "the last column holds the rest" if "mark" in result else "what is left over is not kept"
        lines.append(f"{plural(result['more'], 'row')} with more parts: {kept}.")
    if result["fewer"]:
        lines.append(f"{plural(result['fewer'], 'row')} with fewer parts: the last columns are blank there.")
    lines.append(f"Counted in {result['note']}.")
    return "\n".join(
        lines if result["saved"] else [*lines, "Nothing is saved yet. Add --save to make the columns."]
    )


def show_reshaped(result: dict) -> str:
    """The new table before it is made: its size, what to watch, and rows before and after."""
    lines = [result["sentence"], *(f"note: {w}" for w in result["warnings"])]
    if not result["ready"]:
        lines += [
            f"{f['name']}: {len(f['columns'])} columns, {f['columns'][0]} to {f['columns'][-1]}"
            for f in result.get("found", [])
        ]
        lines += [", ".join(result[k]) for k in ("lists", "naming") if result.get(k)]
        return "\n".join(lines)
    now = f"{result['rows']:,} rows and {result['columns_after']:,} columns"
    lines.append(f"{result['rows_before']:,} rows and {result['columns_before']:,} columns become {now}.")
    for title in ("before", "after"):
        lines += [
            "",
            f"{title.capitalize()}:",
            show_rows(result[title] | {"more": False, "note": "", "notes": []}).rstrip(),
        ]
    return "\n".join([*lines, "Add --save NAME to keep the table with all its rows."])


def _words(text: str) -> list[str]:
    return [w.strip() for w in text.split(",") if w.strip()]


def _reshape(store, args) -> dict:
    from . import reshape

    if sum(map(bool, (args.names, args.entries, args.swap))) > 1:
        raise PipelineError("Choose one of --names, --entries and --swap.", "usage")
    if args.as_text and not args.swap:
        raise PipelineError("--as-text needs --swap.", "usage")
    if args.entries or args.swap:
        wrong = args.families or args.row or args.summary or args.most is not None
        if wrong or (args.swap and (args.counter or args.drop_blank)) or (args.entries and args.values):
            raise PipelineError(
                "--entries goes with --counter and --drop-blank, and --swap with --values and --as-text.",
                "usage",
            )
        recipe = {
            "way": "entries",
            "names": args.entries,
            "counter": args.counter,
            "drop_blank": args.drop_blank,
        }
        if args.swap:
            recipe = {"way": "swap", "names": args.swap, "values": args.values, "as_text": args.as_text}
    elif args.names:
        if args.families or args.counter or args.drop_blank:
            raise PipelineError(
                "--names goes the other way. Leave out the families, --counter and --drop-blank.", "usage"
            )
        recipe = {"way": "columns", "names": args.names, "values": args.values, "row": args.row}
        recipe |= {"summary": args.summary} | ({"most": args.most} if args.most is not None else {})
    else:
        if args.values or args.row or args.summary or args.most is not None:
            raise PipelineError("--values, --row, --summary and --most need --names.", "usage")
        families: Any = args.families
        if any("=" in f for f in families):
            own = [f.partition("=") for f in families]
            if plain := [name for name, sign, _ in own if not sign]:
                raise PipelineError(f"Say which columns {plain[0]} has: {plain[0]}=column,column.", "usage")
            families = {name: _words(columns) for name, _, columns in own}
        recipe = {"way": "rows", "families": families, "counter": args.counter, "drop_blank": args.drop_blank}
    if args.save:
        return reshape.save(store, args.save, args.table, **_fits(args), **recipe)
    return reshape.check(store, args.table, **recipe)


def show_summary(result: dict) -> str:
    from .report_page import plain_rows

    lines = [result["title"], result["text"]]
    lines += [f"{summary.LEVELS[c['level']]}: {c['text']}" for c in result["cautions"]]
    for part in result["more"]:
        lines += ["", part["title"], *filter(None, [part.get("text")])]
        if part.get("rows"):
            lines.append(plain_rows(part))
        lines += filter(None, [part.get("note")])
    if added := result.get("added"):
        lines += ["", "This is already in the report." if added["again"] else "Added to the report."]
    return "\n".join(lines)


def show_tried(result: dict) -> str:
    changed = ", ".join(f"{c} = {result['values'][c]}".replace("None", "blank") for c in result["changed"])
    lines = [f"Starting from {result['start']}" + (f", with {changed}" if changed else ""), result["said"]]
    if result["reasons"]:
        lines += [
            f"  {r['contribution']:+10.4g}  {r['feature']} = {r['value']}" for r in result["reasons"][:12]
        ]
    return "\n".join([*lines, *(f"note: {n}" for n in result["notes"]), result["careful"]])


def show_note(run: dict) -> str:
    about, was = run["about"], f", trained as {run['trained_as']}" * (run["trained_as"] != run["label"])
    marks = ["Favourite."] * about["favourite"] + ["Hidden from the list."] * about["hidden"]
    lines = [*notes.in_words(about), *marks] or ["Nothing written yet."]
    return "\n".join([f"Run {run['id']}, {run['label']}{was}", *lines])


def show_report(result: dict) -> str:
    from .holds import NOT_JUDGED

    held = ["", "What this file holds:", *(f"  {line}" for line in result["holds"]["said"]), NOT_JUDGED]
    if result["file"]:
        return "\n".join([f"Wrote {len(result['results'])} result(s) to {result['file']}.", *held])
    lines = report_words.contents(result)
    return "\n".join(
        [*lines, *held] if result["results"] else [*lines, f"No result is kept yet. {HOW_TO_ADD}"]
    )


def show_rows(result: dict) -> str:
    """A query result as aligned columns."""

    def text(value: Any) -> str:
        value = "" if value is None else " ".join(str(value).split())
        return value if len(value) <= 40 else value[:39] + "…"

    names, rows = result["columns"], result["rows"]
    lines = [[text(n) for n in names], *([text(r[n]) for n in names] for r in rows)]
    widths = [max(map(len, column)) for column in zip(*lines, strict=True)]
    right = [all(isinstance(r[n], int | float) or r[n] is None for r in rows) for n in names]
    out = [
        "  ".join(
            v.rjust(w) if r else v.ljust(w) for v, w, r in zip(line, widths, right, strict=True)
        ).rstrip()
        for line in lines
    ]
    shown = (
        f"The first {len(rows):,} rows. Use --limit for more." if result["more"] else f"{len(rows):,} row(s)."
    )
    return "\n".join(
        [*out, "", " ".join(filter(None, [shown, result["note"], result.get("apart")])), *result["notes"]]
    )


def show_outcomes(result: dict) -> str:
    lines = [
        f"{result['target']}: {result['different']:,} different outcomes, {result['blank']:,} rows without one"
    ]
    for one in result["outcomes"]:
        now_ = (
            "" if one["becomes"] == one["name"] else f"  becomes {one['becomes'] or 'unknown, so not used'}"
        )
        lines.append(f"  {one['rows']:>9,}  {one['name']}{now_}")
    for pair in result["alike"]:
        how = "looks like" if pair["kind"] == "the same" else "may be a typing error of"
        lines.append(
            f"{pair['from']} ({pair['rows']:,}) {how} {pair['to']} ({pair['to_rows']:,}). "
            "To join them: "
            + command_line(None, "outcomes", result["table"], "--name", f"{pair['from']}={pair['to']}")
        )
    if result["names"]:
        lines.append(f"Models will learn {len(result['after']):,} outcomes. New names need a new split.")
    return "\n".join(lines)


def show_target(result: dict) -> str:
    lines = [
        f"{result['target']}: {result['rows']:,} rows, middle {result['middle']:,.4g}, average {result['average']:,.4g}, "
        f"skewness {result['skewness']:.2f}"
    ]
    for name, one in result["scales"].items():
        said = f"skewness {one['skewness']:.2f}" if one["fits"] else one["why"]
        lines.append(f"  {name:10} {said}")
    if result["words"]:
        lines.append(result["words"])
    if result["suggested"]:
        lines.append(f"Try both: ithax-ml train MODEL --grid target.scale=none,{result['suggested']}")
    return "\n".join(lines)


def _without_rows(given: list[str], why: str | None, by: str | None) -> dict[str, dict]:
    """`5=same:3` as `{"5": {"do": "same", "like": "3"}}`."""
    out: dict[str, dict] = {}
    for one in given:
        code, _, rule = one.partition("=")
        do, _, like = rule.partition(":")
        out[code] = {k: v for k, v in (("do", do), ("like", like)) if v}
        if do:
            out[code] |= {k: v for k, v in (("why", why), ("by", by)) if v}
    return out


def show_known_steps(result: dict) -> str:
    lines = [f"{result['metric']} for the rows of each step when no training row had it. Lower is better."]
    lines.append(f"  {'step':24} {'rows':>7} {'the rule':>10} {'average':>10} {'learned':>10}")
    lines += [
        f"  {s['name'][:24]:24} {s['rows']:>7,} {s['rule']:>10.4g} {s['average']:>10.4g} {s['known']:>10.4g}"
        for s in result["steps"]
    ]
    if n := result["left_out"]:
        lines.append(
            f"{plural(n, 'step')} left out of the trial, such as those with fewer than {result['fewest']} rows."
        )
    return "\n".join([*lines, result["words"]])


def show_live(result: dict) -> str:
    """One line per period, and a verdict for the newest one that can be judged."""
    if not result["periods"]:
        return f"No use of {result['model']} was recorded yet. Add --watch to score, stream or serve."
    lines, metric, limits = [], result["metric"], result["limits"]
    if drift := result["drift"]:
        lines.append(f"Drift {drift['status'].upper()}: {drift['rows']:,} rows since {drift['from']}")
        lines += [
            f"  {c['status']:8} {c['column']}: shift {c['psi']:.3f}"
            + (f", {c['new_rows']:,} rows with a new value" if c.get("new_rows") else "")
            for c in result["columns"]
            if c["status"] in ("warning", "alert") and c["psi"] is not None
        ]
    elif result["task"] != "forecasting":
        lines.append(f"No verdict on drift yet: no {result['every']} has {limits['rows']:,} rows.")
    if result.get("unit"):
        lines.append(f"warning: {result['unit']}")
    for one in result.get("expected_categories", []):
        lines.append(
            f"{one['column']}: {one['rows']:,} rows with {one['name']}, which had no training rows. "
            f"{one['known']:,} have a known outcome{'. Train again' if one['again'] else ''}."
        )
    if chances := result["chances"]:
        verdict = f"Chances {chances['verdict'].upper()}: " if chances["verdict"] else ""
        lines += [verdict + chances["words"]] if chances["words"] else []
        lines += [
            f"  {name:13} said {g['said']:4.0%}, happened {g['happened']:4.0%} ({g['low']:.0%} to {g['high']:.0%})"
            for name, g in zip(("lowest risk", "middle", "highest risk"), chances["groups"], strict=False)
        ]
        if result["waiting"] and result["waiting"]["why"] == "day":
            result["waiting"]["words"] += " Say it with --complete-until 2025-01-31."
        elif result["waiting"] and result["waiting"]["why"] == "unit":
            result["waiting"]["words"] += " Say it with --unit."
    elif accuracy := result["accuracy"]:
        lines.append(
            f"Accuracy {accuracy['status'].upper()}: {metric} {accuracy['score']:.4g} "
            f"({accuracy['low']:.4g} to {accuracy['high']:.4g}) from {accuracy['known']:,} outcomes"
            + (f"; {result['expected']:.4g} in validation" if result["expected"] is not None else "")
        )
    if held := [p for p in result["periods"] if "inside" in p]:
        last = held[-1]
        lines.append(
            f"{last['inside']:.0%} of the outcomes since {last['from']} lay inside the range of their answer; "
            f"{last['promised']:.0%} were promised."
        )
    lines += [result[k]["words"] for k in ("waiting", "question") if result[k]]
    lines += [result[k] for k in ("expected_note", "asked_again", "counted_same") if result[k]]
    if result["question"]:
        lines.append("Say what that means: --silence no (it did not happen) or --silence unknown.")
    if result["silent"]:
        lines.append(f"{result['silent']:,} rows without news count as '{result['arrival']['no']}'.")
    if handled := result.get("handled"):
        lines.append(handled["words"])
    lines.append(
        f"{result['every']:10} {'rows':>10} {'shift':>8}"
        + (f" {'known':>8} {metric:>10}" if metric else f" {'known':>8} {'happened':>10}" if chances else "")
    )
    for p in result["periods"]:
        shift = (p.get("shift") or {}).get("(prediction)")
        line = f"{p['from']:10} {p['rows']:>10,} {'-' if shift is None else short(shift):>8}"
        score = "-" if p.get("score") is None else short(p["score"])
        known = f" {p['known']:>8,} {p['events']:>10,}" if chances else ""
        lines.append(line + (f" {p['known']:>8,} {score:>10}" if metric else known))
    return "\n".join(lines)


def show_space(result: dict) -> str:
    lines = [
        f"The project takes up {size_words(result['project'])}. Free on this disk: {size_words(result['disk_free'])}."
    ]
    for safe, title in (
        (True, "Can be made again:"),
        (False, "Gone for good. An imported file can be imported again:"),
    ):
        items = [i for i in result["items"] if i["safe"] == safe]
        lines += ["", title] if items else []
        for item in items:
            lines.append(f"  {size_words(item['bytes']):>9}  {item['id']}  {item['title']}: {item['about']}")
            lines += [f"             {item['loses']}"] if item["loses"] else []
    if not result["items"]:
        lines.append("Nothing can be deleted: every file is in use.")
    else:
        lines += ["", "Delete with: ithax-ml space --safe, or ithax-ml space --delete ID"]
    return "\n".join(lines)


def _units(result: dict) -> str:
    known = {
        "risk": "logarithms of the risk",
        "both_sides": "steps on the scale for both sides of 0",
        "share": "log-odds of the share",
    }
    return known.get(result["scale"], f"{result['scale']} units")


def _said(result: dict) -> str:
    """What a prediction is, for a sentence."""
    if result["scale"] == "risk":
        return "risk (1 is usual)"
    return f"chance of {result['outcome']}" if result["outcome"] else "prediction"


def show_autostart(result: dict) -> str:
    parts = [("Save this as", result["text"]), ("Then, in its folder", result["commands"])]
    parts += [("To see how it does", result["look"]), ("To take it away again", result["remove"])]
    said = [
        f"# {head}{' ' + result['file'] if i == 0 else ''}\n{text}" for i, (head, text) in enumerate(parts)
    ]
    return "\n\n".join([*said, *([f"# {result['note']}"] if result["note"] else [])])


def show_metrics(result: dict) -> str:
    lines = [f"Scores for {result['task']}: {', '.join(result['metrics']) or 'none'}"]
    for name, own in result["own"].items():
        what = own.get("formula") or own.get("function") or json.dumps(own["costs"], ensure_ascii=False)
        wrong = "" if own["fits"] else "  (not for the present target)"
        wrong = wrong or ("" if own.get("ready", True) else "  (metrics.py is not allowed to run here)")
        lines.append(f"  {name}: {own['kind']} {what}, {own['better']} is better{wrong}")
    return "\n".join(lines)


def show_changes(result: dict) -> str:
    lines = [result["sentence"]]
    width = max(len(c["name"]) for c in result["changes"])
    for one in result["changes"]:
        average = "no value" if one["average"] is None else f"on average {one['average']:+,.4g}"
        lines.append(f"  {one['name']:<{width}}  {average} in {one['rows']:,} rows")
    lines += [f"note: {text}" for text in result["notes"]]
    return "\n".join(
        [*lines, "Saved." if result["saved"] else "Nothing is saved yet. Add --save to keep them."]
    )


def show_names(result: dict) -> str:
    if not result["names"]:
        return "All names stay as they are."
    lines = [f"{result['table']}: {len(result['names'])} new names, no value changes"]
    lines += [f"  {a} -> {b}" for a, b in result["names"].items()]
    lines += [f"follows: {text}" for text in result["follows"]]
    lines += [f"change yourself: {one['text']}" for one in result["by_hand"]]
    if result["behind"]:
        lines.append(f"made from it, make again: {', '.join(result['behind'])}")
    if result["models"]:
        lines.append(f"keeps the old names, and still reads this table: {', '.join(result['models'])}")
    return "\n".join(lines)


def show_found(seen: dict) -> str:
    rows = "an unknown number of" if seen["rows_in_file"] is None else f"{seen['rows_in_file']:,}"
    lines = [
        f"{seen['file']}: {'' if seen['exact'] else 'about '}{rows} rows, {len(seen['columns'])} columns. Not added."
    ]
    if seen["parts"]:
        sizes = [
            f"{p['name']} ({p['rows']:,} rows)" if p["rows"] is not None else p["name"]
            for p in seen["parts"][:20]
        ]
        lines.append(f"holds {len(seen['parts'])}: {', '.join(sizes)}. Shown is {seen['parts'][0]['name']}.")
    if seen.get("tables"):
        lines.append(f"would become: {', '.join(seen['tables'])}")
    lines += [f"question: {q['text']}" for q in seen["questions"]]
    width = max(len(c["name"]) for c in seen["columns"])
    for column in seen["columns"]:
        values = [r[column["name"]] for r in seen["rows"][:3]]
        shown = [str(v["raw"]) if isinstance(v, dict) else "blank" if v is None else str(v) for v in values]
        about = f"  ({column['title']})" if "title" in column else ""
        said = " | ".join(v[:30] for v in shown)
        lines.append(f"  {column['name']:{width}}  {column['type']:12}  {said}{about}")
    lines += [
        f"does not fit: {c}, {f['count']:,} of {f['of']:,} values, such as {f['examples'][0]['value']}"
        for c, f in seen["misfits"].items()
    ]
    return "\n".join([*lines, *(f"note: {n}" for n in [*seen["warnings"], *seen["notes"]])])


def show_saved(one: dict) -> str:
    """A saved thing in full: `ithax-ml saved show`."""
    lines = [show_line(one), *(f"  {w}" for w in one["words"])]
    if one["needs"]:
        lines.append("Needs: " + ", ".join(f"{c} ({k})" for c, k in one["needs"].items()))
    lines += [f"Typed into {v['where']}: {', '.join(map(str, v['values']))}" for v in one["values"]]
    return "\n".join(lines)


def show_fixes_tried(result: dict) -> str:
    lines = [*result["words"], ""]
    lines += ["  ".join(f"{k}={'' if v is None else v}" for k, v in row.items()) for row in result["rows"]]
    if result["removed"]:
        lines.append(f"Leaves out {result['removed']:,} of the first {result['looked_at']:,} rows.")
    return "\n".join([*lines, "Nothing was changed. Leave out --try to add them."])


def show_line(item: Any) -> str:
    if not isinstance(item, dict):
        return str(item)
    if "kind" in item and "versions" in item and "version" in item:  # something kept for all projects
        head = f"{item['kind']:12} {item['name']}@{item['version']}"
        if item.get("damaged"):
            return f"{head}  cannot be read: {item['why']}"
        return "  ".join([head, item["created"][:10], *([item["note"]] if item["note"] else [])])
    if "rows_in_file" in item:
        return show_found(item)
    if "summary" in item:
        score = item["summary"][item["metric"]]
        about = item["about"]
        marks = (
            ["*"] * about["favourite"] + [f"[{t}]" for t in about["tags"]] + ["(hidden)"] * about["hidden"]
        )
        line = f"{item['id']}  {item['label']:36} {item['metric']} {score['mean']:.4g} ± {score['sd']:.2g}"
        return "  ".join([line, *marks])
    if "fresh" in item:
        later = [f"now out of date: {', '.join(item['now_outdated'])}"] if item["now_outdated"] else []
        return "\n".join([item["said"], *(f"  note: {n}" for n in [*item.get("notes", []), *later])])
    if "imported" in item and "types" in item:
        head = f"{item['table']}: {item['rows']:,} rows, {len(item['columns'])} columns"
        if item.get("replaced") is not None:
            head += f" (replaces the {item['replaced']:,} rows that were there)"
        return "\n".join([head, *(f"  note: {n}" for n in item["notes"])])
    if "encryption" in item and "label" in item:  # a connection
        kept_ = "" if item["password"] else ", asks for the password"
        if item.get("folder"):
            return f"{item['name']}: {item['label']}: {item['folder']}"
        return f"{item['name']}: {item['label']}, {item.get('database') or 'any database'} on {item['address']}{kept_}"
    if "why" in item and "kind" in item:
        return f"{item['title']} ({item['kind']}): {item['why']}"
    if "settings" in item and "saved" in item:
        gone = "  (its table is gone)" if item["table_gone"] else ""
        return f"{item['name']}: {item['settings']['kind']} of {item['table']}{gone}"
    if "values" in item and "predicted" in item:
        head = f"{item['row']:>8}  really {short(item['actual'])}, predicted {short(item['predicted'])}"
        return f"{head}  {', '.join(f'{k}={short(v)}' for k, v in item['values'].items())}"
    if "gate" in item:
        said = "pass" if item["passed"] else "FAIL" if item.get("known", True) else "open"
        return f"{said}  {item['gate']}: {item['detail']}"
    if "said" in item and "tool" in item:
        return f"{item['time'][:16].replace('T', ' ')}  {item['app']}: {item['said']}"
    if "event" in item and "time" in item:
        rest = {
            k: v for k, v in item.items() if k not in ("time", "event", "previous") and v not in (None, "")
        }
        return "  ".join(
            [item["time"][:16].replace("T", " "), item["event"], *(f"{k}={v}" for k, v in rest.items())]
        )
    if "versions" in item:
        versions = [
            f"  {item['name']}@{v['version']}  {'run ' + v['run'] if v['run'] else 'from a file'}  {v['label']}"
            f"{'  <- production' if v['production'] else ''}{'  (taken out of use)' if v['withdrawn'] else ''}"
            for v in item["versions"]
        ]
        return "\n".join([item["name"], *versions])
    return "  ".join(f"{k}={v}" for k, v in item.items())


def _tell(stage: str, share: float | None = None) -> None:
    print(stage, file=sys.stderr)


class _Patient:
    """Tells how a search goes. The first Ctrl+C ends it after the trials that are going and keeps the best one, the
    second one stops at once."""

    def __init__(self) -> None:
        self.asked = False

    def __call__(self, stage: str, share: float | None = None) -> None:
        _tell(stage)

    def enough(self) -> bool:
        return self.asked

    def __enter__(self) -> _Patient:
        self.before = signal.signal(signal.SIGINT, self._stop)
        return self

    def __exit__(self, *_: object) -> None:
        signal.signal(signal.SIGINT, self.before)

    def _stop(self, *_: object) -> None:
        if self.asked:
            raise KeyboardInterrupt
        self.asked = True
        _tell(
            "Ending after the trials that are going, to keep the best one. Press Ctrl+C again to stop at once."
        )


def _patiently(several: bool) -> contextlib.AbstractContextManager:
    """What to call with news. A handler for Ctrl+C is only allowed in the main thread."""
    main = threading.current_thread() is threading.main_thread()
    return _Patient() if several and main else contextlib.nullcontext(_tell)


def _tell_unfinished(folder: str) -> None:
    """Tunings that were cut off, on the way that notes take, so that the output stays the same."""
    for one in kept.unfinished(Store(folder)):
        best = one["best"]
        shown_ = json.dumps(
            {"model": best["model"], "params": best["params"], "prep": best["prep"]}
            | {k: best[k] for k in ("target_scale",) if k in best}
        )
        print(
            f"A tuning was cut off. {one['said']}\n  Its settings: {shown_}\n  All of them: {one['file']} "
            "(delete this file when you do not need it)"
            + (
                f"\n  To go on: ithax-ml train --continue {word(Path(one['file']).name)}"
                if one.get("goes_on")
                else ""
            ),
            file=sys.stderr,
        )


def _tell_memory(args: argparse.Namespace, why: str) -> None:
    if getattr(args, "json", False):
        print(json.dumps({"error": why, "code": "memory", "details": []}), flush=True)
    else:
        print(f"error: {why}", file=sys.stderr, flush=True)
    if args.command == "train":
        _tell_unfinished(args.project)
        sys.stderr.flush()


def _closest_column(args: argparse.Namespace, error: PipelineError) -> str:
    from . import advice

    with contextlib.suppress(PipelineError, OSError, TypeError, ValueError):
        table = getattr(args, "table", None)
        asked = {"table": table if isinstance(table, str) else None}
        return str(advice.helped(Store(args.project), error, asked))
    return str(error)


def main(argv: list[str] | None = None) -> int:
    typed = sys.argv[1:] if argv is None else argv
    _Parser.as_json, _Parser.typed = "--json" in typed, typed
    args = build_parser().parse_args(argv)
    os.environ.update(getattr(args, "given", None) or [])
    passwords.take_environment()  # before anything else is started
    as_json = getattr(args, "json", False)
    for stream in (sys.stdout, sys.stderr):  # Windows consoles may default to an older encoding
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    # Only a program of its own may be ended, not a notebook that calls this. What keeps running has jobs of its own, or
    # must go on answering.
    alone = argv is None and args.command not in ("ui", "mcp", "serve", "stream")
    limit = limited(lambda why: _tell_memory(args, why), EXIT["memory"])
    try:
        with limit if alone else contextlib.nullcontext():
            result, code = run(args)
    except PipelineError as error:
        code, words = EXIT.get(error.code, 3), str(error)
        if error.code == "misfits":  # the names of Python's settings, as this command calls them
            words = words.replace("own_types", "--own-type").replace("accept_blanks", "--accept-blanks")
        if error.code in ("repeats", "new_columns"):
            words = words.replace("accept_repeats", "--accept-repeats")
            words = words.replace("with new_columns: fold or leave", "with --new-columns fold or leave")
        if error.code == "column_missing":
            words = _closest_column(args, error)
        if as_json:
            print(json.dumps({"error": words, "code": error.code, "details": error.details}, default=str))
        else:
            print(f"error: {words}", file=sys.stderr)
            for detail in error.details[:10] if code != 9 else ():  # the sentence says it all
                said = {k: " | ".join(v) if k == "cells" else v for k, v in detail.items()}
                print("  " + ", ".join(f"{k} {v}" for k, v in said.items()), file=sys.stderr)
        return code
    except MemoryError:
        print("error: not enough memory", file=sys.stderr)
        return 7
    except OSError as error:
        if not (words := no_place(error)):
            raise
        if as_json:
            code = "cannot_write" if is_in_the_way(error) else "disk"
            print(json.dumps({"error": words, "code": code, "details": []}))
        else:
            print(f"error: {words}", file=sys.stderr)
        return EXIT["disk"]
    except KeyboardInterrupt:
        print("Stopped.", file=sys.stderr)
        if as_json:
            print(json.dumps({"error": "Stopped.", "code": "stopped", "details": []}))
        if args.command == "train":
            _tell_unfinished(args.project)
        return 130
    if result is not None:
        try:
            print(
                json.dumps(result, ensure_ascii=False, default=str) if as_json else show(result), flush=True
            )
        except BrokenPipeError:  # the reader, such as `head`, closed early
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
    return code


if __name__ == "__main__":
    sys.exit(main())
