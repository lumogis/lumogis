# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""What other thresholds would have done with the logged speaker decisions (LUM-1111).

Reads the last 30 days of ``speaker_identity_log`` and counts, for the shipped thresholds and for
the ones given, how many entries would be recognised. Prints counts only: no member, no speaker,
no time. It changes nothing; a threshold changes in ``services/speaker/identity.py``, and one that
is loosened must restart every member's trial in its migration.

    docker compose exec orchestrator python -m scripts.speaker_identity_rescore --score 0.65

Only entries that got as far as the voice and phone checks are counted. The rest failed earlier
(no claim, old reading, changed voiceprint) and no threshold changes that.
"""

from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass

from services.speaker import identity

#: Reasons the thresholds decide. ``identified`` entries that were a recording test are left out.
JUDGED = frozenset(
    {"identified", "short_speech", "low_score", "close_second", "phone_elsewhere", "phone_too_far"}
)


@dataclass(frozen=True)
class Thresholds:
    score: float = identity.MIN_SCORE
    lead: float = identity.MIN_LEAD
    speech: float = identity.MIN_SPEECH_S
    distance: float = identity.MAX_PHONE_DISTANCE_M


def passes(row: dict, t: Thresholds) -> bool:
    score, speech, distance = row["score"], row["speech_seconds"], row["phone_distance_m"]
    if None in (score, speech, distance) or row["phone_area_match"] is not True:
        return False
    lead_ok = row["runner_up"] is None or round(score - row["runner_up"], 6) >= t.lead
    return score >= t.score and lead_ok and speech >= t.speech and 0 <= distance <= t.distance


def tally(rows: Iterable[dict], t: Thresholds) -> Counter[str]:
    """Recognised entries by the member's verdict: ``me``, ``not_me`` or ``unreviewed``."""
    judged = (r for r in rows if r["reason"] in JUDGED and not r["test_run"])
    return Counter(r["review"] or "unreviewed" for r in judged if passes(r, t))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    for name, value in vars(Thresholds()).items():
        parser.add_argument(f"--{name}", type=float, default=value)
    wanted = Thresholds(**vars(parser.parse_args()))

    import config

    rows = config.get_metadata_store().fetch_all(
        "SELECT reason, score, runner_up, speech_seconds, phone_area_match, phone_distance_m, "
        "test_run, review FROM speaker_identity_log WHERE created_at > now() - interval '30 days'"
    )
    for label, t in (("shipped", Thresholds()), ("asked for", wanted)):
        n = tally(rows, t)
        print(f"{label}: {t}")
        print(
            f"  it was them: {n['me']}, somebody else: {n['not_me']}, no verdict: {n['unreviewed']}"
        )


if __name__ == "__main__":
    main()
