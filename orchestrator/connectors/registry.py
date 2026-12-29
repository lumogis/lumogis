# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Canonical per-user connector registry (single source of truth).

Source-of-truth for the ``connector`` column in
``user_connector_credentials``. The DB CHECK constraints
(``^[a-z0-9_]+$``, length 1..64) on
``postgres/migrations/015-user-connector-credentials.sql`` are a safety
net; this module is the authoritative list at the application layer.

Canonical mapping
-----------------
:data:`CONNECTORS` is the **single** declaration: ``id -> ConnectorSpec``.
Adding a new connector is one edit (or one ``register(..., description=...)``
call) — there is no separate description table to remember to update.
This is a deliberate refactor of the previous parallel-structure design
(``REGISTERED_CONNECTORS`` + ``CONNECTOR_DESCRIPTIONS``) where forgetting
the second half was caught only at request/CI time.

Backward-compatible re-exports
------------------------------
:data:`REGISTERED_CONNECTORS` is retained as a derived
``frozenset[str]`` view so existing call sites
(``services.connector_credentials``, route docstrings, the no-raw-user_id
acceptance gate, etc.) keep working without churn. It is rebound by
:func:`register` for the same reason.

Registry-strictness vocabulary used elsewhere in this chunk:

* :func:`validate_format` — pure format check; **does NOT** verify
  membership in :data:`CONNECTORS`. Used by the metadata-read /
  delete service paths so admins can read or clean up rows whose
  connector id has since left the registry (``get_record``,
  ``list_records``, ``delete_payload``).
* :func:`require_registered` — format-check + registration-check.
  Used by the plaintext-bearing / write paths so unknown connectors
  fail closed (``put_payload``, ``get_payload``, ``resolve``).

Mutation note
-------------
:func:`register` rebinds both :data:`CONNECTORS` (in place) and the
derived :data:`REGISTERED_CONNECTORS` (because ``frozenset`` is
immutable). Modules that did
``from connectors.registry import REGISTERED_CONNECTORS`` will hold a
stale reference. Always go through :func:`is_registered` /
:func:`require_registered` instead of caching the set itself.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from dataclasses import field

CONNECTOR_FORMAT = re.compile(r"^[a-z0-9_]+$")
CONNECTOR_MAX_LEN = 64


TESTCONNECTOR = "testconnector"
"""Synthetic connector for end-to-end plumbing tests.

Not a real external system; used by the ``testconnector`` integration
test and the rotate-key script's smoke check. Safe to leave registered
in production — the credential row, if any, decrypts to a no-op payload
and no consumer route reads it.
"""


NTFY = "ntfy"
"""ntfy push-notification connector (rollout step 2 from ADR 018).

Per-user payload shape (sealed JSON):

    {
        "url":   "http://ntfy:80",     # optional; defaults to NTFY_URL
        "topic": "lumogis-alice",      # required for delivery
        "token": "tk_..."              # optional; sets Authorization header
    }

Resolution lives in :mod:`services.ntfy_runtime`. Under
``AUTH_ENABLED=true`` a missing row is ``connector_not_configured``;
the legacy ``NTFY_URL`` / ``NTFY_TOPIC`` / ``NTFY_TOKEN`` env vars are
only honored when ``AUTH_ENABLED=false`` (single-user dev).
"""


CALDAV = "caldav"
"""CalDAV calendar source connector (rollout step 3 from ADR 018).

Per-user payload shape (sealed JSON, all three fields required and
non-empty strings; extra keys tolerated for forward-compat with
future fields like ``auth_type``):

    {
        "base_url": "https://nextcloud.example.com/remote.php/dav/",
        "username": "alice",
        "password": "<secret>"
    }

``base_url`` MUST satisfy ``urllib.parse.urlparse(value).scheme in
{"http", "https"}`` (case-insensitive) AND non-empty ``netloc`` AND no
leading/trailing whitespace. Validated by
:func:`services.caldav_credentials._validate_payload` on every read.

Resolution lives in :mod:`services.caldav_credentials`. Under
``AUTH_ENABLED=true`` a missing row is ``connector_not_configured``;
the legacy ``CALENDAR_CALDAV_URL`` / ``CALENDAR_USERNAME`` /
``CALENDAR_PASSWORD`` env vars are only honored when
``AUTH_ENABLED=false`` (single-user dev). ``CALENDAR_LOOKAHEAD_HOURS``
remains a deployment-wide env in v1; per-user lookahead is a deferred
follow-up. ``CALENDAR_POLL_INTERVAL`` is legacy single-user only — the
canonical multi-user poll cadence is per-source ``sources.poll_interval``.
"""


