"""A small HTTP service for one registered model, or for whichever version of it is in production."""

from __future__ import annotations

import contextlib
import copy
import hmac
import os
import socket
import ssl
import sys
import threading
import time
import uuid
from collections import Counter
from collections.abc import Callable
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Any, Literal

import polars as pl
from fastapi import FastAPI, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException

from . import codes, record_keys
from . import portable as core
from .described import with_columns
from .follow import Follower
from .insight import explain_records
from .portable import ROW, PipelineError, read_inputs
from .project import LOOPBACK
from .scoring import EXPECTED, FAR, NO_ANSWER, NOT_KNOWN, OUTSIDE
from .watch import ASKED_AGAIN, Answered, Told, no_outcomes, outcomes_of, strange_words, told_by_service

MAX_ROWS = 10_000
MAX_EXPLAINED = 1000  # an explanation is much larger than a prediction
MAX_BYTES = 10 << 20
MOST_AT_ONCE = (
    1000  # connections; more get a 503 at once instead of using up the files that a program may open
)
WHOLE_REQUEST = (
    60  # seconds for a request to come in; then the connection is closed, because it takes a place
)
STOP_SECONDS = (
    5  # after Ctrl+C or a stop signal, requests that run may take this long; then the program ends anyway
)
SECONDS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5)


class PredictRequest(BaseModel):
    rows: list[dict] = Field(min_length=1, description="One object per row, with column names as keys.")
    strict: bool = Field(
        False,
        description="Refuse rows with columns the model does not use, labels it never met, or numbers far outside the "
        "training rows. A model can also refuse new labels of some columns by itself, see `/v1/schema`.",
    )
    on_error: Literal["refuse", "skip"] = Field(
        "refuse",
        description="What one bad row does: refuse all of them, or skip it. Then `errors` says what was wrong with each "
        "skipped row, and `rows` which rows the predictions belong to.",
    )
    fill_from_rows: bool = Field(
        False,
        description="Fill blanks from the other rows of this request, where the model's table did so. Only for rows "
        "that are a history in order: the answers then depend on which rows are sent together.",
    )
    labels: bool = Field(
        False, description='Add the name of an answer that is a code, such as "Phase III" for 3, as `label`.'
    )


class ExplainRequest(BaseModel):
    rows: list[dict] = Field(min_length=1, description="One object per row, with column names as keys.")
    outcome: str | None = Field(None, description="Class to explain. Default: the predicted one.")
    fill_from_rows: bool = Field(False, description="As for a prediction.")


def problem(status: int, error: PipelineError) -> JSONResponse:
    body = {"title": str(error), "status": status, "code": error.code, "errors": error.details[:20]}
    return JSONResponse(body, status, media_type="application/problem+json")


class Outcome(BaseModel):
    id: str | int = Field(
        description="The id of the row, or its prediction id if the model has no id column."
    )
    actual: str | int | float | bool = Field(description="What really happened.")
    after: float | None = Field(
        None,
        ge=0,
        description="For a model of the time until something happens: how long it took, in the unit of its time.",
    )
    asked_on: date | None = Field(
        None,
        description="The day of the question that this is the answer to, such as 2025-01-31. Needed when the same id was "
        "asked about on several days. Then it goes to the last question up to that day.",
    )


class OutcomesRequest(BaseModel):
    outcomes: list[Outcome] = Field(min_length=1, max_length=MAX_ROWS)


