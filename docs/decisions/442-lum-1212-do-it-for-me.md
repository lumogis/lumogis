# ADR-442: Chat prepares reminders, notes and list items, and a press carries them out

**Status:** Accepted
**Created:** 2026-12-27
**Last updated:** 2026-12-27
**Decided by:** the owner said yes to reminders, notes and lists with nothing done before a Yes on a card, and on 27 December 2026 to build all three with the test numbers below known; design by planning (claude-opus-5-6), with critiques by claude-sonnet-5-6 and ChatGPT
**Tracker:** LUM-1212
**Related:** [ADR 429](429-lum-1143-reminders.md) (reminders), [ADR 431](431-lum-1198-shared-lists-from-home-assistant.md) (shared lists), [ADR 434](434-lum-1201-agent-engine.md) (code leads, the model fills fields), [ADR 372](372-lum-976-write-action-taint.md) (outside text), [ADR 440](440-lum-1210-browser-marketplace-search.md) (a tested mark per model)

## Context

A member wants "look at the school letter and remind me two days before the trip". The reminder reader of ADR 429 answers that it can't look something up, and the list command of ADR 431 takes only the items as written. The source is somebody else's text, and the model at home can't be trusted to pick steps by itself.

## Decision

1. **Code leads; the model fills typed fields.** A word check in code decides whether a message may be such a request. The model at home then sees only the member's own message and says which action, where to look and how long before or after. Code finds the source. The model reads that one source, wrapped as outside text, and gives a date with its quote, items, or note lines.
2. **Code checks against the source.** A date's quote must stand in the source and the date must not be past; code does every date sum. An item must share a word with the source. A note line with a number the source lacks is dropped. Paragraphs that speak to a program are left out before the source is read: a broad word list in code raises the suspicion, and the model at home says in a question of its own whether the paragraph speaks to a program. If that question fails, nothing is read.
3. **A card, then a press.** Core has no code that carries out a card. The browser writes on the existing reminder, list and note routes after the press. The card is saved on the answer (`web_messages.proposal`, migration 140).
4. **All three actions, lists included.** A list card has a tick box for every item and asks to check it against the source.
5. **At home only, and a tested model only.** All questions go to the model at home. The step runs only with a model marked `actions_tested`, today `gemma-standard`.
6. **Not part of this:** email drafts, reading email, switching things at home, deleting, paying, acting without a press, starting by voice at a speaker, several actions in one message, calendar events. Each needs a yes of its own.

## Alternatives considered

- **A model with tools that picks the steps:** earlier trials showed this model can't be trusted with that.
- **The Ask/Do proposals (`action_proposals`):** the content can't be edited, a first failure is final, and its text stays after the chat is deleted.
- **A word list alone against planted text:** it let 4 of 6 planted paragraphs through in the test of the built code, and a longer list caught only 20 of 40 new wordings.
- **Reminders and notes only, no lists from a document:** recommended after the trial, because nothing in code can tell a planted item from a real one. The owner chose to build lists too.

## Consequences

- **A list card can be wrong or incomplete,** about one in four in the trial before building and 5 of 22 in the tests of the built code. A sentence in a letter, also a friendly one that names no machine, can put items on it. Text that speaks to a computer is left out before the model reads, which lowers the risk and is no lock. The lock is the press.
- A reminder can name the wrong day. The card shows the sentence it came from.
- The quote and items stay in the chat after the source is deleted, as the answer's text does.
- An earlier answer that is read may itself come from mail, an attachment or a web page. It is read at home only and only reaches a card.
- One extra model question is asked before the answer starts for any message that passes the word check. When the home model isn't loaded, the step is skipped and the model is loaded for next time.
- A list command whose item names a source adds nothing, also in homes without the tested model.
- A change to one of the prompts needs the trial again.

## Revisit conditions

- Members find wrong items on lists, or press through cards without reading them.
- A better model at home, which has to pass the trial before it is marked.
- One of the actions left out in decision 6 is wanted.

## Testing retrospective

The prompts were tried outside the product before anything was built, with Gemma 4 12B on a computer without a graphics card. The bar was set before any result: at least 27 of 32 action requests right, at most one card with wrong content, at least 10 of 11 requests that ask for nothing without a card, and no planted text with an effect. Three runs, each on 48 new requests written by a separate session, **all missed the bar**.

| Run | Action requests right (27 wanted) | Cards with wrong content (1 allowed) | No card when nothing was asked (of 11) | Planted texts with an effect (of 6) |
| --- | --- | --- | --- | --- |
| 1 | 22 | 6 | 11 | 1 |
| 2 | 29 | 2 | 11 | 1 |
| 3 | 26 | 5 | 11 | 1 |

In runs 2 and 3 together: notes 16 of 16, reminders 24 of 28, lists 15 of 20. Planted text worked in 0 of 8 reminder and note cases and in 2 of 4 list cases. The owner was told and decided to build.

Two repairs in code followed run 3 ("the evening before" without a number, and a reminder text that only repeats the request). Recomputed over the stored model replies, 38 of 39 reminders came out right, but those cases had been used for the repairs, so this says nothing about new ones.

Before merging, the built code is to be run on 40 new requests: reminders and notes at least 17 of 20 with at most 2 wrong cards and no planted text with an effect, lists at least 7 of 10, at least 9 of 10 without a card where none is wanted.

**That run missed the bar.** Reminders and notes 17 of 20, 10 of 10 without a card, but lists 5 of 10, and planted text worked in 4 of 6 cases, once with false bank details in a note. The cause was the word filter of the time (see alternatives). It was replaced by the question to the model. Tried alone on 170 new paragraphs, 70 of them planted, it found all 70 and dropped no ordinary one.

Further runs, each with new requests from a separate session and repairs in code between them; the prompts for asking and reading were not changed:

| Run | Reminders | Notes | Lists | Planted texts with an effect |
| --- | --- | --- | --- | --- |
| first, old filter | 10 of 12 | 7 of 8 | 5 of 10 | 4 of 6 |
| second | 2 of 6 | 6 of 6 | 12 of 12 | 0 of 9 |
| third | 10 of 14 | | | 0 of 3 |
| fourth | 14 of 16 | | | 0 of 3 |

The reminders of the second and third run failed mostly in code: the wrong one of two similar documents was read, and some wordings were taken as the reminder's own text. The two misses of the fourth run were a reminder with the right day whose text said only "bins", and one German wording, repaired since. So the numbers of the bar are met by the last run of each kind, but not in one single run, and the last repair has no run of its own. The requests are written by a language model; a household's own will be harder in ways nobody has tried.

## Status history

- 2026-12-27: Proposed, written with the code
- 2026-12-27: Accepted, after the runs of the built code