CALENDAR = "calendar"
"""A calendar added in the app (LUM-37) — per-user, one row per ``sources`` calendar.

``instance`` is the ``sources.id``. Payload shape (sealed JSON), one of::

    {"kind": "link", "link": "https://.../basic.ics"}
    {"kind": "login", "base_url": "https://caldav.example", "username": "...", "password": "..."}

Member tier only: written by ``services.calendars``, never resolved from the household or
system tier. :data:`CALDAV` stays the single login of calendars added by SQL.
"""

PAPERLESS = "paperless"
"""paperless-ngx document archive connector (LUM-281 v0.1).

Per-user payload shape (sealed JSON; ``base_url`` and ``token`` required):

    {
        "base_url": "http://paperless:8000",
        "token": "<paperless API token>"
    }

``base_url`` is the paperless REST API root (not a document list URL).
Outbound URL policy is enforced by
:func:`services.outbound_http_url.validate_outbound_connector_base_url`.
Resolution lives in :mod:`services.paperless_credentials`. Under
``AUTH_ENABLED=true`` a missing row is ``connector_not_configured``;
``PAPERLESS_BASE_URL`` and ``PAPERLESS_TOKEN`` env vars are only honored
when ``AUTH_ENABLED=false`` for ``user_id="default"``.
"""


# Cloud LLM vendor keys (rollout step 4 from ADR 018; plan
# llm_provider_keys_per_user_migration). One registered connector per
# distinct ``api_key_env`` value in ``config/models.yaml``. Payload shape
# (sealed JSON) for all six is:
#
#     {"api_key": "<vendor-secret>"}
#
# Runtime resolution lives in :mod:`services.llm_connector_map` (the
# env-string → connector-id translation) and :func:`config.get_llm_provider`
# (the per-user adapter cache + decrypt). Under ``AUTH_ENABLED=true`` a
# missing row is ``connector_not_configured`` (HTTP 424 at
# ``/v1/chat/completions``); the legacy
# ``ANTHROPIC_API_KEY`` / ``OPENAI_API_KEY`` / ``XAI_API_KEY`` /
# ``PERPLEXITY_API_KEY`` / ``GEMINI_API_KEY`` / ``MISTRAL_API_KEY`` env vars
# are only honored when ``AUTH_ENABLED=false`` (single-user / legacy mode).
# LUM-928: keys sent in the legacy ``PUT /api/v1/admin/settings`` ``api_keys``
# body are stored in the system tier, and older plaintext ``app_settings`` rows
# are moved there at start-up (``services.llm_key_migration``); ``app_settings``
# is not a key source.
LLM_ANTHROPIC = "llm_anthropic"
"""Anthropic API key (Claude family). Payload: ``{"api_key": "<secret>"}``."""

LLM_OPENAI = "llm_openai"
"""OpenAI API key (ChatGPT / GPT-4o family). Payload: ``{"api_key": "<secret>"}``."""

LLM_XAI = "llm_xai"
"""xAI API key (Grok family). Payload: ``{"api_key": "<secret>"}``."""

LLM_PERPLEXITY = "llm_perplexity"
"""Perplexity API key. Payload: ``{"api_key": "<secret>"}``."""

LLM_GEMINI = "llm_gemini"
"""Google Gemini API key. Payload: ``{"api_key": "<secret>"}``."""

LLM_MISTRAL = "llm_mistral"
"""Mistral API key. Payload: ``{"api_key": "<secret>"}``."""


