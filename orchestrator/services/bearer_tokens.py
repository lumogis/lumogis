# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The shared parts of Lumogis's prefixed bearer tokens (LUM-907).

``lmcp_`` (MCP), ``linv_`` (invites), ``prst_`` (password reset) and ``lspk_`` (Home
Assistant speakers) are all made the same way: a short tag, then the base32 of CSPRNG bytes. Only
a SHA-256 of the token is stored, and the first characters of the body are a lookup prefix so a
check finds one row and compares one hash. Each module keeps its own tag, table and rules; this
module owns the three small things they used to copy.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets

LOOKUP_LEN = 16


def generate(tag: str, *, body_bytes: int = 28, lookup_len: int = LOOKUP_LEN) -> tuple[str, str]:
    """A fresh token: ``(plaintext, lookup_prefix)``.

    ``plaintext`` is ``tag`` + the lower-case base32 body (no padding); ``lookup_prefix`` is the
    first ``lookup_len`` characters of that body."""
    body = base64.b32encode(secrets.token_bytes(body_bytes)).decode("ascii").rstrip("=").lower()
    return tag + body, body[:lookup_len]


def hash_token(plaintext: str) -> str:
    """SHA-256 hex of the token, the only form that is stored.

    Our own tokens are ASCII; what someone presents may not be, and must read as a wrong
    token, not as an error. For ASCII the two encodings give the same bytes."""
    return hashlib.sha256(plaintext.encode("utf-8")).hexdigest()


def matches(presented_hash: str, stored_hash: str) -> bool:
    """Constant-time comparison of two token hashes."""
    return hmac.compare_digest(presented_hash, stored_hash)
