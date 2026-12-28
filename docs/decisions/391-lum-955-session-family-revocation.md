# ADR-391: An access token ends with its sign-in, checked by refresh family

**Status:** Finalised
**Created:** 2026-12-23
**Last updated:** 2026-12-23
**Decided by:** as-shipped implementation (retrospective)
**Finalised by:** retrospective 2026-12-23 (claude-opus-5-6)
**Linear:** LUM-955
**Amends:** ADR 050 (points 1 to 4) and ADR 252 (locks taken by logout and single-session revoke; the two-tab case)

## Context
ADR 050 added a per-request check of the session row an access token names, off by default. It could not be turned on: every refresh replaces that row, so a refresh in one browser tab would have signed the other tabs out.

## Decision
The check asks whether the token's refresh family still has a live row, and is on by default (`LUMOGIS_REQUIRE_SID_REVOCATION_CHECK=false` restores the old behaviour).

- One refresh family is one sign-in on one device. Sign-out, a device revoke and refresh-token reuse end the whole family through one helper, which locks `users` before `auth_sessions`.
- Core caches verdicts for 30 s by default. Each entry also holds the family, so a revoke drops the whole family. A verdict is not stored if anything was invalidated during its lookup.
- The graph service applies the same check without a cache.
- Lumogis Web's tabs take turns to refresh, using Web Locks.
- The check fails closed. When the session or token version lookup fails, Core refuses the request with 503 `auth check unavailable`, for the API and for `/mcp`, and caches nothing. It no longer answers 401, which means "signed out".
- In Lumogis Web only a 401 signs a member out. A 5xx or no answer, from the member lookup or the refresh, keeps the session. A page opened during an outage waits and asks again. When this shipped, one 503 counted as an answer: the refresh reply with sign-in turned off. [ADR 383](383-lum-31-always-require-sign-in.md) has since made sign-in permanent, so Core no longer gives that reply.

## Alternatives considered
- **Keep checking the exact row:** not chosen; it signs out the other tabs on each refresh.
- **Answering 401 when the lookup fails:** shipped first and dropped; the web app then showed the sign-in page during a short outage.
- **An index on live rows:** not chosen; a family of 35,000 rows took 5 ms per lookup.

## Consequences
**Easier:** a revoked device loses access on its next request to the server that did the revoke, and tabs refresh side by side.
**Harder:** Web Locks exist only on HTTPS and localhost. On a plain `http://` address, tabs refreshing at the same moment can still sign each other out. Ending one session does not close an `/events` stream it already has open.
**Now possible:** ADR 293 waited for this before revisiting a "Signed-in devices" list with per-device sign-out. That condition is met.
**Future work must know:** any new path that ends a session must end its family, and lock `users` first.

## Revisit conditions
- Several tabs on plain `http://` addresses must be supported.
- A device revoke must also close open event streams.
- The leftovers of the mode without sign-in are deleted (LUM-1134): the web client's exception for that refresh reply goes with them.
- The family lookup becomes visible in request latency.

## Tracker linkage
- LUM-955.

## Testing retrospective
- Covered by `test_sid_family_check_lum955.py`, live Postgres cases in `test_account_state_cascade_live.py`, the web client tests and the graph service's token tests. A review made the token version lookup fail on all 352 routes that need sign-in and on `/mcp`: all refused. Live browser specs were not run.

## Status history
- 2026-12-23: Finalised by retrospective, after the code was merged. There was no written plan.

## Amendments

* **2026-12-23:** The 503 covers the sign-in and token version lookups. An `lmcp_` token lookup that fails (AI apps and phone keys) still answers 401.
