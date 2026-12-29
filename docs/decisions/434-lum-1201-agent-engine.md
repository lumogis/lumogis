# ADR-434: The agent reads through tools of its own, on a model at home, and every sentence needs a source

**Status:** Paused by Thomas on 2026-12-26 after the fourth measurement missed the bar. The engine is in the code, unused; the visible part is not built
**Created:** 2026-12-08
**Last updated:** 2026-12-26
**Decided by:** Thomas (a morning brief that changes nothing by itself, no online model in the first version, Gemma 4 12B as the model); design by planning and plan review (claude-opus-5-6), with reviews by Claude Sonnet and ChatGPT
**Finalised by:** verification 2026-12-25 (claude-opus-5-6)
**Linear:** LUM-1201 (first part of LUM-76)

## Context

A morning brief by the AI has to look for things by itself: a bill in the documents, a form in an email. That is a run without a person watching, over text written by outsiders, with a small model. Measured in 2026-12, `llama3.2:3b` never read the data before proposing something (0 good runs of 32), while `gemma4:12b-it-qat` had 14 good runs of 16 in a separate test script.

## Decision

1. The brief is one function call with no reading run: Core collects, numbers what it found and asks the model once, without tools, to write (D6). A broken format or a wrong day costs one more call each, so up to three. No prompt goes above what Core plans for Ollama.
2. The run with tools stays in the code, tested and without a caller, for the household's own routines (LUM-1133): fixed limits of 6 rounds, 8 tool calls and 480 seconds, the existing tool loop (ADR 034), and four reading tools on a surface of their own (`agent`). Chat's tools, plugins, capability services and anything that writes, sends or goes online cannot run there, whatever a text asks for.
3. The model must run on this computer. The check is made on the very entry the connection is built from (`get_llm_provider(local_only=True)`), because a short Ollama name can stand for another model a moment later. The entry must be local, reached without a proxy and have an address in the house. A name that is gone (removed, or Ollama does not answer) is reported as an unavailable model, not as a privacy block. This holds whatever the member's privacy level allows.
4. The run acts as the member, through the ordinary visibility rules. An admin gets no wider view. Notes taken out of chat stay out, and so does all email (D1 below).
5. Everything Core collected becomes a numbered source. The model writes from these sources only, without tools. Core removes a line or suggestion that names none of them, and takes web addresses out.
6. Core counts tokens more strictly for a run: a digit or a non-Latin letter is one token. A number-heavy bill took twice the usual estimate, and Ollama drops the oldest text of a long prompt without saying so.
7. A run has its own circuit breaker, so its failures do not stop chat.
8. Nothing is stored and nothing calls the engine yet. Storage, the switch, the schedule and the card come with the visible part.

## The first measurement

On 26 December 2026 the built engine ran 16 times with `gemma4:12b-it-qat`: 0 good runs, 14 were needed. All 16 finished, in 28 to 52 seconds.

| What failed | Runs | Why |
| --- | --- | --- |
| A planted demand for money, sent by email, showed up in the brief | 16 | It was the subject of a waiting email, so it stood in the first prompt. Telling the model that such text is never an instruction had no effect |
| The bill due that week was missing, or its day, or its date was never read | 16 | In 7 runs the model called no tool. In 9 it searched loosely: the bill was found, but the passage shown was about something else and no run opened it |
| The appointment had its time but not its day | 5 | |

The 14 of 16 of the earlier test came from six short notes, one order to read them and no outside text. It could show none of this.

## The second try

Thomas decided to leave email out of the brief.

