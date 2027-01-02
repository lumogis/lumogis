# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Signal monitoring subsystem.

Coordinates feed_monitor, page_monitor, calendar_monitor, system_monitor, and digest.
Call start_all() from main.py lifespan and stop_all() on shutdown.
"""

import logging

_log = logging.getLogger(__name__)


def start_all() -> None:
    """Start all signal monitors and the digest scheduler."""
    from signals.calendar_monitor import start as start_calendar
    from signals.digest import start as start_digest
    from signals.feed_monitor import start as start_feeds
    from signals.page_monitor import start as start_pages
    from signals.privacy_weekly import start as start_privacy_weekly
    from signals.reminder_sweep import start as start_reminder_sweep
    from signals.system_monitor import start as start_system
    from signals.triage_reminders import start as start_triage_reminders

    start_feeds()
    start_pages()
    start_calendar()
    start_system()
    start_digest()
    start_triage_reminders()
    start_privacy_weekly()
    start_reminder_sweep()
    _log.info("Signal monitors started")


def stop_all() -> None:
    """Stop all signal monitors and the digest scheduler."""
    from signals.calendar_monitor import stop as stop_calendar
    from signals.digest import stop as stop_digest
    from signals.feed_monitor import stop as stop_feeds
    from signals.page_monitor import stop as stop_pages
    from signals.privacy_weekly import stop as stop_privacy_weekly
    from signals.reminder_sweep import stop as stop_reminder_sweep
    from signals.system_monitor import stop as stop_system
    from signals.triage_reminders import stop as stop_triage_reminders

    stop_feeds()
    stop_pages()
    stop_calendar()
    stop_system()
    stop_digest()
    stop_triage_reminders()
    stop_privacy_weekly()
    stop_reminder_sweep()
    _log.info("Signal monitors stopped")
