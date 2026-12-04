# ADR-299: One look and one vocabulary across Lumogis Web — glossary, error formatter, vocabulary test
**Status:** Finalised
**Created:** 2026-11-25
**Last updated:** 2026-11-25 (finalised by /verify-plan --headless)
**Decided by:** claude-opus-5-5 (/explore --headless LUM-1016); revised in /review-plan --arbitrate R1; finalised by /verify-plan --headless
**Linear:** [LUM-1016](https://linear.app/lumogis/issue/LUM-1016/one-look-and-one-vocabulary-across-lumogis-web-one-kit-for-empty)
**Builds on:** ADR 279 (Lumogis Web design system, LUM-993), ADR 220 (Ask/Do)
**Plan:** `.cursor/plans/LUM-1016-one-look-one-vocabulary.plan.md`
**Exploration:** `.cursor/explorations/LUM-1016-one_look_one_vocabulary.md`
**Draft mirror:** `.cursor/adrs/LUM-1016-one_look_one_vocabulary.md`

## Context

Lumogis Web grew page by page. Pages show raw backend `detail` text and JSON as errors. Two native `confirm` boxes remain, and three removals have no confirmation at all. Feedback after a save is inconsistent. Technical words ("Ollama", "Scope", "Technical name", "entity", "knowledge graph") reach household members. LUM-993 already folded the empty, loading and error kit into `components/page/*` (the old `features/_shared` files are now re-exports). LUM-993's Settings structure already separates "Documents, feeds and pages" from "Connected services", and the nav and page already say "Library". The open choices were the glossary, how errors become plain sentences without breaking the `ApiError.detail` contract (byte-identical `JSON.stringify(body)`, relied on by `AdminSharedItemsView` and LUM-759), how a test finds user-visible strings, and how to split a change that touches most pages.

## Decision

- **Glossary in code.** `clients/lumogis-web/src/copy/glossary.ts`, beside `copy/help.ts`, is the one list of user-facing names: Library, document, Documents feeds and pages, source, Connected service, What Lumogis knows, entry, Knowledge graph (only as the admin switch; "map" in member copy), Only you / Shared with the household, Local AI, Lumogis. Each name has an `avoid` list. No page merge and no route renames.
- **Error formatter.** A pure `describeError(err, { action?, codes?, statuses?, trustServerMessage? })` in `copy/errors.ts` builds one plain sentence. First hit wins: the page's `codes` (keyed on a code read from four body shapes: `ApiError.code`, `{error}`, `{detail:{error}}`, `{detail:{code}}`, or a bare snake_case detail), a small shared code table, a human-written server `detail.message` **only** when the caller opts in with `trustServerMessage` (allowed in the two shared-items views, whose routes return governance text written for people), the page's `statuses`, then the shared status table (network failure is its own case), then a generic message. `action` prefixes only the shared status-table sentence. Apart from that opt-in it never uses server text, and it never throws. Raw details appear only in an admin-only `<ErrorDetails>` disclosure, through a new `ErrorState` `details` prop. The admin flag comes from a small context in `components/page/` that `AuthProvider` fills in, so kit components never import the auth module. `ApiError` is unchanged. Existing feature mappers keep their copy and use `describeError` as their fallback; their 401 branch uses the shared 401 sentence, so a sign-in that ended reads the same everywhere.
- **Confirmations and feedback.** One `ConfirmDialog` / `useConfirm()` over `AlertDialog` replaces every native `confirm` except `beforeunload`. `notifySaved` / `notifyRemoved` over `sonner` give one success wording. Errors stay inline.
- **Vocabulary test.** A vitest parses `src/**/*.{ts,tsx}` with the TypeScript compiler API (already a devDependency) and checks JSX text and the string literals used as visible props or copy against the glossary's `avoid` lists:
  - files on `audience: "developer"` Settings pages are exempt;
  - `api/` is exempt;
  - a reasoned allowlist covers anything else;
  - a fixture proves the test can fail.
- **Delivery in five passes** (six commits):
  1. foundations;
  2. errors on admin, signed-out, onboarding and push pages;
  3. errors on member, chat, capture and email pages, plus confirmations;
  4. words with `docs/` (4a), then save feedback (4b);
  5. headings and a 390 px Playwright and axe sweep as admin, with route-mocked data so lists are not empty.

## Alternatives Considered

The full comparison is in `.cursor/explorations/LUM-1016-one_look_one_vocabulary.md`.

- **Merge Sources and Connected services into one page.** Rejected: they are different things, in different Settings groups, and merging reopens LUM-993's structure.
- **One name for the entry list and the graph.** Rejected: the list works with the graph off, so calling it a graph mislabels it.
- **Show the server's `detail.message` first.** Rejected as a default: Lumogis `detail` strings are written for developers. It is allowed only as a per-call opt-in for routes written for people.
- **Reshape `ApiError`.** Rejected: it breaks the byte-identical `detail` contract.
- **ESLint `jsx-no-literals` or `i18next/no-literal-string`.** Rejected: they assume an i18n layer and flag every literal.
- **A custom ESLint rule.** Rejected: it misses constants in `copy/` and needs a local plugin.
- **A regex over the source.** Rejected: it hits identifiers and types.
- **Splitting the work by area, or doing it in one pass.** Rejected: an area split builds the shared pieces repeatedly, and a single pass touches about 60 files.

## Consequences

- **Easier:**
  - every new page gets plain errors, the shared dialog and the same save wording from three imports;
  - renames happen in one file plus `docs/` (the `userDocs` menu-path check keeps them honest);
  - admins keep raw error details for debugging.
- **Harder:**
  - feature code can no longer render `ApiError.detail` or put engine names in member copy; the vocabulary test fails the build;
  - developers adding a technical page must mark it `audience: "developer"` or add a reasoned allowlist entry.
- **Future work:**
  - an i18n layer, if one is ever wanted, should wrap `glossary.ts` and `help.ts` rather than replace them;
  - backend routes that want specific copy should return a `detail.code` (LUM-759 shape), never user-facing prose.

## Revisit conditions

- A second UI language is put on the roadmap. Revisit C1 against an i18n extraction tool.
- The vocabulary test's allowlist holds more than about 15 reasoned entries after Pass 4a. Revisit the skip rules, or move to a lint rule.
- Lumogis Web moves to a router with `useBlocker` (data router). Revisit the temporary-chat leave confirm and the nav rail.
- Core starts returning user-written messages with a stable `code` for most routes. Revisit the shared status-class copy.

## Implementation notes (verified 2026-11-25)

The decision shipped as written, in six commits on `agent/lum-1016` (Pass 1 `d7d8cd10`, 2 `e482c3a6`, 3 `8220ec4a`, 4a `a4b0352e`, 4b `4ecdb12e`, 5 `8a5d795b`) plus a verification fix. Small differences from the plan, none of which changes the decision:

- `copy/feedback.ts` also has `notifyInfo()`, a plain `toast()` for a neutral notice that is not a success (the Settings page's household refusal).
- With an `action`, a network failure reads "Lumogis couldn't {action}. Check your connection and try again." (the name once, not twice).
- `AddSourcePanel` does not use `trustServerMessage`: the source-cap refusal is a fixed sentence, so the option stays confined to the two shared-items views.
- `PageHeader`'s `h1` gained `min-w-0 break-words`, so a long unbroken title cannot widen `#lumogis-main` at 390 px.
- The vocabulary allowlist ended at **2** reasoned entries (target ≤ 15) and the raw-error allowlist at **6**, each with a reason. Pass 1 seeded 40 vocabulary hits, 81 raw-error reads and 13 `sonner` importers, well under the stop rule (150 / 120). The suite runs in about 1.2 s.
- `phone_layout.spec.ts` runs in the single-worker `chromium-smoke-shared-user` Playwright project (it signs in as the shared smoke admin), not in `chromium`. It skips the DOM word check on the Health page, which lists services by the names the server gives them.
- `PasswordResetError` carries the HTTP status, so the reset page says "Reset link is invalid or expired" only for 400/404/410; a rate limit, an outage or a refused password gets the shared status sentence (verification fix).

## Status history
- 2026-11-25: Draft created by /explore (headless, LUM-1016)
- 2026-11-25: Revised during /review-plan --arbitrate R1. The Decision now records what the plan specifies and the critique found missing here: the full `describeError` option surface (`statuses`, `trustServerMessage` as a per-call opt-in, four code shapes, never throws), the admin flag as a context under `components/page/` (a new `AuthProvider` export would break 23 test files that mock it), one shared 401 sentence, and delivery in five passes (Pass 2 split by audience, Pass 4 in two commits). The allowlist revisit trigger moves from "after Pass 3" to "after Pass 4a", where the allowlist now shrinks. Nothing in the original decision was reversed.
- 2026-11-25: Finalised by /verify-plan --headless — implementation confirmed the decision (implementation notes above). Delivery was five passes in six commits as revised in arbitration R1.
