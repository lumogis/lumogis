# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""lumogis-cleaner adapter for the text cleaner port (LUM-1124).

The only code that talks HTTP to the cleaner. The text and the names travel in the body, never in
a URL, and are never logged. Proxy settings and redirects are ignored: both could carry them out.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Sequence

import httpx
from ports.text_cleaner import CleanerCode
from ports.text_cleaner import CleanerHealth
from ports.text_cleaner import CleanItem
from ports.text_cleaner import TextCleanerError

_log = logging.getLogger(__name__)

# The service waits up to 15 s for its turn and works for up to 55 s.
_TIMEOUT = httpx.Timeout(75.0, connect=2.0)
_HEALTH_TIMEOUT = httpx.Timeout(2.0)
_HEALTH_CACHE_SEC = 30.0
_NOT_READY_CACHE_SEC = 3.0
_MAX_BODY_BYTES = 4 * 1024 * 1024
# The service's own limits, checked here first so that nothing is cut short on the way.
MAX_TEXT_CHARS = 20_000
MAX_NAMES = 5_000
MAX_NAME_CHARS = 100

ITEM_TYPES = frozenset(
    {
        "PERSON",
        "ADDRESS",
        "PLACE",
        "ORGANISATION",
        "BIRTH_DATE",
        "PHONE",
        "EMAIL",
        "URL",
        "USERNAME",
        "MONEY",
        "BANK_ACCOUNT",
        "CARD",
        "ID_NUMBER",
        "NUMBER",
        "PLATE",
        "HOUSEHOLD",
        "OTHER",
    }
)
_REFUSALS: dict[object, CleanerCode] = {
    "busy": "busy",
    "timeout": "timeout",
    "too_long": "too_long",
    "loading": "unreachable",
    "detector_failed": "unreachable",
}


def _known(names: Sequence[str]) -> list[str]:
    kept = [n for n in names if n.strip()]
    if len(kept) > MAX_NAMES or any(len(n) > MAX_NAME_CHARS for n in kept):
        raise TextCleanerError("too_long")
    return kept


def _parse(body: bytes, length: int) -> tuple[CleanItem, ...]:
    """The items, or ``bad_response`` for anything that isn't exactly as agreed."""
    try:
        raw = json.loads(body)["items"]
        if type(raw) is not list:  # {} and "" would read as "nothing found"
            raise TypeError
        items = tuple(CleanItem(i["start"], i["end"], i["type"], i["unsure"]) for i in raw)
    except (ValueError, KeyError, TypeError, RecursionError):
        raise TextCleanerError("bad_response") from None
    at = 0
    for item in items:
        if type(item.start) is not int or type(item.end) is not int:
            raise TextCleanerError("bad_response")
        if not at <= item.start < item.end <= length:
            raise TextCleanerError("bad_response")
        if not isinstance(item.type, str) or item.type not in ITEM_TYPES:
            raise TextCleanerError("bad_response")
        if type(item.unsure) is not bool:
            raise TextCleanerError("bad_response")
        at = item.end
    return items


class LumogisCleaner:
    """``TextCleaner`` over the lumogis-cleaner service."""

    def __init__(self, base_url: str, *, client: httpx.Client | None = None) -> None:
        self._base = base_url.rstrip("/")
        self._client = client or httpx.Client(follow_redirects=False, trust_env=False)
        self._health_lock = threading.Lock()
        self._health_until = 0.0
        self._health: CleanerHealth = "down"

    def find(
        self,
        text: str,
        *,
        names: Sequence[str] = (),
        terms: Sequence[str] = (),
        language: str = "auto",
    ) -> tuple[CleanItem, ...]:
        try:
            return self._find(text, names, terms, language)
        except TextCleanerError as exc:
            level = logging.WARNING if exc.code == "bad_response" else logging.INFO
            _log.log(level, "text cleaner: %s", exc.code)
            raise

    def _find(
        self, text: str, names: Sequence[str], terms: Sequence[str], language: str
    ) -> tuple[CleanItem, ...]:
        if not text:
            return ()
        if len(text) > MAX_TEXT_CHARS:
            raise TextCleanerError("too_long")
        asked = {
            "text": text,
            "language": language,
            "names": _known(names),
            "terms": _known(terms),
        }
        try:
            content = json.dumps(asked, ensure_ascii=False).encode()
        except UnicodeEncodeError:  # half of an emoji
            raise TextCleanerError("bad_response") from None
        try:
            with self._client.stream(
                "POST",
                f"{self._base}/v1/detect",
                content=content,
                headers={"Content-Type": "application/json"},
                timeout=_TIMEOUT,
                follow_redirects=False,
            ) as response:
                body = self._read_capped(response)
        except httpx.TimeoutException:
            raise TextCleanerError("timeout") from None
        except httpx.HTTPError:
            raise TextCleanerError("unreachable") from None
        if response.status_code != 200:
            raise TextCleanerError(self._refusal(body))
        return _parse(body, len(text))

    @staticmethod
    def _read_capped(response: httpx.Response) -> bytes:
        body = bytearray()
        for chunk in response.iter_bytes():
            body += chunk
            if len(body) > _MAX_BODY_BYTES:
                raise TextCleanerError("bad_response")
        return bytes(body)

    @staticmethod
    def _refusal(body: bytes) -> CleanerCode:
        try:
            return _REFUSALS[json.loads(body)["code"]]
        except (ValueError, KeyError, TypeError, RecursionError):
            return "bad_response"

    def health(self) -> CleanerHealth:
        with self._health_lock:
            if time.monotonic() < self._health_until:
                return self._health
        health = self._ask_health()
        with self._health_lock:
            self._health = health
            self._health_until = time.monotonic() + (
                _HEALTH_CACHE_SEC if health == "ok" else _NOT_READY_CACHE_SEC
            )
        return health

    def _ask_health(self) -> CleanerHealth:
        try:
            reply = self._client.get(f"{self._base}/health", timeout=_HEALTH_TIMEOUT)
            status = reply.json()["status"]
        except Exception:  # noqa: BLE001 - liveness never raises
            return "down"
        if reply.status_code == 200 and status == "ok":
            return "ok"
        return "loading" if status == "loading" else "down"
