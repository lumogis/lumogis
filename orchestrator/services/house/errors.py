# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Exceptions of the house package. Their text is fixed: it never carries a URL or a token."""

from __future__ import annotations


class HouseNotConnected(Exception):
    """Home Assistant is not configured (``not_configured``) or switched off (``off``)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class HouseReadError(Exception):
    """A read failed. ``code`` is one of the fixed strings below; nothing else is carried.

    ``unreachable`` (network, timeout), ``auth`` (401/403), ``not_found`` (404),
    ``bad_response`` (not JSON, wrong shape, a redirect), ``too_large``, ``deadline``,
    ``tls`` (certificate or handshake), ``sign_in_refused``, ``rate_limited``,
    ``invalid_url``, ``credential_unavailable``, ``settings_unavailable`` (a stored list or
    the member list could not be read, so a check that needs it cannot be trusted).
    """

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class HouseBusy(Exception):
    """Two house reads (or one house write) are already running; this one waited and gave up
    (``house_busy``)."""


class HouseWriteError(Exception):
    """A call to Home Assistant failed. ``code`` is one of four fixed strings.

    ``auth`` (401/403), ``unreachable`` (network, a redirect or a 5xx), ``timeout``,
    ``rejected`` (400/404: the entity or the service is gone). Nothing else is carried.
    """

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code
