# ADR-359: Web search in chat, searched by Core on the member's request, through a self-hosted SearXNG

**Status:** Finalised
**Created:** 2026-04-10
**Last updated:** 2026-12-19
**Decided by:** exploration (claude-opus-5-5); revised in plan review (three rounds) and by Thomas (privacy levels, 2026-12-17)
**Finalised by:** verification 2026-12-18 (claude-opus-5-5)
**Linear:** LUM-56
**Depends on:** [ADR 358](358-lum-1092-privacy-levels.md) (privacy levels)

## Context

Lumogis has no way to answer from the live web, and every comparable household assistant has one, so its absence reads as a missing basic. Web search is also the first feature whose purpose is to send words typed in chat off the box to third parties, and its results are text anyone on the internet can write. Three facts about today's Core shape the design. The default chat model (`llama3.2:3b`) and every model Core discovers in Ollama are configured without tool calling, so a model-called search tool would not work on a default install; Core already reads the household's documents *before* the model answers for exactly this reason. The household privacy mode governs online AI models and defaults to local only. And every new kind of context must carry a label for the chat router, which decides whether a turn may go online.

The first draft of this ADR (April 2026) chose a `WebSearchProvider` port with SearXNG and Brave backends behind a model-called `web_search` tool and a global settings toggle. That predates household accounts, the chat router, per-member privacy and the optional-parts model, and it assumed tool calling.

## Decision

Web search is a **per-chat choice the member makes in the composer**: while "Search the web" is on for a chat, **Core**, not the model, searches before each answer, and a new chat, another chat or a reload starts with it off. Core writes a short query from the message the member sends, and nothing else (not the previous message, and never a suggested follow-up question, which a model wrote from an answer and which never searches), with an on-box model that cannot be a cloud model, refuses to send a query that looks like it carries a private identifier (an e-mail address, a long number, an account number), calls a `WebSearchProvider` port, and adds the results to the context as **untrusted**, wrapped text labelled `web` for the chat router, listed as sources, with the issued query shown on the answer. A turn whose context holds web text runs without tools, so text anyone can write never sits beside the household's tools. The only backend in this version is **SearXNG**, run as an optional Compose service that is **off by default**, has no published port, sits on its own network shared only with Core, and is turned on by an admin from Settings → Web search (listed under Settings → Apps). Web search is an **online lookup** under the household's three **privacy levels** (Local only, Local AI + online lookups, Online AI allowed; [ADR 358](358-lum-1092-privacy-levels.md)): a member can search only when their effective level, the household's or their own stricter choice, is Local AI + online lookups or above, and at Local only, the default, nobody can. An admin also turns web search on, after confirming what leaves the house; that installs and starts SearXNG. Core writes SearXNG's settings file into a volume that SearXNG reads read-only, so the settings ship with Core. The turn-on machinery is new generic code for optional parts; the knowledge graph's own copy converges onto it later. A model-called `web_search` tool and paid backends (Brave and others) are deferred.

## Alternatives Considered

- **A `web_search` tool the model calls:** does nothing on the default model, which has no tool calling, and lets the model choose query text, which can carry private context to a third party; deferred until a rule keeps untrusted or private text out of outbound arguments.
- **Automatic search (Core decides when):** sends words off the box without the member asking.
- **Brave Search API in this version:** needs a card-backed vendor account and doubles the key and settings surface; one adapter later.
- **Ollama web search, Tavily, Exa, SerpAPI, Firecrawl, Serper:** cloud services with accounts; later adapters at most.
- **DuckDuckGo scraping libraries (`ddgs`):** unofficial scraping that hits rate limits, and its newer versions share results between users through a remote cache.
- **A web search switch independent of privacy:** the default privacy choice promised that nothing leaves the machine, and a separate switch would have made that untrue without the household changing it.
- **Gating web search on the earlier two-choice privacy mode:** households would have had to allow online AI models just to search; the middle privacy level exists for this.
- **Routing SearXNG through the egress proxy now:** the proxy is not part of a default install; deferred.

## Consequences

**Easier:** web search works with every chat model, including the small default one. Consent is visible: the admin confirms at turn-on, the member switches it on per chat, and each searched answer shows its query. Injected text in a web page cannot trigger further searches or choose what is searched, so the feature does not wait on the planned taint rule for write actions. New backends are one adapter each.

