# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Server-Sent Events endpoint — real-time updates to connected clients.

GET /events — SSE stream. Events pushed via hooks on every:
  SIGNAL_RECEIVED         → new signal summary
  ACTION_EXECUTED         → action result
  ROUTINE_ELEVATION_READY → approval prompt

Architecture:
  - One asyncio.Queue per connected client.
  - Hook callbacks run in ThreadPoolExecutor threads; they call
    loop.call_soon_threadsafe(queue.put_nowait, event_str) to bridge.
  - A 5-minute circular buffer enables reconnection via Last-Event-ID.
  - Keepalive comments (": ping") sent every 15s to prevent proxy timeouts.
  - Events are user-scoped: only events matching the connected user_id are sent.
  - ``close_streams_for_user`` ends a member's open streams after a credential
    revocation commits (LUM-917): a stream authenticates once, when it opens.
"""

import asyncio
import json
import logging
import threading
import time
from collections import deque
from typing import AsyncGenerator

import hooks
from auth import get_user
from events import Event
from fastapi import APIRouter
from fastapi import HTTPException
from fastapi import Request
from fastapi.responses import StreamingResponse

_log = logging.getLogger(__name__)

router = APIRouter(tags=["events"])

# ---------------------------------------------------------------------------
# Global connection registry and event buffer
# ---------------------------------------------------------------------------

# List of (user_id, asyncio.Queue, asyncio.AbstractEventLoop) per connection.
_connections: list[tuple[str, asyncio.Queue, asyncio.AbstractEventLoop]] = []

# Circular event buffer for Last-Event-ID reconnection.
# Each entry: (event_id: str, user_id: str, event_str: str, timestamp: float)
_buffer: deque = deque(maxlen=500)
_BUFFER_TTL = 300  # 5 minutes

# Monotonic event counter for IDs.
_event_counter = 0

# LUM-216 slice 2 — debounced wow-state invalidation hint for connected clients.
WOW_READINESS_DEBOUNCE_S = 1.5
_wow_debounce_lock = threading.Lock()
_wow_debounce_timers: dict[str, threading.Timer] = {}
_document_debounce_lock = threading.Lock()
_document_debounce_timers: dict[str, threading.Timer] = {}


# ---------------------------------------------------------------------------
# Hook callbacks (wired in main.py)
# ---------------------------------------------------------------------------


# Phase 3 — every event must carry a real owner. We do not silently
# accept "default" anymore. Hook callbacks must be invoked with a
# concrete user_id; missing it logs+drops rather than fanning out to
# all listeners.


def _make_sse_event(event_type: str, data: dict, *, user_id: str) -> str:
    """Build an SSE message string. ``user_id`` is required."""
    global _event_counter
    _event_counter += 1
    event_id = str(_event_counter)
    payload = json.dumps(data, default=str)
    msg = f"id: {event_id}\nevent: {event_type}\ndata: {payload}\n\n"
    _buffer.append((event_id, user_id, msg, time.monotonic()))
    return msg


def _push_to_connections(event_type: str, data: dict, *, user_id: str) -> None:
    """Thread-safe fanout. ``user_id`` is required and used for routing."""
    if not user_id:
        _log.warning(
            "SSE %s dropped: missing user_id (Phase 3 requires explicit ownership)",
            event_type,
        )
        return
    event_str = _make_sse_event(event_type, data, user_id=user_id)
    for conn_user, queue, loop in list(_connections):
        if conn_user != user_id and conn_user != "__all__":
            continue
        try:
            loop.call_soon_threadsafe(queue.put_nowait, event_str)
        except Exception:
            pass


def enqueue_user_sse(event_type: str, data: dict, *, user_id: str) -> None:
    """Public wrapper for in-app notification delivery (LUM-93)."""
    _push_to_connections(event_type, data, user_id=user_id)


# Put on a stream's queue to tell ``generate()`` to end (LUM-917).
_STREAM_CLOSE = object()


def _offer_close(queue: asyncio.Queue) -> None:
    """Runs on the stream's loop: queue the close sentinel, dropping the oldest item if full."""
    try:
        queue.put_nowait(_STREAM_CLOSE)
    except asyncio.QueueFull:
        # The stream is closing anyway, so the oldest queued event can go.
        try:
            queue.get_nowait()
        except asyncio.QueueEmpty:
            pass
        try:
            queue.put_nowait(_STREAM_CLOSE)
        except asyncio.QueueFull:
            pass


def close_streams_for_user(user_id: str) -> int:
    """Ends every open stream of ``user_id`` (LUM-917).

    Called after a credential revocation commits; the client's reconnect then
    meets the new ``token_version``. Returns how many streams were told to close.
    """
    closed = 0
    for conn_user, queue, loop in list(_connections):
        if conn_user != user_id:
            continue
        try:
            loop.call_soon_threadsafe(_offer_close, queue)
            closed += 1
        except RuntimeError:
            # The stream's loop is already closed; nothing left to end.
            continue
    return closed


def on_signal_received(**kwargs) -> None:
    signal = kwargs.get("signal")
    if signal is None:
        return
    user_id = getattr(signal, "user_id", None)
    if not user_id:
        _log.warning("signal_received hook: signal has no user_id; dropping")
        return
    _push_to_connections(
        "signal_received",
        {
            "signal_id": signal.signal_id,
            "title": signal.title,
            "url": signal.url,
            "importance_score": signal.importance_score,
            "relevance_score": signal.relevance_score,
        },
        user_id=user_id,
    )


