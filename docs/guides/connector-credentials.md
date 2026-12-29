# Connected services

> Last reviewed: 2026-11-24
> Verified against commit: 22887498

Lumogis keeps the passwords and tokens for outside services (ntfy, CalDAV, mailboxes and others) encrypted, in a Postgres table called `user_connector_credentials`. This page says what you see in Lumogis Web, how the secrets are protected, and, for operators, how to rotate the key and use the matching HTTP API.

For the design rationale see [`018-per-user-connector-credentials.md`](../decisions/018-per-user-connector-credentials.md) and [`019-structured-audit-logging.md`](../decisions/019-structured-audit-logging.md). For IMAP mailbox setup (several mailboxes per person, the outbound-address guard, sync) see [`174-email-imap-signal-source.md`](../decisions/174-email-imap-signal-source.md); for Outlook and Gmail sign-in see [`190-oauth2-provider-connect.md`](../decisions/190-oauth2-provider-connect.md) and [OAuth email setup](../operators/oauth-email-setup.md).

## What you see

Open **Settings → Connected services**. Two views, switched at the top of the page:

- **Mine** lists the services you have set up for yourself.
- **Household** (admins only) has three tabs, **One person**, **Whole household** and **Whole system**, so an admin sets the details for one person, for everyone, or for the whole system.

Each service is one card with:

- **Test connection**, which tries the saved details and says what worked or what failed.
- An on/off switch. Turning a service off keeps the saved details.
- For each secret field, whether it is **saved** or **not set**. Lumogis never shows a saved secret again, so to change one you type the new value.

Only services Lumogis knows how to use appear. Mailboxes are set up in **Settings → Email** (Mailboxes), calendars in **Settings → Calendar** (see [Your calendar](calendar.md)), and what Lumogis may do with each service (Ask or Do) is set in **Settings → What Lumogis may do**. See [ADR 218](../decisions/218-lum-834-connector-test-connection.md), [ADR 219](../decisions/219-lum-834-connector-enabled-and-field-presence.md) and [ADR 220](../decisions/220-lum-849-autonomy-surface.md).

## Security

* **A saved secret is never shown again.** The server stores ciphertext (Fernet, key from `LUMOGIS_CREDENTIAL_KEY[S]`) and a key fingerprint (`key_version`). No endpoint returns the decrypted value.
* **Per-person isolation.** Rows are keyed by `(user_id, connector)`; IMAP mailboxes and calendars also carry an `instance`, so one person can hold several. Each person's calls see only their own rows; only admins can reach another person's rows, and every such call is audited.
* **Audit.** Every save and delete writes a row to `audit_log` (`__connector_credential__.put` / `.deleted`) with the actor (`self` or `admin:<id>`) and the `key_version`. Read-only diagnostics are not audited.
* **A service Lumogis no longer knows.** If a service is removed from Lumogis but a row remains, Lumogis Web does not list it. The API can still delete it, and a save for an unknown service is refused with `unknown_connector` (see the API reference below).

## Key rotation (operators)

Admins can see which key each saved row was encrypted with in **Settings → Diagnostics** (turn on **Show developer tools** at the foot of the Settings menu first): the current key fingerprint and a row count per `key_version`. The same data comes from
`GET /api/v1/admin/diagnostics/credential-key-fingerprint`, which is also useful from the command line:

```bash
curl -s -H "Authorization: Bearer $ADMIN_BEARER" \
  https://lumogis.example/api/v1/admin/diagnostics/credential-key-fingerprint
# {
#   "current_key_version": 1234567890,
#   "rows_by_key_version": { "1234567890": 4, "3735928559": 2 }
# }
```

This endpoint never returns ciphertext, plaintext, or key bytes —
only the integer fingerprints (`SHA256(key)[:4]` as an unsigned
32-bit int) and counts.

To actually re-encrypt older rows to the current primary key,
operators run the dedicated rotation script:

```bash
docker compose exec orchestrator python -m scripts.rotate_credential_key
# rotated=2 skipped=4 failed=0
```

`LUMOGIS_CREDENTIAL_KEYS` (CSV, newest first) is the rotation
substrate: prepend a freshly-generated key, restart the
orchestrator, then run the script. See
`docs/decisions/018-per-user-connector-credentials.md` §"Operator
key rotation" for the full sequence.

## API reference (operators)

All routes require an authenticated session; mutating verbs
additionally require either a same-origin browser request OR a
bearer token (CSRF rules in `orchestrator/csrf.py` apply).

### User-facing — `/api/v1/me/connector-credentials`

| Verb     | Path             | Notes |
|----------|------------------|-------|
| `GET`    | `""`             | List my rows (metadata only). |
| `GET`    | `/registry`      | List registered connector ids + descriptions. |
| `GET`    | `/{connector}`   | Read one row's metadata. |
| `PUT`    | `/{connector}`   | Create or replace; body is `{"payload": {...}}`. |
| `DELETE` | `/{connector}`   | Remove the row (idempotent: 404 when missing). |

**Multi-instance connectors (IMAP):** append `?instance={source_id}` on
GET/PUT/DELETE for the `imap` connector after registering the mailbox
via `POST /me/email-sources` — see
[`174-email-imap-signal-source.md`](../decisions/174-email-imap-signal-source.md).

### Admin — `/api/v1/admin/users/{user_id}/connector-credentials`

Same four CRUD verbs as above, but operating on another user's
rows. `actor` becomes `admin:<caller-id>` so the audit trail
distinguishes operator interventions from self-service.

### Admin diagnostics — `/api/v1/admin/diagnostics`

| Verb  | Path                                | Notes |
|-------|-------------------------------------|-------|
| `GET` | `/credential-key-fingerprint`       | Current key fingerprint + per-`key_version` row counts. |

## Error codes

Server responses use a small, frozen vocabulary inside the
`detail.code` field. Lumogis Web maps them to friendly messages;
clients should do the same.

| Code                        | HTTP | Meaning |
|-----------------------------|------|---------|
| `bad_connector_id`          | 400  | Connector id failed format check (`^[a-z0-9_]{1,64}$`). |
| `unknown_connector`         | 422  | Format is fine but the connector is not in the canonical `CONNECTORS` mapping in `orchestrator/connectors/registry.py`. PUT only. |
| `connector_not_configured`  | 404  | No row exists for `(user_id, connector)`. |
| `credential_unavailable`    | 503  | The server can't seal/decrypt right now (key issue). Operator-actionable. |
| `user_not_found`            | 404  | Admin route given a `user_id` that doesn't exist. |

PUT bodies that fail Pydantic validation (non-object payload,
empty payload, payload >64 KiB) come back as standard FastAPI 422
responses; Lumogis Web shows a generic *"object required,
non-empty, ≤ 64 KiB"* message in that case.

## Out of scope

Not addressed here (and intentionally not in Lumogis Web):

* No secret-reveal / "show plaintext" endpoint.
* No HTTP rotation trigger — rotation stays operator-driven via
  `python -m scripts.rotate_credential_key`.
* No way to read a saved value back, for anyone. To change a secret,
  save a new one.