def create_app(
    path: str | Path,
    *,
    api_key: str | None = None,
    allow_code: bool = False,
    watch: str | Path | bool = False,
    follow: bool = False,
    since: str | None = None,
    ahead: float | None = None,
    local: bool = False,
) -> FastAPI:
    """`watch` keeps a record of live use: True in the project of the model, or a folder. With `follow` the service
    changes to another version by itself when that one goes to production. `since` and `ahead` are for a model of the
    time until something happens, asked about rows already under way. A `local` service answers only when it is called by
    a name of this computer, so that no web page can reach it under a name of its own."""
    follower = Follower(path, follow=follow, allow_code=allow_code, watch=watch, since=since, ahead=ahead)
    name, first, lock = follower.now.names["name"], follower.now.scorer, threading.Lock()
    counts: Counter = Counter()
    answered, told, reading = Answered(), Told(), threading.Lock()

    @asynccontextmanager
    async def life(_: FastAPI):
        follower.start()
        yield
        follower.close()

    app = FastAPI(
        title=f"{name} predictions",
        version="production" if follow else first.sha256[:12],
        redoc_url=None,
        docs_url=None,
        lifespan=life,
    )
    app.state.follower = follower

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if local and _host(request.headers.get("host", "")) not in LOOPBACK:
            text = "Without an API key this service only answers to localhost and 127.0.0.1."
            return problem(403, PipelineError(text, "forbidden"))
        if request.url.path != "/health" and api_key:
            scheme, _, sent = request.headers.get("authorization", "").partition(" ")
            if scheme.lower() != "bearer":
                sent = ""
            if not hmac.compare_digest(sent.encode(), api_key.encode()):
                return problem(
                    401, PipelineError("Send the API key as 'Authorization: Bearer <key>'.", "unauthorized")
                )
        length = request.headers.get("content-length")
        in_parts = "transfer-encoding" in request.headers  # then the length says nothing about the size
        if request.method == "POST" and (
            in_parts or length is None or not length.isdigit() or int(length) > MAX_BYTES
        ):
            return problem(
                413, PipelineError("Send at most 10 MB per request, with a Content-Length.", "too_large")
            )
        started, status = time.perf_counter(), 500
        try:
            response = await call_next(request)
            status = response.status_code
            return response
        finally:  # a crash counts too
            if request.url.path == "/v1/predict":
                took = time.perf_counter() - started
                with lock:
                    counts[f'requests_total{{status="{status}"}}'] += 1
                    counts["seconds_sum"] += took
                    counts["seconds_count"] += 1
                    for limit in SECONDS:
                        counts[f'seconds_bucket{{le="{limit}"}}'] += took <= limit

    @app.exception_handler(PipelineError)
    async def refused(_: Request, error: PipelineError):
        return problem(503 if error.code == "withdrawn" else 422, error)

    @app.exception_handler(UnicodeError)
    async def no_text(_: Request, error: UnicodeError):  # half a character, such as \ud800
        return problem(422, PipelineError("A text of the request holds a sign that is no letter.", "invalid"))

    @app.exception_handler(RequestValidationError)
    async def malformed(_: Request, error: RequestValidationError):
        details = [{"field": ".".join(map(str, e["loc"])), "message": e["msg"]} for e in error.errors()]
        return problem(422, PipelineError("The request is not in the expected form.", "invalid", details))

    @app.exception_handler(HTTPException)
    async def unreadable(request: Request, error: HTTPException):
        if error.status_code != 400:
            return await http_exception_handler(request, error)
        words = "The request cannot be read. A number may have too many digits, or lists lie too deep in each other."
        return problem(422, PipelineError(words, "invalid"))

    @app.post("/v1/predict")
    def predict(body: PredictRequest) -> dict:
        if len(body.rows) > MAX_ROWS:
            return problem(
                413, PipelineError(f"Send at most {MAX_ROWS:,} rows, or use batch scoring.", "too_large")
            )
        asked: list = []
        strange: Counter = Counter()
        if body.strict and first.forecasts:
            words = (
                "A forecast reads its whole history at once, so `strict` cannot check its rows. Leave it out."
            )
            raise PipelineError(words, "usage")
        with follower.use() as live:
            ids, skipped = {}, 0
            if body.on_error == "skip" or body.strict:
                asked = []
                done = live.scorer.each_record(
                    body.rows,
                    unseen_total=strange,
                    seen=lambda *found: asked.append(found),
                    from_rows=body.fill_from_rows,
                    strict=body.strict,
                )
                if done.errors and body.on_error == "refuse":
                    raise PipelineError(
                        f"{len(done.errors):,} of {len(body.rows):,} rows were refused, so none was scored.",
                        "refused",
                        done.errors,
                    )
                rows, notes, skipped = done.answers, done.notes, len(done.errors)
                if body.strict and live.scorer.learned is None and not live.scorer.forecasts:
                    notes = [*notes, NOT_KNOWN]
                if body.on_error == "skip":
                    ids = {"rows": [i + 1 for i in done.places], "errors": done.errors}
                asked = _together(asked)
            else:
                rows, notes = live.scorer.records(
                    body.rows,
                    unseen_total=strange,
                    seen=lambda *found: asked.extend(found),
                    from_rows=body.fill_from_rows,
                )
            if live.recorder and rows:
                if live.recorder.needs_keys:
                    call = uuid.uuid4().hex
                    ids["prediction_ids"] = [f"{call}-{i}" for i in range(len(rows))]
                live.recorder.add(*asked, ids.get("prediction_ids"))
            plan = asked and live.scorer.plan_sha256(live.scorer.frame(asked[0].lazy(), body.fill_from_rows))
            ids |= {"plan_sha256": plan} if plan else {}
        with lock:
            counts["rows_total"] += len(rows)
            counts["rows_skipped_total"] += skipped
            for key, count in strange.items():
                if key.endswith(f", {OUTSIDE}"):
                    counts["values_far_outside_total"] += count
                    continue
                if key.endswith(f", {EXPECTED}"):
                    counts["expected_values_total"] += count
                    continue
                answer = key in (f"{live.scorer.spec['target']}, {k}" for k in (NO_ANSWER, FAR))
                counts["answers_out_of_reach_total" if answer else "unknown_values_total"] += count
                counts["unknown_value_warnings_total"] += not answer
        target = live.manifest["target"]
        if body.labels and (names := (live.manifest.get("codes") or {}).get(target)):
            as_name = "label_name" if any("label" in r for r in rows[:1]) else "label"
            rows = [
                {**r, as_name: codes.name_of(names, r[target])} if r.get(target) is not None else r
                for r in rows
            ]
        return {"model": live.names, "predictions": rows, "warnings": notes, **ids}

    @app.post("/v1/outcomes")
    def outcomes(body: OutcomesRequest) -> dict:
        """What really happened to rows that were answered before, for the accuracy over time.

        `matched` counts the outcomes that belong to a recorded answer, `unknown` those that belong to none.
        `asked_again` counts those that were not used, because their id was asked about on several days and no `asked_on`
        says which day is meant."""
        if not watch:
            raise PipelineError(
                "This service keeps no record of its answers. Start it with --watch.", "usage"
            )
        if first.forecasts or no_outcomes(first.spec):  # the same for every version of a model
            raise PipelineError(
                "Outcomes of a forecast are the later rows of its history. Add them as a table or file."
                if first.forecasts
                else no_outcomes(first.spec),
                "usage",
            )
        sent = pl.DataFrame(
            {
                ROW: pl.Series(range(len(body.outcomes)), dtype=pl.Int64),
                "id": pl.Series([str(o.id) for o in body.outcomes], dtype=pl.String),
                "actual": pl.Series([str(o.actual) for o in body.outcomes], dtype=pl.String),
                "after": pl.Series([o.after for o in body.outcomes], dtype=pl.Float64),
                "asked_on": pl.Series([o.asked_on for o in body.outcomes], dtype=pl.Date),
            }
        )
        day = "asked_on" if sent["asked_on"].count() else None
        with follower.use(
            to_answer=False
        ) as live:  # what really happened is worth knowing for a model that was stopped
            lines = outcomes_of(live.scorer, sent.lazy(), "id", "actual", strange := {}, "after", day)
            home = live.recorder.folder
            folders = [(home, record_keys.under_each(home, lines))]
            live.recorder.flush()  # an outcome can follow its answer at once
        for folder, scorer in follower.earlier():  # an outcome counts for the version that gave the answer
            with contextlib.suppress(PipelineError):  # such as a class that this version did not know
                earlier = outcomes_of(scorer, sent.lazy(), "id", "actual", {}, "after", day)
                folders.append((folder, record_keys.under_each(folder, earlier)))
        with reading:
            found, unclear = told_by_service(folders, answered, told, not core.is_survival(first.spec))
        keys = set(folders[0][1]["row"])
        warnings = [strange_words(strange, first.spec)] if strange else []
        if unclear:
            warnings.append(f"{len(unclear):,} of the outcomes were not used: {ASKED_AGAIN}.")
        return {
            "received": len(keys | found),
            "matched": len(found),
            "unknown": len(keys - found - unclear),
            **({"asked_again": len(unclear)} if unclear else {}),
            **({"warnings": warnings} if warnings else {}),
        }

    @app.post("/v1/explain")
    def explain(body: ExplainRequest) -> dict:
        if len(body.rows) > MAX_EXPLAINED:
            return problem(
                413, PipelineError(f"Send at most {MAX_EXPLAINED:,} rows to explain.", "too_large")
            )
        with follower.use() as live:
            rows, notes = explain_records(live.scorer, body.rows, body.outcome, body.fill_from_rows)
        return {"model": live.names, "explanations": rows, "warnings": notes}

    @app.get("/v1/schema")
    def schema() -> dict:
        live = follower.now
        keys = ("inputs", "target", "classes", "threshold", "task")
        keys += (
            ("forecast",) if live.manifest.get("forecast") else ()
        )  # its rows are a history, not questions
        keys += tuple(k for k in ("event", "made_by", "codes", "expected") if live.manifest.get(k))
        # What is checked for every row, and which rules of the table one row alone cannot be checked with.
        rules = {k: live.scorer.spec[k] for k in ("rules", "rules_not_checked") if live.scorer.spec.get(k)}
        about = {"model": live.names, **{k: live.manifest[k] for k in keys}, **rules}
        if not live.scorer.forecasts:
            about["learned_from"] = live.scorer.learned or "not known"  # lowest and highest number by column
        if refuses := core.refusing(live.scorer.fitted):
            about["refuses_new_labels"] = refuses
        if asked := live.scorer.under_way:
            about |= {"inputs": read_inputs(live.scorer.spec), "under_way": asked}
        return about

    @app.get("/health")
    def health() -> Any:
        """503 when the model was taken out of use, so that a load balancer sends its requests elsewhere."""
        names, waiting, gone = follower.now.names, follower.waiting, follower.withdrawn
        about = {
            "status": "withdrawn" if gone else "ok",
            **({"detail": gone} if gone else {}),
            "model": name,
            **{k: names[k] for k in ("version", "run", "sha256")},
            "follows_production": follow,
            **({"could_not_open_version": waiting} if waiting is not None else {}),
        }
        return JSONResponse(about, 503) if gone else about

    @app.get("/metrics", response_class=PlainTextResponse)
    def metrics() -> str:
        live = follower.now
        with lock:
            counts["watch_errors_total"] = live.recorder.errors if live.recorder else 0
            lines = [f"lowcodeml_{name} {value}" for name, value in sorted(counts.items())]
            lines.append(f'lowcodeml_seconds_bucket{{le="+Inf"}} {counts["seconds_count"]}')
        lines.append(
            f'lowcodeml_model_info{{name="{name}",version="{live.scorer.version or ""}",sha256="{live.scorer.sha256[:16]}"}} 1'
        )
        return "\n".join(lines) + "\n"

    general, described = app.openapi, threading.Lock()
    kept: dict[str, dict] = {}

    def openapi() -> dict:
        """The description of the version that answers now. It changes when a service follows production."""
        with described, follower.use(to_answer=False) as live:
            if live.scorer.sha256 not in kept:
                filled = with_columns(copy.deepcopy(general()), live.scorer, live.manifest, bool(api_key))
                kept.clear()
                kept[live.scorer.sha256] = filled
            return kept[live.scorer.sha256]

    app.openapi = openapi
    return app


