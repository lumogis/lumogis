# ADR-406: The model points at the user's words, and a label is suggested, never made

**Status:** Finalised
**Created:** 2026-12-24
**Last updated:** 2026-12-24
**Decided by:** Thomas, in a design conversation on 2026-12-23; how the model is used was decided by measuring
**Finalised by:** verification 2026-12-24 (claude-opus-5-6)
**Linear:** LUM-1145
**Amends:** ADR-175 (rules by sender on the page, longer descriptions), ADR-402 (topics as further answers in the label question)

## Context
Rules had to be put together from fields, and by sender only after moving a mail. People wanted to say or write what they want, and to be told when a label is missing. Mail stays with the model on this computer, by default one with three billion parameters.

## Decision
- **Three small questions per sentence:** where should the mail go, who sends it, which words must the subject contain. Every answer must occur in the sentence, else it is dropped. Addresses are found without the model, and a place it names is matched to the existing labels and categories without it.
- **Each sentence ends as a rule, as a description, or named as not understood.** A description is the label's "What belongs here", which the sorting question already uses.
- **A sender is looked up, never guessed.** A name is compared with the people and companies that have written. One match is ticked, several are offered, none is a question.
- **Nothing is saved before Save**, and then all of it or nothing.
- **Older mail** that fits comes as the ticked list known from moving a mail, without mail the person moved or filed.
- **Suggestions come from twelve household topics** and from companies that write a lot. The mail check asks for the topic of a few unsorted mails; the page counts. A mail can't make a label, a rule or a description.
- **Six of the topics are also answers in the label question for Admin**, meaning "no label". If the user has labels of their own in Admin, a topic is not the last word: a further question offers only those, so that "Pets" can't take mail from a label "Dog".

## Measured (Llama 3.2 3B)
| Question | Right |
| --- | --- |
| The whole instruction at once, as lines or as JSON | 16 of 32 |
| Three small questions, sentences used for tuning | 32 of 32 |
| The same, sentences never used for tuning | 23 of 24 |
| The same with Qwen 2.5 7B, before the build | 21 of 24 |
| Category for a new label | 24 of 28 |
| Topic of a mail | 45 of 49 |
| Which known sender is meant by "the energy company" | 6 of 17, so not used |
| Label inside Admin, without topics and with the six | 17 and 20 of 26 |
| Labels of the user's own, label question alone: without topics, with them, with the further question | 9, 8 and 11 of 12 |
| The same after the whole sorting, where the category question comes first and is unchanged | 7 of 12 |
| Label inside Admin with nine topics, including tax, car and phone | 17 of 26, so not used |

## Alternatives considered
- **One JSON answer with a schema:** not chosen; half as good, and it sometimes ran on without end.
- **Letting the model name new labels freely:** not chosen; it copied sender names and subjects.
- **Letting the model choose the sender:** not chosen, see the table.
- **Doing this in the chat:** not chosen; the page has the list to check, and the box takes dictation.

## Consequences
**Easier:** labels and rules for a whole mailbox in one go, in English and German.
**Harder:** on a computer without a graphics card each sentence takes several seconds.
**Future work must know:**
- The questions and the topics were measured as they are. Change them only with a new run of `benchmarks/email_words_bank.py` and `benchmarks/email_sort_bank.py`.
- `email_taxonomy.add_rule` adds a rule without replacing all; a move uses its part for one sender, `add_sender_rule`. Priorities: -30 sender with words, -20 address, -10 company, 50 words.
- There are no exceptions in a rule.
- The category question doesn't know the user's own labels, so some of their mail ends in another category before the label is asked. A rule or a move corrects it.

## Revisit conditions
- A better default model can say who is meant, or read exceptions.
- The numbers of mails that make a suggestion (5 on a topic, 20 from a company) are too low or too high in real mailboxes.

## Tracker linkage
- LUM-1145. Before: LUM-1144, LUM-1146, LUM-1147.

## Testing retrospective
- Service, route and web tests, and a fully migrated Postgres. The model is measured apart from the tests, with made-up sentences and mails.
- The first list of topics made labels in Admin worse, which only the second measurement showed.
- A review found that sentences naming the label first gave everything to the wrong label; all test sentences had named it last.
- Not tried: real dictation on a phone, a real mailbox.

## Status history
- 2026-12-24: Finalised by verification.