@dataclass(frozen=True)
class ConnectorField:
    """One declared field of a connector's credential payload (LUM-834 chunk B).

    This is **display metadata**, not a form DSL and not a validator. It exists
    so the connectors card can say *which fields are set* without decrypting
    anything, and so it can describe an **unconfigured** connector at all — a
    payload that does not exist has no keys to derive from.

    ``name`` MUST match the key the loader reads, and both halves of that are
    now pinned by tests rather than by this sentence: caldav and paperless
    against their ``_PAYLOAD_KEYS``, ntfy and the six ``llm_*`` against the
    payload literal their typed web form submits. (The web half was missing
    when this class was written — the docstring claimed it and review found it
    absent, which is why it is named per connector here rather than in general.)

    Deliberately narrow. Making this carry ``type``/``pattern``/``min``/``max``
    /``const`` so the web could render every form from it was considered and
    rejected during plan review: the shipped forms need injected constants
    (``ImapForm``), a topic regex (``NtfyForm``), a minLength (``LlmApiKeyForm``)
    and trim-on-submit rules (``PaperlessForm``). That is a form DSL, which is
    a larger project than this chunk. Rendering stays hand-written.
    """

    name: str
    label: str
    is_secret: bool = False


@dataclass(frozen=True)
class ConnectorSpec:
    """Canonical metadata for one registered connector.

    ``id`` mirrors the dict key in :data:`CONNECTORS`; the duplication is
    intentional so that ``CONNECTORS.values()`` is self-contained when
    iterated (no zip-with-keys gymnastics). The
    ``test_canonical_mapping_shape`` invariant test in
    ``tests/test_connectors_registry.py`` pins ``CONNECTORS[k].id == k``.

    ``description`` is the human-readable copy surfaced by
    ``GET /api/v1/me/connector-credentials/registry`` (plan
    ``credential_management_ux`` D2). MUST be a non-empty string;
    :func:`register` and the dataclass invariant test both enforce that.

    Future extension: new fields (``doc_url``, ``payload_schema_hint``,
    ``category``, ...) MUST be added with ``field(default=...)`` so
    existing in-tree entries don't need rewriting in the same patch.
    The wire shape returned by
    :func:`iter_registered_with_descriptions` is the explicit projection
    point — adding a field to :class:`ConnectorSpec` does NOT auto-leak
    it to the route.
    """

    id: str
    description: str
    # LUM-170: when True, the credential store may hold multiple rows per
    # (user_id, connector) distinguished by a non-empty ``instance`` key
    # (e.g. ``imap`` keys per-mailbox by ``source_id``). Single-instance
    # connectors (the default) reject a non-empty instance.
    multi_instance: bool = field(default=False)
    # LUM-834 chunk B. Empty means "this connector's payload shape is not
    # described" — a REAL state, not a placeholder: it is exactly the connector
    # that falls through to the web's JSON fallback form. The card must say
    # "shape not described" for it rather than "no fields are set", because
    # those are opposite claims and only one is true.
    fields: tuple[ConnectorField, ...] = field(default=())


IMAP = "imap"
"""Email (IMAP) source connector (LUM-170) — read-only, MULTI-INSTANCE.

Unlike every other connector, a user may configure **several** IMAP
mailboxes (personal / work / shared). Each mailbox is one credential row
keyed by ``instance = sources.id``. Per-mailbox payload shape (sealed
JSON; app-password auth in v1):

    {
        "host": "imap.gmail.com",
        "port": 993,
        "username": "alice@gmail.com",
        "password": "<app-password>",
        "use_ssl": true,
        "auth_type": "app_password"
    }

Resolution lives in :mod:`services.email_credentials`
(``load_connection(user_id, instance=source_id)``). Cloud LLM is NEVER
used on email content — the local-model guard lives in
:mod:`services.signal_processor` / :mod:`services.email_classifier`.
"""


SMTP = "smtp"
"""Email (SMTP) SEND connector (LUM-650) — write, MULTI-INSTANCE.

The outbound sibling of :data:`IMAP`. One credential row per mailbox that has
opted into "let Lumogis send as me", keyed by ``instance = sources.id`` (the same
key as the mailbox's IMAP row). Per-mailbox payload shape (sealed JSON):

    {
        "reuse_imap": true,          # reuse the mailbox's IMAP app-password
        "app_password": "<pw>",      # present ONLY when reuse_imap is false
        "smtp_host": "smtp.x.com",   # stored ONLY for an "Other" mailbox
        "smtp_port": 587             # (known providers resolve from the registry)
    }

Resolution lives in :mod:`services.email_credentials`
(``load_smtp_connection(user_id, instance=source_id)``); From is always the
mailbox's authenticated account (anti-spoofing), never client-set.
"""


