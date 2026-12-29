# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""What a speaker switched, for every member's Activity page (LUM-1214).

One ``audit_log`` row per command that sent anything or tried to. It never holds the sentence,
who was recognised or who approved.
"""

from __future__ import annotations

import json
import logging
import unicodedata
from collections.abc import Mapping
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from actions.audit import write_audit
from models.actions import AuditEntry
from services.audit_taxonomy import SPEAKER_DEVICE_SWITCHED
from services.house import ha_write
from services.house.off_limits import CallSpec
from services.speaker import SPEAKER_USER_ID
from services.speaker import settings as speaker_settings

_log = logging.getLogger(__name__)

_MAX_TEXT = 80
Result = Literal["done", "failed", "unsure", "left_out"]


@dataclass(frozen=True)
class Device:
    id: str
    name: str
    result: Result
    change: str | None = None


def clean_text(text: str) -> str:
    """A friendly name or label as it may be shown: one line, no control characters, capped."""
    one_line = " ".join(text.split())
    # Cf covers the direction overrides that make a name read as something else.
    kept = "".join(c for c in one_line if unicodedata.category(c) not in ("Cc", "Cf", "Cs"))
    return kept[:_MAX_TEXT].strip()


def record_ran(
    *,
    action: str,
    satellite_id: str | None,
    area_id: str | None,
    calls: Sequence[CallSpec],
    done: Sequence[str],
    failed: Sequence[str],
    unsure: Sequence[str],
    left_out: Sequence[str],
    names: Mapping[str, str],
    approved: bool,
) -> None:
    """The row for one command or approval, from what was posted. Never raises."""
    try:
        results: dict[str, Result] = {i: "done" for i in done}
        results.update({i: "failed" for i in failed})
        results.update({i: "unsure" for i in unsure})
        results.update({i: "left_out" for i in left_out})
        change = {i: ha_write.change_for(c) for c in calls for i in c.entity_ids}
        record(
            action=action,
            speaker=speaker_settings.speaker_label(satellite_id, area_id),
            devices=[
                Device(i, names.get(i) or i, result, change.get(i)) for i, result in results.items()
            ],
            approved=approved,
        )
    except Exception as exc:  # noqa: BLE001 - the command has already happened
        _log.warning("speaker activity not recorded: %s", type(exc).__name__)


def record(*, action: str, speaker: str, devices: Sequence[Device], approved: bool) -> None:
    """Write the Activity row. Never raises: the command has already happened."""
    try:
        # Nothing was sent when every device was left alone.
        if all(d.result == "left_out" for d in devices):
            return
        rows = [
            {
                "id": d.id,
                "name": clean_text(d.name) or d.id,
                "result": d.result,
                "change": clean_text(d.change) if d.change else None,
            }
            for d in devices
        ]
        write_audit(
            AuditEntry(
                user_id=SPEAKER_USER_ID,
                action_name=SPEAKER_DEVICE_SWITCHED,
                connector="homeassistant",
                mode="DO",
                input_summary=json.dumps({"action": action, "speaker": clean_text(speaker)}),
                result_summary=json.dumps({"devices": rows, "approved": approved}),
            )
        )
    except Exception as exc:  # noqa: BLE001
        _log.warning("speaker activity not recorded: %s", type(exc).__name__)
