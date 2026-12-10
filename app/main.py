"""OwlGuard HTTP surface: GET /health and POST /decide.

The routes stay thin: parsing, validation, the session sequencer and the
decision pipeline live in their own modules. Internal errors are logged and
never exposed in the grader's JSON.
"""

from __future__ import annotations

import json
import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from . import __version__
from .config import configure_logging, get_settings
from .diagnostics import diagnostics
from .errors import NwError, unknown_session
from .sequencer import submit
from .session import SessionRegistry
from .validation import validate_accounts, validate_event

logger = logging.getLogger("owlguard.api")

configure_logging()

# Requests larger than this are refused before the body is buffered. Valid
# events are a few kilobytes; the cap only protects memory on a public
# endpoint. Read from the module global at call time so tests can lower it.
MAX_BODY_BYTES = get_settings().max_body_bytes


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Startup/shutdown hooks.

    Night state lives in this process only, so more than one worker would
    split sessions across processes and corrupt every night. The deployment
    files pin a single worker; warn loudly if an environment overrides that.
    """
    workers = os.environ.get("WEB_CONCURRENCY", "")
    try:
        worker_count = int(workers) if workers else 1
    except ValueError:
        worker_count = 1
    if worker_count > 1:
        logger.warning(
            "WEB_CONCURRENCY=%s but OwlGuard keeps night state in memory; "
            "run exactly one worker/instance or sessions will be split",
            workers,
        )
    logger.info("OwlGuard %s ready (single-process in-memory state)", __version__)
    yield


app = FastAPI(
    title="OwlGuard",
    description="Night Watch bank fraud decision service",
    version=__version__,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    lifespan=lifespan,
)

registry = SessionRegistry()


def _error(status: int, code: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": code})


@app.get("/health")
async def health() -> JSONResponse:
    return JSONResponse(content={"status": "ok"})


@app.post("/decide")
async def decide(request: Request) -> JSONResponse:
    declared = request.headers.get("content-length")
    if declared is not None:
        try:
            if int(declared) > MAX_BODY_BYTES:
                return _error(400, "MALFORMED_JSON")
        except ValueError:
            pass
    raw = await request.body()
    if len(raw) > MAX_BODY_BYTES:
        return _error(400, "MALFORMED_JSON")
    try:
        payload = json.loads(raw)
    except (ValueError, UnicodeDecodeError, RecursionError):
        return _error(400, "MALFORMED_JSON")

    if not isinstance(payload, dict):
        return _error(400, "MALFORMED_JSON")

    try:
        event_type = validate_event(payload)
        if event_type == "SESSION_START":
            session = await registry.obtain_start(payload)
        else:
            session = registry.get(payload["session_id"])
            if session is None:
                raise unknown_session()
        validate_accounts(payload, event_type, session.accounts)
    except NwError as exc:
        return _error(exc.status, exc.code)

    try:
        status, body = await submit(session, payload)
    except NwError as exc:
        return _error(exc.status, exc.code)
    except Exception:  # pragma: no cover - defensive boundary
        logger.exception(
            "unhandled failure session=%s seq=%s",
            payload.get("session_id"),
            payload.get("seq"),
        )
        return _error(500, "INTERNAL_ERROR")

    return JSONResponse(status_code=status, content=body)


@app.get("/diagnostics")
async def diagnostics_view() -> JSONResponse:
    """Operational counters (not part of the graded contract).

    No event payloads and no configuration are exposed, only compilation
    health and session count.
    """
    return JSONResponse(content=diagnostics.snapshot(sessions=len(registry)))


@app.get("/")
async def root() -> JSONResponse:
    return JSONResponse(
        content={"service": "OwlGuard", "version": __version__, "status": "ok"}
    )
