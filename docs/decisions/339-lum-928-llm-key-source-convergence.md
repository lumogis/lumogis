# ADR-339: One key walk for "is this model on?" and the key resolver; legacy keys move to the system tier
**Status:** Finalised
**Created:** 2026-12-14
**Last updated:** 2026-12-14
**Decided by:** exploration and plan review; the sign-in-on consequence decided by the maintainer (2026-12-14)
**Finalised by:** verification 2026-12-14 (claude-opus-5-5)
**Linear:** LUM-928

## Context

Three pieces of code each decide whether a cloud model has a usable key. The availability rule behind `is_model_enabled` and `model_disabled_reason` is one. The chat-time resolver `effective_api_key` is another. The member's AI keys read model is the third. With sign-in on, they agree. With sign-in off, the availability rule still reads a fourth source, plaintext keys in `app_settings` written by the legacy dashboard, which the resolver never reads. It also lets an environment key count after the member has switched their own key off, and callers with no user (the dashboard, the LibreChat config, the household default) skip the household and system keys the resolver uses. Each mismatch shows a model as usable that then fails, or hides one that works. Since the model picker explains why a model is off ([ADR 227](227-lum-881-privacy-question-where-blocked.md)), that reads as a wrong explanation. [ADR 244](244-lum-889-auth-off-web-llm-key.md) closed the first half of this and recorded these three gaps.

## Decision

The resolver's walk is the only rule: user → household → system → environment, where the environment counts only with sign-in off, and a member's switched-off key stops the walk. One metadata helper returns the tier the resolver would use, for a caller with or without a user. The availability rule, the model list hint and the dashboard's key status read that helper, and the `app_settings` branch is removed. The AI keys page keeps its own walk over the same rule, and a test holds it equal to the helper. With sign-in off, the screens that show the household's view (the dashboard, the LibreChat model list, the household default) look through the single sign-in-off user, who is the user chat runs as. With sign-in off, a boot step moves each LLM key held in `app_settings` into the encrypted system tier, reads it back, and deletes the plaintext row. It never changes the key chat uses today: when a system key or an environment key with a different value already exists, the plaintext copy is left in place, unused, and logged. A plaintext copy equal to a usable environment key is deleted rather than moved, so the environment key keeps its place. It never deletes the only readable copy: an existing system key that cannot be read leaves the plaintext row alone. The legacy settings endpoint writes keys through the same step, after the rest of its request has been validated. Writing or deleting a household or system LLM key clears the cached model adapters.

This amends [ADR 026](026-llm-provider-keys-per-user.md), which said a migration from plaintext `app_settings` must be explicit. With sign-in off the move is now automatic, into the system tier. With sign-in on nothing moves, and the explicit per-user migration script of ADR 026 remains the path.

## Alternatives Considered

- **Move the keys into the household tier:** it outranks an existing system key, and it means "shared with members on purpose", which a legacy dashboard key never was.
- **Move the keys into the single sign-in-off user's own row:** callers with no user cannot see that row, so the dashboard and the household default would disagree with chat.
- **Teach the resolver to read `app_settings` as a fifth source:** keeps plaintext secrets in the database and lengthens the order every reader must copy.
- **Drop the `app_settings` branch with no move:** installs whose only key is there would see their models switch off and the dashboard key form fail silently.

## Consequences

- The picker, the chat gate, the model list and the AI keys page cannot disagree about a key again. A new key source has to be added to the one helper, which the agreement test runs against the resolver.
- LLM keys are no longer stored in plaintext in `app_settings`. Backups made after the move hold them encrypted only.
- With sign-in off, a switched-off key in Lumogis Web now hides its model even when an environment key exists, as the resolver already did.
- A household or system key change takes effect without a restart.
- **Harder:** an install that moved its keys with sign-in off and later turns sign-in on now shares the operator's key with every member who has not switched their own key off. Before, the key went inert at that switch. Privacy mode still applies. The upgrade notes say this and say how to remove the key.
- Keys for models outside the built-in vendor list cannot be moved (no encrypted home exists for them). They stay where they are, are logged once, and no longer count as available, matching the resolver.
- Future work must not read `app_settings` for an LLM key.

## Revisit conditions

- Sign-in off becomes a multi-user mode, or its single user is no longer `"default"`. Re-check the target tier and the no-user walk.
- A vendor without a built-in connector becomes common in `models.yaml`. Give unmapped keys an encrypted home instead of leaving them behind.
- A key source is added (for example managed keys). It joins the one helper and the agreement test, or this decision is reopened.
- The household default or LibreChat config must show shared-key models with sign-in on. That needs a resolver path for callers with no user, which this decision deliberately leaves out.

## Status history
- 2026-12-14: Draft created in exploration
- 2026-12-14: Revised during plan review — the move skips a key whose environment or existing system value differs and keeps the plaintext row beside an unreadable system key; with sign-in off the household-view screens use the single sign-in-off user; the AI keys page is held equal by a test.
- 2026-12-14: Revised during implementation review — a plaintext copy equal to the environment key is deleted, not moved; the settings endpoint writes keys only after the rest of the request is valid.
- 2026-12-14: Finalised by verification — implementation confirmed the decision.
