# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Constants of the Lumogis component."""

DOMAIN = "lumogis"

CONF_URL = "url"
CONF_TOKEN = "token"
CONF_TIMEOUT = "timeout"

# The first Home Assistant release the component is written and tested for.
MIN_HA_VERSION = (2026, 12, 2)

# The request contract with Lumogis Core (`POST /api/v1/house/conversation`).
# Core's `GET /api/v1/house/speaker/check` answers the same number.
CONTRACT_VERSION = 1
CONVERSE_PATH = "/api/v1/house/conversation"
CHECK_PATH = "/api/v1/house/speaker/check"
# Lumogis's voice: one piece of an answer in, `audio/wav` out.
SPEAK_PATH = "/api/v1/house/speak"
# The automation a member saved, fetched once with the one-time number of the call.
AUTOMATION_PATH = "/api/v1/house/automation"
AUTOMATION_TIMEOUT_S = 5
MAX_AUTOMATION_BYTES = 64 * 1024
# A spoken piece bigger than this is not one (the longest is about 8 seconds of sound).
MAX_SPEAK_BYTES = 2 * 1024 * 1024
SPEAK_CONNECT_TIMEOUT_S = 2

# Every key the component may send. A pinned test compares this set with Core's
# request model, so the two cannot drift apart without a red test.
PAYLOAD_KEYS = frozenset(
    {
        "v",
        "text",
        "conversation_id",
        "language",
        "device_id",
        "satellite_id",
        "area_id",
        "timeout_s",
        "speaker_claim",
    }
)

DEFAULT_TIMEOUT_S = 25
MIN_TIMEOUT_S = 5
MAX_TIMEOUT_S = 120

# What the speaker says when Lumogis does not answer in time or answers badly.
FALLBACK_SPEECH = "Lumogis isn't answering right now."

# A reply bigger than this is not a reply (Core's speech is at most 600 characters).
MAX_REPLY_BYTES = 8192
# A speaker claim bigger than this is dropped, not truncated (Core caps it at 4 KB).
MAX_CLAIM_BYTES = 4096
# How long a turn may wait for the voice of its own utterance to be scored.
MAX_VOICE_WAIT_S = 1.5

# The Repairs issues of the exposure check (`exposure.py`, `repairs.py`).
ISSUE_PEOPLE = "assist_reads_people"
ISSUE_UNCHECKED = "assist_check_failed"
# The Assist agent whose Expose list is checked.
ASSISTANT = "conversation"
