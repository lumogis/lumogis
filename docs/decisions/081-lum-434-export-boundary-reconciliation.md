# ADR 081: Export boundary reconciliation for Lumogis Search (LUM-434)

**Status:** Finalised
**Created:** 2026-06-05
**Last updated:** 2026-06-05
**Decided by:** LUM-434 (docs reconciliation after **LUM-432** extraction and **LUM-435** de-duplication)
**Finalised by:** LUM-434 implementation on **`dev`**

## Context

Programme **LUM-430** required a clear split between the **AGPL household search overlay** and the maintainer-only components. **LUM-329** chose Tauri 2 overlay behaviour; **LUM-398** added client-only distribution. An interim single-tree implementation drifted from the settled **LUM-329** intent (public **Lumogis Search**). **LUM-432** extracted **`clients/lumogis-search/`**; **ADR 080** records the export-split retrospective.

**LUM-434** reconciles the durable record: canonical product names, paths in the maintainer tree, and public-export self-containment.

## Decision

### Canonical boundary (as of 2026-06-05)

| Surface | Product | Public AGPL export |
| --- | --- | --- |
| Client-only memory-search overlay (Personas A/B) | **Lumogis Search** (`clients/lumogis-search/`) | **Included** |
| Future full native client | **Lumogis Desktop** | N/A (future) |

Further path detail is not repeated here.

### Public-export doc rule

Public-shipping ADRs and READMEs describe **Lumogis Search** on its own terms. They do **not** name maintainer-only trees, strip-list mechanics, or “removed/private desktop” framing.

### LUM-398 / LUM-329 relationship

- **LUM-329** — authority for **overlay behaviour** (hotkey, search contract, keychain, open/reveal).
- **LUM-398** — authority for **Persona B client-only distribution UX** (onboarding, role-gated settings); artefact is **Lumogis Search**, not an interim private tree.
- The interim colocation under a single proprietary tree was **implementation drift**, corrected by **LUM-432** / **LUM-435** / this ADR.

## Supersedes (path, export, and product naming only)

The following ADRs remain useful as **behaviour** and **as-shipped** records; their **path**, **export**, and **single-tree product** framing is superseded by this ADR and **ADR 080**:

- **[ADR 069](069-lum-329-tauri-search-overlay.md)** — overlay behaviour → implement at **`clients/lumogis-search/`**
- **[ADR 072](072-lum-398-client-only-overlay.md)** — Persona B distribution → **`clients/lumogis-search/`**

## Consequences

- **Easier:** One canonical boundary for assistants, export checks, and programme **LUM-430** children.
- **Harder:** Historical ADR bodies retain past-tense implementation notes; readers must check **Status** / **Supersedes** headers.

## Status history

- 2026-06-05: Finalised by LUM-434 reconciliation on **`dev`**.
- 2026-11-10: public-boundary wording (LUM-898).
- 2026-12-07: public-boundary wording (LUM-1065)
- 2026-12-07: References reworded for the public tree (no change to the decision).

## Relation to other decisions

- **[ADR 080](080-lum-430-lumogis-search-public-export.md)** — as-shipped export split evidence (**LUM-432**)
- **[ADR 042](042-kg-public-private-export-boundary.md)** — strip-list export mechanism

## Linear linkage

- **LUM-434**
- **Parent:** **LUM-430**
