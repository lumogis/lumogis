# ADR-142: Native Core household auth on loopback — LUM-473 Chunk A (as-shipped)

**Status:** Finalised

**Created:** 2026-06-29

**Last updated:** 2026-06-29

**Decided by:** as-shipped implementation (retrospective after branch verify + merge to `dev`)

**Finalised by:** retrospective 2026-06-29 (Composer)

**Implementation:** LUM-473 (verified on feature branch; merged to `dev` at `294b069ce`)

**Linear:** LUM-473 — **In Review** (Chunk A on `dev`; Chunk B LAN/Caddy/DNS-01 open, blocked by LUM-508)

**Extends:** [ADR-112](112-lum-334-household-rbac-chunk-a.md) (LUM-334 RBAC); LUM-466 debundle delivery model

## Context

Outside Docker, Core can run **single-user, loopback-only**: with `AUTH_ENABLED=false` and uvicorn bound to `127.0.0.1`. LUM-473 programmes **household exposure** — multi-user auth plus eventual LAN reachability with real TLS / TLS. **Chunk A** delivers the auth half **on loopback only**, opt-in, so a non-Docker Core can run authenticated multi-user without Mac/Windows hardware or operated DNS.

Work was planned, verified on `origin/claude/lum-473-native-core-multiuser-lan-bind`, then merged to `dev` on 2026-06-29. This ADR finalises **Chunk A only**. The programme draft ADR (`native-core-household-exposure`) remains **Draft** until Chunk B (Caddy, DNS-01, `{household}.homes.lumogis.app`) lands.

## Decision

**Ship opt-in household sharing for a non-Docker Core that flips Core to `AUTH_ENABLED=true` on loopback, with secrets provisioning, bootstrap admin seeding, and a Core boot guard that refuses non-loopback bind without auth.**

Concrete as-built surface:

- **Enable flow (non-Docker Core):**
  - `SharingState` (`Off` / `Pending` / `On`) — commit-after-verify: `On` only after a healthy auth boot proves admin seeding.
  - On enable: mint `AUTH_SECRET`, Fernet `LUMOGIS_CREDENTIAL_KEY`, bootstrap admin email/password (password held in memory only while `Pending`).
  - First-enable flow in the UI, with tests.
  - Default-user remap target respects `INBOX_OWNER` when set (`db_default_user_remap` path).
- **Core (`orchestrator/main.py`):**
  - `_bind_host_is_loopback()` + lifespan guard: if `LUMOGIS_BIND_HOST` is non-loopback and `AUTH_ENABLED=false`, refuse boot (dormant on default loopback/Docker; active for Chunk B).
  - Docker no-regression: unset `LUMOGIS_BIND_HOST` + auth off still boots.

**Explicit non-goals (Chunk A):** LAN bind, Caddy sidecar, DNS-01, operated household name, DDNS, relay integration. Core **stays** on `127.0.0.1`.

## Alternatives considered

- **Enable auth without commit-after-verify:** rejected — persisted `On` with failed bootstrap bricks the install (`AUTH_ENABLED=true`, empty users).
- **Bind Core to LAN directly in Chunk A:** rejected — programme ADR keeps Core loopback; Caddy terminates TLS in Chunk B.
- **Defer exposure guard to Chunk B:** rejected — guard ships dormant now so Chunk B cannot accidentally expose unauthenticated Core.

## Consequences

**Easier:**

- A non-Docker Core can run LUM-334 multi-user auth locally without cloud DNS.
- Chunk B inherits mandatory-auth invariant before any LAN exposure work.

**Harder:**

- On-state owner-UUID / ingest watcher wiring is a graceful no-op residual (plan deviation).

**Future chunks must know:**

- **Chunk B**: Caddy + DNS-01 + operated zone — **blocked by LUM-508**.
- **LUM-548:** bootstrap password transport hardening.
- Programme name+cert identity is location-independent for future relay (LUM-506) — see draft programme ADR.

## Revisit conditions

- Operator Cloudflare LE staging cert proof + LUM-508 merge → unblock Chunk B.
- If On-state ingest owner resolution becomes user-visible gap → dedicated LUM child.
- If non-loopback guard needs hostname allowlist beyond loopback/private/link-local → revisit with LUM-331 Caddy pattern.

## Linear linkage (Product OS)

- **LUM-473** — recommend a tracker comment with merge SHA `294b069ce`, ADR-142 link, test summary; **keep In Review** until Chunk B closes programme scope.

## Testing retrospective

| Item | Detail |
| --- | --- |
| Tests added/changed | `test_auth_phase1.py` (exposure guard), `test_default_user_remap_target.py`, `householdSharing.test.ts`, Rust unit tests in `sharing.rs` |
| Commands | `.venv/bin/python -m pytest orchestrator/tests/test_auth_phase1.py orchestrator/tests/test_default_user_remap_target.py` (84 passed); `orchestrator/tests/integration/test_two_user_isolation.py` (7 passed); live `lumogis-test` stack `/healthz` on `:8000` |
| Full orchestrator | 836 passed, 1 failed (`test_check_coverage_matrix_script.py` — pre-existing matrix drift, unrelated to LUM-473), 25 skipped |
| Gaps | LUM-307 full-stack integration CI-gated on branch; Rust integration not run locally (CI gate); coverage matrix rows deferred to dev-merge |
| Follow-ups | Chunk B integration; LUM-548 transport; wire On-state owner-UUID resolution |
| Docs | Reference manual refresh deferred (plan Step 7a); matrix audit at merge time |

## Status history

- 2026-06-29: Finalised by retrospective (Chunk A merged to `dev` at `294b069ce`).
- 2026-11-10: public-boundary wording (LUM-898).
- 2026-12-07: public-boundary wording (LUM-1065)
- 2026-12-07: References reworded for the public tree (no change to the decision).
