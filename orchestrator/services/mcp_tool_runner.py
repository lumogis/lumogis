# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""How Core runs an MCP tool: off the event loop, result checked, errors reworded.

Imported by ``services.mcp_write`` too, so the ``mcp`` package (optional in slim
installs) is only imported inside :meth:`ToolRunner.wrap`.
"""

from __future__ import annotations

import contextlib
import inspect
import logging
import traceback
from collections import defaultdict
from collections.abc import Callable
from functools import wraps

import anyio
from models import mcp_write
from pydantic import BaseModel
from pydantic import ValidationError

# Errors whose own text can quote member content.
try:
    from psycopg2 import Error as _DbError
except ImportError:  # slim installs
    _QUOTING_ERRORS = (ValidationError,)
else:
    _QUOTING_ERRORS = (ValidationError, _DbError)

_log = logging.getLogger(__name__)

# A choice, not a measurement: AI tools never take all of the worker threads the web
# routes share, and slow writes never hold up a read.
_READ_SLOTS = 4
_WRITE_SLOTS = 2

# Only a ValidationError of one of these is the caller's own input.
_INPUT_MODELS = frozenset(
    model.__name__
    for model in (
        mcp_write.AddMemoryInput,
        mcp_write.AddEntityInput,
        mcp_write.AddRelationInput,
        mcp_write.ForgetInput,
        mcp_write.UpdateObservationInput,
        mcp_write.CheckpointInput,
    )
)

_NO_MEMBER = (
    "This connection has no Lumogis member. Create a token in Lumogis under "
    "Settings, Connected AI apps."
)
_READ_FAILED = (
    "Lumogis could not finish this. Try again; if it keeps failing, check the Lumogis log."
)
_WRITE_FAILED = (
    "Lumogis could not finish this, and part of it may be saved. "
    "Look it up with recall or entity.lookup before you repeat it."
)


class ToolInputError(ValueError):
    """The caller can fix this; the message is written for the model to read."""


class NoMcpMemberError(RuntimeError):
    """No member can be resolved for this MCP call."""


def _input_message(exc: ValidationError) -> str:
    return "\n".join(
        f"{'.'.join(map(str, e['loc']))}: {e['msg'].removeprefix('Value error, ')}"
        for e in exc.errors()
    )


def _log_failure(tool: str, exc: Exception) -> None:
    chain: list[BaseException] = []
    cause: BaseException | None = exc
    while cause is not None and cause not in chain:
        chain.append(cause)
        cause = cause.__cause__ or cause.__context__
    if not any(isinstance(e, _QUOTING_ERRORS) for e in chain):
        _log.error("MCP tool %s failed", tool, exc_info=exc)
        return
    # Also as a cause of another error: log types, codes and places, never the texts.
    lines = []
    for e in chain:
        line = type(e).__name__
        if isinstance(e, ValidationError):
            where = [(".".join(map(str, i["loc"])), i["type"]) for i in e.errors()]
            line += f", {e.title} did not validate: {where}"
        elif code := getattr(e, "pgcode", None):
            line += f", pgcode {code}"
        lines.append(line)
        lines += [
            f"  {f.filename}:{f.lineno} in {f.name}" for f in traceback.extract_tb(e.__traceback__)
        ]
    _log.error("MCP tool %s failed: %s", tool, "\n".join(lines))


class ToolRunner:
    """One per FastMCP server: owns the thread slots and the per-member write locks."""

    def __init__(self, member: Callable[[], str]) -> None:
        self._member = member
        self._read_slots = anyio.CapacityLimiter(_READ_SLOTS)
        self._write_slots = anyio.CapacityLimiter(_WRITE_SLOTS)
        self._write_locks: defaultdict[str, anyio.Lock] = defaultdict(anyio.Lock)

    def _write_lock(self):
        try:
            return self._write_locks[self._member()]
        except Exception:  # noqa: BLE001 — the tool reports the scope or member error itself
            return contextlib.nullcontext()

    def wrap(
        self, fn: Callable[..., dict], *, result: type[BaseModel], writes: bool
    ) -> Callable[..., object]:
        """The async function to register for ``fn``, with ``result`` as its output type."""
        from mcp.server.fastmcp.exceptions import ToolError

        def checked(kwargs: dict) -> dict:
            out = fn(**kwargs)
            # The SDK checks too, but after us, and it shows the model the raw error.
            result.model_validate(out)
            return out

        @wraps(fn)
        async def run(**kwargs):
            try:
                if not writes:
                    return await anyio.to_thread.run_sync(checked, kwargs, limiter=self._read_slots)
                # One write per member at a time: two corrections of one memory would
                # leave two current ones. A cancelled call waits for its thread, so
                # the lock is held until the write has ended.
                async with self._write_lock():
                    return await anyio.to_thread.run_sync(
                        checked, kwargs, limiter=self._write_slots
                    )
            except ToolInputError as exc:
                raise ToolError(str(exc)) from None
            except NoMcpMemberError:
                _log.warning("MCP tool %s: no member for this connection", fn.__name__)
                raise ToolError(_NO_MEMBER) from None
            except Exception as exc:
                if isinstance(exc, ValidationError) and exc.title in _INPUT_MODELS:
                    raise ToolError(_input_message(exc)) from None
                _log_failure(fn.__name__, exc)
                raise ToolError(_WRITE_FAILED if writes else _READ_FAILED) from None

        # The SDK reads the input and output schema from the signature.
        signature = inspect.signature(fn, eval_str=True).replace(return_annotation=result)
        run.__signature__ = signature
        run.__annotations__ = {
            **{name: p.annotation for name, p in signature.parameters.items()},
            "return": result,
        }
        del run.__wrapped__
        return run