def _host(sent: str) -> str:
    """The name in a Host header, without the port."""
    return sent[1:].partition("]")[0] if sent.startswith("[") else sent.partition(":")[0].lower()


def _together(parts: list[tuple[pl.DataFrame, pl.DataFrame, list[int]]]) -> list[pl.DataFrame]:
    """Rows that were scored in several parts, in the order in which they came."""
    if len(parts) < 2:
        return list(parts[0][:2]) if parts else []
    order = pl.Series([at for *_, places in parts for at in places]).arg_sort()
    return [pl.concat([p[i] for p in parts])[order] for i in (0, 1)]


def _certificate(certificate: str | Path | None, key: str | Path | None) -> dict[str, str]:
    """The settings of the server for HTTPS. What is wrong with the files is said here, before the model is opened."""
    if not certificate:
        if key:
            raise PipelineError("A --certificate-key needs its --certificate.", "usage")
        return {}
    for file in filter(None, (certificate, key)):
        if not Path(file).is_file():
            raise PipelineError(f"There is no file {file}.", "not_found")
    try:  # without the password here, the server would ask for one on the screen and wait
        ssl.create_default_context(ssl.Purpose.CLIENT_AUTH).load_cert_chain(certificate, key, password="")
    except (ssl.SSLError, OSError, ValueError) as error:
        raise PipelineError(
            f"{certificate} cannot be used for HTTPS. It must be a certificate in PEM form, with a private key that "
            "belongs to it and has no password.",
            "usage",
        ) from error
    return {"ssl_certfile": str(certificate)} | ({"ssl_keyfile": str(key)} if key else {})