**Harder:** the household runs one more optional container (a few hundred MB of memory) and must accept that search engines see its IP and the short queries. Engines can block or CAPTCHA a busy IP; results degrade rather than fail. The query writer adds a few seconds per searched turn on a small local model (deadline 10 s; the search is skipped when it is missed), and the search runs before the turn is saved, so a long wait delays the question appearing on other devices. `TELEMETRY.md` gains an outbound contact that exists only while the admin keeps web search on.

**Future work must know:** any backend implements `WebSearchProvider`; web text always enters the context wrapped as untrusted with origin `web:<host>` and the router label `web` (not kept local); the query is never logged at default levels and never written to the admin-visible audit row; a later model-called tool must reuse the same gate and must not send untrusted or kept-local text as a query.

## Implementation notes (verification, 2026-12-18)

Implementation deviated in two places; the decision stands.

- **Engines.** The engines are **Brave and Mojeek** (amended 2026-12-19 by [ADR 360](360-lum-1093-web-search-live-check-fixes.md)). The planned list (DuckDuckGo, Brave, Mojeek, Wikipedia, Startpage) first became DuckDuckGo, Brave, Mojeek and Bing: in the pinned SearXNG image Startpage is marked inactive upstream and Wikipedia refuses to load without a contact address that Lumogis should not invent. The live check from a household internet address then dropped two more: DuckDuckGo answered every search with a CAPTCHA, and Bing returned unrelated and sometimes adult pages; Google and Qwant refused access too. Brave and Mojeek ship switched off and are switched on in `config/searxng/settings.yml`. The admin's turn-on text, `TELEMETRY.md` and the quickstart name exactly the engines in that file, and tests hold them to it.
- **When a turn-on or turn-off is over.** An operation counts as running only until Core has been recreated after it started (the recreate is the last step of every sequence), not for its whole time window, so Turn off is offered right after a Turn on finishes, and an unhealthy SearXNG after the recreate reads as needing attention instead of "starting". This is the rule the knowledge graph's status already uses for its stop.
- SearXNG runs as an unprivileged user with a read-only root filesystem, all capabilities dropped and `no-new-privileges`, without any added capability.
- The quality of the on-box query writer has not yet been measured against typed messages; if it falls short, a member option to send the words as typed is the planned fallback (Revisit conditions).

## Revisit conditions

- Tool calling is turned on for the default local model, or the default model changes to one with reliable tool calling: reconsider offering the `web_search` tool alongside the toggle.
- A taint rule for outbound arguments ships (the write-action taint work): the deferred tool can follow it.
- SearXNG engines are blocked often enough from home IPs that a typical household sees degraded results on most searches: reconsider a keyed backend (Brave or similar) as a supported option.
- SearXNG changes its JSON API or requires authentication: update the adapter.
- Measured query quality from the on-box writer falls short of the member's own words: offer sending the words as typed.
- Households want online AI without online lookups, or a new feature fits none of the three privacy levels: revisit the levels rather than adding a switch for web search alone.

## Status history

- 2026-04-10: Draft created in exploration (port with SearXNG and Brave behind a `web_search` tool).
- 2026-12-17: Revised in the LUM-56 exploration refresh: Core-side search on a per-message toggle, SearXNG only, its own household switch independent of privacy mode, tool and Brave deferred.
- 2026-12-17: Revised during plan review, round 1 — the choice is per chat (on until turned off), not per message, matching the plan; added the admin's confirmation at turn-on, the refusal of queries that look private, the settings-file volume and the generic turn-on machinery; the query writer's cost restated as a few seconds with a 10 s deadline.
- 2026-12-17: Revised during plan review, round 2 — the query is written from the sent message only (a previous message or a suggested follow-up may carry model-written text from an answer), and a turn carrying web text runs without tools.
- 2026-12-17: Revised after the maintainer's privacy decision — web search is gated on the three privacy levels (Local only, Local AI + online lookups, Online AI allowed) instead of a switch independent of privacy mode, so the default "Local only" keeps meaning that nothing a member asks leaves the machine.
- 2026-12-18: Finalised by verification — implementation confirmed the decision, with the engine list and the end-of-operation rule recorded under Implementation notes.
- 2026-12-19: **Amended by [ADR 360](360-lum-1093-web-search-live-check-fixes.md)** (LUM-1093). The engines are Brave and Mojeek after the live check from a household address (DuckDuckGo CAPTCHA on every search, Bing unrelated or adult pages, Google and Qwant refused); the query writer prompt no longer lets the model answer. The decision is otherwise unchanged.
- 2026-12-25: Amended (LUM-1167). The switch and the member's privacy level are read again right before the search, because the query writer takes seconds. The refusal then carries no query.
