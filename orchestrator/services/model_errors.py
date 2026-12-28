# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Is a provider error "this model does not exist"?

The providers word it differently and use 404, 410, 400 or 403, so the status and the
text are read, the response ``body`` too: newer SDKs leave an error code, a list body or
a bare string out of ``str(exc)``. No SDK import: any ``status_code`` will do.
"""

from __future__ import annotations

import re

_TEXT_LIMIT = 2000
_GONE_IN_400 = re.compile(
    r"model_not_found|invalid_model|invalid model|"
    r"does not have access to (?:the )?model|"
    r"model.{0,120}?(?:does not exist|not found|no longer available|has been retired|"
    r"was retired|has been deprecated|was deprecated|decommissioned)",
    re.DOTALL,
)


def is_model_gone(exc: BaseException) -> bool:
    """True when ``exc`` says the model asked for is not offered. Never raises."""
    try:
        status = getattr(exc, "status_code", None)
        text = f"{exc} {getattr(exc, 'body', None) or ''}"[:_TEXT_LIMIT].lower()
        if status in (404, 410):
            # A wrong address answers "404 page not found", which names no model.
            return "model" in text
        if status in (400, 403):
            return _GONE_IN_400.search(text) is not None
        return False
    except Exception:  # noqa: BLE001 - a broken __str__ must not hide the real error
        return False
