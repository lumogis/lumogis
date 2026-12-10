# ADR-322: One centred page column for Lumogis Web, and fixed button labels

**Status:** Finalised
**Created:** 2026-12-08
**Last updated:** 2026-12-08
**Decided by:** as-shipped implementation (retrospective)
**Finalised by:** retrospective 2026-12-08 (claude-opus-5-5)

## Context

In 0.16.1 the pages of Lumogis Web sat in different places. Chat and Approvals were centred. Search, Library, Capture, Email, What Lumogis knows and Settings filled the main area with cards capped at `max-w-2xl` and no auto margins, so they sat at the left. The Library's empty state centred itself inside that left-aligned page. Each page set its own width, so nothing kept them consistent (LUM-1072).

On Approvals, the button "Switch {service} to DO mode" carried the service's name. Buttons do not wrap, so a long name pushed the button off its card.

## Decision

The app shell decides where a page sits. Pages never set their own page width.

- `clients/lumogis-web/src/components/shell/pageWidth.ts` `pathToPageWidth` gives every route one of three widths:
  - `column` is the default: centred, `--lumogis-page-w` (48rem, the chat's width).
  - `wide` is for Settings: centred, `--lumogis-page-w-wide` (the column plus Settings' 240px menu and its gap).
  - `full` is for Chat and document chat. They lay out a full-height thread and centre it in `max-w-(--lumogis-page-w)` themselves.
- `AppShell` wraps the page in `.lumogis-shell__page` (`src/design/tokens.css`).
- Pages, cards, tables and alerts fill the column. EmptyState and ErrorState centre a small block inside it.
- `tests/design/pageColumn.test.ts` fails on a page-scale `max-w-*` (without a breakpoint prefix) or `mx-auto` under `src/features` and `src/components/page`. The chat folders and those two components are exempt.

Button labels are fixed words. A button never shows a name or other data in its label: the name goes in the card or dialog text around it, and repeated buttons put it in `aria-label`. On Approvals:
- **Always allow** grants one action type and is the main button.
- **Allow everything** grants the whole service and is the outline button.
- The confirmation dialog is titled "Let {service} act without asking?".

## Alternatives considered

- **Left-align every page** (not chosen). It is cheaper: Chat, Approvals and document chat would lose their centring. But Chat is the landing page and was already centred, and left-aligned cards leave a wide empty strip on desktop screens.
- **A page-level `<Page width>` component** (not chosen). Each page would have to opt in, and the drift came from pages choosing their own width.
- **Truncating long names in buttons** (not chosen). The name stays unreadable on a phone. Keeping the label fixed removes the problem instead.

## Consequences

- Every page shares one centre line on a desktop. Phones are unchanged, because the column only sets a maximum width.
- A new page needs no layout code. Only a new full-width or wide route is added to `pathToPageWidth`.
- Wide content (the Library table) now gets 48rem instead of the whole main area.
- On Approvals the narrower grant is the easy choice, and the whole-service grant is the deliberate one.

## Revisit conditions

- A page needs more than 48rem for its content, such as a two-pane email view or a wide table. Add a width to `pathToPageWidth`; do not add a page-level class.
- A button label carrying data comes back. There is no automated guard for that rule yet; add a source check if it recurs.

## Tracker linkage

- LUM-1072 (this change). Builds on LUM-993 (ADR 279, one design system).
- No new follow-up issues.

## Testing retrospective

- New: `tests/design/pageColumn.test.ts`. Changed: `tests/features/approvals/ApprovalsPage.test.tsx`.
- `make web-codegen web-test web-lint web-build` (3485 tests passed), `make lint`, `make changelog-check coverage-matrix-check` and `make test` on the merged tree.
- Before and after screenshots at 1440 px and 390 px with mocked data.
- Gap: no browser test asserts a shared centre line; the source guard is the enforcement.

## Status history

- 2026-12-08: Finalised by retrospective.
