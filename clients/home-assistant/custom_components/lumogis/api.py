# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The Lumogis HTTP client and two pure helpers.

``reply_speech`` and ``flow_error`` import nothing from Home Assistant, so
Lumogis's own tests load this file by path and run them without Home Assistant.

The client has two methods and no other reach: it never calls a Home Assistant
service. Lumogis does the work and answers with text.
"""

from __future__ import annotations

import json
import re
from typing import Any

import aiohttp

try:  # Loaded by path in Lumogis's own tests: no package around it
    from .const import CHECK_PATH
    from .const import CONTRACT_VERSION
    from .const import CONVERSE_PATH
    from .const import FALLBACK_SPEECH
    from .const import MAX_REPLY_BYTES
    from .const import MIN_HA_VERSION
except ImportError:  # pragma: no cover - the path-loaded case
    import importlib.util
    import pathlib

    _spec = importlib.util.spec_from_file_location(
        "lumogis_const", pathlib.Path(__file__).with_name("const.py")
    )
    _const = importlib.util.module_from_spec(_spec)  # type: ignore[arg-type]
    _spec.loader.exec_module(_const)  # type: ignore[union-attr]
    CHECK_PATH = _const.CHECK_PATH
    CONTRACT_VERSION = _const.CONTRACT_VERSION
    CONVERSE_PATH = _const.CONVERSE_PATH
    FALLBACK_SPEECH = _const.FALLBACK_SPEECH
    MAX_REPLY_BYTES = _const.MAX_REPLY_BYTES
    MIN_HA_VERSION = _const.MIN_HA_VERSION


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
