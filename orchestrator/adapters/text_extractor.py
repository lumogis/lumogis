# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Plain text extractor for .txt and .md files."""

from services.text_safety import open_text

from config import extractor


@extractor(".txt", ".md")
def extract_text(path: str) -> str:
    with open_text(path) as f:
        return f.read()