def on_action_executed(**kwargs) -> None:
    user_id = kwargs.get("user_id")
    if not user_id:
        _log.warning("action_executed hook: missing user_id; dropping SSE fanout")
        return
    _push_to_connections(
        "action_executed",
        {
            "action_name": kwargs.get("action_name"),
            "connector": kwargs.get("connector"),
            "success": kwargs.get("success"),
            "reverse_token": kwargs.get("reverse_token"),
            "audit_id": kwargs.get("audit_id"),
        },
        user_id=user_id,
    )


def on_routine_elevation_ready(**kwargs) -> None:
    user_id = kwargs.get("user_id")
    if not user_id:
        _log.warning("routine_elevation_ready hook: missing user_id; dropping SSE fanout")
        return
    _push_to_connections(
        "routine_elevation_ready",
        {
            "connector": kwargs.get("connector"),
            "action_type": kwargs.get("action_type"),
            "approval_count": kwargs.get("approval_count"),
        },
        user_id=user_id,
    )


def _schedule_wow_readiness_push(user_id: str) -> None:
    """Debounced SSE hint so web clients refetch ``GET /me/wow-state`` (LUM-216 slice 2)."""

    def _fire() -> None:
        with _wow_debounce_lock:
            _wow_debounce_timers.pop(user_id, None)
        _push_to_connections("wow_readiness_changed", {}, user_id=user_id)

    with _wow_debounce_lock:
        existing = _wow_debounce_timers.pop(user_id, None)
        if existing is not None:
            existing.cancel()
        timer = threading.Timer(WOW_READINESS_DEBOUNCE_S, _fire)
        timer.daemon = True
        _wow_debounce_timers[user_id] = timer
        timer.start()


def on_wow_readiness_entity_created(**kwargs) -> None:
    user_id = kwargs.get("user_id")
    if not user_id:
        _log.warning("entity_created hook: missing user_id; dropping wow SSE hint")
        return
    if kwargs.get("is_staged"):
        return
    _schedule_wow_readiness_push(user_id)


def on_wow_readiness_document_ingested(**kwargs) -> None:
    user_id = kwargs.get("user_id")
    if not user_id:
        _log.warning("document_ingested hook: missing user_id; dropping wow SSE hint")
        return
    _schedule_wow_readiness_push(user_id)


def _schedule_document_status_push(user_id: str) -> None:
    """Debounced SSE hint so web clients invalidate document list queries (LUM-160)."""

    def _fire() -> None:
        with _document_debounce_lock:
            _document_debounce_timers.pop(user_id, None)
        try:
            _push_to_connections("document_status_changed", {}, user_id=user_id)
        except Exception as exc:
            _log.debug("document_status_changed SSE push failed user_id=%s: %s", user_id, exc)

    with _document_debounce_lock:
        existing = _document_debounce_timers.pop(user_id, None)
        if existing is not None:
            existing.cancel()
        timer = threading.Timer(WOW_READINESS_DEBOUNCE_S, _fire)
        timer.daemon = True
        _document_debounce_timers[user_id] = timer
        timer.start()


def on_document_status_document_ingested(**kwargs) -> None:
    user_id = kwargs.get("user_id")
    if not user_id:
        _log.warning("document_ingested hook: missing user_id; dropping document SSE hint")
        return
    _schedule_document_status_push(user_id)


def register_hooks() -> None:
    """Register SSE push callbacks on relevant events. Call from main.py."""
    hooks.register(Event.ACTION_EXECUTED, on_action_executed)
    hooks.register(Event.ENTITY_CREATED, on_wow_readiness_entity_created)
    hooks.register(Event.DOCUMENT_INGESTED, on_wow_readiness_document_ingested)
    hooks.register(Event.DOCUMENT_INGESTED, on_document_status_document_ingested)
    _log.info("SSE hooks registered (notification types via InAppChannel)")


# ---------------------------------------------------------------------------
# SSE endpoint
# ---------------------------------------------------------------------------


@router.get("/events")
async def sse_stream(request: Request):
    """Stream Server-Sent Events to the client.

    Supports Last-Event-ID header for reconnection: replays buffered events
    newer than the provided ID (up to 5 minutes old).
    """
    user = get_user(request)
    if user is None:
        raise HTTPException(status_code=401, detail="Authentication required for SSE")
    user_id = user.user_id

    loop = asyncio.get_running_loop()
    queue: asyncio.Queue = asyncio.Queue(maxsize=200)
    conn = (user_id, queue, loop)
    _connections.append(conn)

    # Replay missed events from buffer if Last-Event-ID is provided.
    last_id = request.headers.get("last-event-id") or request.headers.get("Last-Event-ID")
    if last_id:
        cutoff = time.monotonic() - _BUFFER_TTL
        replay = [
            (eid, uid, msg, ts)
            for eid, uid, msg, ts in _buffer
            if ts >= cutoff and (uid == user_id or uid == "__all__")
        ]
        # Replay events with ID greater than last_id.
        try:
            last_int = int(last_id)
            replay = [(eid, uid, msg, ts) for eid, uid, msg, ts in replay if int(eid) > last_int]
        except ValueError:
            replay = []

        for _, _, msg, _ in replay:
            await queue.put(msg)

    async def generate() -> AsyncGenerator[str, None]:
        try:
            while True:
                if await request.is_disconnected():
                    break
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=15)
                    if event is _STREAM_CLOSE:
                        break
                    yield event
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
        finally:
            try:
                _connections.remove(conn)
            except ValueError:
                pass

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
