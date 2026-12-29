# ADR-457: Facts a member confirms, in one Postgres table

**Status:** Finalised
**Created:** 2026-12-28
**Last updated:** 2026-12-29
**Decided by:** the owner (scope, 2026-12-28), design by plan and plan review (claude-opus-5-6, claude-sonnet-5-6, ChatGPT)
**Finalised by:** verification 2026-12-29 (claude-opus-5-6)
**Linear:** LUM-1222 (extends ADR 296)

## Context

Chat memory was a two or three sentence summary of each old chat, found by similarity. Small facts got lost in it, and "remember that ..." saved nothing although the model said it had. The model at home picks facts well but not reliably: it takes some jokes and other people's views as the writer's own, and swaps parent and child.

## Decision

- One table `facts` in Postgres, one row per fact, with the sentence the person said yes to. Fields for subject, relation, target and dates exist for later work and stay empty.
- "Remember that ..." is read by code and saved word for word. The model takes no part, and Lumogis claims to have saved only after the row is written. The first question or request after the fact goes to the model, and so does every message with a file. In doubt a sentence belongs to the fact: a request kept with it is quoted in the answer, a dropped fact would not be noticed. Such a fact is saved before the answer starts and stays saved if the answer then fails.
- The model at home only offers facts, after a chat went quiet, and only a model entry marked as tested for it (`facts_tested`). A person's tap saves them.
- Facts go into every Lumogis Web chat like "About you", under the same privacy rules. The answer shows which facts it used, found by comparing words.
- A deleted, corrected or refused fact leaves a mark of hashed words, so it is not offered again. A deleted or corrected one is also taken out of recalled chat summaries.
- Sharing changes the one row; there is no shared copy. A shared fact counts neither as the reader's own words nor as text from outside: a household member confirmed it.

## Alternatives Considered

- **The model decides when to save (a tool call):** small models claim to have saved without calling it.
- **A vector store for facts:** a second store to keep in step for at most 300 short lines.
- **Facts kept at home under Auto, like recalled chats:** facts are in every chat, so one fact would switch off Auto's online path.
- **Rewriting old chat summaries after a delete:** needs a model run per chat and can fail quietly.
- **Asking the model to mark the facts it used:** small models print the marks into the answer.

## Consequences

- The old chat itself still shows what was said; the delete dialog says so.
- Rows copied into a continued chat are marked, so another member's words are never noticed as one's own.
- A correction that only adds words other than "not" leaves no mark; the fact itself wins over an old summary.
- A paraphrase can slip past the marks or the "used" line.
- Erasing a member also deletes the facts they shared.
- Messages from before the update, and those of an older export, count as copied, so noticing starts with new messages.
- Other ways of saying "remember that" may not be recognised. The answering model is then told that nothing was saved, so it doesn't claim it.
- A request inside the fact's own sentence ("..., so stick batteries on the list") is found by known words. With others it stays in the fact's text and is not answered.

## Revisit conditions

- LUM-1195 brings family, places and events.
- Households reach the limit of 300 facts.

## Status history
- 2026-12-28: Draft created with the plan
- 2026-12-28: Revised during plan review, round 1: copied rows, shared facts and the tool check, limits of the marks
- 2026-12-29: Finalised by verification. Measured with the real Gemma 4 12B on invented messages and families: "remember that" 90 of 100 new messages right and nothing wrongly saved; noticing found 54 of 60 facts, 66 of 77 offers were right, and 7 of 24 tricky chats still got a wrong offer (goal 3), mostly true facts about friends; 34 of 40 questions were answered right (goal 36) and none of the 8 unrelated ones brought a fact up; the used line named a wrong fact in 1 of 40. Of 60 further messages with a request, several facts or an abbreviation, 50 were split right; none lost a fact, in 8 the request stayed in the fact's sentence. Not yet tried in a real home.