SYSTEM_SMTP = "system_smtp"
"""Transactional system mailer (LUM-65) — INSTANCE/SYSTEM tier, operator-managed.

The household's *outbound identity for Lumogis itself*, distinct from
:data:`SMTP`, which sends **as a member** from their own mailbox. Using a
member's mailbox as the system mailer would be circular: the account most
likely to need a password-reset email is the one whose credentials Lumogis
would need in order to send it.

Payload shape (sealed JSON, one row at the instance/system tier):

    {
        "host": "smtp.provider.tld",
        "port": 587,                    # port drives TLS: 465 implicit, else STARTTLS
        "username": "lumogis@example.com",
        "password": "<secret>",
        "from_addr": "lumogis@example.com",
        "last_test_ok_at": "2026-08-08T12:00:00Z"   # server-set on a passing Send test
    }

**Single writer:** only ``routes.admin_system_mail`` may write this row. It is
listed in :data:`OPERATOR_MANAGED_CONNECTORS`, so all four generic credential
routers reject it with ``422 use_system_mail_admin`` and it is hidden from
``GET /registry``. Reads go through ``credential_tiers.system_get_payload``
directly — never ``resolve_runtime_credential``, whose user→household→system
walk would let a member's row shadow the admin-proven relay.
"""


HOMEASSISTANT = "homeassistant"
"""The household's Home Assistant (LUM-908) — HOUSEHOLD tier, admin-managed.

Payload shape (sealed JSON, one row at the household tier)::

    {"base_url": "http://homeassistant.local:8123", "token": "<long-lived access token>"}

The token belongs to a dedicated **non-admin** Home Assistant user. Only
``routes.admin_house`` writes this row (the generic credential routers refuse it, see
:data:`DEDICATED_SURFACES`); ``services.house.connection`` reads it with
``credential_tiers.household_get_payload`` — never ``resolve_runtime_credential``, whose
user → household walk would let a member's row shadow the household's.
"""

FRIGATE = "frigate"
"""The household's Frigate NVR (LUM-908) — HOUSEHOLD tier, admin-managed.

Payload shape (sealed JSON; everything but ``base_url`` optional)::

    {
        "base_url": "https://frigate.local:8971",
        "username": "lumogis", "password": "<secret>",   # no username = no sign-in (auth off)
        "tls_cert_pem": "-----BEGIN CERTIFICATE-----...", # the certificate an admin confirmed
        "tls_fingerprint_sha256": "ab12...",              # its SHA-256, hex
        "excluded_cameras": ["bedroom", "nursery"]         # cameras Lumogis may not read
    }

Written only by ``routes.admin_house``; read at the household tier only.
"""


