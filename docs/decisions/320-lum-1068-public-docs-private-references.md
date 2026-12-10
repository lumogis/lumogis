# ADR-320: Published docs carry no tracker links or tooling references, fixed at source and checked on the export (LUM-1068)

**Status:** Finalised
**Created:** 2026-12-07
**Last updated:** 2026-12-07
**Decided by:** exploration, planning and plan review (LUM-1068, headless)
**Finalised by:** verification 2026-12-07 (claude-opus-5-5)
**Relates:** [ADR 313](313-lum-1065-export-content-denylist.md) (content is fixed at source with neutral wording; this ADR follows its decision 4, including the status-history line on every reworded ADR), [ADR 254](254-lum-898-public-export-content-gate.md) (the export content gate; decision 1 is the status-history precedent), [ADR 318](318-lum-1066-public-export-maintainer-tooling.md) (the export checker and its tests run from the development checkout, not the published tree)

## Context

The published tree carried references a public reader cannot follow. Measured on a fresh export on 2026-12-07: 168 links to the project tracker's web address (165 in ADRs), 737 `LUM-###` mentions in Markdown outside the ADRs, about 1,400 names of internal workflow steps and about 600 internal tooling paths in ADRs, about 30 mentions of documentation folders the export does not ship, and 9 broken relative links. `docs/README.md` indexed documentation that does not ship. LUM-1064 decided that ADRs stay public with tracker links reduced to plain IDs, that `LUM-###` stays in code comments but leaves the published docs, and that fixes happen at source. The steps that write ADRs put these references into every new ADR, so a one-off cleanup without a gate and without changing those steps would regress.

## Decision

1. **`docs/README.md` is the public docs index.** It is rewritten in place and lists only documentation that ships: its folder table names exactly the non-empty `docs/` folders of a fresh export, and every entry it keeps links to a published file.
2. **`CHANGELOG.md` is a published doc like any other.** Its `LUM-###` mentions are reworded to describe the change, with no cutoff for old entries.
3. **References are rewritten at source, once.** A one-off, unshipped script rewrote each category mechanically: tracker links become plain `LUM-###` IDs; names of internal workflow steps become plain nouns (exploration, planning, plan review, verification, retrospective, and so on); header lines and sentences that only cite internal tooling files are deleted; parenthetical `LUM-###` mentions leave Markdown outside the ADRs. The rest was reworded by hand. Wording never calls a file private, maintainer-only or stripped (ADR 313 decision 8). Every ADR this changed gains one status-history line, "References reworded for the public tree (no change to the decision).", and no Decision, Status or date changes (ADR 313 decision 4). ADRs whose subject is the internal tooling itself are reworded the same way, neither exempted nor removed. The steps that write ADRs and the reference manual (exploration, plan review, implementation, verification and retrospective) change in the same piece of work, so new ADRs are written clean.
4. **The export checker gains gate 4.** It is inline standard-library Python in the same gate block as gates 1–3, needs no list, and runs on the export tree:
   - the tracker's web address is rejected in every exported file of any type, with a word boundary so code such as a `.append` call on a variable of that name is not matched;
   - `LUM-` followed by digits (case-sensitive, so lower-case ADR filenames pass) is rejected in every exported Markdown file outside `docs/decisions/`;
   - in every exported Markdown file, ADRs included: the names of the internal workflow steps (with a leading slash, or bare when the name is hyphenated), internal tooling paths, internal plan filenames, the placeholder that stood in for unpublished files, the tracker scripts folder, the documentation folders the export does not ship, and the internal context-pack name;
   - every relative link, image and reference-style link definition in an exported Markdown file must resolve, through real paths, to a file inside the export. Fenced blocks and inline code spans are ignored; a code span may wrap across lines but not across a block boundary. Fragments, queries and links with a URL scheme are not checked.

   Each failure names the file and line. A broken-link target that matches a content-denylist entry already loaded by gate 3 is printed as withheld. Known limits, recorded in the gate's comment: 4-space indented code is read as prose; a target with a colon before any slash reads as a URL scheme; link text nested two brackets deep is not matched; a target holding a closing parenthesis needs angle brackets; an unpublished folder named without a trailing slash is not matched; HTML links inside Markdown are not checked.
