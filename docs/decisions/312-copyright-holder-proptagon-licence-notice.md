# ADR-312: Proptagon Pty Ltd holds the copyright; LICENSE is the unmodified AGPLv3 text and the project notice lives in NOTICE
**Status:** Finalised
**Created:** 2026-12-05
**Last updated:** 2026-12-05
**Decided by:** as-shipped implementation (retrospective)
**Finalised by:** retrospective 2026-12-05 (claude-opus-5-5)
**Plan:** none — shipped before formal plan / verify cycle for this chunk
**Linear:** none yet — backfill required (see Linear linkage)
**Amends:** [ADR 032](032-agpl-3-0-only-repository-licence.md) — its `LICENSE` bullet (project notice above the FSF text) is superseded
**Relates:** ADR 229 (knowledge graph relicensed to AGPL-3.0-only)

ADR 229 is kept outside this repository; [ADR 239](239-lum-855-kg-publication-as-built.md) says what shipped.

## Context

The copyright notices named a holder that cannot hold rights:

- `LICENSE` and about 2,070 source headers said `Copyright (C) 2026 Lumogis`. "Lumogis" is a product name, not a legal entity, so the notice pointed at no one.
- The desktop search client named the maintainer personally, "trading as Lumogis".

Ownership of Lumogis has moved to **Proptagon Pty Ltd**, an Australian company.

Separately, GitHub listed the public repository's licence as "Other". GitHub identifies a licence by matching the `LICENSE` file against the standard text. Eight lines of project notice above the FSF text (ADR 032) broke that match.

## Decision

**Proptagon Pty Ltd is the copyright holder of Lumogis.** "Lumogis" stays the product name. The licence is unchanged: `AGPL-3.0-only`.

- **Headers and metadata.** Every first-party header reads `Copyright (C) 2026 Proptagon Pty Ltd`; 2026 is the year of the first commit. The same holder appears in:
  - the Tauri `copyright` fields;
  - the `lumogis-search` README;
  - the `authors` of both Tauri crates.
- **`LICENSE`** contains only the unmodified FSF GNU AGPLv3 text, starting at "GNU AFFERO GENERAL PUBLIC LICENSE".
- **`NOTICE`** (repository root) carries the project notice: the copyright line, "version 3 only (not any later version)" and `SPDX-License-Identifier: AGPL-3.0-only`. It replaces the notice ADR 032 put above the FSF text, with the same legal effect.
- **Export gates.** `check_license_file` in `scripts/check-main-hygiene.sh` and `scripts/check-public-export.sh` enforces this layout. `LICENSE` must start with the FSF title. `NOTICE` must exist, carry `AGPL-3.0-only`, and contain no "or later" grant.
- **Contributor licence agreement.** `CONTRIBUTING.md` names Proptagon Pty Ltd as the party receiving the CLA licence. It explains the CLA's purpose: without it, Proptagon could use a contribution only under the AGPL, like everyone else. The summary matches CLA version 2.0:
  - copyright and patent licences to Proptagon, with Apache-style patent termination;
  - contributors keep their copyright;
  - rights already granted under the AGPL are irrevocable and stay in place;
  - third-party code must be identified and compatible with `AGPL-3.0-only`;
  - moral-rights consent in the form Australian law requires;
  - Proptagon may assign the agreement.

  The full text stays in the CLA Assistant gist linked from `CONTRIBUTING.md`; there is no `CLA.md` in the repository.
- **Security policy.** `SECURITY.md` (both copies) says the policy's "we", including the safe-harbour commitment, means Proptagon Pty Ltd.

## Alternatives considered

- **Not chosen: keep the notice at the top of `LICENSE`.** Same legal effect, but GitHub keeps showing "Other", and so does any other tool that matches the standard text.
- **Not chosen: name the file `COPYRIGHT`.** Either name works. `NOTICE` is the more widely recognised name for a short notice file next to `LICENSE`.
- **Not chosen: a year range `2025-2026`.** The repository's first commit is from 2026, so a single year is accurate.
- **Not chosen: restore `CLA.md` in the repository.** The maintainer decided on 2026-11-15 to keep the CLA text only where CLA Assistant reads it, to avoid two copies drifting apart.

## Consequences

- New source files take `SPDX-License-Identifier: AGPL-3.0-only` and `Copyright (C) 2026 Proptagon Pty Ltd`. The export gates check the SPDX identifier, not the holder string.
- Any edit that puts text into `LICENSE` above the FSF title fails both export gates. Project-specific licence wording goes into `NOTICE`.
- No outside contributor signed CLA version 1.0; the only outside pull request was closed unmerged. No earlier contributor grants need to move, and every contributor signs version 2.0.
- GitHub should report the repository licence as AGPL-3.0 from the first public publish that carries this change.

## Revisit conditions

- **The holder changes again** (for example a sale or a restructure). Update `NOTICE`, the headers, the CLA party and `SECURITY.md` in one pass, and supersede this ADR.
- **The company number (ACN) is wanted in the notice.** Add it to `NOTICE` and the CLA only, not to every header.
- **GitHub still shows "Other"** after a publish with this layout. Compare `LICENSE` byte for byte with `https://www.gnu.org/licenses/agpl-3.0.txt`.

## Linear linkage (Product OS)

- **Existing issue:** none
- **New issue needed:** yes — "Move Lumogis under Proptagon Pty Ltd: copyright holder, LICENSE/NOTICE, CLA v2.0" (`lane:release`, `gate:pre-main`)
- **Historical evidence only:** no

## Testing retrospective

- `orchestrator/tests/test_check_public_export_script.py`: the fixture writes an FSF-titled `LICENSE` and a `NOTICE`. 49 passed.
- `check_license_file` accepts the repository's `LICENSE`. It rejects a `LICENSE` with a header line, and a `NOTICE` that says `AGPL-3.0-or-later`.

## Status history

- 2026-12-05: Finalised by retrospective.
- 2026-12-07: public-boundary wording (LUM-1065)
- 2026-12-07: References reworded for the public tree (no change to the decision).
- 2026-12-25: links to ADR 229 became plain text; that record is no longer in this repository (no change to the decision).
