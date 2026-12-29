# ADR-389: Clean a question, let the member approve it, send exactly that, put the values back

**Status:** Finalised
**Created:** 2026-12-23
**Last updated:** 2026-12-26
**Decided by:** Thomas (2026-12-23, plan for online models with names and numbers hidden); detailed in planning (claude-opus-5-6)
**Finalised by:** verification 2026-12-23 (claude-opus-5-6)
**Linear:** LUM-1126
**Builds on:** [ADR 378](378-lum-1124-text-cleaner.md) (the text cleaner), [ADR 386](386-lum-1125-cleaned-privacy-level.md) (the level and the lock)

## Context

ADR 386 lets an online call through at "Online AI, cleaned" only with text a member approved. Something has to make that text, show it, send it unchanged and make the answer readable again. The cleaner misses things, so the member's look at the text is part of the protection.

Decided by Thomas: a member approves **every** online question. Bank statements, payslips, tax papers and ID documents stay home even cleaned. A single amount is hidden and can be shown. A question carries at most one page of extracts. Health stays home unless the member turned it on. In doubt a word is hidden, and the member can show or hide single words. Labels inside web addresses are never replaced.

## Decision

**One message.** Core builds one plain text: a few earlier turns, up to 3,000 characters of passages from the Library or attached files, and the question, with a fixed instruction beside it. The preview shows literally what is sent. No chat turns, tools, memory, personal instructions or pictures.

**What stays home** is decided before cleaning, by word and pattern rules in English and German (`services/stay_home.py`). They lean to "home". A paper is judged by its name and beginning too, not only by the passage that was found. An earlier **answer** goes only when Core can show what it was made from; any other answer may quote a payslip or a photo.

**Labels.** Every hidden value becomes a label such as `[PERSON_1]`, the same one for a whole chat (`services/labels.py`). Core looks for further mentions the cleaner missed, and looks at the finished message once more. A surname that two people share gets a label of its own. (2026-12-26: a "Mr" or "Herr" and a "Mrs" or "Frau" of one surname are two people; a label an earlier turn gave a name stays. A full name without a title and a "Frau" or "Mr" of the same surname still count as one person when only one fits.) ID, bank and card numbers can't be shown again.

**Approval.** The preview lives in Core's memory for 30 minutes. Sending needs the digest of the text that was shown; the lock of ADR 386 checks the same digest at the call. The flag, the level, the model and the health choice are read again. An approval is used once; if the online model fails, the same text may be sent again.

**The way back.** Values are put back while the answer streams. Text is held until the unbroken run it stands in has ended, and a label that is part of anything that could become a link stays a label. A label Core does not know reads "[name missing]".

**Record.** The sent text and its label list are saved on the answer's own row (`web_messages.cleaned`) before anything is sent, so deleting the chat deletes them. The activity record holds the way, the model and the number of hidden items, never a value. The saved answer holds the real values again, so it is marked as kept at home: Auto keeps the chat home, the chat keeps the model it had, and no follow-up questions are asked online under it.

**Any failure before the send means nothing is sent.** The local answer stays.

## Alternatives considered

- **Stand-in names instead of labels.** A stand-in that is not put back looks like a fact.
- **A model that judges what is health or a money paper.** Seconds more, with misses of its own; the member reads the text anyway.
- **Chat turns as separate messages.** The preview would then be a picture of the message, not the message.
- **Previews in the database.** They would outlive their use and hold the household's names in one more place.

## Consequences

- **Easier:** everything about a cleaned question is in one module, and one place in Core makes approvals (a test pins it).
- **Harder:** the word rules need upkeep, and they keep some harmless questions at home.
- A restart loses open previews; the member asks for a new one. Labels of a chat that is not saved are kept for 12 hours.
- A question that names more than 150 people and numbers stays home.
- **Known limits:** two people with the same single first name share a label. A scan without readable text stays home, but a scanned payslip with text and without its usual words does not. Characters that only look like other letters can pass Core's own search. The preview is what catches these.
- **Rolling back:** migration 117 only adds; its rollback drops the record of what was sent and the health choices.

## Revisit conditions

- Members approve without reading: then the preview does not protect.
- Whole documents, or answers without a person, should go online cleaned.
- Core runs as more than one process: previews then need a shared place.

## Status history

- 2026-12-23: Draft in planning; the critique added the proof an earlier answer needs and the kept-at-home mark on the restored one.
- 2026-12-23: Finalised in verification.
- 2026-12-23: The feature flag is removed; the routes always exist and **Approval** reads the level, the model and the health choice. The household's list of names to hide is [ADR 403](403-lum-1128-names-to-hide.md).
- 2026-12-25: Amended (LUM-1167). The health choice covers everything the preview looked at, not only the text that is sent: health in a file name or in a part that was cut off stops the send when the choice is turned off before approving. Answers that were not streamed save their steps too, and an answer whose steps could not be saved is marked as kept at home, so neither passes for an answer Core knows everything about.
- 2026-12-26: Repairs after a second code review (LUM-1126). A mail attachment or Paperless document is judged, and named to the member, by its name in the Library; without a Library row, or when the lookup fails, it stays home. An earlier answer whose source has no saved snippet stays home. A temporary chat past its time gives no labels and no answers to the next preview. A word the member hid in an earlier turn can be shown again. Known limit: a photo in Paperless whose title has no file ending is not seen as a photo; the text read from it is judged by its words.