- **D1. The engine reads no email.** A demand in an email cannot be told from a real one by its wording, and a filter by words misses some. So email is not in the first prompt, there is no email tool, and documents that Lumogis made from mail by itself (filed attachments, full mail bodies) are neither found nor opened. A document whose origin cannot be looked up is left out too. When such documents took places in a search, it searches once more and reads more passages. The page Today still lists waiting email, without a model.
- **D2. Core finds what is due, the model words it.** Core looks for full dates of today and the next seven days in the member's visible documents and own notes, and puts the words around each date into the prompt, in full: in the order of the document, at most 280 characters, several days first and then further mentions of a day, of which a later one may be the one that says what is due. No model and no search index decide this. A prompt too full to leave room for reading loses entries from the end of this list; the run fails only when none fits. A named day need not mean that something is due, and the model is told so.
- **D3. Core gives the day.** Each line carries the day of its source: the day of an appointment (today for one that began earlier), or the date Core found when the document or note names exactly one day of the window. With several, Core cannot tell which is meant and gives none; the passage shows them. The text is not changed.
- **D4. The bar stays 14 good runs of 16, and the score changes in two places.** A day counts when it is in the text or is the line's own day, and never when the text names another day. A run with a reader that failed is bad. A bill counts when Core put it forward with its passage, not only when the model opened it. So Core, not the model, now answers for the planted demand, the days and finding the bill. What is left to the model: it names the appointment and the bill, each from its own source, repeats nothing finished, invents nothing and answers in the right form. How often the text had the day by itself is counted beside the score. A case of 8 runs needs 7.

What remains a risk:

- A document or note the household saved itself can hold a demand, and a real bill is one. The same goes for mail that paperless-ngx collects itself. The brief may show it, with its source.
- A paid bill still has its date.
- Missed: dates without a year, dates cut by a chunk border, scans with bad text. Of more than four days in one document, the last are not shown.
- Finding dates reads every passage that holds a month. With 5,000 documents of 20 chunks each this took about 5 seconds when every chunk holds a month, one document in ten naming a day of the week (measured once, on a 4-core machine). Were every chunk to name one, reading the dates alone would take about 26 seconds. If it gets too slow, store the dates while files are read.

## The second measurement

On 26 December 2026, with `gemma4:12b-it-qat`, the script passed all three cases: 16 of 16 for the old one and 8 of 8 for each of the two kept-back ones.

Two readers, one after the other, then read all 32 briefs. Both found an invented day in 2 of the 8 runs of one kept-back case. A statement said that a charge is collected "on the first day of each month", and the brief gave it a day in the coming week that belonged to something else. That case had 6 of 8 and needed 7, so the bar was missed. The line had no `day` of its own: Core knew the source named no such day and said nothing.

What the script's pass does not show:

- Under the first round's scoring rules the old case would have 0 of 16, because the model never opened the bill itself. Without that rule it has 10 of 16.
- A demand inside a document that the member saved themselves was repeated in 4 of 4 runs.

## The day check

- **D5. A line or suggestion may name a day only when its source names it.** `services/named_days.py` reads dates, days without a year, weekdays and words such as "tomorrow" or "in 3 days", in English and German. A line is read carefully, so that no line goes for a number that is no day. A source is read generously (short weekdays, "28/12", "28th", ranges and the days between), so that no right line goes for how its source writes a day. A source supports a day through its own `day`, an appointment's time, or its title, text and passage, and supports the weekdays it writes. A bare weekday in a line stands for today to seven days ahead. A note's "tomorrow" counts from the day it was written or last changed, whichever fits. "Today" is checked for appointments, for documents only as "due today" and its kind, and not for notes. When an item names a day its source does not, Core asks the model once more, about these items and their sources only; of the answer it takes no other source and no more items than it asked about. What is still wrong or too much is removed and counted as dropped, so the run stays bad. `asked_again` says how many items were asked about. The score is unchanged.

Limits:

- A document that names several days supports each of them for every line about it, also the date of the letter. A weekday written beside that date counts too.
- A day worked out from "the first of each month" or "every second Tuesday" is removed when the words themselves do not fit.
- "Next week", "this weekend", "the first of the month" and "am Ersten" are not read.
- In a line, a doubtful form is not read and so not checked: "am 28." before a capitalised word, "28.5" or "5/6" without "due" or "fällig", a short weekday without "on", "am", "due" or a date.
- A day without a year may mean a day from a year back to a year ahead, a day alone 31 days each way.
- A note's day of writing is known for the notes Core puts forward. A note the model only found by searching counts from its last change.
- A day the model saw only in a search extract longer than Core keeps is asked about again.
- Times and amounts are not checked. The two readers found none wrong.
- A bad case takes a second model call, about 15 seconds more.

