# ADR-323: The files a visitor reads first have one source each and restate no version or code fact without a check (LUM-1070)

**Status:** Finalised
**Created:** 2026-12-08
**Last updated:** 2026-12-08
**Decided by:** exploration, planning and plan review (LUM-1070, headless)
**Finalised by:** verification 2026-12-08 (claude-opus-5-5)
**Amends:** [ADR 044](044-coordinated-vulnerability-disclosure-policy.md) decision 1 (the security policy's second copy) and [ADR 320](320-lum-1068-public-docs-private-references.md) decision 4 (what the export's link and reference gate checks)
**Relates:** [ADR 084](084-lum-378-contributing-beginners.md) (beginners guide; its second agent-orientation file is retired), [ADR 170](170-lum-507-plugin-security-model.md) (in-process plugins are first-party only), [ADR 313](313-lum-1065-export-content-denylist.md) (neutral wording, status-history line on reworded ADRs); ADRs 045, 061, 063, 064, 087, 118, 120, 121, 122 and 146 (contributor-guide content they require is relocated, see Relocations)

## Context

The README, contributor guide, security policy, telemetry and evaluation notes, architecture overview, community-plugins list, agent guide and issue and pull request templates had drifted from the code. Measured on 2026-12-08: the security policy existed twice, and the copy GitHub shows first named version 0.3.x while Core was 0.16.1. The contributor guide described a signal-source registry function, tool-spec fields and a plugin callback signature that do not exist (the documented callback raises on every ingest). The architecture overview listed port methods, routes and a threshold constant that do not exist. The public agent guide and a second agent-orientation file carried dated feature catalogues and a commit hash public readers cannot resolve. The evaluation guide's health check reached the web server, not Core. About 300 lines of the contributor guide were CI and release detail that contributors do not need, and the export replaced one section of it by matching two headings byte for byte. Each drift came from the same fact living in two places, a version number in a file that is not edited each release, or prose restating code without a check.

## Decision

