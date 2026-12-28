# ADR-445: A Home Screen app has its own sign-in, and a sign-in can end with the browser

**Status:** Finalised
**Created:** 2026-12-27
**Last updated:** 2026-12-27
**Decided by:** Thomas (the repair and the checkbox); design by planning and plan review (claude-opus-5-6), with a review by a second model (Claude Sonnet)
**Finalised by:** verification 2026-12-27 (claude-opus-5-6)
**Linear:** LUM-1215
**Amends:** ADR 041 (refresh cookie and rotation)

## Context
Adding a web page to the iPhone's Home Screen copies the browser's cookies into the new app, once. The app and the browser then hold the same refresh token. Each renewal replaces it for one of them only, so when the other comes back with its old copy, Core sees a reused token and ends the sign-in for both.

## Decision
- A Home Screen app on iOS uses a sign-in only if it was made in the app itself; the app keeps a mark of its own for that, which browser tabs never write. Otherwise it does not use the cookie it was given. It shows the sign-in page once, and that sign-in is its own refresh family.
- Core's reuse detection is unchanged. No old token is accepted.
- The sign-in page has **Keep me signed in**, ticked by default. Unticked, the refresh cookie has no lifetime, so it ends with the browser, and the token itself lives at most 24 hours after its last renewal, for browsers that restore their session cookies. The choice is a signed claim in the refresh token and is carried through every renewal.

## Alternatives considered
- **Accept the previous token for a short time:** does not help; the browser's copy was over two hours old.
- **Refuse an old token without ending the family:** a stolen token would then stay in use unnoticed.
- **Let Core split the family when the app first starts:** saves one sign-in, but gives a thief who holds a token the same way to a sign-in of their own.
- **A database column for the choice:** needs a migration; the signed claim does the same.

## Consequences
- One sign-in is needed in the app after adding it. The install steps already say so.
- Every iOS app added before this change asks for the sign-in once, which separates it from the browser.
- An app and a browser that already share a sign-in are separated by that one sign-in; the browser may ask once too, because its old copy is already used.
- Until its first own sign-in the app does not send an unsent sign-out from before the update, because it cannot tell whose sign-in that would end.
- An unticked sign-in also ends after 24 hours with Lumogis closed when the browser stayed open. An open Lumogis page can renew it by itself, so there it may not end; signing out is the sure way on a shared computer.
- Checked on an iPhone with iOS 27 on 2026-12-28, with the app added from Chrome and from Safari: three separate sign-ins, all still valid after 20 minutes of use side by side, and signing out in one ends only that one. A deleted app's sign-in stays open until it expires, up to 30 days, unless the member uses "Sign out everywhere".
- Lumogis in the Dock on a Mac is not covered; it may have the same fault.

## Status history
- 2026-12-27: Draft created with the plan.
- 2026-12-27: Revised during plan review, round 1: the mark is written only inside the app, so nothing depends on which storage iOS copies.
- 2026-12-27: Finalised by verification; the implementation confirmed the decision.
- 2026-12-27: Amended after a review by a third model: an open Lumogis page can renew an unticked sign-in; the wording says so.
- 2026-12-28: Confirmed on a real iPhone.
