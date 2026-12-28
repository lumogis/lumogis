# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Model-management calls on a Speaches engine, shared by speech-to-text and text-to-speech.

``GET``/``POST /v1/models/{id}`` are the same for both directions, so one client holds them
(LUM-813: a second copy in the TTS adapter would drift). Raises the base
:class:`~ports.speech_to_text.SttUnreachable` / :class:`~ports.speech_to_text.SttModelUnknown`.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from urllib.parse import quote

import httpx
from ports.speech_to_text import SttModelUnknown
from ports.speech_to_text import SttUnreachable

# Speaches 0.8.3 answers an uninstalled model with this 404 body (``/v1/audio/transcriptions``
# and ``/v1/audio/speech`` alike, LUM-1042 Pass 0); an unknown route answers
# {"detail": "Not Found"}. Only the first means "model missing".
MODEL_NOT_INSTALLED_MARKER = "is not installed locally"


def body_head(resp: httpx.Response, limit: int = 200) -> str:
    """First characters of a response body, for logs and 404 matching. Never raises."""
    try:
        return resp.text[:limit]
    except Exception:
        return ""


class SpeachesModelClient:
    """Check and install models on one Speaches engine."""

    def __init__(
        self,
        *,
        base_url: str,
        headers_fn: Callable[[], dict[str, str]],
        ping_timeout: float,
        install_timeout: float,
    ) -> None:
        self._base = base_url.rstrip("/")
        self._headers_fn = headers_fn
        self._ping_timeout = float(ping_timeout)
        self._install_timeout = float(install_timeout)

    def _model_url(self, model: str) -> str:
        return f"{self._base}/v1/models/{quote(model, safe='/')}"

    @staticmethod
    def _client_opts() -> dict[str, Any]:
        return {"follow_redirects": False}

    def model_installed(self, model: str) -> bool:
        """``GET /v1/models/{id}``: 200 installed, 404 not installed (Speaches 0.8.3)."""
        try:
            with httpx.Client(**self._client_opts()) as client:
                r = client.get(
                    self._model_url(model),
                    timeout=httpx.Timeout(self._ping_timeout),
                    headers=self._headers_fn(),
                )
        # TimeoutException includes ReadTimeout: an engine too busy to answer a cheap GET
        # is "not answering", never a timed-out download (that is install_model's).
        except (httpx.ConnectError, httpx.TimeoutException, OSError) as exc:
            raise SttUnreachable("speech engine is not reachable") from exc
        if r.status_code == 200:
            return True
        if r.status_code == 404:
            return False
        raise ValueError(f"sidecar model check failed: HTTP {r.status_code}: {body_head(r)}")

    def install_model(self, model: str) -> None:
        """``POST /v1/models/{id}``: blocks until downloaded; 200/201 = present."""
        tout = httpx.Timeout(self._install_timeout, connect=self._ping_timeout)
        try:
            with httpx.Client(**self._client_opts()) as client:
                r = client.post(self._model_url(model), timeout=tout, headers=self._headers_fn())
        except (httpx.ConnectError, httpx.ConnectTimeout, OSError) as exc:
            raise SttUnreachable("speech engine is not reachable") from exc
        if r.status_code in (200, 201):
            return
        if r.status_code == 404:
            raise SttModelUnknown(f"the speech engine does not know the model {model!r}")
        raise ValueError(f"sidecar model install failed: HTTP {r.status_code}: {body_head(r)}")
