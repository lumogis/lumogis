# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Test-connection verdicts: the only place their codes and wording are chosen.

The text is chosen by ``code``, never from an exception message: those carry hosts and
resolved addresses.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal
from typing import get_args

VerdictCode = Literal[
    "verified",
    "auth_failed",
    "unreachable",
    "invalid_config",
    "not_configured",
    "disabled",
    "certificate_unconfirmed",
    "certificate_changed",
    "tls_failed",
]
CODES: tuple[str, ...] = get_args(VerdictCode)

_DETAIL: dict[str, str] = {
    "verified": "Connected.",
    "auth_failed": "It refused the saved sign-in. Check the token, or the username and password.",
    "unreachable": "Couldn't reach it. Check the address, and that it is on this network.",
    "invalid_config": (
        "That address isn't allowed. A private address needs to be listed in "
        "LUMOGIS_OUTBOUND_PRIVATE_HOST_ALLOWLIST when private addresses are refused; "
        "link-local addresses are never allowed."
    ),
    "not_configured": "Not set up yet.",
    "disabled": "Turned off. Switch it on to test.",
    "certificate_unconfirmed": (
        "This server uses a certificate Lumogis doesn't know yet. Check the fingerprint "
        "below against the one on the server, then confirm it."
    ),
    "certificate_changed": (
        "The certificate has changed since you confirmed it. Confirm it again if you expected that."
    ),
    "tls_failed": (
        "The secure connection failed. Check the address and its certificate, "
        "which may have expired."
    ),
}


@dataclass(frozen=True)
class TestVerdict:
    __test__ = False  # not a pytest class

    ok: bool | None
    code: str
    detail: str
    admin_token: bool = False
    fingerprint_sha256: str | None = None
    version: str | None = None
    time_zone: str | None = None
    known_cameras: list[str] | None = None
    known_cameras_source: str | None = None


def verdict(code: str, **extra) -> TestVerdict:
    assert code in CODES, code
    ok: bool | None = (
        True if code == "verified" else (None if code in ("not_configured", "disabled") else False)
    )
    return TestVerdict(ok=ok, code=code, detail=_DETAIL[code], **extra)
