# ADR-378: Finding personal data runs in its own closed container

**Status:** Finalised
**Created:** 2026-12-22
**Last updated:** 2026-12-23
**Decided by:** Thomas (2026-12-23, plan for online models with names and numbers hidden); detailed in planning (claude-opus-5-6)
**Finalised by:** verification 2026-12-23 (claude-opus-5-6)
**Linear:** LUM-1124

## Context

Online models may see a question only after the names and numbers in it are hidden (LUM-1046). Finding them needs libraries and models that take about 3.7 GB of memory. LUM-1123 measured which combination finds enough.

## Decision

A separate container, `lumogis-cleaner`, finds personal items in a text and returns their positions. It runs Presidio with the large English and German word models, Lumogis's own rules, the household's names sent with each request, and a GLiNER2 privacy model.

It sits on an internal network shared only with Core. It has no login, no published port, no volume, no secret and no log of text. Its models are inside the image. It gives a complete answer or an error, never a partial one, and it replaces nothing itself: Core keeps the text and the labels.

It is optional and off by default, its page appears only with `LUMOGIS_FF_CLEANED_ONLINE_AI`, and Core refuses to turn it on when the computer has less than 14 GB of memory.

## Alternatives Considered

- **LiteLLM's Presidio masking:** rejected by Thomas. Core has to keep the labels, and a gateway would be a second place that sees the text.
- **Presidio's own published service:** no household names, no second model, other word models, and errors that can look like "nothing found".
- **Inside Core:** adds the memory to every install, and Core has a path to the internet.
- **Models in a volume, downloaded when it is turned on:** the container would need a path to the internet.
- **Medium word models:** 0.9 GB less memory and two more missed names. Left for later, because choosing them needs a new unseen test set.

## Consequences

**Easier:** the detector can change without touching Core, and the same test set measures the running service.

**Harder:** a seventh image to publish, about 2.5 GB to download, and a memory floor above the knowledge graph's.

**Future work must know:** detection misses things (17 of 32 unseen texts came out fully clean). Whatever uses it must show the member the result before anything is sent, and must treat a missing cleaner and any error as "don't send". A repeated name is found within one request only, so send the question and its extracts together. The call blocks for up to 75 seconds and belongs off the event loop.

## Implementation notes (verification, 2026-12-23)

- The service uses Starlette with strict request models instead of FastAPI: two routes, and no documentation pages to switch off.
- The model files are fetched in the Dockerfile by fixed revision, with one checksum each.
- Library log handlers are muted again after the models have loaded, because one library installs its own while loading.
- The helpers that turn an optional part on and off moved from the web search module into `services/compose_toggle.py`; web search uses the same ones.

## Revisit conditions

- The feature that uses it is dropped, or measured to be too slow for a chat.
- A fresh test set shows that a smaller setup finds as much.
- Households ask for a third language.

## Status history

- 2026-12-22: Draft created in planning
- 2026-12-23: Finalised after implementation and verification