1. **One contributor guide, in the tree.** `CONTRIBUTING.md` is the short public guide: the CLA, how pull requests land (applied in the maintainers' line and released later, not merged as they are; any credit mechanism is stated only once it exists), setup, tests, the changelog rule, first issues, Discussions and the code of conduct. Its agent section is one pointer to `AGENTS.md`. The export no longer rewrites any part of it.
2. **Extension guides live in `docs/extending/`** and describe what the code does today, including which extension points need a change to Core (extractors, chat tools, action handlers, storage backends and in-process plugins, which Core loads only from its own first-party list) and which work from outside it (capability services, which run out of process). Where an extension point has no small, checkable recipe (a new signal-source kind touches the source adapter, the poller, source creation and the web form), the guide names the places involved and asks for a discussion first instead of giving a partial recipe. Chat tools and MCP tools are described as different things.
3. **Contributor-facing test and CI notes** (running tests, the OpenAPI snapshot, the changelog gate, the browser-test recipe) live in one page, [`docs/development/testing.md`](../development/testing.md). Self-hosted runner, release and branch-protection detail is out of scope for contributor docs.
4. **One public `AGENTS.md`**, short, following the open AGENTS.md convention: what the repository is, where things are, the commands, the guardrails, and where to read further. It names no version, no commit and no ADR-range feature list. The second agent-orientation file is retired.
5. **One security policy, at the repository root** (amends ADR 044 decision 1, which kept a byte-identical copy under `.github/`). It says fixes go to the latest published release without naming a number, covers the source of every published image plus the desktop search client and the release install files, and points to the household data documentation for retention behaviour.
6. **Issue templates** carry a chooser config with the security contact and a Discussions link, and list product areas that exist today.
7. **Small tests guard restated facts:** the security policy exists once and names no version series; the architecture overview's port table and the field and method tables the extension guides restate match the code; the guides' Python examples parse, their Core imports resolve, their dataclass constructor calls use real fields, their port implementations match the protocol's method signatures, and their ingest callbacks accept the keywords Core sends; links into moved sections resolve; make targets the contributor docs cite exist in the public `Makefile`; the chat-retention facts stay on the household page. Each check is also run against a known-bad sample. Free prose is not checked. The tests ship with the published tree and pass there.
8. **The export gate also rejects** the development repository's name in every exported file (matched so that the Web CSS variables starting with the same letters are not hits), and the unpublished documentation folder's path in non-Markdown files (amends ADR 320 decision 4, which checked such paths in Markdown only).

## Alternatives Considered

- **A separate public contributor guide substituted at export.** Two copies of the extension guides, the pattern that caused the drift.
- **One contributor guide with marked maintainer blocks cut at export.** Export-time rewriting, already rejected by ADR 320.
- **Keeping both agent files and refreshing them each release.** Two overlapping catalogues that are stale on the next release.
- **Keeping the duplicate security policy with a byte-equality test.** The copy had already drifted, and GitHub shows it first.
- **Correcting the guides without a test.** Cheaper now; drifts on the next port change.
- **Converting issue templates to forms.** More churn than the problem needs.
- **Adding the development repository's name to the content denylist.** Its word-boundary rule also matches the Web CSS variables that start with the same letters; the link and reference gate uses a hyphen-aware match instead.

## Consequences

- **Easier:** a newcomer can follow the README, the contributor guide and the beginners guide on a release install and add an extractor modelled on the plain-text one. Port, dataclass-field, protocol-signature or ingest-callback changes that leave the guides' tables and examples behind fail a test; prose claims are kept true by review, not by a test. A release no longer needs edits to the agent guide or the security policy.
- **Harder:** maintainers read CI and release detail outside the contributor guide. A change to a port, `ToolSpec`, `ActionSpec`, `Signal` or the ingest event's keywords must update the extension guide in the same change.
- **Release promotion:** retiring the second agent file and dropping the export's contributor-guide rewrite must reach the release line together with the export script change, or the export's required-file check and the release-doc sync fail.
- **Future work must know:** the contributor guide takes no maintainer-only sections; the front-door files (README, contributor guide, security policy, telemetry and evaluation notes, architecture overview, agent guide) name no current version number. Keep the contributor guide's headings "Contributor Licence Agreement (CLA)", "How pull requests land", "Running tests (local venv)" and "Submitting a community plugin" stable: other files link them.

## Relocations

Earlier decisions required content in the contributor guide that now lives elsewhere. The decisions stand; only the location changes:

- ADR 045 decision 3 (changelog bypasses, required-check caveat) and the branch-protection notes: maintainer documentation. The contributor guide keeps the `[skip changelog]` marker that CI's failure message points to.
- ADR 061 decision 3 (public CI parity for the OpenAPI check) and ADRs 120 and 121 (breaking-change report and gate): what a contributor runs is in the development testing page; thresholds and report detail are maintainer documentation.
- ADR 063 decision 2 and ADR 064 (pytest preflight docs): the "Running tests (local venv)" heading stays in the contributor guide.
- ADR 064 (web browser tests in CI), ADRs 087 and 118 (Ollama browser tests): the local recipe and variables are in the development testing page; runner and workflow detail is maintainer documentation.
- ADR 084 decisions 3 and 4: the CI-parity cross-link points at the development testing page, the extractor guidance at [the extractor guide](../extending/extractors.md), modelled on the plain-text extractor; the second agent-orientation file is retired.
- ADR 122 (advisory changed-line coverage): exemptions in the development testing page; the promotion plan is maintainer documentation.
- ADR 146 (feature flags): the section moves to [the code-extensions guide](../extending/code-extensions.md).

## Revisit conditions

- GitHub changes community-file precedence or the security tab stops reading the root file: revisit decision 5.
- The extension guides grow beyond what a structural test can check (for example executable tutorials): consider running the examples in CI.
- The contributor licence mechanism changes (a self-hosted signing action or a different host): update decision 1's CLA wording.
- A docs site renders these files: revisit where the extension guides and the development page live.

## Status history

- 2026-12-08: Draft created in exploration (LUM-1070).
- 2026-12-08: Revised in plan review (self-review) — decision 2 corrected: in-process plugins load only when Core lists them as first-party (ADR 170 §0), so only capability services work from outside Core; decision 7 names the port-table check, the import check, the anchor check and that the tests pass in the published tree.
- 2026-12-08: Revised in plan review, round 1 — decision 1 no longer promises contributor credit until a mechanism exists; decision 2 separates chat tools from MCP tools and gives no partial signal-source recipe; decision 7 checks call shapes and signatures as well as names, and the Consequences claim is narrowed to match; decision 8 added (gate extension, amends ADR 320 decision 4); Relocations section added for the earlier decisions whose contributor-guide content moves.
- 2026-12-08: Finalised by verification — implementation confirmed the decision. Each relocation was checked against the merged tree. Decision 7's checks were run against the contributor guide and architecture overview as they were before this change, and they fail on the measured drift: the plugin callback, `ToolSpec` fields, the five-method storage backend, the `Signal` fields and the ports table. The signal-source registry function appeared in prose only, which is not checked. Decision 8 is worded without naming the folder, which the gate itself rejects in published Markdown.
