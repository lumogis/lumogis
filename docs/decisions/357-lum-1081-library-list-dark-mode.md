# ADR-357: The Library as a list at every width, and a dark-mode sweep

**Status:** Finalised
**Created:** 2026-12-17
**Last updated:** 2026-12-17
**Decided by:** exploration (claude-opus-5-5); revised in planning and plan review (self-review, round 1)
**Finalised by:** verification 2026-12-17 (claude-opus-5-5)
**Linear:** LUM-1081

## Context

The Library was the last member page in Lumogis Web drawn as a table: six columns in the 48rem page column on a desktop and a stack of table cells on a phone, where the only tap target in a row was a file name about 15 px tall. Every other member page (Settings, Notes, Search) is a list or grid of quiet rows, and one design system ([ADR 279](279-lum-993-web-design-system.md)) with one page column ([ADR 322](322-lum-1072-web-page-column.md)) is the rule. Dark mode had never been swept: the tokens are checked for WCAG AA as solid colours, but the pages, the layer backdrops and the focus rings as drawn were not checked in the Dark theme. A dark pass can easily turn into a palette redesign, which was ruled out.

## Decision

The Library is one list of Settings-style rows at every width, built from a small shared row primitive (`RowList` / `Row` in `src/components/page/RowList.tsx`). Each row is a single link at least 44 px tall showing an icon, the name (with its "From paperless" / "From email" badge), who sees it ("Only you", "Shared with the household", "Built in"), the status only when the document is not ready ("Reading…", "Couldn't read this file"), and the day it was last read. The share filter is an **All / Shared with the household** segmented control. Sharing stays on the document page. The Settings index uses the same primitive with the same look.

The existing page sweep runs a second time with the Dark theme chosen (admin at 1440, member at 390 with touch). Fixes are made only in the colour tokens and shared primitives:

- the focus ring is drawn at full strength instead of half. At half strength no amber ring reaches 3:1 on the light page (2.08:1), nor on the dark page with the old ink (1.73:1); drawn solid it is 5.07:1 in Light and 11.78:1 in Dark;
- the dark accent ink (`#ffbe54`) becomes the ring colour in dark mode, set on the root in both dark blocks, so links and the ring read one value;
- layer backdrops use a scrim token, `--lumogis-scrim`: unchanged in Light (10 % black), 60 % black in Dark;
- the theme token blocks are kept in step by a test: both dark blocks declare the same tokens with the same values, and explicit Light sets every token a dark block sets.

The full-strength rule covers every focus indicator, not only the amber ring: destructive buttons and badges, whose indicator was a 20 % red ring (1.39:1 in both themes), get a solid one, and a source test (`tests/design/focusRing.test.ts`) rejects any translucent colour on a focus state. One decorative glow, on the chat composer, is the only allowed exception: its solid border is the indicator. This is a visible change in the Light theme too: every focused control shows a solid 3 px ring where it showed a faint one. Fixing only the controls whose ring is their sole indicator, or only the Dark theme, was rejected: the first needs a per-component list of exceptions, the second leaves the Light sole-indicator ring at 2.08:1.

In the Dark sweep, every check is asserted from the start except rendered text contrast, which is reported (a test annotation listing page, element and ratio) until a run is clean, and then asserted by flipping one switch (`DARK_CONTRAST_ASSERTED` in `tests/e2e/sweep.ts`). Without that ratchet, a sweep nobody had run could first fail on the release gate.

## Alternatives Considered

- **List on a phone, table on a desktop:** keeps the spreadsheet look where it was named as the problem and doubles the layouts to sweep, with no sorting or column choice to justify it.
- **shadcn `Item` as the row primitive:** a sound component, but a second row style unless Settings moves too; the house row already existed and was asserted at 44 px.
- **Emulating the system dark setting instead of choosing Dark:** tests the same colours through the other switch; a token test that both dark blocks match covers it.
- **Screenshot baselines in dark:** brittle on self-hosted runners and assert pixels, not readability; screenshots stay as attachments for a human look.
- **A dark palette rework with elevation steps:** the redesign that was ruled out.
- **One token value to fix the ring at half strength:** no amber reaches 3:1 at 50 % on the light page; only near-black would.

## Consequences

- Easier: the Library reads like the rest of the app; one layout to sweep; the touch-target check asserts the Library rows and its filter at 390; new list pages have a primitive to use; contrast in the Dark theme is checked on real pages, and once the first clean run flips the switch a dark regression fails CI.
- Harder: tests that looked for table rows (`tr[data-document-id]`, role `row`) select `li[data-document-id]` and list items instead. A dense table view on desktop is gone; if wanted later it comes back as a compact row density, not a table.
- The row's second line wraps rather than truncates on the Library, so a red "Couldn't read this file" is never cut off on a phone; the Settings index keeps its truncated line.
- The row says "Only you" where the document page's share switch keeps its short badge "Personal"; both are glossary words, one a sentence, one a label.
- A phone in system dark with Light chosen showed the dark value of the strong border token on the entity map; explicit Light now sets it, and the block test keeps it that way.
- Future work must know: the row primitive uses `min-h-14` (52.5 px at the 15 px root), never `min-h-11` (41 px); the family library work describes its "where it came from" note as the row's second line and its two places as the filter, not as table columns and tabs over a table; the focus ring is drawn at full strength and a source test rejects a translucent ring class, so the token contrast tests check the ring as drawn; a regenerated shadcn component brings the half-strength class back and must be corrected (the test names the file, the line and the `sed` command); the ten other hand-rolled `divide-y` lists in the admin and Settings views move onto `RowList` when next touched.

## Revisit conditions

- Households with libraries large enough that rendering every row is slow (a measured complaint or a profile over 1,000 rows): add paging or virtualisation to the list, not a table.
- Members ask to sort or compare documents by a column (date, size, type): add a sort control above the list before considering a table.
- The page column ([ADR 322](322-lum-1072-web-page-column.md)) widens for the Library, or a desktop client needs a dense file manager view.
- The palette changes (a new accent or surface colour): re-run the dark sweep and the ring-as-drawn pairs before release.

## Status history
- 2026-12-17: Draft created in exploration
- 2026-12-17: Revised during planning and plan review: the ring is drawn at full strength in both themes (one token value could not reach 3:1 at half strength on the light page); the row primitive is `Row`, not `RowLink`; the light theme block also gains the strong border token it was missing.
- 2026-12-17: Revised during plan review, round 1: the full-strength rule covers every focus indicator (destructive buttons and badges too); the Light-theme visual change and the rejected narrower options are stated; Dark contrast is reported until the first clean run, then asserted.
- 2026-12-17: Finalised in verification — implementation confirmed the decision; as built, the Library row's second line wraps instead of truncating (a red status is never clipped).
