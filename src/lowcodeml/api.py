"""The local HTTP API behind the browser workbench. It only listens on this computer.

Any web page in the same browser can try to reach a local port, so every /api call needs the random token
that was printed at start, the exact Host name, and no foreign Origin. Files are named by an approved
folder plus a relative path; the browser can neither add folders nor write Python code.
"""

from __future__ import annotations

import contextlib
import hmac
import os
import platform
import secrets
import shutil
import socket
import sys
import tempfile
import threading
import time
import uuid
import webbrowser
from collections import deque
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psutil
import scipy.stats  # noqa: F401  (jobs load it when they need it, but here nobody should wait for it)
from fastapi import Body, FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from . import (
    __version__,
    alerts,
    assistants,
    combine,
    connections,
    data,
    doors,
    editions,
    forecasting,
    formulas,
    further,
    holds,
    locked,
    log_words,
    look,
    made_up,
    methods,
    parts,
    patterns,
    pipelines,
    pretrained,
    refresh,
    registry,
    remote,
    removal,
    renaming,
    renewal,
    report,
    report_page,
    reshape,
    reuse,
    scores,
    several,
    space,
    storage,
    summary,
    training,
    tuning,
    types_file,
    writer,
)
from . import portable as core
from .actions import BACKGROUND, IMMEDIATE, only_tables, run_action
from .advice import near
from .jobs import FINISHED, JobRunner, get_job, list_jobs
from .portable import (
    AUTO_PREP,
    DEFAULT_PREP,
    FUNCTIONS,
    LABEL_SCORES,
    MODELS,
    MORE_PREP,
    PATTERNS,
    REGISTER,
    SCORE_FUNCTIONS,
    TYPES,
    UNITS,
    PipelineError,
)
from .portable_forecast import COMBINE, EVERY, FORECASTERS, READS
from .portable_network import BLOCKS, installed
from .project import (
    ROLES,
    TASKS,
    Store,
    check_name,
    digest,
    slow_drive,
)
from .serve import STOP_SECONDS
from .statfiles import CATALOG
from .typed import command
from .watch import forget_old

UI = Path(__file__).parent / "ui"
DATA_FILES = parts.data_files() | parts.PACKED
# Jobs that a page starts without being asked, the same as QUIET in ui/core.js.
BY_ITSELF = {"profile", "suggest_cleaning", "related_rows", "overview", "about", "look"}
NO_DATA = {
    "node_modules",
    "__pycache__",
    "site-packages",
    "venv",
    "$recycle.bin",
    "system volume information",
}
MAX_UPLOAD = 4 << 30
CONTENT_POLICY = "default-src 'self'; img-src 'self' blob: data:; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
STATUS = {
    "not_found": 404,
    "unauthorized": 401,
    "forbidden": 403,
    "stale": 409,
    "locked": 409,
    "exists": 409,
    "being_written": 409,
    "too_large": 413,
    "internal": 500,
}
# Settings that name a place on disk. Only the command line and Python may set them.
NOT_FROM_BROWSER = {
    "import": {"path"},
    "copy_table": {"consent"},
    "refresh_pipeline": {"who"},
    "import_together": {"place"},
    "look": {"path", "folder"},
    "read_list": {"path", "options"},
    "look_again": {"path"},
    "again": {"path"},
    "export": {"out", "contract"},
    "add_model": {"file", "allow_code"},  # code of somebody else comes in on the command line only
}
MODEL_FILES = {".lcml"}


def _there(what: str, names: Iterable[str]) -> str:
    """The names there are, as many as somebody can read."""
    names = list(names)
    more = f" and {len(names) - 10} more" if len(names) > 10 else ""
    return f"{what}: {', '.join(names[:10]) or 'none'}{more}."


def problem(error: PipelineError) -> JSONResponse:
    status = STATUS.get(error.code, 422)
    body = {"title": str(error), "status": status, "code": error.code, "details": error.details[:50]}
    return JSONResponse(body, status, media_type="application/problem+json")


