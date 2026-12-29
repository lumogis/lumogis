# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``/api/v1`` aggregator for the Lumogis Web client façade.

Mounts only the **new** sub-routers introduced by the
``cross_device_lumogis_web`` plan. Shipped routers (``routes/auth.py``,
``routes/me.py``, ``routes/admin_users.py``, ``routes/admin.py``,
``routes/scope.py``, ``routes/connector_credentials.py``,
``routes/connector_permissions.py``, ``routes/mcp_tokens.py``) already
mount under ``/api/v1`` from :mod:`orchestrator.main` and are NOT
re-included here — doing so would double-register the same paths.

The aggregator does not own a prefix of its own — each sub-router pins
its full ``/api/v1/...`` prefix so they can be moved independently
later without renumbering the include.
"""

from __future__ import annotations

from fastapi import APIRouter

from .admin_knowledge_graph import router as admin_knowledge_graph_router
from .admin_text_cleaner import router as admin_text_cleaner_router
from .admin_update import router as admin_update_router
from .admin_web_search import router as admin_web_search_router
from .approvals import router as approvals_router
from .audit import router as audit_router
from .biography_conflicts import router as biography_conflicts_router
from .browser import router as browser_router
from .calendars import router as calendars_router
from .captures import router as captures_router
from .chat import router as chat_router
from .chat_attachments import router as chat_attachments_router
from .chat_cleaned import router as chat_cleaned_router
from .chat_followups import router as chat_followups_router
from .conversations import router as conversations_router
from .documents import router as documents_router
from .email_attachment_ingest import router as email_attachment_ingest_router
from .email_attachments import router as email_attachments_router
from .email_bounces import router as email_bounces_router
from .email_moves import router as email_moves_router
from .email_own_words import router as email_own_words_router
from .email_providers import router as email_providers_router
from .email_recipients import router as email_recipients_router
from .email_search import router as email_search_router
from .email_send import router as email_send_router
from .email_sending_addresses import router as email_sending_addresses_router
from .email_signature import router as email_signature_router
from .email_taxonomy import router as email_taxonomy_router
from .email_unsubscribe import router as email_unsubscribe_router
from .events import router as events_router
from .facts import router as facts_router
from .feature_flags import router as feature_flags_router
from .health import router as health_router
from .hidden_names import router as hidden_names_router
from .house_pictures import router as house_pictures_router
from .ingest import router as ingest_router
from .kg import router as kg_router
from .lists import router as lists_router
from .me_shell import router as me_shell_router
from .member_instructions import router as member_instructions_router
from .memory import router as memory_router
from .notification_preferences import admin_router as notification_prefs_admin_router
from .notification_preferences import me_router as notification_prefs_me_router
from .notifications import router as notifications_router
from .privacy_mode import router as privacy_mode_router
from .projects import router as projects_router
from .reminders import router as reminders_router
from .research import router as research_router
from .today import router as today_router
from .voice import router as voice_router

router = APIRouter(tags=["v1"])

router.include_router(chat_router)
router.include_router(chat_cleaned_router)
router.include_router(chat_followups_router)
router.include_router(chat_attachments_router)
router.include_router(conversations_router)
router.include_router(projects_router)
router.include_router(documents_router)
router.include_router(memory_router)
router.include_router(kg_router)
router.include_router(approvals_router)
router.include_router(biography_conflicts_router)
router.include_router(audit_router)
router.include_router(captures_router)
router.include_router(browser_router)
router.include_router(research_router)
router.include_router(email_providers_router)
router.include_router(email_send_router)
router.include_router(email_attachments_router)
router.include_router(email_attachment_ingest_router)
router.include_router(email_unsubscribe_router)
router.include_router(email_recipients_router)
router.include_router(email_sending_addresses_router)
router.include_router(email_bounces_router)
router.include_router(email_search_router)
router.include_router(email_signature_router)
router.include_router(email_taxonomy_router)
router.include_router(email_moves_router)
router.include_router(email_own_words_router)
router.include_router(notifications_router)
router.include_router(notification_prefs_me_router)
router.include_router(notification_prefs_admin_router)
router.include_router(privacy_mode_router)
router.include_router(reminders_router)
router.include_router(today_router)
router.include_router(member_instructions_router)
router.include_router(facts_router)  # LUM-1222
router.include_router(hidden_names_router)
router.include_router(me_shell_router)
router.include_router(calendars_router)
router.include_router(voice_router)
router.include_router(events_router)
router.include_router(feature_flags_router)
router.include_router(admin_knowledge_graph_router)
router.include_router(admin_web_search_router)
router.include_router(admin_text_cleaner_router)
router.include_router(admin_update_router)
router.include_router(health_router)
router.include_router(house_pictures_router)
router.include_router(ingest_router)
router.include_router(lists_router)

__all__ = ["router"]
