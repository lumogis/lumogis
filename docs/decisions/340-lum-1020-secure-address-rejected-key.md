# ADR-340: Secure address: a rejected key re-registers once, and the owed delete runs under the progress lock

**Status:** Finalised
**Created:** 2026-12-14
**Last updated:** 2026-12-14
**Decided by:** exploration (claude-opus-5-5); wording revised in plan review (round 1)
**Finalised by:** verification 2026-12-14 (claude-opus-5-5)

**Builds on:** [ADR 115](115-lum-521-operated-household-cert-dns01.md) (the name service and its key), [ADR 145](145-lumogis-cloud-home-dns-hardening-lum508-deploy-ci.md) (name-service hardening), [ADR 275](275-lum-996-secure-address-release.md) (secure address in the release install)

**Linear:** LUM-1020 (parent LUM-331)

## Context

Turning the secure address on runs four steps against the name service: register, publish the A record, read the certificate budget, then apply the Caddy block. A 401 means the name service no longer accepts Core's key. Core handled that 401 only when publishing the A record. A 401 at the budget check became the sticky "registration refused", which neither Retry nor the 10-minute job clears, so the address stayed broken until the daily heartbeat (up to 24 hours).

Core can cause this itself. Turning off reloads Caddy and then sends the owed delete to the name service, outside the lock that serialises the turn-on sequence and the jobs. A quick off-then-on lets the new turn-on publish the A record with the old key just before the late delete removes the record and revokes the key. The name service accepts a delete only with the household's current key, which Core still holds after a quick Turn on. Once it has accepted it, the delete deliberately revokes whatever key the household holds by then, and the store has no compare-and-set, so the ordering has to come from Core. A second computer running a cloned workspace also invalidates the key when it registers, with the same result.

## Decision

A 401 from any name-service call in the turn-on sequence triggers one re-registration in that run. Core then continues from the A record (republish, budget check, Caddy block). A second 401 in the same run records "registration refused" as before, so a key the service keeps refusing never loops. The owed delete after Turn off runs under the same progress lock as the turn-on sequence and the jobs, re-reads the state under it, and skips the delete when the address is on again. When a delete does go out, Core forgets exactly the key it deleted (matched on the key, not on the action counter), so the next run registers fresh instead of finding a dead key by a 401. The name service is unchanged.

## Alternatives Considered

- **A second inline 401 handler at the budget check only.** Rejected: it duplicates the A-record step and its "the name is new" rules.
- **Dropping the stored key on every turn-on while a delete is owed.** Rejected: it costs a rate-limited registration on every quick off-then-on, and it only narrows the race. The service's delete still revokes the fresh key if it authenticated first.
- **Making the Turn-on request wait for the owed delete.** Rejected: it blocks the admin's request for up to about a minute and would run network calls under the state lock.
- **Ordering the delete and the registration in the name service.** Rejected for this fix: it needs a change to the deployed service and a stronger store, does nothing for the cloned-workspace case, and Core can remove its own overlap alone.

## Consequences

- Retry and the 10-minute job now repair a key the service no longer accepts. The household no longer waits for the daily heartbeat.
- Core's own late delete can no longer revoke the key of a turn-on that follows it.
- A turn-on that follows a Turn off by a few seconds may wait for one name-service call before it starts: usually under a second, longer only when the name service is slow, and never more than the two-minute wait every turn-on already has. The Caddy reload stays outside the lock.
- If the owed delete cannot get the lock within those two minutes, Core logs a warning and the 10-minute job sends the delete later.
- After a re-registration, the card may show "the name is new" for up to 35 minutes. This is correct when the delete removed the record, and was already the behaviour of the A-record path.
- The daily heartbeat keeps its own 401 handling for a site that is already applied, where the turn-on sequence makes no name-service call. On that path a run makes at most two registrations before the error is sticky.
- A Turn off during the re-registration drops the new key, as for any reply after Turn off. The name service then keeps that registration and the A record published earlier in the run until the next Turn on replaces them. This was already true of the A-record path.
- The progress lock is a single-process lock. This holds because Core refuses to start with more than one worker.

## Implementation notes

- `orchestrator/services/home_dns/service.py`: `_publish_and_apply` holds the A record, budget and Caddy steps; `_advance_inner` wraps it in the one 401 handler. `after_disable` reloads Caddy, then calls `_deregister_locked` under `_progress_lock_or_warn`, the one timed acquire that `_advance` and `refresh_when_free` also use. Functions named `*_locked` expect the caller to hold `_progress_lock`.
- Tests: `orchestrator/tests/test_home_dns_service.py` (the 401 at the budget check, both orders of Turn off and Turn on, a lost delete reply, the lock timeout, the key-matched clear, and the bounds on the turn-on and heartbeat paths).

## Revisit conditions

- Core runs more than one process or worker. The module-level progress lock then stops serialising the owed delete against a turn-on.
- The name service gains a delete scoped to one key, or a compare-and-set registry (for example a Durable Object). Then the service could reject a stale delete itself, and the Core-side ordering could be simplified.
- A new name-service call is added to the turn-on sequence outside the step that is re-run after a re-registration.

## Status history

- 2026-12-14: Draft created in exploration
- 2026-12-14: Revised during plan review, round 1: the Context now says the name service accepts a delete only with the current key (a stale key changes nothing), and the Consequences no longer promise a 10-second bound on the wait. The decision is unchanged.
- 2026-12-14: Finalised by verification — implementation confirmed decision. Consequences added for the lock timeout, the heartbeat path and a Turn off during the re-registration, all as planned.
