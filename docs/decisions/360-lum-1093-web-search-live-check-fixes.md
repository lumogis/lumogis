# ADR-360: Web search after its first live check: Brave and Mojeek only, a query writer that never answers, pinned toggle test clocks

**Status:** Finalised
**Created:** 2026-12-19
**Last updated:** 2026-12-19
**Decided by:** as-shipped implementation (retrospective); engine list by Thomas (2026-12-18, confirmed 2026-12-19)
**Finalised by:** retrospective 2026-12-19 (claude-opus-5-5)
**Linear:** LUM-1093
**Amends:** [ADR 359](359-lum-56-web-search.md) (the "Engines" implementation note)

## Context

[ADR 359](359-lum-56-web-search.md) added web search in chat through a self-hosted SearXNG and recorded its engine list as DuckDuckGo, Brave, Mojeek and Bing. The feature had not yet run on a live install. The first live check (LUM-1093, 2026-12-18) ran from a household internet address with the pinned SearXNG image (2026.12.16) and the shipped settings, on the default chat model `llama3.2:3b`. It found two problems in the feature and one in its tests, and three fixes shipped without a plan of their own. This record makes them durable.

## Decision

- **Engines: Brave and Mojeek only.** `config/searxng/settings.yml` keeps only `brave` and `mojeek`, both switched on. From a household address, DuckDuckGo answered every search with a CAPTCHA; Bing returned unrelated and sometimes adult pages (an adult site for a library's opening hours); Google and Qwant refused access. Brave and Mojeek gave relevant results at household pace. The settings file's checksum in `docker-compose.searxng.yml`, the admin's turn-on disclosure, `TELEMETRY.md`, the quickstart, both example env files, `docs/capabilities.md` and the changelog name exactly these two engines, and `orchestrator/tests/test_web_search_setup.py` holds them to the file.
- **The query writer never answers.** `QUERY_SYSTEM_PROMPT` in `orchestrator/services/web_search.py` tells the on-box model that it never answers the message and never adds facts or words of its own; it replies with one line of at most 12 words, in the message's language, made of the message's key words, and repeats a short message's own words. The private-identifier rules are unchanged. The first prompt made `llama3.2:3b` answer about half of 20 household questions, so answer text, not a query, would have reached the engines.
- **Toggle tests pin both clocks.** Tests with a fixed `NOW` also set `graph_toggle.CORE_STARTED_AT` (an autouse fixture, one day before `NOW`) in `orchestrator/tests/test_web_search_toggle.py` and `orchestrator/tests/test_compose_toggle.py`. The "in flight" rule compares an operation's start with Core's start time, so with the real import time four tests failed every day after 12:00 UTC.

Nothing else in ADR 359 changes: the `WebSearchProvider` port, the per-chat toggle, the privacy-level gate, the refusal of private-looking queries, the no-tools rule for turns with web text and the 10 s writer deadline stand.

## Alternatives considered

- **Keep DuckDuckGo and Bing alongside Brave and Mojeek** (ADR 359's list): not chosen; from a household address one blocks every search and the other returns pages that harm answers.
- **Wikipedia:** not chosen; the pinned image refuses to load it without a contact address, and Lumogis should not invent one.
- **Few-shot examples in the query writer prompt:** tried and dropped; the model copied the examples' words into short follow-up messages.
- **Freezing time in the toggle tests with a clock library:** not chosen; pinning the one module-level start time is enough and keeps the tests' fixed `NOW`.

## Consequences

**Easier:** results are relevant from a typical home connection, and the disclosure matches what is contacted. The written query scored at least as well as the typed message on 17 of 20 questions in a blind comparison (the bar was 12, with no more than 3 lower), so the planned "use my words as typed" fallback is not needed now. The toggle tests no longer depend on the time of day.

**Harder:** two engines give fewer results, and Brave's rate limit matters: it answers 429 after about 25 searches at six a minute, and SearXNG then suspends it for 180 s, leaving Mojeek alone in that window. Results degrade rather than fail. On a CPU-only box the first answer word arrives about 30 s after a searched message against 1.3 s without one; the writer and the search take about 5 s of that, and the rest is most likely a full re-read of the prompt, because a searched turn runs without tools and so starts differently from an unsearched one. This version ships that cost.

**Future work must know:** an engine change touches `settings.yml` and every published text that names the engines in one change; a change of default chat model needs the query writer re-scored; a test that fixes `NOW` must also fix every start time the code compares with it.

## Revisit conditions

- Brave or Mojeek start returning CAPTCHAs, refusals or irrelevant pages from household addresses, or another engine becomes usable: repeat the household-address check and change the list everywhere at once.
- The default chat model changes: repeat the 20-question blind scoring of the query writer.
- The check with an 8B model (LUM-1093) shows the writer missing its deadline or a much slower first answer word: reconsider the writer model or the no-tools prompt shape.
- The time to the first answer word on searched turns becomes the main complaint: reconsider the prompt shape of searched turns.

## Tracker linkage

- LUM-1093 (release gate) holds this work. It stays open for one check only: the query writer and first-answer-word timing with an 8B model, on a box with more than 8 GB of memory.
- The searched-turn first-word delay is recorded under LUM-1094.
- No new issue.

## Testing retrospective

- **Changed:** `test_web_search_service.py` (prompt), `test_web_search_setup.py` (engine list in settings, disclosure and docs), `test_web_search_toggle.py` and `test_compose_toggle.py` (pinned start time).
- **Run:** `make test` 12,766 passed; lint, changelog and coverage-matrix checks, and the web codegen, tests, lint and build green. Playwright `chat-web-search.spec.ts` 4/4 and `admin_web_search.spec.ts` 8/8 at 1280 and 390; both again green in the full suite after the merge.
- **Live:** on a release-shaped install, Turn on reached `on` in 20 s with `config_written: true` and Turn off reached `off` in 21 s; 4–6 web pieces per searched turn; median time to the first byte of a searched turn 4.8 s; the writer succeeded 10 of 10 times under contention.
- **Not run:** the 8B model (the test box has 8 GB of memory), kept open under LUM-1093.
- **Gap:** no automated test catches a writer that answers instead of writing a query; the quality bar is a manual blind scoring because a real check needs a live model.

## Status history

- 2026-12-19: Finalised by retrospective. Amends the "Engines" implementation note of ADR 359.
