# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Copy SearXNG's settings file into its config volume (LUM-56).

Core is the only writer of the ``searxng-config`` volume; the SearXNG container mounts it
read-only. Called once from the lifespan. A changed file reaches a *running* SearXNG
through ``LUMOGIS_SEARXNG_SETTINGS_SHA`` in ``docker-compose.searxng.yml`` (the service
definition changes, so ``docker compose up -d`` recreates it), not through this writer.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

from services._atomic_file import atomic_write_text

_log = logging.getLogger(__name__)

DEFAULT_SRC = Path("/opt/lumogis/config/searxng/settings.yml")


def write_searxng_settings(
    src: Path = DEFAULT_SRC,
    dest_dir: Path | None = None,
) -> bool:
    """Write ``settings.yml`` into the config folder when it exists and the bytes differ.

    Returns whether a file was written. Never raises: any ``OSError`` logs one warning
    (path and errno, no content) and returns ``False``.
    """
    if dest_dir is None:
        dest_dir = Path(os.environ.get("SEARXNG_CONFIG_DIR", "/searxng-config"))
    try:
        if not dest_dir.is_dir():
            return False
        text = src.read_text(encoding="utf-8")
        dest = dest_dir / "settings.yml"
        try:
            if dest.read_text(encoding="utf-8") == text:
                return False
        except FileNotFoundError:
            pass
        atomic_write_text(dest, text, mode=0o644)
        _log.info("web search: wrote SearXNG settings")
        return True
    except OSError as exc:
        _log.warning(
            "web search: could not write SearXNG settings (%s, errno %s)", dest_dir, exc.errno
        )
        return False
