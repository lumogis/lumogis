# ADR-145: lumogis-cloud home-dns credential hardening + LUM-508 deploy CI

**Status:** Finalised

**Created:** 2026-06-29

**Last updated:** 2026-06-29

**Decided by:** as-shipped implementation (retrospective)

**Finalised by:** retrospective 2026-06-29 (Composer)

**Plan:** none — shipped on a household-launch branch without a separate verification for this slice

**Builds on:** [ADR-115](115-lum-521-operated-household-cert-dns01.md) (LUM-521 Worker), operated-services boundary (lumogis-cloud)

**Linear:** LUM-521, LUM-508

## Context

After LUM-521 landed the home-dns Worker on `lumogis-cloud` @ `86bceef`, a review pass (`318478a`) and a CI completion commit (`be00f0f`) on a household-launch branch hardened credential rotation against KV partial-failure lockout and finished the **LUM-508** deploy-workflow slice (concurrency + README contract). This retro records that as-built state before LUM-473 Chunk B consumes the Worker API.

## Decision

**Home-dns credential paths (extends ADR-115):**

- **`POST /register`** and **`POST /rotate`** persist the **new** bearer reverse-index (`tok:`) and household record **before** revoking the old index — a single KV failure mid-update must not strand the household without a working bearer during ACME renewal.
- **`registrationSecretOk`** uses **constant-time** comparison (anti-spam boundary, consistency with bearer/PoP paths).
- **Bearer middleware** rejects tokens longer than **256** characters before hashing.
- **`POST /rotate`** requires decoded Ed25519 pubkey length **32** bytes.

**LUM-508 deploy CI (partial — relay/registry still design-gated):**

- Path-filtered GitHub Actions workflows per service run **typecheck + vitest** on PR and on `main` push; **`wrangler deploy`** runs only on **`main`** push after tests pass.
- **`concurrency`** groups per service+ref cancel stale PR jobs but **do not** cancel in-flight **`main`** deploys.
- **Secrets:** runtime Worker secrets via **`wrangler secret put`**; CI uses **`CLOUDFLARE_API_TOKEN`** in GitHub Actions only.

**Repo evidence:** `github.com/lumogis/lumogis-cloud` **`main` @ `5a54258`** (2026-06-29).

## Alternatives considered

- **Delete-old-bearer-first rotation** — rejected: KV partial failure locks household out (review C-1/C-2).
- **Plain string compare for registration secret** — rejected for consistency with other constant-time paths.
- **Cancel-in-progress main deploys on rapid merges** — rejected: risks half-deployed Worker revision.

## Consequences

- **Easier:** Safer credential lifecycle for box-side LUM-473 consumer; CI behaviour documented and guarded against double-deploy races.
- **Harder / cost:** May leave harmless dangling `tok:` entries until GC; KV register throttle remains eventually consistent (documented).
- **Future chunks must know:** Operator LE-staging proof (RUNBOOK §6) and LUM-522/LUM-523 provisioning still block production; entitlement-issuer business logic remains LUM-263.

## Testing retrospective

- **`npm test`** @ repo root: **29/29** (home-dns **25**, entitlement-issuer **4**); **`npm run typecheck`** clean (2026-06-29, pre-merge on a household-launch branch).

## Revisit conditions

- Adopt Cloudflare Rate Limiting binding if KV throttle abuse appears in production.
- Split concurrency groups if staging/prod Workers deploy from the same workflow.

## Status history

- 2026-06-29: Finalised by retrospective — merged a household-launch branch → `lumogis-cloud` `main` @ `5a54258`.
- 2026-12-07: public-boundary wording (LUM-1065)
- 2026-12-07: References reworded for the public tree (no change to the decision).