CONNECTORS: dict[str, ConnectorSpec] = {
    TESTCONNECTOR: ConnectorSpec(
        id=TESTCONNECTOR,
        description="Synthetic plumbing test (no real external system).",
    ),
    NTFY: ConnectorSpec(
        id=NTFY,
        description="ntfy push-notification connector — per-user url/topic/token.",
        fields=(
            ConnectorField(name="url", label="Server URL"),
            ConnectorField(name="topic", label="Topic"),
            # Genuinely optional, and the runtime reads `(payload.get("token")
            # or "").strip()` — absent and empty are identical to it. Still
            # secret: it is a bearer credential when present.
            ConnectorField(name="token", label="Access token", is_secret=True),
        ),
    ),
    CALDAV: ConnectorSpec(
        id=CALDAV,
        description="CalDAV calendar source — per-user base URL / username / password.",
        fields=(
            ConnectorField(name="base_url", label="Server address"),
            ConnectorField(name="username", label="Username"),
            ConnectorField(name="password", label="Password", is_secret=True),
        ),
    ),
    CALENDAR: ConnectorSpec(
        id=CALENDAR,
        description="Calendar added in the app — per-user, one login or private link each.",
        multi_instance=True,
    ),
    PAPERLESS: ConnectorSpec(
        id=PAPERLESS,
        description="paperless-ngx archive — per-user API base URL and token (read-only ingest).",
        fields=(
            ConnectorField(name="base_url", label="Server address"),
            ConnectorField(name="token", label="API token", is_secret=True),
        ),
    ),
    IMAP: ConnectorSpec(
        id=IMAP,
        description=(
            "Email (IMAP) source — per-user, multi-mailbox; "
            "host/port/username/app-password (read-only)."
        ),
        multi_instance=True,
    ),
    SMTP: ConnectorSpec(
        id=SMTP,
        description="Email (SMTP) send — per-user, multi-mailbox; send-as-the-user (LUM-650).",
        multi_instance=True,
    ),
    LLM_ANTHROPIC: ConnectorSpec(
        id=LLM_ANTHROPIC,
        description="Anthropic API key (Claude family). Per-user; payload {api_key}.",
        fields=(ConnectorField(name="api_key", label="API key", is_secret=True),),
    ),
    LLM_OPENAI: ConnectorSpec(
        id=LLM_OPENAI,
        description="OpenAI API key (ChatGPT / GPT-4o family). Per-user; payload {api_key}.",
        fields=(ConnectorField(name="api_key", label="API key", is_secret=True),),
    ),
    LLM_XAI: ConnectorSpec(
        id=LLM_XAI,
        description="xAI API key (Grok family). Per-user; payload {api_key}.",
        fields=(ConnectorField(name="api_key", label="API key", is_secret=True),),
    ),
    LLM_PERPLEXITY: ConnectorSpec(
        id=LLM_PERPLEXITY,
        description="Perplexity API key. Per-user; payload {api_key}.",
        fields=(ConnectorField(name="api_key", label="API key", is_secret=True),),
    ),
    LLM_GEMINI: ConnectorSpec(
        id=LLM_GEMINI,
        description="Google Gemini API key. Per-user; payload {api_key}.",
        fields=(ConnectorField(name="api_key", label="API key", is_secret=True),),
    ),
    LLM_MISTRAL: ConnectorSpec(
        id=LLM_MISTRAL,
        description="Mistral API key. Per-user; payload {api_key}.",
        fields=(ConnectorField(name="api_key", label="API key", is_secret=True),),
    ),
    HOMEASSISTANT: ConnectorSpec(
        id=HOMEASSISTANT,
        description=(
            "Home Assistant (admin-managed, household). Configure via "
            "Settings → Apps → Home Assistant, not the credential surfaces."
        ),
        fields=(
            ConnectorField(name="base_url", label="Address"),
            ConnectorField(name="token", label="Access token", is_secret=True),
        ),
    ),
    FRIGATE: ConnectorSpec(
        id=FRIGATE,
        description=(
            "Frigate cameras (admin-managed, household). Configure via "
            "Settings → Apps → Home Assistant, not the credential surfaces."
        ),
        fields=(
            ConnectorField(name="base_url", label="Address"),
            ConnectorField(name="username", label="Username"),
            ConnectorField(name="password", label="Password", is_secret=True),
        ),
    ),
    SYSTEM_SMTP: ConnectorSpec(
        id=SYSTEM_SMTP,
        description=(
            "Transactional system mailer (operator-managed). Configure via "
            "Admin → System mail, not the credential surfaces."
        ),
    ),
}
"""Canonical id → :class:`ConnectorSpec` mapping.

Single source of truth — adding a connector is one edit here. The
historical parallel structures (``REGISTERED_CONNECTORS`` set +
``CONNECTOR_DESCRIPTIONS`` dict) have been collapsed into this mapping
to remove the "registered without description" drift class.
:data:`REGISTERED_CONNECTORS` survives below as a derived frozenset
view for backward compat.
"""


@dataclass(frozen=True)
class DedicatedSurface:
    """Where a connector that only an admin page may write is configured instead."""

    code: str
    page: str
    api: str


DEDICATED_SURFACES: dict[str, DedicatedSurface] = {
    SYSTEM_SMTP: DedicatedSurface(
        "use_system_mail_admin", "Admin → System mail", "/api/v1/admin/system-mail"
    ),
    HOMEASSISTANT: DedicatedSurface(
        "use_house_admin", "Settings → Apps → Home Assistant", "/api/v1/admin/house"
    ),
    FRIGATE: DedicatedSurface(
        "use_house_admin", "Settings → Apps → Home Assistant", "/api/v1/admin/house"
    ),
}