def _free(host: str, port: int) -> None:
    """Say in words that the service cannot listen there, before the model is opened."""
    try:
        kind, *_, at = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)[0]
        with socket.socket(kind, socket.SOCK_STREAM) as tried:
            if os.name != "nt":  # as the server does: a port that was closed just now is free
                tried.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            tried.bind(at)
    except OSError as error:
        why = f"{error.strerror or error}. Another program may use it already: choose another --port, or stop that one."
        raise PipelineError(f"The service cannot listen on {host}, port {port}: {why}", "port") from error


def serve(
    path: str | Path,
    host: str = "127.0.0.1",
    port: int = 8080,
    *,
    api_key: str | None = None,
    allow_code=False,
    watch: str | Path | bool = False,
    follow: bool = False,
    since: str | None = None,
    ahead: float | None = None,
    ready: Callable[[], None] | None = None,
    certificate: str | Path | None = None,
    certificate_key: str | Path | None = None,
) -> None:
    """`ready` is called once the port is open. With a `certificate` it answers over HTTPS alone."""
    import uvicorn

    if host not in LOOPBACK and not api_key:
        raise PipelineError(
            "Other computers can reach this address, so an API key is required (ITHAX_ML_API_KEY).", "usage"
        )
    secure = _certificate(certificate, certificate_key)
    _free(host, port)
    if host not in LOOPBACK and not secure:
        print(
            "Warning: this service answers over HTTP, so whoever is on the way can read the API key, the rows and the "
            "answers. Give it a --certificate, or put a proxy with HTTPS in front and let only that one reach this port.",
            file=sys.stderr,
            flush=True,
        )
    options = {"allow_code": allow_code, "watch": watch, "follow": follow, "since": since, "ahead": ahead}
    app = create_app(path, api_key=api_key, local=not api_key, **options)

    from uvicorn.protocols.http.auto import AutoHTTPProtocol

    class Hurried(AutoHTTPProtocol):
        """A connection that sends nothing, or never ends its request, must not keep others out."""

        def connection_made(self, transport) -> None:
            super().connection_made(transport)
            self._since = self.loop.time()
            self._watch = self.loop.call_later(WHOLE_REQUEST / 6, self._look)

        def connection_lost(self, exc) -> None:
            self._watch.cancel()
            super().connection_lost(exc)

        def _look(self) -> None:
            now, cycle = self.loop.time(), self.cycle
            if cycle is not None and not cycle.more_body and not cycle.response_complete:
                self._since = now  # it is being answered
            elif cycle is not None and cycle.response_complete and self.timeout_keep_alive_task is not None:
                self._since = now  # nothing was begun since the last answer, and the server closes it soon
            if now - self._since > WHOLE_REQUEST:
                self.transport.close()
                return
            self._watch = self.loop.call_later(WHOLE_REQUEST / 6, self._look)

    class Server(uvicorn.Server):
        async def startup(self, sockets=None) -> None:
            await super().startup(sockets)
            if self.started and ready:
                ready()

    settings = {
        "log_level": "warning",
        "timeout_graceful_shutdown": STOP_SECONDS,
        "limit_concurrency": MOST_AT_ONCE,
        "http": Hurried,
        **secure,
    }
    server = Server(uvicorn.Config(app, host=host, port=port, **settings))
    with contextlib.suppress(KeyboardInterrupt):
        server.run()
    if not server.started:
        sys.exit(3)
