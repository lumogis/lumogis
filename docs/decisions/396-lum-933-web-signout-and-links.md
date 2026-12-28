# ADR-396: Sign-out asks about unsynced notes, restored tabs re-check, and push returns for the same member

**Status:** Finalised
**Created:** 2026-12-23
**Last updated:** 2026-12-23
**Decided by:** as-shipped implementation (retrospective)
**Finalised by:** retrospective 2026-12-23 (claude-opus-5-6)
**Linear:** LUM-933
**Amends:** ADR 242 (push at logout, push after sign-in, and tabs that miss the sign-out event)

## Context
ADR 242 made one module own what a sign-out clears. It left three gaps on shared devices: notes that exist only on the device were kept without a word, a tab restored from the browser's back/forward cache could show an ended session, and push stayed off after every logout.

## Decision
- With notes that exist only on this device, **Sign out** asks: sync, keep or discard. Without any, it is immediate.
- A tab that returns compares the shared sign-in marks with what it saw at sign-in. If its session ended, it hides the page and reloads. It wipes nothing, because the drafts may by then belong to the present member.
- Push subscriptions are deleted by endpoint, sent in the request body because the endpoint is a delivery secret.
- When the server confirms that delete at logout, the member's push choices are kept in this browser and used at the same member's next sign-in, if the browser still allows notifications. Any change by hand in Settings drops them. Logout, the next sign-in and a change in Settings stop a running restore first.
- In the same work: addresses supplied by a server are linked only when they are web addresses, source maps are not served, and an invite token leaves the address before it is checked.

## Alternatives considered
- **The endpoint in the address of the delete request:** not chosen; it would land in access logs.
- **Hidden source maps without deleting them:** not chosen; they would still be served to anyone guessing the name.

## Consequences
**Easier:** logging out no longer costs a member their notifications on their own device.
**Harder:** two rare cases leave notifications off: a slow restore with two tabs open, and a change to another browser, which drops this browser's saved choice.
**Future work must know:** "Sign out everywhere" and a password change do not ask about notes, and push stays off after them.

## Revisit conditions
- Either rare case is reported in practice.
- "Sign out everywhere" should ask about unsynced notes.

## Tracker linkage
- LUM-933. The live push test is still open there.

## Testing retrospective
- Web and server unit tests, and a back/forward cache check in a real browser. Not tested against a real push service.

## Status history
- 2026-12-23: Finalised by retrospective, after the code was merged. There was no written plan.
- 2026-12-23: Amended after a design review. A sign-out that Core does not receive (no connection, a timeout, a server error) no longer comes undone at the next page load: the browser keeps a pending mark (`lumogis:sign-out-pending`, no member data) and every refresh, in any tab, sends the sign-out first. While it cannot be sent, no session is restored. Signing in again (also by invite or first setup) drops the mark. Without browser storage nothing changes. Until Core is told, the sign-in stays valid on the server.
- 2026-12-23: Amended after a design review. A returning tab's reload still wiped the present member's drafts and push, because this tab's owner tag named the previous member. Before reloading, the tab now drops what is its own (the owner tag and its chat threads), so "it wipes nothing" holds after the reload too. A browser marker that does not name the member who signs in still wipes.
- 2026-12-23: Amended. The mark is now set as soon as Sign out is pressed, before the push teardown, so closing the tab during the teardown does not lose the sign-out. The teardown's own token renewal is the one refresh that does not send the sign-out first.
