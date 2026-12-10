# ADR 034: Linear ↔ repo evidence index (maintainer register)

> Status: **SUPERSEDED by [ADR-203](203-lum-300-retire-linear-evidence-index.md) (2026-08-04, LUM-300).** The register, its four scripts and its skill gates are removed; `drift_check.mjs` is the sole Product OS linkage layer. This file is retained as the record of what was built and why — do not implement from it.
> Last reviewed: 2026-07-12
> Verified against commit: f75554a
> Notes: This register remains the canonical description of the Linear evidence index, but the **ADR number collides** with `docs/decisions/034-agent-harness-foundation-terminology-and-boundaries.md`. Filename prefixes **049–161** are already in use under `docs/decisions/` (including duplicate clusters on **053**, **059**, **060**, **061**, **063**, **064**, **072** (`072-lum-398-*.md` and `072-lum-401-*.md`), **074** (`074-lum-162-*.md` and `074-lum-178-*.md`), **098** (`098-lum-93-*.md` and `098-lum-185-*.md`), **101** (four **`101-lum-*`** files), **147** (three **`147-lum-*`** files), **154** (three **`154-lum-*`** files), **156** (three **`156-lum-*`** files), plus **`065-lum-320-doctor-v2-shell-fix-remediation.md`** through **`161-lum-606-607-capture-inbox-archive.md`**). A coordinated rename must use a **non-colliding** slug (for example **`162+`**) — **not** **053** / **061** / **063** / **064** / **065**–**161**. Coordinate with the **046** / **072** / **074** pair renames if multiple new numbers are needed in one pass.

**Status:** Superseded (2026-08-04 — ADR-203)  
**Created:** 2026-05-07  
**Last updated:** 2026-05-07  
**Decided by:** planning (LUM-86) + verification  
**Finalised by:** verification 2026-05-07 (Composer)  
**Linear:** LUM-86 (CSV **CLOSEOUT-EVIDENCE-2026-05-03**)  
**Exploration:** none (devtools governance artefact; spec-backed)  

## Context

**ADR 033** (**plan ↔ Linear** linkage / **LUM-9**) enforces classification on individual **plan** files; parallel **exploration ↔ Linear** tooling (**LUM-10**) covers **explorations**. Operators still need an **additive, read-mostly join table** spanning **many `LUM-###`** × **many evidence paths** (plans, explorations, portfolio, docs, reports) without turning that markdown into backlog truth or replacing LUM-9/LUM-10 checkers.

## Decision

1. **Canonical register:** Committed **`cursor/evidence/linear-evidence-index.md`** — markdown pipe-table, **priority and status live in Linear**, not duplicated as execution queue in-repo (banner + maintainer **`cursor/evidence/README.md`** spell this out).

2. **Read-only tooling (maintainer tooling repo, no Linear API keys in new scripts):**
   - An index checker — validates table shape (including separator-row skip), enums, **`LUM-\d+`**, tooling vs **`docs/`** containment (`existsSync` before `realpathSync`), **`--json`** / **`--strict-docs`**.
   - A seeding script — joins the issue ID map to the tracker export (UUID → identifier); stdout only.
   - A suggestion script — proposes rows from implementation plans and explorations.

3. **`node:test`** fixtures as the regression gate.

4. **Relationship to LUM-9/LUM-10:** The index **aggregates** and **documents** linkage; **`check_plan_linear_linkage.mjs`** / **`check_exploration_linear_linkage.mjs`** remain authoritative for **single-file** classification. Index **Role** aligns with grandfather **`evidence_role`** (**including `superseded`**) where seeded from registry-backed rows.

## Alternatives considered

- **Database or Linear custom fields alone** — rejected for offline maintainer ergonomics and diffable evidence in-repo.  
- **Replace LUM-9/LUM-10 with the index** — rejected; violates plan scope and loses per-file gates.  
- **CI-required index on every PR** — explicitly **deferred** (design § follow-up register / LUM-87 style automation).

## Consequences

- **Positive:** One place for cross-artifact **`LUM-###`** ↔ path lookup; repeatable refresh via seed/suggest helpers; deterministic validation for typos/path drift where rows exist.
- **Negative:** Manual stewardship (operators merge seed stdout, reconcile unmappable CSV rows such as FP-class repo-only refs); **`docs/decisions/**` rows warn when product checkout or paths are stale unless **`--strict-docs`**.

## Revisit conditions

- **`drift_check.mjs`** (or successors) optionally subprocess the index checker when automation centralises (**link existing drift / governance issues** rather than reinventing trackers).  
- **Verification auto-append** of index rows (**separate Linear child** when implemented — traceability anchored on programme / LUM-86).

## Status history

- 2026-05-07: Finalised by verification — scripts + **`cursor/evidence/*`** landed in the maintainer tooling repo; product repo records this ADR only.
- 2026-12-07: public-boundary wording (LUM-1065)
- 2026-12-07: References reworded for the public tree (no change to the decision).