class Workspace:
    """The folder that holds the projects, and the folders whose files may be opened."""

    def __init__(self, folder: str | Path, roots: list[str | Path] = ()):
        self.folder = Path(folder).resolve()
        if not self.folder.is_dir():
            raise PipelineError(f"{self.folder} is not a folder.", "not_found")
        self.roots: dict[str, Path] = {}
        for root in dict.fromkeys(Path(r).resolve() for r in [self.folder, *roots]):
            if not root.is_dir():
                raise PipelineError(f"{root} is not a folder.", "not_found")
            name = root.name or str(root)
            while name in self.roots:
                name += " (2)"
            self.roots[name] = root

    def folders(self) -> list[Path]:
        """The folders that can be a project: this one and those in it. A link counts when it stays in an approved
        folder."""
        return [self.folder, *(p for p in self._inside() if self._approved(p))]

    def left_out(self) -> list[Path]:
        """Links to projects outside of the approved folders."""
        return [p for p in self._inside() if not self._approved(p) and (p / "project.toml").is_file()]

    def _inside(self) -> list[Path]:
        return sorted(p for p in self.folder.iterdir() if p.is_dir())

    def _approved(self, folder: Path) -> bool:
        try:
            real = folder.resolve()
        except (OSError, RuntimeError):  # a link that leads to itself
            return False
        return any(real.is_relative_to(root) for root in self.roots.values())

    def stores(self) -> dict[str, Path]:
        return {p.name: p for p in self.folders() if (p / "project.toml").is_file()}

    def store(self, name: str) -> Store:
        folder = self.stores().get(name)
        if folder is None:
            raise PipelineError(
                f"No project named '{name}'. {_there('Projects', self.stores())}", "not_found"
            )
        return Store(folder)

    def to_rename(self, name: str) -> Store:
        """The project, unless the app needs its folder under this name."""
        store = self.store(name)
        renaming.no_link(self.stores()[name])
        if any(root.is_relative_to(store.path) for root in self.roots.values()):
            raise PipelineError(
                "Ithax-ML was started in the folder of this project, so it cannot be renamed from here. Close it, then "
                f"run: {command(store, 'rename', 'NEW-NAME')}",
                "forbidden",
            )
        return store

    def resolve(self, root: str, relative: str) -> Path:
        """The real path, refused when it leaves the approved folder, also through a link."""
        if root not in self.roots:
            raise PipelineError(
                f"'{root}' is not an approved folder. {_there('Folders', self.roots)}", "forbidden"
            )
        path = (self.roots[root] / relative).resolve()
        if not path.is_relative_to(self.roots[root]):
            raise PipelineError("That path is outside the approved folder.", "forbidden")
        return path

    def place(self, entry: dict) -> dict:
        """Where the file of a table is, for the page that updates it. `file` opens the same one in "Add data"."""
        if not (place := entry.get("place")):
            return {}
        path = place.get("path") or place["sources"][0]["path"]
        out = {"kind": place["kind"], "path": path, "more": len(place.get("sources", [0])) - 1}
        for name, root in self.roots.items():
            if place["kind"] == "file" and Path(path).is_relative_to(root):
                out["file"] = {"root": name, "file": Path(path).relative_to(root).as_posix()}
        return {"place": out}

    def may_refresh(self, store: Store, table: str) -> None:
        """Every file of the table lies in an approved folder. The command line may have added it from elsewhere."""
        for path in refresh.paths_of(refresh.place_of(store, table)):
            real = path.resolve()
            if not any(real.is_relative_to(root) for root in self.roots.values()):
                raise PipelineError(
                    f"{path.name} is outside the folders that the app may read here. Start it with --root for that "
                    "folder, or use ithax-ml refresh.",
                    "forbidden",
                )
            outside_projects(real.parent)

    def may_connect(self, connection: Any) -> None:
        """A folder with Delta tables lies in an approved folder, too, or was connected on the command line."""
        folder = remote.folder_of(connection) if isinstance(connection, dict) else None
        if folder and not any(folder.resolve().is_relative_to(r) for r in self.roots.values()):
            raise PipelineError(
                f"The app may only read these folders here: {', '.join(map(str, self.roots.values()))}. Start it with "
                "--root for another one, or connect it with ithax-ml connect add.",
                "forbidden",
                [{"field": "folder"}],
            )

    def list(self, root: str, relative: str) -> dict:
        folder = self.resolve(root, relative)
        if not folder.is_dir():
            raise PipelineError("That folder does not exist.", "not_found")
        entries, until = [], time.monotonic() + 0.5
        for entry in sorted(os.scandir(folder), key=lambda e: e.name.lower()):
            if entry.name.startswith((".", parts.OPEN_IN_OFFICE)):
                continue
            try:
                if entry.is_dir():
                    inside = Path(entry.path).resolve().is_relative_to(self.roots[root])
                    if inside and not (Path(entry.path) / "project.toml").is_file():
                        entries.append({"name": entry.name, "folder": True, **_peek(entry, until)})
                elif entry.is_file() and _is_data(entry.name):
                    about = entry.stat()
                    changed = datetime.fromtimestamp(about.st_mtime, UTC).isoformat(timespec="seconds")
                    entries.append(
                        {"name": entry.name, "folder": False, "bytes": about.st_size, "changed": changed}
                    )
            except (OSError, ValueError, OverflowError):
                continue
        entries.sort(key=lambda e: not e["folder"])
        return {"root": root, "path": relative, "entries": entries[:1000], "total": len(entries)}


def _peek(folder: os.DirEntry, until: float) -> dict:
    """How many data files lie in a folder, and whether it or a folder below it holds any. None: not known.

    A guide for the person who chooses, so it stops after 200 folders or when the time is up. Links are not followed.
    """
    if folder.name.lower() in NO_DATA:
        return {"files": 0, "data": False}
    files, sure, waiting = None, True, deque([folder.path])
    for _ in range(200):
        if not waiting or time.monotonic() > until:
            break
        count, below, project = 0, [], False
        try:
            with os.scandir(waiting.popleft()) as found:
                for entry in found:
                    if time.monotonic() > until:
                        return {"files": None, "data": True if count else None}
                    project |= entry.name == "project.toml"
                    if entry.name.startswith((".", parts.OPEN_IN_OFFICE)) or entry.name.lower() in NO_DATA:
                        continue
                    if entry.is_symlink() or getattr(entry, "is_junction", bool)():
                        sure = False
                    elif entry.is_dir():
                        below.append(entry.path)
                    elif _is_data(entry.name):
                        count += 1
        except OSError:
            sure = False
            continue
        if project:  # the tables of a project are not files to import
            continue
        files = count if files is None else files
        if count:
            return {"files": files, "data": True}
        waiting.extend(below)
    return {"files": files, "data": None if waiting or not sure else False}


