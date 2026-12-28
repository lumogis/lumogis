# ADR-358: Three household privacy levels and one check for every outbound use

**Status:** Finalised
**Created:** 2026-12-17
**Last updated:** 2026-12-18
**Decided by:** Thomas (2026-12-17); recorded in planning, revised in plan review (self-review, round 1)
**Finalised by:** verification 2026-12-18 (claude-opus-5-5)
**Linear:** LUM-1092
**Amends:** [ADR 147](147-lum-194-cloud-llm-privacy-mode.md) (policy values and the lock; the provider chokepoint stands), [ADR 227](227-lum-881-privacy-question-where-blocked.md) (the hint loses its lock row and names the level) and [ADR 309](309-lum-1061-settings-structure.md) (the online/local choice leaves the AI models page for its own Privacy page)

## Context

ADR 147 gave the household a two-value privacy mode, `local_only` (default) and `allow_cloud`, an admin lock that could only be set with `local_only`, and a per-member further restriction. The default's wording, "Local only: nothing leaves your machine", only governed online AI models. Web search would make that sentence untrue, and so would later lookups (reading a web page, weather, deep research). Each new outbound feature also tended to grow its own privacy comparison: Core had about 22 direct comparisons against the stored value outside the model file, and two of them read "anything that is not `local_only` is cloud", which would have opened online AI at any third value.

## Decision

The household has **three privacy levels**, ordered by what leaves the house and who receives it:

| Level | Stored | Online lookups | Online AI |
| --- | --- | --- | --- |
| Local only (default) | `local_only` | no | no |
| Local AI + online lookups | `allow_lookups` | yes | no |
| Online AI allowed | `allow_cloud` | yes | yes |

The household level is the most a member can use. Each member may choose a stricter level for themselves (`inherit`, `allow_lookups`, `local_only`); an explicit choice persists when the household level later rises, and `inherit` follows the household. While the household is on Local only, a member cannot clear a stored stricter choice back to `inherit`: clearing it would change nothing they can see then, but would loosen them silently the day the household level rises. With sign-in off, the household level applies. The **lock is removed**: Local only is the firm setting and only admins change the level. Stored values keep their meaning on upgrade (`local_only` → Local only, `allow_cloud` → Online AI allowed; locked households already hold `local_only`).

**One Core function** answers "may this member use X?": `services.privacy_mode.allows(user_id, use: OutboundUse) -> bool`, with `OutboundUse.ONLINE_LOOKUP` and `OutboundUse.ONLINE_AI`. `user_id=None` means the household level and is only for household-wide questions; a feature acting for a member passes that member, so the member's stricter choice binds it. It fails closed and never raises: an unreadable or unknown level, an unknown stored member choice, or an argument that is not an `OutboundUse` returns `False`; anything other than Online AI allowed keeps online AI off. Every check goes through it; `blocks_remote_models` remains only as the online-AI shorthand, and enforcement for models stays at the provider chokepoint of ADR 147.

**Outside the levels:** connections an admin sets up by hand (mailbox, Paperless, feeds, notifications, backup, remote access), each approved when it is set up; the update check, model downloads and the secure address, which carry nothing a member asked; and what a model or agent may do on its own (tool and action permissions). The privacy page says so in one line.

**Where it is set:** the level has its own page, **Settings → Privacy** (`/settings/privacy`, in Privacy and data), for admins (the household level) and members (their own). Settings → AI models keeps only the keys for online AI and points to the Privacy page. All three levels are shown from the start; the middle one is described by what it allows (online lookups, such as web search when an admin turns it on), never as sending anything before such a lookup exists.

**Rule for later features:** there are three levels. A new feature takes the level that matches what it sends and who receives it, by adding an `OutboundUse` member and its row in the level table. A new level needs a stated reason. A feature that fits none gets its own switch in Settings → Apps instead.

## Alternatives Considered

- **A separate switch per outbound feature (web search on/off beside privacy mode):** the default's promise would stop being true without the household changing anything, and each switch would need its own explanation.
- **Keep two values and treat web search as covered by `allow_cloud`:** households would have to allow online AI models just to search.
- **Keep the lock:** it never changed the effective policy (it could only be set with `local_only`) and only stopped admins from changing a setting only admins can change.
- **Let members loosen within a household range:** members may only be stricter, so the admin's level is a true ceiling.
- **A flag set (`allows(user, ONLINE_AI | ONLINE_LOOKUP)` meaning both):** one use per call is clearer at the call site and cannot be misread as "either".

## Consequences

- **Easier:** one place answers privacy questions for every outbound use; new features cite a level instead of inventing a rule; web search (LUM-56) needs no privacy logic of its own.
- **Harder:** the member choice column needed a migration (`105-privacy-levels.sql`: its CHECK refused the new value; the migration drops every CHECK on the column whatever its name and deletes the lock setting). An older Core would read a member's `allow_lookups` as `inherit`, so a rollback maps it to `local_only` first. Removing the lock fields and widening the enums is an accepted OpenAPI break (Lumogis Web is the only client and ships in the same change; the changed schemas are `InstancePrivacyMode`, `PrivacyUserRestriction`, `InstancePrivacySettings`, `MePrivacyModeResponse` and `SettingsUpdate`): oasdiff fails once where the change first lands on `dev`, private `main` and the public export, with no ignore file, as for ADR 325. Because the check never raises, a store that cannot be read now refuses online AI (chat falls back to a local model) instead of failing the request; with the egress ceiling switched on, an unreadable store at start-up leaves the online AI hosts off the ceiling until the next restart, instead of stopping the start.
- **Until the first lookup feature ships,** Local AI + online lookups behaves exactly like Local only.
- **Future chunks must know:** never compare stored privacy values directly; call `allows`. Enforcement for models stays at `get_llm_provider` / `is_model_enabled`. A test of every model surface at every level runs on the real policy chain and fails if any policy function is patched.
- **Known gap, older than this decision:** Settings → Privacy shows admins the household panel only, so an admin cannot set a stricter level for themselves there.

## Revisit conditions

- A feature sends something that no level describes honestly (for example, personal data to a third party that is not an AI service): give it its own switch, or state the reason for a fourth level.
- Members ask to loosen within a household range.
- A lookup turns out to carry member content beyond a few search words: move it to Online AI allowed.

## Status history

- 2026-12-17: Draft created in planning from Thomas's decision.
- 2026-12-17: Plan self-review — Consequences name the OpenAPI procedure and the store-error behaviour; decision unchanged.
- 2026-12-17: Revised during plan review, round 1 — the level moves to its own Settings → Privacy page and the middle level is shown from the start, described only by what it allows (Thomas's decisions); amends ADR 309; who may pass no member, why clearing a stricter choice is refused under Local only, and the start-up effect on the egress ceiling are now stated.
- 2026-12-18: Finalised in verification — implementation confirmed the decision (`services/privacy_mode.py` `allows`, `_effective_level`, `_refuse`; migration 105; Settings → Privacy). As built, an unknown stored member choice reads as Local only (was `inherit`), and the table's lookup column for the middle level reads "yes" (the member's own stricter choice still binds).