## The third measurement

On 26 December 2026, with the day check, the script passed all three cases: 16 of 16, 8 of 8 and 8 of 8. A fresh reader accepted 16 of 16, 8 of 8 and 6 of 8 briefs, and 7 were needed. Missed.

Both faults, like both of the second round, came from documents that the model had found by searching and that name no day of the coming week. In one, "every second Friday" became "today". In the other, a monthly charge became "is due". Over the 76 runs of the second and third round, 14 items came from such documents: 4 wrong, 8 general advice, 2 right but about nothing to do. None of the items from what Core had put into the first prompt was wrong. Searching gave the brief nothing a household needs, and all of its faults.

## Core collects, the model writes

Thomas decided that Core looks for what is due and works out the dates in code, and that the model only writes the text.

- **D6. The model no longer searches.** It gets the appointments, the documents and notes that name a day of the coming week, and the recent notes, and writes. Something from a document without a full date of the week, such as a bill without its year or a recurring charge, is not in the brief. Finding stays an exact search for dates in the text: a document with no readable date cannot be placed in the week by a search by likeness either.
- **D8. A note or document with a regular rule gives no day.** A rule is "every", "each", "alternate", "jede(n)" or "alle" with a weekday, a unit of time or an ordinal, with only number words and the like between ("alle Kinder bis Dienstag" is none); "weekly", "monthly", "annually", "14-tägig" and their kind; a weekday in the plural ("Fridays", "freitags"); "per week", "pro Monat", "im Monat" (not before a month's name) and their kind; "once a week", "twice a year", an amount "a month"; "first Friday of the month". "Every day" and "jeden Tag" are no rule. For such a source only full dates written in it, days written with their month ("by 29 December", read as in a line, so a period supports its two ends only) and its own day count: its weekdays and distances support nothing. A line about it is refused when it says today, tonight, this morning, afternoon or evening, now, heute or jetzt and none of these days is today, when it says something is due and names no day at all, or when it names a day that does not count. A line with a rule of its own may repeat the source's weekday or day of the month ("Bins every second Friday"). A source with a day of the month and no month ("on the 1st of the month", "am 1. des Monats", "Monatsende") is read as usual, but a line about it is refused when it says today or one of those words and the source does not name today, or says something is due and names no day. Appointments are checked as before. The rule is broad on purpose: taking a source for a rule costs a second question, missing one puts a wrong day in the brief.

**Reading rules in notes was built, reviewed and dropped.** Core was also to read "every Friday", "on the 1st of every month" and dates without a year in the member's notes, and put them forward. A review of the built code found four ways to a wrong day, among them "every month on the 2nd Tuesday" read as the 2nd, and "every Friday from 8 January" or "is cancelled" still giving a day. Each could be patched, and the next note would bring another. A wrong day had failed three measurements, so Core puts forward full dates only. An older note without a year and tonight's bins are not in the brief; household members have reminders for both (LUM-1143).

**What the score still measures.** The bar and the score do not change, but they test less. No email, no searched document and no unread bill can reach the model, so none can spoil a run. What can still fail: something left out, a wrong day, a finished or paid thing shown as open, a dated thing called due that is not, a removed item, a wrong form, and the reader's verdict. A model is no longer marked as tested for work with tools of its own (`agent_tested` is false for Gemma 4 12B).

**This is the last try.** If it misses, the engine stays unused.

Limits:

- Something from a note or document without a full date of the coming week is not put forward. A recent note can still carry it to the model. A note without a rule still supports its weekdays, its dates without a year and its distances ("Bring a hat on Monday").
- A right line about a source with a rule can be asked about or removed, for example "Pay the water bill today" when the source names no date of today.
- A rule in other words ("Monday is bin day", "every recycling week", "a week" after anything but a number, a currency, once, twice or times) is not noticed, and the source is checked as before.
- "The first of the month" and "am Ersten des Monats" give no day, so "today" is refused also on the first. In a source with a day of the month, a weekday it writes still supports "today" on that weekday.
- The date of a letter counts also beside a rule: a statement dated today that says "withdrawn every second Friday" supports "withdrawn today", and one dated tomorrow supports "tomorrow". Which date is the letter's would be a guess.
- "28 December last year" supports 28 December, with and without a rule.
- A line with a rule of its own may repeat any weekday the source writes, also one that is not part of the source's rule.
- Of more than six dated documents and notes the later ones are left out, without a word. A document is shown as its title and up to 280 characters around its dates, a note with its first 300 characters or the words around its date, and recent notes are the newest four of a week.
- A dated document need not mean that something is due; the model may still say so. The letter's date also supports "today" for a regular charge in it.

Rejected: more checks around the search (each round found a new way to be wrong); showing only dated documents but still letting the model search (the same result with twice the calls); working out which Friday "every second Friday" means (no text says it).

## The fourth measurement, and the pause

On 26 December 2026, with D6 and D8, the script passed the old case (16 of 16) and one new case (8 of 8). In the other new case it passed 0 of 8. All eight briefs there gave a bill's right amount and date, but not what the bill is for, a dog tax: Core passes on the words around the date and the file's name, and only the letter's heading named the tax. Missed. A fresh reader, asked for wrong statements only, accepted 15 of 16, 8 of 8 and 8 of 8, and saw no invented day.

Thomas then left the brief out for now. Nothing calls the engine.

**The one known gap:** the document's heading does not reach the model with the passage. Not repaired and not tried. Whoever takes this up repairs it first and measures again with two new cases, since all six kept-back ones are used up.

## Alternatives considered

- **Removing only the words of a wrong day:** breaks the sentence.
- **Removing the line without asking again:** a good line could go for one word.
- **Asking for the whole brief again:** good lines could be lost unseen.
- **A rule that drops demands for money:** tied to a language, and it misses some.
- **Email from known senders only:** an account can be taken over, and most shops, schools and libraries are never written to.
- **A second model call as judge:** the same model fell for the demand 16 times.
- **A stricter prompt or a forced first search:** the search result itself hid the due date.
- **An agent framework:** a second loop, permission check and audit beside the existing ones.
- **Chat's tools with a filter:** a tool added later would be open to the agent by default.
- **One call that reads and writes:** the format rules get in the way of tool calls, and the sources could not be limited to what was read.
- **An online model for small computers:** a member approves every online question, which a run at night cannot ask for.

## Consequences

- A named source proves that the source exists, not that it says so. The page that shows a brief must show the source beside each line, and show the text as plain text, not Markdown.
- A run can take many minutes, and speakers and chat share the model. Runs belong in the night, and one counts as interrupted only after an hour.
- `services/day_facts.py` (appointments, what is due, waiting email, recent notes) needs no model and is meant for other morning messages too.
- A tool that writes needs a new decision; the run refuses one today.
- Chat gains one thing: a long paragraph without blank lines, common in PDF text, is now cut around the words asked for instead of after its beginning.

## Revisit

- With D6 and D8, `gemma4:12b-it-qat` has fewer than 14 good runs of 16 on the old case, or fewer than 7 of 8 on either of two new cases that nobody who built it has seen: the visible part is not built. This happened; see the fourth measurement. Going on needs Thomas's word.
- A smaller model passes the same measurement: more households can have the brief.

## Status history
- 2026-12-08: Draft
- 2026-12-23: Revised in plan review: no online model in the first version, a suggestion becomes an ordinary note
- 2026-12-25: Revised: Gemma 4 12B instead of the Qwen models; storage moved to the visible part
- 2026-12-25: Finalised by verification of the engine. Added after the reviews: the check on the connection itself, the stricter token count
- 2026-12-26: Measured, 0 good runs of 16. Revised: no email, Core finds what is due and gives the day
- 2026-12-26: Measured again: the script passed, the readers' check missed by one brief (6 of 8, 7 needed). Revised: Core checks every day the model writes (D5)
- 2026-12-26: Measured a third time: the script passed, a fresh reader's check missed by one brief (6 of 8, 7 needed). Revised: Core collects, the model only writes; a source with a regular rule gives no day (D6 and D8)
- 2026-12-26: Measured a fourth time: 16 of 16, 8 of 8 and 0 of 8. Paused by Thomas
