# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Text from a recording, through the speech engine of the household's Home Assistant (LUM-1216).

Only a local engine is used, and only when the saved address is at home. ``None`` from
:func:`transcribe` always means "use our own model"; it never raises. Home Assistant is only
asked for text: nothing is answered or switched there.
"""

from __future__ import annotations

import io
import ipaddress
import json
import logging
import re
import threading
import time
import wave
from dataclasses import dataclass
from urllib.parse import quote

import httpx
from models.api_v1 import TranscriptionResult
from services.capped_body import BodyDeadline
from services.capped_body import read_capped_body
from services.house import connection
from services.house import registry
from services.house._http import ha_http_client
from services.house.connection import HomeAssistantConnection
from services.house.errors import HouseNotConnected
from services.house.errors import HouseReadError

import config

_log = logging.getLogger(__name__)

TOTAL_SEC = 10.0  # for the whole detour; connecting can add a little
LOOKUP_SEC = 5.0
STATUS_SEC = 3.0
MIN_STEP_SEC = 0.5
ENGINE_TTL_SEC = 300.0
NO_ENGINE_TTL_SEC = 60.0  # an admin may be adding one right now
PAUSE_SEC = 60.0
MAX_ANSWER_BYTES = 64 * 1024

#: The integration of engines that run at home. Anything else is refused, so a new online
#: integration is refused too.
LOCAL_PLATFORM = "wyoming"
# Both come from Home Assistant and go into a path and a header.
_ENGINE_ID = re.compile(r"stt\.[a-z0-9_]+")
_LANGUAGE = re.compile(r"[A-Za-z0-9_-]{1,35}")
_TAILSCALE_V6 = ipaddress.ip_network("fd7a:115c:a1e0::/48")

#: For tests, as ``HAClient.default_transport``.
default_transport: httpx.BaseTransport | None = None


@dataclass(frozen=True)
class Engine:
    engine_id: str
    language: str
    assistant: str


@dataclass(frozen=True)
class SpeechStatus:
    """What the settings page says; ``state`` is ``None`` when Home Assistant is not in use."""

    state: str | None = None
    assistant: str | None = None
    language: str | None = None


_lock = threading.Lock()
# All three are per address and token (``registry._digest``).
_engines: dict[str, tuple[float, Engine | None, str]] = {}
_paused: dict[str, float] = {}  # until when
_timed_out: set[str] = set()  # the last request got no answer in time
# The saved address is refused or not at home. A name that does not resolve counts as that,
# and can take seconds to fail.
_address_paused = 0.0


def _clear() -> None:
    global _address_paused
    with _lock:
        _address_paused = 0.0
        _engines.clear()
        _paused.clear()
        _timed_out.clear()


connection.register_cache_clearer(_clear)


def wav_samples(audio: bytes) -> bytes | None:
    """The samples of a 16 kHz, mono, 16 bit, uncompressed WAV; ``None`` for anything else."""
    try:
        with wave.open(io.BytesIO(audio), "rb") as w:
            shape = (w.getframerate(), w.getnchannels(), w.getsampwidth(), w.getcomptype())
            if shape != (16000, 1, 2, "NONE"):
                return None
            samples = w.readframes(w.getnframes())
    except (wave.Error, EOFError):
        return None
    return samples[: len(samples) // 2 * 2] or None


def _is_paused(key: str) -> bool:
    with _lock:
        return time.monotonic() < _paused.get(key, 0.0)


def _pause(key: str) -> None:
    with _lock:
        _paused[key] = time.monotonic() + PAUSE_SEC
        _timed_out.discard(key)


def _lookup(conn: HomeAssistantConnection, deadline: float) -> tuple[Engine | None, str]:
    """Assistants in the order preferred first, then as listed; the first local engine."""
    found = registry.load_assistants(conn, deadline=deadline)
    if found is None:
        return None, "unreadable"
    pipelines, preferred = found
    reg = None
    refused = False
    for p in sorted(pipelines, key=lambda p: p.get("id") != preferred):
        engine_id, language = p.get("stt_engine"), p.get("stt_language")
        if not (isinstance(engine_id, str) and engine_id):
            continue
        if not (isinstance(language, str) and _LANGUAGE.fullmatch(language)):
            continue
        if "speech_to_phrase" in engine_id:  # knows only fixed commands
            continue
        if not _ENGINE_ID.fullmatch(engine_id):
            refused = True
            continue
        if reg is None:
            reg = registry.load(conn, deadline=deadline)
            if reg is None:
                return None, "unreadable"
        platform = reg.entity_platform.get(engine_id)
        if platform is None:
            registry.forget(conn)  # kept for minutes; an engine added since is not in it
        if platform != LOCAL_PLATFORM:
            # Not in the list: added just now or gone. No reason to call it an online one.
            refused = refused or platform is not None
            continue
        name = p.get("name")
        return Engine(engine_id, language, name if isinstance(name, str) else ""), "ready"
    return None, "online_only" if refused else "none"


def find_engine(conn: HomeAssistantConnection, *, deadline: float) -> tuple[Engine | None, str]:
    """The engine to use and why: ready, none, online_only or unreadable."""
    key = registry._digest(conn)
    started = time.monotonic()
    with _lock:
        hit = _engines.get(key)
    if hit is not None:
        ttl = ENGINE_TTL_SEC if hit[2] == "ready" else NO_ENGINE_TTL_SEC
        if started - hit[0] < ttl:
            return hit[1], hit[2]
    deadline = min(deadline, started + LOOKUP_SEC)
    if deadline - started < MIN_STEP_SEC:
        return None, "unreadable"
    engine, state = _lookup(conn, deadline)
    # A failure caused only by the caller's short deadline says nothing about the house.
    cut_short = (
        state == "unreadable"
        and deadline - started < min(LOOKUP_SEC, registry.BUDGET_SEC)
        and time.monotonic() >= deadline - 0.05
    )
    if not cut_short:
        with _lock:
            _engines[key] = (time.monotonic(), engine, state)
    return engine, state


def _home_ips(conn: HomeAssistantConnection) -> list[str]:
    """Where Home Assistant is, if that is at home; else none, and nothing is sent.

    Asked for every recording, which then goes to one of exactly these addresses: a name can
    lead somewhere else a moment later.
    """
    from services import task_models

    ips = task_models.house_ips(conn.base_url)
    # Tailscale's IPv6 range counts as private, but its other end can be anywhere.
    return [] if any(ipaddress.ip_address(ip) in _TAILSCALE_V6 for ip in ips) else ips


def _speaks_another_language(engine: Engine, asked: str | None = None) -> bool:
    hint = (asked or config.get_stt_language() or "").strip()
    return bool(hint) and _base_language(hint) != _base_language(engine.language)


def _fallback(reason: str, level: int = logging.WARNING) -> None:
    """Why our own model is used. Only fixed words: never text, address, token or a name."""
    _log.log(level, "event=stt_house_fallback reason=%s", reason)


def transcribe(audio: bytes, *, language: str | None) -> TranscriptionResult | None:
    """The text from Home Assistant, or ``None``: use our own model."""
    try:
        return _transcribe(audio, language)
    except Exception as exc:  # noqa: BLE001 - whatever goes wrong here, our own model is there
        _log.warning("event=stt_house_fallback reason=error type=%s", type(exc).__name__)
        return None


def _transcribe(audio: bytes, language: str | None) -> TranscriptionResult | None:
    global _address_paused
    deadline = time.monotonic() + TOTAL_SEC
    try:
        if not connection.speech_enabled():
            return None
    except Exception:  # noqa: BLE001
        return _fallback("settings")
    samples = wav_samples(audio)
    if samples is None:
        return _fallback("format", logging.DEBUG)  # every Dictate recording
    if time.monotonic() < _address_paused:
        return _fallback("paused", logging.DEBUG)
    try:
        conn = connection.load_home_assistant()
    except HouseNotConnected:
        return _fallback("not_connected", logging.DEBUG)
    except HouseReadError as exc:
        if exc.code == "invalid_url":
            _address_paused = time.monotonic() + PAUSE_SEC
            return _fallback("invalid_address")
        return _fallback("not_connected", logging.DEBUG)
    except Exception:  # noqa: BLE001
        return _fallback("settings")
    key = registry._digest(conn)
    if _is_paused(key):
        return _fallback("paused", logging.DEBUG)
    ips = _home_ips(conn)
    if not ips:
        _address_paused = time.monotonic() + PAUSE_SEC
        return _fallback("remote")
    engine, state = find_engine(conn, deadline=deadline)
    if engine is None:
        return _fallback(state)
    if _speaks_another_language(engine, language):
        return _fallback("language", logging.DEBUG)
    return _post(conn, ips, key, engine, samples, deadline)


def _base_language(tag: str) -> str:
    return tag.replace("_", "-").split("-")[0].lower()


def _send(
    conn: HomeAssistantConnection,
    ip: str,
    path: str,
    headers: dict[str, str],
    samples: bytes,
    deadline: float,
) -> tuple[int, bytes]:
    """One request to one checked address; the status and, for a 200, the body.

    The server and the certificate check still see the saved name.
    """
    base = httpx.URL(conn.base_url)
    url = str(base.copy_with(host=ip)).rstrip("/") + path
    extensions = {"sni_hostname": base.raw_host.decode("ascii")} if base.scheme == "https" else {}
    # A transport of its own: with HTTP_PROXY set, httpx would hand the recording to the proxy.
    transport = default_transport or httpx.HTTPTransport()
    remaining = max(deadline - time.monotonic(), MIN_STEP_SEC)
    with ha_http_client(conn, read_timeout=remaining, transport=transport) as client:
        with client.stream(
            "POST",
            url,
            content=samples,
            headers={**headers, "Host": base.netloc.decode("ascii")},
            extensions=extensions,
        ) as resp:
            if resp.status_code != 200:
                return resp.status_code, b""
            body = read_capped_body(resp, max_bytes=MAX_ANSWER_BYTES, deadline=deadline)
            return 200, body


def _post(
    conn: HomeAssistantConnection,
    ips: list[str],
    key: str,
    engine: Engine,
    samples: bytes,
    deadline: float,
) -> TranscriptionResult | None:
    started = time.monotonic()
    if deadline - started < MIN_STEP_SEC:
        return _fallback("no_time")
    # Home Assistant passes the body on as raw samples, so the WAV header stays behind.
    content = (
        "format=wav; codec=pcm; sample_rate=16000; bit_rate=16; channel=1; "
        f"language={engine.language}"
    )
    path = f"/api/stt/{quote(engine.engine_id, safe='')}"
    headers = {"X-Speech-Content": content}
    try:
        for i, ip in enumerate(ips, start=1):
            try:
                status, body = _send(conn, ip, path, headers, samples, deadline)
                break
            except (httpx.ConnectError, httpx.ConnectTimeout):
                # Nothing was sent yet. A name often has an IPv6 address no container reaches.
                if i == len(ips) or deadline - time.monotonic() < MIN_STEP_SEC:
                    raise
    except (httpx.ReadTimeout, BodyDeadline):
        # A model Home Assistant has to load first may need longer once, so only the second
        # in a row pauses.
        with _lock:
            again = key in _timed_out
            _timed_out.add(key)
        if again:
            _pause(key)
        return _fallback("unreachable")
    except httpx.HTTPError:
        _pause(key)
        return _fallback("unreachable")
    except ValueError:  # the body is over the cap
        return _fallback("bad_answer")
    with _lock:
        _timed_out.discard(key)
    if status in (401, 403):
        _pause(key)
        return _fallback("auth")
    if status == 404:
        with _lock:
            _engines.pop(key, None)
        return _fallback("engine_gone")
    if status >= 500 or 300 <= status < 400:
        _pause(key)
        return _fallback("unreachable")
    if status != 200:
        return _fallback("rejected")
    try:
        answer = json.loads(body)
    except ValueError:
        return _fallback("bad_answer")
    if not isinstance(answer, dict):
        return _fallback("bad_answer")
    if answer.get("result") != "success":
        return _fallback("rejected")
    text = answer.get("text")
    if not isinstance(text, str):
        return _fallback("bad_answer")
    _log.info("event=stt_house ms=%d", int((time.monotonic() - started) * 1000))
    return TranscriptionResult(
        text=text.strip(),
        language=engine.language,
        duration_seconds=len(samples) / 32000,
        provider="home_assistant",
        model=None,
    )


def status(*, lookup: bool = True) -> SpeechStatus:
    """For the settings page. ``lookup=False``: the lists were just found unreadable."""
    try:
        try:
            conn = connection.load_home_assistant()
        except HouseNotConnected:
            return SpeechStatus()
        if config.get_stt_backend() == "none":
            return SpeechStatus("stt_off")
        if _is_paused(registry._digest(conn)):
            return SpeechStatus("paused")
        if not _home_ips(conn):
            return SpeechStatus("remote")
        if not lookup:  # no second wait for a house that did not answer
            return SpeechStatus("unreadable")
        engine, state = find_engine(conn, deadline=time.monotonic() + STATUS_SEC)
        if engine is None:
            return SpeechStatus(state)
        if _speaks_another_language(engine):
            state = "other_language"
        return SpeechStatus(state, engine.assistant, engine.language)
    except Exception:  # noqa: BLE001 - the page still loads
        return SpeechStatus("unreadable")
