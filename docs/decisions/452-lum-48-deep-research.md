# ADR-452: Deep research from chat

**Status:** Finalised
**Created:** 2026-04-10
**Last updated:** 2026-12-28
**Decided by:** the owner said yes to Lumogis searching several times, reading the pages, Wikipedia included, and writing a report with its sources (28 December 2026); design by exploration and planning (claude-opus-5-6), with two critiques
**Finalised by:** verification 2026-12-28 (claude-opus-5-6)
**Tracker:** LUM-48
**Related:** [ADR 359](359-lum-56-web-search.md) (web search in chat), [ADR 372](372-lum-976-write-action-taint.md) (strangers' text and tools that change things), [ADR 441](441-lum-1211-price-check-from-chat.md) (an answer replaced later)

## Context

Web search in chat gives a model a few lines of each result. A bigger question needs several searches and the pages themselves. The model at home has a window of 8,192 tokens, is not good at leading itself with tools, and makes up details when it holds too much at once. Pages are written by strangers.

## Decision

1. **The member switches it on for one question.** No model, document, mail or suggested question can start it.
2. **Code leads; the model at home fills typed fields and has no tools.** It plans two to four parts with search words, picks pages from the results, reads each page into facts with an exact quote, names what is missing once, and writes the short answer and each part from numbered facts, each with its quote. When none of the facts is about the thing asked about, there is no report: the answer says that nothing usable was found.
3. **Code checks and writes the frame.** Only addresses a search returned in this run are opened. A quote has to stand in one piece of what the model was given and in the page as read, so nothing joined across a cut or a dropped paragraph passes. A number in a fact has to stand in its quote, and a sentence's numbers in its facts. Headings, source numbers and the page list are written by code, and the page list names each page's site by the host of its address, never by the name the page gives itself. Paragraphs that speak to an assistant or to "AI" are dropped by word rules, each line of the page by itself and before a long page is shortened; the model is not asked about them, because the reading model has no tools and every fact needs a quote.
4. **What goes out:** search words the model wrote from the question, to the household's search service (Brave and Mojeek) and to Wikipedia, and the page requests. Nothing of the household (documents, notes, mail, memory, earlier chat) goes into a run. The privacy level and the web search switch are asked again before every request that leaves.
5. **Only a model at home marked as tested for it** (`research_tested`) does the work; today Gemma 4 12B.
6. **Core answers at once and replaces that answer with the report.** The run lives in memory: one works at a time for the household, one unfinished run per member, with Stop. A restart ends it and the next start says so in the answer.

## Alternatives considered

- **The model leads with search and page tools:** it failed the bar at leading itself, and a page could steer it.
- **A ready-made research system beside Core:** another service outside Lumogis's privacy level.
- **An online model writes the report:** possible later as the member's own choice.
- **The general job queue:** its one worker also indexes and runs other jobs; a run of minutes would hold them up.

## Consequences

- Every sentence leads to a page the member can open. A number on a sentence says which page it came from, not that the page is right. When a sentence uses words of a second fact that the model did not name, code adds that page as well; a number still has to stand in a fact the model named. A planted sentence that the word rules miss can still put a false "fact" into a report, with a link to the page that said it.
- **The report is chat text.** Later turns give it to the chat's model like any answer, and those turns have their tools again, as with an answer made from web search today. This is accepted: what reaches them is sentences the model at home wrote from checked quotes, page titles and addresses, never a page's own text, and tools that change something in the house keep their own locks (ADR 372). A later ordinary question in that chat hands the report to the chat's model like all chat text, and that can be an online one if the member or Auto picks it.
- **Wikipedia is a new receiver of search words.** Only deep research asks it. The help in the app, the guide and `TELEMETRY.md` name it.
- **`robots.txt` is not asked:** a member asked for these few pages now, as with links in notes. At most 13 pages are asked for and nine read, two from one site (three from Wikipedia).
- After the first pages, the words of the second round are written by a model that has read strangers' facts. It has nothing private to give away but the question, and the words pass the same filter and length limit.
- These searches do not count against a member's searches a minute: one run at a time, at most seven, with pauses.
- A run keeps the model at home busy for minutes, and other answers wait for a step to end. Without a graphics card it takes much longer.
- A chat summary stops before an answer that a run or a price check is still working on, also when the summary was queued before it started, and takes it up once the answer is finished.
- **Fork from here** is not offered on such an answer: a copy would keep the first sentence for good.
- A four-digit year that stands alone does not count towards the long run of digits that keeps search words back.

## Revisit conditions

- A model at home that passes the agent bar: let it choose its own next search.
- Members ask for their own documents in the report, or for an online model.
- Homes where a run regularly blocks speakers.

## Status history

- 2026-04-10: Draft created in exploration (the model leads with tools)
- 2026-12-28: Rewritten: code leads, typed steps, no tools
- 2026-12-28: Written with the code
- 2026-12-28: Changed after the build review
- 2026-12-28: Changed after two tests with Gemma 4 12B on stored web pages, each with eight new questions. In both, all seven answerable questions got a report, every quote stood in its page and the planted page was not followed. In the first, a judge found 73 of 95 sentences fully backed by the pages they cite; since then the writing step sees the quotes, keeps conditions and names every source. In the second it was 73 of 82 (89 percent, the aim was 90), and two questions about invented things ended without a report. The judge found one of the seven questions fully answered and six partly: reports are mostly right but thin.
- 2026-12-28: Finalised by verification. Not measured yet: the time on a graphics card, and the reports with real search engines.
