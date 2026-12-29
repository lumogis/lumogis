# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""
Lumogis orchestrator – FastAPI app.

App creation, lifespan (health checks, collection init, shutdown),
and router includes. All endpoint logic lives in routes/.
"""

import importlib.util
import ipaddress
import logging
import os
import sys
from contextlib import asynccontextmanager

from dotenv import load_dotenv

load_dotenv()

# Structured logging bootstrap (chunk: structured_audit_logging). Must
# run BEFORE any other orchestrator import so that loggers acquired in
# downstream modules inherit the configured root handlers / level.
# Fail-fast: a bad LOG_FORMAT / LOG_LEVEL raises here and uvicorn
# refuses to start the app — see plan D11.
from logging_config import configure_logging  # noqa: E402

configure_logging()

import hooks
import mcp_server
from auth import auth_middleware
from correlation import correlation_middleware
from events import Event
from fastapi import FastAPI
from fastapi import HTTPException
from fastapi import Request
from fastapi.encoders import jsonable_encoder
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from plugins import load_plugins
from ports.metadata_store import PoolExhaustedError
from routes.actions import router as actions_router
from routes.admin import router as admin_router
from routes.admin_answer_ratings import router as admin_answer_ratings_router
from routes.admin_apps import router as admin_apps_router
from routes.admin_diagnostics import router as admin_diagnostics_router
from routes.admin_family_folder import router as admin_family_folder_router
from routes.admin_house import router as admin_house_router
from routes.admin_integrity import router as admin_integrity_router
from routes.admin_models import router as admin_models_router
from routes.admin_ollama import router as admin_ollama_router
from routes.admin_safety import router as admin_safety_router
from routes.admin_secure_address import public_router as secure_address_public_router
from routes.admin_secure_address import router as admin_secure_address_router
from routes.admin_sharing import router as admin_sharing_router
from routes.admin_system_mail import router as admin_system_mail_router
from routes.admin_users import imports_router as admin_user_imports_router
from routes.admin_users import router as admin_users_router
from routes.altcha import router as altcha_router
from routes.api_v1.house_automations import router as house_automations_router
from routes.api_v1.house_conversation import router as house_conversation_router
from routes.api_v1.online_activity import admin_router as online_activity_admin_router
from routes.api_v1.online_activity import me_router as online_activity_me_router
from routes.api_v1.speaker_identity import admin_router as speaker_identity_admin_router
from routes.api_v1.speaker_identity import router as speaker_identity_router
from routes.api_v1.speaker_requests import router as speaker_requests_router
from routes.auth import router as auth_router
from routes.capabilities import router as capabilities_router
from routes.chat import router as chat_router
from routes.connector_credentials import admin_router as connector_credentials_admin_router
from routes.connector_credentials import (
    household_admin_router as connector_credentials_household_admin_router,
)
from routes.connector_credentials import router as connector_credentials_router
from routes.connector_credentials import (
    system_admin_router as connector_credentials_system_admin_router,
)
from routes.data import router as data_router
from routes.events import register_hooks as register_sse_hooks
from routes.events import router as events_router
from routes.invites import router as invites_router
from routes.mcp_tokens import admin_router as mcp_tokens_admin_router
from routes.mcp_tokens import router as mcp_tokens_router
from routes.me import router as me_router
from routes.me_sessions import router as me_sessions_router
from routes.password_reset import router as password_reset_router
from routes.scope import router as scope_router
from routes.setup import router as setup_router
from routes.signals import router as signals_router
from routes.web import router as web_router
from services.family_folder import FamilyFolderError

import config

_log = logging.getLogger(__name__)

_FALSEY_ENV = ("false", "0", "no")

# LUM-762: gates the stale-claim SWEEPER. `action_proposals` is not a queue.
_PROPOSAL_SWEEPER_ENV = "ACTION_PROPOSALS_SWEEPER_ENABLED"


def _proposal_sweeper_enabled(env) -> bool:
    """Resolve the stale-claim sweeper flag. On unless set to a falsey value.

    A pure function so the default and the parsing are testable without a lifespan
    harness for APScheduler job registration.
    """
    return env.get(_PROPOSAL_SWEEPER_ENV, "true").lower() not in _FALSEY_ENV


# Qdrant collections created on startup.
# "signals" stores embedded content summaries for semantic dedup.
# Vector size 768 matches Nomic Embed. Changing later requires drop + re-index.
_COLLECTIONS = ["documents", "conversations", "entities", "signals", "memories"]


def _wire_graph_mode_handlers(graph_mode: str) -> str:
    """Wire Core to the graph layer per validated ``GRAPH_MODE``.

    Returns the **effective** mode Core runs after fail-soft degradation.
    ``service`` / ``inprocess`` may become ``disabled`` when the optional graph
    component's wiring or the in-process plugin package is absent (one WARNING per degraded path).

    Callers normally pass validated tokens from :func:`config.read_graph_mode_from_env`.
    A non-canonical literal defends depth-first by returning ``disabled`` with a WARNING.

    Extracted so tests can exercise branching without the full lifespan.
    """
    if graph_mode not in ("service", "inprocess", "disabled"):
        _log.warning(
            "Ignoring invalid graph wiring token — falling back to disabled",
            extra={
                "event": "graph_mode_fallback",
                "requested_mode": graph_mode,
                "effective_mode": "disabled",
                "reason": "invalid_graph_mode_env",
            },
        )
        return "disabled"

    effective_mode = graph_mode
    if graph_mode == "service":
        # The ``except ImportError`` is a leftover from when the graph modules could be
        # stripped; both always ship since ADR 239. Removing the fallback is a separate change.
        try:
            from services.graph_query_proxy import register_query_graph_proxy
            from services.graph_webhook_dispatcher import register_core_callbacks

            register_core_callbacks()
            register_query_graph_proxy()
            _log.info("Graph mode: service — KG webhooks + /context proxy enabled")
        except ImportError as exc:
            effective_mode = "disabled"
            _log.warning(
                "Graph service wiring unavailable — falling back to disabled",
                extra={
                    "event": "graph_mode_fallback",
                    "requested_mode": graph_mode,
                    "effective_mode": "disabled",
                    "reason": "service_import_error",
                    "exc_type": type(exc).__name__,
                },
            )
    elif graph_mode == "disabled":
        _log.info("Graph mode: disabled — no graph functionality")
    else:
        if importlib.util.find_spec("plugins.graph") is None:
            effective_mode = "disabled"
            _log.warning(
                "GRAPH_MODE=inprocess but plugins.graph package is absent "
                "— falling back to disabled",
                extra={
                    "event": "graph_mode_fallback",
                    "requested_mode": graph_mode,
                    "effective_mode": "disabled",
                    "reason": "inprocess_plugin_absent",
                },
            )
        else:
            _log.info("Graph mode: inprocess — graph plugin runs inside Core")
    return effective_mode


def _register_weekly_quality_job(scheduler, graph_mode: str) -> None:
    """Schedule the weekly check in Core, Sundays at DEDUP_CRON_HOUR_UTC (default 2).

    Not in ``service`` mode: there the lumogis-graph service runs it on its own
    schedule, and both would scan and write the same Postgres rows.
    """
    if not scheduler:  # tests run without one
        return
    if graph_mode == "service":
        _log.info(
            "Weekly KG quality maintenance NOT registered on Core "
            "(graph_mode=service — owned by lumogis-graph service)"
        )
        return
    try:
        from services.edge_quality import run_weekly_quality_job
    except ImportError as exc:
        _log.warning(
            "Weekly KG quality maintenance not scheduled — edge_quality unavailable",
            extra={
                "event": "weekly_quality_job_unavailable",
                "reason": "edge_quality_import_error",
                "exc_type": type(exc).__name__,
            },
        )
        return
    hour = config.get_dedup_cron_hour_utc()
    scheduler.add_job(
        run_weekly_quality_job,
        trigger="cron",
        day_of_week="sun",
        hour=hour,
        minute=0,
        id="weekly_quality_maintenance",
        name="Weekly KG quality maintenance",
        replace_existing=True,
        misfire_grace_time=60,
        coalesce=True,
        max_instances=1,
    )
    _log.info("Weekly quality maintenance job registered (Sunday %02d:00 UTC)", hour)


def _bind_host_is_loopback(host: str) -> bool:
    """Classify ``LUMOGIS_BIND_HOST`` for the exposure guard (LUM-473 Chunk A).

    Returns ``True`` only for the loopback interface (and the literal
    ``localhost``); **everything else** — private LAN IPs, link-local, public,
    or any unparseable/hostname value — is treated as **non-loopback** so the
    guard fails safe. This is deliberately stricter than
    ``config._stt_sidecar_host_allowed`` (which also permits private/link-local
    and single-label hostnames): a Core bound to a private LAN address is
    *exactly* the exposed case that must mandate auth.

    An empty/unset value maps to loopback because the native launcher defaults
    ``--host`` to ``127.0.0.1`` and only sets ``LUMOGIS_BIND_HOST`` explicitly.
    The Docker path never sets it, so the guard stays passive there even though
    the container binds ``0.0.0.0`` (host port-mapping, not the container bind,
    decides real exposure) — see the plan's Docker no-regression note.
    """
    h = host.strip()
    if not h or h.lower() == "localhost":
        return True
    try:
        addr = ipaddress.ip_address(h)
    except ValueError:
        # Hostname / unparseable → cannot prove loopback → fail safe (exposed).
        return False
    embedded = getattr(addr, "ipv4_mapped", None)
    if embedded is not None:
        addr = embedded
    return addr.is_loopback


def _run_post_bootstrap_default_user_remap() -> None:
    """Second-chance remap after ``bootstrap_if_empty`` on first auth-on boot.

    The docker-entrypoint / native launcher invoke ``db_default_user_remap.py``
    **before** uvicorn starts. On the single→multi flip (LUM-473 household
    sharing enable), that pass always races the empty ``users`` table: the
    bootstrap admin email is set but the row does not exist yet, so legacy
    ``user_id='default'`` rows are not remapped and the new admin's library
    appears empty until an unrelated restart.

    This pass is idempotent — when the pre-uvicorn remap already succeeded it
    is a no-op.
    """
    import db_default_user_remap

    db_default_user_remap.run_post_bootstrap_safely("post-bootstrap")


# Settings Core read only while sign-in was off (LUM-31), with where each lives now.
_RETIRED_SIGN_IN_OFF_SETTINGS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("MCP_AUTH_TOKEN",), "create a token for each AI tool in Settings"),
    (("EMAIL_IMAP_HOST", "EMAIL_IMAP_USERNAME"), "connect the mailbox in Settings"),
    (("CALENDAR_CALDAV_URL",), "connect the calendar in Settings"),
    (("NTFY_TOPIC", "NTFY_TOKEN"), "set ntfy up in Settings"),
    (("PAPERLESS_BASE_URL", "PAPERLESS_TOKEN"), "connect Paperless in Settings"),
)


def _warn_retired_sign_in_off() -> None:
    """Tell an install that ran without sign-in what changed (LUM-31).

    Logs names of settings only, never a value. Silent when the environment
    already asked for sign-in.
    """
    from auth import env_asks_for_sign_in
    from services.llm_connector_map import LLM_CONNECTOR_BY_ENV

    if env_asks_for_sign_in():
        return
    if os.environ.get("AUTH_ENABLED", "").strip():
        _log.warning(
            "AUTH_ENABLED in .env is ignored: Lumogis always asks for sign-in now. "
            "See docs/deployment/upgrading.md."
        )
    retired = _RETIRED_SIGN_IN_OFF_SETTINGS + (
        (tuple(sorted(LLM_CONNECTOR_BY_ENV)), "save the key in Settings"),
    )
    for names, instead in retired:
        present = [name for name in names if os.environ.get(name, "").strip()]
        if present:
            _log.warning(
                "%s in .env worked only without sign-in and is no longer used: %s.",
                ", ".join(present),
                instead,
            )


def _enforce_auth_consistency() -> None:
    """Refuse to boot when the env contradicts the users table.

    Lifespan ordering (per ADR ``family_lan_multi_user``):
      (a) migrations — applied by ``docker-entrypoint.sh`` BEFORE uvicorn.
      (b) DB ping — done by the lifespan above.
      (c) ``users.bootstrap_if_empty()`` — seed the bootstrap admin from env.
      (d) ``_enforce_auth_consistency()`` — this function. The gate MUST
          run after bootstrap so a fresh boot with bootstrap env set does
          not trigger the empty-table refusal.

    Refusal conditions, all raising ``RuntimeError`` (which crashes the FastAPI
    startup and exits the container):

    * ``users`` is empty — LUM-981: this is no longer a refusal by itself. With
      no bootstrap env, Core boots into the setup state and the first visitor
      creates the admin. It still refuses when the
      ``instance_setup`` table is missing (migration 085 did not apply), when
      setup was completed but no user remains, or when the bootstrap env is set
      but produced no user.

    Users without one enabled admin only log a WARNING that names the way back in
    (LUM-31). (The sign-in-off refusals below are reached by unit tests only.)

    It also refuses a missing or placeholder
    ``AUTH_SECRET`` or ``LUMOGIS_CREDENTIAL_KEY[S]``, and (LUM-885) a missing
    or placeholder refresh secret, or one equal to ``AUTH_SECRET``. The compose
    entrypoint generates each of these on first start, so the refusal is a
    backstop for a run that bypassed the entrypoint.
    """
    import hmac

    import services.users as users_svc
    from auth import auth_enabled
    from services._credential_internals import _PLACEHOLDER_KEYS

    # Exposure invariant (LUM-473 Chunk A): auth must NEVER be off on a
    # non-loopback bind. Checked BEFORE the test escape hatch below because it
    # is an independent security guard (not about the users table) and no
    # existing test sets LUMOGIS_BIND_HOST — so it stays passive (loopback
    # default) everywhere except a deliberately exposed Core. Dormant in Chunk A
    # (Core binds 127.0.0.1); live for Chunk B when a proxy fronts the LAN.
    bind_host = os.environ.get("LUMOGIS_BIND_HOST", "127.0.0.1")
    if not _bind_host_is_loopback(bind_host) and not auth_enabled():
        raise RuntimeError(
            "LUMOGIS_BIND_HOST=%r is a non-loopback interface but "
            "AUTH_ENABLED=false — refusing to boot. Exposing Core beyond "
            "loopback without authentication would let anyone on the network "
            "read every user's data. Either bind to 127.0.0.1 (loopback) or "
            "set AUTH_ENABLED=true (the first visitor then creates the admin; "
            "the entrypoint generates AUTH_SECRET and LUMOGIS_CREDENTIAL_KEY). "
            "See LUM-473." % bind_host
        )

    # Test-only escape hatch — NEVER set in production, NEVER read from
    # any other module. Allows tests that exercise AUTH_ENABLED=true
    # (e.g. asserting a route returns 401) to boot without seeding a
    # real users-table row through the mocked metadata store. The
    # leading underscore + `_TEST_` segment + `_DO_NOT_SET_IN_PRODUCTION`
    # suffix flag the variable as private to the test harness; it lives
    # only in `orchestrator/tests/conftest.py` (autouse fixture).
    _test_skip = (
        os.environ.get("_LUMOGIS_TEST_SKIP_AUTH_CONSISTENCY_DO_NOT_SET_IN_PRODUCTION", "")
        .strip()
        .lower()
    )
    if _test_skip == "true":
        return

    n = users_svc.count_users()
    enabled = auth_enabled()
    if not enabled and n > 1:
        raise RuntimeError(
            "AUTH_ENABLED=false but users table has %d rows — refusing to boot. "
            "Either set AUTH_ENABLED=true (family-LAN mode) or reduce the table "
            "to a single user (single-user dev). See "
            ".cursor/plans/family_lan_multi_user.plan.md §2 D5." % n
        )
    from services.instance_setup import BootState

    from services import instance_setup

    # Evaluated in every case, so the module state is set (NOT_APPLICABLE for
    # sign-in off or users present). After the test hatch above: tests that set
    # the hatch never reach the database here.
    state = instance_setup.evaluate_boot_state()
    if enabled and n == 0:
        if state is BootState.BLOCKED_NO_MIGRATION:
            raise RuntimeError(
                "The instance_setup table is missing: "
                "database migration 085 did not apply. Check the migration lines "
                "above, fix the cause, and restart."
            )
        if state is BootState.BLOCKED_SETUP_DONE_NO_USERS:
            raise RuntimeError(
                "Setup was completed on this install, but no user account "
                "remains. Set LUMOGIS_BOOTSTRAP_ADMIN_EMAIL and "
                "LUMOGIS_BOOTSTRAP_ADMIN_PASSWORD in .env to create a new admin, "
                "then restart."
            )
        if state is not BootState.OPEN:
            raise RuntimeError(
                "The users table is empty and no bootstrap admin "
                "was created. Set LUMOGIS_BOOTSTRAP_ADMIN_EMAIL and "
                "LUMOGIS_BOOTSTRAP_ADMIN_PASSWORD (>=12 chars) in .env and restart."
            )
        # OPEN: continue to the secret checks; the first visitor creates the admin.

    if enabled and n > 0 and users_svc.count_admins() == 0:
        _log.warning(
            "No enabled admin account is left, so nobody can manage this Lumogis. "
            "Run: docker compose exec orchestrator python -m scripts.reset_password "
            "--email <address> --make-admin, then restart."
        )

    if enabled:
        # AUTH_SECRET hardening (post-/verify-plan follow-up): the orchestrator
        # cannot mint or verify access JWTs without a real signing secret, so
        # refuse to boot rather than fail at first login. Empty, all-whitespace,
        # the example placeholder, or the legacy `__GENERATE_ME__` sentinel
        # (which never landed in the entrypoint's auto-rotation loop) all count
        # as "not set". See .cursor/plans/family_lan_multi_user.plan.md
        # Implementation Log → "Recommended next steps" #1.
        secret = os.environ.get("AUTH_SECRET", "").strip()
        if secret in _PLACEHOLDER_KEYS:
            raise RuntimeError(
                "AUTH_SECRET is unset or a placeholder — "
                "refusing to boot. The entrypoint generates AUTH_SECRET on first "
                "start and saves it in .env, so this means it could not (a "
                "read-only .env, or Core was started without the entrypoint). "
                "Add AUTH_SECRET=<openssl rand -hex 32> to .env yourself, then "
                "restart."
            )

        # Refresh-secret hardening (LUM-885, security audit #2 AUTH-002): the
        # refresh secret must be a real value and must differ from AUTH_SECRET.
        # Equal secrets let a refresh JWT verify as an access token on any
        # verifier that does not check ``typ``. The check sits here (inside
        # ``if enabled:``, after the AUTH_SECRET block) so it follows the test
        # escape hatch exactly like AUTH_SECRET. The messages name the variable
        # the value came from and never contain either secret value.
        from auth import _refresh_secret

        refresh = _refresh_secret()
        if refresh in _PLACEHOLDER_KEYS:
            if os.environ.get("LUMOGIS_JWT_REFRESH_SECRET", "").strip():
                source = "LUMOGIS_JWT_REFRESH_SECRET is a placeholder"
            elif os.environ.get("JWT_REFRESH_SECRET", "").strip():
                source = "JWT_REFRESH_SECRET is a placeholder"
            else:
                source = "neither LUMOGIS_JWT_REFRESH_SECRET nor JWT_REFRESH_SECRET is set"
            raise RuntimeError(
                "The refresh secret is unusable (%s) — "
                "refusing to boot. Set a real refresh secret that differs from "
                "AUTH_SECRET, for example `openssl rand -hex 32`, as "
                "JWT_REFRESH_SECRET (or LUMOGIS_JWT_REFRESH_SECRET) in .env, then "
                "restart. The compose entrypoint fills JWT_REFRESH_SECRET "
                "automatically when it is missing, empty or the placeholder, but "
                "never overrides a non-empty LUMOGIS_JWT_REFRESH_SECRET." % source
            )
        if hmac.compare_digest(refresh.encode("utf-8"), secret.encode("utf-8")):
            raise RuntimeError(
                "The refresh secret equals AUTH_SECRET — "
                "refusing to boot. A refresh token must not verify as an access "
                "token. Set a distinct JWT_REFRESH_SECRET (or "
                "LUMOGIS_JWT_REFRESH_SECRET), for example `openssl rand -hex 32`, "
                "and restart. Existing sessions sign in again once."
            )

        # LUMOGIS_CREDENTIAL_KEY[S] hardening (per_user_connector_credentials
        # plan §Modified files → main.py): the per-user connector credential
        # service `services.connector_credentials._load_keys()` raises
        # `RuntimeError` when no usable Fernet key is configured, but that
        # error only surfaces on the first PUT/GET — a fresh boot would
        # otherwise come up "healthy" and silently 503 every credential
        # operation. Refuse to boot instead so misconfiguration is visible
        # at deploy time. Mirrors the AUTH_SECRET block above and the
        # `docker-entrypoint.sh` hardening block byte-for-byte.
        #
        # Honoured order matches `_load_keys()`:
        #   `LUMOGIS_CREDENTIAL_KEYS` (CSV, newest first) overrides
        #   `LUMOGIS_CREDENTIAL_KEY` (single key) when set; entrypoint uses
        #   `${LUMOGIS_CREDENTIAL_KEYS:-${LUMOGIS_CREDENTIAL_KEY:-}}`.
        # We do NOT validate Fernet-key shape here — that is `_load_keys()`'s
        # job at request time. We only catch the unset / placeholder case.
        # The entrypoint generates this key on first start (LUM-981) and never
        # replaces one that is set; losing it makes every encrypted credential
        # row in `user_connector_credentials` unreadable.
        cred_keys = (
            os.environ.get("LUMOGIS_CREDENTIAL_KEYS", "").strip()
            or os.environ.get("LUMOGIS_CREDENTIAL_KEY", "").strip()
        )
        if cred_keys in _PLACEHOLDER_KEYS:
            raise RuntimeError(
                "LUMOGIS_CREDENTIAL_KEY[S] is unset or a "
                "placeholder — refusing to boot. The entrypoint generates "
                "LUMOGIS_CREDENTIAL_KEY on first start and saves it in .env, so "
                "this means it could not (a read-only .env, or Core was started "
                "without the entrypoint). Add LUMOGIS_CREDENTIAL_KEY=<a Fernet key> "
                '(`python3 -c "from cryptography.fernet import Fernet; '
                'print(Fernet.generate_key().decode())"`) to .env yourself, then '
                "restart. Never replace a key that already protects saved "
                "passwords."
            )


def _enforce_credential_key_match() -> None:
    """Warn (never refuse) when saved credentials were sealed with another key.

    A re-copied ``.env`` brings a freshly generated ``LUMOGIS_CREDENTIAL_KEY``
    that cannot open credentials stored under the old one (LUM-981). Losing
    saved passwords is a bounded loss (each can be entered again), and refusing
    to boot would be a total outage, so this only logs. Counts only; no key
    material is ever logged.

    A store failure propagates; :func:`_run_credential_key_check` (what the
    lifespan calls) logs it, so it cannot stop the boot.
    """
    from services._credential_internals import CredentialUnavailable
    from services._credential_internals import _key_fingerprint
    from services._credential_internals import _load_keys

    from services import connector_credentials as ccs
    from services import credential_tiers as tiers

    in_use: dict[int, int] = {}
    for counts in (
        ccs.count_rows_by_key_version(),
        tiers.household_count_rows_by_key_version(),
        tiers.system_count_rows_by_key_version(),
    ):
        for version, n in counts.items():
            in_use[version] = in_use.get(version, 0) + n
    if not in_use:
        return

    try:
        loaded = {_key_fingerprint(k) for k in _load_keys()}
    except CredentialUnavailable:
        loaded = set()

    total = sum(in_use.values())
    if not (set(in_use) & loaded):
        _log.warning(
            "Saved passwords and logins (%d rows) were encrypted with a different "
            "LUMOGIS_CREDENTIAL_KEY than the one in .env, so Lumogis cannot read "
            "them. If you have your old .env, set "
            "LUMOGIS_CREDENTIAL_KEYS=<the key now in .env>,<the old key> (new key "
            "first) and restart, so passwords saved since are kept too. Otherwise "
            "enter those passwords again in Lumogis.",
            total,
        )
        return
    unreadable = {v: n for v, n in in_use.items() if v not in loaded}
    if unreadable:
        _log.warning(
            "Some saved credentials were encrypted with a key that is not loaded "
            "(rows by key version: %s; loaded versions: %s). Those rows cannot be "
            "read until their key is added to LUMOGIS_CREDENTIAL_KEYS or the "
            "passwords are entered again.",
            dict(sorted(unreadable.items())),
            sorted(loaded),
        )


def _run_credential_key_check() -> None:
    """Run :func:`_enforce_credential_key_match`; a failure is logged, never raised.

    A warning-only check must not be able to stop the boot (LUM-981).
    """
    try:
        _enforce_credential_key_match()
    except Exception:
        _log.exception("credential key check failed")


def _requested_worker_count(argv=None, environ=None):
    """Return ``(count, source)`` for an explicitly requested worker count.

    ``None`` when nothing asked for one. Mirrors uvicorn's own precedence
    (``uvicorn/config.py``): an explicit ``--workers`` wins, and
    ``WEB_CONCURRENCY`` is consulted only when the flag is absent. A value
    that is not an integer is ignored here — uvicorn raises on it first, and
    guessing at operator intent from a malformed number is worse than letting
    the launcher's own error speak.

    ``sys.argv`` is readable from a spawned uvicorn worker too
    (``multiprocessing.spawn`` carries it into the child), so this sees the
    flag whichever process runs it.
    """
    argv = list(sys.argv if argv is None else argv)
    environ = os.environ if environ is None else environ

    for i, arg in enumerate(argv):
        raw = None
        if arg.startswith("--workers="):
            raw = arg.split("=", 1)[1]
        elif arg == "--workers" and i + 1 < len(argv):
            raw = argv[i + 1]
        if raw is not None:
            try:
                return int(raw.strip()), "--workers"
            except ValueError:
                return None

    env_raw = environ.get("WEB_CONCURRENCY", "").strip()
    if env_raw:
        try:
            return int(env_raw), "WEB_CONCURRENCY"
        except ValueError:
            return None
    return None


def _enforce_single_worker(argv=None, environ=None):
    """Refuse to boot when more than one worker process was asked for (LUM-832).

    Lumogis holds five pieces of correctness-bearing state **in process**:
    rate-limit buckets, the ``tv`` token-version cache, the ``sid`` revocation
    LRU (LUM-29 / LUM-243), the batch queue (LUM-407) and the
    connector-permission cache (LUM-34) — plus a Postgres pool sized per
    process (LUM-816). A second worker gives each its own copy, so a 30/min
    limit becomes 30xN and a revoked session stays valid on the workers that
    did not serve the revocation.

    None of that crashes. It is silent incorrectness, which is why this is a
    refusal and not the warning it replaced: an operator who sets
    ``WEB_CONCURRENCY=4`` to make things faster gets a stack that appears to
    work and has quietly stopped enforcing rate limits and session revocation.
    A log line at boot does not reach them. Same posture as migration ``074``
    — a partial schema is worse than a refusal, and the refusal names the
    remedy rather than emitting a bare error.

    Making any of the five multi-worker-safe is explicitly out of scope; this
    says the mode is unsupported, it does not schedule supporting it.

    Raising here refuses cleanly rather than crash-looping: uvicorn's
    ``Multiprocess.keep_subprocess_alive`` special-cases ``STARTUP_FAILURE``
    and stops the *parent* instead of respawning the worker (verified against
    uvicorn 0.52), so the operator gets one refusal and an exited stack.
    """
    requested = _requested_worker_count(argv=argv, environ=environ)
    if requested is None:
        return
    count, source = requested
    if count <= 1:
        return
    remedy = (
        "drop the `--workers` flag from the uvicorn command (or pass `--workers 1`)"
        if source == "--workers"
        else "unset WEB_CONCURRENCY in .env (or set it to 1)"
    )
    raise RuntimeError(
        f"STARTUP FAILED: {source}={count} — Lumogis does not support more than "
        "one orchestrator worker process, and refuses to boot rather than run "
        "incorrectly. Rate limiting, session revocation, the token-version "
        "cache, the batch queue and the connector-permission cache are all "
        "held IN PROCESS: with N workers a 30/min rate limit becomes 30xN, and "
        "a revoked session keeps working on every worker that did not serve "
        "the revocation. The Postgres pool is per process too, so N workers "
        "open N x LUMOGIS_PG_POOL_MAX connections. None of this fails loudly, "
        f"which is why it is refused here. Remedy: {remedy}, then restart — "
        "one worker is the shipped and only supported mode. To serve more "
        "load, run a bigger box or put a cache in front; do not add workers. "
        "See LUM-832, LUM-816, LUM-407."
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    # LUM-832 — refuse a multi-worker boot before anything opens a connection.
    # First in the lifespan on purpose: there is no point sizing a pool or
    # pinging backends for a process that must not come up.
    _enforce_single_worker()

    _log.info("Startup: pinging backends...")

    # Qdrant and Postgres are hard requirements — crash if unavailable.
    for name, getter in [
        ("vector_store", config.get_vector_store),
        ("metadata_store", config.get_metadata_store),
    ]:
        backend = getter()
        if not backend.ping():
            raise RuntimeError(
                f"STARTUP FAILED: {name} ({type(backend).__name__}) is unreachable. "
                f"Check the service and connection settings in .env."
            )
        _log.info("  %s (%s): OK", name, type(backend).__name__)

    # LUM-571: process-wide egress ceiling (opt-in, default off). After store
    # health checks so the allowlist is built from a live config and the rest of
    # startup runs under the ceiling. Fails closed (refuses boot) if enabled but
    # `tethered` is unavailable.
    from services.egress_guard import activate_ceiling

    activate_ceiling()

    # Auth bootstrap + consistency gate. Migrations have already been
    # applied by docker-entrypoint.sh before uvicorn started, so the
    # `users` table exists. Order is intentional: bootstrap creates the
    # admin from env (idempotent — no-op if any user exists), then the
    # gate refuses to boot when env contradicts the live table.
    # Before the bootstrap admin: with one, a new home would look like an existing one.
    try:
        from services import standard_model

        standard_model.load_or_decide()
    except Exception:
        _log.exception("Loading the standard model failed")
    try:
        from services.users import bootstrap_if_empty

        bootstrap_if_empty()
    except Exception:
        _log.exception("Bootstrap admin creation hit an unexpected error")
    _run_post_bootstrap_default_user_remap()
    _enforce_auth_consistency()
    _warn_retired_sign_in_off()
    _run_credential_key_check()
    # LUM-970: refuse to boot when a data folder that held data is no longer
    # mounted. Before the embedder, plugins, ensure_stop_entities_file, the
    # watchers and the scheduler, so nothing writes into a folder before it is
    # checked. Called through the module attribute so the conftest stub applies.
    from services import data_folders as _data_folders

    _data_folders.enforce_data_folders()
    # LUM-918: ACCESS_TOKEN_TTL_SECONDS is clamped to an hour; say so at boot
    # when the operator asked for more.
    from auth import warn_if_access_token_ttl_clamped

    warn_if_access_token_ttl_clamped()
    # Plan llm_provider_keys_per_user_migration Pass 2.6, generalised to every
    # background model task by LUM-877: refuse to boot if a task that runs
    # without a user has no keyless model candidate under AUTH_ENABLED=true (no
    # per-user key resolution is possible for non-user-scoped sources). Also
    # warns about retired env vars and a bad ``tasks:`` block. The shipped
    # defaults + auth-off both pass silently.
    config._check_background_model_defaults()

    # Embedder is a soft requirement — start in degraded mode if model unavailable.
    # A host app may start Core before Ollama is warm; a retry job flips ready later.
    from services.embedding_readiness import try_activate_embedding

    app.state.embedding_ready = False
    if not try_activate_embedding(app.state):
        _log.warning(
            "Embedding model not ready at startup (Ollama unreachable or %s not pulled). "
            "Search and ingest will be unavailable until the model is ready. "
            "Core downloads the model in the background (the first page shows progress); "
            "check that the Ollama service is running if it does not arrive.",
            os.environ.get("EMBEDDING_MODEL", "nomic-embed-text"),
        )
    _embedding_ready = app.state.embedding_ready

    try:
        reranker = config.get_reranker()
    except Exception as exc:
        _log.warning("Reranker failed to load (%s) — search will proceed without reranking", exc)
        config._instances["reranker"] = None
        reranker = None

    if reranker is not None and _embedding_ready:
        try:
            reranker.warmup()
        except Exception as exc:
            _log.warning(
                "Reranker warmup failed (%s) — search will proceed without reranking",
                exc,
            )
            config._instances["reranker"] = None
    elif reranker is not None:
        _log.info("Reranker warmup skipped — embedding not ready")
    else:
        _log.info("Reranker disabled (RERANKER_BACKEND=none)")

    from permissions import seed_defaults

    seed_defaults()

    # LUM-48: a research run lives in memory, so an answer that still waits for one has lost it.
    from services import conversations
    from services import research_runs

    conversations.end_left_over(research_runs.STARTED, research_runs.RESTARTED)

    try:
        config.warmup_injection_sanitiser()
    except RuntimeError:
        _log.exception("Injection sanitiser warmup failed — refusing startup")
        raise

    plugin_routers = load_plugins()
    for plugin_router in plugin_routers:
        app.include_router(plugin_router)

    import platform

    from services.ingest import schedule_inbox_poll
    from services.ingest import start_watcher

    _log.info(
        "Inbox pipeline platform: %s",
        " ".join(platform.uname()),
    )
    # LUM-922: the admin's stop-entities list lives in the workspace now. Copy the
    # old in-image list there once; an existing file is never overwritten.
    config.ensure_stop_entities_file()

    inbox_mode = config.get_inbox_mode()
    inbox_owner = config.get_inbox_owner_user_id()
    if inbox_mode != "off" and inbox_owner:
        config.ensure_inbox_directory()
    if inbox_mode == "event":
        start_watcher()

    from services.ingest import enqueue_initial_ingest_scan
    from services.ingest import start_ingest_path_watchers

    start_ingest_path_watchers()
    # A first-run wizard sets LUMOGIS_DEFER_LIBRARY_INDEX — bulk scan is triggered only
    # from POST /bundled/start-library-index after models are ready. Otherwise
    # defer until the embedder is live (warm Docker) or the readiness retry.
    if _library_index_deferred():
        from services.index_bootstrap import prior_library_index_exists

        if _library_resync_on_start() and _embedding_ready and prior_library_index_exists():
            enqueue_initial_ingest_scan()
            _log.info("Library index resync enqueued on cold start (prior index present)")
        else:
            _log.info("Library index scan deferred — a first-run wizard will trigger it")
    elif _embedding_ready:
        enqueue_initial_ingest_scan()
    else:
        _log.info("Initial library scan deferred until the embedding model is ready")

    # LUM-1009: hold the model-dependent batch kinds from before the batch tick can run
    # until the start-up model download has been checked (see ollama_model_install.prime).
    from services import ollama_model_install

    ollama_model_install.prime()

    # APScheduler: start scheduler then load signal sources.
    scheduler = config.get_scheduler()
    scheduler.start()
    _log.info("APScheduler started")

    # LUM-970: the Data check. A Core restart during a run leaves it 'running';
    # mark it interrupted, then register the nightly job (04:30, after the 03:00 backup).
    try:
        from services.integrity import store as integrity_store

        integrity_store.recover_interrupted_runs()
    except Exception:  # noqa: BLE001 - fail-soft: the table may not exist yet
        _log.exception("integrity: could not recover interrupted runs")
    if config.get_integrity_check_enabled():
        from services import integrity as integrity_pkg

        i_min, i_hour, i_day, i_month, i_dow = config.get_integrity_check_cron()
        integrity_job = dict(
            id="integrity_check",
            name="Data check (LUM-970)",
            replace_existing=True,
            coalesce=True,
            max_instances=1,
            misfire_grace_time=3600,
        )
        try:
            scheduler.add_job(
                integrity_pkg.run_scheduled,
                trigger="cron",
                minute=i_min,
                hour=i_hour,
                day=i_day,
                month=i_month,
                day_of_week=i_dow,
                **integrity_job,
            )
        except ValueError:
            # Five fields with a bad value ("30 x * * *") pass the getter's shape check;
            # an invalid schedule must not refuse the boot (VERIFY-PLAN, LUM-970).
            _log.warning(
                "LUMOGIS_INTEGRITY_CHECK_CRON is not a valid cron expression; using %r",
                config.INTEGRITY_CHECK_DEFAULT_CRON,
            )
            d_min, d_hour, d_day, d_month, d_dow = config.INTEGRITY_CHECK_DEFAULT_CRON.split()
            scheduler.add_job(
                integrity_pkg.run_scheduled,
                trigger="cron",
                minute=d_min,
                hour=d_hour,
                day=d_day,
                month=d_month,
                day_of_week=d_dow,
                **integrity_job,
            )

    # LUM-981: while the first admin is still to be created, repeat the
    # claim-now reminder in the logs (once now, then every 5 minutes).
    from services import instance_setup

    if instance_setup.is_open():
        instance_setup.log_claim_banner()
        scheduler.add_job(
            instance_setup.remind_if_open,
            trigger="interval",
            minutes=5,
            id=instance_setup.REMINDER_JOB_ID,
            name="First admin reminder",
            replace_existing=True,
        )

    if inbox_mode in ("event", "poll"):
        schedule_inbox_poll()

    from signals import start_all as start_signal_monitors

    start_signal_monitors()

    # LUM-331 — secure address at home: upkeep every 10 min (address, certificate,
    # router check, owed Worker delete). Off-and-idle installs pay one file read.
    from services.home_dns import service as home_dns_service

    scheduler.add_job(
        home_dns_service.refresh_job,
        trigger="interval",
        minutes=10,
        id=home_dns_service.SLOW_JOB_ID,
        name="Secure address upkeep",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )
    try:
        home_dns_service.on_startup()
    except Exception:
        _log.exception("secure address: start-up resume failed")

    # LUM-907 — Home Assistant speakers: delete idle voice-conversation copies and move
    # finished or old approval requests along, every minute, whether or not anyone
    # speaks (a purge that ran only on traffic would keep last night's words until the next turn).
    from services.speaker import store as speaker_store

    scheduler.add_job(
        speaker_store.purge_tick,
        trigger="interval",
        seconds=60,
        id="speaker_purge",
        name="Speaker purge",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )

    # LUM-1111 — speaker identification: the log keeps 30 days.
    from services.speaker import identity_log as speaker_identity_log

    scheduler.add_job(
        speaker_identity_log.prune,
        trigger="interval",
        hours=1,
        id="speaker_identity_prune",
        name="Speaker identification log prune",
        replace_existing=True,
        max_instances=1,
        coalesce=True,
    )

    # LUM-56 — web search: copy SearXNG's settings into its config volume. Fail-soft.
    from services import web_search_setup

    web_search_setup.write_searxng_settings()

    from services.egress_deny_tail import start as start_egress_deny_tail

    start_egress_deny_tail()

    # LUM-928: on an install that ran without sign-in, move LLM keys from plaintext
    # app_settings into the encrypted system tier. Before sync_librechat("Core start") so the first
    # LibreChat config already sees them. Fail-open.
    from services.llm_key_migration import move_legacy_llm_keys

    move_legacy_llm_keys()

    # Register SSE hook callbacks and notification dispatcher.
    from services.notifications.migrate_webpush_prefs import reset_notify_on_signals_for_consent
    from services.notifications.migrate_webpush_prefs import run_if_needed

    run_if_needed()
    # LUM-648: one-time fresh-consent reset now that notify_on_signals is a live gate.
    reset_notify_on_signals_for_consent()

    from services.notifications.dispatcher import register_hook_listeners

    register_hook_listeners()

    register_sse_hooks()

    from services.routines import register_all as register_routines

    register_routines()

    # LUM-625 Layer 2: when IMAP egress containment is enabled, keep the Squid
    # email-IMAP allow file in sync with configured mailboxes (regen on credential
    # change). Since LUM-758 the proxy APPLIES the file itself — its entrypoint
    # watches the allow directory — so this no longer waits on an operator.
    # Best-effort — never blocks startup.
    #
    # Note this is gated on the Layer-1 flag alone, which says nothing about
    # whether a proxy is deployed; email_egress_acl._should_notify carries the
    # extra condition so a flag-on/no-proxy install never notifies about an
    # egress surface nothing is enforcing.
    from services.egress_guard import imap_egress_enabled

    if imap_egress_enabled():
        try:
            from services.email_egress_acl import register as register_imap_egress_acl

            register_imap_egress_acl()
        except Exception:  # noqa: BLE001 - audit-layer wiring must not break startup
            _log.exception("email-IMAP egress allow-file listener registration failed")

    # LUM-980: warn when an install from the release files runs an image newer than
    # its docker-compose.yml. Read-only and advisory.
    try:
        from services.compose_freshness import startup_result as compose_freshness

        compose_freshness()
    except Exception:  # noqa: BLE001 - advisory check must not break startup
        _log.exception("compose freshness check failed")

    # LUM-1088: a run that finished while no admin had the page open is still audited.
    try:
        from services import app_update

        app_update.audit_finished_run()
    except Exception:  # noqa: BLE001 - audit catch-up must not break startup
        _log.warning("in-app update: audit catch-up failed", exc_info=True)

    # LUM-728 — notice the reverse ordering: paperless connected AFTER a mailbox
    # already has filing rules, which the rule-creation gate can never catch.
    try:
        from services.paperless_overlap import register as register_paperless_overlap

        register_paperless_overlap()
    except Exception:  # noqa: BLE001 - advisory wiring must not break startup
        _log.exception("paperless overlap listener registration failed")

    # LUM-794: act-tier action handlers register UNCONDITIONALLY. Module import runs
    # the module-level register_action() calls (LUM-623) — there is no scheduler or
    # queue dependency in them, and no auto-discovery.
    #
    # These two imports used to sit inside `if scheduler and _batch_queue_enabled:`
    # below, so two unrelated features shared one flag: `BATCH_QUEUE_ENABLED=false`,
    # or any scheduler-less startup, left the action registry EMPTY and every
    # legitimately approved proposal failed with `Unknown action`. Harmless-looking
    # until LUM-762 made failure terminal — those rows used to return to `approved`
    # and survive the misconfiguration; now they die on the first attempt, and until
    # LUM-793 ships a `dead` row appears on no surface at all. A configuration
    # mistake should not silently destroy a household member's approved email.
    from actions.handlers import imap_writeback as _imap_writeback_registered  # noqa: F401
    from actions.handlers import smtp_send as _smtp_send_registered  # noqa: F401

    _batch_queue_enabled = os.environ.get("BATCH_QUEUE_ENABLED", "true").lower() not in (
        "false",
        "0",
        "no",
    )
    if scheduler and _batch_queue_enabled:
        from uuid import uuid4

        from services.batch_queue import BATCH_QUEUE_MAX_ATTEMPTS
        from services.batch_queue import BATCH_QUEUE_STUCK_AFTER_SECONDS
        from services.batch_queue import BATCH_QUEUE_STUCK_SWEEPER_SECONDS
        from services.batch_queue import BATCH_QUEUE_TICK_DRAIN_LIMIT
        from services.batch_queue import BATCH_QUEUE_TICK_SECONDS
        from services.batch_queue import _run_one_tick
        from services.batch_queue import reset_stuck

        from services import batch_handlers as _batch_handlers_registered  # noqa: F401

        _worker_id = f"orch-{os.getpid()}-{uuid4().hex[:8]}"

        def _batch_tick() -> None:
            try:
                for _ in range(BATCH_QUEUE_TICK_DRAIN_LIMIT):
                    if not _run_one_tick(_worker_id):
                        break
            except Exception:
                _log.exception("batch_queue_tick failed")

        def _batch_stuck_sweep() -> None:
            try:
                reset_stuck(
                    stuck_after_seconds=BATCH_QUEUE_STUCK_AFTER_SECONDS,
                    max_attempts=BATCH_QUEUE_MAX_ATTEMPTS,
                )
            except Exception:
                _log.exception("batch_queue_stuck_sweeper failed")

        # Startup crash-recovery. Any job still marked 'running' at boot was orphaned by the
        # previous container: its worker process is gone (e.g. POST /settings/restart
        # force-recreates this orchestrator mid-ingest). Reclaim immediately (stuck_after=0)
        # instead of waiting up to BATCH_QUEUE_STUCK_AFTER_SECONDS (default 1800s) for the
        # periodic sweeper — otherwise the per-user concurrency cap leaves the queue
        # head-of-line blocked and post-restart folder re-ingestion stalls for ~30 minutes.
        try:
            _reclaimed = reset_stuck(
                # safe: Lumogis runs a single orchestrator instance — no concurrent
                # workers that could hold a legitimate 'running' lock across this boot.
                stuck_after_seconds=0,
                max_attempts=BATCH_QUEUE_MAX_ATTEMPTS,
            )
            if _reclaimed:
                _log.info(
                    "batch_queue: reclaimed %d orphaned 'running' job(s) at startup",
                    _reclaimed,
                )
        except Exception:
            _log.exception("batch_queue startup reclaim failed")

        scheduler.add_job(
            _batch_tick,
            trigger="interval",
            seconds=BATCH_QUEUE_TICK_SECONDS,
            id="batch_queue_tick",
            name="Batch queue worker tick",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )
        scheduler.add_job(
            _batch_stuck_sweep,
            trigger="interval",
            seconds=BATCH_QUEUE_STUCK_SWEEPER_SECONDS,
            id="batch_queue_stuck_sweeper",
            name="Batch queue stuck-job sweeper",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )
        # LUM-994 — summarise saved chats after 30 quiet minutes. Registered with the
        # batch queue on purpose: with BATCH_QUEUE_ENABLED=false no worker drains
        # ``chat_summary`` jobs and the sweep would only pile up pending rows.
        from services.conversations import CHAT_SUMMARY_SWEEP_SECONDS
        from services.conversations import sweep_quiet_chats

        def _chat_summary_sweep() -> None:
            try:
                queued = sweep_quiet_chats()
                if queued:
                    _log.info("chat_summary_sweep: queued %d chat summaries", queued)
            except Exception:
                _log.exception("chat_summary_sweep failed")

        scheduler.add_job(
            _chat_summary_sweep,
            trigger="interval",
            seconds=CHAT_SUMMARY_SWEEP_SECONDS,
            id="chat_summary_sweep",
            name="Saved chat summary sweep",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )
        _log.info("Batch queue APScheduler jobs registered")

    # LUM-65: drain the system-mail outbox. This job is why the public
    # password-reset request can answer in constant time — the SMTP submission
    # happens here, off the request path, so neither the enumeration timing
    # guarantee nor the shared AnyIO threadpool depends on how healthy the
    # operator's relay is today.
    def _system_mail_drain() -> None:
        from services import system_mail as _system_mail

        try:
            _system_mail.drain_outbox()
        except Exception:
            _log.exception("system_mail: outbox drain tick failed")

    def _system_mail_purge() -> None:
        from services import system_mail as _system_mail

        try:
            _system_mail.purge_expired()
        except Exception:
            _log.exception("system_mail: outbox purge failed")

    # `if scheduler:` for the same reason as the blocks above — tests run
    # without an APScheduler. Without the guard the `except` below would
    # swallow an AttributeError on None and leave the drain silently
    # unregistered behind a traceback that looks like a real failure.
    if scheduler:
        from services import system_mail as _system_mail_cfg

        scheduler.add_job(
            _system_mail_drain,
            trigger="interval",
            seconds=_system_mail_cfg.drain_interval_seconds(),
            id="system_mail_outbox_drain",
            name="System mail outbox drain",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )
        scheduler.add_job(
            _system_mail_purge,
            trigger="interval",
            seconds=3600,
            id="system_mail_outbox_purge",
            name="System mail outbox expiry purge",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )
        _log.info("System mail outbox APScheduler jobs registered")

    _proposals_q_en = _proposal_sweeper_enabled(os.environ)
    if scheduler and _proposals_q_en:
        from services.proposal_queue import ACTION_PROPOSALS_CLAIM_STUCK_AFTER_SECONDS
        from services.proposal_queue import ACTION_PROPOSALS_CLAIM_SWEEPER_SECONDS
        from services.proposal_queue import reset_stuck_claims

        def _proposal_stuck_sweep() -> None:
            try:
                reset_stuck_claims(
                    stuck_after_seconds=ACTION_PROPOSALS_CLAIM_STUCK_AFTER_SECONDS,
                )
            except Exception:
                _log.exception("proposal_queue_stuck_sweeper failed")

        scheduler.add_job(
            _proposal_stuck_sweep,
            trigger="interval",
            seconds=ACTION_PROPOSALS_CLAIM_SWEEPER_SECONDS,
            id="proposal_queue_stuck_sweeper",
            name="Action proposals stuck-claim sweeper",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )
        _log.info("Action proposals queue APScheduler stuck sweeper registered")

    # LUM-966: a member's delete clears the entry's Qdrant points through a
    # Core-side listener in EVERY graph mode (the graph arm has its own listener),
    # and a sweep retries whatever is still uncleared.
    from services import entity_deletions

    hooks.register(Event.ENTITY_DELETED, entity_deletions.on_entity_deleted_points)

    if scheduler:

        def _entity_deletion_sweep() -> None:
            try:
                entity_deletions.sweep_entity_deletions()
            except Exception:
                _log.exception("entity_deletion_sweep failed")

        scheduler.add_job(
            _entity_deletion_sweep,
            trigger="interval",
            seconds=entity_deletions.SWEEP_INTERVAL_SECONDS,
            id="entity_deletion_sweep",
            name="Entity delete reconciliation sweeper",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )

    if scheduler:
        # LUM-977: finish chat recall for notes saved while it was unavailable.
        from services import capture_recall

        def _capture_recall_sweep() -> None:
            try:
                capture_recall.sweep_recall_catch_up()
            except Exception:
                _log.exception("capture_recall_sweep failed")

        scheduler.add_job(
            _capture_recall_sweep,
            trigger="interval",
            seconds=capture_recall.RECALL_SWEEP_INTERVAL_SECONDS,
            id="capture_recall_sweep",
            name="Note chat-recall catch-up sweeper",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )

    if scheduler:
        from services.memory_purge import PURGE_SWEEPER_INTERVAL_SECONDS
        from services.memory_purge import sweep_partial_purges

        def _purge_partial_sweep() -> None:
            try:
                sweep_partial_purges()
            except Exception:
                _log.exception("purge_partial_sweep failed")

        scheduler.add_job(
            _purge_partial_sweep,
            trigger="interval",
            seconds=PURGE_SWEEPER_INTERVAL_SECONDS,
            id="purge_partial_sweep",
            name="Partial conversation purge reconciliation sweeper",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )
        _log.info(
            "Purge reconciliation sweeper registered (interval=%ds)", PURGE_SWEEPER_INTERVAL_SECONDS
        )

        from services.document_purge import sweep_document_purges

        def _document_purge_sweep() -> None:
            try:
                sweep_document_purges()
            except Exception:
                _log.exception("document_purge_sweep failed")

        scheduler.add_job(
            _document_purge_sweep,
            trigger="interval",
            seconds=PURGE_SWEEPER_INTERVAL_SECONDS,
            id="document_purge_sweep",
            name="Partial document purge sweeper",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )

    if scheduler:
        # LUM-188: finish deleting an account in a store that was down at the time, and
        # catch what a job already running at the deletion wrote afterwards.
        from services.user_erasure import SWEEP_INTERVAL_SECONDS as ERASURE_SWEEP_SECONDS
        from services.user_erasure import sweep_erasures

        def _member_erasure_sweep() -> None:
            try:
                sweep_erasures()
            except Exception:
                _log.exception("member_erasure_sweep failed")

        scheduler.add_job(
            _member_erasure_sweep,
            trigger="interval",
            seconds=ERASURE_SWEEP_SECONDS,
            id="member_erasure_sweep",
            name="Account deletion sweep",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )

    # LUM-1017: files attached in a chat. A read that was running when the process stopped
    # lost its reader (one process, LUM-832), so those rows are marked interrupted once at
    # start-up; the sweep deletes attachments that were never sent after 24 h.
    try:
        from services import chat_attachments as _chat_attachments

        _chat_attachments.mark_interrupted_on_startup()
    except Exception:
        _log.exception("chat_attachments startup recovery failed")

    if scheduler:
        from services import chat_attachments as _chat_attachments

        def _chat_attachment_sweep() -> None:
            try:
                _chat_attachments.sweep_chat_attachments()
            except Exception:
                _log.exception("chat_attachment_sweep failed")

        scheduler.add_job(
            _chat_attachment_sweep,
            trigger="interval",
            seconds=15 * 60,
            id="chat_attachment_sweep",
            name="Chat attachment sweep",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )

    if scheduler:
        # LUM-695: reclaim staged email attachments. Keyed on PROPOSAL STATE,
        # not wall clock — a live proposal's attachments are never swept however
        # old, because proposals themselves never expire. Idempotent and bounded
        # per tick, so a missed run costs nothing but a later reclaim.
        from services.email_attachment_staging import SWEEP_INTERVAL_SECONDS
        from services.email_attachment_staging import sweep as sweep_staged_attachments

        def _email_attachment_staging_sweep() -> None:
            try:
                sweep_staged_attachments()
            except Exception:
                _log.exception("email_attachment_staging_sweep failed")

        scheduler.add_job(
            _email_attachment_staging_sweep,
            trigger="interval",
            seconds=SWEEP_INTERVAL_SECONDS,
            id="email_attachment_staging_sweep",
            name="Email attachment staging sweeper",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )
        _log.info(
            "Email attachment staging sweeper registered (interval=%ds)",
            SWEEP_INTERVAL_SECONDS,
        )

        # LUM-702 — auto-file opted-in mailboxes' attachments into the document
        # library. Off for every mailbox until someone opts in, so registering the
        # job costs one no-op query per tick on an installation that never uses it.
        from services.email_attachment_ingest import INGEST_TICK_INTERVAL_SECONDS
        from services.email_attachment_ingest import ingest_tick as _attachment_ingest_tick

        def _email_attachment_ingest_sweep() -> None:
            # One unhandled exception at the top of a tick would kill the job for
            # the process's lifetime, so the tick body is wrapped like every
            # sibling job in this file.
            try:
                _attachment_ingest_tick()
            except Exception:
                _log.exception("email_attachment_ingest_sweep failed")

        scheduler.add_job(
            _email_attachment_ingest_sweep,
            trigger="interval",
            seconds=INGEST_TICK_INTERVAL_SECONDS,
            id="email_attachment_ingest_sweep",
            name="Email attachment document ingest",
            replace_existing=True,
            # Without max_instances=1 a slow mailbox lets tick N+1 start while N
            # is still fetching, and two sweeps racing uq_..._part turn a bounded
            # job into duplicate-key errors.
            max_instances=1,
            coalesce=True,
        )
        _log.info(
            "Email attachment document ingest registered (interval=%ds)",
            INGEST_TICK_INTERVAL_SECONDS,
        )

    _graph_mode = _wire_graph_mode_handlers(config.read_graph_mode_from_env())
    config.set_effective_graph_mode_for_process(_graph_mode)

    # Speech engines: STT‑1 speech-to-text, then (LUM-1042) text-to-speech. Both live in the
    # one Speaches container. Never fatal, except a bad STT setting.
    _speech_engines_on = False
    try:
        if config.get_stt_backend() != "none":
            _speech_engines_on = True
            stt = config.get_speech_to_text()
            if stt is None:
                _log.warning("STT: backend reports non-none but adapter is None — check env")
            elif stt.ping():
                _log.info("STT ping OK (%s)", type(stt).__name__)
            else:
                _log.warning("STT ping failed (%s)", type(stt).__name__)
    except RuntimeError:
        raise
    except Exception as exc:
        _log.warning("STT startup ping skipped: %s", exc)

    # A bad TTS setting switches the home voice off (one ERROR naming the variable, never
    # its value) and Core boots: an optional voice must not take chat and Library down.
    try:
        if config.get_tts_backend() != "none":
            _speech_engines_on = True
            tts = config.get_text_to_speech()
            if tts is None:
                _log.warning("TTS: backend reports non-none but adapter is None — check env")
            elif tts.ping():
                _log.info("TTS ping OK (%s)", type(tts).__name__)
            else:
                _log.warning("TTS ping failed (%s)", type(tts).__name__)
    except RuntimeError as exc:
        config._tts_config_error_once(config.tts_config_error_env(exc))
    except Exception as exc:
        _log.warning("TTS startup ping skipped: %s", type(exc).__name__)

    # LUM-995 / LUM-1042: install the speech and voice models if the sidecar lacks them
    # (background, never blocks start-up, never fatal).
    if _speech_engines_on:
        try:
            from services import stt_model_readiness

            stt_model_readiness.start(scheduler)
        except Exception as exc:
            _log.warning("Speech model readiness start skipped: %s", type(exc).__name__)

    # LUM-1009: download the Ollama models in the background (search model first); the
    # entrypoint no longer pulls them. Never fatal: a failed start goes back to idle.
    try:
        ollama_model_install.start(scheduler, app.state)
    except Exception:
        _log.exception("ollama model install: start failed")
        ollama_model_install.abandon()

    # Capability service registry: discover out-of-process services declared
    # in CAPABILITY_SERVICE_URLS, then immediately probe each one's health
    # endpoint so the very first GET / after startup reflects real state
    # rather than the default healthy=False placeholders. Both steps are
    # warnings-only — Core must start cleanly even when zero services are
    # reachable or when every service is down.
    capability_registry = config.get_capability_registry()
    capability_urls = config.get_capability_service_urls()
    if capability_urls:
        try:
            await capability_registry.discover(capability_urls)
            _log.info(
                "Capability registry: %d service(s) registered, %d tool(s) available",
                len(capability_registry.all_services()),
                len(capability_registry.get_tools()),
            )
        except Exception as exc:
            _log.warning("Capability registry initial discovery failed: %s", exc)

        try:
            await capability_registry.check_all_health()
            healthy = sum(1 for s in capability_registry.all_services() if s.healthy)
            _log.info(
                "Capability registry: initial health probe complete (%d/%d healthy)",
                healthy,
                len(capability_registry.all_services()),
            )
        except Exception as exc:
            _log.warning("Capability registry initial health probe failed: %s", exc)
    else:
        _log.info("Capability registry: no CAPABILITY_SERVICE_URLS configured")

    # KG Quality Pass 3: weekly edge quality, constraint checks and duplicate search.
    _register_weekly_quality_job(scheduler, _graph_mode)

    # Capability registry refresh + health probe jobs run regardless of
    # graph mode — they discover and probe ALL out-of-process capability
    # services (lumogis-graph being just one of them). Both are gated on
    # `if scheduler:` only because tests may run without an APScheduler.
    if scheduler:
        # Capability registry refresh — picks up services that came online
        # after Core started, and refreshes manifests for already-registered
        # services. Job is a sync wrapper around discover_sync().
        def _refresh_capability_registry() -> None:
            capability_registry.discover_sync(config.get_capability_service_urls())

        scheduler.add_job(
            _refresh_capability_registry,
            trigger="interval",
            minutes=5,
            id="capability_registry_refresh",
            name="Capability registry refresh",
            replace_existing=True,
            misfire_grace_time=60,
            coalesce=True,
            max_instances=1,
        )
        _log.info("Capability registry refresh job registered (every 5 minutes)")

        # Capability service health probe — faster cadence than discovery
        # because health is cheap and operators want fresh status. Updates
        # `healthy` and `last_seen_healthy` on each RegisteredService in place.
        def _probe_capability_health() -> None:
            capability_registry.check_all_health_sync()

        scheduler.add_job(
            _probe_capability_health,
            trigger="interval",
            seconds=60,
            id="capability_health_check",
            name="Capability service health probes",
            replace_existing=True,
            misfire_grace_time=30,
            coalesce=True,
            max_instances=1,
        )
        _log.info("Capability service health probe job registered (every 60 seconds)")

        # LUM-1186: renew search vectors another embedding behaviour made.
        from datetime import datetime
        from datetime import timedelta
        from datetime import timezone

        from services import search_refresh

        scheduler.add_job(
            search_refresh.tick,
            args=[app.state],
            trigger="interval",
            minutes=5,
            next_run_time=datetime.now(timezone.utc) + timedelta(minutes=2),
            id="search_refresh",
            name="Search index renewal",
            replace_existing=True,
            misfire_grace_time=60,
            coalesce=True,
            max_instances=1,
        )

        # LUM-1206: mail stored before subjects were decoded. Once per start.
        from services import mail_text_repair

        scheduler.add_job(
            mail_text_repair.repair_stored_mail_text,
            trigger="date",
            run_date=datetime.now(timezone.utc) + timedelta(minutes=2),
            id="mail_text_repair",
            name="Readable mail subjects",
            replace_existing=True,
            misfire_grace_time=None,  # a busy start must not drop it
        )

        if not getattr(app.state, "embedding_ready", False):
            scheduler.add_job(
                _embedding_readiness_retry_tick,
                args=[app, scheduler],
                trigger="interval",
                seconds=15,
                id="embedding_readiness_retry",
                name="Embedding readiness retry",
                replace_existing=True,
                misfire_grace_time=30,
                coalesce=True,
                max_instances=1,
            )
            _log.info("Embedding readiness retry job registered (every 15 seconds)")

    from librechat_config import sync_librechat

    sync_librechat("Core start")

    # MCP startup: build a fresh FastMCP, point the existing /mcp mount at
    # its Starlette sub-app, and enter session_manager.run() to start the
    # anyio task group that StreamableHTTPSessionManager.handle_request
    # needs.
    #
    # Why rebuild instead of reusing mcp_server.mcp?
    # StreamableHTTPSessionManager.run() can only be called once per
    # FastMCP instance. Production lifespans run once so reuse would
    # work, but TestClient(main.app) starts a fresh lifespan per test —
    # rebuilding makes both paths identical and keeps the production code
    # equally simple. The cost is ~1ms.
    if mcp_server.is_serving() and _mcp_mount_route is not None:
        try:
            fresh = mcp_server.build_fastmcp()
            mcp_server.mcp = fresh
            _mcp_mount_route.app = fresh.streamable_http_app()
            _mcp_run_cm = fresh.session_manager.run()
            await _mcp_run_cm.__aenter__()
            app.state.mcp_run_cm = _mcp_run_cm
            _log.info("MCP session manager started")
        except Exception as exc:
            app.state.mcp_run_cm = None
            _log.warning("MCP session manager failed to start: %s", exc)
    else:
        app.state.mcp_run_cm = None
        if not config.is_mcp_enabled():
            _log.info("MCP server switched off (LUMOGIS_MCP_ENABLED)")

    _log.info("Startup complete")
    yield

    if getattr(app.state, "mcp_run_cm", None) is not None:
        try:
            await app.state.mcp_run_cm.__aexit__(None, None, None)
            _log.info("MCP session manager stopped")
        except Exception as exc:
            _log.warning("MCP session manager shutdown error: %s", exc)

    from services.ingest import stop_ingest_path_watchers
    from services.ingest import stop_watcher
    from services.ingest import unschedule_inbox_poll

    stop_ingest_path_watchers()
    stop_watcher()
    unschedule_inbox_poll()

    from signals import stop_all as stop_signal_monitors

    stop_signal_monitors()

    from services.egress_deny_tail import stop as stop_egress_deny_tail

    stop_egress_deny_tail()
    scheduler.shutdown(wait=False)
    _log.info("APScheduler shutdown")

    from services.webpush import shutdown_web_push_executor

    shutdown_web_push_executor()

    hooks.shutdown()
    if _graph_mode == "service":
        try:
            from services import graph_webhook_dispatcher as _gwd

            _gwd.shutdown()
        except ImportError:
            pass
    config.shutdown()
    _log.info("Shutdown complete")


app = FastAPI(title="Lumogis", description="Personal AI assistant orchestrator", lifespan=lifespan)


@app.exception_handler(RequestValidationError)
async def _validation_error(request: Request, exc: RequestValidationError):
    """FastAPI's 422, except where it may not repeat what was sent.

    A calendar's private link and password are under ``/api/v1/me/calendars``, so the
    answer there never has ``input`` or ``ctx``. Elsewhere they are dropped only when a
    lone surrogate (LUM-1018) is in the body: ``{"about_you": "\\ud800"}`` survives
    ``json.loads`` but fails Pydantic's ``str`` check, and echoing the ``input`` back
    cannot be encoded as UTF-8, so the client's mistake would surface as a 500.
    """
    if not request.url.path.startswith("/api/v1/me/calendars"):
        try:
            return await request_validation_exception_handler(request, exc)
        except UnicodeEncodeError:
            pass
    errors = [{k: v for k, v in e.items() if k not in ("input", "ctx")} for e in exc.errors()]
    return JSONResponse(status_code=422, content={"detail": jsonable_encoder(errors)})


@app.exception_handler(PoolExhaustedError)
def _pool_exhausted(request: Request, exc: PoolExhaustedError) -> JSONResponse:
    """Every Postgres connection is busy — that is 503, not 500 (LUM-816).

    A 500 says the server is broken. This one says it is *busy*: the database is
    healthy, the pool is simply full, and the same request will succeed shortly.
    The distinction is what a client needs to decide whether retrying is
    sensible, and it is what stops an operator hunting a fault that is really a
    sizing problem — the message names ``LUMOGIS_PG_POOL_MAX``.

    ``Retry-After: 1`` because the caller already waited out the checkout
    deadline before this was raised.
    """
    _log.warning("pool exhausted serving %s %s: %s", request.method, request.url.path, exc)
    return JSONResponse(
        status_code=503,
        content={"detail": "Database connections are all busy; please retry."},
        headers={"Retry-After": "1"},
    )


@app.exception_handler(FamilyFolderError)
def _family_folder_refused(request: Request, exc: FamilyFolderError) -> JSONResponse:
    """One answer for every route that shares, unshares or deletes a document (LUM-891)."""
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": {"error": exc.code, "message": exc.message}},
    )


def _embedding_readiness_retry_tick(app: FastAPI, scheduler) -> None:
    """15 s job: activate the embedder, then enqueue the first library scan once.

    The scan waits for **every** start-up model (LUM-1009 D8): before this change both
    models existed before uvicorn started, so the scan always had the extraction model.
    The job stays registered until the download is done.
    """
    from services.embedding_readiness import try_activate_embedding

    from services import ollama_model_install

    if not try_activate_embedding(app.state):
        return
    if ollama_model_install.in_progress():
        return
    try:
        from services.ingest import enqueue_initial_ingest_scan

        if not _library_index_deferred():
            enqueue_initial_ingest_scan()
        else:
            from services.index_bootstrap import prior_library_index_exists

            if _library_resync_on_start() and prior_library_index_exists():
                enqueue_initial_ingest_scan()
                _log.info("Library index resync enqueued after embedding ready (cold start)")
    except Exception:
        _log.exception("Failed to enqueue initial library scan after embedding ready")
    try:
        scheduler.remove_job("embedding_readiness_retry")
        _log.info("Embedding readiness retry job removed — embedder active")
    except Exception:
        pass


def _library_index_deferred() -> bool:
    """When set, skip the automatic bulk library scan until a first-run wizard starts it."""
    return os.environ.get("LUMOGIS_DEFER_LIBRARY_INDEX", "").strip().lower() in (
        "1",
        "true",
        "yes",
    )


def _library_resync_on_start() -> bool:
    """Post-onboarding cold start — resync files added while the app was quit."""
    return os.environ.get("LUMOGIS_LIBRARY_RESYNC_ON_START", "").strip().lower() in (
        "1",
        "true",
        "yes",
    )


def _client_is_loopback(request: Request) -> bool:
    """True when the caller is on this machine (fails closed on anything else)."""
    try:
        addr = ipaddress.ip_address(request.client.host if request.client else "")
    except ValueError:
        return False
    mapped = getattr(addr, "ipv4_mapped", None)
    return (mapped or addr).is_loopback


@app.post("/bundled/start-library-index")
def bundled_start_library_index(request: Request) -> dict[str, str]:
    """First-run wizard step — enqueue the first bulk ``ingest_folder`` scan.

    Loopback-only bundled mode: requires ``LUMOGIS_DEFER_LIBRARY_INDEX`` and a
    live embedder. Idempotent once the scan has been queued.
    """
    if not _library_index_deferred():
        raise HTTPException(status_code=404, detail="not_available")
    # The path bypasses auth, so this check is its only gate (LUM-914).
    if not _client_is_loopback(request):
        raise HTTPException(status_code=403, detail="loopback_only")
    if not getattr(request.app.state, "embedding_ready", False):
        raise HTTPException(status_code=503, detail="embedding_not_ready")
    from services.ingest import enqueue_initial_ingest_scan

    if not enqueue_initial_ingest_scan():
        raise HTTPException(status_code=503, detail="library_scan_unavailable")
    return {"status": "queued"}


@app.get("/healthz")
def healthz(request: Request) -> dict[str, str]:
    """Minimal liveness — no JWT (see ``auth._AUTH_BYPASS_PREFIXES``).

    Docker healthchecks cannot send a Bearer; ``/admin/health`` requires auth.
    """
    from services.index_bootstrap import index_bootstrap_status
    from services.ingest import watcher_status

    payload: dict[str, str] = {"status": "ok"}
    payload.update(watcher_status())
    payload.update(index_bootstrap_status())
    payload["embedding_ready"] = (
        "true" if getattr(request.app.state, "embedding_ready", False) else "false"
    )
    return payload


# Middleware ordering (plan D4a): correlation is registered FIRST so
# Starlette wraps auth as the OUTERMOST middleware. Execution flow on
# a request is therefore: auth_middleware → (sets request.state.user)
# → correlation_middleware → (binds request_id + reads request.state)
# → endpoint. Tradeoff: log lines emitted by auth_middleware itself
# before its `await call_next(request)` (e.g. early-return 401 paths)
# do NOT carry request_id — accepted scope choice for this chunk.
app.middleware("http")(correlation_middleware)
app.middleware("http")(auth_middleware)
app.include_router(auth_router)
app.include_router(invites_router)
app.include_router(setup_router)
app.include_router(password_reset_router)
app.include_router(altcha_router)
app.include_router(admin_system_mail_router)
app.include_router(admin_house_router)
app.include_router(admin_secure_address_router)
app.include_router(secure_address_public_router)
app.include_router(admin_users_router)
app.include_router(admin_user_imports_router)
app.include_router(me_router)
app.include_router(me_sessions_router)
app.include_router(mcp_tokens_router)
app.include_router(mcp_tokens_admin_router)
app.include_router(connector_credentials_router)
app.include_router(connector_credentials_admin_router)
app.include_router(connector_credentials_household_admin_router)
app.include_router(connector_credentials_system_admin_router)
app.include_router(admin_diagnostics_router)
app.include_router(admin_family_folder_router)
app.include_router(admin_integrity_router)
app.include_router(admin_ollama_router)
app.include_router(admin_models_router)
app.include_router(admin_apps_router)
app.include_router(admin_answer_ratings_router)
app.include_router(online_activity_me_router)
app.include_router(online_activity_admin_router)
app.include_router(house_conversation_router)
app.include_router(house_automations_router)
app.include_router(speaker_requests_router)
app.include_router(speaker_identity_router)
app.include_router(speaker_identity_admin_router)
app.include_router(admin_safety_router)
app.include_router(chat_router)
app.include_router(admin_router)
app.include_router(data_router)
app.include_router(signals_router)
app.include_router(scope_router)
app.include_router(admin_sharing_router)
app.include_router(actions_router)
from routes.connector_permissions import (
    admin_list_router as connector_permissions_admin_list_router,
)
from routes.connector_permissions import admin_router as connector_permissions_admin_router
from routes.connector_permissions import router as connector_permissions_router

app.include_router(connector_permissions_router)
app.include_router(connector_permissions_admin_router)
app.include_router(connector_permissions_admin_list_router)
app.include_router(events_router)
app.include_router(capabilities_router)

# /api/v1 web-client façade — Phase 0 surface defined by plan
# `cross_device_lumogis_web`. Mounts chat, memory, kg, approvals, audit,
# captures, notifications, and the events alias. Auth (`require_user`)
# is applied at the sub-router level.
from routes.api_v1 import router as api_v1_router  # noqa: E402

app.include_router(api_v1_router)

app.include_router(web_router)

# Mount the MCP server at /mcp when the SDK is installed. The mount
# route is created once at module-load with the initial sub-app; the
# lifespan above swaps in a freshly-built sub-app on every startup so
# that StreamableHTTPSessionManager.run() (which is single-shot per
# FastMCP instance) can be entered cleanly each time. We hold onto the
# Mount route object here so the lifespan can mutate `route.app`.
# If the mcp package is missing or the mount fails, log a warning and
# continue: Core boots normally and /capabilities still serves a manifest
# that lists the MCP surface for discovery by future clients.
_mcp_mount_route = None
if mcp_server.mcp is not None:
    try:
        app.mount("/mcp", mcp_server.mcp.streamable_http_app())
        # The just-added route is always the last one Starlette appended.
        from starlette.routing import Mount as _Mount

        for _r in reversed(app.routes):
            if isinstance(_r, _Mount) and _r.path == "/mcp":
                _mcp_mount_route = _r
                break
        if config.is_mcp_enabled():
            _log.info("MCP server mounted at /mcp (stateless HTTP, JSON responses)")
    except Exception as exc:
        _log.warning("MCP mount failed (%s) — continuing without /mcp", exc)
else:
    _log.info("MCP server disabled (mcp package not installed)")
