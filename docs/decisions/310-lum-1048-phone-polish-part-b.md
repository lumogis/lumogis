# ADR-310: Phone and desktop polish part B — one layer style on the visible screen, a sidebar slot, and the chat list's two sections
**Status:** Finalised
**Created:** 2026-12-04
**Last updated:** 2026-12-04 (finalised by /verify-plan --headless)
**Decided by:** claude-opus-5-5 (/create-plan LUM-1048, decisions P1–P11); revised in /review-plan --arbitrate R1; implemented by /run-workflow; recorded and finalised by /verify-plan --headless (no exploration or draft ADR preceded it)
**Linear:** [LUM-1048](https://linear.app/lumogis/issue/LUM-1048/phone-and-desktop-polish-part-b-the-chat-drawer-one-sheet-style-and)
**Builds on:** [ADR 301](301-lum-1047-phone-polish-part-a.md) (app shell, `--lumogis-app-h` / `--lumogis-app-top`), [ADR 309](309-lum-1061-settings-structure.md) (Settings structure, unchanged here), [ADR 279](279-lum-993-web-design-system.md) (Lumogis Web design system)
**Plan:** `.cursor/plans/LUM-1048-phone-polish-part-b.plan.md`
**Draft mirror:** `.cursor/adrs/LUM-1048-phone_polish_part_b.md`

## Context

LUM-1048 is part B of LUM-1035 (items 7–12): a tidy chat list, one desktop sidebar, an Add sheet, one sheet style on a phone, and the drawer and Settings look. Four parts needed choices that later work must follow:

1. **Layers under the keyboard.** ADR 301 sized the app shell to the visible screen, but sheets and dialogs were still `fixed` on the layout viewport (`h-dvh`, `max-h-[85dvh]`, `top-1/2`), so on an iPhone a sheet could sit under the keyboard. About 45 call sites each styled their own layer.
2. **Three columns on a desktop.** The chat page had its own `<aside>` list beside the app's navigation sidebar.
3. **Own and shared chats.** One cursor paged own and household-shared chats together, so a client-side split would reorder the sections as pages loaded, and "Show more" would load the wrong kind. The rows did not say who shared a chat.
4. **The account name.** `/auth/me` (`UserPublic`) has no display name, so the account row showed a cut-off email address.

## Decision

1. **One layer style, in the primitives.** `ui/sheet`, `ui/dialog` and `ui/alert-dialog` put their popup inside a Base UI `Viewport` with the class `.lumogis-layer-viewport` (`position: fixed`, `top: var(--lumogis-app-top, 0px)`, `height: var(--lumogis-app-h, 100dvh)`, `z-index: 50`), so every layer lives on the visible screen. On a phone every layer is a bottom sheet: a decorative grabber, a round **Close** on the left, a centred header and an optional right-hand action (`SheetAction` / `DialogAction`). At `sm+` a dialog looks as before (centred, X top right).
   - An **alert dialog has no X**: it must be answered, and its Cancel is the close (WAI-ARIA alertdialog). `CopyOnceModal` and `OnboardingModal` keep their own named exits.
   - The viewport receives outside presses (Base UI's documented pattern; Base UI sets `pointer-events: none` on a closing viewport). Nested layers stack by DOM order.
   - **Call sites never set** `fixed`, `h-dvh`, `100vh`, their own grabber, X or safe-area padding. A full-height phone layer uses `max-sm:h-full`.
2. **A sidebar slot.** `AppShell` provides a slot (`components/shell/SidebarSlot.tsx`); the expanded `AppSidebar` renders it inside its `<nav aria-label="Primary navigation">`, and a page may portal content into it. `/chat` portals its chat list there, so a desktop has two columns. The page keeps its handlers. Whether the list is in the sidebar is `useChatsInSidebar()`: the slot exists **and** is laid out (width > 0, measured before paint and tracked with a `ResizeObserver`), **not** a `matchMedia` width, because the shell switches on a container query over a box narrowed by safe-area insets. Otherwise the list is in the **Chats** drawer. The sidebar is 260 px wide (`--lumogis-shell-sidebar-w`). The portal wrapper stops drag events (no `preventDefault`), so a file dropped on the sidebar does not attach to the open chat.
3. **Two server-side sections.** `GET /api/v1/conversations` takes an optional `section`: `mine` (arms A + B; `pinned` on the first page) or `household` (arm C, shared **and** system rows, the caller's own projection collapsed out; `pinned` always `[]`). Without it the response is the old union. Each section pages with its own cursor. Another member's `shared` row carries `shared_by`, the LUM-585 label (display name, else email local part, never an email), from one `users.display_labels_for()` read per page; a `system` row, an own row or an unresolvable owner carries `null`, and a failed lookup leaves `null` and still returns the page. The label precedence lives once, in `users._label()`, which `display_label_for()` also uses. Lumogis Web reads the two sections as two queries; `mine` keeps the exact key `["conversations","list"]`, so the optimistic row actions are unchanged.
4. **The account label on `me/shell`.** `GET /api/v1/me/shell` gains `account_label` (`display_label_for` of the caller, inside `_safe`, `null` when unknown) and `mailbox_count`. `/auth/me` is not changed.

## Alternatives Considered

- **Per-call-site fixes for the keyboard** (each sheet sized to `--lumogis-app-h`): about 45 sites, and every new layer would have to remember. Rejected for one rule in three primitives.
- **An icon-only navigation rail on `/chat` as "one sidebar"**: it keeps three visible columns (rail, list, chat), which is the complaint. Rejected.
- **`matchMedia("(min-width: 720px)")` for the list's place**: wrong in iPhone landscape, where the viewport is wider than the shell's content box; the Chats button would hide while the sidebar is hidden. Rejected.
- **A client-only own/shared split**: breaks with paging (sections reorder, "Show more" loads the wrong kind). Rejected.
- **`display_name` on `/auth/me`**: an auth-surface change for a label `me/shell` can carry. Rejected.
- **The model list as a sheet**: it would replace the native picker LUM-1047 chose (no iOS zoom, the "Model" combobox the specs use). Rejected; it stays the native `<select>`.
- **Settings subpages as modal sheets**: old addresses, `#section` links and the back button must keep working. Rejected for routed pages with a sheet-style header on a phone (round back link "Settings", centred h1).

## Consequences

- Every existing and future sheet and dialog gets the phone shape and stays above the keyboard without per-site work; a layer that sets its own `fixed` or `h-dvh` breaks the rule and should be changed, not copied.
- The sidebar slot is for one page at a time. Only `/chat` uses it; LUM-1040 (projects) may put its project list there.
- `/chat` makes two list requests instead of one (each a subset of the old union) and refetches both on focus. A page with a household-shared chat costs at most one extra `SELECT * FROM users`.
- Every member sees a sharer's email local part when no display name is set, as on shared documents since LUM-585.
- `account_label` follows `me/shell`'s refresh (60 s stale time and on focus), so an admin's rename shows on the next refetch.
- The drawer's **Search** button opens `/search` until LUM-1049 adds chat search; "From your Library" in the Add sheet waits for LUM-1030 (`AddMenu` `extraRows`).
- The layout half (real browser geometry: slot width, layer bottoms with the keyboard variables set, the 1440 / 390 sweep) is proven only by Playwright (`chat_drawer`, `sheets`, `page_sweep`); jsdom always reports width 0. Real-phone feel is a manual check.

## Revisit conditions

- Base UI changes how `Dialog.Viewport` handles outside presses or `pointer-events` while closing.
- A second page needs the sidebar slot at the same time as `/chat`.
- Another client needs the old union and a section at once, or LUM-1049 needs a search parameter on the list.

## Implementation notes (verified 2026-12-04)

- Primitives: `clients/lumogis-web/src/components/ui/{sheet,dialog,alert-dialog}.tsx`; `.lumogis-layer-viewport` in `src/design/tokens.css`; contract tests in `tests/components/ui/sheetStyle.test.tsx`.
- Slot: `src/components/shell/SidebarSlot.tsx`, `AppShell.tsx`, `AppSidebar.tsx`; `ChatPage.tsx` portals `ChatListPanel` (`ConversationSidebar.tsx`); tests in `tests/components/shell/SidebarSlot.test.tsx` and `tests/features/chat/ConversationSidebar.test.tsx`.
- Server: `orchestrator/services/conversations.py` (`scope_filter="household"`, `_fill_shared_by`), `orchestrator/routes/api_v1/conversations.py` (`section`), `orchestrator/services/users.py` (`_label`, `display_labels_for`), `orchestrator/routes/api_v1/me_shell.py` (`_count_type`, `account_label`); tests in `orchestrator/tests/test_conversations_sections.py`, `test_me_shell.py`, and the real-Postgres two-user cases in `tests/integration/test_two_user_conversation_isolation_live.py` and `test_conversation_share_live.py`.
- Deviation from the plan, intent kept: the email composer's title is visible at every width (the plan kept it `sr-only` at `sm+`), so the X has its own row.

## Status history

- 2026-12-04: Decided in /create-plan and /review-plan --arbitrate R1 (LUM-1048 plan, P1–P11).
- 2026-12-04: Finalised by /verify-plan --headless — implementation confirmed the decision; recorded as an ADR here because no exploration or draft ADR preceded the plan.
