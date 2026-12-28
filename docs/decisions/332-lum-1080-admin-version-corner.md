# ADR-332: Admins see the Lumogis version in the shell, with a mark when a newer release is out

**Status:** Finalised
**Created:** 2026-12-10
**Last updated:** 2026-12-10
**Decided by:** planning (claude-opus-5-5) with Thomas's answers to six questions, confirmed by plan review and implementation
**Finalised by:** verification 2026-12-10 (claude-opus-5-5)

**Linear:** LUM-1080

**Amends:** [ADR 147](147-lum-524-admin-update-banner.md) (the Software updates card; its "tab-local visibility" limitation and its stack-status gate)

## Context

[ADR 123](123-lum-187-update-mechanism.md) added `GET /api/v1/admin/diagnostics/update-status`: admin-only, fail-soft, and caching the GitHub answer in-process for an hour. [ADR 147](147-lum-524-admin-update-banner.md) shows its answer as a Software updates card on **Settings → Health and backups** and records that this visibility is tab-local: an admin who never opens that page never learns a newer release is out. It named an app-wide admin surface as the follow-up. Admins also had no place in the app that shows which version is running.

## Decision

1. **Desktop:** for an admin, a muted line **Lumogis v{version}** sits at the foot of the sidebar, under the account row. When the server has checked and found a newer release (`checked && update_available`), a red alert icon follows the text. Clicking the line opens a popover. Collapsed, the sidebar shows an info icon with a tooltip naming the version and, when an update is out, a red dot; it opens the same popover.
2. **Popover:** with an update out it names the new version ("Lumogis 0.18.0 is out", or "A newer Lumogis is out" when the server names none), says which version is running, links **What's new** to the release page and **How to update** to `/settings/health`. With no update it says "This is the latest version." When the check is off, failed, or could not compare versions (`checked` false or `error` set), it shows the version only and makes no claim about updates; the error text is never shown.
3. **Phone:** no version line. When an update is out, a red dot sits on the **More** tab (or on **Settings** when there is no More tab), and the tab's accessible name ends in "update available". It shares one dot with the Approvals "waiting" dot and turns it red.
4. **One query:** `useAdminUpdateStatus()` in `clients/lumogis-web/src/api/adminUpdateStatus.ts` is the single client entry point for update status, used by the shell and the Health card under one query key (`["admin", "update-status"]`): one request per admin browser per hour, no focus refetch, no retry. It is enabled only when the signed-in user is an admin, and it returns no data for anyone else, including an admin demoted during the session whose cached answer is still in the query cache. Members' browsers never send the request.
5. **The Health card no longer waits for stack-status** before asking (amends ADR 147's gate). The card still renders only once stack-status has loaded.
6. **Dismiss on the Health card does not clear the shell mark.** The mark stays until the server runs the new release; Dismiss hides only that page's notice.
7. **Release links are checked:** the release URL becomes a link only when it parses as an `https:` URL; it opens in a new tab with `rel="noopener noreferrer"`.
8. **A failed request shows nothing:** no line, no dot, no error, no retry. The Health card keeps its own error copy.
9. No backend change. The role check in the client avoids a request a member's browser would have no use for; the server's admin check is still the boundary.

## Alternatives Considered

- **A banner across the top of the app for admins:** louder than one line warrants for a non-blocking, informational state, and it would sit beside the existing shell notices.
- **A version line on phones too** (in the More sheet or the Settings footer): rejected by Thomas; the dot is enough to send the admin to a desktop.
- **Let the Health card's Dismiss clear the mark:** rejected by Thomas; the mark should stay until the server is updated.
- **A second `useQuery` in the shell:** two definitions of one query drift apart; one hook keeps the key and timings in one place.
- **Widen the shared `InfoTip` help popover:** it takes one docs link and no dot or tooltip; widening it for one caller would bloat a shared help primitive. The corner copies its trigger, content and link classes instead.

## Consequences

- An admin sees the running version and a newer release on every page, not only on the Health page. ADR 147's "tab-local" limitation no longer holds.
- GitHub-facing traffic is unchanged: one request per admin browser per hour reaches Core, which still caches GitHub for an hour.
- Any future client consumer of update status (for example a notification inbox) must use `useAdminUpdateStatus()`, not a new query. `hasUpdate()` is the single client rule for the red mark; the Health card keeps its own dismissal-aware rule.
- The browser tests stub the endpoint to show the red mark; whether the running version is really behind GitHub is server logic covered by the orchestrator's update-check tests.
- The member branch of the browser test (no line, no request) runs only when the smoke account is a member; the CI stack's smoke account is the admin, so that rule is proven by the unit tests of the hook.

## Revisit conditions

- If a notification inbox ships a general admin-alert surface, route update availability through it and decide whether the corner keeps its mark.
- If `UpdateStatusResponse` gains a severity (for example a security release), revisit the mark's tone and whether phones should say more than a dot.
- If members should see the version (for support conversations), add it without the update mark.

## Status history

- 2026-12-10: Decided in planning (six questions answered by Thomas).
- 2026-12-10: Finalised by verification — implementation confirmed decision (Vitest for the hook, helpers, corner and phone dot; browser test written for desktop and phone).
