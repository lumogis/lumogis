# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""lumogis-cleaner: says where the personal data in a text is. ``GET /health``, ``POST /v1/detect``.

A 200 means that every finder ran over the whole text; anything else is ``{"code": ...}``.
The text and the names never leave the request: not into a log, an error or a later answer.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import threading
import warnings
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated
from typing import Literal

from __version__ import __version__
from detect import Deadline
from detect import Detector
from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import StringConstraints
from pydantic import ValidationError
from starlette.applications import Starlette
from starlette.requests import ClientDisconnect
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

PORT = 8002
MODEL_DIR = Path(os.environ.get("CLEANER_MODEL_DIR", "/models/gliner2"))
MAX_BODY_BYTES = 8 * 1024 * 1024
MAX_TEXT = 20_000
MAX_NAMES = 5_000
DEADLINE_S = 45.0
# A window that is running can't be stopped. Past this the caller gets its answer all the same.
HARD_LIMIT_S = 55.0
MAX_WAITING = 4
MAX_WAIT_S = 15.0
_WARM_UP = {"en": "Call Anna Example on 0400 000 000.", "de": "Ruf Anna Beispiel an: 030 000000."}

# The only logger that writes anything. It gets codes and type names, never a message or a text.
log = logging.getLogger("lumogis-cleaner")


def mute_library_handlers() -> None:
    """Some libraries bring their own output (transformers does): run this after loading, too."""
    for name, logger in list(logging.Logger.manager.loggerDict.items()):
        if isinstance(logger, logging.Logger) and name != log.name:
            logger.handlers = []


def silence_libraries() -> None:
    """Library logs and warnings can quote the text, so none of them reaches the output."""
    warnings.simplefilter("ignore")
    logging.lastResort = None
    logging.getLogger().handlers = [logging.NullHandler()]
    mute_library_handlers()
    log.handlers = [logging.StreamHandler(sys.stderr)]
    log.handlers[0].setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.setLevel(logging.INFO)
    log.propagate = False


def load_detector() -> Detector:
    import torch
    from engines import Gliner2
    from engines import Presidio

    torch.set_num_threads(min(4, os.cpu_count() or 1))
    detector = Detector(Presidio(), Gliner2(MODEL_DIR))
    for language, text in _WARM_UP.items():
        items, _ = detector.detect(
            text, language=language, names=[], terms=[], deadline=Deadline(DEADLINE_S)
        )
        if not any(i.type == "PERSON" for i in items):
            raise RuntimeError("the built-in sentence was not recognised")
    return detector


_Name = Annotated[str, StringConstraints(min_length=1, max_length=100)]


class DetectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    text: Annotated[str, StringConstraints(min_length=1)]
    language: Literal["en", "de", "auto"] = "auto"
    names: list[_Name] = []
    terms: list[_Name] = []


class Refused(Exception):
    def __init__(self, status: int, code: str) -> None:
        super().__init__(code)
        self.status = status
        self.code = code


