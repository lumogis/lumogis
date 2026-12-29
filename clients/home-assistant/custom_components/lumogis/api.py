# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The Lumogis HTTP client and its pure helpers.

``reply_speech`` and ``flow_error`` import nothing from Home Assistant, so
Lumogis's own tests load this file by path and run them without Home Assistant.

The client has four methods and no other reach: it never calls a Home Assistant
service. Lumogis answers with text, with the sound of a text, or with one automation the
member saved (``automations.py`` adds that one to Home Assistant).
"""

from __future__ import annotations

import json
import re
from typing import Any

import aiohttp

try:  # Loaded by path in Lumogis's own tests: no package around it
    from .const import AUTOMATION_PATH
    from .const import AUTOMATION_TIMEOUT_S
    from .const import CHECK_PATH
    from .const import CONTRACT_VERSION
    from .const import CONVERSE_PATH
    from .const import FALLBACK_SPEECH
    from .const import MAX_AUTOMATION_BYTES
    from .const import MAX_REPLY_BYTES
    from .const import MAX_SPEAK_BYTES
    from .const import MIN_HA_VERSION
    from .const import SPEAK_CONNECT_TIMEOUT_S
    from .const import SPEAK_PATH
    from .speech import BAD_ANSWER
    from .speech import LANGUAGE
    from .speech import TIMEOUT
    from .speech import SpeakFailed
except ImportError:  # pragma: no cover - the path-loaded case
    import importlib.util
    import pathlib

    def _by_path(name: str):
        spec = importlib.util.spec_from_file_location(
            f"lumogis_{name}", pathlib.Path(__file__).with_name(f"{name}.py")
        )
        module = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
        spec.loader.exec_module(module)  # type: ignore[union-attr]
        return module

    _const = _by_path("const")
    _speech = _by_path("speech")
    BAD_ANSWER = _speech.BAD_ANSWER
    LANGUAGE = _speech.LANGUAGE
    TIMEOUT = _speech.TIMEOUT
    SpeakFailed = _speech.SpeakFailed
    AUTOMATION_PATH = _const.AUTOMATION_PATH
    AUTOMATION_TIMEOUT_S = _const.AUTOMATION_TIMEOUT_S
    CHECK_PATH = _const.CHECK_PATH
    MAX_AUTOMATION_BYTES = _const.MAX_AUTOMATION_BYTES
    CONTRACT_VERSION = _const.CONTRACT_VERSION
    CONVERSE_PATH = _const.CONVERSE_PATH
    FALLBACK_SPEECH = _const.FALLBACK_SPEECH
    MAX_REPLY_BYTES = _const.MAX_REPLY_BYTES
    MIN_HA_VERSION = _const.MIN_HA_VERSION
    MAX_SPEAK_BYTES = _const.MAX_SPEAK_BYTES
    SPEAK_CONNECT_TIMEOUT_S = _const.SPEAK_CONNECT_TIMEOUT_S
    SPEAK_PATH = _const.SPEAK_PATH


def reply_speech(status: int, content_type: str | None, body: bytes) -> str:
    """The sentence to speak for one Lumogis reply; the fixed fallback for anything else."""
    if status != 200 or not content_type or "application/json" not in content_type.lower():
        return FALLBACK_SPEECH
    if len(body) > MAX_REPLY_BYTES:
        return FALLBACK_SPEECH
    try:
        data = json.loads(body)
    except ValueError:
        return FALLBACK_SPEECH
    speech = data.get("speech") if isinstance(data, dict) else None
    if not isinstance(speech, str) or not speech.strip():
        return FALLBACK_SPEECH
    return speech


def speak_failure(status: int, body: bytes) -> SpeakFailed:
    """What a refused or failed ``speak`` call means: the reason, and whether to pause."""
    try:
        data = json.loads(body)
    except ValueError:
        data = None
    code = data.get("error") if isinstance(data, dict) else None
    if status == 422 and code == "voice_language":
        return SpeakFailed(LANGUAGE)
    if status == 503 and code == "tts_busy":
        return SpeakFailed("its voice is busy")
    if status in (413, 422, 429):
        return SpeakFailed("it refused this piece")
    if status in (401, 404):
        return SpeakFailed("refused (token, or Lumogis is older)", pause=True)
    if status == 503:
        return SpeakFailed("its voice is not available", pause=True)
    return SpeakFailed(BAD_ANSWER, pause=True)


def _version_tuple(version: str) -> tuple[int, ...]:
    parts: list[int] = []
    for piece in version.split(".")[:3]:
        digits = re.match(r"\d+", piece)
        if not digits:
            break
        parts.append(int(digits.group()))
    return tuple(parts)


def flow_error(status: int | None, body: bytes | str | dict | None, ha_version: str) -> str | None:
    """The config-flow error key for one answer of the check call; ``None`` means fine.

    ``status`` is ``None`` when no answer came at all (a connection error).
    """
    if _version_tuple(ha_version) < MIN_HA_VERSION:
        return "ha_too_old"
    if status is None:
        return "cannot_connect"
    data: Any = body
    if isinstance(body, (bytes, str)):
        try:
            data = json.loads(body)
        except ValueError:
            data = None
    if not isinstance(data, dict):
        data = {}
    if status == 401:
        return "sign_in_required" if data.get("error") == "sign_in_required" else "invalid_auth"
    if status == 200:
        return None if data.get("contract") == CONTRACT_VERSION else "unsupported_core"
    return "cannot_connect"


class LumogisClient:
    """Talks to one Lumogis Core with one speaker token."""

    def __init__(self, session: aiohttp.ClientSession, url: str, token: str) -> None:
        self._session = session
        self._url = url.rstrip("/")
        self._token = token

    def __repr__(self) -> str:  # never show the token
        return f"LumogisClient({self._url!r})"

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._token}"}

    async def converse(self, payload: dict[str, Any], timeout_s: float) -> str:
        """Send one sentence; return the sentence to speak. Never raises on a bad answer."""
        try:
            async with self._session.post(
                f"{self._url}{CONVERSE_PATH}",
                json=payload,
                headers=self._headers(),
                timeout=aiohttp.ClientTimeout(total=timeout_s),
                allow_redirects=False,
            ) as resp:
                body = await resp.content.read(MAX_REPLY_BYTES + 1)
                return reply_speech(resp.status, resp.headers.get("Content-Type"), body)
        except (aiohttp.ClientError, TimeoutError):
            return FALLBACK_SPEECH

    async def speak(self, text: str, language: str | None, timeout_s: float) -> bytes:
        """One piece of an answer as WAV; ``SpeakFailed`` for anything else."""
        payload = {"text": text}
        if language:
            payload["language"] = language
        try:
            async with self._session.post(
                f"{self._url}{SPEAK_PATH}",
                json=payload,
                headers=self._headers(),
                timeout=aiohttp.ClientTimeout(
                    total=timeout_s,
                    connect=SPEAK_CONNECT_TIMEOUT_S,
                    sock_connect=SPEAK_CONNECT_TIMEOUT_S,
                    # Else a wait of 5 s or more is rounded up to the next full second.
                    ceil_threshold=60,
                ),
                allow_redirects=False,
            ) as resp:
                if resp.status != 200:
                    raise speak_failure(resp.status, await resp.content.read(MAX_REPLY_BYTES + 1))
                if resp.content_type != "audio/wav":
                    raise SpeakFailed(BAD_ANSWER, pause=True)
                audio = bytearray()
                async for chunk in resp.content.iter_chunked(64 * 1024):
                    audio += chunk
                    if len(audio) > MAX_SPEAK_BYTES:
                        raise SpeakFailed(BAD_ANSWER, pause=True)
                return bytes(audio)
        # Order matters: a connect timeout is also a TimeoutError.
        except (aiohttp.ClientConnectorError, aiohttp.ConnectionTimeoutError):
            raise SpeakFailed("not reachable", pause=True) from None
        except TimeoutError:
            raise SpeakFailed(TIMEOUT) from None
        except aiohttp.ClientError:
            raise SpeakFailed("not reachable", pause=True) from None

    async def check(self, ha_version: str) -> str | None:
        """Ask Core whether the token and the contract are fine; the flow error key or ``None``."""
        try:
            async with self._session.get(
                f"{self._url}{CHECK_PATH}",
                headers=self._headers(),
                timeout=aiohttp.ClientTimeout(total=10),
                allow_redirects=False,
            ) as resp:
                body = await resp.content.read(MAX_REPLY_BYTES + 1)
                return flow_error(resp.status, body, ha_version)
        except (aiohttp.ClientError, TimeoutError):
            return flow_error(None, None, ha_version)

    async def fetch_automation(self, ticket: str) -> dict[str, Any] | None:
        """The automation behind a one-time number; ``None`` when Lumogis gives none."""
        try:
            async with self._session.post(
                f"{self._url}{AUTOMATION_PATH}",
                json={"ticket": ticket},
                headers=self._headers(),
                timeout=aiohttp.ClientTimeout(total=AUTOMATION_TIMEOUT_S, ceil_threshold=60),
                allow_redirects=False,
            ) as resp:
                if resp.status != 200:
                    return None
                body = bytearray()
                async for chunk in resp.content.iter_chunked(16 * 1024):
                    body += chunk
                    if len(body) > MAX_AUTOMATION_BYTES:
                        return None
        except (aiohttp.ClientError, TimeoutError):
            return None
        try:
            data = json.loads(bytes(body))
        except ValueError:
            return None
        return data if isinstance(data, dict) else None
