# ADR-454: Chat prepares Home Assistant automations, and the component saves them

**Status:** Finalised
**Created:** 2026-12-28
**Last updated:** 2026-12-28
**Decided by:** the owner: Lumogis may write automations, with a card and a yes each time (2026-12-28; reverses the decision of 2026-11-10); design by exploration, plan and plan review (claude-opus-5-6, claude-sonnet-5-6, ChatGPT)
**Finalised by:** verification 2026-12-28 (claude-opus-5-6)
**Linear:** LUM-1220 (with LUM-907, LUM-1212, LUM-1214)

## Context

A member wants "kitchen light off at 11 every night". Home Assistant saves automations only for an administrator. Lumogis's connection is an ordinary account on purpose: an administrator's key could operate everything, the front door included.

An automation acts later, when nobody is looking. A misread command is noticed at once; a misread automation may be noticed weeks later.

## Decision

1. **The model at home fills fields from the member's own message, and nothing else.** It sees no device list, document or earlier answer. It names devices in the member's words; code finds them, with the code the speakers use (ADR 444).
2. **Code decides.** Clock times, days, offsets, durations, the start and what to do are read from the message by code wherever the message says them plainly; where the model disagrees, the message wins or Lumogis asks. A device the message doesn't name never gets on the card. **Every word of the message must be understood in its place, or there is no card**, and the answer quotes what was not understood. The card's words come from the fields that will be saved, never from the model.
3. **One start, days of the week, and things to switch.** The device that starts an automation may only be switched back by it ("when the fan has been on for 30 minutes, turn it off"), so none can start itself again. No conditions, second times, durations, exceptions, scenes, scripts or messages. Changing and deleting stay in Home Assistant.
4. **The press checks everything again on fresh facts**, the rooms included, and compares the words with the ones on the card.
5. **Lumogis's own component saves it.** Core calls `lumogis.save_automation` with a one-time number and nothing else, because every Home Assistant account may call a service. The component fetches the automation from Core with its speaker token, checks it with rules of its own, adds it to the end of `automations.yaml`, loads it and reports what happened. The file is never rewritten, so comments and hand-written automations stay.
6. **Off limits stays off limits** (ADR 374): locks, alarms, garage, gate and door openers and the admin's list are never switched, checked when the card is made, at the press, and in the component. Unlike a command, an automation is refused when a device is unavailable (an unavailable group hides its members) or when the room lists can't be read completely. A lock or door may start an automation, which only reads it.

## Alternatives Considered

- **An administrator's key in Lumogis:** it could operate everything.
- **Sending the automation in the service call:** any Home Assistant account could save one past the rules.
- **Clicking through Home Assistant's pages:** needs an administrator's sign-in, and the home model can't do it reliably.
- **Running the schedule in Lumogis:** it stops when Lumogis is down and is not visible in Home Assistant.
- **Home Assistant's own editor code, called from inside:** it rewrites the whole file and loses comments.
- **Lists of dangerous words ("except", "only", "but"):** tried first. Two reviews found ordinary sentences past every list. Asking that every word is understood turns the default round.
- **Repairing typing mistakes in verbs:** one letter turns "abzuschalten" (off) into "anzuschalten" (on). A misspelled verb gets a sentence instead of a card.

## Consequences

**Easier:** an automation in one sentence. It runs without Lumogis, and an administrator sees it beside the others.

**Harder:** unusual wording gets a sentence instead of a card. New everyday words are added to `services/automation_words.py`, and only words that could never limit a wish may be passed over.

**Limits to know:**
- Which device is meant is the model's reading of the member's words; the card shows the device and its room.
- A device put off limits later stays in automations saved before. The component can't know the admin's list.
- A device an automation switches can set off others.
- Home Assistant's editor holds a lock Lumogis can't reach. An edit saved in the same millisecond as an automation from Lumogis could be lost.
- Without a graphics card the question takes about a minute, close to the limit after which the message is answered as an ordinary one.

## Revisit conditions

- Home Assistant gives ordinary accounts or integrations a supported way to save automations.
- Members want to change or delete automations from chat.
- A better home model reads wishes well enough that fewer words need to be known.

## Status history
- 2026-12-28: Finalised by verification. Tried with Home Assistant 2026.12.3 in a throwaway house and with the real Gemma 4 12B. Not yet tried in a real home.
