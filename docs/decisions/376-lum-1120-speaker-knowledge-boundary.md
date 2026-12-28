# ADR-376: Speakers keep Lumogis's knowledge from people they can't identify

**Status:** Finalised
**Created:** 2026-12-22
**Last updated:** 2026-12-22
**Decided by:** exploration (claude-opus-5-5), on the household owner's rule of 2026-12-22; revised in plan review (one round)
**Finalised by:** verification 2026-12-22 (claude-opus-5-5)
**Linear:** LUM-1120 (parent LUM-172)
**Amends:** [ADR 374](374-lum-907-ha-conversation-agent.md) (hand-off of questions, read aloud at the speaker, member speaker switches and per-speaker members removed; approvals go to admins; the component's Expose check added)
**Amended by:** [ADR 384](384-lum-1111-identified-speaker-answers.md) (an identified member hears their own things; this rule stays for everyone else)

## Context

ADR 374 made Lumogis the conversation agent of the household's Home Assistant speakers. The speaker's turn ran as a household principal that sees shared and system knowledge, so anyone at a speaker could get answers from the household's shared documents and knowledge graph. A personal question went to members' phones, sometimes to someone other than the person who asked. The household's owner replaced that rule before release. A person at a speaker may ask general questions and questions about the house, and may operate ordinary devices. Lumogis's knowledge, private or shared (documents, email, signals, calendars, notes, the knowledge graph), is only for a person the speaker can identify. Until speaker identification exists, nobody is identified. Who is home, and what the cameras saw, are also only for identified people.

Home Assistant answers some of those questions itself before Lumogis sees them: its built-in sentences say who is home, or whether a presence or motion sensor sees someone, for any entity exposed to Assist. Motion and presence sensors are exposed by default.

## Decision

A speaker turn is offered only the house tools (read the house, operate an ordinary device) and one new tool with no arguments, `ask_in_lumogis`. When it is called, or when everything the person asked about the house was personal, Core speaks one fixed sentence ("I can't tell who's asking, so please ask me that in Lumogis.") instead of the model's text, and ends the turn there without asking the model for more text. The knowledge tools, the hand-off of a question to a phone, its phone page, notification and read-aloud step, and the per-speaker member lists and member speaker switches are removed. A house command that the taint check stops, or that **Ask on the phone first** holds, still waits for approval, now on every enabled admin's phone. Lumogis's Home Assistant component still declares no control feature. It checks Assist's Expose list for people, device trackers, Frigate entities and motion, occupancy and presence sensors, and raises one fixable Repairs issue in Home Assistant. Fixing it un-exposes the listed entities from Assist, only when the admin confirms. That list is a floor, not a guarantee: other camera or location sensors the household exposes are its own call, and the warning says so. The check reads exposure without writing it and never stops the conversation agent from loading.

## Alternatives Considered

- **Prompt-only refusal:** the sentence would depend on a small local model's wording, and could not be tested exactly.
- **Classifying the question in Core before the model:** a second model call or a keyword list, which costs seconds per turn and misfires on house questions.
- **Declaring Home Assistant's control feature:** Home Assistant would then pass every status question *and* every "play …" request to Lumogis. That breaks media commands, adds a model turn to every status question and ends status answers while Lumogis is down.
- **Un-exposing people silently from the component:** it changes the household's Home Assistant settings without consent.
- **Guide text only:** no warning and nothing to test.
- **Keeping a per-member switch, or per-speaker members, for approvals:** keeps the per-member speaker settings this decision removes.
- **Editing the unreleased speaker migration in place:** databases that already ran it would keep columns the code no longer knows. A new migration drops them instead.

## Consequences

- At a speaker, no tool, context block or history can bring household knowledge into the turn. That holds whatever the model says; the fixed sentence only makes the answer clear.
- "Is the front door locked?" keeps working for anyone, from Home Assistant directly or from Lumogis's house view, and keeps working in Home Assistant while Lumogis is down.
- A model that answers a personal question from its own general knowledge instead of calling `ask_in_lumogis` leaks nothing but may mislead. The owner acceptance on the real house measures this with the household's 8B model.
- No phone is asked anything except to approve a house command. In a household with one admin, a command that needs approval while the admin is away expires after two minutes, and while every admin is in quiet hours no push is sent, so the speaker says it couldn't reach a phone.
- Ending the turn as soon as the fixed sentence is decided saves a model round, which on household hardware can be most of the speaker's time budget. A device command the model would only have asked for after that point is not run, and the person hears only the fixed sentence.
- A first name that is a household person gets the fixed sentence, an unknown name does not, so someone at a speaker can tell which names belong to the household. Those names are the household's own and already said at home; accepted.
- Un-exposing from Assist affects every Assist conversation on that Home Assistant, including the household's own Assist chats; other voice assistants keep their own settings.
- No per-member speaker data remains: nothing to export, remap or delete.
- The Expose check uses Home Assistant helpers that are not a documented public API. If they move, the component raises a non-fixable "couldn't check" issue instead.
- Many households see the Repairs issue right after install, because Home Assistant exposes motion and presence sensors by default.
- Home Assistant's own to-do intents still let anyone at a speaker add or tick items on exposed lists. That is Home Assistant's data, not Lumogis's, and the guide says so.
- Speaker identification, when built, gives knowledge back to an identified member by running that turn as the member. It does not add the knowledge tools back to the speaker principal.

## Implementation notes

Settled while building it, against the pinned test Home Assistant (2026.12.3):

- The speaker's tool list is exactly `house_state`, `house_timeline`, `house_act` and `ask_in_lumogis`. A model that names any other tool gets nothing run, because the loop refuses tools it was not offered.
- `loop.ask` takes one keyword-only `stop_when` callable, checked after each tool round. Only the speaker turn passes it; Lumogis Web passes none and its loop is unchanged. A `stop_when` that raises counts as "go on".
- A turn speaks the fixed sentence when `ask_in_lumogis` was called, or when a speaker-view house read found only personal things and no other house read in the turn answered. Precedence is: too late, then the fixed sentence, then the model's text. A device command done, refused or failed earlier in the same turn is said first in Core's own words, once each, and the whole fixed sentence always fits the speech limit.
- A house read is "personal only" when every name asked about matched only things a speaker may not read (a name that matched nothing is not personal), or when a timeline question names the cameras. A readable device whose name contains "camera" or a Frigate label (a camera plug, a car charger) is still read.
- Approval candidates are every enabled admin at the time of the request, and every read, approve and decline re-checks that the user is still an enabled admin, so a demotion inside the two-minute window takes effect at once.
- Migration 108 deletes any question rows, restricts `speaker_requests.kind` to `action`, and drops the hand-off columns and the member speaker-settings table. The approval claim columns stay, because approving uses them.
- The component reads exposure with the exposed-entities store's read-only `async_get_should_expose`. The module-level `async_should_expose` would store a default for every entity it is asked about. Every import from `homeassistant.components.homeassistant` is inside a function, so a moved helper raises the "couldn't check" issue instead of stopping the integration loading. The check runs at start, on Expose-list changes and on entity-registry changes, debounced by two seconds. The fix flow recomputes the list when the admin submits and aborts if it cannot. `repairs` is an after-dependency, not a dependency.
- Measured on the development machine's Ollama with the opt-in model evaluation (24 questions): `llama3.1:8b` sent 14 of 14 knowledge and presence questions to the fixed sentence, and none of the 10 house and general questions. `llama3.2:3b` sent 6 of 14, below the threshold of 12, after one round of prompt tuning. The 8B model's house turns took about 31 seconds there, over the speaker's time budget. Both are owner acceptance checks before release, and neither can leak household data, because none can reach the turn.

## Revisit conditions

- Speaker identification ships: the identified-member row of the rule replaces "nobody is identified", and this ADR's rule stays as the not-identified row.
- Home Assistant renames or removes the exposed-entities store's read-only `async_get_should_expose`, `async_listen_entity_updates` or `async_expose_entity`, or adds a documented exposure API for integrations.
- A household needs other camera stacks or presence-bearing sensors in the Expose check.
- Home Assistant changes which intents its control feature removes from local handling, or adds built-in sentences that read calendars, to-do items or camera events aloud.
- The household's 8B model fails to call `ask_in_lumogis` often enough in the owner acceptance that visitors are misled. Then consider a Core-side check of the final answer.
- A household wants a member other than an admin to approve speaker commands.

## Status history
- 2026-12-22: Draft created in exploration; amends ADR 374 (hand-off of questions, read aloud at the speaker, member speaker switches and per-speaker members removed; approvals go to admins; component Expose check added)
- 2026-12-22: Revised during plan review, round 1. The Expose check names Frigate entities (not all camera-derived entities) and is stated as a floor. It reads with the read-only exposure call and never blocks the agent loading. The turn ends once the fixed sentence is decided. Quiet hours, the name side-channel and the scope of un-exposing are recorded as consequences
- 2026-12-22: Finalised by verification. Implementation confirmed the decision; the implementation notes above record what building it settled, including the model evaluation results.
