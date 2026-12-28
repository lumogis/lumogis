# ADR-421: Other AI apps can't connect unless the household turns it on

**Status:** Finalised
**Created:** 2026-12-25
**Last updated:** 2026-12-25
**Decided by:** Thomas (2026-12-25); design by planning and plan review (claude-opus-5-6), with a critique by claude-sonnet-5-6
**Finalised by:** verification 2026-12-25 (claude-opus-5-6)
**Linear:** LUM-1192 (later: LUM-1193)
**Related:** ADR 128 and ADR 133 (MCP tools), ADR 130 (what a key may do), ADR 397 (phone keys), ADR 404 (MCP results and errors)

## Context

Lumogis offers tools to other AI apps, such as Claude Desktop and Cursor, over MCP. Settings had a page for their keys.

- A key can read chat summaries, notes, people and things. The household's privacy level does not apply, because the other app decides where the text goes.
- What an app saves goes to a store that only these tools read. Lumogis chat, search and Notes never show it.
- The connection answers only on the computer that runs Lumogis. It was not tried with the real Claude or ChatGPT app.
- Lumogis is meant to be used itself, not to be the store behind another assistant. Coding tools have better memories of their own.

## Decision

1. **Off by default.** `LUMOGIS_MCP_ENABLED` turns the connection on. Unset or any value other than `true`, `1`, `yes` or `on` is off.
2. **While off:** every request to `/mcp` gets 404 before any key is looked at, no key for an AI app can be made (403 `connected_ai_apps_off`), and Settings does not list **Connected AI apps**. The status pages, the tool list and `GET /capabilities` say the same.
3. **Keys made earlier are kept.** They open nothing while it is off. Their owner can still see and remove them at `/settings/connected-apps`, and they work again once it is on.
4. **Phone keys, speakers and the graph service's own endpoint are not affected.**
5. **Later, once Lumogis can be reached from outside the home:** AI apps may save notes, and read back only what AI apps saved. They get no documents, mail or chats.

## Alternatives Considered

- **Give AI apps the documents too:** rejected. It would take away reasons to use Lumogis itself.
- **Remove the code:** rejected. Saving from other apps builds on it.
- **A switch in Settings:** rejected. The page is meant to be hidden, and the change needs a restart anyway.
- **Leave out the route instead of refusing in the middleware:** rejected. One check that runs on each request is easier to test and fails to off.

## Consequences

- Whoever connected Cursor or Claude Desktop has to set the variable after the update. The upgrade page says how, and the Cursor bridge names the setting when it is refused.
- With the variable on, a key reads as much as before.

## Revisit conditions

- Remote access exists: build saving from other apps (LUM-1193) and leave out the wider read tools.

## Status history

- 2026-12-25: Decided by Thomas after a write-up of the options
- 2026-12-25: Finalised by verification, implementation confirmed the decision
