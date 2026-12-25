"""A small HTTP service for one registered model."""

from __future__ import annotations

import hmac
import threading
import time
from collections import Counter
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field

from .insight import explain_records
from .portable import PipelineError
from .registry import OpenBundle

MAX_ROWS = 10_000
MAX_EXPLAINED = 1000  # an explanation is much larger than a prediction
MAX_BYTES = 10 << 20
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
SECONDS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5)


class PredictRequest(BaseModel):
    rows: list[dict] = Field(min_length=1, description="One object per row, with column names as keys.")
    strict: bool = Field(False, description="Refuse rows with columns the model does not use.")


class ExplainRequest(BaseModel):
    rows: list[dict] = Field(min_length=1, description="One object per row, with column names as keys.")
    outcome: str | None = Field(None, description="Class to explain. Default: the predicted one.")


def problem(status: int, error: PipelineError) -> JSONResponse:
    body = {"title": str(error), "status": status, "code": error.code, "errors": error.details[:20]}
    return JSONResponse(body, status, media_type="application/problem+json")


def create_app(path: str | Path, *, api_key: str | None = None, allow_code: bool = False) -> FastAPI:
    bundle = OpenBundle(path, allow_code=allow_code)
    manifest, scorer, lock = bundle.manifest, bundle.scorer, threading.Lock()
    model = {"name": manifest["name"], "run": manifest["run"], "sha256": scorer.sha256}
    counts: Counter = Counter()
    app = FastAPI(
        title=f"{manifest['name']} predictions", version=scorer.sha256[:12], redoc_url=None, docs_url=None
    )
    app.state.bundle = bundle  # keeps the unpacked files alive

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if request.url.path != "/health" and api_key:
            sent = request.headers.get("authorization", "").removeprefix("Bearer ")
            if not hmac.compare_digest(sent.encode(), api_key.encode()):
                return problem(
                    401, PipelineError("Send the API key as 'Authorization: Bearer <key>'.", "unauthorized")
                )
        length = request.headers.get("content-length")
        if request.method == "POST" and (length is None or not length.isdigit() or int(length) > MAX_BYTES):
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
        return problem(422, error)

    @app.exception_handler(RequestValidationError)
    async def malformed(_: Request, error: RequestValidationError):
        details = [{"field": ".".join(map(str, e["loc"])), "message": e["msg"]} for e in error.errors()]
        return problem(422, PipelineError("The request is not in the expected form.", "invalid", details))

    @app.post("/v1/predict")
    def predict(body: PredictRequest) -> dict:
        if len(body.rows) > MAX_ROWS:
            return problem(
                413, PipelineError(f"Send at most {MAX_ROWS:,} rows, or use batch scoring.", "too_large")
            )
        rows, notes = scorer.records(body.rows)
        if body.strict and any(n.startswith("Ignored") for n in notes):
            raise PipelineError(notes[0], "extra_columns")
        with lock:
            counts["rows_total"] += len(rows)
            counts["unknown_value_warnings_total"] += sum("never seen" in n for n in notes)
        return {"model": model, "predictions": rows, "warnings": notes}

    @app.post("/v1/explain")
    def explain(body: ExplainRequest) -> dict:
        if len(body.rows) > MAX_EXPLAINED:
            return problem(
                413, PipelineError(f"Send at most {MAX_EXPLAINED:,} rows to explain.", "too_large")
            )
        rows, notes = explain_records(scorer, body.rows, body.outcome)
        return {"model": model, "explanations": rows, "warnings": notes}

    @app.get("/v1/schema")
    def schema() -> dict:
        keys = ("inputs", "target", "classes", "threshold", "task")
        keys += ("forecast",) if manifest.get("forecast") else ()  # its rows are a history, not questions
        return {"model": model, **{k: manifest[k] for k in keys}}

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok", "model": manifest["name"]}

    @app.get("/metrics", response_class=PlainTextResponse)
    def metrics() -> str:
        with lock:
            lines = [f"lowcodeml_{name} {value}" for name, value in sorted(counts.items())]
            lines.append(f'lowcodeml_seconds_bucket{{le="+Inf"}} {counts["seconds_count"]}')
        lines.append(f'lowcodeml_model_info{{name="{manifest["name"]}",sha256="{scorer.sha256[:16]}"}} 1')
        return "\n".join(lines) + "\n"

    return app


def serve(
    path: str | Path,
    host: str = "127.0.0.1",
    port: int = 8080,
    *,
    api_key: str | None = None,
    allow_code=False,
) -> None:
    import uvicorn

    if host not in LOOPBACK and not api_key:
        raise PipelineError(
            "Other computers can reach this address, so an API key is required (LOWCODEML_API_KEY).", "usage"
        )
    uvicorn.run(
        create_app(path, api_key=api_key, allow_code=allow_code), host=host, port=port, log_level="warning"
    )
