# ADR-431: Shared lists come from Home Assistant, and chat adds to them without a model

**Status:** Finalised
**Created:** 2026-12-25
**Last updated:** 2026-12-25
**Decided by:** planning and plan review; scope approved by the owner
**Linear:** LUM-1198
**Builds on:** ADR 372 (writes after outside text), ADR 373 (read the house), ADR 374 (speakers and the one write path)

## Context

The household wants shared shopping and to-do lists: a page where everyone adds and ticks items, and "put milk on the shopping list" in chat. They go through Home Assistant. Lumogis's own lists for households without Home Assistant are not part of this.

Chat has no way to approve a write tool call ([ADR 372](372-lum-976-write-action-taint.md)): with outside text in the turn a write is forced to Ask and not run. The default local model has no tool calling at all. A model write tool would therefore rarely work, and when it did, text from a mail could reach it.

## Decision

1. Home Assistant is the only store. Lumogis keeps no copy. Without a connected Home Assistant there is no Lists item in the menu, and `/lists` says where lists come from.
2. Every household member sees every Home Assistant list and may add and tick. There are no rules between members. A list on the admin's off-limits list can be read but not changed.
3. List writes have their own check, `off_limits.check_list_call`: one `todo.*` entity, `add_item` and `update_item` only, validated text. The device check keeps refusing the `todo` domain, so no device path can reach lists and no list path can reach devices. Both build the same `CheckedCall`, and `ha_write` stays the only module that posts.
4. In chat, Core recognises a short fixed command in the member's own typed message, copies the item text from it, adds it and answers with a fixed sentence. No model runs and nothing Lumogis read is looked at.

## Why point 4 is not the idea ADR 372 rejected

ADR 372 rejected guessing from wording whether a *model's* call was wanted. Here there is no model call to judge: the whole message must match a command, the only input is what the member typed in this message, and the effect is one named list. Outside text cannot take part, whatever it says. A suggested follow-up question is the one place a model writes words a member can send with a tap, so suggested follow-ups never carry a list command.

## Alternatives Considered

- **A model tool with the normal rule for outside text:** does not run on the default model, and is mostly refused otherwise.
- **An approval card for chat tool calls:** worth having, and larger than this change.
- **Lumogis's own list table:** not wanted here; two stores to keep in step.
- **Adding `todo` to the device allowlist:** the word rules would block a list called "Garage", and stored speaker calls could then carry text.

## Consequences

- Chat adds work with every model, also with none, once per message, and Lumogis sends the item only to Home Assistant (which may sync a list to a service of its own, such as Todoist).
- Words that point at something ("these ingredients") are not taken as items. A chat where Core has answered about a list item tells the model never to claim an add.
- Every member sees every Home Assistant list; one list can't be hidden.
- Only the fixed phrases work, in English and German. Reading, ticking and removing in chat are not built.
- A message sent to an online model with names hidden (the preview panel) does not pass this path.
- Speakers are unchanged: Home Assistant handles list sentences there itself (ADR 374).
- A write that got no answer is never retried; the member is told to check the list.
