# ADR-433: The morning message names the whole day

**Status:** Finalised
**Created:** 2026-12-26
**Last updated:** 2026-12-26
**Decided by:** the owner approved the full morning message without AI (25 December 2026); design by planning (claude-opus-5-6), with a critique by claude-sonnet-5-6
**Finalised by:** verification 2026-12-26 (claude-opus-5-6)
**Linear:** LUM-950
**Related:** [ADR 180](180-proactive-email-surfacing.md) (the email message this extends), [ADR 427](427-lum-1115-house-questions-by-room.md) (which entity is a door, window or sensor), [ADR 429](429-lum-1143-reminders.md) (reminders), [ADR 436](436-lum-37-add-a-calendar.md) (calendars)

## Context

At 7 in the morning a member got "3 emails need you today", and nothing when no email waited. Appointments, reminders and the state of the house were each in Lumogis, but no message brought them together.

## Decision

**One message, sent by the job that already sent it.** The hour, the lock, the two environment switches and the member's own switch stay. Every active member gets it, also without a mailbox. No model is involved. A new page, Today, shows everything in full.

**It is silent when there is nothing.** An appointment that begins today and is not over, a reminder, waiting email, bins or a *new* house fact is a reason to send. A house fact is new when it began in the last 24 hours. Older ones are named only when a message goes out anyway, so an empty battery does not ring every morning. Nothing is stored for this: it comes from Home Assistant's `last_changed`.

**The push names things, but email only by its number.** Web push is encrypted to the member's device, and reminders already work this way. When email is the only reason to send, the member's consent for email pushes is still asked.

**ntfy never gets the content of the morning message.** Whoever knows a topic's name can read it, and an open window is for burglars. The channel writes its own fixed text for this message and never uses the notification's. Other notifications, such as those about an email or a calendar entry, go through ntfy with their own text.

**The house part names what a household acts on:** leak, smoke, gas and carbon monoxide sensors that are on, openings that have been open for 10 minutes, bins today or tomorrow, low batteries, and safety things that are offline. An alarm sensor counts by its device class only, never by its name. A cover without a class counts only when its name says garage or gate, because it may be a blind.

**Bins come from the calendar of a waste integration.** The sensors of those integrations have free text, their calendars do not.

## Alternatives considered

- **Every offline device:** televisions and bulbs behind a wall switch are unavailable every night in every house.
- **Camera events of the night:** Frigate and Home Assistant already ring for these. A question in chat answers it.
- **Storing what was already said:** a table for what `last_changed` answers well enough.
- **Letting a model write it:** that is the AI brief (LUM-1202), which falls back to this message.
- **Reading `GET /api/states` for bins:** a calendar's state holds one event, so of two bins on one day one would be missing.

## Consequences

- After a restart of Home Assistant every house fact counts as new once.
- A battery that only reports a percentage never sends a message by itself, since its value moves all the time.
- A reminder that is due is named every morning until it is done.
- A member who never saved a time zone now gets the message at the server's hour (`TZ`), not at 7 UTC. Their quiet hours, for every notification, go by that zone too.
- A home without one of the two waste integrations sees no bins.
- Calendars that do not answer delay the members after them by some minutes.
- The page keeps what it read for a minute. There is no limit on how often a signed-in member can read the house, beyond the two reads at a time.

## Revisit conditions

- 10 percent, 10 minutes or 24 hours turn out wrong in real houses.
- Members want to choose the hour (LUM-669) or the parts.
- Another waste integration with a usable calendar is in use.

## Testing retrospective

The rules ran against an invented house of about 60 devices, partly with German names, and the job against a real Postgres. The code review found what the first tests had missed: the email consent could be passed by with an old house fact, and "Gas boiler active" was read as a gas alarm. Both are tests now. No real Home Assistant, phone or signed-in browser run was part of this. Those are checks before the public release.

## Status history

- 2026-12-26: Written and finalised by verification
- 2026-12-26: Amended after ChatGPT's review of the plan: quiet hours use the message's time zone, and a failed email count is no longer shown as a number
- 2026-12-29: Clarified (LUM-1228) that the rule about ntfy covers the morning message only; the owner keeps the text of other notifications and wants a warning about public servers instead