class Gate:
    """One text at a time; a few callers may wait a little, the rest are told ``busy``."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._waiting = 0

    async def enter(self) -> None:
        if self._lock.locked() and self._waiting >= MAX_WAITING:
            raise Refused(503, "busy")
        self._waiting += 1
        try:
            await asyncio.wait_for(self._lock.acquire(), MAX_WAIT_S)
        except TimeoutError:
            raise Refused(503, "busy") from None
        finally:
            self._waiting -= 1

    def leave(self) -> None:
        self._lock.release()


async def _read(request: Request) -> DetectRequest:
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BODY_BYTES:
            raise Refused(413, "too_long")
    try:
        asked = DetectRequest.model_validate_json(bytes(body))
    except ValidationError:
        raise Refused(422, "invalid") from None
    if len(asked.text) > MAX_TEXT:
        raise Refused(413, "too_long")
    if len(asked.names) > MAX_NAMES or len(asked.terms) > MAX_NAMES:
        raise Refused(422, "invalid")
    return asked


async def _detect(request: Request) -> dict:
    state = request.app.state
    if state.detector is None:
        raise Refused(503, "loading" if state.status == "loading" else "detector_failed")
    asked = await _read(request)
    await state.gate.enter()
    try:
        work = asyncio.get_running_loop().run_in_executor(
            state.worker,
            lambda: state.detector.detect(
                asked.text,
                language=asked.language,
                names=asked.names,
                terms=asked.terms,
                deadline=Deadline(DEADLINE_S),
            ),
        )
    except BaseException:
        state.gate.leave()
        raise

    def done(finished: asyncio.Future) -> None:
        # The gate opens when the work has really ended, also if nobody waits for it any more.
        state.gate.leave()
        if not finished.cancelled():
            finished.exception()  # marks it as seen, so asyncio doesn't log it

    work.add_done_callback(done)
    try:
        items, language = await asyncio.wait_for(asyncio.shield(work), HARD_LIMIT_S)
    except TimeoutError:
        raise Refused(503, "timeout") from None
    except Exception as exc:
        log.error("detector_failed %s", type(exc).__name__)
        raise Refused(503, "detector_failed") from None
    return {
        "items": [
            {"start": i.start, "end": i.end, "type": i.type, "unsure": i.unsure} for i in items
        ],
        "language": language,
        "detector": state.detector.name,
    }


async def detect(request: Request) -> JSONResponse:
    try:
        return JSONResponse(await _detect(request))
    except Refused as refused:
        if refused.status == 503:
            log.warning("refused %s", refused.code)
        return JSONResponse({"code": refused.code}, status_code=refused.status)


async def health(request: Request) -> JSONResponse:
    state = request.app.state
    if state.detector is None:
        return JSONResponse({"status": state.status}, status_code=503)
    return JSONResponse({"status": "ok", "detector": state.detector.name, "version": __version__})


class Quiet:
    """The last stop for an unexpected error: uvicorn would print it with its traceback."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = False

        async def watched(message) -> None:
            nonlocal started
            started = True
            await send(message)

        try:
            await self.app(scope, receive, watched)
        except ClientDisconnect:
            return
        except Exception as exc:
            log.error("unexpected %s", type(exc).__name__)
            if not started:
                body = json.dumps({"code": "detector_failed"}).encode()
                headers = [(b"content-type", b"application/json")]
                await send({"type": "http.response.start", "status": 503, "headers": headers})
                await send({"type": "http.response.body", "body": body})


def create_app(load: Callable[[], Detector] = load_detector) -> Quiet:
    @asynccontextmanager
    async def lifespan(app: Starlette):
        app.state.gate = Gate()
        app.state.worker = ThreadPoolExecutor(1, thread_name_prefix="detect")

        def loading() -> None:
            try:
                detector = load()
                mute_library_handlers()
                app.state.detector = detector
                app.state.status = "ok"
                log.info("ready %s", app.state.detector.name)
            except Exception as exc:
                app.state.status = "failed"
                log.error("load_failed %s", type(exc).__name__)

        threading.Thread(target=loading, name="load", daemon=True).start()
        yield
        app.state.worker.shutdown(wait=False, cancel_futures=True)

    app = Starlette(
        routes=[
            Route("/health", health, methods=["GET"]),
            Route("/v1/detect", detect, methods=["POST"]),
        ],
        lifespan=lifespan,
    )
    app.state.detector = None
    app.state.status = "loading"
    return Quiet(app)


def serve(app: Quiet) -> None:
    import uvicorn

    silence_libraries()
    uvicorn.run(
        app,
        host="0.0.0.0",  # noqa: S104  # only Core shares its network
        port=int(os.environ.get("CLEANER_PORT", PORT)),
        log_config=None,
        access_log=False,
        server_header=False,
    )


if __name__ == "__main__":
    serve(create_app())