OPERATOR_MANAGED_CONNECTORS: frozenset[str] = frozenset(DEDICATED_SURFACES)
"""Connectors the generic credential surfaces must refuse to write (LUM-65).

These ids exist in :data:`CONNECTORS` only so the tier services'
``require_registered`` gate admits their **dedicated** admin route. Registration
is what makes them writable, and it makes them writable at **every** tier — so
without this denylist, registering ``system_smtp`` to enable
``PUT /api/v1/admin/system-mail`` would simultaneously open
``PUT /api/v1/me/connector-credentials/system_smtp`` to every household member.
That matters more than "an extra row": ``credential_tiers.resolve_runtime_credential``
walks **user → household → system**, so a member-supplied relay would outrank
the admin-proven one.

Enforced at the route layer by ``routes.connector_credentials._reject_operator_managed``
on all four routers, and excluded from ``GET /registry`` so no picker offers it.
"""


REGISTERED_CONNECTORS: frozenset[str] = frozenset(CONNECTORS.keys())
"""Derived view of :data:`CONNECTORS`'s key set — kept for backward compat.

Existing call sites (``services.connector_credentials``,
``routes.connector_credentials``, ``routes.admin_diagnostics``, the
no-raw-user_id acceptance gate, downstream chunk plans) read this
attribute directly. It is rebound by :func:`register` to mirror the
canonical mapping.
"""


class UnknownConnector(ValueError):
    """Raised when a caller refers to an unregistered connector id."""


def validate_format(name: str) -> None:
    """Pure format check — does NOT verify registration.

    Raises ``ValueError`` (NOT :class:`UnknownConnector`) when ``name``
    is the wrong type, empty, too long, or contains characters outside
    ``[a-z0-9_]``. The registry-strictness model deliberately keeps
    format-check as a separate, always-enforced concern so the
    metadata-read / delete paths can drop the registration check
    without dropping SQL-safety bounds.
    """
    if not isinstance(name, str) or not name:
        raise ValueError("connector must be a non-empty string")
    if len(name) > CONNECTOR_MAX_LEN:
        raise ValueError(f"connector exceeds max length {CONNECTOR_MAX_LEN}: {len(name)}")
    if not CONNECTOR_FORMAT.match(name):
        raise ValueError(f"connector must match {CONNECTOR_FORMAT.pattern}: {name!r}")


def is_registered(name: str) -> bool:
    """Return True iff ``name`` is currently in the registry.

    Does not validate format first — pass a known-format string. Callers
    that want both checks should use :func:`require_registered`.
    """
    return name in CONNECTORS


def require_registered(name: str) -> None:
    """Format-check then registration-check.

    Raises ``ValueError`` on bad format and :class:`UnknownConnector`
    when the format is fine but the connector is not in the registry.
    Used by every plaintext-bearing or write service path
    (``put_payload``, ``get_payload``, ``resolve``).
    """
    validate_format(name)
    if name not in CONNECTORS:
        raise UnknownConnector(f"unknown connector: {name!r}")


def is_multi_instance(name: str) -> bool:
    """Return True iff ``name`` is a registered multi-instance connector.

    LUM-170: multi-instance connectors (currently only ``imap``) may hold
    more than one credential row per ``(user_id, connector)``, keyed by a
    non-empty ``instance``. Unregistered ids return False (they cannot be
    multi-instance).
    """
    spec = CONNECTORS.get(name)
    return bool(spec and spec.multi_instance)