def create_app(
    workspace: Workspace, token: str, port: int, *, runner: JobRunner | None = None, first: str | None = None
) -> FastAPI:
    """`first` is a word that gives a page the key of this app, once."""
    runner = runner or JobRunner()
    unused = {first} if first else set()
    app = FastAPI(
        title="Ithax-ML workbench", version=__version__, docs_url=None, redoc_url=None, openapi_url=None
    )
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    origins = {f"http://{h}" for h in hosts}
    for path in workspace.folders():
        removal.finish(path, keep_folder=path == workspace.folder)
    for path in workspace.stores().values():
        # One project that cannot be read must not keep the others closed. Its own page says what is wrong with it.
        for look_after in (space.tidy, lambda p: runner.recover(Store(p)), lambda p: forget_old(Store(p))):
            with contextlib.suppress(PipelineError, OSError, ValueError, KeyError, TypeError):
                look_after(path)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        origin = request.headers.get("origin")
        if request.headers.get("host") not in hosts or (origin and origin not in origins):
            return problem(PipelineError("This address only answers the workbench itself.", "forbidden"))
        if request.url.path.startswith("/api/") and request.url.path != "/api/start":
            sent = request.headers.get("authorization", "").removeprefix("Bearer ")
            if not hmac.compare_digest(sent.encode(), token.encode()):
                text = "This page is not connected. Open the full address that 'ithax-ml ui' printed."
                return problem(PipelineError(text, "unauthorized"))
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = CONTENT_POLICY
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(PipelineError)
    async def refused(_: Request, error: PipelineError):
        return problem(error)

    @app.exception_handler(Exception)
    async def broken(_: Request, error: Exception):
        return problem(
            PipelineError(f"Unexpected problem ({type(error).__name__}). See the terminal.", "internal")
        )

    # ---- the app itself

    @app.post("/api/start")
    def first_page(request: Request, word: str = Body("", embed=True)) -> dict:
        """The browser is started with this word instead of the key, because every account of the computer can read
        how a program was started. A word that was used once opens nothing any more."""
        if first and hmac.compare_digest(word.encode(), first.encode()) and not _is_ours(request):
            text = "Another account of this computer asked for the key of this app, and did not get it."
            print(text, file=sys.stderr, flush=True)
            raise PipelineError("Open the full address that 'ithax-ml ui' printed.", "unauthorized")
        with contextlib.suppress(KeyError):
            unused.remove(word)  # in one go, so that two calls at the same moment cannot both have it
            return {"token": token}
        if first and hmac.compare_digest(word.encode(), first.encode()):
            print(
                "The page that this app opened asked for its key a second time. If you did not open it twice, somebody else "
                "on this computer may have the key: stop the app and start it again.",
                file=sys.stderr,
                flush=True,
            )
        raise PipelineError("Open the full address that 'ithax-ml ui' printed.", "unauthorized")

    @app.get("/api/app")
    def about() -> dict:
        memory = psutil.virtual_memory()
        return {
            "version": __version__,
            "workspace": str(workspace.folder),
            "slow_drive": slow_drive(workspace.folder),
            "roots": {name: str(path) for name, path in workspace.roots.items()},
            "projects": [_card(name, path) for name, path in workspace.stores().items()],
            "machine": {
                "cores": os.cpu_count(),
                "memory_gb": round(memory.total / 2**30, 1),
                "job_limit_gb": round(runner.limit / 2**30, 1),
            },
            "tasks": TASKS,
            "types": TYPES,
            "families": {
                name: "decimal" if t.family in ("exact", "clock", "length") else t.family
                for name, t in REGISTER.items()
            },
            "kinds": {
                name: {
                    "base": core.ways_of(name)[0],
                    "called": REGISTER[core.ways_of(name)[0]].called,
                    "example": t.example,
                    "native": core.native(name),
                    "sql": t.duckdb,
                    "size": name in core.SIZES,
                    "length": name in core.LENGTHS,
                    "places": getattr(t.polars, "scale", None),
                }
                for name, t in REGISTER.items()
            },
            "roles": ROLES,
            "functions": sorted(FUNCTIONS),
            "formula_help": {n: {"example": how, "gives": what} for n, (how, what) in formulas.HELP.items()},
            "units": {kind: list(units) for kind, units in UNITS.items()},
            "metrics": scores.METRICS,
            "group_metrics": patterns.CLEAR,
            "suits": scores.SUITS,
            "label_scores": sorted(LABEL_SCORES),
            "score_functions": sorted(SCORE_FUNCTIONS),
            "score_names": scores.NAMES,
            "models": {
                name: {"choices": {}}
                | {
                    k: m[k]
                    for k in ("label", "tasks", "params", "choices", "also", "not_for", "usual")
                    if k in m
                }
                | ({"missing": why} if (why := core.missing_part(name)) else {})
                for name, m in MODELS.items()
            },
            "forecasters": {
                k: {**v, "reads": READS.get(k, ())}
                | ({"missing": why} if (why := core.missing_part(k)) else {})
                for k, v in FORECASTERS.items()
            },
            "search": {
                "spaces": {t: tuning.spaces_shown(t) for t in tuning.AUTO},
                "auto": tuning.AUTO,
                "auto_rows": tuning.AUTO_ROWS,
                "card_rows": core.CARD_ROWS,
                "trials": {
                    "one": tuning.USUAL_TRIALS,
                    "auto": tuning.USUAL_TRIALS_AUTO,
                    "most": tuning.MAX_TRIALS,
                    "more": further.MORE,
                    "without": tuning.FEWEST_WITHOUT,
                },
            },
            "networks": {"parts": BLOCKS, "missing": installed()},
            "periods": {name: {"season": n, "of": of} for name, (n, of, _) in EVERY.items()},
            "combine": COMBINE,
            "prep": {
                "standard": {**DEFAULT_PREP, **MORE_PREP},
                "automatic": AUTO_PREP,
                "no_network": installed(),
            },
            "patterns": {
                name: {k: m.get(k, {}) for k in ("label", "task", "params", "choices", "needs")}
                for name, m in PATTERNS.items()
            },
            "pyod": {"missing": core.pyod_missing()},
        }

    @app.get("/api/gpu")
    def gpu() -> dict:
        from .portable import probe_cuda
        from .portable_network import probe_card

        reason, networks = probe_cuda(), probe_card()
        return {"usable": reason is None, "reason": reason, "networks": networks}

    # ---- the pretrained forecaster, one copy for all projects

    @app.get("/api/pretrained")
    def pretrained_models() -> list[dict]:
        return pretrained.state()

    @app.get("/api/pretrained/licence")
    def pretrained_licence() -> dict:
        return {"text": pretrained.licence()}

    @app.post("/api/pretrained/{name}")
    def get_pretrained(name: str, yes: bool = Body(False, embed=True)) -> dict:
        return pretrained.get(name, yes)

    @app.put("/api/pretrained/{name}/file")
    async def add_pretrained(name: str, request: Request) -> dict:
        most = pretrained.check_name(name)["bytes"]
        with tempfile.TemporaryFile() as handle:
            async for chunk in request.stream():
                if handle.tell() + len(chunk) > most:
                    raise PipelineError(
                        "This file is larger than the model, so it is another one.", "changed"
                    )
                await run_in_threadpool(handle.write, chunk)
            handle.seek(0)
            return await run_in_threadpool(pretrained.take, name, handle)

    @app.delete("/api/pretrained/{name}")
    def remove_pretrained(name: str) -> dict:
        return pretrained.remove(name)

    @app.post("/api/projects", status_code=201)
    def create_project(name: str = Body(), task: str = Body("analysis")) -> dict:
        name = check_name(name, "project name")
        Store.create(workspace.folder / name, task)
        return {"project": name}

    @app.post("/api/practice")
    def practice() -> dict:
        store, _ = made_up.start(workspace.folder / made_up.NAME)
        return {"project": store.path.name}

    @app.get("/api/files")
    def files(root: str, path: str = "") -> dict:
        return workspace.list(root, path)

    # ---- reading a project

    @app.get("/api/projects/{project}")
    def project_view(project: str) -> dict:
        store = workspace.store(project)
        manifest = store.manifest()
        split = None
        if manifest.get("active_split"):
            split = training.get_split(store)
        return {
            "folder": str(store.path),
            **{k: manifest[k] for k in ("name", "task", "revision", "created")},
            "practice": bool(manifest.get("practice")),
            "who_is_who": assistants.open_question(store),
            "tables": {
                name: _table(store, name) | workspace.place(entry)
                for name, entry in manifest["tables"].items()
            },
            "known_before": {
                n: t["known_before"] for n, t in manifest["tables"].items() if "known_before" in t
            },
            "codes": {n: t["codes"] for n, t in manifest["tables"].items() if "codes" in t},
            "titles": {n: t["titles"] for n, t in manifest["tables"].items() if "titles" in t},
            "measures": {n: t["measures"] for n, t in manifest["tables"].items() if "measures" in t},
            "once": {n: c for n in manifest["tables"] if (c := data.counts_once(store, n))},
            "counted_over": {n: c for n, t in manifest["tables"].items() if (c := data.counted_over(t))},
            "checked": [n for n in manifest["tables"] if data.was_checked(store, n)],
            "split": split,
            "spaces": tuning.spaces_shown(manifest["task"], training.table_of(store, split))
            if split and manifest["task"] in tuning.AUTO
            else None,
            "has_code": (store.path / "steps.py").is_file(),
            "own": scores.list_metrics(store),
            "pipelines": pipelines.brief(store),
            "connections": connections.brief(),
        }

    @app.get("/api/projects/{project}/tables/{table}/rows")
    def rows(
        project: str,
        table: str,
        offset: int = 0,
        limit: int = 100,
        imported: bool = False,
        sort: str | None = None,
        down: bool = False,
    ) -> dict:
        return data.preview(workspace.store(project), table, offset, limit, imported, sort, down)

    @app.get("/api/projects/{project}/runs")
    def runs(project: str) -> list[dict]:
        keep = (
            "id",
            "created",
            "label",
            "model",
            "metric",
            "split",
            "summary",
            "baseline",
            "rows",
            "seconds",
        )
        keep += (
            "task",
            "test_exposed",
            "table",
            "strategy",
            "device",
            "notes",
            "best_trial",
            "about",
            "trained_as",
        )
        out = []
        store = workspace.store(project)
        for run in training.list_runs(store):
            out.append(
                {k: run[k] for k in keep}
                | {"simple_guess": run.get("simple_guess", {})}
                | {"trials": len(run["trials"]), "features": len(run["spec"]["features"])}
                | {"settings": _settings(run), "left_out": run.get("left_out", [])}
                | {
                    "suspects": training.open_suspects(store, run),
                    "inputs": list(core.read_inputs(run["spec"])) if "inputs" in run["spec"] else [],
                }
                | {"originals": run.get("originals")}
                | ({"guess": forecasting.guess_of(run)} if run["task"] == "forecasting" else {})
                | (
                    {"target": run["spec"]["target"], "risk_only": core.no_chances(run["spec"])}
                    if run["task"] == "survival"
                    else {}
                )
                | {"calmer": training.calmer(run["spec"], run.get("trees"))}
                | {"own": {n: {**m, "id": digest(m)} for n, m in (run["spec"].get("metrics") or {}).items()}}
            )
        return out

    @app.get("/api/projects/{project}/runs/{run}")
    def run_view(project: str, run: str) -> dict:
        store = workspace.store(project)
        found = training.get_run(store, run)
        split = training.get_split(store, found["split"]) if found["split"] else None
        return {
            **found,
            "folder": str(store.path / "runs" / found["id"]),
            "quicker": tuning.quicker(found),
            "split_info": split,
            "open": data.locked.open_words(split["open"], summary.score_of(found, split)) if split else None,
            "rows_deleted": data.rows_deleted(store, found),
            "suspects": training.open_suspects(store, found),
            "calmer": training.calmer(found["spec"], found.get("trees")),
            "verdict": summary.verdict(found),
            "cautions": summary.cautions(store, found),
            "relies": summary.relies(store, found),
            "known_before": data.known_before(store, found["table"], found["spec"].get("target"))
            if found["table"] in store.manifest()["tables"]
            else [],
        }

    @app.get("/api/projects/{project}/models")
    def models(project: str) -> list[dict]:
        return registry.list_models(workspace.store(project))

    @app.get("/api/projects/{project}/alerts")
    def model_alerts(project: str) -> list[dict]:
        return alerts.current(workspace.store(project))

    @app.get("/api/alerts")
    def all_alerts() -> dict[str, int]:
        """How many models have an alert, per project. Asked for after the page is there, as it can take a while."""
        out = {}
        for name, path in workspace.stores().items():
            with contextlib.suppress(
                PipelineError, OSError, ValueError, KeyError
            ):  # the list says what is wrong
                out[name] = len(alerts.current(Store(path)))
        return out

    @app.get("/api/projects/{project}/audit")
    def audit(project: str) -> dict:
        store = workspace.store(project)
        events = list(log_words.read(store))
        return {
            "intact": store.audit_intact(),
            "total": len(events),
            "events": events[-500:],
            "sizes": storage.sizes(store),
        }

    @app.get("/api/projects/{project}/assistants")
    def about_assistants(project: str) -> dict:
        """What AI assistants may receive, what they did, and what to paste to connect one."""
        return assistants.overview(workspace.store(project), workspace.folder, workspace.roots.values())

    @app.get("/api/projects/{project}/assistants/connection")
    def connection(project: str, read_only: bool = False, tools: str = "") -> dict:
        """What to paste to connect an assistant that gets fewer tools. `tools`: groups, separated by commas."""
        workspace.store(project)
        chosen = [t for t in tools.split(",") if t]
        return assistants.connection(
            workspace.folder, workspace.roots.values(), read_only, doors.groups(chosen) if chosen else None
        )

    @app.put("/api/projects/{project}/assistants")
    def choose_for_assistants(
        project: str,
        send: str | None = Body(None),
        never: list[str] | None = Body(None),
        keep_days: int | None = Body(None),
        allow: list[str] | None = Body(None),
        things: list[str] | None = Body(None),
        people: list[str] | None = Body(None),
    ) -> dict:
        return assistants.choose(workspace.store(project), send, never, keep_days, allow, things, people)

    # ---- changing a project

    def stop_small_jobs(store: Store) -> None:
        """Nobody waits for these: a page had started them by itself."""
        for job in list_jobs(store, 10_000):
            if job["kind"] in BY_ITSELF and job["state"] not in FINISHED:
                runner.cancel(store, job["id"])

    @app.get("/api/projects/{project}/name")
    def before_renaming(project: str) -> dict:
        """What would notice another name of the project, and what has to be stopped first."""
        return renaming.before_renaming(workspace.to_rename(project))

    @app.put("/api/projects/{project}/name")
    def rename_project(
        project: str, name: str = Body(), created: str = Body(), accept_losses: bool = Body(False)
    ) -> dict:
        store = workspace.to_rename(project)
        stop_small_jobs(store)
        return renaming.rename_project(store, name, created=created, accept_losses=accept_losses)

    @app.get("/api/projects/{project}/deletion")
    def before_deleting(project: str) -> dict:
        """What would go with the project, what stays, and what else would notice."""
        return removal.before_deleting(workspace.store(project))

    @app.post("/api/projects/{project}/deletion")
    def delete_project(
        project: str,
        name: str = Body(),
        created: str = Body(),
        accept_losses: bool = Body(False),
        keep_exports: bool = Body(False),
    ) -> dict:
        store = workspace.store(project)
        stop_small_jobs(store)
        return removal.delete_project(
            store,
            name,
            created=created,
            accept_losses=accept_losses,
            keep_exports=keep_exports,
            keep_folder=store.path == workspace.folder,
        )

    @app.post("/api/projects/{project}/actions/{action}")
    def act(project: str, action: str, params: dict = Body(default={})) -> Any:
        if action not in IMMEDIATE:
            raise PipelineError(f"Unknown action '{action}'.", "not_found")
        if action in ("test_connection", "save_connection"):
            workspace.may_connect(params.get("connection"))
        return run_action(workspace.store(project), action, params)

    @app.post("/api/projects/{project}/uploads", status_code=201)
    async def upload(project: str, name: str, request: Request, beside: str | None = None) -> dict:
        """`beside` is the key of an earlier upload, when this file holds the types of that one."""
        store = workspace.store(project)
        if (
            Path(name).suffix.lower() not in DATA_FILES | MODEL_FILES | {CATALOG, ".geojson"}
            or name != Path(name.replace("\\", "/")).name
            or not name.isprintable()
        ):
            raise PipelineError(
                "Use a CSV, TSV, Excel, JSON, Parquet, SQLite, DuckDB, SAS, SPSS or Stata file, or a model file (.lcml).",
                "unsupported",
            )
        key = beside or uuid.uuid4().hex
        folder = store.path / ".tmp" / f"upload-{key}"
        if beside:
            first = name.removesuffix(types_file.ENDING)
            if not (beside.isalnum() and first != name and (folder / first).is_file()):
                raise PipelineError(f"{name} does not belong to that file.", "unsupported")
        else:
            folder.mkdir(parents=True)
        size = 0
        try:
            with open(folder / name, "wb") as handle:
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > MAX_UPLOAD:
                        raise PipelineError(
                            "Larger than 4 GB. Open it from an approved folder instead.", "too_large"
                        )
                    await run_in_threadpool(handle.write, chunk)
        except BaseException:
            shutil.rmtree(folder, ignore_errors=True)
            raise
        return {"upload": key, "name": name, "bytes": size}

    @app.delete("/api/projects/{project}/uploads/{key}")
    def forget_upload(project: str, key: str) -> dict:
        """The file is not wanted after all, or every part of it is in the project."""
        folder = workspace.store(project).path / ".tmp" / f"upload-{key}"
        if key.isalnum():
            shutil.rmtree(folder, ignore_errors=True)
        return {"forgotten": key}

    @app.post("/api/projects/{project}/look")
    def look_at(project: str, params: dict = Body()) -> dict:
        """A file before it is added. One that takes long is read by a job, and the answer says which."""
        store = workspace.store(project)
        params = {k: v for k, v in params.items() if k not in NOT_FROM_BROWSER["look"]}
        found = _import_source(workspace, store, params)
        if look.takes_long(Path(found["path"])):
            return {"job": runner.submit(store, "look", found, f"Look into {Path(found['path']).name}")}
        return run_action(store, "look", found)

    @app.post("/api/projects/{project}/jobs", status_code=202)
    def start(
        project: str, kind: str = Body(), params: dict = Body(default={}), title: str | None = Body(None)
    ) -> dict:
        store = workspace.store(project)
        if kind not in BACKGROUND:
            raise PipelineError(f"Unknown job '{kind}'.", "not_found")
        blocked = NOT_FROM_BROWSER.get(kind, set()) & set(params)
        if blocked:
            raise PipelineError(f"{', '.join(blocked)} can only be set on the command line.", "forbidden")
        only_tables(store, kind, params)
        if kind in ("import", "look", "read_list") or (
            kind in ("look_again", "again") and params.keys() & {"upload", "root", "file"}
        ):
            params = _import_source(workspace, store, dict(params))
        if kind == "add_model":
            sent = _import_source(workspace, store, {k: v for k, v in params.items() if k == "upload"})
            params = {"file": sent["path"], "name": params.get("name")}
        if kind == "refresh":
            workspace.may_refresh(store, params.get("table", ""))
        if kind == "refresh_pipeline":
            for table in pipelines.watched(store, params.get("name", "")):
                workspace.may_refresh(store, table)
        if kind == "import_together":
            params = _import_sources(workspace, store, dict(params))
        return runner.submit(store, kind, params, title)

    @app.get("/api/projects/{project}/jobs")
    def jobs(project: str) -> list[dict]:
        return list_jobs(workspace.store(project))

    @app.get("/api/projects/{project}/jobs/{job}")
    def job(project: str, job: str) -> dict:
        return get_job(workspace.store(project), job)

    @app.post("/api/projects/{project}/jobs/{job}/finish")
    def finish(project: str, job: str) -> dict:
        return runner.finish(workspace.store(project), job)

    @app.post("/api/projects/{project}/jobs/{job}/cancel")
    def cancel(project: str, job: str) -> dict:
        return runner.cancel(workspace.store(project), job)

    @app.post("/api/numbers.xlsx")
    def numbers_file(
        title: str = Body(),
        columns: list[dict] = Body(),
        rows: list[dict] = Body(),
        about: list[list[str]] = Body(default=[]),
    ) -> Response:
        """The numbers behind a chart, a test or a list, as an Excel file."""
        made = data.numbers_excel(title, columns, rows, about)
        return Response(made, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

    @app.get("/api/projects/{project}/exports/{name}")
    def download(project: str, name: str) -> FileResponse:
        folder = workspace.store(project).path / "exports"
        path = (folder / name).resolve()
        if path.parent != folder or not path.is_file():
            raise PipelineError(f"No file named '{name}' in the exports folder.", "not_found")
        return FileResponse(path, filename=name)

    # ---- findings: results the user chose to keep for the report

    @app.get("/api/projects/{project}/findings")
    def findings(project: str) -> list[dict]:
        return report.shown(workspace.store(project))

    @app.put("/api/projects/{project}/findings")
    def order(project: str, order: list[str] = Body(), seen: list[str] | None = Body(None)) -> dict:
        """The order of the report. `seen` is the order that was shown; refused when it is another one by now."""
        return report.put_in_order(workspace.store(project), order, seen)

    @app.put("/api/projects/{project}/findings/{key}")
    def keep(project: str, key: str, finding: dict = Body(), at: int | None = None) -> dict:
        """Keep a new result, or replace one. `at` is its place, for one that was removed."""
        return report.keep_finding(workspace.store(project), key, finding, at)

    @app.put("/api/projects/{project}/findings/{key}/comment")
    def comment(project: str, key: str, comment: str = Body(), before: str | None = Body(None)) -> dict:
        return report.comment_on(workspace.store(project), key, comment, before)

    @app.put("/api/projects/{project}/findings/{key}/caption")
    def caption(project: str, key: str, caption: str = Body(), part: int | None = Body(None)) -> dict:
        """The sentence under a picture or above a table. An empty one brings the program's own back."""
        return report.caption_on(workspace.store(project), key, caption, part)

    @app.put("/api/projects/{project}/findings/{key}/image")
    def picture(project: str, key: str, image: str = Body(), part: int | None = Body(None)) -> dict:
        """The drawing of a result that was added outside the browser."""
        return report.add_picture(workspace.store(project), key, image, part)

    @app.delete("/api/projects/{project}/findings/{key}")
    def drop(project: str, key: str) -> dict:
        return report.drop(workspace.store(project), key)

    @app.get("/api/projects/{project}/report")
    def report_words(project: str) -> dict:
        store = workspace.store(project)
        return {**report.words(store), "summary_outdated": report.summary_outdated(store)}

    @app.put("/api/projects/{project}/report")
    def save_report_words(
        project: str,
        title: str | None = Body(None),
        summary: str | None = Body(None),
        before: dict | None = Body(None),
        style: str | None = Body(None),
        former: str | None = Body(None),
    ) -> dict:
        return report.save_words(workspace.store(project), title, summary, before, style=style, former=former)

    @app.put("/api/projects/{project}/findings/{key}/block")
    def block(
        project: str,
        key: str,
        kind: str = Body(),
        text: str = Body(),
        level: int = Body(1),
        at: int | None = Body(None),
        before: str | None = Body(None),
    ) -> dict:
        """Change a heading or a text of the report, or with the key "new" add one at the place `at`."""
        more = {"level": level, "at": at, "before": before, "key": None if key == "new" else key}
        return report.write_block(workspace.store(project), kind, text, **more)

    @app.get("/api/projects/{project}/report/numbers")
    def numbers(project: str) -> list[dict]:
        """The numbers of each result that a text can take in."""
        found = writer.contents(workspace.store(project), numbers=True)["entries"]
        return [e for e in found if e["is"] == "result"]

    @app.post("/api/projects/{project}/findings/{key}/take")
    def take(project: str, key: str) -> dict:
        """Put the result that was worked out again in the place of the old one."""
        return renewal.take(workspace.store(project), key)

    @app.post("/api/projects/{project}/findings/{key}/keep")
    def keep_old(project: str, key: str) -> dict:
        return renewal.keep_old(workspace.store(project), key)

    @app.put("/api/projects/{project}/findings/{key}/drawn")
    def drawn(project: str, key: str, made: dict = Body(), of_next: bool = Body(False)) -> dict:
        """The picture and tables that the page made from the answer of an update."""
        return renewal.drawn(workspace.store(project), key, made, of_next)

    @app.get("/api/projects/{project}/findings/{key}/word")
    def for_word(project: str, key: str) -> dict:
        """One result as HTML and as text, to be pasted into a document."""
        return report_page.for_word(workspace.store(project), key)

    @app.get("/api/projects/{project}/report/methods")
    def how(project: str) -> dict:
        """How the results were made, and what can be chosen about it."""
        store = workspace.store(project)
        found = methods.methods(store, leave_out=[])
        return {**found, "chosen": methods.settings_of(report.words(store)), "asks": methods.GAPS}

    @app.put("/api/projects/{project}/report/methods")
    def choose_how(
        project: str,
        length: str | None = Body(None),
        leave_out: list[str] | None = Body(None),
        answers: dict[str, str] | None = Body(None),
    ) -> dict:
        return methods.choose(workspace.store(project), length, leave_out, answers)

    @app.get("/api/projects/{project}/editions")
    def saved_files(project: str) -> dict:
        store = workspace.store(project)
        return {"editions": editions.editions(store), "warnings": editions.warnings(store)}

    @app.post("/api/projects/{project}/editions")
    def save_edition(project: str) -> dict:
        """Write the file of the report and keep it as an edition."""
        store = workspace.store(project)
        return editions.keep(store, report_page.write_page(store))

    @app.get("/api/projects/{project}/editions/{number}")
    def edition(project: str, number: int) -> FileResponse:
        page = editions.page(workspace.store(project), number)
        return FileResponse(page, media_type="text/html", headers={"Content-Security-Policy": "sandbox"})

    @app.get("/api/projects/{project}/reports")
    def reports(project: str) -> list[dict]:
        return several.reports(workspace.store(project))

    @app.post("/api/projects/{project}/reports")
    def copy_report(project: str, title: str = Body(), results: bool = Body(True)) -> dict:
        """A copy of the open report, or with `results` off an empty one. It is opened."""
        return several.copy(workspace.store(project), title, results=results)

    @app.put("/api/projects/{project}/reports/open")
    def open_report(project: str, name: str = Body(embed=True)) -> list[dict]:
        return several.open_report(workspace.store(project), name)

    @app.delete("/api/projects/{project}/reports/{name}")
    def delete_report(project: str, name: str) -> list[dict]:
        return several.delete(workspace.store(project), name)

    @app.get("/api/projects/{project}/holds")
    def what_it_holds(project: str) -> dict:
        """The single rows and small groups that the file of the report would give away, and what was chosen."""
        return holds.holds(workspace.store(project))

    @app.put("/api/projects/{project}/holds")
    def choose_what_it_holds(project: str, choices: dict = Body(embed=True)) -> dict:
        unknown = set(choices) - {"smallest", "steps", "sql", "results"}
        if unknown:
            raise PipelineError(f"Unknown choice '{min(unknown)}'.", "usage")
        return holds.choose(workspace.store(project), **choices)

    @app.post("/api/projects/{project}/holds")
    def one_holds(project: str, findings: list[dict] = Body(embed=True)) -> dict:
        """The same for results that are not in the report, such as one chart or those of a dashboard."""
        store = workspace.store(project)
        noted = [{**f, "facts": f.get("facts") or holds.facts(store, f)} for f in findings]
        return holds.holds(store, noted)

    @app.get("/api/projects/{project}/report.html")
    def report_file(project: str) -> HTMLResponse:
        return HTMLResponse(report_page.write_page(workspace.store(project)))

    @app.post("/api/projects/{project}/report.html")
    def page_of_results(
        project: str,
        title: str = Body(),
        summary: str = Body(""),
        findings: list[dict] = Body(),
        choice: dict | None = Body(None),
    ) -> HTMLResponse:
        """The same kind of file from results that are not in the report, such as the charts of a dashboard."""
        store = workspace.store(project)
        noted = [{**f, "facts": f.get("facts") or holds.facts(store, f)} for f in findings]
        return HTMLResponse(report_page.write_page(store, (title, summary, noted), choice))

    app.mount("/", StaticFiles(directory=UI, html=True))
    return app


MAKERS = {"combine": combine, "reshape": reshape}  # their settings, by the names of today


def _card(name: str, path: Path) -> dict:
    try:
        manifest = Store(path).manifest()
        return {
            "id": name,
            "task": manifest["task"],
            "tables": len(manifest["tables"]),
            "created": manifest["created"],
        }
    except PipelineError as error:
        return {"id": name, "error": str(error)}


def _table(store: Store, name: str) -> dict:
    meta, entry, log = data.table_meta(store, name), store.table_entry(name), data.step_log(store, name)
    hidden, _ = data.hidden_columns(store, name)
    return {
        **{k: meta[k] for k in ("id", "source", "imported", "notes")},
        "options": meta["options"]
        | {k: made.saved(store, name) for k, made in MAKERS.items() if k in meta["options"]},
        "compared": meta.get("compared"),
        "rows": log[-1]["after"] if log else meta["rows"],
        "counted": log
        is not None,  # otherwise the steps still have to run, and `rows` is the count before them
        "log": log or [],
        # What fixes call otherwise than the file does: {name in the file: name now}.
        "renamed": {c: n for c, n in data.names_now(store, name).items() if c != n},
        "original": {"rows": meta["rows"], "types": meta["types"], "imported": meta.get("imported")},
        "types": {c: t for c, t in data.table_types(store, name).items() if c not in hidden},
        "hidden": hidden,
        "roles": entry["roles"],
        "steps": entry["steps"],
        "rules": entry.get("rules", []),
        "answer_rules": entry.get("answer_rules", []),
        "fills_ahead": data.fills_ahead(entry["steps"], store.manifest()["task"], now=True),
        "keepable": data.locked.keepable(store, name),
        "guessed": data.guessed(store, name),
        "prep": entry.get("prep", {}),
        "prep_from": entry.get("prep_from"),
        "newer": reuse.newer(store, name),
        "derived": [c for c in data.derived_columns(store, name) if c not in hidden],
        "left_out": data.left_out(store, name),
        "offsets": [c for c in data.no_zone_yet(store, name) if c not in hidden],
        "came_twice": {c: n for c, n in data.hour_twice(store, name).items() if c not in hidden},
        "outdated": data.outdated(store, name),
        "aside_before": locked.aside(store, name),
        "question": locked.question(store, name),
        "refreshable": pipelines.refreshable(store, name),
    }


def _settings(run: dict) -> dict:
    """What can differ between two runs on the same rows."""
    spec = run["spec"]
    names = ("features", "params", "prep", "threshold", "handle", "log_target", "calibrate", "seed")
    prep = spec.get("prep")
    if prep and "scale" in prep:  # true and false are from before there was a choice
        spec = {**spec, "prep": {**prep, "scale": core.scale_of(prep)}}
    return {
        **{k: spec.get(k) for k in names},
        "learn_weight": spec.get("learn_weight", True),
        "smote": spec.get("smote"),
        "directions": spec.get("directions") or {},
        "seeds": spec.get("seeds", 1),
        "target_scale": spec.get("target_scale"),
        "range": spec.get("range"),
    }


def _is_data(name: str) -> bool:
    """Whether a file can become a table. One with the types of another file is no table."""
    return Path(name).suffix.lower() in DATA_FILES and not name.endswith(types_file.ENDING)


def _import_source(workspace: Workspace, store: Store, params: dict) -> dict:
    if "catalog" in params:
        params = {**params, "catalog": _catalog(workspace, store, params["catalog"])}
    if key := params.pop("upload", None):
        folder = store.path / ".tmp" / f"upload-{key}"
        files = list(folder.iterdir()) if str(key).isalnum() and folder.is_dir() else []
        files = [f for f in files if _is_data(f.name)] or files
        if len(files) != 1:
            raise PipelineError("The uploaded file is gone. Add it again.", "not_found")
        return {**params, "path": str(files[0])}
    if "root" not in params or "file" not in params:
        raise PipelineError("Choose a file.")
    root, file = params.pop("root"), params.pop("file")
    path = workspace.resolve(root, file)
    # A folder or a pattern would be expanded later and could then follow a link out of the approved folder.
    if any(c in file for c in "*?[") or not path.is_file():
        folder = path.parent
        files = [f.name for f in folder.iterdir() if _is_data(f.name)] if folder.is_dir() else []
        raise PipelineError(
            f"Choose one file. There is no {path.name} here.{near([path.name], files)}", "not_found"
        )
    return {**params, "path": str(path)}


def _catalog(workspace: Workspace, store: Store, given: dict | None) -> str | None:
    """The file with the names for the codes of a SAS file. The browser names an upload or an approved folder, no path."""
    if given is None:
        return None
    if not isinstance(given, dict):
        raise PipelineError("catalog can only be a path on the command line.", "forbidden")
    return _import_source(workspace, store, {k: given[k] for k in ("upload", "root", "file") if k in given})[
        "path"
    ]


def _import_sources(workspace: Workspace, store: Store, params: dict) -> dict:
    """Several files, or all those in an approved folder that have a name like `files`."""
    wanted, folder = params.pop("sources", None), params.pop("folder", None)
    if folder is not None:
        root = folder.get("root", "")
        place = workspace.resolve(root, folder.get("path", ""))
        outside_projects(place)
        pattern = params.pop("files", None)
        found = parts.files_in(place, pattern, workspace.roots[root])
        together = {"path": str(place), "files": pattern}
        return {
            **params,
            "sources": [{"path": str(p)} for p in found],
            "source": place.name,
            "folder": together,
        }
    if not isinstance(wanted, list) or not wanted:
        raise PipelineError("Choose at least one file.")
    sources = []
    for one in wanted[: parts.MOST_FILES]:
        found = _import_source(workspace, store, {k: one[k] for k in ("upload", "root", "file") if k in one})
        kept = {k: one[k] for k in ("sheet", "settings") if one.get(k)}
        if "catalog" in (own := kept.get("settings", {})):
            kept["settings"] = {**own, "catalog": _catalog(workspace, store, own["catalog"])}
        sources.append({"path": found["path"], **kept})
    names = list(dict.fromkeys(Path(s["path"]).name for s in sources))
    return {**params, "sources": sources, "source": names[0] if len(names) == 1 else f"{len(names)} files"}


def outside_projects(folder: Path) -> None:
    """The inside of a project is closed: the locked test rows are a file there."""
    home = next((p for p in (folder, *folder.parents) if (p / "project.toml").is_file()), None)
    if home and folder not in (home, home / "exports"):
        raise PipelineError("Files inside a project cannot be imported, except from exports.", "forbidden")


def _is_ours(request: Request, table: Path = Path("/proc/net/tcp")) -> bool:
    """Whether the program that asks runs under the same account as this app. Only Linux shows every account how a
    program was started, and there the system also tells who has a connection. The administrator may do everything anyway,
    and the Windows browser of WSL arrives under that account, or in a way that the list does not show."""
    if not sys.platform.startswith("linux") or request.client is None:
        return True
    try:
        lines = [line.split() for line in table.read_text().splitlines()[1:]]
    except OSError:
        return False
    port, here = f":{request.client.port:04X}", f":{request.url.port or 80:04X}"
    owners = {int(line[7]) for line in lines if line[1].endswith(port) and line[2].endswith(here)}
    if not owners:
        return "microsoft" in platform.release().lower()
    return owners <= {os.getuid(), 0}


def free_port(wanted: int) -> int:
    for port in (wanted, 0):
        with socket.socket() as probe:
            if os.name != "nt":  # there it would also take a port that is in use
                # After a quick restart the port still waits for its old connections. The server may take it all the same.
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                probe.bind(("127.0.0.1", port))
                return probe.getsockname()[1]
            except OSError:
                continue
    raise PipelineError("No free port was found.", "usage")


def open_ui(folder: str | Path, roots: list[str], port: int = 8765, open_browser: bool = True) -> None:
    import uvicorn

    data.APART = True
    workspace, token, port = Workspace(folder, roots), secrets.token_urlsafe(24), free_port(port)
    address, start = f"http://127.0.0.1:{port}/#token={token}", secrets.token_urlsafe(24)

    runner = JobRunner()

    class Server(uvicorn.Server):
        def handle_exit(self, sig, frame) -> None:
            runner.close()
            super().handle_exit(sig, frame)

        async def startup(self, sockets=None) -> None:
            await super().startup(sockets)
            # Only now can a browser connect.
            print(f"Workbench: {address}\nProjects in: {workspace.folder}\nStop with Ctrl+C.", flush=True)
            for link in workspace.left_out():
                print(
                    f"Not shown: {link.name} is a link to a project in {link.resolve().parent}. To open it here, start "
                    "with --root and that folder.",
                    flush=True,
                )
            if slow_drive(workspace.folder):
                print(
                    "This folder is on a Windows drive, which is slow to read from Linux. Projects in a folder of "
                    "Linux itself, such as ~/projects, open and calculate faster.",
                    flush=True,
                )
            if open_browser:
                page = f"http://127.0.0.1:{port}/#start={start}"
                threading.Thread(target=webbrowser.open, args=[page], daemon=True).start()

    app = create_app(workspace, token, port, runner=runner, first=start if open_browser else None)
    with contextlib.suppress(KeyboardInterrupt):
        # A page that connects just while the app stops keeps asking, and uvicorn would wait for it without end.
        settings = {"log_level": "warning", "timeout_graceful_shutdown": STOP_SECONDS}
        Server(uvicorn.Config(app, host="127.0.0.1", port=port, **settings)).run()
