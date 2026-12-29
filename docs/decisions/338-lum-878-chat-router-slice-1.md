# ADR-338: Chat Auto and where each answer is made (chat router, first slice)

**Status:** Finalised
**Created:** 2026-12-14
**Last updated:** 2026-12-29
**Decided by:** planning (claude-opus-5-5), rules agreed with the maintainer on 2026-12-14; revised in plan review (round 1)
**Finalised by:** verification 2026-12-14 (claude-opus-5-5)

**Builds on:** [ADR 147](147-lum-194-cloud-llm-privacy-mode.md) (privacy mode stays the last check on the model), [ADR 241](241-lum-877-task-model-routing.md) (ordered model lists per task), [ADR 174](174-email-imap-signal-source.md) (email stays on the box)

**Linear:** LUM-878 (this slice); LUM-1046 (the content check and the cleaned online path that follow)

## Context

Privacy mode is all or nothing: local only, or online with the raw text. Chat had no rule per kind of data, so a filed email could reach an online model through the looked-up block, and there was no "Auto" model choice. Both questions are answered at the same place in Core: which path (on this computer or online) and which model answers a chat request.

## Decision

One router in Core (`services/routing.py`) decides, for every Lumogis Web chat request, the path and the model, and records why.

0. **Local only beats everything.** If the household or the member is local only, Auto, a named model and "Ask online" are all local.
1. **Auto, with online allowed:** pick a candidate before gathering context, local first; gather the context; label each piece by where it came from; if the candidate is online and any piece is kept local, switch to the local model and gather again with its budget. In this slice Auto goes online only when the history is too long for the local model's plain-turn history share.
2. **Kept local under Auto** (a placeholder until content is checked): `email` (filed email attachments and mailbox bodies), `photo`, `memory` (session memory, knowledge-graph facts, entity lookups), `money` and `id_document` (no source yet) and `unlabelled` (plugin context, plugin and capability tool results, history that cannot be matched to saved routed answers, any failed lookup). History carries its turns' labels: an answer that held a kept-local piece, including one a tool returned, keeps later long turns local. For an Auto request that went online, kept-local tool results are withheld from the model.
3. **A model picked by name turns Auto off.** The request goes online as asked; if it carries kept-local pieces, the answer shows a warning mark and the audit row records the member's choice. There is no per-item override: picking the model is the explicit step.
4. **"Ask online"** regenerates a local Auto answer through the online model and counts as a named pick.
5. **Every answer shows its path** (a house or a cloud); the model and reason are in the answer's menu.

"Local" for the router is a model proven on the box: a hosted Ollama counts as online, so the difference from privacy mode's looser test only ever fails toward "online". The route is saved on each answer and written as one audit row per request with the path, the model, the reasons and counts per label, never text, paths or chat ids. Route records stay on the box and are not sent in telemetry: routing choices reveal topics.

## Alternatives considered

- **A per-item "send this online anyway" override:** replaced by rule 3 (picking an online model is the explicit step).
- **Memory and graph facts allowed online under Auto:** rejected for this slice; none has an agreed label, and session text can quote email. The content check is what lets them out.
- **Judging difficulty from the message content:** not in this version; Auto stays predictable.

## Consequences

- One place answers "where did this answer come from"; the answer icon and the audit row read the same route.
- Every new context source must add its label in the same change; a source without one counts as `unlabelled` and stays local.
- Auto goes online for length less often than a looser rule would, because memory and unknown pieces stay local.
- Known limit: labels go by origin, not content. A sensitive document uploaded by hand is an ordinary Library document and can go online under Auto. The next step is a content check on every piece before it goes online, with the label setting how strict the check is, and a short list of topics (health, ID documents, money figures) that stay local even after cleaning.
- The OpenAI-compatible chat route writes the audit row only; it has no Auto.

## Revisit conditions

- The content check and the cleaned online path ship: rule 2 is replaced by "content decides", and `cleaned` joins the saved path values (already allowed by the column).
- Households report Auto staying local on long chats too often because of memory hits.

## Status history

- 2026-12-14: Rules agreed with the maintainer in planning; revised in plan review (round 1).
- 2026-12-14: Finalised by verification — implementation confirmed the decision.
- 2026-12-29: "Answer at home" (`stay_home`) is never answered online: not for a long chat, not with "Ask online" in the same request and not with an online model named. Its answer is marked `route_kept_local_seen`, so Auto keeps the chat at home afterwards, also when that question is asked again (unless Auto then answers it online for want of a local model). "Ask online" and a model picked by name in a later turn stay the member's choice. An answer Core writes itself is not marked where there is certainly no local model.