def iter_registered_with_descriptions() -> list[dict[str, object]]:
    """Sorted (id ASC) list of ``{"id", "description", "fields"}`` dicts.

    The wire shape returned by
    ``GET /api/v1/me/connector-credentials/registry`` (plan
    ``credential_management_ux`` D2). Sourced directly from
    :data:`CONNECTORS` so the "registered without description" drift
    class is structurally impossible — every value is a
    :class:`ConnectorSpec` with a non-empty ``description`` enforced at
    construction (by :func:`register`) or at module import (by the
    canonical literal above; pinned by
    ``tests/test_connectors_registry.py::test_canonical_mapping_shape``).

    Stable sort by ``id`` ascending so the JSON output is byte-for-byte
    deterministic — useful for snapshot-style test diffs and for the UI
    dropdown's reading order.

    The wire projection is intentionally narrow: adding a field to
    :class:`ConnectorSpec` does NOT reach the client. Surfacing one is an
    explicit, reviewable edit here, not an automatic side effect of extending
    the dataclass — and an equality assertion in
    ``tests/test_connectors_registry.py`` fails when this list changes, so the
    edit cannot be silent.

    Three keys reach the client today. ``fields`` was added deliberately by
    LUM-834 chunk B (display metadata: ``name`` / ``label`` / ``is_secret``, no
    values and no validation rules) so the connectors card can say WHICH fields
    a credential has — including for a connector that is not configured yet,
    which a payload-derived answer cannot describe at all.

    Operator-managed ids (:data:`OPERATOR_MANAGED_CONNECTORS`) are omitted:
    every write surface this list feeds rejects them, so offering them in a
    picker would only produce a 422 the user cannot act on (LUM-65).
    """
    return [
        {
            "id": spec.id,
            "description": spec.description,
            # LUM-834 chunk B — projected DELIBERATELY, per the paragraph
            # above. `fields` is display metadata (name / label / is_secret);
            # it carries no value and no validation rule. A connector with no
            # declared schema projects `[]`, which the card must render as
            # "shape not described" rather than "no fields set".
            "fields": [
                {"name": f.name, "label": f.label, "is_secret": f.is_secret} for f in spec.fields
            ],
        }
        for spec in sorted(CONNECTORS.values(), key=lambda s: s.id)
        if spec.id not in OPERATOR_MANAGED_CONNECTORS
    ]


def field_names(name: str) -> list[str]:
    """Declared payload key names for ``name``, in declaration order.

    Empty for an unregistered connector and for one with no declared schema —
    the two are indistinguishable here on purpose, because both mean "this
    module cannot describe the payload".
    """
    spec = CONNECTORS.get(name)
    return [f.name for f in spec.fields] if spec else []


def secret_field_names(name: str) -> list[str]:
    """Declared field names that hold secrets, in declaration order.

    Read by the credential wire projection. Secrecy is a property of the
    CONNECTOR, not of one user's stored payload, which is why this comes from
    the registry rather than from the row.
    """
    spec = CONNECTORS.get(name)
    return [f.name for f in spec.fields if f.is_secret] if spec else []


def register(
    name: str,
    *,
    description: str,
    multi_instance: bool = False,
    fields: tuple[ConnectorField, ...] = (),
) -> None:
    """Add a connector id + description at import time (e.g. from a plugin).

    ``description`` is keyword-only and required — there is no overload
    that lets a caller register a connector without metadata, by design.
    Raises ``ValueError`` on bad format or empty/whitespace
    ``description``.

    Idempotent on ``name`` — re-registering an existing id replaces its
    spec (covers the "fix a typo in the description" path without
    needing a separate update verb). Test fixtures that register a
    throwaway id should pop it from :data:`CONNECTORS` in their
    teardown to keep the global registry clean across tests.

    ``multi_instance`` and ``fields`` are accepted because this function
    **rebuilds** the spec rather than updating it. Before LUM-834 chunk B it
    took only ``name`` and ``description``, so it silently dropped
    ``multi_instance`` — a latent bug for plugin-registered connectors, and
    the docstring-blessed "re-register to fix a typo" path would have wiped
    it. Adding ``fields`` without widening the signature would have made the
    same trap worse: a plugin connector could never declare a schema, so its
    card would permanently read "shape not described".

    .. note::

       This rebinds the module-level :data:`REGISTERED_CONNECTORS`
       frozenset (frozensets are immutable). Callers that did
       ``from connectors.registry import REGISTERED_CONNECTORS`` will
       hold a stale reference. Use ``from connectors import registry``
       and call :func:`is_registered` / :func:`require_registered`.
    """
    validate_format(name)
    if not isinstance(description, str) or not description.strip():
        raise ValueError(
            "description must be a non-empty string; "
            "every registered connector needs human-readable copy for "
            "the GET /api/v1/me/connector-credentials/registry endpoint"
        )
    CONNECTORS[name] = ConnectorSpec(
        id=name,
        description=description,
        multi_instance=multi_instance,
        fields=fields,
    )
    global REGISTERED_CONNECTORS
    REGISTERED_CONNECTORS = frozenset(CONNECTORS.keys())
