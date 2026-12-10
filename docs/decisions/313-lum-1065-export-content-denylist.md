# ADR-313: Maintainer-only names checked from a list that never ships (LUM-1065)

**Status:** Finalised
**Created:** 2026-12-07
**Last updated:** 2026-12-07
**Decided by:** exploration, planning and plan review (LUM-1065), owner direction of 2026-12-06
**Finalised by:** verification 2026-12-07 (claude-opus-5-5)
**Amends:** [ADR 254](254-lum-898-public-export-content-gate.md) (export content gate): decisions 4, 5 and 7, and the alternatives "Strip-list the offending ADRs" and "Match the bare product name as well"
**Relates:** [ADR 081](081-lum-434-export-boundary-reconciliation.md) (public-export doc rule)

## Context

The public export is built from the maintainer checkout by `scripts/create-upstream-export-tree.sh` and checked by `scripts/check-public-export.sh`. Under ADR 254, gate 3 of that check rejected two maintainer-only path literals, and it built them from parts so that the shipped checker did not contain them. A fresh export still passed the check while dozens of files named maintainer-only products, their bundle identifiers or the maintainer tooling repo. One of them was a string users see in Settings, and one was live build logic in the Search crate's `build.rs`.

Building needles from parts hides them from `grep`, not from a person reading the checker. Some shipping copy legitimately says "this Lumogis server" in lower case, so a case-insensitive or bare-word match is too noisy. The main strip list ships, so it cannot name what it strips.

## Decision

1. **One maintainer-only list holds the names.** `scripts/public-export-content-denylist.local.txt` lists every name the public export must never contain, one literal per line. It is tracked on `dev` and private `main`, and it is on the **main** strip list: the shipped checker has to name its path to load it, so keeping the filename off the main list would hide nothing, and the main list strips it even if the local list is missing. No shipping file contains an entry. This replaces ADR 254 decision 4 (needles built from parts).
2. **Gate 3 reads the list.** It scans every exported file under every directory except `.git`, as bytes and in any suffix, plus every relative path. An entry is literal and **case-sensitive**; a space in an entry matches any run of whitespace, a newline included; a word boundary applies only where the entry's edge is a word character. A variant spelling (upper case, underscore, scoped package) is a separate entry. A list with no entries fails the gate. Failure messages name the file and line, never the entry.
3. **Fail closed by name-free signals.** Both export scripts treat the checkout as maintainer-only when any of these holds: a non-empty `apps/` directory (for the export script, also anything under `apps/` in `HEAD`), the local strip list, or the content denylist. Then both lists must exist, or the script dies before it writes or checks anything. A public checkout has no signal: gate 3 is skipped and says so on stderr. The signals and checks live in one sourced helper, `scripts/public-export-lists.sh`, and every signal is computed by command substitution, never through a pipe into `grep -q`. This replaces ADR 254 decision 5's detection by a named path.
4. **Content is fixed at source.** A file whose subject is a maintainer-only build is a file that truly must not ship, and goes on the local strip list (ADR 254 Consequences). Every other mention is reworded on `dev`, and so is every link or citation that would point at a file that does not ship. Replacement wording never says that a non-Docker install exists, is paused, will resume or ships; deleting the clause is preferred. Reworded ADRs carry a status-history line; no Decision, Status or date changes.
5. **Product nouns are reviewed, not gated.** A capitalised generic word used as a product noun is caught by a hand-run sweep over a fresh export, with each hit recorded, not by a gate entry: a gate on those words would flag third-party hubs and ordinary "the server" copy.
6. **The gate's own tests use synthetic entries.** The shell harness and the pytest cases prove the mechanism with made-up names. Maintainer-only pytest cases plant each real entry, check that no exported file cites a file that does not ship, and check that every `apps/<name>/` tree is matched by an entry.
7. **The Search crate's build script is name-free.** `build.rs` treats a leaked `TAURI_CONFIG` as foreign when its top-level `identifier` differs from the crate's own (read from `tauri.conf.json`), through `build_support/foreign_config.rs`, which has unit tests.
8. **Neutral tooling prose (ADR 254 decision 7, extended).** Shipping files, this ADR included, do not describe a maintainer-only path, file or build as private, proprietary, removed or stripped.

## Alternatives considered

- **Needles built from parts inside the shipped gate** (ADR 254 as it was). Hides the names from `grep`, not from a reader.
- **gitleaks custom rules or a word-list pre-commit tool.** A new release-path dependency for a check the gate already does in Python, and its configuration has the same must-not-ship problem.
- **Rewrite at export time** (Copybara, ShipIt, `git filter-repo --replace-text`). Hides the problem, garbles prose and lets `dev` and public drift.
- **A temporary allow-list for files a later change will move out of the export.** ADR 254 forbids allow-list entries without an amendment, and this one would outlive its reason.
- **Case-insensitive matching, or gating generic words.** Fails legitimate shipping copy and third-party names.
- **Keep the denylist's filename off the main strip list.** Hides nothing, because the shipped checker must name the path, and it would make the list ship whenever the local list is missing.

## Consequences

- **Easier:** any new mention of a listed name, in any file type or path, fails the export before publish. The checker can ship, or move out of the export later (LUM-1066), without carrying the names.
- **Harder:** public contributors cannot run the name scan; only the maintainer checkout publishes, so that is acceptable. The list is the one place that knows the names: a new maintainer-only product, tree, bundle identifier or repo name needs a line in the same change that introduces it.
- **Harder:** a checkout without the tracked `.cursor` link (or `LUMOGIS_DEVTOOLS`) reports the pre-main gate in `scripts/release-preflight.sh` as undetermined, since the tooling checkout is now found through that link.
- **Harder:** the renderer for site pages (`scripts/render-lumogis-site-pages.mjs`) reads the same list and matches case-sensitively, like gate 3.
- **`scripts/check-main-hygiene.sh`** fails when the denylist is tracked but the export scripts predate it, so the list and its loaders are promoted together.
- **Not covered:** context a careful reader can still infer from generic words, and copies already published in earlier tags. The remaining inference residue is a "Later" item on LUM-1064.

## Revisit conditions

- The export becomes an allow-list: the denylist scan may then be redundant.
- A shipping file has a real need to name a listed entry: revisit the no-allow-list rule with an ADR amendment.
- The checker moves out of the export (LUM-1066): keep the list resolved next to the checker, keep the name-free signals, and keep the list on the main strip list.
- A false positive appears on legitimate copy: reword the copy, not the entry.

## Linear linkage (Product OS)

- **Primary issue:** LUM-1065 (child A of LUM-1064).
- **Follow-ups:** inference residue and the real host-app build check as "Later" items on LUM-1064; the private repo name as a "Later" item on LUM-1068.

## Status history

- 2026-12-07: Drafted in exploration (headless) and revised at plan review arbitration round 1 (LUM-1065).
- 2026-12-07: Finalised by verification. The implementation matched the revised draft: the denylist on the main strip list and the name-free signals were plan deviations from the first draft, folded in at arbitration. One gap was fixed at verification: the sourced helper `scripts/public-export-lists.sh` is listed in `scripts/exec-bit-allowlist.txt`.
- 2026-12-07: References reworded for the public tree (no change to the decision).
