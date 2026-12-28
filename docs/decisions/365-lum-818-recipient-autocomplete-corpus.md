# ADR-365: Recipient autocomplete draws only on mail the user sent or received, never on blind copies (LUM-818)

**Status:** Finalised
**Created:** 2026-08-14
**Last updated:** 2026-12-19
**Decided by:** plan and owner answers (LUM-818)
**Finalised by:** verification 2026-12-19 (claude-sonnet-5-5)
**Relates:** [ADR 164](164-lum-229-email-send-action-trust.md) (first-contact gate), [ADR 187](187-send-ux.md) (send UX), ADR 206 (core versus premium line)

ADR 206 is kept outside this repository. It says that all email features are free and part of the core.

## Context

The composer's To, Cc and Bcc fields were free text. The send gate treats an address as known only after the user has mailed or received from it, and `_ADDR_RE` accepts any `local@domain.tld`, so a mistyped address passes every check and is caught only by the first-contact confirm. The set of known correspondents was already assembled for that gate, but only as a yes/no membership test. Nothing could read it.

Migration 064 and the first-contact lookup both forbid `bcc_addrs` as an input, because querying it would turn the gate into a side channel over addresses the user kept private. Autocomplete is a worse case than the gate: the gate leaks one bit, while a dropdown prints the address on a screen that may be shared.

## Decision

Add `GET /api/v1/email/recipients?q=` and a service function `suggest_recipients(user_id, query, limit)` so an in-process caller can reuse the read path.

* **Corpus:** `signals.from_addr` together with `email_sent_log.to_addrs || cc_addrs`, scoped to the session user. **`bcc_addrs` is never read**, and a test seeds a Bcc-only recipient and asserts it never appears for any prefix.
* **Ranking:** addresses the user has written to, then everything else; `no-reply` style addresses sink but are not filtered, since some accept mail and hiding a demonstrated correspondent would be a quiet wrong answer; then recency, then frequency.
* **Display name** comes from received mail only. Sent-only contacts surface as a bare address.
* **Suppressed senders are excluded**, across all the user's mailboxes. The lookup **fails closed**: if it errors, nothing is suggested, unlike the ingest-time suppression check, which fails open. The mistakes differ: there, degrading hides wanted mail; here, degrading would offer a contact the user silenced.
* **Bounds:** a query under two characters is refused with 400, not answered with an empty list; `%` and `_` are escaped; results are capped; the route has its own rate bucket. The identity comes from the session and the route takes no `user_id` parameter.
* **A suggestion is a memory aid, never a validator.** It inserts the **bare addr-spec** (the backend rejects whitespace, so a display form would fail with a 422 at proposal create), writes nothing, and does not make an address a known contact, so the first-contact confirm still fires.
* The Bcc field autocompletes too. Because the corpus excludes blind copies, nothing previously blind-copied is offered back.

## Alternatives considered

* **Include `bcc_addrs` with a better UI warning:** rejected. The point of a blind copy is non-disclosure; a warning does not undo showing it.
* **Filter `no-reply` addresses out:** rejected; ranking them last stops newsletters burying people without hiding anyone the user mailed.
* **Fail open on the suppression lookup, as ingest does:** rejected for the reason above.
* **Provider address books (CardDAV, Graph, People):** out of scope; a new data category, a new OAuth scope and a different privacy decision.

## Consequences

* The dropdown can only ever show addresses the user could already scroll to in their own mail.
* The sent side has no display names and no index on `cc_addrs`; matching there is a bounded scan over the user's own sent mail. Acceptable at household scale; revisit with an index if a mailbox makes it slow.
* The service function is the seam for a later relationship-name resolver ("Mum").
