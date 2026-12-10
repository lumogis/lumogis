# ADR-328: The Capture page is called Notes, and member text says "note", not "capture"

**Status:** Finalised
**Created:** 2026-12-09
**Last updated:** 2026-12-09
**Decided by:** as-shipped implementation (retrospective); Thomas confirmed the rename on 2026-12-08
**Finalised by:** retrospective 2026-12-09 (claude-opus-5-5)
**Amends:** ADR 327 (the glossary entry *Note* now bans a word; ADR 327 shipped it with none) and ADR 326 (the page it describes is named Notes in the app)

**Linear:** LUM-977 (the capture redesign; the rename was confirmation 8 of step 2b)

## Context

ADR 326 replaced the Capture tabs (Compose, Inbox, Outbox, Archive) with a grid of notes and an editor that saves as you type. ADR 325 made every capture a note that chat can use. After those steps the page held notes and nothing else, yet the nav item and heading still said **Capture**. The glossary entry *Note* (ADR 327, LUM-1073) said so and banned no word, because the page name and the member-facing word would otherwise disagree.

Verification of step 2b listed the rename as an open confirmation (number 8). Thomas agreed on 2026-12-08, and it shipped on 2026-12-09 without a plan of its own, so this record is written after the fact.

## Decision

1. **The page is Notes.** The nav item and the page heading say **Notes**. The nav item keeps its key (`capture`) and its icon.
2. **The address stays `/capture`.** Existing links, bookmarks, the editor routes (`/capture/new`, `/capture/device/<id>`, `/capture/<id>`) and the manifest's share target (`/capture`, GET with `title`, `text`, `url`) keep working. The server API stays `/api/v1/captures`, and code, tables and audit action names keep the word *capture*.
3. **Member-facing text says *note*.** The glossary entry *Note* now bans `capture` / `captures` as a word in member copy (say "note" or "notes"). The vocabulary test enforces it over Lumogis Web's visible strings. The strings it caught were changed: the audit log's words for capture events, the Library's and What Lumogis knows empty states, the data check text and the older-notes discard dialog.
4. **The installed app's shortcut is New note.** The manifest shortcut is named **New note** (short name **Note**) and opens a blank note at `/capture/new`, not the notes grid.

## Alternatives considered

- **Move the page to `/notes`** (not chosen). It would break saved links and the Android share target already installed on phones, and would need a redirect for no member benefit. The address is not shown in the installed app.
- **Keep the name Capture** (not chosen). After ADR 325 and ADR 326 the page holds only notes, and "capture" as a noun is not a word members use.
- **Rename code, tables and API paths too** (not chosen). An internal rename would touch the API contract, migrations and every test, with no change a member can see.

## Consequences

- New member-facing copy about notes must say *note*. The vocabulary test fails on "capture" or "captures" in a visible string.
- Developer-facing names (`/api/v1/captures`, `captures` table, `features/capture/`, audit action keys) and the member-facing name now differ on purpose. Code comments should not "fix" one to match the other.
- Admin-only text may still say *capture* where it names the API or a table: the ban's audience is members.
- An installed app picks up the new shortcut the next time the browser refreshes its manifest.

## Revisit conditions

- The API is versioned again (a `/api/v2`): name the resource *notes* there.
- A second kind of saved item joins the Notes page that is not a note: the page name and the glossary entry need a new look.

## Testing retrospective

- **Changed tests:** `tests/components/shell/shell.test.tsx`, `tests/e2e/shell_nav.spec.ts`, `tests/features/admin/AdminIntegrityView.test.tsx`, `tests/features/capture/CapturePage.test.tsx`, `tests/features/documents/DocumentsPage.test.tsx`, `tests/pwa/manifest.test.ts`. The vocabulary test (`tests/design/vocabulary.test.ts`) now enforces the ban.
- **Run on `dev` at the rename:** server `make test` 10,587 passed (69 skipped, 3 xfailed); stack-control 77 passed; `make lint`; Web codegen, lint and build; Vitest 3,682 passed. One chat page test failed under full-suite load and passed three times on its own.
- **Not recorded:** a Playwright run of `shell_nav.spec.ts` against a live stack.
- **Gaps:** none beyond the above. The automated test strategy and the release steps need no change.

## Tracker linkage

- Existing issue: LUM-977 (In Progress). No new issue needed.
- Follow-ups: none.

## Status history

- 2026-12-08: Thomas confirmed the rename (step 2b confirmation 8).
- 2026-12-09: Shipped without a plan.
- 2026-12-09: Finalised by retrospective.
