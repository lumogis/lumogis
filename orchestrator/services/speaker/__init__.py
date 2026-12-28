# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Home Assistant speakers (LUM-907): a household principal that owns no personal data.

A speaker turn runs as ``SPEAKER_USER_ID``. It is not a row in ``users``, so it cannot sign in,
cannot be listed, invited, shared with or sent a weekly line, by construction. Nothing is written
under its personal scope (the speaker route saves no chat, memory or summary); the only rows it
owns are its Ask/Do setting, the permission log and an audit row.

A speaker turn sees no household knowledge (LUM-1120): nobody at a speaker is identified, so it
reads the house, operates ordinary devices and answers general questions, and anything from
Lumogis's knowledge gets ``SAY_ASK_IN_LUMOGIS``.
"""

from __future__ import annotations

SPEAKER_USER_ID = "ha-speakers"
SURFACE = "ha_endpoint"
CONTRACT_VERSION = 1

# Limits that survive a restart or are process-wide; stated once so the guide and the tests agree.
ACTION_REQUEST_TTL_SEC = 120
CONVERSATION_TTL_SEC = 600
TURNS_PER_MINUTE = 30
ACTION_REQUESTS_PER_HOUR = 10
IN_FLIGHT_PER_TOKEN = 2
MAX_SPEAKERS = 50
MAX_ACTIVE_TOKENS = 5

# Said word for word when a speaker is asked for anything Lumogis knows (here, not in turn.py,
# because tools.py needs it and turn.py imports tools.py).
SAY_ASK_IN_LUMOGIS = "I can't tell who's asking, so please ask me that in Lumogis."
# The generic "could not do it" sentence (the fallback of requests.words_for_outcome).
SAY_NOT_DONE = "I couldn't do that just now."


def is_speaker(user_id: str | None) -> bool:
    return user_id == SPEAKER_USER_ID
