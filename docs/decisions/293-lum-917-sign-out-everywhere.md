# ADR-293: Sign out everywhere in Lumogis Web, ending Web Push and live streams on every device
**Status:** Finalised
**Created:** 2026-11-24
**Last updated:** 2026-11-24 (finalised by /verify-plan --headless)
**Decided by:** claude-opus-5-5 (/explore --headless LUM-917; revised in /review-plan --arbitrate R1); finalised by /verify-plan --headless
**Linear:** [LUM-917](https://linear.app/lumogis/issue/LUM-917/add-a-sign-out-everywhere-control-to-lumogis-web) (parent LUM-913, security audit #2 residual)
**Builds on:** ADR 243 (LUM-885, one revocation door), ADR 242 (LUM-886, Web sign-out wipe), ADR 252 (LUM-896, refresh races)
**Plan:** `.cursor/plans/LUM-917-sign-out-everywhere.plan.md`
**Exploration:** `.cursor/explorations/LUM-917-sign_out_everywhere.md`
**Draft mirror:** `.cursor/adrs/LUM-917-sign_out_everywhere.md`

## Context

`POST /api/v1/me/logout-all` has existed since LUM-29, and since LUM-885 (ADR 243) it ends every credential a member holds: `token_version`, refresh sessions and MCP tokens, in one transaction. Lumogis Web has no control for it, so a member who fears a device is compromised cannot act from the UI (security audit #2 residual, LUM-913 → LUM-917). Exploring the issue found that the revocation leaves `webpush_subscriptions` untouched. The signed-out devices keep receiving notifications, and the LUM-648 "needs you" and morning-brief notifications carry email content. The LUM-993 Settings structure decides where account controls live.

## Decision

Add a **"Sign out everywhere"** section to **Settings → Profile** (`MeProfileView`), below Password. It uses the shared `PageSection`, `Button` and `AlertDialog` components. The confirmation says that every device including this one is signed out, that connected AI apps (MCP tokens, with the live count) lose access, and that browser notifications stop on every device. It also says that notifications sent to a phone app through ntfy keep coming (with the same text), and points to Settings → Notifications. Confirming calls `logout-all`. On 204 the tab sets the login flash and runs the normal `logout()` (the LUM-886 / ADR 242 wipe, push teardown, other-tab sign-out). On failure it shows an inline error and stays signed in. In Core, `revoke_credentials_in_transaction` gains an opt-in `revoke_push` flag that deletes the member's `webpush_subscriptions` rows in the same transaction. Only `revoke_all_credentials` (logout-all) turns it on, and every other caller keeps its push rows. After the commit, `finish_credential_revocation` also ends the member's open `/events` (SSE) streams for **every** revocation, not only logout-all. A stream checks the token only when it opens, and every caller bumps `token_version`, so every access token the member holds is already dead. Closing the stream makes its reconnect meet that check. ntfy is not revoked: the topic is the member's own subscription on an ntfy server, not a device handle Lumogis holds.

## Alternatives Considered

See `.cursor/explorations/LUM-917-sign_out_everywhere.md`.

- **UI only:** rejected. Email-bearing notifications would keep reaching the device the member meant to cut off.
- **A full "Signed-in devices" page with per-device revoke:** deferred. It is 3–4× the work, and per-device revoke is not immediate until LUM-955.
- **A button on the Settings home Account card:** rejected. It is a cramped phone row with two adjacent red sign-out buttons and no room for the explanation.
- **Password re-entry before the action, or keeping this device signed in:** rejected. The action only takes access away and is recoverable, and `logout-all` revokes the whole account by design.

## Consequences

- Easier: a member has one plain button that ends sign-ins, AI-app access, browser notifications and open live connections on every device.
- Not closed: ntfy delivery to the member's phone app (same sender-and-subject text). The dialog says so; an option to also switch it off is Later in LUM-917. A notification already handed to the push executor, or already queued on a stream, is still delivered.
- Harder: after using it, the member must switch notifications on again on each device they keep. The confirmation says so.
- Every revocation (password change and reset, disable, role change, delete) now also ends the member's open live streams. A promoted member's tab reconnects after its next token refresh.
- Future chunks: a push subscription is now one of the kinds the single revocation door can end, and any new once-authenticated long-lived connection must be closed in `finish_credential_revocation` the same way as the streams. Any new per-device delivery channel must be added to `revoke_credentials_in_transaction` the same way. Whether password change (all paths) and disable also set `revoke_push` is open (Later in LUM-913). A device list (Later in LUM-917) can reuse this section's dialog. LUM-188's "Delete my account" gets its own Profile section below.

## Revisit conditions

- LUM-955 lands (sid family check on by default): per-device sign-out becomes immediate, so revisit the "Signed-in devices" list.
- Push gains another channel (native app tokens, LUM-198 messaging channels): add it to the same flag or a sibling.
- Users report that losing notifications after "Sign out everywhere" is a surprise worth a choice: consider keeping this device's subscription.

## Implementation notes

- **Core:** `services/webpush.py` `delete_all_for_user_in_transaction(user_id) -> int` (one parameterised `DELETE … WHERE user_id = %s RETURNING id`, `# SCOPE-EXEMPT:`, thread-affine store, LUM-816). `services/users.py`: `CredentialRevocation.push_subscriptions_removed`, `revoke_credentials_in_transaction(revoke_push=False)` (push is the last step, after the `token_version` bump, MCP, sessions and invites), `revoke_all_credentials(revoke_push=True)`. `finish_credential_revocation` calls `routes.events.close_streams_for_user` right after the `tv` cache (its own `try`, count-only INFO log) and logs the removed push count last (count only, no user id, no endpoint). `routes/events.py`: `_STREAM_CLOSE` sentinel, `_offer_close` (on a full queue it drops the oldest item), `close_streams_for_user`; `generate()` ends on the sentinel and its `finally` removes the connection. No route, schema, env or OpenAPI change.
- **Web:** `features/me/SignOutEverywhereSection.tsx` (mounted by `MeProfileView` after Password), `api/passwordManagement.ts` `signOutEverywhere`, `features/me/mcpTokenDisplay.ts` `signOutEverywhereConsequence`, `copy/help.ts` `help.profile.signOutEverywhere`. One refinement during implementation: the "sign-in is off" copy is shown only for a 503 whose detail names `AUTH_ENABLED` (the route's own answer), because a 503 can also mean every database connection is busy (LUM-816), where nothing was revoked; that case gets the "Nothing was changed. Try again." copy.
- **Proven at finalisation:** `make test` (tier-1 test-env, 8831 passed), the live Postgres file (tier 2, 16 passed, 0 skipped, including L4 and L6d), Vitest 2783 passed, `npm run lint`, `npm run build`. The two Playwright open-and-cancel cases were not run (no signed-in stack built from the branch); they run in `web-e2e.yml` on the next `dev` push.

## Status history
- 2026-11-24: Draft created by /explore
- 2026-11-24: Revised during /review-plan --arbitrate R1. The title and Decision said notifications stop on every device. That was false for ntfy, which carries the same text, and for an already-open `/events` stream, which was never re-checked after it opened (critique R1, D5). The Decision now ends the member's live streams after every revocation and names the ntfy exception. Push removal stays logout-all only.
- 2026-11-24: Finalised by /verify-plan --headless — implementation confirmed the decision; implementation notes added. One detail refined: only the route's own auth-off 503 gets the "sign-in is off" copy.