5. **`CONTRIBUTING.md` explains the IDs.** One sentence says that `LUM-###` in code comments and commit messages are internal tracker numbers and that contributors do not need tracker access.

## Alternatives considered

- **A separate template for the docs index, substituted at export.** Leaves two indexes to drift apart.
- **A CHANGELOG cutoff, with old entries keeping their IDs.** Version-aware gate logic to keep references nobody outside can follow.
- **Rewriting at export time** (sed, Copybara, `git filter-repo`). Rejected by LUM-1064 and ADR 313: it hides the problem and lets the development and public trees drift.
- **Other rewrite tools or hand edits only.** A new tool, or thousands of manual edits for regular patterns that a script with a self-test and a per-file integrity check handles more safely.
- **`lychee --offline`, `markdown-it-py` or another link checker.** A dependency on the release path for a check the standard library does, and none covers the reference scan.
- **Amending ADR 313 so reworded ADRs carry no status-history line.** Rejected: following decision 4 costs one line per ADR and keeps every reworded ADR's history honest.

## Consequences

- **Easier:** a public reader can follow every link and reference in the published docs. A regression (a `LUM-###` in a guide, a workflow-step name in a new ADR, a link broken by a path move) fails the real-export test in the orchestrator test run of `ci.yml` on the next `dev` push, and the export checker at release and publish. The `maintainer-checks.yml` job runs only the synthetic gate vectors, not the real docs.
- **Harder:** an ADR no longer records which internal artefacts produced it; that lives with the tracker ID. Feature work that edits the reference manual, guides or READMEs cannot cite tracker numbers. Changes that move paths must keep every doc link valid.
- **Release promotion:** gate 4 and the whole sweep must reach the release line together, or the publish-time checker fails on unswept docs. Until they do, the release-doc sync that copies `CHANGELOG.md` and the agent orientation template from the release line back to `dev` can put the old references back; the real-export test on `dev` then fails, and the fix is to re-apply the edits. A hotfix on the release line that adds an ID to `CHANGELOG.md` or a workflow-step name to an ADR also fails the publish.
- **Future work must know:** code comments, compose files, the Makefile, `.env.example` and other non-Markdown files keep `LUM-###`; only Markdown is gated for IDs. The template-only forbidden-pattern scan stays for its template-specific entries. A new internal workflow step must be added to the gate's name list; a host-run test fails when the two differ.

## Revisit conditions

- A false positive in the regex link scan that a case cannot fix: move the link half to `markdown-it-py` or `lychee --offline`.
- Anchor mismatches start to matter to readers (for example a docs site with deep links): add fragment checking.
- A product route or API path collides with a gated workflow-step name: narrow the gate's boundary rule, not the route.
- The export becomes an allow-list (ADR 313 and ADR 318 revisit): reconsider whether gate 4's folder rule is still needed.

## Status history

- 2026-12-07: Draft created in exploration (LUM-1068, headless).
- 2026-12-07: Revised in verification — the implementation revealed four differences from the draft, folded in here. The changed ADR-writing steps are exploration, plan review, implementation, verification and retrospective (planning writes nothing into published docs). Every reworded ADR carries a status-history line, following ADR 313 decision 4 instead of amending it. Regressions on `dev` are caught by the real-export test in `ci.yml`, not by `maintainer-checks.yml`. Gate 4 also rejects internal plan filenames, the unpublished-file placeholder, the tracker scripts folder and bare hyphenated step names, uses a word boundary on the tracker domain, withholds denylisted link targets and documents its known limits.
- 2026-12-07: Finalised by verification — implementation confirmed the revised decision.
