#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Fail before a shipped online model ends, or when nobody has looked for a while.

One row per online entry of ``config/models.yaml`` (a test compares the two). A row
fails from its ``review_by`` date, or 45 days before its ``ends_on`` date. CI runs this.

Usage::

    python3 scripts/check_online_models.py [--today YYYY-MM-DD]

``--today`` exists for tests only.
"""

from __future__ import annotations

import datetime
import sys
from dataclasses import dataclass

NOTICE_DAYS = 45


@dataclass(frozen=True)
class OnlineModel:
    alias: str
    model: str
    ends_on: datetime.date | None  # the provider's earliest end date, when it names one
    review_by: datetime.date
    source: str


_REVIEW = datetime.date(2027, 3, 25)

MODELS: tuple[OnlineModel, ...] = (
    OnlineModel(
        "claude",
        "claude-sonnet-5-6",
        datetime.date(2027, 12, 21),
        _REVIEW,
        "https://platform.claude.com/docs/en/about-claude/model-deprecations",
    ),
    OnlineModel(
        "chatgpt",
        "gpt-6-luna",
        None,
        _REVIEW,
        "https://developers.openai.com/api/docs/deprecations",
    ),
    OnlineModel("grok", "grok-4.7", None, _REVIEW, "https://docs.x.ai/docs/models"),
    OnlineModel(
        "perplexity",
        "sonar-pro",
        None,
        datetime.date(2027, 1, 31),  # Sonar chat support has ended; look again soon
        "https://docs.perplexity.ai",
    ),
    OnlineModel(
        "gemini",
        "gemini-3.8-flash",
        None,
        _REVIEW,
        "https://ai.google.dev/gemini-api/docs/deprecations",
    ),
    OnlineModel(
        "mistral",
        "mistral-large-latest",
        None,
        _REVIEW,
        "https://docs.mistral.ai/getting-started/models",
    ),
)


def failing_rows(rows: tuple[OnlineModel, ...], today: datetime.date) -> list[str]:
    """One message per row that needs a look on ``today``."""
    out: list[str] = []
    notice = datetime.timedelta(days=NOTICE_DAYS)
    for row in rows:
        if row.ends_on is not None and today >= row.ends_on - notice:
            reason = f"ends on {row.ends_on}"
        elif today >= row.review_by:
            reason = f"review was due on {row.review_by}"
        else:
            continue
        out.append(
            f"{row.alias} ({row.model}): {reason}. Source: {row.source} . "
            "Check the provider's page, then update config/models.yaml and this row."
        )
    return out


def main(argv: list[str]) -> int:
    today = datetime.date.today()
    if argv:
        if len(argv) != 2 or argv[0] != "--today":
            print("usage: check_online_models.py [--today YYYY-MM-DD]", file=sys.stderr)
            return 2
        today = datetime.date.fromisoformat(argv[1])
    failing = failing_rows(MODELS, today)
    for line in failing:
        print(line, file=sys.stderr)
    return 1 if failing else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
