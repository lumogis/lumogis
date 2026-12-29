# ADR-429: Reminders keep wall-clock time, ring from one table, and code reads the sentence

**Status:** Finalised
**Created:** 2026-12-25
**Last updated:** 2026-12-26
**Decided by:** the owner (25 December 2026: reminders once or repeating, from a page first and then from a sentence in chat, ringing in quiet hours too); design by planning (claude-opus-5-6), with a critique by claude-sonnet-5-6
**Finalised by:** verification 2026-12-25 (claude-opus-5-6)
**Linear:** LUM-1143
**Related:** [ADR 077](077-lum-189-notification-architecture.md) (notifications), [ADR 431](431-lum-1198-shared-lists-from-home-assistant.md) (Core answers a list command without a model)

## Context

A member wants to say "Remind me on Friday at 9 to call the plumber" and have the phone ring then. Before this, chat answered such a sentence with a model's promise that nothing kept. Notifications existed, but nothing a member could set for a time of their own.

## Decision

**One table, one sweep.** A reminder is a row with the text, date, time of day, time zone and repeat. A job reads the table every 30 seconds and rings what is due. There is no scheduled job per reminder, because the scheduler keeps its jobs in memory and a table survives a restart.

**Due first, then the ring.** The row moves to **Due** in a guarded update and only then the push goes out. A crash in between loses the sound, never the reminder. After downtime each missed reminder rings once and says when it was due. A reminder stays under **Due** until the member presses **Done** or snoozes it; **Done** deletes a one-time reminder, and there is no history.

**Wall-clock time.** The next instant is worked out from the date, the time and the zone each time, so 9:00 stays 9:00 when the clocks change. UTC is never assumed: without a known zone, Core asks for one.

**It rings in quiet hours by its type.** The person chose the time. The exemption belongs to the notification type `reminder_due`, not to a higher tier, which would have other effects. Each ring has a tag of its own, since a push that replaces an unread one makes no sound.

**ntfy never gets the text.** Anyone who knows a topic's name can read it. ntfy says "You have a reminder", and only on the member's own topic, never a household one. Web push is encrypted to the device and shows the member's words.

**Code reads the sentence, not a model.** Patterns in English and German turn the sentence into a draft (`services/reminder_text.py`). Core answers with a fixed text and a card before any model, search or retrieval runs, so it also works while no model is ready, and nothing leaves the computer.

**Nothing is saved before the member presses Set reminder.** The card shows the date and time that were read. Where the reader isn't sure, it says so and the card opens ready to change.

**A message that isn't recognised goes to the model with a short note** that the model can't set reminders and where to set one.

## Measured

- `llama3.2:3b` as the reader: 12 of 20 ordinary English sentences right, 6 to 15 seconds each on four processor cores. The mistakes were in plain dates ("on 1 March" became the 3rd).
- The patterns: all 36 sentences of the plan right, at once.
- New sentences, 40 each time (20 English, 20 German), written by a model that had not seen the reader: 23 right, then 30, then 34. In the third round none was wrong without asking the member to check, and none of 15 messages that aren't requests got a card. The plan asked for 36 of 40, so **that bar was not met on unseen sentences**. It was accepted because a miss costs a second try and never a wrong reminder set silently.
- With the note, `llama3.2:3b` pointed to the Reminders page in 2 of 3 missed sentences. In the third it named another reminders app. Without the note it claimed to have noted one of the three.

## Alternatives considered

- **A model reads the sentence:** wrong too often on the small model, slow, and different with every model.
- **Saving at once, with an undo:** a wrongly read date would be noticed when it's too late.
- **A scheduler job per reminder:** lost at every restart, or a second store to keep in step.
- **The existing routines table:** it holds registered code with an approval state, not a member's own words.
- **A date library:** none was in use, and none reads whole requests in both languages.
- **The push tier `urgent`:** rings in quiet hours, but changes other behaviour too.

## Consequences

- Repeats are daily, on weekdays, weekly on chosen days, monthly and yearly, and every few days, weeks, months or years (1 to 52). The rhythm counts from the start date, so downtime, a pause or a snooze doesn't move it. Hours, minutes, nights, a number above 52 and "the first Monday of the month" are refused in words.
- "Every 3 months" with no day named could start today or in three months, so the card asks the member to check.
- The reader is about 1,700 lines of patterns, plus its tests. A new way of saying a time is a new pattern and a test sentence.
- The card is not saved with the chat. After a reload the answer is there without it.
- A chat that uses the cleaned online path shows its own question first, so a reminder sentence doesn't get a card there.
- In the hour that a clock change repeats, "in two hours" may be one hour off.
- **Reminders** is always in the menu, so the phone's fifth tab is always **More**.
- Other features can reuse the schedule arithmetic and the list of due and coming reminders.
- A snooze that has not ended outlives a regular ring, so both ring. Saving one id again with other content is refused (`already_saved`) instead of keeping the first content silently.

## Revisit conditions

- Members miss a repeat such as "the first Monday of the month" or every few hours.
- The standard model reads dates reliably and fast: it could read what the patterns miss, still behind the same card.
- Reminders for another member, by voice, or from an email are asked for.

## Testing retrospective

The table's statements, export, import and account deletion ran against a real Postgres. Rings, quiet hours, tags and ntfy's fixed text are covered by unit tests. The page was looked at in a browser at phone and desktop size with a mocked server. A real push on a real phone in quiet hours is still to be tried at home.

## Status history

- 2026-12-25: Written and finalised by verification. The reader grew through three rounds of unseen sentences and review
- 2026-12-25: Amended at the owner's request (LUM-1203): reminders also repeat every few days, months and years, on the page and in chat. The column already held 1 to 52 for every repeat, so there is no migration.
- 2026-12-26: Repairs after ChatGPT's review of the plan: a snooze is kept past a regular ring, a changed second save is refused, the chat card says when nothing can ring, and the saved chat answer no longer says that nothing is set yet.
