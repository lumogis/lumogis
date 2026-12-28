# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""A house with Voxprint and Bermuda as Home Assistant really shows them (LUM-1111).

Shapes from Voxprint 0.1.1 (``sensor.py``, ``switch.py``) and Bermuda (``sensor.py``): the entity
names are deliberately unlike the default ones, because Core pairs by unique id, and each receiver
has a ``..._range`` sensor of its own on the phone's device, as Bermuda makes them.
"""

from __future__ import annotations

from datetime import datetime
from datetime import timedelta
from datetime import timezone

from services.house.registry import IdentityEntry
from services.house.registry import IdentityRegistry
from tests._house_fakes import iso

SAT = "assist_satellite.kitchen"
VOICE = "sensor.kuechen_stimme"
T0 = datetime(2026, 12, 23, 8, 0, 0, tzinfo=timezone.utc)
ENROLLED_AT = T0 - timedelta(days=30)


def person(name: str) -> dict[str, str]:
    """The entity ids of one linked person."""
    n = name.lower()
    return {
        "name": name,
        "person": f"person.{n}",
        "phone": f"sensor.{n}_phone_area",
        "distance": f"sensor.{n}_phone_how_far",
        "voiceprint": f"sensor.{n}_voice_count",
        "switch": f"switch.{n}_learn",
    }


ANNA, BEN = person("Anna"), person("Ben")


def registry() -> IdentityRegistry:
    entries = [
        IdentityEntry(SAT, "esphome", "satreg1", "mac-assist", "dev-sat", None),
        IdentityEntry("assist_satellite.bedroom", "esphome", "satreg2", "mac2", "dev-sat2", None),
        IdentityEntry(VOICE, "voxprint", "r1", "vpentry-satreg1", "dev-sat", None),
    ]
    names = {"dev-sat": "Voice PE", "dev-sat2": "Voice PE 2"}
    for p in (ANNA, BEN):
        n = p["name"].lower()
        names[f"dev-vp-{n}"] = p["name"]
        names[f"dev-ph-{n}"] = f"{p['name']}'s phone"
        vp, ph = f"dev-vp-{n}", f"dev-ph-{n}"
        entries += [
            IdentityEntry(p["voiceprint"], "voxprint", f"a{n}", f"sub{n}-enrolled", vp, None),
            IdentityEntry(p["switch"], "voxprint", f"b{n}", f"sub{n}-enrollment", vp, None),
            IdentityEntry(p["phone"], "bermuda", f"c{n}", f"irk_{n}", ph, None),
            IdentityEntry(
                f"sensor.{n}_to_hall", "bermuda", f"d{n}", f"irk_{n}_aa:bb:cc_range", ph, None
            ),
            IdentityEntry(p["distance"], "bermuda", f"e{n}", f"irk_{n}_range", ph, None),
        ]
    return IdentityRegistry(tuple(entries), {"dev-sat": "kitchen", "dev-sat2": "bedroom"}, names)


class Room:
    """The kitchen while somebody talks. Change an attribute, then ``states()`` / ``claim()``."""

    def __init__(self) -> None:
        self.now = T0
        self.sat_state = "processing"
        self.speaker = ANNA
        self.scores = {"Anna": 0.78, "Ben": 0.41}
        self.speech_s = 2.6
        self.error = None
        self.areas = {"Anna": "kitchen", "Ben": "hall"}
        self.distance = {"Anna": "1.8", "Ben": "6.0"}
        self.unit = "m"
        self.count = {"Anna": "35", "Ben": "40"}
        self.enrolling = {"Anna": "off", "Ben": "off"}

    @property
    def heard_at(self) -> datetime:
        return self.now - timedelta(seconds=1)

    def next_utterance(self) -> None:
        self.now += timedelta(seconds=20)

    def states(self) -> list[dict]:
        def s(eid, value, **attrs):
            return {
                "entity_id": eid,
                "state": value,
                "attributes": attrs,
                "last_changed": iso(self.heard_at),
                "last_updated": iso(self.heard_at),
            }

        name = self.speaker["name"] if self.speaker else "unknown"
        out = [
            s(SAT, self.sat_state, friendly_name="Kitchen speaker"),
            s(
                VOICE,
                name,
                person=self.speaker["person"] if self.speaker else None,
                user_id="abc",
                score=self.scores.get(name),
                scores=self.scores,
                speech_s=self.speech_s,
                threshold=0.5,
                error=self.error,
                device_class="enum",
            ),
        ]
        for p in (ANNA, BEN):
            n = p["name"]
            out += [
                s(p["person"], "home", friendly_name=n),
                s(p["voiceprint"], self.count[n]),
                s(p["switch"], self.enrolling[n], friendly_name=f"{n} enrollment"),
                s(p["phone"], "Kitchen", area_id=self.areas[n]),
                s(p["distance"], self.distance[n], unit_of_measurement=self.unit),
            ]
        return out

    def claim(self, **changes) -> dict:
        claim = {
            "source": "voxprint",
            "voice_source_version": "0.1.1",
            "satellite_id": SAT,
            "speaker": "Anna",
            "ha_person": "person.anna",
            "score": 0.78,
            "observed_at": iso(self.heard_at),
            "listening_started_at": iso(self.heard_at - timedelta(seconds=4)),
            "presence_alive_at": iso(self.now),
            "voice_wait_ms": 120,
            "tts_disk_cache": False,
            "enrolment_last_on": {
                ANNA["voiceprint"]: iso(ENROLLED_AT),
                BEN["voiceprint"]: iso(ENROLLED_AT),
            },
        }
        claim.update(changes)
        return {k: v for k, v in claim.items() if v is not ...}
