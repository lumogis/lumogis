# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Which Home Assistant entities say who is home (pure; no Home Assistant import).

The kinds below are the household owner's rule of 2026-12-22: people, trackers,
camera detections, and motion, occupancy and presence sensors, as built for
Frigate. Voxprint (whose voice, and the switch that learns a voice) and Bermuda
(whose phone is in which room) came with speakers that know who is asking. They
are a floor, not a guarantee. Other camera stacks and other presence-bearing
sensors are the household's call; widen this only with a recorded decision.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

PERSONAL_DOMAINS = frozenset({"person", "device_tracker"})
PERSONAL_BINARY_CLASSES = frozenset({"motion", "occupancy", "presence"})
PERSONAL_PLATFORMS = frozenset({"frigate", "voxprint", "bermuda"})

# How many entity ids the repair names; the rest is counted ("and 3 more").
MAX_LISTED = 20


@dataclass(frozen=True)
class EntityFacts:
    entity_id: str
    platform: str | None
    device_class: str | None
    name: str | None


def _domain(entity_id: str) -> str:
    return entity_id.partition(".")[0]


def is_personal(f: EntityFacts) -> bool:
    domain = _domain(f.entity_id)
    if domain in PERSONAL_DOMAINS:
        return True
    if f.platform in PERSONAL_PLATFORMS:
        return True
    return domain == "binary_sensor" and f.device_class in PERSONAL_BINARY_CLASSES


def listing(facts: Iterable[EntityFacts]) -> tuple[list[str], int]:
    """The sorted personal entity ids cut to ``MAX_LISTED``, and how many there are in all."""
    ids = sorted({f.entity_id for f in facts if is_personal(f)})
    return ids[:MAX_LISTED], len(ids)


def names_line(ids: list[str], total: int) -> str:
    line = ", ".join(ids)
    if total > len(ids):
        line += f" and {total - len(ids)} more"
    return line
