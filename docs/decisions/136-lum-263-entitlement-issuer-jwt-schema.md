# ADR-136: LUM-263 — lumogis-cloud entitlement issuer (Coding Graph / Household Graph JWT)

**Status:** Finalised — **amended 2026-11-07 by [ADR 229](229-lum-855-kg-agpl-relicence.md):** the graph SKUs are retired. `ISSUABLE_ENTITLEMENTS` becomes `[]`, so no licence can be issued until a real SKU exists; `coding_graph` and `household_graph` stay in `ALL_KNOWN_ENTITLEMENTS` so already-issued JWTs keep validating. The `plan: one_off` freeze recorded here **holds** — it is not widened
**Created:** 2026-06-25
**Last updated:** 2026-06-25
**Decided by:** verification (LUM-263)
**Linear:** LUM-263 (child of LUM-260)
**Repo:** `lumogis-cloud/services/entitlement-issuer/` @ verification 2026-06-25
**Related:** [ADR-101](101-lum-442-commercialisation-ecosystem-model.md) §9, LUM-260 exploration

## Context

Commercial packaging splits graph access into **Coding Graph** (`coding_graph`) and **Household Graph** (`household_graph`) on the ADR-101 JWS entitlement rail. Purchases must produce offline-verifiable licences without placing signing keys in the application repository.

## Decision

Ship the **lumogis-cloud entitlement issuer** Worker:

| Route | Purpose |
| --- | --- |
| `POST /stripe/webhook` | `checkout.session.completed` → issue JWT (Ed25519 JWS) |
| `POST /api/license/issue` | Admin/manual issue (`ADMIN_API_TOKEN`) |
| `GET /api/license/validate` | Online revocation + expiry (no `instance_id` in public response) |
| `POST /api/license/revoke` | Admin revoke by `jti` |
| `GET /.well-known/jwks.json` | Public verify keys |

**JWT claims (v1):** `jti`, `instance_id`, `plan: one_off`, `entitlements[]` (`coding_graph` \| `household_graph`), `iat`, `exp`, `kid`.

**Stripe:** two Price IDs → one entitlement each; unknown price / multi-line-item → `stripe_event_failures` + HTTP 200 (no retry storm); API/signing failures → 500.

**Storage:** D1 (`issued_licences`, `revoked_jti`, `customer_instances`, `stripe_event_failures`); KV idempotency (7d TTL) + D1 `stripe_event_id` UNIQUE backstop.

Private signing material stays in Wrangler secrets only.

## Out of scope (this ADR)

- LUM-262 runtime gates in `lumogis-graph`
- LUM-96 Core offline verifier in the application repository
- LUM-271/LUM-265 storefront / Stripe product creation
- LUM-510 production key ceremony

## Consequences

**Easier:** Frozen `coding_graph` / `household_graph` claim enum; consumers can implement offline verify via JWKS.

**Harder:** Dual purchase = two JWTs; LUM-262 must union entitlements (FP-LUM-263-06).

## Status history

- 2026-06-25: Finalised by verification — implementation in `lumogis-cloud` @ main; 27 issuer vitest + monorepo green.
- 2026-12-07: public-boundary wording (LUM-1065)
- 2026-12-07: References reworded for the public tree (no change to the decision).
- 2026-12-08: References reworded for the public tree (no change to the decision).
