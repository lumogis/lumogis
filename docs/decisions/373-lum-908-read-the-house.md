# ADR-373: Read the house — Home Assistant and Frigate read tools for chat and voice

**Status:** Finalised
**Created:** 2026-12-21
**Last updated:** 2026-12-22
**Decided by:** exploration (claude-opus-5-5), revised in plan review (one round)
**Finalised by:** verification 2026-12-22 (claude-opus-5-5)
**Linear:** LUM-908 (parent LUM-172; with LUM-907)

## Context

Lumogis is to answer "what happened overnight?", "is the garage open?" and "did I lock up?" by voice (through the Home Assistant conversation agent) and in Lumogis chat. Home Assistant keeps the house's state, history and logbook, including what its own fast path did, and Frigate keeps camera events, both behind HTTP APIs on the home network. The owner decided that Frigate is its own read-only connection with a viewer account, that Lumogis reads everything including the off-limits lock, alarm and garage, and that nothing new is stored and no event stream is opened.

Two numbers shape the design. The default local model has an 8 192-token context, of which Core plans 6 144 tokens, and the chat tool loop allows two tool rounds. Raw upstream rows are large: about 500 characters per Frigate event and about 470 per logbook entry, so a busy night with a street-facing camera is roughly ten times the whole planned context.

## Decision

Lumogis gets two read-only chat tools, **`house_state`** and **`house_timeline`**, available to Lumogis chat and to the conversation endpoint alike, and offered only when Home Assistant is connected and switched on. `house_state` answers state questions from one `GET /api/states/<entity_id>` per named thing, resolved against a cached name index, with no history or logbook call. `house_timeline` answers "what happened" questions in one call: it reads the Home Assistant logbook, history for named things only, and, when connected, Frigate events for a window resolved in Home Assistant's own time zone, and merges them into one list of short lines. **Core, not the model, does the reading:** it drops Frigate false positives, groups bursts, ranks by notability (locks, alarms, doors, the off-limits devices and people first) and stops at **1 000 tokens per result**, with a footer that says how many items were left out. Windows are at most 48 hours. Home Assistant and Frigate are **household-tier connectors** set by an admin: Home Assistant with one long-lived token of a dedicated non-admin user, the same connector and token the conversation agent uses for control; Frigate with a viewer account (login to a JWT kept in memory), and its self-signed certificate **pinned by fingerprint** at "Test connection", never by turning verification off. House results are kept local when an automatic route goes online, as every tool result without a data label already is; a separate house label is added only when house lines first enter the gathered context of a request, where labels are counted. Core turns Home Assistant's raw states into words (a door sensor that is `on` is "open"), and says plainly when a switch that opens a door cannot tell whether the door is open. Camera snapshots are not shown in chat in this version; answers are text.

## Alternatives Considered

- **One thin tool per upstream endpoint, returning trimmed JSON:** raw rows overflow the planned context on a busy night, and the overnight question would need more tool rounds than the loop allows.
- **Reading through Home Assistant's MCP server:** Lumogis has no MCP client, the logbook and history are not confirmed there, and Frigate is not behind it.
- **Frigate through Home Assistant's Frigate integration:** contradicts the owner's decision that Frigate is its own connection, and exposes less than Frigate's own API.
- **Frigate's review items and AI-written review descriptions as the input:** better where present, but not testable against the test fixture; checked on the owner's house first.
- **Copying events into Lumogis on a schedule:** new storage, outside this decision; it is the later knowledge-graph stage.
- **A proxied camera image or a link to Frigate in chat:** a proxied image would keep camera pictures in saved chats longer than Frigate keeps them; a link works only at home and needs a Frigate login.
- **Turning TLS verification off for Frigate's self-signed certificate:** trusts any machine on the network.

## Consequences

**Easier:**
- The overnight question is one tool call that a small local model can answer from a dozen lines.
- Voice and chat answer the same way, from the same code.
- The timeline is a service function, so the house section of the morning brief can reuse it without chat.
- One Home Assistant credential, one address check and one off-switch for reading and control.

**Harder:**
- Core owns the notability ranking and grouping rules; a household with unusual devices may see the wrong items cut first until the list is tuned.
- The Frigate certificate pin must be re-confirmed when Frigate regenerates its certificate.
- Answers reach back only as far as Home Assistant's recorder and Frigate's retention keep data.

**Future work must know:**
- Raw Home Assistant or Frigate JSON never reaches the model; every house tool goes through the house service and its cap.
- House tool results are outside text for the write-action taint check, so a control call in the same turn as a house read is asked first.
- The off-limits devices are readable here; only operating them is blocked, and that rule lives in the conversation agent's control path.
- Questions about unexposed devices (the garage, the lock) reach Lumogis whether or not the conversation agent declares Home Assistant's control feature, so `house_state` is on the voice path in either case.

## Revisit conditions

- The owner's real night shows the 1 000-token cap cutting items a member asks about, or the grouping hiding a real event: revisit the cap and the notability order.
- The local default model changes (a larger default context, or a larger model), or tool rounds rise above two: revisit the cap and whether one tool per question type is still needed.
- Frigate's review list endpoint is confirmed to filter by time on the household's version and AI-written review descriptions are common: prefer review items as the camera input.
- Home Assistant adds a supported, compact "summary since" API, or its MCP server gains logbook and history for non-admin users and Lumogis gains an MCP client: revisit the REST readers.
- A household asks to see camera pictures in chat: build the proxied thumbnail (fetched on view, never stored in the chat).
- Child or guest roles arrive: decide which cameras and rooms each role may read.

## Status history
- 2026-12-21: Draft created in exploration
- 2026-12-21: Revised during plan review, round 1 — the separate house data label was dropped from this change because an unlabelled tool result is already kept local under Auto and the label's only effect, a reason string, is unreachable until house lines enter gathered context; state wording made part of the decision.
- 2026-12-22: Finalised by verification. Implementation confirmed the decision. Settled while building it: a non-admin Home Assistant token reads the states, logbook and history (Home Assistant 2026.12.3), and its logbook takes several entities in one comma-separated filter; the result is measured as `ceil(characters / 3)` tokens, stricter than Core's chars/4 estimate (the test night is 525 characters, 175 such tokens, against 2,604 characters raw); a Frigate viewer account may be refused Frigate's camera list, so the admin page falls back to the cameras of recent events; the smallest default model (`llama3.2:3b`) did not answer the three questions correctly in the opt-in model check (it invented a start date and sent a name as text instead of a list), so the household's own 8B model is the acceptance bar.
