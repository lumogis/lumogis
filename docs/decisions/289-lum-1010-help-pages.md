# ADR-289: Help pages that match the app — start page, one doc-link module, docs-vs-nav test
**Status:** Finalised
**Created:** 2026-11-24
**Last updated:** 2026-11-24 (finalised by /verify-plan --headless; re-verified after the `cycle/2` merge that brought LUM-970)
**Decided by:** claude-opus-5-5 (/explore --headless LUM-1010); finalised by /verify-plan --headless
**Linear:** [LUM-1010](https://linear.app/lumogis/issue/LUM-1010/help-pages-that-match-the-app-fix-stale-menu-paths-rewrite)
**Builds on:** ADR 235 (Lumogis Web checks on every `dev` push), ADR 218 / 219 (connector Test connection, on/off, field presence)
**Plan:** `.cursor/plans/LUM-1010-help-pages-that-match-the-app.plan.md`
**Exploration:** `.cursor/explorations/LUM-1010-help_pages.md`
**Draft mirror:** `.cursor/adrs/LUM-1010-help_pages.md`

## Context

Lumogis Web's Settings now come from one typed list, `clients/lumogis-web/src/features/settings/settingsNav.ts` (LUM-993). The household docs still named screens that are gone: "Settings → Models", "System status", "Admin → …", and a dashboard on port 8000. Troubleshooting still covered LibreChat. The onboarding help link opened the maintainer index (`docs/README.md`). There were four in-app links into the docs, each a hand-written `github.com/lumogis/lumogis/blob/main/docs/…` string, and only one had an anchor test. LUM-1009 is about to add a Help entry to every page. The constraints: the docs ship in the public AGPL export, are read on GitHub, and are needed most when Lumogis isn't running. Existing anchors must keep working, including the LUM-970 boot-refusal pointer to `docs/guides/troubleshooting.md#lumogis-did-not-start-a-data-folder-does-not-look-right`. No new hosting, pipeline or dependency should enter a docs ticket.

## Decision

1. A short household start page, `docs/help.md`, with five sections: Install, First steps, Phones and other devices, Backups, When something doesn't work. It links to the existing pages and anchors; none of them move. `README.md` and `docs/README.md` point to it.
2. All in-app doc URLs come from one module, `clients/lumogis-web/src/copy/docLinks.ts`: `DOCS_BASE`, `docUrl(path, anchor?)` (refuses absolute paths, `..`, `#`/`?`/whitespace in the path, and anchors that are not lowercase slugs), and the constants `HELP_START_URL`, `SIGN_IN_DOC_URL`, `KG_DOCS_URL`, `SECURE_ADDRESS_DOCS_URL`, `REMOTE_ACCESS_DOC_URL`. The onboarding "remote access guide" link now opens `docs/deployment/remote-access.md`.
3. One Vitest suite, `clients/lumogis-web/tests/docs/userDocs.test.ts` (pure checks in `userDocsCheck.ts`), imports `SETTINGS` and `GROUPS`. Over the household docs (`HOUSEHOLD_DOCS`) it fails when:
   - a `Settings → …` path names no Settings page or group/page pair (Docker Desktop's `Resources`, `Advanced`, `General` are allowed);
   - a developer page is named without "Show developer tools" in the same paragraph or list item;
   - a retired name appears: `Admin →`, `System status`, `localhost:8000/dashboard`, a compose container name, or an old Web address from `redirectsFrom`; and `LibreChat` on the Release pages (`docs/help.md`, troubleshooting);
   - a relative link or anchor between household docs is broken (files the public export writes from `docs/public-export/` resolve through `EXPORT_PROVIDED`);
   - an in-app doc link (every `docLinks` export and every `docUrl("…", "…")` call in `src/`) points at a missing file or heading, a `docUrl()` call has a non-literal argument, or a `blob/main` URL is hand-written outside `docLinks.ts`.
   The reference manual is checked for menu paths, the developer-tools note and `Admin →` only, because it legitimately discusses LibreChat, the dashboard and old routes.
4. `troubleshooting.md` is rewritten symptom-first (eight H2 sections plus `Advanced`); the mailbox entry names the two "admin restarts Lumogis" cases that `_operator_action_reason()` reports. LUM-970's data-folder section is the first H2, ahead of "Lumogis Web doesn't open", which points back to it (see Implementation notes).
5. `connector-credentials.md` is rewritten in place for **Settings → Connected services**, because ADRs 018, 027 and 028 and the orientation template link it.
6. The quickstart states measured requirements: operating systems, GPU optional, 30 GB free disk, and the first download (about 8.5 GB amd64, 7.5 GB arm64, measured 2026-11-24 from registry manifests) with times.
7. The `web-checks` pull-request path filter (`.github/scripts/web-checks-paths.sh`) also matches the household docs, so a docs-only PR runs the suite. Push behaviour is unchanged.

## Alternatives Considered

Full detail: `.cursor/explorations/LUM-1010-help_pages.md`.

- **`docs/README.md` as the start page (A2):** it moves the maintainer index and its incoming links for a benefit no in-app link needs.
- **A docs website (A3, MkDocs/Starlight/Docusaurus):** a second public publishing pipeline and hostname before there are enough pages to justify one.
- **Help bundled in Lumogis Web (A4):** install and troubleshooting docs are read when the app isn't running, and it overlaps LUM-1009's in-app help.
- **lychee (B2):** it can't see the Settings menu, and it checks absolute links against public `main`, which lags `dev`. Kept as a later complement for links between all docs.
- **A script that parses `settingsNav.ts` (B3):** it parses TypeScript with regexes, which is fragile.
- **Crawling the running app or an LLM review (B4):** slow, needs a stack, not deterministic.

## Consequences

- Renaming a Settings page fails CI until the household docs follow. LUM-1016 and every later rename must update the docs in the same change; a rename that keeps an old address adds it to `redirectsFrom`, which bans it in the docs too.
- New in-app doc links (LUM-1009) use `docUrl()` with string literals and are checked automatically.
- A new household page must be added to `HOUSEHOLD_DOCS`, or its menu paths go unchecked. New `docs/deployment/*.md` pages are enforced by the suite; new guides are not. The CI filter's path list must stay in step with `HOUSEHOLD_DOCS` (comment in the script).
- In-app links target the latest public release (`blob/main`). A household on an older release may read newer docs, and a page added on `dev` returns 404 on public `main` until the next export. `DOCS_BASE` is the one place to change either.
- The heading "Lumogis did not start: a data folder does not look right" is load-bearing: Core's refusal log, three docs and the suite (whenever `SETTINGS` has `data-check`) depend on its anchor.
- The checker is regex-based. Known misses, none present in the docs today: `**Settings** →`, lowercase `settings →`, reference-style links, single-quoted link titles, parentheses in link targets, and full URLs that contain an old address.

## Implementation notes (2026-11-24, /verify-plan)

- **Revised from the draft:** the draft banned `LibreChat` in every household doc; it is banned only on the Release pages, because the README, quickstart, upgrading and remote-access pages describe it correctly as a checkout-only profile.
- **Revised from the draft:** the draft said to branch after `agent/lum-970` merged. It had not merged, so merge order B applies: troubleshooting ships without LUM-970's section, and whichever branch merges second inserts it as the second H2 with "Admin → Health and backups" changed to "Settings → Health and backups". The suite fails on that merge until this is done.
- **Resolved on the `cycle/2` merge (`ed0bf1b1`):** LUM-970 merged into `cycle/2` first, so the LUM-1010 branch took it in. The suite went red on LUM-970's two `Admin → Health and backups` paths, as designed; both now say `Settings → Health and backups`. LUM-970's section sits **first**, not second: it is the start-up refusal, and "Lumogis Web doesn't open" now has a check that links to it. Its `make doctor` hint is marked as checkout-only, because a Release install has no Makefile.
- **Added beyond the draft:** the relative-link check between household docs (with `EXPORT_PROVIDED`), the reference manual in the menu-path checks, the CI path filter, and a shared `tests/helpers/sourceFiles.ts` walker that replaces two copies in `storageInventory.test.ts` and `reachability.test.ts`.
- Lumogis Web has no page for library folders (ingest paths); `upgrading.md` now says Lumogis writes those mounts into `docker-compose.override.yml` itself, with no menu path.

## Revisit conditions

- More than about 15 household pages, or a request for search or a version selector → reconsider a docs site (A3).
- Households report reading docs for a newer release than they run, or LAN-only installs with no internet → reconsider version-pinned `DOCS_BASE` (`blob/vX.Y.Z/`) or bundled help (A4).
- A broken link between docs (not from the app) reaches a release → add lychee offline (B2) to CI.
- `settingsNav.ts` stops being the single source of the Settings menu → the suite's import no longer guards the menu; rewrite the check.

## Status history
- 2026-11-24: Draft created by /explore --headless (LUM-1010)
- 2026-11-24: Revised and finalised by /verify-plan --headless — implementation confirmed the decision; LibreChat ban narrowed to Release pages, LUM-970 merge order B, link check and CI filter added (see Implementation notes).
- 2026-11-24: Re-verified by /verify-plan --headless after the `cycle/2` merge (`ed0bf1b1`): LUM-970's section is in, first; Decision 4 updated to match.
